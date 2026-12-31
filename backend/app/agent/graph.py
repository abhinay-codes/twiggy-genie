"""LangGraph workflows for Twiggy Genie.

- `build_agent_graph`: Minimal Phase 6.2 skeleton preserved for foundation tests.
- `build_discovery_graph`: Phase 6.4 conversational restaurant & menu discovery
  workflow using Gemini structured intent extraction and `AuthenticatedMCPClient`
  (`search_restaurants`, `get_menu` only — zero cart/checkout/order mutations).
"""

from __future__ import annotations

from collections.abc import Callable
import logging
import time
from typing import Any, TypeVar

import anyio
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from app.agent.cart_ops import (
    format_cart_response,
    format_preview_response,
    resolve_cart_item_for_quantity_change,
    resolve_dish_from_menu,
    validate_dish_before_add,
)
from app.agent.config import get_agent_config
from app.agent.confirmation import (
    HIGH_VALUE_THRESHOLD,
    PROVEN_NON_PLACEMENT_ERROR_CODES,
    classify_cancel_confirmation_utterance,
    classify_confirmation_utterance,
    format_order_cancelled,
    format_order_confirmation,
    format_order_tracking,
    sanitize_order_payload,
    verify_preview_binding,
)
from app.agent.discovery import (
    EffectiveConstraints,
    format_dish_info_response,
    format_menu_response,
    format_restaurant_response,
    resolve_effective_constraints,
    sanitize_restaurants,
    validate_menu_items,
)
from app.agent.intent import CartItemIntent, ExtractedIntent
from app.agent.llm import (
    GeminiIntentExtractor,
    IntentExtractor,
    LLMConfigurationError,
    LLMOutputError,
    LLMProviderError,
)
from app.agent.mcp_client import (
    AuthenticatedMCPClient,
    MCPAuthenticationError,
    MCPClientError,
    MCPConnectionError,
    MCPToolError,
)
from app.agent.persistence import (
    PreviewSecretCancelledError,
    PreviewSecretConflictError,
    PreviewSecretConsumedError,
    PreviewSecretExpiredError,
    PreviewSecretLeasedError,
    PreviewSecretNotFoundError,
    PreviewSecretReconciliationRequiredError,
    PreviewSecretSupersededError,
    SecretVaultConfigError,
    SecretVaultDecryptionError,
    cancel_leased_preview_secret,
    cancel_pending_preview_for_conversation,
    consume_leased_preview_secret,
    get_latest_pending_preview,
    lease_pending_preview_secret,
    mark_preview_reconciliation_required,
    mark_stale_lease_for_reconciliation,
    reconcile_preview_secret_with_order,
    release_leased_preview_secret,
    store_pending_preview_secret,
    supersede_pending_previews_for_conversation,
    update_conversation_status,
)
from app.agent.state import (
    AgentState,
    PendingConfirmation,
    ToolErrorRecord,
    validate_agent_state,
)
from app.agent.prompts import contains_injection_pattern, sanitize_catalog_label
from app.core.database import make_db_session_provider
from app.core.observability import get_metrics_registry
from app.core.utils import to_utc
from app.services import order_service

logger = logging.getLogger(__name__)
_T = TypeVar("_T")


def bootstrap_turn(state: AgentState) -> dict[str, Any]:
    """Validate immutable identity/state invariants and reset transient per-turn errors."""
    validate_agent_state(state)
    return {
        "tool_errors": [],
        "current_intent": None,
        "workflow_status": "idle",
    }


def finalize_turn(state: AgentState) -> dict[str, Any]:
    """Mark the minimal foundation turn complete without invoking any LLM or tool."""
    validate_agent_state(state)
    return {"workflow_status": "completed"}


def build_agent_graph(
    checkpointer: BaseCheckpointSaver | None = None,
) -> CompiledStateGraph:
    """Build and compile the minimal Phase 6.2 LangGraph `StateGraph`."""
    builder = StateGraph(AgentState)
    builder.add_node("bootstrap_turn", bootstrap_turn)
    builder.add_node("finalize_turn", finalize_turn)
    builder.add_edge(START, "bootstrap_turn")
    builder.add_edge("bootstrap_turn", "finalize_turn")
    builder.add_edge("finalize_turn", END)
    return builder.compile(checkpointer=checkpointer)


# ---------------------------------------------------------------------------
# Phase 6.4 Conversational Discovery Graph
# ---------------------------------------------------------------------------


def _latest_user_message(state: AgentState) -> str:
    for msg in reversed(state.get("messages") or []):
        if isinstance(msg, HumanMessage):
            content = msg.content
            return content if isinstance(content, str) else str(content)
    return ""


def _build_mcp_client(configurable: dict[str, Any]) -> AuthenticatedMCPClient:
    factory: Callable[..., AuthenticatedMCPClient] | None = configurable.get(
        "mcp_client_factory"
    )
    bearer_token = configurable.get("bearer_token")
    mcp_server_url = configurable.get("mcp_server_url")
    mcp_transport = configurable.get("mcp_transport")
    trace_callback = configurable.get("mcp_trace_callback")
    if factory is not None:
        return factory(
            bearer_token=bearer_token,
            mcp_server_url=mcp_server_url,
            transport=mcp_transport,
            trace_callback=trace_callback,
        )
    return AuthenticatedMCPClient(
        bearer_token=bearer_token,
        mcp_server_url=mcp_server_url,
        transport=mcp_transport,
        trace_callback=trace_callback,
    )


def _error_record(tool: str, exc: MCPClientError) -> ToolErrorRecord:
    return {
        "tool": tool,
        "code": exc.code,
        "message": exc.message,
        "details": dict(exc.details),
    }


def _resolve_positional_restaurant(
    intent: ExtractedIntent,
    candidates: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, str | None, bool]:
    """Resolve `restaurant_index` / `refers_to_last_restaurant` strictly against candidates.

    Returns `(restaurant, clarification_message, was_positional_request)`.
    """
    if intent.restaurant_index is not None:
        if not candidates:
            return (
                None,
                "I don't have a restaurant list loaded yet. Ask me to find restaurants first.",
                True,
            )
        if 1 <= intent.restaurant_index <= len(candidates):
            return candidates[intent.restaurant_index - 1], None, True
        return (
            None,
            f"There are only {len(candidates)} restaurant(s) in the current list. "
            "Which restaurant number would you like?",
            True,
        )

    if intent.refers_to_last_restaurant:
        if not candidates:
            return (
                None,
                "I don't have a restaurant list loaded yet. Ask me to find restaurants first.",
                True,
            )
        return candidates[-1], None, True

    return None, None, False


def _select_restaurant_for_menu(
    intent: ExtractedIntent,
    state: AgentState,
) -> tuple[dict[str, Any] | None, str | None]:
    """Resolve target restaurant deterministically; return clarifying question if ambiguous."""
    candidates = state.get("restaurant_candidates") or []
    selected = state.get("selected_restaurant")

    pos_match, pos_clarify, is_positional = _resolve_positional_restaurant(intent, candidates)
    if is_positional:
        return pos_match, pos_clarify

    if intent.restaurant_id:
        for r in candidates:
            if str(r.get("id", "")).upper() == intent.restaurant_id.upper():
                return r, None
        return {"id": intent.restaurant_id, "name": intent.restaurant_id}, None

    if intent.restaurant_query:
        q_lower = intent.restaurant_query.lower()
        matches = [
            r for r in candidates if q_lower in str(r.get("name", "")).lower()
        ]
        if len(matches) == 1:
            return matches[0], None
        if len(matches) > 1:
            names = ", ".join(f"{m.get('name')} ({m.get('id')})" for m in matches[:5])
            return None, f"Which restaurant did you mean: {names}?"
        # Query not in cached candidates — return None so node searches via MCP first.
        return None, None

    if intent.refers_to_previous_restaurant or intent.refers_to_previous_menu:
        if selected:
            return selected, None
        if len(candidates) == 1:
            return candidates[0], None
        if len(candidates) > 1:
            names = ", ".join(f"{r.get('name')} ({r.get('id')})" for r in candidates[:10])
            return None, f"Which restaurant's menu would you like to see: {names}?"

    if len(candidates) > 1:
        names = ", ".join(f"{r.get('name')} ({r.get('id')})" for r in candidates[:10])
        return None, f"Which restaurant's menu would you like to see: {names}?"

    if selected:
        return selected, None

    return None, "Which restaurant's menu would you like to see? You can share its name or ID."


def _friendly_mcp_error(tool: str, exc: MCPClientError) -> str:
    if isinstance(exc, MCPAuthenticationError):
        return "Your session authentication is invalid or expired. Please sign in again."
    if isinstance(exc, MCPConnectionError) and exc.ambiguous_write:
        return (
            f"The `{tool}` request encountered a connection interruption, so I could not confirm "
            "whether it succeeded. I did not retry it automatically to avoid duplicates."
        )
    if exc.code == "RESTAURANT_NOT_FOUND":
        return "I couldn't find that active restaurant. Please try another restaurant name or ID."
    if exc.code == "DISH_NOT_FOUND":
        return "That dish is currently unavailable or could not be found."
    if exc.code == "RESTAURANT_CLOSED":
        return "That restaurant is currently closed and not accepting orders."
    if exc.code == "RESTAURANT_INACTIVE":
        return "That restaurant is no longer active."
    if exc.code == "CROSS_RESTAURANT_CART":
        return (
            "Your cart already contains items from another restaurant. "
            "Clear your cart before adding dishes from a different restaurant."
        )
    if exc.code == "QUANTITY_LIMIT_EXCEEDED":
        return f"Cannot add that quantity: {exc.message}"
    if exc.code == "CART_VERSION_CONFLICT":
        return "Your cart was updated elsewhere. Please check your cart and try again."
    if exc.code == "DIET_VIOLATION":
        return "That dish violates your dietary preference and was not added."
    if exc.code == "ALLERGEN_VIOLATION":
        return f"That dish contains excluded allergens and was not added: {exc.message}"
    if exc.code == "EMPTY_CART":
        return "Your cart is currently empty. Add at least one dish before requesting a checkout preview."
    if exc.code in ("ORDER_RESTAURANT_UNAVAILABLE", "ORDER_DISH_UNAVAILABLE"):
        return f"Cannot prepare checkout preview right now: {exc.message}"
    if exc.code == "UNKNOWN_ALLERGEN":
        return f"One or more allergen codes are not recognized: {exc.message}"
    if exc.code == "ORDER_NOT_FOUND":
        return "I couldn't find that order in your account."
    if exc.code == "INVALID_ORDER_TRANSITION":
        return f"That order can no longer be changed: {exc.message}"
    if isinstance(exc, MCPConnectionError):
        return "I'm having trouble reaching the restaurant catalog right now. Please try again shortly."
    return f"Sorry, I couldn't complete `{tool}` ({exc.code}). {exc.message}"


def _status_after_readonly_turn(configurable: dict[str, Any], state: AgentState) -> str:
    """Preserve active confirmation/reconciliation gates across read-only turns."""
    scratch = configurable.get("_turn_scratch") or {}
    entering = scratch.get("entering_status", state.get("workflow_status", "idle"))
    if entering in (
        "awaiting_order_confirm",
        "awaiting_high_value_confirm",
        "awaiting_reconciliation",
        "awaiting_cancel_confirm",
    ):
        return str(entering)
    return "completed"


