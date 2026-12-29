"""Authentication and evaluation token issuance REST API endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.dependencies import require_scopes
from app.core.config import get_settings
from app.core.database import get_db
from app.core.security import REST_CUSTOMER_SCOPES, REVOKE_SELF_SCOPES
from app.schemas.auth import (
    AuthenticatedUser,
    AuthTokenResponse,
    ChangePasswordRequest,
    ChangePasswordResponse,
    EvalTokenRequest,
    EvalTokenResponse,
    LoginRequest,
    LogoutAllResponse,
    RegisterRequest,
    TokenRevokeResponse,
)
from app.services import auth_service
from app.services.auth_service import (
    AccountConflictError,
    AuthenticationError,
    InsufficientScopeError,
)
from app.services.profile_service import ProfileConflictError, UnknownAllergenError

router = APIRouter(prefix="/api", tags=["auth"])


@router.post(
    "/auth/register",
    response_model=AuthTokenResponse,
    status_code=status.HTTP_201_CREATED,
)
def register(
    payload: RegisterRequest,
    db: Session = Depends(get_db),
) -> AuthTokenResponse:
    """Register a customer account (Argon2id password hash) and return an `api` token once.

    NOTE: Email verification is not implemented in Phase 8.4.2; registered emails
    should not be treated as verified identities.
    """
    try:
        return auth_service.register_user(db, payload)
    except AccountConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except UnknownAllergenError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.post("/auth/login", response_model=AuthTokenResponse)
def login(
    payload: LoginRequest,
    db: Session = Depends(get_db),
) -> AuthTokenResponse:
    """Authenticate an email/password account and issue a 24h `api`-scoped bearer token."""
    try:
        return auth_service.login_user(db, payload)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


@router.post(
    "/eval/token",
    response_model=EvalTokenResponse,
    status_code=status.HTTP_201_CREATED,
)
def issue_eval_token(
    payload: EvalTokenRequest,
    db: Session = Depends(get_db),
) -> EvalTokenResponse:
    """Provision an evaluation user/profile and return a fresh 24-hour bearer token once.

    Fails closed (`403 Forbidden`) in `staging`/`production` unless
    `ENABLE_EVAL_TOKEN_ENDPOINT=true` is explicitly configured.
    """
    if not get_settings().eval_token_endpoint_enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Evaluation token endpoint is disabled in this environment.",
        )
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
    current_user: AuthenticatedUser = Depends(require_scopes(REVOKE_SELF_SCOPES)),
    db: Session = Depends(get_db),
) -> TokenRevokeResponse:
    """Revoke the caller's currently active bearer token (any valid scope)."""
    try:
        return auth_service.revoke_current_token(db, current_user)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


@router.post("/auth/logout-all", response_model=LogoutAllResponse)
def logout_all(
    current_user: AuthenticatedUser = Depends(require_scopes(REST_CUSTOMER_SCOPES)),
    db: Session = Depends(get_db),
) -> LogoutAllResponse:
    """Revoke ALL active `api`-scoped tokens belonging to the authenticated customer."""
    try:
        return auth_service.revoke_all_api_tokens(db, current_user)
    except InsufficientScopeError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient token scope.",
            headers={"WWW-Authenticate": 'Bearer error="insufficient_scope"'},
        ) from exc


@router.post("/auth/change-password", response_model=ChangePasswordResponse)
def change_password(
    payload: ChangePasswordRequest,
    current_user: AuthenticatedUser = Depends(require_scopes(REST_CUSTOMER_SCOPES)),
    db: Session = Depends(get_db),
) -> ChangePasswordResponse:
    """Change the authenticated customer's password and revoke all other active `api` tokens."""
    try:
        return auth_service.change_password(db, current_user, payload)
    except InsufficientScopeError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient token scope.",
            headers={"WWW-Authenticate": 'Bearer error="insufficient_scope"'},
        ) from exc
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=exc.message,
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
