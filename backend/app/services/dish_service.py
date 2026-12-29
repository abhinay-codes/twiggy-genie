"""Shared read-only menu and dish catalog service (HTTP-agnostic)."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
import math

from sqlalchemy.orm import Session

from app.core.exceptions import DomainError
from app.core.utils import normalize_optional_text
from app.models.catalog import Dish, Restaurant
from app.repositories import common as common_repository
from app.repositories import dish_repository
from app.schemas.dish import DishDetail, DishItem, MenuListResponse
from app.services.profile_service import UnknownAllergenError
from app.services.restaurant_service import RestaurantNotFoundError

ALLOWED_VEG_TYPES = frozenset({"veg", "egg", "nonveg"})
ALLOWED_SORT_BY = frozenset(dish_repository.SORT_COLUMNS.keys())
ALLOWED_SORT_ORDER = frozenset({"asc", "desc"})


class DishNotFoundError(DomainError, LookupError):
    """Raised when a dish does not exist, is unavailable, or belongs to an inactive restaurant."""

    default_code = "DISH_NOT_FOUND"


def _normalize_exclude_allergens(raw: Sequence[str] | None) -> list[str]:
    if not raw:
        return []
    codes: set[str] = set()
    for entry in raw:
        for part in entry.split(","):
            cleaned = part.strip().lower()
            if cleaned:
                codes.add(cleaned)
    return sorted(codes)


def _to_dish_item(dish: Dish, allergens: list[str]) -> DishItem:
    return DishItem(
        id=dish.id,
        restaurant_id=dish.restaurant_id,
        name=dish.name,
        veg_type=dish.veg_type,  # type: ignore[arg-type]
        jain_friendly=dish.jain_friendly,
        spice_level=dish.spice_level,
        allergens=allergens,
        price=float(dish.price),
        prep_minutes=dish.prep_minutes,
        rating=float(dish.rating),
    )


def _to_dish_detail(dish: Dish, restaurant: Restaurant, allergens: list[str]) -> DishDetail:
    item = _to_dish_item(dish, allergens)
    return DishDetail(
        **item.model_dump(),
        restaurant_name=restaurant.name,
        restaurant_city=restaurant.city,
        restaurant_is_open=restaurant.is_open,
    )


def get_restaurant_menu(
    session: Session,
    restaurant_id: str,
    *,
    veg_type: str | None = None,
    jain_friendly: bool | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    exclude_allergen: Sequence[str] | None = None,
    min_price: float | None = None,
    max_price: float | None = None,
    q: str | None = None,
    sort_by: str = "rating",
    sort_order: str = "desc",
    limit: int = 20,
    offset: int = 0,
) -> MenuListResponse:
    """Return filtered, deterministically sorted available dishes for an active restaurant."""
    cleaned_rid = restaurant_id.strip()
    if not cleaned_rid:
        raise RestaurantNotFoundError("Restaurant not found.")

    if veg_type is not None and veg_type not in ALLOWED_VEG_TYPES:
        raise ValueError(f"Unsupported veg_type value: {veg_type!r}.")
    if sort_by not in ALLOWED_SORT_BY:
        raise ValueError(f"Unsupported sort_by value: {sort_by!r}.")
    if sort_order not in ALLOWED_SORT_ORDER:
        raise ValueError(f"Unsupported sort_order value: {sort_order!r}.")
    if min_spice is not None and not (0 <= min_spice <= 5):
        raise ValueError("min_spice must be between 0 and 5.")
    if max_spice is not None and not (0 <= max_spice <= 5):
        raise ValueError("max_spice must be between 0 and 5.")
    if min_spice is not None and max_spice is not None and min_spice > max_spice:
        raise ValueError("min_spice cannot be greater than max_spice.")
    if min_price is not None and (not math.isfinite(min_price) or min_price <= 0):
        raise ValueError("min_price must be a finite number greater than 0.")
    if max_price is not None and (not math.isfinite(max_price) or max_price <= 0):
        raise ValueError("max_price must be a finite number greater than 0.")
    if min_price is not None and max_price is not None and min_price > max_price:
        raise ValueError("min_price cannot be greater than max_price.")
    if not (1 <= limit <= 100):
        raise ValueError("limit must be between 1 and 100.")
    if offset < 0:
        raise ValueError("offset must be >= 0.")

    if not dish_repository.restaurant_exists_active(session, cleaned_rid):
        raise RestaurantNotFoundError(
            f"Restaurant {cleaned_rid!r} not found.",
            details={"restaurant_id": cleaned_rid},
        )

    normalized_allergens = _normalize_exclude_allergens(exclude_allergen)
    if normalized_allergens:
        valid_codes = common_repository.get_valid_allergen_codes(
            session, normalized_allergens
        )
        unknown_codes = sorted(set(normalized_allergens) - valid_codes)
        if unknown_codes:
            raise UnknownAllergenError(unknown_codes)

    rows, total = dish_repository.list_restaurant_menu(
        session,
        restaurant_id=cleaned_rid,
        veg_type=veg_type,
        jain_friendly=jain_friendly,
        min_spice=min_spice,
        max_spice=max_spice,
        exclude_allergens=normalized_allergens,
        min_price=Decimal(str(min_price)) if min_price is not None else None,
        max_price=Decimal(str(max_price)) if max_price is not None else None,
        query=normalize_optional_text(q),
        sort_by=sort_by,
        sort_order=sort_order,
        limit=limit,
        offset=offset,
    )

    return MenuListResponse(
        restaurant_id=cleaned_rid,
        items=[_to_dish_item(dish, allergens) for dish, allergens in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


def get_dish_detail(session: Session, dish_id: str) -> DishDetail:
    """Return detail for one available dish belonging to an active restaurant."""
    cleaned_id = dish_id.strip()
    if not cleaned_id:
        raise DishNotFoundError("Dish not found.")

    result = dish_repository.get_available_dish_detail(session, cleaned_id)
    if result is None:
        raise DishNotFoundError(
            f"Dish {cleaned_id!r} not found.",
            details={"dish_id": cleaned_id},
        )

    dish, restaurant, allergens = result
    return _to_dish_detail(dish, restaurant, allergens)