async def _validate_context_node(
    state: AgentState,
    config: RunnableConfig,
) -> dict[str, Any]:
    validate_agent_state(state)
    configurable = config.get("configurable") or {}
    entering_status = state.get("workflow_status", "idle")
    if "_turn_scratch" in configurable and isinstance(configurable["_turn_scratch"], dict):
        configurable["_turn_scratch"]["entering_status"] = entering_status
    updates: dict[str, Any] = {
        "tool_errors": [],
        "current_intent": None,
    }
    if entering_status not in (
        "awaiting_order_confirm",
        "awaiting_high_value_confirm",
        "awaiting_reconciliation",
        "awaiting_cancel_confirm",
    ):
        updates["workflow_status"] = "idle"
    return updates


def _gate_prompt_message(entering_status: str, *, parse_error: bool = False) -> str:
    """Return the exact safe prompt preserving an active confirmation or reconciliation gate."""
    if entering_status == "awaiting_reconciliation":
        return (
            "Your previous order attempt has an unknown outcome and requires reconciliation. "
            "I will not retry placing it automatically. Reply \"Confirm\" to check its status."
        )
    if entering_status == "awaiting_cancel_confirm":
        prefix = (
            "Your cancellation confirmation is still pending. "
            if parse_error
            else "Please confirm clearly before I cancel your order: "
        )
        return (
            f"{prefix}reply \"Confirm\" (or \"Yes, cancel the order\") to cancel it, "
            "or \"No, keep my order\" to keep it."
        )
    prefix = (
        "Your checkout preview is still pending. "
        if parse_error
        else "Please confirm clearly before I place your order: "
    )
    return (
        f"{prefix}reply \"Confirm\" (or \"Yes, place the order\") to proceed, "
        "or \"No\" to cancel."
    )


def _detect_intent_contradiction(intent: ExtractedIntent) -> str | None:
    """Reject contradictory target selectors instead of silently picking one."""
    if intent.restaurant_index is not None and intent.refers_to_last_restaurant:
        return (
            "Did you mean a specific numbered restaurant or the last restaurant in the list? "
            "Please clarify which one you want."
        )
    if intent.restaurant_index is not None and intent.restaurant_id is not None:
        return (
            "Your request referenced both a restaurant position and a different restaurant ID. "
            "Please clarify which single restaurant you mean."
        )
    if intent.item_index is not None and intent.refers_to_last_dish:
        return (
            "Did you mean a specific numbered dish or the last dish in the list? "
            "Please clarify which one you want."
        )
    if intent.item_index is not None and intent.dish_id is not None:
        return (
            "Your request referenced both a dish position and a dish ID. "
            "Please clarify which single dish you mean."
        )
    return None


async def _classify_request_node(
    state: AgentState,
    config: RunnableConfig,
) -> dict[str, Any]:
    configurable = config.get("configurable") or {}
    scratch = configurable.get("_turn_scratch")
    if not isinstance(scratch, dict):
        scratch = {}
    entering_status = scratch.get("entering_status", state.get("workflow_status", "idle"))
    in_confirmation_gate = entering_status in (
        "awaiting_order_confirm",
        "awaiting_high_value_confirm",
        "awaiting_reconciliation",
        "awaiting_cancel_confirm",
    )
    extractor: IntentExtractor = configurable.get("intent_extractor") or GeminiIntentExtractor()
    user_text = _latest_user_message(state)

    raw_messages = list(state.get("messages") or [])
    prior_messages = (
        raw_messages[:-1]
        if raw_messages and isinstance(raw_messages[-1], HumanMessage)
        else raw_messages
    )

    try:
        extracted = await extractor.extract_intent(
            user_text,
            profile=state.get("user_profile"),
            selected_restaurant=state.get("selected_restaurant"),
            restaurant_candidates=state.get("restaurant_candidates") or [],
            has_menu_results=bool(state.get("menu_results")),
            menu_results=state.get("menu_results") or [],
            recent_messages=prior_messages,
            cart_snapshot=state.get("cart_snapshot"),
            active_order=state.get("active_order"),
            workflow_status=entering_status,
        )
        if not isinstance(extracted, ExtractedIntent):
            raise LLMOutputError("Could not understand the request structure. Please rephrase.")
    except (LLMConfigurationError, LLMProviderError, MCPClientError):
        # Preserve established HTTP status mappings for known LLM and MCP errors
        # (e.g. MCPToolError -> 502, MCPConnectionError -> 503, MCPAuthenticationError -> 401).
        raise
    except LLMOutputError as exc:
        if in_confirmation_gate:
            return {
                "current_intent": "clarify",
                "workflow_status": entering_status,
                "tool_errors": [
                    {
                        "tool": "intent_extractor",
                        "code": exc.code,
                        "message": exc.message,
                        "details": {},
                    }
                ],
                "messages": [
                    AIMessage(
                        content=_gate_prompt_message(entering_status, parse_error=True)
                    )
                ],
            }
        return {
            "current_intent": "clarify",
            "workflow_status": "awaiting_clarification",
            "tool_errors": [
                {
                    "tool": "intent_extractor",
                    "code": exc.code,
                    "message": exc.message,
                    "details": {},
                }
            ],
            "messages": [
                AIMessage(
                    content="I couldn't quite understand that request. Could you rephrase what food or restaurant you're looking for?"
                )
            ],
        }
    except Exception as exc:
        logger.warning(
            "intent_extractor_unexpected_error",
            extra={
                "event": "llm_request_failure",
                "error_code": type(exc).__name__,
            },
        )
        raise LLMProviderError(
            "The AI assistant is temporarily unavailable. Please try again."
        ) from exc

    # Fail closed on contradictory target selectors before any tool or mutation runs.
    contradiction = _detect_intent_contradiction(extracted)
    if contradiction is not None:
        if in_confirmation_gate:
            return {
                "current_intent": "clarify",
                "workflow_status": entering_status,
                "messages": [AIMessage(content=_gate_prompt_message(entering_status))],
            }
        return {
            "current_intent": "clarify",
            "workflow_status": "awaiting_clarification",
            "messages": [AIMessage(content=contradiction)],
        }

    # While a confirmation gate is active, ambiguous replies MUST preserve the gate
    # and ask clearly — never accidentally place an order or drop the pending preview.
    if extracted.needs_clarification or extracted.intent == "clarify":
        if in_confirmation_gate:
            return {
                "current_intent": "clarify",
                "workflow_status": entering_status,
                "messages": [AIMessage(content=_gate_prompt_message(entering_status))],
            }
        question = (
            extracted.clarification_question
            or "Could you clarify which city, cuisine, or restaurant you'd like to explore?"
        )
        return {
            "current_intent": "clarify",
            "workflow_status": "awaiting_clarification",
            "messages": [AIMessage(content=question)],
        }

    if extracted.intent == "general":
        return {
            "current_intent": "general",
            "workflow_status": entering_status if in_confirmation_gate else "completed",
            "messages": [
                AIMessage(
                    content=(
                        "I can help you discover restaurants, browse menus, manage your cart, "
                        "prepare a checkout preview, place an order after explicit confirmation, "
                        "track existing orders, and cancel eligible orders after explicit confirmation."
                    )
                )
            ],
        }

    # Stash parsed intent inside transient per-turn scratch dict ONLY after passing
    # contradiction, clarification, and general gates (never checkpointed).
    if "_turn_scratch" in configurable and isinstance(configurable["_turn_scratch"], dict):
        configurable["_turn_scratch"]["intent"] = extracted

    # Map Phase 6.5 intents into AgentState's typed IntentType domain.
    mapped_intent = extracted.intent
    if mapped_intent in ("update_quantity", "remove_item"):
        mapped_intent = "add_to_cart"
    return {"current_intent": mapped_intent}


def _route_after_classify(state: AgentState, config: RunnableConfig) -> str:
    # Always honor terminal clarify/general decisions before inspecting scratch intent.
    if state.get("current_intent") in ("clarify", "general"):
        return END
    configurable = config.get("configurable") or {}
    scratch = configurable.get("_turn_scratch") or {}
    entering_status = scratch.get("entering_status", state.get("workflow_status", "idle"))
    extracted: ExtractedIntent | None = scratch.get("intent")
    if extracted is not None:
        if entering_status == "awaiting_cancel_confirm" and extracted.intent in (
            "confirm_order",
            "reject_confirmation",
        ):
            return "confirm_cancel_order"
        if (
            entering_status == "awaiting_cancel_confirm"
            and extracted.intent == "cancel_order"
            and not extracted.order_id
        ):
            return "confirm_cancel_order"
        if extracted.intent == "discover_restaurants":
            return "discover_restaurants"
        if extracted.intent == "browse_menu":
            return "discover_menu"
        if extracted.intent == "dish_info":
            return "dish_info"
        if extracted.intent == "view_cart":
            return "view_cart"
        if extracted.intent == "add_to_cart":
            return "add_to_cart"
        if extracted.intent == "update_quantity":
            return "update_quantity"
        if extracted.intent == "remove_item":
            return "remove_item"
        if extracted.intent == "checkout":
            return "preview_order"
        if extracted.intent == "confirm_order":
            return "confirm_order"
        if extracted.intent == "reject_confirmation":
            return "reject_confirmation"
        if extracted.intent == "track_order":
            return "track_order"
        if extracted.intent == "cancel_order":
            return "cancel_order_request"
    intent = state.get("current_intent")
    if entering_status == "awaiting_cancel_confirm" and intent in (
        "confirm_order",
        "reject_confirmation",
    ):
        return "confirm_cancel_order"
    if intent == "discover_restaurants":
        return "discover_restaurants"
    if intent == "browse_menu":
        return "discover_menu"
    if intent == "dish_info":
        return "dish_info"
    if intent == "view_cart":
        return "view_cart"
    if intent == "add_to_cart":
        return "add_to_cart"
    if intent == "checkout":
        return "preview_order"
    if intent == "confirm_order":
        return "confirm_order"
    if intent == "reject_confirmation":
        return "reject_confirmation"
    if intent == "track_order":
        return "track_order"
    if intent == "cancel_order":
        return "cancel_order_request"
    return END


