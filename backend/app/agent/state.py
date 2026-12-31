"""Typed LangGraph state model for the Twiggy Genie conversational agent.

Security invariants:
- `user_id` and `conversation_id` are immutable strings set strictly by the
  trusted backend boundary (never accepted from LLM output).
- Raw bearer tokens (`access_token`, `bearer_token`, `authorization`) and
  checkout confirmation tokens (`confirmation_token`,
  `high_value_confirmation_token`) MUST NEVER be stored in `AgentState` or
  LangGraph checkpoints.
- No raw SQLAlchemy ORM objects may be placed in state.
- `user_profile` holds only the safe non-sensitive subset needed for discovery.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, Literal
from uuid import UUID

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages
from typing_extensions import TypedDict

WorkflowStatus = Literal[
    "idle",
    "awaiting_clarification",
    "awaiting_order_confirm",
    "awaiting_high_value_confirm",
    "awaiting_reconciliation",
    "awaiting_cancel_confirm",
    "completed",
    "failed",
]

IntentType = Literal[
    "discover_restaurants",
    "browse_menu",
    "dish_info",
    "add_to_cart",
    "view_cart",
    "checkout",
    "confirm_order",
    "reject_confirmation",
    "track_order",
    "cancel_order",
    "clarify",
    "general",
]

WORKFLOW_STATUSES: frozenset[str] = frozenset(
    {
        "idle",
        "awaiting_clarification",
        "awaiting_order_confirm",
        "awaiting_high_value_confirm",
        "awaiting_reconciliation",
        "awaiting_cancel_confirm",
        "completed",
        "failed",
    }
)

INTENT_TYPES: frozenset[str] = frozenset(
    {
        "discover_restaurants",
        "browse_menu",
        "dish_info",
        "add_to_cart",
        "view_cart",
        "checkout",
        "confirm_order",
        "reject_confirmation",
        "track_order",
        "cancel_order",
        "clarify",
        "general",
    }
)

# Forbidden keys rejected anywhere in state or nested dicts to prevent secret leakage.
FORBIDDEN_STATE_KEYS: frozenset[str] = frozenset(
    {
        "access_token",
        "bearer_token",
        "authorization",
        "password",
        "password_hash",
        "token_hash",
        "confirmation_token",
        "high_value_confirmation_token",
        "encrypted_confirmation_token",
        "encrypted_high_value_confirmation_token",
        "gemini_api_key",
        "agent_secret_encryption_key",
    }
)

ALLOWED_PROFILE_FIELDS: frozenset[str] = frozenset(
    {"diet", "jain_required", "allergens", "city", "budget"}
)


class AgentProfileContext(TypedDict, total=False):
    """Minimal safe subset of `user_profiles` exposed to the agent."""

    diet: str
    jain_required: bool
    allergens: list[str]
    city: str
    budget: float | None


class PendingConfirmation(TypedDict):
    """Non-secret metadata describing a pending human confirmation gate."""

    kind: Literal["normal_order", "high_value_order", "cancel_order"]
    preview_id: str | None
    order_id: str | None
    total_amount: float | None
    expires_at: str | None


class ToolErrorRecord(TypedDict):
    """Structured error record captured from an MCP tool failure (transient per turn)."""

    tool: str
    code: str
    message: str
    details: dict[str, Any]


class AgentState(TypedDict):
    """Typed LangGraph state persisted per `conversation_id` (`thread_id`)."""

    # Persistent conversation history using LangGraph's standard message reducer.
    messages: Annotated[list[AnyMessage], add_messages]

    # Persistent immutable identity binding (never populated from LLM arguments).
    user_id: str
    conversation_id: str

    # Persistent safe profile context (refreshed from user_profiles each turn).
    user_profile: AgentProfileContext | None

    # Transient per-turn routing signal.
    current_intent: IntentType | None

    # Persistent bounded catalog snapshots (untrusted external catalog data).
    restaurant_candidates: list[dict[str, Any]]
    selected_restaurant: dict[str, Any] | None
    menu_results: list[dict[str, Any]]

    # Persistent sanitized commerce snapshots (NO checkout/bearer tokens).
    cart_snapshot: dict[str, Any] | None
    checkout_preview: dict[str, Any] | None
    pending_confirmation: PendingConfirmation | None
    active_order: dict[str, Any] | None

    # Transient per-turn structured MCP errors.
    tool_errors: list[ToolErrorRecord]

    # Persistent workflow state machine marker.
    workflow_status: WorkflowStatus


def sanitize_profile_context(raw: Mapping[str, Any] | None) -> AgentProfileContext | None:
    """Keep only the minimal safe profile fields needed for agent orchestration."""
    if raw is None:
        return None
    sanitized: dict[str, Any] = {}
    for key in ALLOWED_PROFILE_FIELDS:
        if key in raw:
            value = raw[key]
            if key == "allergens" and value is not None:
                sanitized[key] = [str(item) for item in value]
            else:
                sanitized[key] = value
    return sanitized  # type: ignore[return-value]


def _scan_forbidden_keys(value: Any, *, path: str) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            key_str = str(key).lower()
            if key_str in FORBIDDEN_STATE_KEYS:
                raise ValueError(
                    f"Forbidden secret key {key!r} is not allowed in AgentState (at {path})."
                )
            _scan_forbidden_keys(item, path=f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            _scan_forbidden_keys(item, path=f"{path}[{idx}]")


def validate_agent_state(state: Mapping[str, Any]) -> None:
    """Validate identity, workflow status, and absence of forbidden secret keys."""
    user_id = state.get("user_id")
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("AgentState.user_id must be a non-empty UUID string.")
    UUID(user_id)

    conversation_id = state.get("conversation_id")
    if not isinstance(conversation_id, str) or not conversation_id.strip():
        raise ValueError("AgentState.conversation_id must be a non-empty UUID string.")
    UUID(conversation_id)

    workflow_status = state.get("workflow_status")
    if workflow_status not in WORKFLOW_STATUSES:
        raise ValueError(
            f"Invalid AgentState.workflow_status {workflow_status!r}; "
            f"expected one of {sorted(WORKFLOW_STATUSES)}."
        )

    current_intent = state.get("current_intent")
    if current_intent is not None and current_intent not in INTENT_TYPES:
        raise ValueError(f"Invalid AgentState.current_intent {current_intent!r}.")

    _scan_forbidden_keys(state, path="state")


def build_initial_state(
    *,
    user_id: UUID | str,
    conversation_id: UUID | str,
    user_profile: Mapping[str, Any] | None = None,
    messages: list[AnyMessage] | None = None,
) -> AgentState:
    """Construct a validated initial `AgentState` for a conversation turn."""
    state: AgentState = {
        "messages": list(messages) if messages is not None else [],
        "user_id": str(UUID(str(user_id))),
        "conversation_id": str(UUID(str(conversation_id))),
        "user_profile": sanitize_profile_context(user_profile),
        "current_intent": None,
        "restaurant_candidates": [],
        "selected_restaurant": None,
        "menu_results": [],
        "cart_snapshot": None,
        "checkout_preview": None,
        "pending_confirmation": None,
        "active_order": None,
        "tool_errors": [],
        "workflow_status": "idle",
    }
    validate_agent_state(state)
    return state
