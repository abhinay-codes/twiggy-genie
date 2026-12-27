"""Shared SQLAlchemy repository helpers for Twiggy Genie.

Rules:
- May import ORM models and SQLAlchemy utilities.
- Must never import from `app.services`, `app.api`, or web frameworks.
- Must never call `session.commit()` or `session.rollback()`.
"""

from __future__ import annotations

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.catalog import Allergen, DishAllergen


def escape_like_pattern(term: str) -> str:
    """Escape SQL LIKE/ILIKE wildcard characters so user input is matched literally."""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def load_dish_allergens_map(
    session: Session,
    dish_ids: list[str],
) -> dict[str, list[str]]:
    """Batch-load sorted canonical allergen codes for `dish_ids` in a single query (no N+1)."""
    if not dish_ids:
        return {}
    stmt = (
        select(DishAllergen.dish_id, DishAllergen.allergen_code)
        .where(DishAllergen.dish_id.in_(dish_ids))
        .order_by(DishAllergen.dish_id.asc(), DishAllergen.allergen_code.asc())
    )
    grouped: dict[str, list[str]] = defaultdict(list)
    for dish_id, code in session.execute(stmt).all():
        grouped[dish_id].append(code)
    return grouped


def get_valid_allergen_codes(session: Session, codes: list[str]) -> set[str]:
    """Return the subset of `codes` that exist in the canonical `allergens` table."""
    if not codes:
        return set()
    stmt = select(Allergen.code).where(Allergen.code.in_(codes))
    return set(session.scalars(stmt).all())
