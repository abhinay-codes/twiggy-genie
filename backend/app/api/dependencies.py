"""Reusable FastAPI authentication and scope-enforcement dependencies."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import HTTPException, Request, status

from app.core.database import get_db, make_db_session_provider
from app.core.security import REST_COMMERCE_SCOPES, parse_authorization_headers
from app.schemas.auth import AuthenticatedUser
from app.services import auth_service
from app.services.auth_service import AuthenticationError, InsufficientScopeError

_BEARER_HEADERS = {"WWW-Authenticate": "Bearer"}
_INSUFFICIENT_SCOPE_HEADERS = {
    "WWW-Authenticate": 'Bearer error="insufficient_scope"'
}


def _extract_bearer_token_from_request(request: Request) -> str:
    """Extract a single bearer token from raw request headers (rejects duplicates)."""
    raw_values = request.headers.getlist("authorization")
    try:
        token, has_header = parse_authorization_headers(raw_values)
    except ValueError as exc:
        raise AuthenticationError(str(exc)) from exc
    if not has_header or token is None:
        raise AuthenticationError("Missing Authorization header.")
    return token


def _extract_bearer_token(authorization: str | None) -> str:
    """Backwards-compatible single-value helper delegating to the unified parser."""
    values = [authorization] if authorization is not None else []
    try:
        token, has_header = parse_authorization_headers(values)
    except ValueError as exc:
        raise AuthenticationError(str(exc)) from exc
    if not has_header or token is None:
        raise AuthenticationError("Missing Authorization header.")
    return token


def _authenticate_and_check_scopes(
    request: Request,
    allowed_scopes: frozenset[str],
) -> AuthenticatedUser:
    session_provider = make_db_session_provider(
        lambda: request.app.dependency_overrides.get(get_db)
    )
    try:
        raw_token = _extract_bearer_token_from_request(request)
        with session_provider() as db:
            auth_user = auth_service.authenticate_bearer_token(db, raw_token)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token.",
            headers=_BEARER_HEADERS,
        ) from exc

    try:
        auth_service.enforce_token_scope(auth_user, allowed_scopes)
    except InsufficientScopeError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient token scope.",
            headers=_INSUFFICIENT_SCOPE_HEADERS,
        ) from exc
    return auth_user


def require_scopes(
    allowed_scopes: frozenset[str],
) -> Callable[[Request], AuthenticatedUser]:
    """Dependency factory enforcing bearer auth AND explicit `token_scope` allowlist."""

    def _dependency(request: Request) -> AuthenticatedUser:
        return _authenticate_and_check_scopes(request, allowed_scopes)

    return _dependency


def get_current_user(request: Request) -> AuthenticatedUser:
    """Authenticate REST commerce caller (`api` or `eval` scope; rejects `mcp`-only tokens)."""
    return _authenticate_and_check_scopes(request, REST_COMMERCE_SCOPES)
