"""Order and OrderItem ORM models preserving immutable purchase-time snapshots."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.cart import Cart
    from app.models.catalog import Dish, Restaurant
    from app.models.checkout import OrderPreview
    from app.models.user import User


class Order(TimestampMixin, Base):
    """Committed/historical order with composite preview FKs and audit fields."""

    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("source_cart_id", name="uq_orders_source_cart"),
        UniqueConstraint("preview_id", name="uq_orders_preview_id"),
        ForeignKeyConstraint(
            ["preview_id", "user_id", "restaurant_id"],
            [
                "order_previews.id",
                "order_previews.user_id",
                "order_previews.restaurant_id",
            ],
            name="fk_orders_preview_user_rest",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
        ),
        ForeignKeyConstraint(
            ["preview_id", "user_id", "source_cart_id", "restaurant_id"],
            [
                "order_previews.id",
                "order_previews.user_id",
                "order_previews.cart_id",
                "order_previews.restaurant_id",
            ],
            name="fk_orders_preview_full",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
        ),
        CheckConstraint(
            "status IN ('confirmed', 'preparing', 'out_for_delivery', 'delivered', 'cancelled')",
            name="status_valid",
        ),
        CheckConstraint("subtotal > 0", name="subtotal_positive"),
        CheckConstraint("delivery_fee >= 0", name="delivery_fee_non_negative"),
        CheckConstraint("tax_amount >= 0", name="tax_amount_non_negative"),
        CheckConstraint(
            "total_amount = subtotal + delivery_fee + tax_amount",
            name="total_arithmetic",
        ),
        CheckConstraint("eta_minutes_snapshot > 0", name="eta_positive"),
        CheckConstraint(
            "total_amount <= 2000 OR high_value_confirmed = true",
            name="high_value_confirm",
        ),
        CheckConstraint(
            "high_value_confirmed = false OR high_value_confirmed_at IS NOT NULL",
            name="high_value_timestamp",
        ),
        CheckConstraint(
            "(status = 'cancelled' AND cancelled_at IS NOT NULL) "
            "OR (status <> 'cancelled' AND cancelled_at IS NULL)",
            name="cancelled_state",
        ),
        CheckConstraint(
            "status = 'cancelled' OR cancellation_reason IS NULL",
            name="cancellation_reason_state",
        ),
        CheckConstraint("updated_at >= created_at", name="timestamps"),
        CheckConstraint(
            "cancelled_at IS NULL OR cancelled_at >= created_at",
            name="cancelled_time",
        ),
        CheckConstraint(
            "high_value_confirmed_at IS NULL OR high_value_confirmed_at >= created_at",
            name="high_value_confirmed_time",
        ),
        CheckConstraint(
            "preparing_at IS NULL OR preparing_at >= created_at",
            name="preparing_time",
        ),
        CheckConstraint(
            "out_for_delivery_at IS NULL OR "
            "(out_for_delivery_at >= created_at AND "
            "(preparing_at IS NULL OR out_for_delivery_at >= preparing_at))",
            name="out_for_delivery_time",
        ),
        CheckConstraint(
            "delivered_at IS NULL OR "
            "(delivered_at >= created_at AND "
            "(out_for_delivery_at IS NULL OR delivered_at >= out_for_delivery_at) AND "
            "(preparing_at IS NULL OR delivered_at >= preparing_at))",
            name="delivered_time",
        ),
        Index("idx_orders_user_created", "user_id", text("created_at DESC")),
        Index(
            "idx_orders_restaurant_status",
            "restaurant_id",
            "status",
            text("created_at DESC"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    restaurant_id: Mapped[str] = mapped_column(String(16), nullable=False)
    source_cart_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    preview_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="confirmed", server_default=text("'confirmed'")
    )
    subtotal: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    delivery_fee: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), nullable=False, default=Decimal("0.00"), server_default=text("0.00")
    )
    tax_amount: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), nullable=False, default=Decimal("0.00"), server_default=text("0.00")
    )
    total_amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    delivery_address_snapshot: Mapped[str | None] = mapped_column(Text, nullable=True)
    eta_minutes_snapshot: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    high_value_confirmed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    high_value_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    preparing_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    out_for_delivery_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancellation_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    preview: Mapped[OrderPreview] = relationship(
        back_populates="order",
        foreign_keys="[Order.preview_id, Order.user_id, Order.restaurant_id]",
        viewonly=True,
    )
    user: Mapped[User] = relationship(
        primaryjoin="foreign(Order.user_id) == User.id",
        back_populates="orders",
        viewonly=True,
    )
    restaurant: Mapped[Restaurant] = relationship(
        primaryjoin="foreign(Order.restaurant_id) == Restaurant.id",
        back_populates="orders",
        viewonly=True,
    )
    source_cart: Mapped[Cart | None] = relationship(
        primaryjoin="foreign(Order.source_cart_id) == Cart.id",
        back_populates="order",
        viewonly=True,
    )
    items: Mapped[list[OrderItem]] = relationship(
        back_populates="order",
        passive_deletes=True,
    )


class OrderItem(Base):
    """Immutable purchase-time line-item snapshot."""

    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("quantity > 0 AND quantity <= 100", name="quantity_range"),
        CheckConstraint("unit_price_snapshot > 0", name="unit_price_positive"),
        CheckConstraint(
            "line_total_snapshot = unit_price_snapshot * quantity",
            name="line_total_arithmetic",
        ),
        CheckConstraint(
            "veg_type_snapshot IN ('veg', 'egg', 'nonveg')",
            name="veg_type_valid",
        ),
        CheckConstraint("jsonb_typeof(allergens_snapshot) = 'array'", name="allergens_array"),
        Index("idx_order_items_order_id", "order_id"),
        Index(
            "idx_order_items_dish_id",
            "dish_id",
            postgresql_where=text("dish_id IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    order_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="RESTRICT", onupdate="NO ACTION"),
        nullable=False,
    )
    dish_id: Mapped[str | None] = mapped_column(
        String(16),
        ForeignKey("dishes.id", ondelete="RESTRICT", onupdate="NO ACTION"),
        nullable=True,
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    dish_name_snapshot: Mapped[str] = mapped_column(String(160), nullable=False)
    unit_price_snapshot: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    line_total_snapshot: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    veg_type_snapshot: Mapped[str] = mapped_column(String(16), nullable=False)
    jain_friendly_snapshot: Mapped[bool] = mapped_column(Boolean, nullable=False)
    allergens_snapshot: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )

    order: Mapped[Order] = relationship(back_populates="items")
    dish: Mapped[Dish | None] = relationship(back_populates="order_items")
