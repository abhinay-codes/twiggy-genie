"""SQLAlchemy 2.x repository for active cart, cart items, and live dish-price joins."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models.cart import Cart, CartItem
from app.models.catalog import Dish, Restaurant
from app.models.user import UserProfile, UserProfileAllergen
from app.repositories.common import load_dish_allergens_map


def _load_cart_items_and_allergens(
    session: Session,
    cart_id: UUID,
) -> list[tuple[CartItem, Dish, list[str]]]:
    """Load cart items joined with live dish rows and batched sorted allergens."""
    items_stmt = (
        select(CartItem, Dish)
        .join(Dish, CartItem.dish_id == Dish.id)
        .where(CartItem.cart_id == cart_id)
        .order_by(CartItem.created_at.asc(), CartItem.id.asc())
    )
    item_rows = session.execute(items_stmt).all()
    allergens_map = load_dish_allergens_map(
        session, [dish.id for _item, dish in item_rows]
    )
    return [(item, dish, allergens_map.get(dish.id, [])) for item, dish in item_rows]


def get_active_cart_by_user(
    session: Session,
    user_id: UUID,
    *,
    for_update: bool = False,
) -> Cart | None:
    """Return the user's active cart, optionally locked with `FOR UPDATE`."""
    stmt = select(Cart).where(
        Cart.user_id == user_id,
        Cart.status == "active",
    )
    if for_update:
        stmt = stmt.with_for_update()
    return session.scalar(stmt)


def get_cart_items_with_dishes(
    session: Session,
    cart_id: UUID,
) -> tuple[Restaurant | None, list[tuple[CartItem, Dish, list[str]]]]:
    """Load restaurant, line items, live dish prices, and sorted allergens for a cart ID."""
    restaurant = session.scalar(
        select(Restaurant)
        .join(Cart, Cart.restaurant_id == Restaurant.id)
        .where(Cart.id == cart_id)
    )
    return restaurant, _load_cart_items_and_allergens(session, cart_id)


def get_active_cart_view(
    session: Session,
    user_id: UUID,
) -> tuple[Cart, Restaurant | None, list[tuple[CartItem, Dish, list[str]]]] | None:
    """Load the user's active cart, restaurant, items, live dish prices, and allergens (no N+1)."""
    cart_stmt = (
        select(Cart, Restaurant)
        .outerjoin(Restaurant, Cart.restaurant_id == Restaurant.id)
        .where(
            Cart.user_id == user_id,
            Cart.status == "active",
        )
    )
    cart_row = session.execute(cart_stmt).first()
    if cart_row is None:
        return None

    cart, restaurant = cart_row
    items = _load_cart_items_and_allergens(session, cart.id)
    return cart, restaurant, items


def create_active_cart(
    session: Session,
    user_id: UUID,
    restaurant_id: str | None = None,
) -> Cart:
    """Insert a new active cart row (flushes without committing)."""
    cart = Cart(
        user_id=user_id,
        restaurant_id=restaurant_id,
        status="active",
        version=1,
    )
    session.add(cart)
    session.flush()
    return cart


def get_dish_with_restaurant_and_allergens(
    session: Session,
    dish_id: str,
) -> tuple[Dish, Restaurant, list[str]] | None:
    """Fetch a dish joined with its parent restaurant and sorted allergens."""
    stmt = (
        select(Dish, Restaurant)
        .join(Restaurant, Dish.restaurant_id == Restaurant.id)
        .where(Dish.id == dish_id)
    )
    row = session.execute(stmt).first()
    if row is None:
        return None
    dish, restaurant = row
    allergens = load_dish_allergens_map(session, [dish.id]).get(dish.id, [])
    return dish, restaurant, allergens


def get_user_budget(session: Session, user_id: UUID) -> Decimal | None:
    """Return the user's stored INR budget cap, or None if unlimited/missing."""
    return session.scalar(
        select(UserProfile.budget).where(UserProfile.user_id == user_id)
    )


def get_user_diet_and_allergens(
    session: Session,
    user_id: UUID,
) -> tuple[str, set[str]] | None:
    """Return `(diet, excluded_allergen_codes)` from the user's stored profile."""
    diet = session.scalar(
        select(UserProfile.diet).where(UserProfile.user_id == user_id)
    )
    if diet is None:
        return None
    codes = set(
        session.scalars(
            select(UserProfileAllergen.allergen_code).where(
                UserProfileAllergen.user_id == user_id
            )
        ).all()
    )
    return diet, codes


def get_cart_item_by_id(
    session: Session,
    cart_id: UUID,
    item_id: UUID,
) -> CartItem | None:
    """Fetch a cart item scoped strictly to `cart_id`."""
    stmt = select(CartItem).where(
        CartItem.id == item_id,
        CartItem.cart_id == cart_id,
    )
    return session.scalar(stmt)


def get_cart_item_by_cart_and_dish(
    session: Session,
    cart_id: UUID,
    dish_id: str,
) -> CartItem | None:
    """Fetch an existing cart line for `(cart_id, dish_id)`."""
    stmt = select(CartItem).where(
        CartItem.cart_id == cart_id,
        CartItem.dish_id == dish_id,
    )
    return session.scalar(stmt)


def add_cart_item(
    session: Session,
    *,
    cart_id: UUID,
    restaurant_id: str,
    dish_id: str,
    quantity: int,
) -> CartItem:
    """Insert a new cart item (flushes without committing)."""
    item = CartItem(
        cart_id=cart_id,
        restaurant_id=restaurant_id,
        dish_id=dish_id,
        quantity=quantity,
    )
    session.add(item)
    session.flush()
    return item


def update_cart_item_quantity(
    session: Session,
    item: CartItem,
    quantity: int,
    updated_at: datetime,
) -> CartItem:
    """Update item quantity (flushes without committing)."""
    item.quantity = quantity
    item.updated_at = updated_at
    session.flush()
    return item


def delete_cart_item(session: Session, item: CartItem) -> None:
    """Delete a single cart item (flushes without committing)."""
    session.delete(item)
    session.flush()


def count_cart_items(session: Session, cart_id: UUID) -> int:
    """Count remaining items in `cart_id`."""
    return int(
        session.scalar(
            select(func.count(CartItem.id)).where(CartItem.cart_id == cart_id)
        )
        or 0
    )


def delete_all_cart_items(session: Session, cart_id: UUID) -> int:
    """Delete all items belonging to `cart_id` (flushes without committing)."""
    result = session.execute(delete(CartItem).where(CartItem.cart_id == cart_id))
    session.flush()
    return int(result.rowcount or 0)
