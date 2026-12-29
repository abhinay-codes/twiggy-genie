"""Catalog ORM models: restaurants, dishes, allergens, dish_allergens."""

from __future__ import annotations

from datetime import datetime, time
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    SmallInteger,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.cart import Cart, CartItem
    from app.models.checkout import OrderPreview
    from app.models.order import Order, OrderItem
    from app.models.user import UserProfileAllergen


class Restaurant(TimestampMixin, Base):
    """Master catalog table preserving seed IDs `R001`–`R120` verbatim."""

    __tablename__ = "restaurants"
    __table_args__ = (
        CheckConstraint("btrim(name) <> ''", name="name_not_blank"),
        CheckConstraint("btrim(city) <> ''", name="city_not_blank"),
        CheckConstraint("btrim(cuisine) <> ''", name="cuisine_not_blank"),
        CheckConstraint("lat BETWEEN -90 AND 90", name="lat_range"),
        CheckConstraint("lng BETWEEN -180 AND 180", name="lng_range"),
        CheckConstraint("rating BETWEEN 0.0 AND 5.0", name="rating_range"),
        CheckConstraint("open_time <> close_time", name="open_close_distinct"),
        CheckConstraint("price_band BETWEEN 1 AND 4", name="price_band_range"),
        CheckConstraint("updated_at >= created_at", name="timestamps"),
        Index(
            "idx_restaurants_city_cuisine_open",
            "city",
            "cuisine",
            "is_open",
            postgresql_where=text("is_active = true"),
        ),
        Index(
            "idx_restaurants_city_rating",
            "city",
            text("rating DESC"),
            postgresql_where=text("is_active = true AND is_open = true"),
        ),
        Index(
            "idx_restaurants_lower_city_active",
            text("lower(city)"),
            postgresql_where=text("is_active = true"),
        ),
        Index(
            "idx_restaurants_lower_cuisine_active",
            text("lower(cuisine)"),
            postgresql_where=text("is_active = true"),
        ),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    city: Mapped[str] = mapped_column(String(80), nullable=False)
    cuisine: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("''")
    )
    lat: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    lng: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    rating: Mapped[Decimal] = mapped_column(Numeric(2, 1), nullable=False)
    open_time: Mapped[time] = mapped_column(Time(), nullable=False)
    close_time: Mapped[time] = mapped_column(Time(), nullable=False)
    is_open: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    price_band: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )

    dishes: Mapped[list[Dish]] = relationship(
        back_populates="restaurant",
        passive_deletes=True,
    )
    carts: Mapped[list[Cart]] = relationship(
        back_populates="restaurant",
        passive_deletes=True,
    )
    order_previews: Mapped[list[OrderPreview]] = relationship(
        back_populates="restaurant",
        primaryjoin="Restaurant.id == foreign(OrderPreview.restaurant_id)",
        viewonly=True,
    )
    orders: Mapped[list[Order]] = relationship(
        back_populates="restaurant",
        primaryjoin="Restaurant.id == foreign(Order.restaurant_id)",
        viewonly=True,
    )


class Dish(TimestampMixin, Base):
    """Menu items preserving seed IDs `D0001`–`D3000`. Duplicate names allowed."""

    __tablename__ = "dishes"
    __table_args__ = (
        UniqueConstraint("id", "restaurant_id", name="uq_dishes_id_restaurant"),
        CheckConstraint("btrim(name) <> ''", name="name_not_blank"),
        CheckConstraint("veg_type IN ('veg', 'egg', 'nonveg')", name="veg_type_valid"),
        CheckConstraint("NOT jain_friendly OR veg_type = 'veg'", name="jain_implies_veg"),
        CheckConstraint("spice_level BETWEEN 0 AND 5", name="spice_level_range"),
        CheckConstraint("price > 0", name="price_positive"),
        CheckConstraint("prep_minutes > 0", name="prep_minutes_positive"),
        CheckConstraint("rating BETWEEN 0.0 AND 5.0", name="rating_range"),
        CheckConstraint("updated_at >= created_at", name="timestamps"),
        Index("idx_dishes_restaurant_id", "restaurant_id"),
        Index(
            "idx_dishes_restaurant_diet_price",
            "restaurant_id",
            "veg_type",
            "jain_friendly",
            "price",
            postgresql_where=text("is_available = true"),
        ),
        Index(
            "idx_dishes_price_prep",
            "price",
            "prep_minutes",
            postgresql_where=text("is_available = true"),
        ),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    restaurant_id: Mapped[str] = mapped_column(
        String(16),
        ForeignKey("restaurants.id", ondelete="RESTRICT", onupdate="NO ACTION"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    veg_type: Mapped[str] = mapped_column(String(16), nullable=False)
    jain_friendly: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    spice_level: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    prep_minutes: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    rating: Mapped[Decimal] = mapped_column(Numeric(2, 1), nullable=False)
    is_available: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )

    restaurant: Mapped[Restaurant] = relationship(back_populates="dishes")
    allergen_links: Mapped[list[DishAllergen]] = relationship(
        back_populates="dish",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    cart_items: Mapped[list[CartItem]] = relationship(
        back_populates="dish",
        foreign_keys="[CartItem.dish_id, CartItem.restaurant_id]",
        overlaps="cart,items",
        passive_deletes=True,
    )
    order_items: Mapped[list[OrderItem]] = relationship(
        back_populates="dish",
        passive_deletes=True,
    )


class Allergen(Base):
    """Canonical food allergen lookup vocabulary."""

    __tablename__ = "allergens"
    __table_args__ = (
        UniqueConstraint("display_name", name="uq_allergens_display_name"),
        CheckConstraint("code = lower(code) AND btrim(code) <> ''", name="code_canonical"),
        CheckConstraint("btrim(display_name) <> ''", name="display_name_not_blank"),
    )

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    dish_links: Mapped[list[DishAllergen]] = relationship(
        back_populates="allergen",
        passive_deletes=True,
    )
    user_profile_links: Mapped[list[UserProfileAllergen]] = relationship(
        back_populates="allergen",
        passive_deletes=True,
    )


class DishAllergen(Base):
    """Normalized many-to-many association between dishes and allergens."""

    __tablename__ = "dish_allergens"
    __table_args__ = (
        Index("idx_dish_allergens_allergen_dish", "allergen_code", "dish_id"),
    )

    dish_id: Mapped[str] = mapped_column(
        String(16),
        ForeignKey("dishes.id", ondelete="CASCADE", onupdate="NO ACTION"),
        primary_key=True,
    )
    allergen_code: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("allergens.code", ondelete="RESTRICT", onupdate="CASCADE"),
        primary_key=True,
    )

    dish: Mapped[Dish] = relationship(back_populates="allergen_links")
    allergen: Mapped[Allergen] = relationship(back_populates="dish_links")
