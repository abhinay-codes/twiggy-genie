"""Shared read-only restaurant catalog service (HTTP-agnostic)."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy.orm import Session

from app.core.exceptions import DomainError
from app.core.utils import normalize_optional_text
from app.models.catalog import Restaurant
from app.repositories import restaurant_repository
from app.schemas.restaurant import (
    RestaurantDetail,
    RestaurantListResponse,
    RestaurantSummary,
)

ALLOWED_SORT_BY = frozenset(restaurant_repository.SORT_COLUMNS.keys())
ALLOWED_SORT_ORDER = frozenset({"asc", "desc"})


class RestaurantNotFoundError(DomainError, LookupError):
    """Raised when a restaurant does not exist or is inactive."""

    default_code = "RESTAURANT_NOT_FOUND"


def _format_time_hhmm(value) -> str:
    return value.strftime("%H:%M")


def _to_summary(restaurant: Restaurant) -> RestaurantSummary:
    open_str = _format_time_hhmm(restaurant.open_time)
    close_str = _format_time_hhmm(restaurant.close_time)
    return RestaurantSummary(
        id=restaurant.id,
        name=restaurant.name,
        city=restaurant.city,
        cuisine=restaurant.cuisine,
        lat=float(restaurant.lat),
        lng=float(restaurant.lng),
        rating=float(restaurant.rating),
        open_time=open_str,
        close_time=close_str,
        open_hours=f"{open_str}-{close_str}",
        is_open=restaurant.is_open,
        price_band=restaurant.price_band,
    )


def _to_detail(restaurant: Restaurant, dish_count: int) -> RestaurantDetail:
    summary = _to_summary(restaurant)
    return RestaurantDetail(
        **summary.model_dump(),
        description=restaurant.description,  # preserved verbatim (untrusted data)
        dish_count=dish_count,
    )


def list_restaurants(
    session: Session,
    *,
    city: str | None = None,
    cuisine: str | None = None,
    is_open: bool | None = None,
    min_rating: float | None = None,
    price_band: int | None = None,
    q: str | None = None,
    sort_by: str = "rating",
    sort_order: str = "desc",
    limit: int = 20,
    offset: int = 0,
) -> RestaurantListResponse:
    """List active restaurants with normalized filters, strict sorting, and pagination."""
    if sort_by not in ALLOWED_SORT_BY:
        raise ValueError(f"Unsupported sort_by value: {sort_by!r}.")
    if sort_order not in ALLOWED_SORT_ORDER:
        raise ValueError(f"Unsupported sort_order value: {sort_order!r}.")
    if min_rating is not None and not (0.0 <= min_rating <= 5.0):
        raise ValueError("min_rating must be between 0.0 and 5.0.")
    if price_band is not None and not (1 <= price_band <= 4):
        raise ValueError("price_band must be between 1 and 4.")
    if not (1 <= limit <= 100):
        raise ValueError("limit must be between 1 and 100.")
    if offset < 0:
        raise ValueError("offset must be >= 0.")

    min_rating_dec = Decimal(str(min_rating)) if min_rating is not None else None

    rows, total = restaurant_repository.list_restaurants(
        session,
        city=normalize_optional_text(city),
        cuisine=normalize_optional_text(cuisine),
        is_open=is_open,
        min_rating=min_rating_dec,
        price_band=price_band,
        query=normalize_optional_text(q),
        sort_by=sort_by,
        sort_order=sort_order,
        limit=limit,
        offset=offset,
    )

    return RestaurantListResponse(
        items=[_to_summary(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


def get_restaurant_detail(session: Session, restaurant_id: str) -> RestaurantDetail:
    """Return full detail for one active restaurant, or raise `RestaurantNotFoundError`."""
    cleaned_id = restaurant_id.strip()
    if not cleaned_id:
        raise RestaurantNotFoundError("Restaurant not found.")

    result = restaurant_repository.get_active_restaurant_with_dish_count(session, cleaned_id)
    if result is None:
        raise RestaurantNotFoundError(
            f"Restaurant {cleaned_id!r} not found.",
            details={"restaurant_id": cleaned_id},
        )

    restaurant, dish_count = result
    return _to_detail(restaurant, dish_count)
