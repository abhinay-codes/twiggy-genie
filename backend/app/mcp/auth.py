"""Bearer-token authentication middleware for the Twiggy Genie MCP endpoint.

Reuses `app.services.auth_service.authenticate_bearer_token` directly so token
hashing, expiry, revocation, inactive-user rejection, and throttled `last_used_at`
updates stay in a single authoritative service implementation.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import anyio
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import (
    AuthenticatedUser as SDKAuthenticatedUser,
)
from mcp.server.auth.provider import AccessToken
from sqlalchemy.exc import SQLAlchemyError
from starlette.authentication import AuthCredentials
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.database import make_db_session_provider  # noqa: F401 - re-exported for callers
from app.core.observability import (
    REQUEST_ID_HEADER,
    reset_request_id,
    resolve_request_id,
    set_request_id,
)
from app.core.security import MCP_ENDPOINT_SCOPES, parse_authorization_headers
from app.mcp.context import (
    MCPRequestContext,
    SessionProvider,
    reset_mcp_context,
    set_mcp_context,
)
from app.schemas.auth import AuthenticatedUser
from app.services import auth_service
from app.services.auth_service import AuthenticationError, InsufficientScopeError

logger = logging.getLogger(__name__)

_GENERIC_AUTH_ERROR = "Invalid or expired authentication token."
_INSUFFICIENT_SCOPE_ERROR = "Insufficient token scope."
_WWW_AUTH_REALM = 'Bearer realm="twiggy-genie"'
_WWW_AUTH_INVALID_TOKEN = (
    'Bearer realm="twiggy-genie", error="invalid_token", '
    'error_description="Invalid or expired authentication token."'
)
_WWW_AUTH_INSUFFICIENT_SCOPE = (
    'Bearer realm="twiggy-genie", error="insufficient_scope", '
    'error_description="Insufficient token scope."'
)


def extract_bearer_token_from_headers(headers: list[tuple[bytes, bytes]]) -> tuple[str | None, bool]:
    """Extract a single bearer token from raw ASGI headers using the shared strict parser."""
    auth_values = [
        value for name, value in headers if name.lower() == b"authorization"
    ]
    try:
        return parse_authorization_headers(auth_values)
    except ValueError as exc:
        raise AuthenticationError(str(exc)) from exc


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
        req_id_values = [
            value.decode("latin-1")
            for name, value in headers
            if name.lower() == b"x-request-id"
        ]
        request_id = resolve_request_id(req_id_values[0] if len(req_id_values) == 1 else None)
        req_id_token = set_request_id(request_id)

        async def _send_with_req_id(message: Any) -> None:
            if message.get("type") == "http.response.start":
                raw_hdrs = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() != b"x-request-id"
                ]
                raw_hdrs.append(
                    (REQUEST_ID_HEADER.lower().encode("ascii"), request_id.encode("ascii"))
                )
                message = {**message, "headers": raw_hdrs}
            await send(message)

        try:
            try:
                raw_token, has_header = extract_bearer_token_from_headers(headers)
            except AuthenticationError:
                logger.warning("mcp_auth_failed", extra={"event": "auth_failure", "error_code": "AUTHENTICATION_FAILED"})
                await _send_json_error(
                    _send_with_req_id,
                    status_code=401,
                    error="invalid_token",
                    description=_GENERIC_AUTH_ERROR,
                    www_authenticate=_WWW_AUTH_INVALID_TOKEN,
                )
                return

            if not has_header or raw_token is None:
                logger.warning("mcp_auth_missing", extra={"event": "auth_failure", "error_code": "AUTHENTICATION_FAILED"})
                await _send_json_error(
                    _send_with_req_id,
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
                logger.warning("mcp_auth_rejected", extra={"event": "auth_failure", "error_code": "AUTHENTICATION_FAILED"})
                await _send_json_error(
                    _send_with_req_id,
                    status_code=401,
                    error="invalid_token",
                    description=_GENERIC_AUTH_ERROR,
                    www_authenticate=_WWW_AUTH_INVALID_TOKEN,
                )
                return
            except SQLAlchemyError:
                logger.warning("MCP authentication failed due to database unavailability.")
                await _send_json_error(
                    _send_with_req_id,
                    status_code=503,
                    error="service_unavailable",
                    description="Authentication service temporarily unavailable.",
                )
                return
            except Exception:
                logger.exception("Unexpected error during MCP authentication.")
                await _send_json_error(
                    _send_with_req_id,
                    status_code=500,
                    error="server_error",
                    description="Internal server error.",
                )
                return

            # Release plaintext token before scope check or downstream transport.
            del raw_token

            try:
                auth_service.enforce_token_scope(auth_user, MCP_ENDPOINT_SCOPES)
            except InsufficientScopeError:
                logger.warning("mcp_auth_insufficient_scope", extra={"event": "auth_failure", "error_code": "INSUFFICIENT_SCOPE"})
                await _send_json_error(
                    _send_with_req_id,
                    status_code=403,
                    error="insufficient_scope",
                    description=_INSUFFICIENT_SCOPE_ERROR,
                    www_authenticate=_WWW_AUTH_INSUFFICIENT_SCOPE,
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
                request_id=request_id,
            )

            sdk_token = auth_context_var.set(sdk_user)
            ctx_token = set_mcp_context(mcp_context)
            try:
                await self.app(authed_scope, receive, _send_with_req_id)
            finally:
                reset_mcp_context(ctx_token)
                auth_context_var.reset(sdk_token)
        finally:
            reset_request_id(req_id_token)
