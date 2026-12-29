"""Add composite ownership FKs on `agent_pending_previews` and turn-lock columns on `agent_conversations`.

Revision ID: 0006_agent_preview_ownership_fks
Revises: 0005_users_email_lower_unique
Create Date: 2026-12-27 20:50:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0006_agent_preview_ownership_fks"
down_revision: str | Sequence[str] | None = "0005_users_email_lower_unique"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Pre-flight data integrity checks (online mode only; offline `--sql` skips row queries).
    if not op.get_context().as_sql:
        conn = op.get_bind()
        bad_conv = conn.execute(
            sa.text(
                "SELECT COUNT(*) FROM agent_pending_previews ap "
                "LEFT JOIN agent_conversations ac "
                "  ON ac.conversation_id = ap.conversation_id AND ac.user_id = ap.user_id "
                "WHERE ac.conversation_id IS NULL"
            )
        ).scalar_one()
        if bad_conv:
            raise RuntimeError(
                f"Cannot add fk_agent_pending_previews_conv_user: found {bad_conv} "
                "inconsistent agent_pending_previews row(s)."
            )

        bad_preview = conn.execute(
            sa.text(
                "SELECT COUNT(*) FROM agent_pending_previews ap "
                "LEFT JOIN order_previews op "
                "  ON op.id = ap.preview_id AND op.user_id = ap.user_id "
                "WHERE op.id IS NULL"
            )
        ).scalar_one()
        if bad_preview:
            raise RuntimeError(
                f"Cannot add fk_agent_pending_previews_preview_user: found {bad_preview} "
                "inconsistent agent_pending_previews row(s)."
            )

    # 1. Per-conversation turn-serialization lease columns (GAP-002).
    op.add_column(
        "agent_conversations",
        sa.Column("active_turn_token", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "agent_conversations",
        sa.Column("active_turn_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_agent_conversations_turn_lock_pair"),
        "agent_conversations",
        "(active_turn_token IS NULL) = (active_turn_expires_at IS NULL)",
    )

    # 2. Supporting composite unique keys (GAP-005 / AUTH-007).
    op.create_unique_constraint(
        "uq_agent_conversations_conv_user",
        "agent_conversations",
        ["conversation_id", "user_id"],
    )
    op.create_unique_constraint(
        "uq_order_previews_id_user",
        "order_previews",
        ["id", "user_id"],
    )

    # 3. Composite ownership foreign keys enforcing user_id consistency at DB level.
    op.create_foreign_key(
        "fk_agent_pending_previews_conv_user",
        "agent_pending_previews",
        "agent_conversations",
        ["conversation_id", "user_id"],
        ["conversation_id", "user_id"],
        onupdate="NO ACTION",
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_agent_pending_previews_preview_user",
        "agent_pending_previews",
        "order_previews",
        ["preview_id", "user_id"],
        ["id", "user_id"],
        onupdate="NO ACTION",
        ondelete="CASCADE",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_agent_pending_previews_preview_user",
        "agent_pending_previews",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_agent_pending_previews_conv_user",
        "agent_pending_previews",
        type_="foreignkey",
    )
    op.drop_constraint("uq_order_previews_id_user", "order_previews", type_="unique")
    op.drop_constraint(
        "uq_agent_conversations_conv_user",
        "agent_conversations",
        type_="unique",
    )
    op.drop_constraint(
        op.f("ck_agent_conversations_turn_lock_pair"),
        "agent_conversations",
        type_="check",
    )
    op.drop_column("agent_conversations", "active_turn_expires_at")
    op.drop_column("agent_conversations", "active_turn_token")
