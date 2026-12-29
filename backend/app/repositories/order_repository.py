"""SQLAlchemy 2.x repository for checkout previews, orders, and order items."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models.cart import Cart
from app.models.catalog import Restaurant
from app.models.checkout import OrderPreview
from app.models.order import Order, OrderItem
from app.models.user import UserProfile, UserProfileAllergen


def get_cart_by_id_for_update(session: Session, cart_id: UUID) -> Cart | None:
    """Lock and return a cart row by primary key regardless of current status."""
    stmt = select(Cart).where(Cart.id == cart_id).with_for_update()
    return session.scalar(stmt)


def get_user_profile_for_checkout(
    session: Session,
    user_id: UUID,
) -> tuple[UserProfile, set[str]] | None:
    """Return `(UserProfile, excluded_allergens)` for checkout and ETA calculation."""
    profile = session.scalar(select(UserProfile).where(UserProfile.user_id == user_id))
    if profile is None:
        return None
    allergens = set(
        session.scalars(
            select(UserProfileAllergen.allergen_code).where(
                UserProfileAllergen.user_id == user_id
            )
        ).all()
    )
    return profile, allergens


def create_order_preview(
    session: Session,
    *,
    token_hash: str,
    user_id: UUID,
    cart_id: UUID,
    restaurant_id: str,
    cart_version: int,
    cart_hash: str,
    items_snapshot: list[dict[str, Any]],
    subtotal: Decimal,
    delivery_fee: Decimal,
    tax_amount: Decimal,
    total_amount: Decimal,
    eta_minutes: int,
    delivery_address_snapshot: str | None,
    requires_high_value_confirm: bool,
    created_at: datetime,
    expires_at: datetime,
) -> OrderPreview:
    """Insert a new server-issued checkout preview (flushes without committing)."""
    preview = OrderPreview(
        token_hash=token_hash,
        user_id=user_id,
        cart_id=cart_id,
        restaurant_id=restaurant_id,
        cart_version=cart_version,
        cart_hash=cart_hash,
        items_snapshot=items_snapshot,
        subtotal=subtotal,
        delivery_fee=delivery_fee,
        tax_amount=tax_amount,
        total_amount=total_amount,
        eta_minutes=eta_minutes,
        delivery_address_snapshot=delivery_address_snapshot,
        requires_high_value_confirm=requires_high_value_confirm,
        created_at=created_at,
        expires_at=expires_at,
    )
    session.add(preview)
    session.flush()
    return preview


def get_preview_by_id_and_user(
    session: Session,
    preview_id: UUID,
    user_id: UUID,
) -> OrderPreview | None:
    """Lookup a preview strictly scoped to its owning user (no cross-user leakage)."""
    stmt = select(OrderPreview).where(
        OrderPreview.id == preview_id,
        OrderPreview.user_id == user_id,
    )
    return session.scalar(stmt)


def claim_preview_atomically(
    session: Session,
    *,
    preview_id: UUID,
    token_hash: str,
    user_id: UUID,
    now_ts: datetime,
) -> OrderPreview | None:
    """Atomically mark an unexpired, unconsumed preview as consumed via single UPDATE.

    Returns the claimed `OrderPreview` if this transaction won the claim, or `None`
    if missing, unauthorized, expired, or already consumed.
    """
    stmt = (
        update(OrderPreview)
        .where(
            OrderPreview.id == preview_id,
            OrderPreview.token_hash == token_hash,
            OrderPreview.user_id == user_id,
            OrderPreview.consumed_at.is_(None),
            OrderPreview.expires_at > now_ts,
        )
        .values(consumed_at=func.greatest(now_ts, OrderPreview.created_at))
        .returning(OrderPreview)
    )
    claimed = session.scalar(stmt)
    if claimed is not None:
        session.flush()
    return claimed


def create_order(
    session: Session,
    *,
    user_id: UUID,
    restaurant_id: str,
    source_cart_id: UUID,
    preview_id: UUID,
    subtotal: Decimal,
    delivery_fee: Decimal,
    tax_amount: Decimal,
    total_amount: Decimal,
    delivery_address_snapshot: str | None,
    eta_minutes_snapshot: int,
    high_value_confirmed: bool,
    high_value_confirmed_at: datetime | None,
    created_at: datetime,
) -> Order:
    """Insert a confirmed order row (flushes without committing)."""
    order = Order(
        user_id=user_id,
        restaurant_id=restaurant_id,
        source_cart_id=source_cart_id,
        preview_id=preview_id,
        status="confirmed",
        subtotal=subtotal,
        delivery_fee=delivery_fee,
        tax_amount=tax_amount,
        total_amount=total_amount,
        delivery_address_snapshot=delivery_address_snapshot,
        eta_minutes_snapshot=eta_minutes_snapshot,
        high_value_confirmed=high_value_confirmed,
        high_value_confirmed_at=high_value_confirmed_at,
        created_at=created_at,
        updated_at=created_at,
    )
    session.add(order)
    session.flush()
    return order


def create_order_items(
    session: Session,
    *,
    order_id: UUID,
    items: list[OrderItem],
) -> list[OrderItem]:
    """Attach and flush immutable `OrderItem` snapshot rows."""
    for item in items:
        item.order_id = order_id
        session.add(item)
    session.flush()
    return items


def _load_order_items_map(
    session: Session,
    order_ids: list[UUID],
) -> dict[UUID, list[OrderItem]]:
    """Batch-load order items for multiple orders in one query (no N+1)."""
    if not order_ids:
        return {}
    stmt = (
        select(OrderItem)
        .where(OrderItem.order_id.in_(order_ids))
        .order_by(OrderItem.order_id.asc(), OrderItem.dish_id.asc(), OrderItem.id.asc())
    )
    grouped: dict[UUID, list[OrderItem]] = defaultdict(list)
    for item in session.scalars(stmt).all():
        grouped[item.order_id].append(item)
    return grouped


def load_order_items(session: Session, order_id: UUID) -> list[OrderItem]:
    """Load items for a single order ordered deterministically."""
    return _load_order_items_map(session, [order_id]).get(order_id, [])


def list_orders_by_user(
    session: Session,
    user_id: UUID,
    *,
    limit: int,
    offset: int,
) -> tuple[list[tuple[Order, str, list[OrderItem]]], int]:
    """Return paginated `(order, restaurant_name, items)` rows and total count."""
    total = int(
        session.scalar(
            select(func.count(Order.id)).where(Order.user_id == user_id)
        )
        or 0
    )
    if total == 0:
        return [], 0

    stmt = (
        select(Order, Restaurant.name)
        .join(Restaurant, Order.restaurant_id == Restaurant.id)
        .where(Order.user_id == user_id)
        .order_by(Order.created_at.desc(), Order.id.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = session.execute(stmt).all()
    items_map = _load_order_items_map(session, [order.id for order, _name in rows])
    return [(order, rest_name, items_map.get(order.id, [])) for order, rest_name in rows], total


def get_order_by_id(
    session: Session,
    order_id: UUID,
    *,
    for_update: bool = False,
) -> tuple[Order, str] | None:
    """Return `(order, restaurant_name)` by order ID (internal/service use only)."""
    stmt = (
        select(Order, Restaurant.name)
        .join(Restaurant, Order.restaurant_id == Restaurant.id)
        .where(Order.id == order_id)
    )
    if for_update:
        stmt = stmt.with_for_update(of=Order)
    row = session.execute(stmt).first()
    if row is None:
        return None
    return row[0], row[1]


def get_order_by_id_and_user(
    session: Session,
    order_id: UUID,
    user_id: UUID,
    *,
    for_update: bool = False,
) -> tuple[Order, str] | None:
    """Return `(order, restaurant_name)` scoped strictly to `user_id`."""
    stmt = (
        select(Order, Restaurant.name)
        .join(Restaurant, Order.restaurant_id == Restaurant.id)
        .where(Order.id == order_id, Order.user_id == user_id)
    )
    if for_update:
        stmt = stmt.with_for_update(of=Order)
    row = session.execute(stmt).first()
    if row is None:
        return None
    return row[0], row[1]


def get_order_detail_by_id_and_user(
    session: Session,
    order_id: UUID,
    user_id: UUID,
) -> tuple[Order, str, list[OrderItem]] | None:
    """Return `(order, restaurant_name, items)` scoped strictly to `user_id`."""
    row = get_order_by_id_and_user(session, order_id, user_id)
    if row is None:
        return None
    order, restaurant_name = row
    return order, restaurant_name, load_order_items(session, order.id)


def get_order_detail_by_preview_and_user(
    session: Session,
    preview_id: UUID,
    user_id: UUID,
) -> tuple[Order, str, list[OrderItem]] | None:
    """Return `(order, restaurant_name, items)` for reconciliation, scoped strictly to `user_id`."""
    stmt = (
        select(Order, Restaurant.name)
        .join(Restaurant, Order.restaurant_id == Restaurant.id)
        .where(Order.preview_id == preview_id, Order.user_id == user_id)
    )
    row = session.execute(stmt).first()
    if row is None:
        return None
    order, restaurant_name = row[0], row[1]
    return order, restaurant_name, load_order_items(session, order.id)
