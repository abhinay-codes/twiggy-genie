"""Checkout OrderPreview ORM model."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import (
    CHAR,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base

if TYPE_CHECKING:
    from app.models.cart import Cart
    from app.models.catalog import Restaurant
    from app.models.order import Order
    from app.models.user import User


class OrderPreview(Base):
    """Server-issued, hashed, expiring, single-use checkout preview."""

    __tablename__ = "order_previews"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_order_previews_token_hash"),
        UniqueConstraint("id", "user_id", name="uq_order_previews_id_user"),
        UniqueConstraint(
            "id", "user_id", "restaurant_id", name="uq_order_previews_id_user_rest"
        ),
        UniqueConstraint(
            "id",
            "user_id",
            "cart_id",
            "restaurant_id",
            name="uq_order_previews_id_user_cart_rest",
        ),
        ForeignKeyConstraint(
            ["cart_id", "user_id", "restaurant_id"],
            ["carts.id", "carts.user_id", "carts.restaurant_id"],
            name="fk_order_previews_cart_user_rest",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
        ),
        CheckConstraint("token_hash ~ '^[0-9a-f]{64}$'", name="token_hash_hex"),
        CheckConstraint("cart_hash ~ '^[0-9a-f]{64}$'", name="cart_hash_hex"),
        CheckConstraint("cart_version >= 1", name="cart_version_positive"),
        CheckConstraint("jsonb_typeof(items_snapshot) = 'array'", name="items_snapshot_array"),
        CheckConstraint("subtotal > 0", name="subtotal_positive"),
        CheckConstraint("delivery_fee >= 0", name="delivery_fee_non_negative"),
        CheckConstraint("tax_amount >= 0", name="tax_amount_non_negative"),
        CheckConstraint(
            "total_amount = subtotal + delivery_fee + tax_amount",
            name="total_arithmetic",
        ),
        CheckConstraint("eta_minutes > 0", name="eta_positive"),
        CheckConstraint(
            "requires_high_value_confirm = (total_amount > 2000)",
            name="high_value_flag",
        ),
        CheckConstraint("expires_at > created_at", name="expiry"),
        CheckConstraint("consumed_at IS NULL OR consumed_at >= created_at", name="consumed"),
        Index(
            "idx_order_previews_cart_active",
            "cart_id",
            "expires_at",
            postgresql_where=text("consumed_at IS NULL"),
        ),
        Index(
            "idx_order_previews_expires_at",
            "expires_at",
            postgresql_where=text("consumed_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    token_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    user_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    cart_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    restaurant_id: Mapped[str] = mapped_column(String(16), nullable=False)
    cart_version: Mapped[int] = mapped_column(Integer, nullable=False)
    cart_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    items_snapshot: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    subtotal: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    delivery_fee: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), nullable=False, default=Decimal("0.00"), server_default=text("0.00")
    )
    tax_amount: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), nullable=False, default=Decimal("0.00"), server_default=text("0.00")
    )
    total_amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    eta_minutes: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    delivery_address_snapshot: Mapped[str | None] = mapped_column(Text, nullable=True)
    requires_high_value_confirm: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    cart: Mapped[Cart] = relationship(
        back_populates="previews",
        foreign_keys="[OrderPreview.cart_id, OrderPreview.user_id, OrderPreview.restaurant_id]",
    )
    user: Mapped[User] = relationship(
        primaryjoin="foreign(OrderPreview.user_id) == User.id",
        back_populates="order_previews",
        viewonly=True,
    )
    restaurant: Mapped[Restaurant] = relationship(
        primaryjoin="foreign(OrderPreview.restaurant_id) == Restaurant.id",
        back_populates="order_previews",
        viewonly=True,
    )
    order: Mapped[Order | None] = relationship(
        back_populates="preview",
        uselist=False,
        primaryjoin="OrderPreview.id == Order.preview_id",
        foreign_keys="[Order.preview_id]",
        viewonly=True,
    )