async def _discover_restaurants_node(
    state: AgentState,
    config: RunnableConfig,
) -> dict[str, Any]:
    configurable = config.get("configurable") or {}
    scratch = configurable.get("_turn_scratch") or {}
    intent: ExtractedIntent = scratch["intent"]
    profile = state.get("user_profile")
    constraints: EffectiveConstraints = resolve_effective_constraints(intent, profile)

    if constraints.diet_conflict_message:
        return {
            "workflow_status": "completed",
            "messages": [AIMessage(content=constraints.diet_conflict_message)],
        }

    # Resolve positional selections (e.g. "actually choose the second restaurant")
    # strictly against the current candidate list without issuing a redundant search.
    candidates = state.get("restaurant_candidates") or []
    prev_selected = state.get("selected_restaurant")
    pos_match, pos_clarify, is_positional = _resolve_positional_restaurant(intent, candidates)
    if is_positional:
        if pos_clarify or pos_match is None:
            return {
                "workflow_status": "awaiting_clarification",
                "messages": [
                    AIMessage(content=pos_clarify or "Which restaurant would you like?")
                ],
            }
        prev_id = str(prev_selected.get("id", "")).upper() if prev_selected else ""
        next_id = str(pos_match.get("id", "")).upper()
        updates: dict[str, Any] = {
            "selected_restaurant": pos_match,
            "workflow_status": _status_after_readonly_turn(configurable, state),
            "messages": [
                AIMessage(
                    content=(
                        f"Selected {pos_match.get('name')} ({pos_match.get('id')})"
                        + (f" in {pos_match.get('city')}" if pos_match.get("city") else "")
                        + ". Ask me to show its menu whenever you're ready."
                    )
                )
            ],
        }
        if prev_id != next_id:
            updates["menu_results"] = []
        return updates

    if not constraints.city and not intent.restaurant_query:
        return {
            "workflow_status": "awaiting_clarification",
            "messages": [
                AIMessage(content="Which city would you like me to search restaurants in?")
            ],
        }

    args: dict[str, Any] = {"limit": 10, "offset": 0}
    if constraints.city:
        args["city"] = constraints.city
    if constraints.cuisine:
        args["cuisine"] = constraints.cuisine
    if intent.restaurant_query:
        args["q"] = intent.restaurant_query

    try:
        async with _build_mcp_client(configurable) as client:
            payload = await client.invoke_tool("search_restaurants", args)
    except MCPAuthenticationError:
        raise
    except MCPClientError as exc:
        return {
            "workflow_status": "failed",
            "tool_errors": [_error_record("search_restaurants", exc)],
            "messages": [AIMessage(content=_friendly_mcp_error("search_restaurants", exc))],
        }

    raw_items = list(payload.get("items") or [])
    safe_items = sanitize_restaurants(raw_items)
    response_text = format_restaurant_response(safe_items, constraints)

    if not safe_items:
        # Preserve prior restaurant candidates on a zero-result search.
        return {
            "workflow_status": _status_after_readonly_turn(configurable, state),
            "messages": [AIMessage(content=response_text)],
        }

    # Clear stale selected_restaurant and menu_results when multiple new candidates
    # are returned or when switching to a different single restaurant.
    selected = safe_items[0] if len(safe_items) == 1 else None
    prev_id = str(prev_selected.get("id", "")).upper() if prev_selected else ""
    next_id = str(selected.get("id", "")).upper() if selected else ""
    updates_out: dict[str, Any] = {
        "restaurant_candidates": safe_items,
        "selected_restaurant": selected,
        "workflow_status": _status_after_readonly_turn(configurable, state),
        "messages": [AIMessage(content=response_text)],
    }
    if selected is None or prev_id != next_id:
        updates_out["menu_results"] = []
    return updates_out


async def _discover_menu_node(
    state: AgentState,
    config: RunnableConfig,
) -> dict[str, Any]:
    configurable = config.get("configurable") or {}
    scratch = configurable.get("_turn_scratch") or {}
    intent: ExtractedIntent = scratch["intent"]
    profile = state.get("user_profile")
    prior_menu = state.get("menu_results") or []
    constraints: EffectiveConstraints = resolve_effective_constraints(
        intent, profile, prior_menu=prior_menu
    )

    if constraints.diet_conflict_message:
        return {
            "workflow_status": "completed",
            "messages": [AIMessage(content=constraints.diet_conflict_message)],
        }

    target, clarify_q = _select_restaurant_for_menu(intent, state)
    if clarify_q:
        return {
            "workflow_status": "awaiting_clarification",
            "messages": [AIMessage(content=clarify_q)],
        }

    try:
        async with _build_mcp_client(configurable) as client:
            # If user named a restaurant not yet in state, look it up via search_restaurants first.
            if target is None and intent.restaurant_query:
                search_args: dict[str, Any] = {"q": intent.restaurant_query, "limit": 5}
                if constraints.city:
                    search_args["city"] = constraints.city
                search_payload = await client.invoke_tool("search_restaurants", search_args)
                found = sanitize_restaurants(list(search_payload.get("items") or []))
                if not found:
                    return {
                        "workflow_status": "completed",
                        "messages": [
                            AIMessage(
                                content=f"I couldn't find an active restaurant matching '{intent.restaurant_query}'."
                            )
                        ],
                    }
                if len(found) > 1:
                    names = ", ".join(f"{r.get('name')} ({r.get('id')})" for r in found[:10])
                    return {
                        "restaurant_candidates": found,
                        "selected_restaurant": None,
                        "workflow_status": "awaiting_clarification",
                        "messages": [
                            AIMessage(content=f"I found multiple matches — which restaurant's menu would you like: {names}?")
                        ],
                    }
                target = found[0]

            # If still no restaurant selected (e.g., "I am allergic to peanuts. Find suitable dishes."),
            # discover restaurants in the user's city and pick the top open match (or clarify if no city).
            if target is None:
                if not constraints.city:
                    return {
                        "workflow_status": "awaiting_clarification",
                        "messages": [
                            AIMessage(content="Which city or restaurant should I check dishes for?")
                        ],
                    }
                search_args = {"city": constraints.city, "is_open": True, "limit": 5}
                if constraints.cuisine:
                    search_args["cuisine"] = constraints.cuisine
                search_payload = await client.invoke_tool("search_restaurants", search_args)
                found = sanitize_restaurants(list(search_payload.get("items") or []))
                if not found:
                    return {
                        "workflow_status": "completed",
                        "messages": [
                            AIMessage(
                                content=f"I couldn't find any open restaurants in {constraints.city} to browse dishes."
                            )
                        ],
                    }
                target = found[0]

            menu_args: dict[str, Any] = {
                "restaurant_id": str(target["id"]),
                "limit": 20,
                "offset": 0,
            }
            if constraints.veg_type is not None:
                menu_args["veg_type"] = constraints.veg_type
            if constraints.jain_friendly is not None:
                menu_args["jain_friendly"] = constraints.jain_friendly
            if constraints.exclude_allergens:
                menu_args["exclude_allergen"] = constraints.exclude_allergens
            if constraints.min_spice is not None:
                menu_args["min_spice"] = constraints.min_spice
            if constraints.max_spice is not None:
                menu_args["max_spice"] = constraints.max_spice
            if constraints.max_price is not None:
                menu_args["max_price"] = constraints.max_price
            if intent.dish_query:
                menu_args["q"] = intent.dish_query
            if constraints.max_eta_minutes is not None:
                menu_args["sort_by"] = "prep_minutes"
                menu_args["sort_order"] = "asc"

            menu_payload = await client.invoke_tool("get_menu", menu_args)
    except MCPAuthenticationError:
        raise
    except MCPClientError as exc:
        prev_selected = state.get("selected_restaurant")
        prev_id = str(prev_selected.get("id", "")).upper() if prev_selected else ""
        target_id = str(target.get("id", "")).upper()
        err_updates: dict[str, Any] = {
            "workflow_status": "failed",
            "tool_errors": [_error_record("get_menu", exc)],
            "messages": [AIMessage(content=_friendly_mcp_error("get_menu", exc))],
        }
        if prev_id != target_id:
            err_updates["menu_results"] = []
        return err_updates

    raw_dishes = list(menu_payload.get("items") or [])
    safe_dishes = validate_menu_items(
        raw_dishes,
        profile=profile,
        constraints=constraints,
        requested_diet=intent.diet_preference,
    )
    response_text = format_menu_response(
        str(target.get("name", target.get("id"))),
        safe_dishes,
        constraints,
    )

    return {
        "selected_restaurant": target,
        "menu_results": safe_dishes,
        "workflow_status": _status_after_readonly_turn(configurable, state),
        "messages": [AIMessage(content=response_text)],
    }


