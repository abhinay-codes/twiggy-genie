"""SQLAlchemy 2.x repository for users, user profiles, and profile allergens."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models.user import User, UserProfile, UserProfileAllergen
from app.repositories.common import get_valid_allergen_codes  # noqa: F401 - re-exported for callers


def get_user_by_email(session: Session, email: str) -> User | None:
    """Return an existing user matching `email` case-insensitively."""
    stmt = select(User).where(func.lower(User.email) == email.lower())
    return session.scalar(stmt)


def get_active_user_with_profile(
    session: Session,
    user_id: UUID,
) -> tuple[User, UserProfile, list[str]] | None:
    """Return `(user, profile, sorted_allergens)` for an active user, or None."""
    stmt = (
        select(User, UserProfile)
        .join(UserProfile, UserProfile.user_id == User.id)
        .where(
            User.id == user_id,
            User.is_active.is_(True),
        )
    )
    row = session.execute(stmt).first()
    if row is None:
        return None
    user, profile = row
    allergen_stmt = (
        select(UserProfileAllergen.allergen_code)
        .where(UserProfileAllergen.user_id == user_id)
        .order_by(UserProfileAllergen.allergen_code.asc())
    )
    allergens = list(session.scalars(allergen_stmt).all())
    return user, profile, allergens


def create_eval_user_with_profile(
    session: Session,
    *,
    email: str | None,
    diet: str,
    city: str,
    budget: Decimal | None,
    delivery_address: str | None,
    delivery_lat: Decimal | None,
    delivery_lng: Decimal | None,
    allergen_codes: list[str],
) -> tuple[User, UserProfile]:
    """Insert a new eval user, profile, and allergen rows (flushes without committing)."""
    user = User(
        email=email,
        password_hash=None,
        role="eval_user",
        is_eval_user=True,
        is_active=True,
    )
    session.add(user)
    session.flush()

    profile = UserProfile(
        user_id=user.id,
        diet=diet,
        city=city,
        budget=budget,
        delivery_address=delivery_address,
        delivery_lat=delivery_lat,
        delivery_lng=delivery_lng,
    )
    session.add(profile)
    session.flush()

    if allergen_codes:
        session.add_all(
            [
                UserProfileAllergen(user_id=user.id, allergen_code=code)
                for code in allergen_codes
            ]
        )
        session.flush()

    return user, profile


def create_registered_user_with_profile(
    session: Session,
    *,
    email: str,
    password_hash: str,
    diet: str,
    city: str,
    budget: Decimal | None,
    delivery_address: str | None,
    delivery_lat: Decimal | None,
    delivery_lng: Decimal | None,
    allergen_codes: list[str],
) -> tuple[User, UserProfile]:
    """Insert a new registered customer (`role='customer'`, Argon2id hash), profile & allergens."""
    user = User(
        email=email,
        password_hash=password_hash,
        role="customer",
        is_eval_user=False,
        is_active=True,
    )
    session.add(user)
    session.flush()

    profile = UserProfile(
        user_id=user.id,
        diet=diet,
        city=city,
        budget=budget,
        delivery_address=delivery_address,
        delivery_lat=delivery_lat,
        delivery_lng=delivery_lng,
    )
    session.add(profile)
    session.flush()

    if allergen_codes:
        session.add_all(
            [
                UserProfileAllergen(user_id=user.id, allergen_code=code)
                for code in allergen_codes
            ]
        )
        session.flush()

    return user, profile


def update_profile_and_allergens(
    session: Session,
    profile: UserProfile,
    *,
    diet: str,
    city: str,
    budget: Decimal | None,
    delivery_address: str | None,
    delivery_lat: Decimal | None,
    delivery_lng: Decimal | None,
    allergen_codes: list[str],
) -> UserProfile:
    """Update profile fields and synchronize `user_profile_allergens` (flushes without committing)."""
    profile.diet = diet
    profile.city = city
    profile.budget = budget
    profile.delivery_address = delivery_address
    profile.delivery_lat = delivery_lat
    profile.delivery_lng = delivery_lng
    profile.updated_at = func.now()  # type: ignore[assignment]
    session.flush()

    existing_stmt = select(UserProfileAllergen.allergen_code).where(
        UserProfileAllergen.user_id == profile.user_id
    )
    existing_codes = set(session.scalars(existing_stmt).all())
    desired_codes = set(allergen_codes)

    to_remove = existing_codes - desired_codes
    if to_remove:
        session.execute(
            delete(UserProfileAllergen).where(
                UserProfileAllergen.user_id == profile.user_id,
                UserProfileAllergen.allergen_code.in_(to_remove),
            )
        )

    to_add = sorted(desired_codes - existing_codes)
    if to_add:
        session.add_all(
            [
                UserProfileAllergen(user_id=profile.user_id, allergen_code=code)
                for code in to_add
            ]
        )

    session.flush()
    session.refresh(profile)
    return profile
