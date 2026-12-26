"""Cart and CartItem ORM models with composite FKs for single-restaurant integrity."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.catalog import Dish, Restaurant
    from app.models.checkout import OrderPreview
    from app.models.order import Order
    from app.models.user import User


class Cart(TimestampMixin, Base):
    """User shopping cart (historical retained; at most one active per user)."""

    __tablename__ = "carts"
    __table_args__ = (
        UniqueConstraint("id", "restaurant_id", name="uq_carts_id_restaurant"),
        UniqueConstraint("id", "user_id", "restaurant_id", name="uq_carts_id_user_restaurant"),
        CheckConstraint(
            "status IN ('active', 'checked_out', 'abandoned')",
            name="status_valid",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("updated_at >= created_at", name="timestamps"),
        Index(
            "uq_carts_one_active_per_user",
            "user_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        Index("idx_carts_user_created", "user_id", text("created_at DESC")),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT", onupdate="NO ACTION"),
        nullable=False,
    )
    restaurant_id: Mapped[str | None] = mapped_column(
        String(16),
        ForeignKey("restaurants.id", ondelete="RESTRICT", onupdate="NO ACTION"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="active", server_default=text("'active'")
    )
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )

    user: Mapped[User] = relationship(back_populates="carts")
    restaurant: Mapped[Restaurant | None] = relationship(back_populates="carts")
    items: Mapped[list[CartItem]] = relationship(
        back_populates="cart",
        foreign_keys="[CartItem.cart_id, CartItem.restaurant_id]",
        cascade="all, delete-orphan",
        passive_deletes=True,
        overlaps="cart_items,dish",
    )
    previews: Mapped[list[OrderPreview]] = relationship(
        back_populates="cart",
        foreign_keys="[OrderPreview.cart_id, OrderPreview.user_id, OrderPreview.restaurant_id]",
        overlaps="order_previews,restaurant,user",
        passive_deletes=True,
    )
    order: Mapped[Order | None] = relationship(
        back_populates="source_cart",
        uselist=False,
        primaryjoin="Cart.id == foreign(Order.source_cart_id)",
        viewonly=True,
    )


class CartItem(TimestampMixin, Base):
    """Line item enforcing cart-restaurant and dish-restaurant match via composite FKs."""

    __tablename__ = "cart_items"
    __table_args__ = (
        UniqueConstraint("cart_id", "dish_id", name="uq_cart_items_cart_dish"),
        ForeignKeyConstraint(
            ["cart_id", "restaurant_id"],
            ["carts.id", "carts.restaurant_id"],
            name="fk_cart_items_cart_restaurant",
            ondelete="CASCADE",
            onupdate="NO ACTION",
        ),
        ForeignKeyConstraint(
            ["dish_id", "restaurant_id"],
            ["dishes.id", "dishes.restaurant_id"],
            name="fk_cart_items_dish_restaurant",
            ondelete="RESTRICT",
            onupdate="NO ACTION",
        ),
        CheckConstraint("quantity > 0 AND quantity <= 100", name="quantity_range"),
        CheckConstraint("updated_at >= created_at", name="timestamps"),
        Index("idx_cart_items_dish_id", "dish_id"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    cart_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    restaurant_id: Mapped[str] = mapped_column(String(16), nullable=False)
    dish_id: Mapped[str] = mapped_column(String(16), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)

    cart: Mapped[Cart] = relationship(
        back_populates="items",
        foreign_keys="[CartItem.cart_id, CartItem.restaurant_id]",
        overlaps="cart_items,dish",
    )
    dish: Mapped[Dish] = relationship(
        back_populates="cart_items",
        foreign_keys="[CartItem.dish_id, CartItem.restaurant_id]",
        overlaps="cart,items",
    )
