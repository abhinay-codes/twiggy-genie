"""Reusable FastAPI authentication dependencies."""

from __future__ import annotations

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.schemas.auth import AuthenticatedUser
from app.services import auth_service
from app.services.auth_service import AuthenticationError

_BEARER_HEADERS = {"WWW-Authenticate": "Bearer"}


def _extract_bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise AuthenticationError("Missing Authorization header.")
    parts = authorization.strip().split(" ")
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        raise AuthenticationError("Malformed Authorization header.")
    return parts[1]


def get_current_user(
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: Session = Depends(get_db),
) -> AuthenticatedUser:
    """Validate `Authorization: Bearer <token>` and return the authenticated identity."""
    try:
        raw_token = _extract_bearer_token(authorization)
        return auth_service.authenticate_bearer_token(db, raw_token)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token.",
            headers=_BEARER_HEADERS,
        ) from exc
