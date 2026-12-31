"""SQLAlchemy 2.x repository for read-only restaurant queries."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.models.catalog import Dish, Restaurant
from app.repositories.common import escape_like_pattern

SORT_COLUMNS = {
    "rating": Restaurant.rating,
    "name": Restaurant.name,
    "price_band": Restaurant.price_band,
}


def _build_filters(
    *,
    city: str | None,
    cuisine: str | None,
    is_open: bool | None,
    min_rating: Decimal | None,
    price_band: int | None,
    query: str | None,
) -> list:
    clauses = [Restaurant.is_active.is_(True)]

    if city is not None:
        clauses.append(func.lower(Restaurant.city) == city.lower())
    if cuisine is not None:
        clauses.append(func.lower(Restaurant.cuisine) == cuisine.lower())
    if is_open is not None:
        clauses.append(Restaurant.is_open.is_(is_open))
    if min_rating is not None:
        clauses.append(Restaurant.rating >= min_rating)
    if price_band is not None:
        clauses.append(Restaurant.price_band == price_band)
    if query is not None:
        pattern = escape_like_pattern(query)
        clauses.append(
            or_(
                Restaurant.name.ilike(pattern, escape="\\"),
                Restaurant.cuisine.ilike(pattern, escape="\\"),
            )
        )

    return clauses


def list_restaurants(
    session: Session,
    *,
    city: str | None = None,
    cuisine: str | None = None,
    is_open: bool | None = None,
    min_rating: Decimal | None = None,
    price_band: int | None = None,
    query: str | None = None,
    sort_by: str = "rating",
    sort_order: str = "desc",
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[Restaurant], int]:
    """Return paginated active restaurants and matching total count using identical filters."""
    filters = _build_filters(
        city=city,
        cuisine=cuisine,
        is_open=is_open,
        min_rating=min_rating,
        price_band=price_band,
        query=query,
    )

    total_stmt = select(func.count(Restaurant.id)).where(*filters)
    total = int(session.scalar(total_stmt) or 0)
    if total == 0 or offset >= total:
        return [], total

    sort_col = SORT_COLUMNS[sort_by]
    order_expr = sort_col.asc() if sort_order == "asc" else sort_col.desc()

    items_stmt = (
        select(Restaurant)
        .where(*filters)
        .order_by(order_expr, Restaurant.id.asc())
        .limit(limit)
        .offset(offset)
    )
    items = list(session.scalars(items_stmt).all())
    return items, total


def get_active_restaurant_with_dish_count(
    session: Session,
    restaurant_id: str,
) -> tuple[Restaurant, int] | None:
    """Fetch one active restaurant and its available dish count in a single aggregate query."""
    stmt = (
        select(Restaurant, func.count(Dish.id).label("dish_count"))
        .outerjoin(
            Dish,
            and_(
                Dish.restaurant_id == Restaurant.id,
                Dish.is_available.is_(True),
            ),
        )
        .where(
            Restaurant.id == restaurant_id,
            Restaurant.is_active.is_(True),
        )
        .group_by(Restaurant.id)
    )
    row = session.execute(stmt).first()
    if row is None:
        return None
    restaurant, dish_count = row
    return restaurant, int(dish_count)
