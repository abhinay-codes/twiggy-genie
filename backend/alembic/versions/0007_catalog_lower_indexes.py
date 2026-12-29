"""Add functional case-insensitive partial indexes for active restaurant city/cuisine filters.

Revision ID: 0007_catalog_lower_indexes
Revises: 0006_agent_preview_ownership_fks
Create Date: 2026-12-27 22:20:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0007_catalog_lower_indexes"
down_revision: str | Sequence[str] | None = "0006_agent_preview_ownership_fks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "idx_restaurants_lower_city_active",
        "restaurants",
        [sa.text("lower(city)")],
        unique=False,
        postgresql_where=sa.text("is_active = true"),
    )
    op.create_index(
        "idx_restaurants_lower_cuisine_active",
        "restaurants",
        [sa.text("lower(cuisine)")],
        unique=False,
        postgresql_where=sa.text("is_active = true"),
    )


def downgrade() -> None:
    op.drop_index(
        "idx_restaurants_lower_cuisine_active",
        table_name="restaurants",
        postgresql_where=sa.text("is_active = true"),
    )
    op.drop_index(
        "idx_restaurants_lower_city_active",
        table_name="restaurants",
        postgresql_where=sa.text("is_active = true"),
    )
