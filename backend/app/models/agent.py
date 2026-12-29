"""ORM models for LangGraph conversation ownership and encrypted preview secret vault."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class AgentConversation(Base):
    """Ownership and lifecycle record binding one LangGraph `thread_id` to one user."""

    __tablename__ = "agent_conversations"
    __table_args__ = (
        UniqueConstraint(
            "conversation_id",
            "user_id",
            name="uq_agent_conversations_conv_user",
        ),
        CheckConstraint(
            "status IN ('active', 'awaiting_confirmation', 'completed', 'expired', 'closed')",
            name="status_valid",
        ),
        CheckConstraint(
            "(active_turn_token IS NULL) = (active_turn_expires_at IS NULL)",
            name="turn_lock_pair",
        ),
        CheckConstraint("updated_at >= created_at", name="timestamps"),
        CheckConstraint("expires_at > created_at", name="expiry"),
        Index("idx_agent_conversations_user_status", "user_id", "status"),
        Index("idx_agent_conversations_expires_at", "expires_at"),
    )

    conversation_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE", onupdate="NO ACTION"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="active",
        server_default=text("'active'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    active_turn_token: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        nullable=True,
    )
    active_turn_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class AgentPendingPreview(Base):
    """Encrypted, leased, single-use vault storing checkout confirmation tokens outside checkpoints."""

    __tablename__ = "agent_pending_previews"
    __table_args__ = (
        ForeignKeyConstraint(
            ["conversation_id", "user_id"],
            ["agent_conversations.conversation_id", "agent_conversations.user_id"],
            name="fk_agent_pending_previews_conv_user",
            ondelete="CASCADE",
            onupdate="NO ACTION",
        ),
        ForeignKeyConstraint(
            ["preview_id", "user_id"],
            ["order_previews.id", "order_previews.user_id"],
            name="fk_agent_pending_previews_preview_user",
            ondelete="CASCADE",
            onupdate="NO ACTION",
        ),
        CheckConstraint(
            "status IN ('available', 'leased', 'reconciliation_required', 'consumed', 'cancelled', 'superseded')",
            name="status_valid",
        ),
        CheckConstraint("total_amount > 0", name="total_positive"),
        CheckConstraint("expires_at > created_at", name="expiry"),
        CheckConstraint(
            "consumed_at IS NULL OR consumed_at >= created_at",
            name="consumed",
        ),
        CheckConstraint(
            "(status = 'consumed' AND consumed_at IS NOT NULL) "
            "OR (status <> 'consumed' AND consumed_at IS NULL)",
            name="consumed_state",
        ),
        CheckConstraint(
            "(status = 'leased' AND lease_token IS NOT NULL AND leased_at IS NOT NULL "
            "AND lease_expires_at IS NOT NULL AND lease_expires_at > leased_at) "
            "OR (status <> 'leased' AND lease_token IS NULL)",
            name="lease_state",
        ),
        CheckConstraint(
            "status <> 'cancelled' OR cancelled_at IS NOT NULL",
            name="cancelled_state",
        ),
        CheckConstraint(
            "status <> 'superseded' OR superseded_at IS NOT NULL",
            name="superseded_state",
        ),
        CheckConstraint(
            "order_id IS NULL OR status = 'consumed'",
            name="order_state",
        ),
        CheckConstraint(
            "btrim(encrypted_confirmation_token) <> ''",
            name="enc_token_not_blank",
        ),
        Index(
            "uq_agent_pending_previews_active_preview",
            "preview_id",
            unique=True,
            postgresql_where=text(
                "status IN ('available', 'leased', 'reconciliation_required')"
            ),
        ),
        Index(
            "idx_agent_pending_previews_conv_user",
            "conversation_id",
            "user_id",
        ),
        Index(
            "idx_agent_pending_previews_conv_user_status",
            "conversation_id",
            "user_id",
            "status",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    conversation_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "agent_conversations.conversation_id",
            ondelete="CASCADE",
            onupdate="NO ACTION",
        ),
        nullable=False,
    )
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE", onupdate="NO ACTION"),
        nullable=False,
    )
    preview_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("order_previews.id", ondelete="CASCADE", onupdate="NO ACTION"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="available",
        server_default=text("'available'"),
    )
    encrypted_confirmation_token: Mapped[str] = mapped_column(Text, nullable=False)
    encrypted_high_value_confirmation_token: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    total_amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    lease_token: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        nullable=True,
    )
    leased_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    order_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="SET NULL", onupdate="NO ACTION"),
        nullable=True,
    )
    consumed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    superseded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    last_failure_code: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
