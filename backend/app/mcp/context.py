"""Request-scoped authenticated context for Twiggy Genie MCP requests.

Strict isolation guarantees:
- Context is stored exclusively in a `contextvars.ContextVar` scoped to the
  active request/task and reset in a `try`/`finally` block.
- No global mutable user state or open SQLAlchemy `Session` is ever stored here.
- Future MCP tools must call `get_authenticated_user()` / `get_mcp_context()`
  and fail closed if no authenticated context is present.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.orm import Session

from app.schemas.auth import AuthenticatedUser
from app.services.auth_service import AuthenticationError

SessionProvider = Callable[[], AbstractContextManager[Session]]


@dataclass(frozen=True, slots=True)
class MCPRequestContext:
    """Immutable, request-scoped identity and DB session factory for an MCP call."""

    authenticated_user: AuthenticatedUser
    db_session_provider: SessionProvider | None = None
    request_id: str | None = None

    @property
    def user_id(self) -> UUID:
        """Return the verified caller's user ID."""
        return self.authenticated_user.user_id

    @property
    def token_id(self) -> UUID:
        """Return the verified caller's token ID."""
        return self.authenticated_user.token_id

    @property
    def is_eval_user(self) -> bool:
        """Return whether the verified caller is an evaluation user."""
        return self.authenticated_user.is_eval_user


_mcp_request_context: ContextVar[MCPRequestContext | None] = ContextVar(
    "twiggy_genie_mcp_request_context",
    default=None,
)


def set_mcp_context(context: MCPRequestContext) -> Token[MCPRequestContext | None]:
    """Bind an authenticated `MCPRequestContext` to the current execution context."""
    return _mcp_request_context.set(context)


def reset_mcp_context(token: Token[MCPRequestContext | None]) -> None:
    """Restore the previous `MCPRequestContext` using the token from `set_mcp_context`."""
    _mcp_request_context.reset(token)


def get_current_mcp_context() -> MCPRequestContext | None:
    """Return the active `MCPRequestContext`, or `None` outside an authenticated MCP request."""
    return _mcp_request_context.get()


def get_mcp_context() -> MCPRequestContext:
    """Return the active `MCPRequestContext`, failing closed when absent."""
    context = _mcp_request_context.get()
    if context is None:
        raise AuthenticationError("Missing authenticated MCP request context.")
    return context


def get_authenticated_user() -> AuthenticatedUser:
    """Return the verified `AuthenticatedUser` for the current MCP request."""
    return get_mcp_context().authenticated_user
