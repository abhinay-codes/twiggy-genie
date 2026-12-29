"""User, profile, profile allergen, and hashed auth-token ORM models."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import (
    CHAR,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.cart import Cart
    from app.models.catalog import Allergen
    from app.models.checkout import OrderPreview
    from app.models.order import Order


class User(TimestampMixin, Base):
    """Account identity supporting both registered and `/api/eval/token` eval users."""

    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("email", name="uq_users_email"),
        CheckConstraint("role IN ('customer', 'eval_user', 'admin')", name="role_valid"),
        CheckConstraint(
            "is_eval_user = true OR (email IS NOT NULL AND password_hash IS NOT NULL)",
            name="registered_credentials",
        ),
        CheckConstraint("NOT is_eval_user OR role = 'eval_user'", name="eval_role"),
        CheckConstraint("updated_at >= created_at", name="timestamps"),
        Index("idx_users_active_role", "is_active", "role"),
        Index(
            "uq_users_email_lower",
            text("lower(email)"),
            unique=True,
            postgresql_where=text("email IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    password_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    role: Mapped[str] = mapped_column(
        String(24), nullable=False, default="customer", server_default=text("'customer'")
    )
    is_eval_user: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )

    profile: Mapped[UserProfile | None] = relationship(
        back_populates="user",
        uselist=False,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    auth_tokens: Mapped[list[AuthToken]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    carts: Mapped[list[Cart]] = relationship(
        back_populates="user",
        passive_deletes=True,
    )
    order_previews: Mapped[list[OrderPreview]] = relationship(
        back_populates="user",
        primaryjoin="User.id == foreign(OrderPreview.user_id)",
        viewonly=True,
    )
    orders: Mapped[list[Order]] = relationship(
        back_populates="user",
        primaryjoin="User.id == foreign(Order.user_id)",
        viewonly=True,
    )


class UserProfile(Base):
    """Dietary, city, optional budget, and delivery coordinates for a user (1:1)."""

    __tablename__ = "user_profiles"
    __table_args__ = (
        CheckConstraint(
            "diet IN ('veg', 'jain', 'eggetarian', 'nonveg')",
            name="diet_valid",
        ),
        CheckConstraint("btrim(city) <> ''", name="city_not_blank"),
        CheckConstraint("budget IS NULL OR budget > 0", name="budget_positive"),
        CheckConstraint(
            "delivery_lat IS NULL OR delivery_lat BETWEEN -90 AND 90",
            name="delivery_lat_range",
        ),
        CheckConstraint(
            "delivery_lng IS NULL OR delivery_lng BETWEEN -180 AND 180",
            name="delivery_lng_range",
        ),
        CheckConstraint(
            "(delivery_lat IS NULL) = (delivery_lng IS NULL)",
            name="coords_pair",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE", onupdate="NO ACTION"),
        primary_key=True,
    )
    diet: Mapped[str] = mapped_column(
        String(16), nullable=False, default="nonveg", server_default=text("'nonveg'")
    )
    city: Mapped[str] = mapped_column(String(80), nullable=False)
    budget: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    delivery_address: Mapped[str | None] = mapped_column(Text, nullable=True)
    delivery_lat: Mapped[Decimal | None] = mapped_column(Numeric(9, 6), nullable=True)
    delivery_lng: Mapped[Decimal | None] = mapped_column(Numeric(9, 6), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    user: Mapped[User] = relationship(back_populates="profile")
    allergen_links: Mapped[list[UserProfileAllergen]] = relationship(
        back_populates="user_profile",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class UserProfileAllergen(Base):
    """Normalized many-to-many mapping of allergens excluded by a user profile."""

    __tablename__ = "user_profile_allergens"

    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("user_profiles.user_id", ondelete="CASCADE", onupdate="NO ACTION"),
        primary_key=True,
    )
    allergen_code: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("allergens.code", ondelete="RESTRICT", onupdate="CASCADE"),
        primary_key=True,
    )

    user_profile: Mapped[UserProfile] = relationship(back_populates="allergen_links")
    allergen: Mapped[Allergen] = relationship(back_populates="user_profile_links")


class AuthToken(Base):
    """Hashed opaque bearer tokens supporting scope, expiry, and revocation."""

    __tablename__ = "auth_tokens"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_auth_tokens_hash"),
        CheckConstraint("token_hash ~ '^[0-9a-f]{64}$'", name="token_hash_hex"),
        CheckConstraint("token_scope IN ('api', 'eval', 'mcp')", name="scope_valid"),
        CheckConstraint("expires_at > created_at", name="expiry"),
        CheckConstraint("revoked_at IS NULL OR revoked_at >= created_at", name="revoked"),
        CheckConstraint("last_used_at IS NULL OR last_used_at >= created_at", name="last_used"),
        Index(
            "idx_auth_tokens_user_active",
            "user_id",
            "expires_at",
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE", onupdate="NO ACTION"),
        nullable=False,
    )
    token_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    token_scope: Mapped[str] = mapped_column(
        String(32), nullable=False, default="api", server_default=text("'api'")
    )
    label: Mapped[str | None] = mapped_column(String(80), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    user: Mapped[User] = relationship(back_populates="auth_tokens")
