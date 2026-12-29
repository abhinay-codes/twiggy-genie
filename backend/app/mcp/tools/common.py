"""Shared helpers for Twiggy Genie MCP tool implementations.

Guarantees:
- Fail-closed access to the verified request-scoped `MCPRequestContext`.
- Short-lived SQLAlchemy `Session` opened and closed per tool invocation on a
  worker thread (`anyio.to_thread.run_sync`) so sync DB I/O never blocks the
  event loop.
- Structured, machine-readable `ToolError` JSON payloads derived from
  `DomainError` (`code`, `message`, `details`) without leaking SQLAlchemy
  internals, credentials, tokens, or tracebacks.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from typing import NoReturn, TypeVar

import anyio
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import DomainError
from app.core.observability import get_metrics_registry, reset_request_id, set_request_id
from app.mcp.auth import make_db_session_provider
from app.mcp.context import MCPRequestContext, get_mcp_context

logger = logging.getLogger(__name__)

T = TypeVar("T")

READ_ONLY_TOOL_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


def _format_error_payload(
    *,
    code: str,
    message: str,
    details: dict | None = None,
) -> str:
    payload: dict[str, object] = {
        "code": code,
        "message": message,
        "details": details if details is not None else {},
    }
    return json.dumps(payload, sort_keys=True)


def raise_domain_tool_error(exc: DomainError) -> NoReturn:
    """Convert a domain exception into a structured MCP `ToolError`."""
    raise ToolError(
        _format_error_payload(
            code=exc.code,
            message=exc.message,
            details=exc.details,
        )
    ) from exc


def require_mcp_context() -> MCPRequestContext:
    """Return verified request-scoped MCP context or raise structured `ToolError`."""
    try:
        return get_mcp_context()
    except DomainError as exc:
        raise_domain_tool_error(exc)


async def run_with_tool_session(
    fn: Callable[[Session, MCPRequestContext], T],
    *,
    tool_name: str = "other",
) -> T:
    """Execute a synchronous service call using a short-lived DB session.

    Reads the verified `MCPRequestContext` on the caller's async task BEFORE
    dispatching to the worker thread, ensuring strict per-request identity &
    request-ID propagation, structured telemetry, and deterministic cleanup.
    """
    ctx = require_mcp_context()
    session_provider = (
        ctx.db_session_provider
        if ctx.db_session_provider is not None
        else make_db_session_provider()
    )
    t0 = time.perf_counter()

    def _execute() -> T:
        req_tok = set_request_id(ctx.request_id) if ctx.request_id else None
        try:
            with session_provider() as session:
                return fn(session, ctx)
        finally:
            if req_tok is not None:
                reset_request_id(req_tok)

    logger.info(
        "mcp_tool_start",
        extra={"event": "mcp_tool_start", "tool_name": tool_name},
    )
    try:
        result = await anyio.to_thread.run_sync(_execute)
    except DomainError as exc:
        dur = max(0.0, time.perf_counter() - t0)
        get_metrics_registry().record_mcp_tool_call(
            side="server",
            tool_name=tool_name,
            outcome="auth_error" if exc.code == "AUTHENTICATION_FAILED" else "error",
            duration_seconds=dur,
        )
        logger.warning(
            "mcp_tool_failure",
            extra={
                "event": "mcp_tool_failure",
                "tool_name": tool_name,
                "error_code": exc.code,
                "duration_ms": round(dur * 1000.0, 2),
            },
        )
        raise_domain_tool_error(exc)
    except ValueError as exc:
        dur = max(0.0, time.perf_counter() - t0)
        get_metrics_registry().record_mcp_tool_call(
            side="server",
            tool_name=tool_name,
            outcome="error",
            duration_seconds=dur,
        )
        logger.warning(
            "mcp_tool_failure",
            extra={
                "event": "mcp_tool_failure",
                "tool_name": tool_name,
                "error_code": "INVALID_ARGUMENT",
                "duration_ms": round(dur * 1000.0, 2),
            },
        )
        raise ToolError(
            _format_error_payload(
                code="INVALID_ARGUMENT",
                message=str(exc),
                details={},
            )
        ) from exc
    except SQLAlchemyError:
        dur = max(0.0, time.perf_counter() - t0)
        get_metrics_registry().record_mcp_tool_call(
            side="server",
            tool_name=tool_name,
            outcome="error",
            duration_seconds=dur,
        )
        logger.warning(
            "mcp_tool_failure",
            extra={
                "event": "mcp_tool_failure",
                "tool_name": tool_name,
                "error_code": "DATABASE_UNAVAILABLE",
                "duration_ms": round(dur * 1000.0, 2),
            },
        )
        raise ToolError(
            _format_error_payload(
                code="DATABASE_UNAVAILABLE",
                message="Database temporarily unavailable.",
                details={},
            )
        ) from None
    else:
        dur = max(0.0, time.perf_counter() - t0)
        get_metrics_registry().record_mcp_tool_call(
            side="server",
            tool_name=tool_name,
            outcome="ok",
            duration_seconds=dur,
        )
        logger.info(
            "mcp_tool_complete",
            extra={
                "event": "mcp_tool_complete",
                "tool_name": tool_name,
                "duration_ms": round(dur * 1000.0, 2),
            },
        )
        return result
