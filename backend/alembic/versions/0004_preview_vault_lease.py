"""Add durable lease, reconciliation, cancel, and supersede lifecycle to `agent_pending_previews`.

Revision ID: 0004_preview_vault_lease
Revises: 0003_agent_foundation
Create Date: 2026-12-27 17:25:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0004_preview_vault_lease"
down_revision: str | Sequence[str] | None = "0003_agent_foundation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "agent_pending_previews",
        sa.Column(
            "status",
            sa.String(length=32),
            server_default=sa.text("'available'"),
            nullable=False,
        ),
    )
    op.add_column(
        "agent_pending_previews",
        sa.Column("lease_token", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "agent_pending_previews",
        sa.Column("leased_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "agent_pending_previews",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "agent_pending_previews",
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "agent_pending_previews",
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "agent_pending_previews",
        sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "agent_pending_previews",
        sa.Column("last_failure_code", sa.String(length=64), nullable=True),
    )

    # Backfill existing rows cleanly before enforcing status invariants.
    op.execute(
        sa.text(
            "UPDATE agent_pending_previews "
            "SET status = CASE WHEN consumed_at IS NOT NULL THEN 'consumed' ELSE 'available' END"
        )
    )

    op.create_foreign_key(
        op.f("fk_agent_pending_previews_order_id_orders"),
        "agent_pending_previews",
        "orders",
        ["order_id"],
        ["id"],
        onupdate="NO ACTION",
        ondelete="SET NULL",
    )

    op.create_check_constraint(
        op.f("ck_agent_pending_previews_status_valid"),
        "agent_pending_previews",
        "status IN ('available', 'leased', 'reconciliation_required', 'consumed', 'cancelled', 'superseded')",
    )
    op.create_check_constraint(
        op.f("ck_agent_pending_previews_consumed_state"),
        "agent_pending_previews",
        "(status = 'consumed' AND consumed_at IS NOT NULL) OR (status <> 'consumed' AND consumed_at IS NULL)",
    )
    op.create_check_constraint(
        op.f("ck_agent_pending_previews_lease_state"),
        "agent_pending_previews",
        "(status = 'leased' AND lease_token IS NOT NULL AND leased_at IS NOT NULL AND lease_expires_at IS NOT NULL AND lease_expires_at > leased_at) "
        "OR (status <> 'leased' AND lease_token IS NULL)",
    )
    op.create_check_constraint(
        op.f("ck_agent_pending_previews_cancelled_state"),
        "agent_pending_previews",
        "status <> 'cancelled' OR cancelled_at IS NOT NULL",
    )
    op.create_check_constraint(
        op.f("ck_agent_pending_previews_superseded_state"),
        "agent_pending_previews",
        "status <> 'superseded' OR superseded_at IS NOT NULL",
    )
    op.create_check_constraint(
        op.f("ck_agent_pending_previews_order_state"),
        "agent_pending_previews",
        "order_id IS NULL OR status = 'consumed'",
    )

    op.drop_index(
        "uq_agent_pending_previews_active_preview",
        table_name="agent_pending_previews",
        postgresql_where=sa.text("consumed_at IS NULL"),
    )
    op.create_index(
        "uq_agent_pending_previews_active_preview",
        "agent_pending_previews",
        ["preview_id"],
        unique=True,
        postgresql_where=sa.text(
            "status IN ('available', 'leased', 'reconciliation_required')"
        ),
    )
    op.create_index(
        "idx_agent_pending_previews_conv_user_status",
        "agent_pending_previews",
        ["conversation_id", "user_id", "status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "idx_agent_pending_previews_conv_user_status",
        table_name="agent_pending_previews",
    )
    op.drop_index(
        "uq_agent_pending_previews_active_preview",
        table_name="agent_pending_previews",
        postgresql_where=sa.text(
            "status IN ('available', 'leased', 'reconciliation_required')"
        ),
    )
    op.create_index(
        "uq_agent_pending_previews_active_preview",
        "agent_pending_previews",
        ["preview_id"],
        unique=True,
        postgresql_where=sa.text("consumed_at IS NULL"),
    )

    op.drop_constraint(
        op.f("ck_agent_pending_previews_order_state"),
        "agent_pending_previews",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_agent_pending_previews_superseded_state"),
        "agent_pending_previews",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_agent_pending_previews_cancelled_state"),
        "agent_pending_previews",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_agent_pending_previews_lease_state"),
        "agent_pending_previews",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_agent_pending_previews_consumed_state"),
        "agent_pending_previews",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_agent_pending_previews_status_valid"),
        "agent_pending_previews",
        type_="check",
    )
    op.drop_constraint(
        op.f("fk_agent_pending_previews_order_id_orders"),
        "agent_pending_previews",
        type_="foreignkey",
    )

    op.drop_column("agent_pending_previews", "last_failure_code")
    op.drop_column("agent_pending_previews", "superseded_at")
    op.drop_column("agent_pending_previews", "cancelled_at")
    op.drop_column("agent_pending_previews", "order_id")
    op.drop_column("agent_pending_previews", "lease_expires_at")
    op.drop_column("agent_pending_previews", "leased_at")
    op.drop_column("agent_pending_previews", "lease_token")
    op.drop_column("agent_pending_previews", "status")
