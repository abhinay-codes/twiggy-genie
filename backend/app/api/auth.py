"""Authentication and evaluation token issuance REST API endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.core.database import get_db
from app.schemas.auth import (
    AuthenticatedUser,
    EvalTokenRequest,
    EvalTokenResponse,
    TokenRevokeResponse,
)
from app.services import auth_service
from app.services.auth_service import AuthenticationError
from app.services.profile_service import ProfileConflictError, UnknownAllergenError

router = APIRouter(prefix="/api", tags=["auth"])


@router.post(
    "/eval/token",
    response_model=EvalTokenResponse,
    status_code=status.HTTP_201_CREATED,
)
def issue_eval_token(
    payload: EvalTokenRequest,
    db: Session = Depends(get_db),
) -> EvalTokenResponse:
    """Provision an evaluation user/profile and return a fresh 24-hour bearer token once."""
    try:
        return auth_service.issue_eval_token(db, payload)
    except UnknownAllergenError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except ProfileConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.post("/auth/revoke", response_model=TokenRevokeResponse)
def revoke_token(
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> TokenRevokeResponse:
    """Revoke the caller's currently active bearer token."""
    try:
        return auth_service.revoke_current_token(db, current_user)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
