"""Add `agent_conversations` and `agent_pending_previews` tables for Phase 6.2 LangGraph foundation.

Revision ID: 0003_agent_foundation
Revises: 0002_order_lifecycle_timestamps
Create Date: 2026-12-27 16:20:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0003_agent_foundation"
down_revision: str | Sequence[str] | None = "0002_order_lifecycle_timestamps"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "agent_conversations",
        sa.Column(
            "conversation_id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default=sa.text("'active'"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('active', 'awaiting_confirmation', 'completed', 'expired', 'closed')",
            name=op.f("ck_agent_conversations_status_valid"),
        ),
        sa.CheckConstraint(
            "updated_at >= created_at",
            name=op.f("ck_agent_conversations_timestamps"),
        ),
        sa.CheckConstraint(
            "expires_at > created_at",
            name=op.f("ck_agent_conversations_expiry"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_agent_conversations_user_id_users"),
            onupdate="NO ACTION",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "conversation_id",
            name=op.f("pk_agent_conversations"),
        ),
    )
    op.create_index(
        "idx_agent_conversations_user_status",
        "agent_conversations",
        ["user_id", "status"],
        unique=False,
    )
    op.create_index(
        "idx_agent_conversations_expires_at",
        "agent_conversations",
        ["expires_at"],
        unique=False,
    )

    op.create_table(
        "agent_pending_previews",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("preview_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("encrypted_confirmation_token", sa.Text(), nullable=False),
        sa.Column(
            "encrypted_high_value_confirmation_token",
            sa.Text(),
            nullable=True,
        ),
        sa.Column("total_amount", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "total_amount > 0",
            name=op.f("ck_agent_pending_previews_total_positive"),
        ),
        sa.CheckConstraint(
            "expires_at > created_at",
            name=op.f("ck_agent_pending_previews_expiry"),
        ),
        sa.CheckConstraint(
            "consumed_at IS NULL OR consumed_at >= created_at",
            name=op.f("ck_agent_pending_previews_consumed"),
        ),
        sa.CheckConstraint(
            "btrim(encrypted_confirmation_token) <> ''",
            name=op.f("ck_agent_pending_previews_enc_token_not_blank"),
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["agent_conversations.conversation_id"],
            name=op.f("fk_agent_pending_previews_conversation_id_agent_conversations"),
            onupdate="NO ACTION",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_agent_pending_previews_user_id_users"),
            onupdate="NO ACTION",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["preview_id"],
            ["order_previews.id"],
            name=op.f("fk_agent_pending_previews_preview_id_order_previews"),
            onupdate="NO ACTION",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_pending_previews")),
    )
    op.create_index(
        "uq_agent_pending_previews_active_preview",
        "agent_pending_previews",
        ["preview_id"],
        unique=True,
        postgresql_where=sa.text("consumed_at IS NULL"),
    )
    op.create_index(
        "idx_agent_pending_previews_conv_user",
        "agent_pending_previews",
        ["conversation_id", "user_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "idx_agent_pending_previews_conv_user",
        table_name="agent_pending_previews",
    )
    op.drop_index(
        "uq_agent_pending_previews_active_preview",
        table_name="agent_pending_previews",
        postgresql_where=sa.text("consumed_at IS NULL"),
    )
    op.drop_table("agent_pending_previews")
    op.drop_index(
        "idx_agent_conversations_expires_at",
        table_name="agent_conversations",
    )
    op.drop_index(
        "idx_agent_conversations_user_status",
        table_name="agent_conversations",
    )
    op.drop_table("agent_conversations")
