"""Add nullable order lifecycle timestamp columns (`preparing_at`, `out_for_delivery_at`, `delivered_at`).

Revision ID: 0002_order_lifecycle_timestamps
Revises: 0001_initial_schema
Create Date: 2026-12-27 14:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0002_order_lifecycle_timestamps"
down_revision: str | Sequence[str] | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "orders",
        sa.Column("preparing_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "orders",
        sa.Column("out_for_delivery_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "orders",
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_orders_preparing_time"),
        "orders",
        "preparing_at IS NULL OR preparing_at >= created_at",
    )
    op.create_check_constraint(
        op.f("ck_orders_out_for_delivery_time"),
        "orders",
        "out_for_delivery_at IS NULL OR "
        "(out_for_delivery_at >= created_at AND "
        "(preparing_at IS NULL OR out_for_delivery_at >= preparing_at))",
    )
    op.create_check_constraint(
        op.f("ck_orders_delivered_time"),
        "orders",
        "delivered_at IS NULL OR "
        "(delivered_at >= created_at AND "
        "(out_for_delivery_at IS NULL OR delivered_at >= out_for_delivery_at) AND "
        "(preparing_at IS NULL OR delivered_at >= preparing_at))",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_orders_delivered_time"), "orders", type_="check")
    op.drop_constraint(op.f("ck_orders_out_for_delivery_time"), "orders", type_="check")
    op.drop_constraint(op.f("ck_orders_preparing_time"), "orders", type_="check")
    op.drop_column("orders", "delivered_at")
    op.drop_column("orders", "out_for_delivery_at")
    op.drop_column("orders", "preparing_at")