async def _dish_info_node(
    state: AgentState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """Answer read-only questions strictly from verified current `menu_results`."""
    configurable = config.get("configurable") or {}
    scratch = configurable.get("_turn_scratch") or {}
    intent: ExtractedIntent = scratch["intent"]
    selected_restaurant = state.get("selected_restaurant")
    selected_rest_id = (
        str(selected_restaurant["id"])
        if selected_restaurant and selected_restaurant.get("id")
        else None
    )
    dish, clarify_msg = resolve_dish_from_menu(
        menu_results=list(state.get("menu_results") or []),
        dish_id=intent.dish_id,
        dish_query=intent.dish_query,
        item_index=intent.item_index,
        refers_to_last_dish=intent.refers_to_last_dish,
        selected_restaurant_id=selected_rest_id,
    )
    if clarify_msg or dish is None:
        return {
            "workflow_status": "awaiting_clarification",
            "messages": [AIMessage(content=clarify_msg or "Which dish would you like to check?")],
        }
    return {
        "workflow_status": _status_after_readonly_turn(configurable, state),
        "messages": [
            AIMessage(
                content=format_dish_info_response(
                    dish, restaurant=selected_restaurant
                )
            )
        ],
    }


# ---------------------------------------------------------------------------
# Phase 6.5 Cart & Checkout Preview Nodes (NEVER calls `place_order`!)
# ---------------------------------------------------------------------------


def _get_vault_session_provider(configurable: dict[str, Any]):
    provider = configurable.get("db_session_provider")
    if provider is not None:
        return provider
    return make_db_session_provider()


async def _run_vault_db(
    session_provider,
    fn: Callable[[Any], _T],
) -> _T:
    """Execute one short-lived synchronous DB unit of work on AnyIO's worker thread."""

    def _work() -> _T:
        with session_provider() as db_session:
            return fn(db_session)

    return await anyio.to_thread.run_sync(_work)


def _is_cart_response_payload(payload: Any) -> bool:
    """Return True when an MCP `add_to_cart` response already carries an authoritative cart."""
    return (
        isinstance(payload, dict)
        and isinstance(payload.get("items"), list)
        and isinstance(payload.get("version"), int)
    )


async def _view_cart_node(
    state: AgentState,
    config: RunnableConfig,
) -> dict[str, Any]:
    configurable = config.get("configurable") or {}
    try:
        async with _build_mcp_client(configurable) as client:
            cart = await client.invoke_tool("view_cart", {})
    except MCPAuthenticationError:
        raise
    except MCPClientError as exc:
        return {
            "workflow_status": "failed",
            "tool_errors": [_error_record("view_cart", exc)],
            "messages": [AIMessage(content=_friendly_mcp_error("view_cart", exc))],
        }

    return {
        "cart_snapshot": cart,
        "workflow_status": _status_after_readonly_turn(configurable, state),
        "messages": [AIMessage(content=format_cart_response(cart))],
    }


async def _add_to_cart_node(
    state: AgentState,
    config: RunnableConfig,
) -> dict[str, Any]:
    configurable = config.get("configurable") or {}
    scratch = configurable.get("_turn_scratch") or {}
    intent: ExtractedIntent = scratch["intent"]
    profile = state.get("user_profile")
    menu_results = list(state.get("menu_results") or [])
    selected_restaurant = state.get("selected_restaurant")

    # Normalize single or multi-item request into list[CartItemIntent]
    specs: list[CartItemIntent] = list(intent.items or [])
    if not specs:
        specs = [
            CartItemIntent(
                dish_id=intent.dish_id,
                dish_query=intent.dish_query,
                item_index=intent.item_index,
                quantity=intent.quantity if intent.quantity is not None else 1,
            )
        ]

    # Resolve all dishes strictly from verified menu_results scoped to the active restaurant.
    selected_rest_id = (
        str(selected_restaurant["id"])
        if selected_restaurant and selected_restaurant.get("id")
        else None
    )
    use_last_dish = not bool(intent.items) and intent.refers_to_last_dish
    resolved_pairs: list[tuple[dict[str, Any], int]] = []
    for spec in specs:
        dish, clarify_msg = resolve_dish_from_menu(
            menu_results=menu_results,
            dish_id=spec.dish_id,
            dish_query=spec.dish_query,
            item_index=spec.item_index,
            refers_to_last_dish=use_last_dish,
            selected_restaurant_id=selected_rest_id,
        )
        if clarify_msg or dish is None:
            return {
                "workflow_status": "awaiting_clarification",
                "messages": [AIMessage(content=clarify_msg or "Which dish would you like to add?")],
            }
        resolved_pairs.append((dish, spec.quantity))

    # GAP-013 hardening: refuse cart mutations while an order confirmation is
    # actively leased or awaiting reconciliation (state-level + DB vault check).
    entering_status = scratch.get("entering_status", state.get("workflow_status", "idle"))
    if entering_status == "awaiting_reconciliation":
        return {
            "workflow_status": "awaiting_reconciliation",
            "messages": [
                AIMessage(
                    content=(
                        "An order attempt in this conversation requires reconciliation. "
                        "Please wait or reply \"Confirm\" to check its status before modifying your cart."
                    )
                )
            ],
        }
    if configurable.get("db_session_provider") is not None:
        session_provider = _get_vault_session_provider(configurable)
        active_vault = await _run_vault_db(
            session_provider,
            lambda db_session: get_latest_pending_preview(
                db_session,
                conversation_id=UUID(state["conversation_id"]),
                user_id=UUID(state["user_id"]),
                statuses=("leased", "reconciliation_required"),
            ),
        )
        if active_vault is not None and getattr(active_vault, "status", None) in (
            "leased",
            "reconciliation_required",
        ):
            return {
                "workflow_status": "awaiting_reconciliation",
                "messages": [
                    AIMessage(
                        content=(
                            "An order attempt in this conversation is currently in progress or "
                            "requires reconciliation. Please wait before modifying your cart."
                        )
                    )
                ],
            }

    added_summaries: list[str] = []
    all_warnings: list[str] = []
    tool_errors: list[ToolErrorRecord] = []

    try:
        async with _build_mcp_client(configurable) as client:
            current_cart = await client.invoke_tool("view_cart", {})
            for dish, qty in resolved_pairs:
                block_msg, warnings = validate_dish_before_add(
                    dish=dish,
                    quantity=qty,
                    profile=profile,
                    selected_restaurant=selected_restaurant,
                    current_cart=current_cart,
                )
                if block_msg:
                    return {
                        "cart_snapshot": current_cart,
                        "workflow_status": "completed",
                        "messages": [AIMessage(content=block_msg)],
                    }
                all_warnings.extend(warnings)

                add_args: dict[str, Any] = {
                    "dish_id": str(dish["id"]),
                    "quantity": qty,
                }
                version = current_cart.get("version")
                if isinstance(version, int) and version >= 1:
                    add_args["expected_version"] = version

                try:
                    updated_cart = await client.invoke_tool("add_to_cart", add_args)
                except MCPAuthenticationError:
                    raise
                except MCPConnectionError as exc:
                    # NEVER retry ambiguous write! Attempt a safe read-only view_cart refresh.
                    tool_errors.append(_error_record("add_to_cart", exc))
                    refreshed = current_cart
                    try:
                        refreshed = await client.invoke_tool("view_cart", {})
                    except MCPClientError:
                        pass
                    return {
                        "cart_snapshot": refreshed,
                        "tool_errors": tool_errors,
                        "workflow_status": "failed",
                        "messages": [
                            AIMessage(
                                content=format_cart_response(
                                    refreshed,
                                    header=_friendly_mcp_error("add_to_cart", exc),
                                )
                            )
                        ],
                    }
                except MCPToolError as exc:
                    tool_errors.append(_error_record("add_to_cart", exc))
                    return {
                        "cart_snapshot": current_cart,
                        "tool_errors": tool_errors,
                        "workflow_status": "failed",
                        "messages": [AIMessage(content=_friendly_mcp_error("add_to_cart", exc))],
                    }

                added_summaries.append(f"{qty}× {dish.get('name')} ({dish.get('id')})")
                # Reuse authoritative CartResponse from `add_to_cart` directly when present,
                # avoiding a redundant post-write `view_cart` MCP round-trip.
                if _is_cart_response_payload(updated_cart):
                    current_cart = updated_cart
                else:
                    current_cart = await client.invoke_tool("view_cart", {})
    except MCPAuthenticationError:
        raise
    except MCPClientError as exc:
        return {
            "workflow_status": "failed",
            "tool_errors": [_error_record("view_cart", exc)],
            "messages": [AIMessage(content=_friendly_mcp_error("view_cart", exc))],
        }

    header = f"Added {', '.join(added_summaries)} to your cart."
    # Any successful cart mutation supersedes older `available` previews so a
    # stale confirmation can never authorize an outdated cart.
    session_provider = _get_vault_session_provider(configurable)
    try:
        await _run_vault_db(
            session_provider,
            lambda db_session: supersede_pending_previews_for_conversation(
                db_session,
                conversation_id=UUID(state["conversation_id"]),
                user_id=UUID(state["user_id"]),
            ),
        )
    except Exception as exc:
        logger.warning(
            "Failed to supersede pending previews after add_to_cart (error_type=%s).",
            type(exc).__name__,
        )
        tool_errors.append(
            {
                "tool": "preview_vault",
                "code": "PREVIEW_SUPERSEDE_FAILED",
                "message": "Unable to invalidate an earlier pending preview automatically.",
                "details": {},
            }
        )
    return {
        "cart_snapshot": current_cart,
        "checkout_preview": None,
        "pending_confirmation": None,
        "tool_errors": tool_errors,
        "workflow_status": "completed",
        "messages": [
            AIMessage(content=format_cart_response(current_cart, header=header, warnings=all_warnings))
        ],
    }


async def _update_quantity_node(
    state: AgentState,
    config: RunnableConfig,
) -> dict[str, Any]:
    configurable = config.get("configurable") or {}
    scratch = configurable.get("_turn_scratch") or {}
    intent: ExtractedIntent = scratch["intent"]
    profile = state.get("user_profile")
    target_qty = intent.target_quantity if intent.target_quantity is not None else intent.quantity

    if target_qty is None:
        return {
            "workflow_status": "awaiting_clarification",
            "messages": [AIMessage(content="What quantity would you like for that item?")],
        }

    entering_status = scratch.get("entering_status", state.get("workflow_status", "idle"))
    if entering_status == "awaiting_reconciliation":
        return {
            "workflow_status": "awaiting_reconciliation",
            "messages": [
                AIMessage(
                    content=(
                        "An order attempt in this conversation requires reconciliation. "
                        "Please wait or reply \"Confirm\" to check its status before modifying your cart."
                    )
                )
            ],
        }

    if configurable.get("db_session_provider") is not None:
        session_provider = _get_vault_session_provider(configurable)
        active_vault = await _run_vault_db(
            session_provider,
            lambda db_session: get_latest_pending_preview(
                db_session,
                conversation_id=UUID(state["conversation_id"]),
                user_id=UUID(state["user_id"]),
                statuses=("leased", "reconciliation_required"),
            ),
        )
        if active_vault is not None and getattr(active_vault, "status", None) in (
            "leased",
            "reconciliation_required",
        ):
            return {
                "workflow_status": "awaiting_reconciliation",
                "messages": [
                    AIMessage(
                        content=(
                            "An order attempt in this conversation is currently in progress or "
                            "requires reconciliation. Please wait before modifying your cart."
                        )
                    )
                ],
            }

    try:
        async with _build_mcp_client(configurable) as client:
            current_cart = await client.invoke_tool("view_cart", {})
            cart_item, clarify_msg = resolve_cart_item_for_quantity_change(
                cart_items=list(current_cart.get("items") or []),
                dish_id=intent.dish_id,
                dish_query=intent.dish_query,
                item_index=intent.item_index,
            )
            if clarify_msg or cart_item is None:
                return {
                    "cart_snapshot": current_cart,
                    "workflow_status": "awaiting_clarification",
                    "messages": [AIMessage(content=clarify_msg or "Which cart item should I update?")],
                }

            current_qty = int(cart_item.get("quantity", 0))
            if target_qty == current_qty:
                return {
                    "cart_snapshot": current_cart,
                    "workflow_status": "completed",
                    "messages": [
                        AIMessage(
                            content=format_cart_response(
                                current_cart,
                                header=f"{cart_item.get('dish_name')} is already at quantity {current_qty}.",
                            )
                        )
                    ],
                }
            if target_qty < current_qty:
                return {
                    "cart_snapshot": current_cart,
                    "workflow_status": "completed",
                    "messages": [
                        AIMessage(
                            content=(
                                "Reducing item quantity isn't supported through the current MCP tool set "
                                "(only increasing via `add_to_cart` is available). Please use the cart API "
                                "`PUT /api/cart/items/{item_id}` to lower the quantity."
                            )
                        )
                    ],
                }

            delta = target_qty - current_qty
            dish_like = {
                "id": cart_item.get("dish_id"),
                "restaurant_id": current_cart.get("restaurant_id"),
                "name": cart_item.get("dish_name"),
                "veg_type": cart_item.get("veg_type"),
                "jain_friendly": cart_item.get("jain_friendly"),
                "allergens": cart_item.get("allergens") or [],
                "price": cart_item.get("unit_price"),
            }
            block_msg, warnings = validate_dish_before_add(
                dish=dish_like,
                quantity=delta,
                profile=profile,
                selected_restaurant=None,
                current_cart=current_cart,
            )
            if block_msg:
                return {
                    "cart_snapshot": current_cart,
                    "workflow_status": "completed",
                    "messages": [AIMessage(content=block_msg)],
                }

            add_args: dict[str, Any] = {
                "dish_id": str(cart_item["dish_id"]),
                "quantity": delta,
            }
            version = current_cart.get("version")
            if isinstance(version, int) and version >= 1:
                add_args["expected_version"] = version

            try:
                updated_cart = await client.invoke_tool("add_to_cart", add_args)
            except MCPAuthenticationError:
                raise
            except MCPConnectionError as exc:
                refreshed = current_cart
                try:
                    refreshed = await client.invoke_tool("view_cart", {})
                except MCPClientError:
                    pass
                return {
                    "cart_snapshot": refreshed,
                    "tool_errors": [_error_record("add_to_cart", exc)],
                    "workflow_status": "failed",
                    "messages": [
                        AIMessage(
                            content=format_cart_response(
                                refreshed,
                                header=_friendly_mcp_error("add_to_cart", exc),
                            )
                        )
                    ],
                }

            refreshed = (
                updated_cart
                if _is_cart_response_payload(updated_cart)
                else await client.invoke_tool("view_cart", {})
            )
    except MCPAuthenticationError:
        raise
    except MCPClientError as exc:
        return {
            "workflow_status": "failed",
            "tool_errors": [_error_record("add_to_cart", exc)],
            "messages": [AIMessage(content=_friendly_mcp_error("add_to_cart", exc))],
        }

    # Increasing quantity mutates the cart and supersedes older `available` previews.
    session_provider = _get_vault_session_provider(configurable)
    tool_errors: list[ToolErrorRecord] = []
    try:
        await _run_vault_db(
            session_provider,
            lambda db_session: supersede_pending_previews_for_conversation(
                db_session,
                conversation_id=UUID(state["conversation_id"]),
                user_id=UUID(state["user_id"]),
            ),
        )
    except Exception as exc:
        logger.warning(
            "Failed to supersede pending previews after update_quantity (error_type=%s).",
            type(exc).__name__,
        )
        tool_errors.append(
            {
                "tool": "preview_vault",
                "code": "PREVIEW_SUPERSEDE_FAILED",
                "message": "Unable to invalidate an earlier pending preview automatically.",
                "details": {},
            }
        )
    return {
        "cart_snapshot": refreshed,
        "checkout_preview": None,
        "pending_confirmation": None,
        "tool_errors": tool_errors,
        "workflow_status": "completed",
        "messages": [
            AIMessage(
                content=format_cart_response(
                    refreshed,
                    header=f"Updated {cart_item.get('dish_name')} to quantity {target_qty}.",
                    warnings=warnings,
                )
            )
        ],
    }


async def _remove_item_node(
    state: AgentState,
    config: RunnableConfig,
) -> dict[str, Any]:
    configurable = config.get("configurable") or {}
    return {
        "workflow_status": _status_after_readonly_turn(configurable, state),
        "messages": [
            AIMessage(
                content=(
                    "Removing items from the cart isn't supported through the current MCP tool set "
                    "(available MCP cart tools are `view_cart` and `add_to_cart`). "
                    "You can remove an item via `DELETE /api/cart/items/{item_id}` or clear the cart "
                    "via `DELETE /api/cart`."
                )
            )
        ],
    }


async def _preview_order_node(
    state: AgentState,
    config: RunnableConfig,
) -> dict[str, Any]:
    configurable = config.get("configurable") or {}
    scratch = configurable.get("_turn_scratch") or {}
    intent: ExtractedIntent = scratch["intent"]
    encryption_key = configurable.get("secret_encryption_key")
    if encryption_key is None:
        encryption_key = get_agent_config().secret_encryption_key

    session_provider = _get_vault_session_provider(configurable)
    user_uuid = UUID(state["user_id"])
    conv_uuid = UUID(state["conversation_id"])

    # Do not generate a competing preview while an earlier order attempt is
    # actively leased or awaiting reconciliation.
    active_vault = await _run_vault_db(
        session_provider,
        lambda db_session: get_latest_pending_preview(
            db_session,
            conversation_id=conv_uuid,
            user_id=user_uuid,
            statuses=("leased", "reconciliation_required"),
        ),
    )
    if active_vault is not None:
        return {
            "workflow_status": "awaiting_reconciliation",
            "messages": [
                AIMessage(
                    content=(
                        "A previous order attempt in this conversation is still in progress "
                        "or requires reconciliation. Please wait or reply \"Confirm\" to "
                        "check its status before creating a new preview."
                    )
                )
            ],
        }

    # Prevent LLM-hallucinated or prompt-injected delivery address overrides:
    # only forward an override if it contains no injection pattern AND appears
    # verbatim (case-insensitive) inside the authenticated user's raw message.
    requested_address = intent.delivery_address
    if requested_address is not None:
        raw_user_text = _latest_user_message(state)
        if contains_injection_pattern(requested_address) or (
            requested_address.strip().lower() not in raw_user_text.lower()
        ):
            return {
                "workflow_status": "awaiting_clarification",
                "messages": [
                    AIMessage(
                        content=(
                            "I did not apply that delivery address override because it wasn't "
                            "explicitly entered in your message. Please specify the exact delivery "
                            "address you'd like to use, or request a checkout preview without an override."
                        )
                    )
                ],
            }

    try:
        async with _build_mcp_client(configurable) as client:
            # Read authoritative cart first before creating a preview.
            current_cart = await client.invoke_tool("view_cart", {})
            if not (current_cart.get("items") or []):
                return {
                    "cart_snapshot": current_cart,
                    "workflow_status": "completed",
                    "messages": [
                        AIMessage(
                            content="Your cart is currently empty. Add at least one dish before requesting a checkout preview."
                        )
                    ],
                }
            preview_result = await client.invoke_preview_order(
                delivery_address=requested_address,
            )
    except MCPAuthenticationError:
        raise
    except MCPClientError as exc:
        return {
            "workflow_status": "failed",
            "tool_errors": [_error_record("preview_order", exc)],
            "messages": [AIMessage(content=_friendly_mcp_error("preview_order", exc))],
        }

    # Persist encrypted checkout tokens ONLY inside `agent_pending_previews` vault.
    # NEVER place confirmation_token or high_value_confirmation_token in AgentState,
    # messages, checkpoints, logs, or API responses!
    public_preview = dict(preview_result.public_preview)
    if isinstance(public_preview.get("restaurant_name"), str):
        public_preview["restaurant_name"] = sanitize_catalog_label(
            public_preview["restaurant_name"],
            fallback="[Restaurant name omitted for safety]",
        )
    if isinstance(public_preview.get("items"), list):
        safe_items = []
        for entry in public_preview["items"]:
            if isinstance(entry, dict):
                copy = dict(entry)
                if isinstance(copy.get("dish_name"), str):
                    copy["dish_name"] = sanitize_catalog_label(copy["dish_name"])
                safe_items.append(copy)
        public_preview["items"] = safe_items
    if public_preview.get("requires_high_value_confirm") is True:
        public_preview["confirmation_message"] = (
            f"Order total ({preview_result.secrets.total_amount:.2f} INR) exceeds 2000.00 INR. "
            "Explicit user confirmation in a separate turn is required before placing the order."
        )
    preview_uuid = UUID(preview_result.secrets.preview_id)
    is_high_value = bool(public_preview.get("requires_high_value_confirm", False))
    new_status = "awaiting_high_value_confirm" if is_high_value else "awaiting_order_confirm"

    parsed_expires = (
        datetime.fromisoformat(preview_result.secrets.expires_at.replace("Z", "+00:00"))
        if preview_result.secrets.expires_at
        else None
    )

    def _persist_preview(db_session) -> None:
        # Supersede any prior `available` preview for this conversation first.
        supersede_pending_previews_for_conversation(
            db_session,
            conversation_id=conv_uuid,
            user_id=user_uuid,
            exclude_preview_id=preview_uuid,
        )
        store_pending_preview_secret(
            db_session,
            conversation_id=conv_uuid,
            user_id=user_uuid,
            preview_id=preview_uuid,
            confirmation_token=preview_result.secrets.confirmation_token,
            high_value_confirmation_token=preview_result.secrets.high_value_confirmation_token,
            total_amount=preview_result.secrets.total_amount,
            encryption_key=encryption_key,
            expires_at=parsed_expires,
        )
        update_conversation_status(
            db_session,
            conversation_id=conv_uuid,
            user_id=user_uuid,
            status="awaiting_confirmation",
        )

    try:
        await _run_vault_db(session_provider, _persist_preview)
    except SecretVaultConfigError as exc:
        return {
            "cart_snapshot": current_cart,
            "workflow_status": "failed",
            "tool_errors": [
                {
                    "tool": "preview_vault",
                    "code": exc.code,
                    "message": "Preview secret vault is not configured; checkout preview cannot be stored safely.",
                    "details": {},
                }
            ],
            "messages": [
                AIMessage(
                    content=(
                        "Checkout preview could not be saved securely because the preview secret "
                        "vault is not configured. No order has been placed."
                    )
                )
            ],
        }

    pending: PendingConfirmation = {
        "kind": "high_value_order" if is_high_value else "normal_order",
        "preview_id": preview_result.secrets.preview_id,
        "order_id": None,
        "total_amount": float(preview_result.secrets.total_amount),
        "expires_at": preview_result.secrets.expires_at,
    }

    logger.info(
        "order_preview_created",
        extra={"event": "order_preview_created"},
    )
    return {
        "cart_snapshot": current_cart,
        "checkout_preview": public_preview,
        "pending_confirmation": pending,
        "workflow_status": new_status,
        "messages": [AIMessage(content=format_preview_response(public_preview))],
    }


# ---------------------------------------------------------------------------
# Phase 6.6 Explicit Confirmation, Rejection & Lease-Safe Order Placement
# ---------------------------------------------------------------------------


def _reconcile_order_from_db(
    session_provider,
    *,
    vault_id: UUID,
    user_uuid: UUID,
    conv_uuid: UUID,
    preview_uuid: UUID,
) -> dict[str, Any] | None:
    """Read-only reconciliation against `orders(preview_id, user_id)` (no MCP `list_orders`)."""
    with session_provider() as db_session:
        found_order = order_service.get_order_by_preview(db_session, user_uuid, preview_uuid)
        if found_order is None:
            return None
        reconcile_preview_secret_with_order(
            db_session,
            vault_id=vault_id,
            user_id=user_uuid,
            order_id=found_order.id,
        )
        update_conversation_status(
            db_session,
            conversation_id=conv_uuid,
            user_id=user_uuid,
            status="completed",
        )
        return sanitize_order_payload(found_order.model_dump(mode="json"))


async def _reconcile_order_async(
    session_provider,
    *,
    vault_id: UUID,
    user_uuid: UUID,
    conv_uuid: UUID,
    preview_uuid: UUID,
) -> dict[str, Any] | None:
    """Offload read-only order reconciliation to a worker thread."""
    return await anyio.to_thread.run_sync(
        lambda: _reconcile_order_from_db(
            session_provider,
            vault_id=vault_id,
            user_uuid=user_uuid,
            conv_uuid=conv_uuid,
            preview_uuid=preview_uuid,
        )
    )


async def _reject_confirmation_node(
    state: AgentState,
    config: RunnableConfig,
) -> dict[str, Any]:
    configurable = config.get("configurable") or {}
    session_provider = _get_vault_session_provider(configurable)
    user_uuid = UUID(state["user_id"])
    conv_uuid = UUID(state["conversation_id"])
    pending = state.get("pending_confirmation")
    target_preview_id: UUID | None = None
    if pending and pending.get("preview_id"):
        try:
            target_preview_id = UUID(str(pending["preview_id"]))
        except ValueError:
            target_preview_id = None

    def _cancel_preview(db_session) -> None:
        cancel_pending_preview_for_conversation(
            db_session,
            conversation_id=conv_uuid,
            user_id=user_uuid,
            preview_id=target_preview_id,
        )
        update_conversation_status(
            db_session,
            conversation_id=conv_uuid,
            user_id=user_uuid,
            status="active",
        )

    try:
        await _run_vault_db(session_provider, _cancel_preview)
    except (PreviewSecretLeasedError, PreviewSecretReconciliationRequiredError) as exc:
        return {
            "workflow_status": "awaiting_reconciliation",
            "tool_errors": [
                {
                    "tool": "preview_vault",
                    "code": exc.code,
                    "message": exc.message,
                    "details": {},
                }
            ],
            "messages": [
                AIMessage(
                    content=(
                        "An order attempt for this preview is already in progress or requires "
                        "reconciliation, so I cannot cancel the pending confirmation safely. "
                        "Reply \"Confirm\" to check its status."
                    )
                )
            ],
        }
    except (
        PreviewSecretNotFoundError,
        PreviewSecretExpiredError,
        PreviewSecretConsumedError,
        PreviewSecretCancelledError,
        PreviewSecretSupersededError,
    ):
        return {
            "checkout_preview": None,
            "pending_confirmation": None,
            "workflow_status": "completed",
            "messages": [
                AIMessage(
                    content="There is no active pending order confirmation to cancel. No order was placed."
                )
            ],
        }

    return {
        "checkout_preview": None,
        "pending_confirmation": None,
        "workflow_status": "completed",
        "messages": [
            AIMessage(
                content=(
                    "Okay, I have cancelled that pending checkout preview. No order was placed, "
                    "and your cart items are still saved."
                )
            )
        ],
    }


async def _confirm_order_node(
    state: AgentState,
    config: RunnableConfig,
) -> dict[str, Any]:
    configurable = config.get("configurable") or {}
    scratch = configurable.get("_turn_scratch") or {}
    entering_status = scratch.get("entering_status", state.get("workflow_status", "idle"))
    user_text = _latest_user_message(state)
    session_provider = _get_vault_session_provider(configurable)
    encryption_key = configurable.get("secret_encryption_key")
    if encryption_key is None:
        encryption_key = get_agent_config().secret_encryption_key
    user_uuid = UUID(state["user_id"])
    conv_uuid = UUID(state["conversation_id"])

    # 1. Enforce SEPARATE-TURN confirmation independently of LLM output.
    if entering_status not in (
        "awaiting_order_confirm",
        "awaiting_high_value_confirm",
        "awaiting_reconciliation",
    ):
        return {
            "workflow_status": "completed",
            "messages": [
                AIMessage(
                    content=(
                        "There is no checkout preview awaiting confirmation. Please request "
                        "a checkout preview first, then confirm in a separate message."
                    )
                )
            ],
        }

    # 2. Deterministically verify the RAW user message (never trust model booleans).
    decision = classify_confirmation_utterance(user_text)
    if decision == "negative":
        return await _reject_confirmation_node(state, config)
    if decision != "affirmative":
        msg = (
            "Your previous order attempt requires reconciliation. Reply \"Confirm\" to check its status."
            if entering_status == "awaiting_reconciliation"
            else (
                "I did not place your order because your reply wasn't an explicit confirmation. "
                "Reply \"Confirm\" (or \"Yes, place the order\") to proceed, or \"No\" to cancel."
            )
        )
        return {
            "workflow_status": entering_status,
            "messages": [AIMessage(content=msg)],
        }

    # 3. Inspect authoritative DB vault state BEFORE decrypting secrets or touching MCP.
    now_ts = datetime.now(UTC)

    def _load_latest_vault(db_session):
        row = get_latest_pending_preview(
            db_session,
            conversation_id=conv_uuid,
            user_id=user_uuid,
        )
        if row is None:
            return None
        return (
            row.id,
            row.preview_id,
            row.status,
            row.total_amount,
            to_utc(row.expires_at),
            to_utc(row.lease_expires_at) if row.lease_expires_at else None,
            row.encrypted_high_value_confirmation_token is not None,
        )

    latest_info = await _run_vault_db(session_provider, _load_latest_vault)
    if latest_info is None:
        return {
            "checkout_preview": None,
            "pending_confirmation": None,
            "workflow_status": "completed",
            "messages": [
                AIMessage(
                    content=(
                        "Your pending checkout preview is no longer active (it may have "
                        "expired, been cancelled, or been superseded). Please request a new "
                        "checkout preview before confirming."
                    )
                )
            ],
        }
    (
        vault_id,
        vault_preview_id,
        vault_status,
        vault_total,
        vault_expires_at,
        vault_lease_expires_at,
        has_hv_secret,
    ) = latest_info

    # 4. Handle in-flight / reconciliation-required entries safely (never re-lease or retry!).
    if vault_status in ("leased", "reconciliation_required"):
        reconciled = await _reconcile_order_async(
            session_provider,
            vault_id=vault_id,
            user_uuid=user_uuid,
            conv_uuid=conv_uuid,
            preview_uuid=vault_preview_id,
        )
        if reconciled is not None:
            return {
                "cart_snapshot": None,
                "checkout_preview": None,
                "pending_confirmation": None,
                "active_order": reconciled,
                "workflow_status": "completed",
                "messages": [
                    AIMessage(content=format_order_confirmation(reconciled, reconciled=True))
                ],
            }
        if vault_status == "leased" and vault_lease_expires_at and vault_lease_expires_at <= now_ts:
            await _run_vault_db(
                session_provider,
                lambda db_session: mark_stale_lease_for_reconciliation(
                    db_session,
                    vault_id=vault_id,
                    user_id=user_uuid,
                    now=now_ts,
                ),
            )
            return {
                "workflow_status": "awaiting_reconciliation",
                "messages": [
                    AIMessage(
                        content=(
                            "A previous order confirmation lease expired with an unknown outcome. "
                            "For your safety, this preview is blocked pending reconciliation and "
                            "will not be retried automatically."
                        )
                    )
                ],
            }
        if vault_status == "leased":
            return {
                "workflow_status": "awaiting_reconciliation",
                "messages": [
                    AIMessage(
                        content=(
                            "Your order confirmation is already being processed. Please wait "
                            "before trying again — I will not submit a duplicate order."
                        )
                    )
                ],
            }
        return {
            "workflow_status": "awaiting_reconciliation",
            "messages": [
                AIMessage(
                    content=(
                        "The outcome of your previous order attempt could not be confirmed yet "
                        "and requires reconciliation. I will not retry placing the order "
                        "automatically to avoid duplicates."
                    )
                )
            ],
        }

    # 5. Check preview expiry before attempting lease or MCP connection.
    if vault_expires_at <= now_ts:
        return {
            "checkout_preview": None,
            "pending_confirmation": None,
            "workflow_status": "completed",
            "messages": [
                AIMessage(
                    content="Your checkout preview has expired. Please create a new checkout preview before confirming."
                )
            ],
        }

    # 6. Verify exact binding between shown preview state and stored DB preview.
    binding_error = verify_preview_binding(
        pending_confirmation=state.get("pending_confirmation"),
        checkout_preview=state.get("checkout_preview"),
        vault_preview_id=str(vault_preview_id),
        vault_total_amount=vault_total,
        has_high_value_secret=has_hv_secret,
    )
    if binding_error is not None:
        return {
            "workflow_status": "failed",
            "tool_errors": [
                {
                    "tool": "preview_binding",
                    "code": "PREVIEW_BINDING_MISMATCH",
                    "message": binding_error,
                    "details": {},
                }
            ],
            "messages": [AIMessage(content=binding_error)],
        }

    # 7. Connect to MCP FIRST so handshake failures never acquire a lease or dispatch a write.
    try:
        client = _build_mcp_client(configurable)
        await client.__aenter__()
    except MCPAuthenticationError:
        raise
    except MCPClientError as exc:
        return {
            "workflow_status": entering_status,
            "tool_errors": [_error_record("place_order", exc)],
            "messages": [
                AIMessage(
                    content=(
                        "I couldn't reach the ordering service before submitting your order. "
                        "No order was placed; please try confirming again shortly."
                    )
                )
            ],
        }

    leased = None
    try:
        # 8. Atomically reserve `available -> leased` with exclusive fencing `lease_token`.
        try:
            leased = await _run_vault_db(
                session_provider,
                lambda db_session: lease_pending_preview_secret(
                    db_session,
                    conversation_id=conv_uuid,
                    user_id=user_uuid,
                    preview_id=vault_preview_id,
                    encryption_key=encryption_key,
                    now=now_ts,
                ),
            )
        except (SecretVaultConfigError, SecretVaultDecryptionError) as exc:
            return {
                "workflow_status": "failed",
                "tool_errors": [
                    {
                        "tool": "preview_vault",
                        "code": exc.code,
                        "message": "Unable to securely unlock checkout confirmation secrets.",
                        "details": {},
                    }
                ],
                "messages": [
                    AIMessage(
                        content=(
                            "I could not securely retrieve the checkout confirmation tokens. "
                            "No order was placed."
                        )
                    )
                ],
            }
        except PreviewSecretLeasedError:
            return {
                "workflow_status": "awaiting_reconciliation",
                "messages": [
                    AIMessage(
                        content=(
                            "Your order confirmation is already in progress. "
                            "I will not submit a duplicate order."
                        )
                    )
                ],
            }
        except PreviewSecretReconciliationRequiredError:
            return {
                "workflow_status": "awaiting_reconciliation",
                "messages": [
                    AIMessage(
                        content=(
                            "A previous order attempt requires reconciliation. "
                            "I will not retry placing it automatically."
                        )
                    )
                ],
            }
        except (
            PreviewSecretExpiredError,
            PreviewSecretConsumedError,
            PreviewSecretCancelledError,
            PreviewSecretSupersededError,
            PreviewSecretNotFoundError,
        ) as exc:
            return {
                "checkout_preview": None,
                "pending_confirmation": None,
                "workflow_status": "completed",
                "messages": [
                    AIMessage(
                        content=f"{exc.message} Please create a new checkout preview before confirming."
                    )
                ],
            }

        # Double-check required high-value token after decryption (fail closed!).
        if leased.total_amount > HIGH_VALUE_THRESHOLD and not leased.high_value_confirmation_token:
            await _run_vault_db(
                session_provider,
                lambda db_session: release_leased_preview_secret(
                    db_session,
                    vault_id=leased.id,
                    user_id=user_uuid,
                    lease_token=leased.lease_token,
                    reason_code="MISSING_HIGH_VALUE_TOKEN",
                ),
            )
            return {
                "workflow_status": "failed",
                "tool_errors": [
                    {
                        "tool": "preview_vault",
                        "code": "MISSING_HIGH_VALUE_TOKEN",
                        "message": "Required high-value confirmation token is missing.",
                        "details": {},
                    }
                ],
                "messages": [
                    AIMessage(
                        content=(
                            "The required high-value confirmation token is missing. "
                            "No order was placed; please create a new checkout preview."
                        )
                    )
                ],
            }

        # 9. Invoke MCP `place_order` EXACTLY ONCE (never retry on ambiguous write!).
        try:
            order_payload = await client.invoke_place_order(
                preview_id=str(leased.preview_id),
                confirmation_token=leased.confirmation_token,
                high_value_confirmation_token=leased.high_value_confirmation_token,
            )
        except MCPAuthenticationError:
            with anyio.CancelScope(shield=True):
                await _run_vault_db(
                    session_provider,
                    lambda db_session: release_leased_preview_secret(
                        db_session,
                        vault_id=leased.id,
                        user_id=user_uuid,
                        lease_token=leased.lease_token,
                        reason_code="AUTHENTICATION_FAILED",
                    ),
                )
            raise
        except MCPToolError as exc:
            if exc.code in PROVEN_NON_PLACEMENT_ERROR_CODES:
                clear_preview = exc.code in (
                    "PRICE_DRIFT",
                    "PREVIEW_EXPIRED",
                    "PREVIEW_NOT_FOUND",
                    "HIGH_VALUE_CONFIRMATION_REQUIRED",
                )
                if clear_preview:
                    def _cancel_lease_and_activate(db_session) -> None:
                        cancel_leased_preview_secret(
                            db_session,
                            vault_id=leased.id,
                            user_id=user_uuid,
                            lease_token=leased.lease_token,
                            reason_code=exc.code,
                        )
                        update_conversation_status(
                            db_session,
                            conversation_id=conv_uuid,
                            user_id=user_uuid,
                            status="active",
                        )

                    await _run_vault_db(session_provider, _cancel_lease_and_activate)
                else:
                    await _run_vault_db(
                        session_provider,
                        lambda db_session: release_leased_preview_secret(
                            db_session,
                            vault_id=leased.id,
                            user_id=user_uuid,
                            lease_token=leased.lease_token,
                            reason_code=exc.code,
                        ),
                    )
                return {
                    "checkout_preview": None if clear_preview else state.get("checkout_preview"),
                    "pending_confirmation": None if clear_preview else state.get("pending_confirmation"),
                    "workflow_status": "completed" if clear_preview else "failed",
                    "tool_errors": [_error_record("place_order", exc)],
                    "messages": [
                        AIMessage(
                            content=(
                                f"Your order was not placed: {exc.message} "
                                + ("Please request a new checkout preview." if clear_preview else "")
                            ).strip()
                        )
                    ],
                }

            # Unknown/ambiguous tool error (e.g., PREVIEW_ALREADY_USED, INTERNAL_TOOL_ERROR):
            # reconcile read-only first; NEVER release back to available!
            reconciled = await _reconcile_order_async(
                session_provider,
                vault_id=leased.id,
                user_uuid=user_uuid,
                conv_uuid=conv_uuid,
                preview_uuid=leased.preview_id,
            )
            if reconciled is not None:
                return {
                    "cart_snapshot": None,
                    "checkout_preview": None,
                    "pending_confirmation": None,
                    "active_order": reconciled,
                    "workflow_status": "completed",
                    "messages": [
                        AIMessage(content=format_order_confirmation(reconciled, reconciled=True))
                    ],
                }
            await _run_vault_db(
                session_provider,
                lambda db_session: mark_preview_reconciliation_required(
                    db_session,
                    vault_id=leased.id,
                    user_id=user_uuid,
                    lease_token=leased.lease_token,
                    reason_code=exc.code,
                ),
            )
            return {
                "workflow_status": "awaiting_reconciliation",
                "tool_errors": [_error_record("place_order", exc)],
                "messages": [
                    AIMessage(
                        content=(
                            "I could not confirm whether your order was placed due to an "
                            f"unexpected error ({exc.code}). I did not retry automatically; "
                            "this preview is blocked pending reconciliation."
                        )
                    )
                ],
            }
        except MCPConnectionError as exc:
            # Ambiguous transport failure (including lost response AFTER server commit!).
            reconciled = await _reconcile_order_async(
                session_provider,
                vault_id=leased.id,
                user_uuid=user_uuid,
                conv_uuid=conv_uuid,
                preview_uuid=leased.preview_id,
            )
            if reconciled is not None:
                return {
                    "cart_snapshot": None,
                    "checkout_preview": None,
                    "pending_confirmation": None,
                    "active_order": reconciled,
                    "workflow_status": "completed",
                    "messages": [
                        AIMessage(content=format_order_confirmation(reconciled, reconciled=True))
                    ],
                }
            await _run_vault_db(
                session_provider,
                lambda db_session: mark_preview_reconciliation_required(
                    db_session,
                    vault_id=leased.id,
                    user_id=user_uuid,
                    lease_token=leased.lease_token,
                    reason_code=exc.code,
                ),
            )
            return {
                "workflow_status": "awaiting_reconciliation",
                "tool_errors": [_error_record("place_order", exc)],
                "messages": [
                    AIMessage(
                        content=(
                            "The connection was interrupted while placing your order, so its "
                            "status could not be confirmed yet. I did not retry automatically "
                            "to avoid duplicate orders. This preview is blocked pending reconciliation."
                        )
                    )
                ],
            }
        except BaseException:
            # Fail closed on unexpected post-dispatch interruption/cancellation.
            with anyio.CancelScope(shield=True):
                await _run_vault_db(
                    session_provider,
                    lambda db_session: mark_preview_reconciliation_required(
                        db_session,
                        vault_id=leased.id,
                        user_id=user_uuid,
                        lease_token=leased.lease_token,
                        reason_code="UNEXPECTED_POST_DISPATCH_ERROR",
                    ),
                )
            raise

        # 10. Order definitively committed by backend! Finalize vault `leased -> consumed`.
        try:
            order_uuid = UUID(str(order_payload["id"]))
        except (KeyError, ValueError, TypeError):
            reconciled = await _reconcile_order_async(
                session_provider,
                vault_id=leased.id,
                user_uuid=user_uuid,
                conv_uuid=conv_uuid,
                preview_uuid=leased.preview_id,
            )
            if reconciled is not None:
                return {
                    "cart_snapshot": None,
                    "checkout_preview": None,
                    "pending_confirmation": None,
                    "active_order": reconciled,
                    "workflow_status": "completed",
                    "messages": [
                        AIMessage(content=format_order_confirmation(reconciled, reconciled=True))
                    ],
                }
            await _run_vault_db(
                session_provider,
                lambda db_session: mark_preview_reconciliation_required(
                    db_session,
                    vault_id=leased.id,
                    user_id=user_uuid,
                    lease_token=leased.lease_token,
                    reason_code="MALFORMED_ORDER_RESPONSE",
                ),
            )
            return {
                "workflow_status": "awaiting_reconciliation",
                "messages": [
                    AIMessage(
                        content=(
                            "Received an unexpected response after submitting your order. "
                            "Please check order status before trying again."
                        )
                    )
                ],
            }

        def _finalize_consumed(db_session) -> None:
            consume_leased_preview_secret(
                db_session,
                vault_id=leased.id,
                user_id=user_uuid,
                lease_token=leased.lease_token,
                order_id=order_uuid,
            )
            update_conversation_status(
                db_session,
                conversation_id=conv_uuid,
                user_id=user_uuid,
                status="completed",
            )

        await _run_vault_db(session_provider, _finalize_consumed)
        safe_order = sanitize_order_payload(order_payload)
        logger.info(
            "order_confirmation_outcome",
            extra={"event": "order_confirmation_outcome"},
        )

        return {
            "cart_snapshot": None,
            "checkout_preview": None,
            "pending_confirmation": None,
            "active_order": safe_order,
            "workflow_status": "completed",
            "messages": [AIMessage(content=format_order_confirmation(safe_order))],
        }
    finally:
        await client.__aexit__(None, None, None)


# ---------------------------------------------------------------------------
# GAP-003: Order Tracking & Separate-Turn Confirmed Order Cancellation
# ---------------------------------------------------------------------------


def _resolve_target_order_id(
    intent: ExtractedIntent | None,
    state: AgentState,
) -> tuple[str | None, str | None]:
    """Resolve and validate a target order UUID from intent or conversation state."""
    raw_id: str | None = None
    if intent is not None and intent.order_id:
        raw_id = intent.order_id.strip()
    elif state.get("pending_confirmation") and state["pending_confirmation"].get("order_id"):
        raw_id = str(state["pending_confirmation"]["order_id"]).strip()
    elif state.get("active_order"):
        active = state["active_order"]
        candidate = active.get("id") or active.get("order_id")
        if candidate:
            raw_id = str(candidate).strip()

    if not raw_id:
        return None, "Which order ID would you like me to check? Please provide the order UUID."
    try:
        return str(UUID(raw_id)), None
    except ValueError:
        return None, "That doesn't look like a valid order ID (UUID). Please double-check and try again."


async def _track_order_node(
    state: AgentState,
    config: RunnableConfig,
) -> dict[str, Any]:
    configurable = config.get("configurable") or {}
    scratch = configurable.get("_turn_scratch") or {}
    intent: ExtractedIntent | None = scratch.get("intent")
    order_id, clarify_msg = _resolve_target_order_id(intent, state)
    if clarify_msg or order_id is None:
        return {
            "workflow_status": _status_after_readonly_turn(configurable, state)
            if state.get("workflow_status")
            in (
                "awaiting_order_confirm",
                "awaiting_high_value_confirm",
                "awaiting_reconciliation",
                "awaiting_cancel_confirm",
            )
            else "awaiting_clarification",
            "messages": [AIMessage(content=clarify_msg or "Please provide your order ID.")],
        }

    try:
        async with _build_mcp_client(configurable) as client:
            tracking = await client.invoke_tool("track_order", {"order_id": order_id})
    except MCPAuthenticationError:
        raise
    except MCPClientError as exc:
        return {
            "workflow_status": _status_after_readonly_turn(configurable, state),
            "tool_errors": [_error_record("track_order", exc)],
            "messages": [AIMessage(content=_friendly_mcp_error("track_order", exc))],
        }

    safe_tracking = sanitize_order_payload(tracking)
    # Preserve rich `active_order` details if tracking refers to the same order.
    existing_active = state.get("active_order")
    updated_active = existing_active
    existing_id = (
        str(existing_active.get("id") or existing_active.get("order_id") or "")
        if isinstance(existing_active, dict)
        else ""
    )
    if existing_active is None or existing_id != order_id:
        updated_active = safe_tracking
    else:
        merged = sanitize_order_payload(existing_active)
        if safe_tracking.get("status") is not None:
            merged["status"] = safe_tracking["status"]
        updated_active = merged

    return {
        "active_order": updated_active,
        "workflow_status": _status_after_readonly_turn(configurable, state),
        "messages": [AIMessage(content=format_order_tracking(safe_tracking))],
    }


async def _cancel_order_request_node(
    state: AgentState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """Validate ownership & eligibility via `track_order`, then ask separate-turn confirmation."""
    configurable = config.get("configurable") or {}
    scratch = configurable.get("_turn_scratch") or {}
    intent: ExtractedIntent | None = scratch.get("intent")
    entering_status = scratch.get("entering_status", state.get("workflow_status", "idle"))
    if entering_status in (
        "awaiting_order_confirm",
        "awaiting_high_value_confirm",
        "awaiting_reconciliation",
    ):
        return {
            "workflow_status": entering_status,
            "messages": [
                AIMessage(
                    content=(
                        "Please finish or cancel your pending checkout preview confirmation "
                        "first before requesting cancellation of a placed order."
                    )
                )
            ],
        }

    order_id, clarify_msg = _resolve_target_order_id(intent, state)
    if clarify_msg or order_id is None:
        return {
            "workflow_status": "awaiting_clarification",
            "messages": [AIMessage(content=clarify_msg or "Which order would you like to cancel?")],
        }

    try:
        async with _build_mcp_client(configurable) as client:
            tracking = await client.invoke_tool("track_order", {"order_id": order_id})
    except MCPAuthenticationError:
        raise
    except MCPClientError as exc:
        return {
            "workflow_status": "failed",
            "tool_errors": [_error_record("track_order", exc)],
            "messages": [AIMessage(content=_friendly_mcp_error("track_order", exc))],
        }

    status_val = str(tracking.get("status") or "")
    if status_val == "cancelled":
        return {
            "pending_confirmation": None,
            "workflow_status": "completed",
            "messages": [AIMessage(content=f"Order {order_id} is already cancelled.")],
        }
    if not tracking.get("can_cancel"):
        return {
            "pending_confirmation": None,
            "workflow_status": "completed",
            "messages": [
                AIMessage(
                    content=(
                        f"Order {order_id} is currently '{status_val}' and can no longer be cancelled."
                    )
                )
            ],
        }

    session_provider = _get_vault_session_provider(configurable)
    user_uuid = UUID(state["user_id"])
    conv_uuid = UUID(state["conversation_id"])
    await _run_vault_db(
        session_provider,
        lambda db_session: update_conversation_status(
            db_session,
            conversation_id=conv_uuid,
            user_id=user_uuid,
            status="awaiting_confirmation",
        ),
    )

    pending: PendingConfirmation = {
        "kind": "cancel_order",
        "preview_id": None,
        "order_id": order_id,
        "total_amount": None,
        "expires_at": None,
    }
    return {
        "pending_confirmation": pending,
        "workflow_status": "awaiting_cancel_confirm",
        "messages": [
            AIMessage(
                content=(
                    f"Order {order_id} is currently '{status_val}' and eligible for cancellation. "
                    "Please reply \"Confirm\" (or \"Yes, cancel the order\") in a separate message "
                    "to cancel it, or \"No, keep my order\" to keep it."
                )
            )
        ],
    }


async def _confirm_cancel_order_node(
    state: AgentState,
    config: RunnableConfig,
) -> dict[str, Any]:
    """Execute MCP `cancel_order` ONLY after explicit separate-turn raw-utterance consent."""
    configurable = config.get("configurable") or {}
    scratch = configurable.get("_turn_scratch") or {}
    entering_status = scratch.get("entering_status", state.get("workflow_status", "idle"))
    user_text = _latest_user_message(state)
    session_provider = _get_vault_session_provider(configurable)
    user_uuid = UUID(state["user_id"])
    conv_uuid = UUID(state["conversation_id"])

    if entering_status != "awaiting_cancel_confirm":
        return {
            "workflow_status": "completed",
            "messages": [
                AIMessage(
                    content=(
                        "There is no order cancellation awaiting confirmation. Please ask "
                        "to cancel an order first, then confirm in a separate message."
                    )
                )
            ],
        }

    pending = state.get("pending_confirmation")
    order_id = str(pending.get("order_id") or "").strip() if pending else ""
    if not pending or pending.get("kind") != "cancel_order" or not order_id:
        return {
            "pending_confirmation": None,
            "workflow_status": "completed",
            "messages": [
                AIMessage(content="There is no pending order cancellation to confirm.")
            ],
        }

    decision = classify_cancel_confirmation_utterance(user_text)
    if decision == "negative":
        await _run_vault_db(
            session_provider,
            lambda db_session: update_conversation_status(
                db_session,
                conversation_id=conv_uuid,
                user_id=user_uuid,
                status="active",
            ),
        )
        return {
            "pending_confirmation": None,
            "workflow_status": "completed",
            "messages": [
                AIMessage(
                    content=f"Okay, I will not cancel order {order_id}. Your order remains active."
                )
            ],
        }
    if decision != "affirmative":
        return {
            "workflow_status": "awaiting_cancel_confirm",
            "messages": [
                AIMessage(
                    content=(
                        f"I did not cancel order {order_id} because your reply wasn't an explicit "
                        "confirmation. Reply \"Confirm\" (or \"Yes, cancel the order\") to cancel, "
                        "or \"No, keep my order\" to keep it."
                    )
                )
            ],
        }

    try:
        async with _build_mcp_client(configurable) as client:
            # Revalidate ownership & current eligibility immediately before cancelling.
            tracking = await client.invoke_tool("track_order", {"order_id": order_id})
            status_val = str(tracking.get("status") or "")
            if status_val == "cancelled":
                await _run_vault_db(
                    session_provider,
                    lambda db_session: update_conversation_status(
                        db_session,
                        conversation_id=conv_uuid,
                        user_id=user_uuid,
                        status="completed",
                    ),
                )
                return {
                    "pending_confirmation": None,
                    "workflow_status": "completed",
                    "messages": [AIMessage(content=f"Order {order_id} is already cancelled.")],
                }
            if not tracking.get("can_cancel"):
                await _run_vault_db(
                    session_provider,
                    lambda db_session: update_conversation_status(
                        db_session,
                        conversation_id=conv_uuid,
                        user_id=user_uuid,
                        status="active",
                    ),
                )
                return {
                    "pending_confirmation": None,
                    "workflow_status": "completed",
                    "messages": [
                        AIMessage(
                            content=(
                                f"Order {order_id} is now '{status_val}' and can no longer be cancelled."
                            )
                        )
                    ],
                }

            # Invoke `cancel_order` once with zero automatic retries.
            try:
                cancelled_payload = await client.invoke_tool(
                    "cancel_order",
                    {"order_id": order_id},
                )
            except MCPAuthenticationError:
                raise
            except MCPConnectionError as exc:
                # Re-check read-only status without retrying the write!
                rechecked = None
                try:
                    rechecked = await client.invoke_tool("track_order", {"order_id": order_id})
                except MCPClientError:
                    pass
                if rechecked and str(rechecked.get("status") or "") == "cancelled":
                    await _run_vault_db(
                        session_provider,
                        lambda db_session: update_conversation_status(
                            db_session,
                            conversation_id=conv_uuid,
                            user_id=user_uuid,
                            status="completed",
                        ),
                    )
                    return {
                        "pending_confirmation": None,
                        "workflow_status": "completed",
                        "messages": [
                            AIMessage(content=f"Order {order_id} has been cancelled.")
                        ],
                    }
                return {
                    "pending_confirmation": None,
                    "workflow_status": "failed",
                    "tool_errors": [_error_record("cancel_order", exc)],
                    "messages": [AIMessage(content=_friendly_mcp_error("cancel_order", exc))],
                }
    except MCPAuthenticationError:
        raise
    except MCPClientError as exc:
        await _run_vault_db(
            session_provider,
            lambda db_session: update_conversation_status(
                db_session,
                conversation_id=conv_uuid,
                user_id=user_uuid,
                status="active",
            ),
        )
        return {
            "pending_confirmation": None,
            "workflow_status": "failed",
            "tool_errors": [_error_record("cancel_order", exc)],
            "messages": [AIMessage(content=_friendly_mcp_error("cancel_order", exc))],
        }

    safe_order = sanitize_order_payload(cancelled_payload)
    await _run_vault_db(
        session_provider,
        lambda db_session: update_conversation_status(
            db_session,
            conversation_id=conv_uuid,
            user_id=user_uuid,
            status="completed",
        ),
    )
    return {
        "pending_confirmation": None,
        "active_order": safe_order,
        "workflow_status": "completed",
        "messages": [AIMessage(content=format_order_cancelled(safe_order))],
    }


def _instrument_node(node_name: str, fn):
    """Wrap an async LangGraph node with structured start/complete/failure logs & metrics."""

    async def _wrapped(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        t0 = time.perf_counter()
        logger.info(
            "agent_node_start",
            extra={"event": "agent_node_start", "node_name": node_name},
        )
        try:
            out = await fn(state, config)
        except BaseException as exc:
            dur = max(0.0, time.perf_counter() - t0)
            get_metrics_registry().record_agent_node(
                node_name=node_name, duration_seconds=dur, ok=False
            )
            logger.warning(
                "agent_node_failure",
                extra={
                    "event": "agent_node_failure",
                    "node_name": node_name,
                    "error_code": getattr(exc, "code", type(exc).__name__),
                    "duration_ms": round(dur * 1000.0, 2),
                },
            )
            raise
        dur = max(0.0, time.perf_counter() - t0)
        get_metrics_registry().record_agent_node(
            node_name=node_name, duration_seconds=dur, ok=True
        )
        logger.info(
            "agent_node_complete",
            extra={
                "event": "agent_node_complete",
                "node_name": node_name,
                "duration_ms": round(dur * 1000.0, 2),
            },
        )
        return out

    return _wrapped


def build_discovery_graph(
    checkpointer: BaseCheckpointSaver | None = None,
) -> CompiledStateGraph:
    """Build and compile the Phases 6.4–6.6 + Batch 1–2 discovery, cart, order & tracking graph."""
    builder = StateGraph(AgentState)
    builder.add_node("validate_context", _instrument_node("validate_context", _validate_context_node))
    builder.add_node("classify_request", _instrument_node("classify_request", _classify_request_node))
    builder.add_node("discover_restaurants", _instrument_node("discover_restaurants", _discover_restaurants_node))
    builder.add_node("discover_menu", _instrument_node("discover_menu", _discover_menu_node))
    builder.add_node("dish_info", _instrument_node("dish_info", _dish_info_node))
    builder.add_node("view_cart", _instrument_node("view_cart", _view_cart_node))
    builder.add_node("add_to_cart", _instrument_node("add_to_cart", _add_to_cart_node))
    builder.add_node("update_quantity", _instrument_node("update_quantity", _update_quantity_node))
    builder.add_node("remove_item", _instrument_node("remove_item", _remove_item_node))
    builder.add_node("preview_order", _instrument_node("preview_order", _preview_order_node))
    builder.add_node("confirm_order", _instrument_node("confirm_order", _confirm_order_node))
    builder.add_node("reject_confirmation", _instrument_node("reject_confirmation", _reject_confirmation_node))
    builder.add_node("track_order", _instrument_node("track_order", _track_order_node))
    builder.add_node("cancel_order_request", _instrument_node("cancel_order_request", _cancel_order_request_node))
    builder.add_node("confirm_cancel_order", _instrument_node("confirm_cancel_order", _confirm_cancel_order_node))

    builder.add_edge(START, "validate_context")
    builder.add_edge("validate_context", "classify_request")
    builder.add_conditional_edges(
        "classify_request",
        _route_after_classify,
        {
            "discover_restaurants": "discover_restaurants",
            "discover_menu": "discover_menu",
            "dish_info": "dish_info",
            "view_cart": "view_cart",
            "add_to_cart": "add_to_cart",
            "update_quantity": "update_quantity",
            "remove_item": "remove_item",
            "preview_order": "preview_order",
            "confirm_order": "confirm_order",
            "reject_confirmation": "reject_confirmation",
            "track_order": "track_order",
            "cancel_order_request": "cancel_order_request",
            "confirm_cancel_order": "confirm_cancel_order",
            END: END,
        },
    )
    builder.add_edge("discover_restaurants", END)
    builder.add_edge("discover_menu", END)
    builder.add_edge("dish_info", END)
    builder.add_edge("view_cart", END)
    builder.add_edge("add_to_cart", END)
    builder.add_edge("update_quantity", END)
    builder.add_edge("remove_item", END)
    builder.add_edge("preview_order", END)
    builder.add_edge("confirm_order", END)
    builder.add_edge("reject_confirmation", END)
    builder.add_edge("track_order", END)
    builder.add_edge("cancel_order_request", END)
    builder.add_edge("confirm_cancel_order", END)
    return builder.compile(checkpointer=checkpointer)
