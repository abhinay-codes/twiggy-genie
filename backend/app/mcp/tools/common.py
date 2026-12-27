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
from collections.abc import Callable
from typing import NoReturn, TypeVar

import anyio
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import DomainError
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
) -> T:
    """Execute a synchronous service call using a short-lived DB session.

    Reads the verified `MCPRequestContext` on the caller's async task BEFORE
    dispatching to the worker thread, ensuring strict per-request identity
    propagation and deterministic session cleanup.
    """
    ctx = require_mcp_context()
    session_provider = (
        ctx.db_session_provider
        if ctx.db_session_provider is not None
        else make_db_session_provider()
    )

    def _execute() -> T:
        with session_provider() as session:
            return fn(session, ctx)

    try:
        return await anyio.to_thread.run_sync(_execute)
    except DomainError as exc:
        raise_domain_tool_error(exc)
    except ValueError as exc:
        raise ToolError(
            _format_error_payload(
                code="INVALID_ARGUMENT",
                message=str(exc),
                details={},
            )
        ) from exc
    except SQLAlchemyError:
        logger.warning("MCP tool failed due to database unavailability.")
        raise ToolError(
            _format_error_payload(
                code="DATABASE_UNAVAILABLE",
                message="Database temporarily unavailable.",
                details={},
            )
        ) from None
