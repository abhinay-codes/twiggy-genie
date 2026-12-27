"""Bearer-token authentication middleware for the Twiggy Genie MCP endpoint.

Reuses `app.services.auth_service.authenticate_bearer_token` directly so token
hashing, expiry, revocation, inactive-user rejection, and throttled `last_used_at`
updates stay in a single authoritative service implementation.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Any

import anyio
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import (
    AuthenticatedUser as SDKAuthenticatedUser,
)
from mcp.server.auth.provider import AccessToken
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.authentication import AuthCredentials
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.database import get_db
from app.mcp.context import (
    MCPRequestContext,
    SessionProvider,
    reset_mcp_context,
    set_mcp_context,
)
from app.schemas.auth import AuthenticatedUser
from app.services import auth_service
from app.services.auth_service import AuthenticationError

logger = logging.getLogger(__name__)

_GENERIC_AUTH_ERROR = "Invalid or expired authentication token."
_WWW_AUTH_REALM = 'Bearer realm="twiggy-genie"'
_WWW_AUTH_INVALID_TOKEN = (
    'Bearer realm="twiggy-genie", error="invalid_token", '
    'error_description="Invalid or expired authentication token."'
)


def extract_bearer_token_from_headers(headers: list[tuple[bytes, bytes]]) -> tuple[str | None, bool]:
    """Extract a bearer token from raw ASGI headers.

    Returns `(token, has_header)`. Raises `AuthenticationError` when the header
    is duplicated or malformed. Never includes header or token values in errors.
    """
    auth_values = [
        value for name, value in headers if name.lower() == b"authorization"
    ]
    if not auth_values:
        return None, False
    if len(auth_values) > 1:
        raise AuthenticationError("Duplicate Authorization headers.")

    try:
        raw_header = auth_values[0].decode("latin-1").strip()
    except UnicodeDecodeError as exc:
        raise AuthenticationError("Malformed Authorization header.") from exc

    if not raw_header:
        raise AuthenticationError("Empty Authorization header.")

    parts = raw_header.split(" ")
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        raise AuthenticationError("Malformed Authorization header.")

    return parts[1], True


def make_db_session_provider(
    get_override_provider: Callable[[], Callable[[], Generator[Session, None, None]] | None] | None = None,
) -> SessionProvider:
    """Create a short-lived DB session context manager backed by `get_db`.

    When attached to a FastAPI app, `get_override_provider` lets tests override
    `app.dependency_overrides[get_db]` cleanly so MCP auth shares the isolated
    test database without altering production code.
    """

    @contextmanager
    def _session_scope() -> Generator[Session, None, None]:
        override = get_override_provider() if get_override_provider is not None else None
        generator_fn = override if override is not None else get_db
        gen = generator_fn()
        try:
            session = next(gen)
        except StopIteration as exc:
            raise RuntimeError("Database session provider did not yield a session.") from exc

        try:
            yield session
        except BaseException as exc:
            try:
                gen.throw(exc)
            except StopIteration:
                pass
            raise
        else:
            try:
                next(gen)
            except StopIteration:
                pass
            finally:
                gen.close()

    return _session_scope


def verify_mcp_bearer_token(
    raw_token: str,
    *,
    session_provider: SessionProvider,
) -> AuthenticatedUser:
    """Verify an opaque bearer token using a short-lived DB session."""
    with session_provider() as session:
        return auth_service.authenticate_bearer_token(session, raw_token)


def build_sdk_authenticated_user(auth_user: AuthenticatedUser) -> SDKAuthenticatedUser:
    """Convert domain `AuthenticatedUser` into the MCP SDK principal object.

    Intentionally stores `token=""` so the plaintext bearer token is not kept
    in memory after verification. `client_id` carries the token ID and `subject`
    carries the user ID so the SDK binds stateful MCP sessions strictly to the
    exact `(token_id, user_id)` principal that created them.
    """
    access_token = AccessToken(
        token="",
        client_id=f"twiggy-token:{auth_user.token_id}",
        scopes=[auth_user.token_scope],
        expires_at=int(auth_user.expires_at.timestamp()),
        subject=str(auth_user.user_id),
        claims={
            "role": auth_user.role,
            "is_eval_user": auth_user.is_eval_user,
        },
    )
    return SDKAuthenticatedUser(access_token)


async def _send_json_error(
    send: Send,
    *,
    status_code: int,
    error: str,
    description: str,
    www_authenticate: str | None = None,
) -> None:
    body = json.dumps({"error": error, "error_description": description}).encode("utf-8")
    headers: list[tuple[bytes, bytes]] = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    if www_authenticate is not None:
        headers.append((b"www-authenticate", www_authenticate.encode("latin-1")))
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": headers,
        }
    )
    await send(
        {
            "type": "http.response.body",
            "body": body,
        }
    )


class MCPBearerAuthMiddleware:
    """ASGI middleware authenticating every HTTP request to `/mcp`.

    Guarantees:
    - Auth runs before the MCP transport handles any request.
    - Missing, malformed, invalid, expired, revoked, or inactive-user tokens
      are rejected with HTTP 401 and `WWW-Authenticate: Bearer`.
    - Plaintext tokens are never logged or retained in `AccessToken`.
    - DB sessions are opened and closed strictly around authentication.
    - Request-scoped `MCPRequestContext` and SDK `auth_context_var` are always
      reset in `finally` blocks on completion, error, or disconnect.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        session_provider: SessionProvider,
    ) -> None:
        self.app = app
        self.session_provider = session_provider

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = list(scope.get("headers", []))
        try:
            raw_token, has_header = extract_bearer_token_from_headers(headers)
        except AuthenticationError:
            await _send_json_error(
                send,
                status_code=401,
                error="invalid_token",
                description=_GENERIC_AUTH_ERROR,
                www_authenticate=_WWW_AUTH_INVALID_TOKEN,
            )
            return

        if not has_header or raw_token is None:
            await _send_json_error(
                send,
                status_code=401,
                error="invalid_token",
                description=_GENERIC_AUTH_ERROR,
                www_authenticate=_WWW_AUTH_REALM,
            )
            return

        try:
            auth_user = await anyio.to_thread.run_sync(
                lambda: verify_mcp_bearer_token(
                    raw_token,
                    session_provider=self.session_provider,
                )
            )
        except AuthenticationError:
            await _send_json_error(
                send,
                status_code=401,
                error="invalid_token",
                description=_GENERIC_AUTH_ERROR,
                www_authenticate=_WWW_AUTH_INVALID_TOKEN,
            )
            return
        except SQLAlchemyError:
            logger.warning("MCP authentication failed due to database unavailability.")
            await _send_json_error(
                send,
                status_code=503,
                error="service_unavailable",
                description="Authentication service temporarily unavailable.",
            )
            return
        except Exception:
            logger.exception("Unexpected error during MCP authentication.")
            await _send_json_error(
                send,
                status_code=500,
                error="server_error",
                description="Internal server error.",
            )
            return

        # Build request-scoped copies so no state leaks across requests or retries.
        sdk_user = build_sdk_authenticated_user(auth_user)
        authed_scope: Scope = dict(scope)
        authed_scope["user"] = sdk_user
        authed_scope["auth"] = AuthCredentials([auth_user.token_scope])

        mcp_context = MCPRequestContext(
            authenticated_user=auth_user,
            db_session_provider=self.session_provider,
        )

        # Release plaintext reference before invoking downstream transport.
        del raw_token

        sdk_token = auth_context_var.set(sdk_user)
        ctx_token = set_mcp_context(mcp_context)
        try:
            await self.app(authed_scope, receive, send)
        finally:
            reset_mcp_context(ctx_token)
            auth_context_var.reset(sdk_token)
