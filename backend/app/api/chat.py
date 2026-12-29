"""Authenticated Phase 6.4 conversational discovery REST endpoint (`POST /api/chat`).

- Derives caller identity exclusively from the verified bearer token (`get_current_user`).
- Loads caller profile via `profile_service.get_profile` (no new MCP tool).
- Enforces strict conversation ownership & expiry before accessing checkpoints.
- Passes bearer token strictly via transient LangGraph `RunnableConfig` (never
  persisted in `AgentState`, messages, checkpoints, logs, or API responses).
- Non-streaming endpoint (streaming is deferred to a later phase).
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.base import BaseCheckpointSaver

from app.agent.config import get_agent_config
from app.agent.graph import build_discovery_graph
from app.agent.llm import (
    GeminiIntentExtractor,
    IntentExtractor,
    LLMConfigurationError,
    LLMOutputError,
    LLMProviderError,
)
from app.agent.mcp_client import (
    MCPAuthenticationError,
    MCPConnectionError,
    MCPToolError,
)
from app.agent.persistence import (
    ConversationBusyError,
    ConversationExpiredError,
    ConversationNotFoundError,
    PostgresCheckpointerManager,
    acquire_conversation_turn_lock,
    create_conversation,
    get_owned_conversation,
    release_conversation_turn_lock,
)
from app.agent.state import (
    build_initial_state,
    sanitize_profile_context,
    validate_agent_state,
)
from app.api.dependencies import _extract_bearer_token_from_request, get_current_user
from app.core.database import get_db, make_db_session_provider
from app.core.observability import get_metrics_registry
from app.schemas.auth import AuthenticatedUser
from app.schemas.chat import ChatRequest, ChatResponse
from app.services import auth_service, profile_service
from app.services.profile_service import ProfileNotFoundError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["chat"])
_FALLBACK_CHECKPOINTER_LOCK = threading.Lock()


def get_intent_extractor() -> IntentExtractor:
    """Dependency returning the configured Gemini structured intent extractor."""
    return GeminiIntentExtractor()


def _init_checkpointer_safely(app_state: Any) -> BaseCheckpointSaver:
    """Thread-safe double-checked initialization preventing concurrent cold-start pool leaks."""
    manager: PostgresCheckpointerManager | None = getattr(
        app_state, "agent_checkpointer_manager", None
    )
    if manager is not None:
        return manager.async_saver

    lock: threading.Lock = getattr(
        app_state, "agent_checkpointer_lock", _FALLBACK_CHECKPOINTER_LOCK
    )
    with lock:
        manager = getattr(app_state, "agent_checkpointer_manager", None)
        if manager is None:
            new_manager = PostgresCheckpointerManager()
            new_manager.setup()
            app_state.agent_checkpointer_manager = new_manager
            manager = new_manager
        return manager.async_saver


async def get_chat_checkpointer(request: Request) -> BaseCheckpointSaver:
    """Lazily initialize the app-scoped PostgreSQL LangGraph checkpointer off the event loop."""
    manager: PostgresCheckpointerManager | None = getattr(
        request.app.state, "agent_checkpointer_manager", None
    )
    if manager is not None:
        return manager.async_saver
    return await anyio.to_thread.run_sync(_init_checkpointer_safely, request.app.state)


def get_mcp_client_factory():
    """Overridable factory hook for integration tests."""
    return None


def get_mcp_trace_callback():
    """Optional secret-free MCP telemetry callback hook (disabled by default)."""
    return None


@router.post("/chat", response_model=ChatResponse)
async def chat(
    payload: ChatRequest,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
    intent_extractor: IntentExtractor = Depends(get_intent_extractor),
    checkpointer: BaseCheckpointSaver = Depends(get_chat_checkpointer),
    mcp_client_factory: Any = Depends(get_mcp_client_factory),
    mcp_trace_callback: Any = Depends(get_mcp_trace_callback),
) -> ChatResponse:
    """Run one non-streaming conversational ordering turn without holding a DB session across I/O."""
    session_provider = make_db_session_provider(
        lambda: request.app.dependency_overrides.get(get_db)
    )
    cfg = get_agent_config()
    turn_lock_lease_seconds = max(30, int(cfg.turn_timeout_seconds) + 15)
    is_new_conversation = payload.conversation_id is None
    needs_ephemeral_mcp_token = current_user.token_scope == "api"
    raw_bearer = (
        ""
        if needs_ephemeral_mcp_token
        else _extract_bearer_token_from_request(request)
    )
    ephemeral_mcp_token_id = None
    turn_lock_token = None
    conversation_id = None

    def _prepare_turn_context() -> tuple[dict[str, Any], Any, Any, Any, str]:
        with session_provider() as db:
            profile = profile_service.get_profile(
                db,
                current_user.user_id,
                actor_user_id=current_user.user_id,
            )
            safe_prof = sanitize_profile_context(profile.model_dump())
            if is_new_conversation:
                conv = create_conversation(db, user_id=current_user.user_id)
            else:
                conv = get_owned_conversation(
                    db,
                    conversation_id=payload.conversation_id,
                    user_id=current_user.user_id,
                    require_unexpired=True,
                )
            lock_tok = acquire_conversation_turn_lock(
                db,
                conversation_id=conv.conversation_id,
                user_id=current_user.user_id,
                lease_seconds=turn_lock_lease_seconds,
            )
            eph_id = None
            eph_tok = raw_bearer
            if needs_ephemeral_mcp_token:
                try:
                    eph_id, eph_tok = auth_service.issue_ephemeral_mcp_token(
                        db, current_user
                    )
                except Exception:
                    release_conversation_turn_lock(
                        db,
                        conversation_id=conv.conversation_id,
                        user_id=current_user.user_id,
                        turn_token=lock_tok,
                    )
                    raise
            return safe_prof, conv.conversation_id, lock_tok, eph_id, eph_tok

    # Load authoritative profile, verify/create conversation, acquire a
    # cross-worker turn-serialization lease (zero held DB connections during
    # graph.ainvoke), and mint a short-lived ephemeral `mcp` token for `api` callers.
    try:
        safe_profile, conversation_id, turn_lock_token, ephemeral_mcp_token_id, mcp_bearer = (
            await anyio.to_thread.run_sync(_prepare_turn_context)
        )
    except ProfileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User profile not found.",
        ) from exc
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        ) from exc
    except ConversationExpiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conversation has expired.",
        ) from exc
    except ConversationBusyError as exc:
        get_metrics_registry().record_chat_request(outcome="busy", duration_seconds=0.0)
        logger.warning(
            "chat_busy",
            extra={"event": "chat_busy", "error_code": exc.code},
        )
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": exc.message,
                "code": exc.code,
                "details": dict(exc.details),
            },
        )

    graph = build_discovery_graph(checkpointer=checkpointer)

    # Pass bearer token and runtime dependencies strictly in transient RunnableConfig.
    run_config: dict[str, Any] = {
        "configurable": {
            "thread_id": str(conversation_id),
            "bearer_token": mcp_bearer,
            "mcp_server_url": cfg.mcp_server_url,
            "intent_extractor": intent_extractor,
            "mcp_client_factory": mcp_client_factory,
            "mcp_trace_callback": mcp_trace_callback,
            "db_session_provider": session_provider,
            "secret_encryption_key": cfg.secret_encryption_key,
            "_turn_scratch": {},
        }
    }

    def _release_turn_lock() -> None:
        if turn_lock_token is None or conversation_id is None:
            return
        with session_provider() as db:
            release_conversation_turn_lock(
                db,
                conversation_id=conversation_id,
                user_id=current_user.user_id,
                turn_token=turn_lock_token,
            )

    def _revoke_ephemeral() -> None:
        if ephemeral_mcp_token_id is None:
            return
        with session_provider() as db:
            auth_service.revoke_token_by_id(
                db,
                token_id=ephemeral_mcp_token_id,
                user_id=current_user.user_id,
            )

    chat_start = time.perf_counter()
    metrics = get_metrics_registry()
    try:
        if not is_new_conversation and checkpointer is not None:
            existing_cp = await checkpointer.aget_tuple(
                {"configurable": {"thread_id": str(conversation_id)}}
            )
            has_checkpoint = existing_cp is not None
        else:
            has_checkpoint = False
        if is_new_conversation or not has_checkpoint:
            graph_input = build_initial_state(
                user_id=current_user.user_id,
                conversation_id=conversation_id,
                user_profile=safe_profile,
                messages=[HumanMessage(content=payload.message)],
            )
        else:
            graph_input = {
                "user_id": str(current_user.user_id),
                "conversation_id": str(conversation_id),
                "user_profile": safe_profile,
                "messages": [HumanMessage(content=payload.message)],
            }
        result = await asyncio.wait_for(
            graph.ainvoke(graph_input, config=run_config),
            timeout=cfg.turn_timeout_seconds,
        )
        validate_agent_state(result)
    except TimeoutError:
        dur = max(0.0, time.perf_counter() - chat_start)
        metrics.record_timeout(component="chat")
        metrics.record_chat_request(outcome="timeout", duration_seconds=dur)
        logger.warning(
            "chat_timeout",
            extra={
                "event": "chat_timeout",
                "error_code": "CHAT_TIMEOUT",
                "duration_ms": round(dur * 1000.0, 2),
            },
        )
        return JSONResponse(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            content={
                "detail": "The chat request timed out. Please try again.",
                "code": "CHAT_TIMEOUT",
                "details": {},
            },
        )
    except MCPAuthenticationError as exc:
        dur = max(0.0, time.perf_counter() - chat_start)
        metrics.record_chat_request(outcome="auth_error", duration_seconds=dur)
        logger.warning(
            "chat_auth_failure",
            extra={"event": "auth_failure", "error_code": exc.code},
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except (LLMConfigurationError, LLMProviderError, MCPConnectionError) as exc:
        dur = max(0.0, time.perf_counter() - chat_start)
        metrics.record_chat_request(outcome="upstream_error", duration_seconds=dur)
        logger.warning(
            "chat_upstream_error",
            extra={
                "event": "chat_error",
                "error_code": exc.code,
                "duration_ms": round(dur * 1000.0, 2),
            },
        )
        detail = (
            "The AI assistant is not configured."
            if isinstance(exc, LLMConfigurationError)
            else "The AI assistant or ordering service is temporarily unavailable."
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=detail,
        ) from exc
    except LLMOutputError as exc:
        dur = max(0.0, time.perf_counter() - chat_start)
        metrics.record_chat_request(outcome="invalid_output", duration_seconds=dur)
        logger.warning(
            "chat_invalid_output",
            extra={"event": "chat_error", "error_code": exc.code},
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not understand the AI assistant response. Please try again.",
        ) from exc
    except MCPToolError as exc:
        dur = max(0.0, time.perf_counter() - chat_start)
        metrics.record_chat_request(outcome="tool_error", duration_seconds=dur)
        logger.warning(
            "chat_tool_error",
            extra={
                "event": "chat_error",
                "tool_name": exc.tool_name or "other",
                "error_code": exc.code,
            },
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="An ordering service error occurred while processing your request.",
        ) from exc
    except ValueError as exc:
        dur = max(0.0, time.perf_counter() - chat_start)
        metrics.record_chat_request(outcome="error", duration_seconds=dur)
        logger.error(
            "chat_state_validation_error",
            extra={"event": "chat_error", "error_code": "INVALID_AGENT_STATE"},
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An internal state validation error occurred.",
        ) from exc
    finally:
        with anyio.CancelScope(shield=True):
            if turn_lock_token is not None:
                try:
                    await anyio.to_thread.run_sync(_release_turn_lock)
                except Exception as exc:
                    logger.warning(
                        "Failed to release conversation turn lock (error_type=%s).",
                        type(exc).__name__,
                    )
            if ephemeral_mcp_token_id is not None:
                try:
                    await anyio.to_thread.run_sync(_revoke_ephemeral)
                except Exception as exc:
                    logger.warning(
                        "Failed to revoke ephemeral MCP delegation token (error_type=%s).",
                        type(exc).__name__,
                    )

    assistant_reply = ""
    for msg in reversed(result.get("messages") or []):
        if isinstance(msg, AIMessage):
            assistant_reply = msg.content if isinstance(msg.content, str) else str(msg.content)
            break

    workflow_status = str(result.get("workflow_status", "completed"))
    dur = max(0.0, time.perf_counter() - chat_start)
    metrics.record_chat_request(outcome="ok", duration_seconds=dur)
    logger.info(
        "chat_complete",
        extra={"event": "chat_complete", "duration_ms": round(dur * 1000.0, 2)},
    )
    return ChatResponse(
        conversation_id=conversation_id,
        response=assistant_reply,
        workflow_status=workflow_status,
        intent=result.get("current_intent"),
        needs_clarification=(workflow_status == "awaiting_clarification"),
        selected_restaurant=result.get("selected_restaurant"),
        restaurants=list(result.get("restaurant_candidates") or []),
        dishes=list(result.get("menu_results") or []),
        cart=result.get("cart_snapshot"),
        checkout_preview=result.get("checkout_preview"),
        pending_confirmation=result.get("pending_confirmation"),
        order=result.get("active_order"),
    )
