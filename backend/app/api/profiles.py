"""User profile management REST API endpoints.

Security:
- `GET /api/profiles/{user_id}` and `PUT /api/profiles/{user_id}` require a valid
  `Authorization: Bearer <token>` credential and enforce strict caller ownership
  (`authenticated_user.user_id == user_id`, returning `403 Forbidden` otherwise).
- `POST /api/profiles` remains open for Phase 3.3 eval-user provisioning compatibility.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.core.config import get_settings
from app.core.database import get_db
from app.schemas.auth import AuthenticatedUser
from app.schemas.profile import (
    ProfileCreateRequest,
    ProfileResponse,
    ProfileUpdateRequest,
)
from app.services import profile_service
from app.services.profile_service import (
    ProfileAccessDeniedError,
    ProfileConflictError,
    ProfileNotFoundError,
    UnknownAllergenError,
)

router = APIRouter(prefix="/api/profiles", tags=["profiles"])


@router.post("", response_model=ProfileResponse, status_code=status.HTTP_201_CREATED)
def create_profile(
    payload: ProfileCreateRequest,
    db: Session = Depends(get_db),
) -> ProfileResponse:
    """Create a user account (`eval_user`) and associated dietary profile.

    Fails closed (`403 Forbidden`) in `staging`/`production` unless
    `ENABLE_LEGACY_PROFILE_CREATE=true` is explicitly configured.
    """
    if not get_settings().legacy_profile_create_enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Legacy profile creation endpoint is disabled in this environment.",
        )
    try:
        return profile_service.create_profile(db, payload)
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


@router.get("/{user_id}", response_model=ProfileResponse)
def get_profile(
    user_id: UUID,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ProfileResponse:
    """Retrieve the authenticated user's own profile and excluded allergen codes."""
    try:
        return profile_service.get_profile(
            db, user_id, actor_user_id=current_user.user_id
        )
    except ProfileAccessDeniedError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not authorized to access this profile.",
        ) from exc
    except ProfileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Profile not found.",
        ) from exc


@router.put("/{user_id}", response_model=ProfileResponse)
def update_profile(
    user_id: UUID,
    payload: ProfileUpdateRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ProfileResponse:
    """Update the authenticated user's own dietary preferences, allergens, city, and budget."""
    try:
        return profile_service.update_profile(
            db, user_id, payload, actor_user_id=current_user.user_id
        )
    except ProfileAccessDeniedError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not authorized to modify this profile.",
        ) from exc
    except ProfileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Profile not found.",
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
