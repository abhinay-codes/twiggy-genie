"""Shared user profile service layer (HTTP-agnostic).

Note:
- `provision_eval_user_profile` validates and flushes a new `eval_user` account,
  profile, and allergen links without committing so callers (e.g., `auth_service`)
  can compose provisioning and token issuance in a single atomic transaction.
- **User-facing functions** (`get_profile`, `update_profile`) REQUIRE an explicit
  keyword-only `actor_user_id: UUID`. Omitting it raises `TypeError`, and a
  mismatch (or `None` at runtime) raises `ProfileAccessDeniedError`.
- **Internal-only functions** (`internal_get_profile`) bypass actor checks and
  must ONLY be invoked by trusted backend system code, never by REST/MCP/agent
  handlers acting on behalf of a user.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import DomainError
from app.core.utils import normalize_optional_text, to_utc
from app.models.user import User, UserProfile
from app.repositories import profile_repository
from app.schemas.profile import (
    ProfileCreateRequest,
    ProfileResponse,
    ProfileUpdateRequest,
)

ALLOWED_DIETS = frozenset({"veg", "jain", "eggetarian", "nonveg"})


class ProfileNotFoundError(DomainError, LookupError):
    """Raised when a user or associated profile does not exist or is inactive."""

    default_code = "PROFILE_NOT_FOUND"


class ProfileAccessDeniedError(DomainError, PermissionError):
    """Raised when `actor_user_id` does not match the target profile `user_id`."""

    default_code = "PROFILE_ACCESS_DENIED"


class ProfileConflictError(DomainError, ValueError):
    """Raised when attempting to create a duplicate user/profile."""

    default_code = "PROFILE_CONFLICT"


class UnknownAllergenError(DomainError, ValueError):
    """Raised when one or more requested allergen codes do not exist in `allergens`."""

    default_code = "UNKNOWN_ALLERGEN"

    def __init__(self, unknown_codes: list[str]) -> None:
        self.unknown_codes = list(unknown_codes)
        joined = ", ".join(self.unknown_codes)
        super().__init__(
            f"Unknown allergen code(s): {joined}.",
            code=self.default_code,
            details={"unknown_allergens": list(self.unknown_codes)},
        )


def _normalize_allergens(raw: Sequence[str] | None) -> list[str]:
    if not raw:
        return []
    codes: set[str] = set()
    for item in raw:
        cleaned = item.strip().lower()
        if not cleaned:
            raise ValueError("Allergen codes must not be blank.")
        codes.add(cleaned)
    return sorted(codes)


def _validate_allergens_exist(session: Session, codes: list[str]) -> None:
    if not codes:
        return
    valid = profile_repository.get_valid_allergen_codes(session, codes)
    unknown = sorted(set(codes) - valid)
    if unknown:
        raise UnknownAllergenError(unknown)


def _normalize_budget(value: float | None) -> Decimal | None:
    if value is None:
        return None
    if not math.isfinite(value) or value <= 0:
        raise ValueError("budget must be a positive finite number.")
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _normalize_coord(value: float | None, *, name: str, low: float, high: float) -> Decimal | None:
    if value is None:
        return None
    if not math.isfinite(value) or not (low <= value <= high):
        raise ValueError(f"{name} must be between {low} and {high}.")
    return Decimal(str(value)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def _to_response(user: User, profile: UserProfile, allergens: list[str]) -> ProfileResponse:
    return ProfileResponse(
        user_id=user.id,
        email=user.email,
        diet=profile.diet,  # type: ignore[arg-type]
        jain_required=profile.diet == "jain",
        allergens=allergens,
        city=profile.city,
        budget=float(profile.budget) if profile.budget is not None else None,
        delivery_address=profile.delivery_address,
        delivery_lat=float(profile.delivery_lat) if profile.delivery_lat is not None else None,
        delivery_lng=float(profile.delivery_lng) if profile.delivery_lng is not None else None,
        updated_at=to_utc(profile.updated_at),
    )


def provision_eval_user_profile(
    session: Session,
    *,
    diet: str,
    allergens: Sequence[str] | None,
    city: str,
    budget: float | None = None,
    delivery_address: str | None = None,
    delivery_lat: float | None = None,
    delivery_lng: float | None = None,
    email: str | None = None,
) -> tuple[User, UserProfile, list[str]]:
    """Validate and flush a new `eval_user`, profile, and allergens without committing."""
    if diet not in ALLOWED_DIETS:
        raise ValueError(f"Unsupported diet value: {diet!r}.")

    cleaned_city = city.strip()
    if not cleaned_city:
        raise ValueError("city must not be blank.")

    cleaned_email = normalize_optional_text(email)
    if cleaned_email is not None:
        cleaned_email = cleaned_email.lower()

    allergen_codes = _normalize_allergens(allergens)
    norm_budget = _normalize_budget(budget)
    lat = _normalize_coord(delivery_lat, name="delivery_lat", low=-90.0, high=90.0)
    lng = _normalize_coord(delivery_lng, name="delivery_lng", low=-180.0, high=180.0)
    if (lat is None) != (lng is None):
        raise ValueError("delivery_lat and delivery_lng must both be provided or both omitted.")
    address = normalize_optional_text(delivery_address)

    _validate_allergens_exist(session, allergen_codes)

    if (
        cleaned_email is not None
        and profile_repository.get_user_by_email(session, cleaned_email) is not None
    ):
        raise ProfileConflictError("A user with this email already exists.")

    user, profile = profile_repository.create_eval_user_with_profile(
        session,
        email=cleaned_email,
        diet=diet,
        city=cleaned_city,
        budget=norm_budget,
        delivery_address=address,
        delivery_lat=lat,
        delivery_lng=lng,
        allergen_codes=allergen_codes,
    )
    return user, profile, allergen_codes


def create_profile(session: Session, payload: ProfileCreateRequest) -> ProfileResponse:
    """Atomically create a user, profile, and validated allergen exclusions."""
    try:
        user, profile, allergen_codes = provision_eval_user_profile(
            session,
            email=payload.email,
            diet=payload.diet,
            allergens=payload.allergens,
            city=payload.city,
            budget=payload.budget,
            delivery_address=payload.delivery_address,
            delivery_lat=payload.delivery_lat,
            delivery_lng=payload.delivery_lng,
        )
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise ProfileConflictError("User or profile already exists.") from exc
    except Exception:
        session.rollback()
        raise

    return _to_response(user, profile, allergen_codes)


def _check_profile_actor(user_id: UUID, actor_user_id: UUID) -> None:
    if not isinstance(actor_user_id, UUID) or actor_user_id != user_id:
        raise ProfileAccessDeniedError(
            "Not authorized to access this profile.",
            details={"target_user_id": str(user_id)},
        )


def internal_get_profile(session: Session, user_id: UUID) -> ProfileResponse:
    """INTERNAL/SYSTEM ONLY: return an active user's profile without actor checks.

    Never call this from REST endpoints, MCP tools, or agent nodes on behalf of an
    external caller; use `get_profile(..., actor_user_id=...)` instead.
    """
    result = profile_repository.get_active_user_with_profile(session, user_id)
    if result is None:
        raise ProfileNotFoundError(f"Profile for user {user_id!r} not found.")
    user, profile, allergens = result
    return _to_response(user, profile, allergens)


def get_profile(
    session: Session,
    user_id: UUID,
    *,
    actor_user_id: UUID,
) -> ProfileResponse:
    """User-facing: return profile for `user_id`, requiring matching `actor_user_id`."""
    _check_profile_actor(user_id, actor_user_id)
    return internal_get_profile(session, user_id)


def update_profile(
    session: Session,
    user_id: UUID,
    payload: ProfileUpdateRequest,
    *,
    actor_user_id: UUID,
) -> ProfileResponse:
    """User-facing: atomically update profile for `user_id`, requiring matching `actor_user_id`."""
    _check_profile_actor(user_id, actor_user_id)
    if payload.diet not in ALLOWED_DIETS:
        raise ValueError(f"Unsupported diet value: {payload.diet!r}.")

    city = payload.city.strip()
    if not city:
        raise ValueError("city must not be blank.")

    allergen_codes = _normalize_allergens(payload.allergens)
    budget = _normalize_budget(payload.budget)
    lat = _normalize_coord(payload.delivery_lat, name="delivery_lat", low=-90.0, high=90.0)
    lng = _normalize_coord(payload.delivery_lng, name="delivery_lng", low=-180.0, high=180.0)
    if (lat is None) != (lng is None):
        raise ValueError("delivery_lat and delivery_lng must both be provided or both omitted.")
    address = normalize_optional_text(payload.delivery_address)

    try:
        existing = profile_repository.get_active_user_with_profile(session, user_id)
        if existing is None:
            raise ProfileNotFoundError(f"Profile for user {user_id!r} not found.")
        user, profile, _ = existing

        _validate_allergens_exist(session, allergen_codes)

        updated_profile = profile_repository.update_profile_and_allergens(
            session,
            profile,
            diet=payload.diet,
            city=city,
            budget=budget,
            delivery_address=address,
            delivery_lat=lat,
            delivery_lng=lng,
            allergen_codes=allergen_codes,
        )
        session.commit()
    except Exception:
        session.rollback()
        raise

    return _to_response(user, updated_profile, allergen_codes)
