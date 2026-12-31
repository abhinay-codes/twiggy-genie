"""SQLAlchemy 2.x repository for read-only menu and dish queries."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from app.models.catalog import Dish, DishAllergen, Restaurant
from app.repositories.common import escape_like_pattern, load_dish_allergens_map

SORT_COLUMNS = {
    "rating": Dish.rating,
    "price": Dish.price,
    "prep_minutes": Dish.prep_minutes,
    "spice_level": Dish.spice_level,
    "name": Dish.name,
}


def restaurant_exists_active(session: Session, restaurant_id: str) -> bool:
    """Return True if an active restaurant with `restaurant_id` exists."""
    stmt = select(1).where(
        Restaurant.id == restaurant_id,
        Restaurant.is_active.is_(True),
    )
    return session.scalar(stmt) is not None


def _build_menu_filters(
    *,
    restaurant_id: str,
    veg_type: str | None,
    jain_friendly: bool | None,
    min_spice: int | None,
    max_spice: int | None,
    exclude_allergens: list[str],
    min_price: Decimal | None,
    max_price: Decimal | None,
    query: str | None,
) -> list:
    clauses = [
        Dish.restaurant_id == restaurant_id,
        Dish.is_available.is_(True),
    ]

    if veg_type is not None:
        clauses.append(Dish.veg_type == veg_type)
    if jain_friendly is not None:
        clauses.append(Dish.jain_friendly.is_(jain_friendly))
    if min_spice is not None:
        clauses.append(Dish.spice_level >= min_spice)
    if max_spice is not None:
        clauses.append(Dish.spice_level <= max_spice)
    if min_price is not None:
        clauses.append(Dish.price >= min_price)
    if max_price is not None:
        clauses.append(Dish.price <= max_price)
    if query is not None:
        pattern = escape_like_pattern(query)
        clauses.append(Dish.name.ilike(pattern, escape="\\"))
    if exclude_allergens:
        clauses.append(
            ~exists(
                select(1)
                .select_from(DishAllergen)
                .where(
                    DishAllergen.dish_id == Dish.id,
                    DishAllergen.allergen_code.in_(exclude_allergens),
                )
            )
        )

    return clauses


def list_restaurant_menu(
    session: Session,
    *,
    restaurant_id: str,
    veg_type: str | None = None,
    jain_friendly: bool | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    exclude_allergens: list[str] | None = None,
    min_price: Decimal | None = None,
    max_price: Decimal | None = None,
    query: str | None = None,
    sort_by: str = "rating",
    sort_order: str = "desc",
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[tuple[Dish, list[str]]], int]:
    """Return paginated available dishes (with sorted allergens) and matching total count."""
    filters = _build_menu_filters(
        restaurant_id=restaurant_id,
        veg_type=veg_type,
        jain_friendly=jain_friendly,
        min_spice=min_spice,
        max_spice=max_spice,
        exclude_allergens=exclude_allergens or [],
        min_price=min_price,
        max_price=max_price,
        query=query,
    )

    total_stmt = select(func.count(Dish.id)).where(*filters)
    total = int(session.scalar(total_stmt) or 0)
    if total == 0 or offset >= total:
        return [], total

    sort_col = SORT_COLUMNS[sort_by]
    order_expr = sort_col.asc() if sort_order == "asc" else sort_col.desc()

    items_stmt = (
        select(Dish)
        .where(*filters)
        .order_by(order_expr, Dish.id.asc())
        .limit(limit)
        .offset(offset)
    )
    dishes = list(session.scalars(items_stmt).all())
    allergens_map = load_dish_allergens_map(session, [d.id for d in dishes])
    return [(dish, allergens_map.get(dish.id, [])) for dish in dishes], total


def get_available_dish_detail(
    session: Session,
    dish_id: str,
) -> tuple[Dish, Restaurant, list[str]] | None:
    """Fetch one available dish belonging to an active restaurant, plus sorted allergens."""
    stmt = (
        select(Dish, Restaurant)
        .join(Restaurant, Dish.restaurant_id == Restaurant.id)
        .where(
            Dish.id == dish_id,
            Dish.is_available.is_(True),
            Restaurant.is_active.is_(True),
        )
    )
    row = session.execute(stmt).first()
    if row is None:
        return None
    dish, restaurant = row
    allergens_map = load_dish_allergens_map(session, [dish.id])
    return dish, restaurant, allergens_map.get(dish.id, [])
