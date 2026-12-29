"""Add case-insensitive unique index on `users(lower(email))` where email is not null.

Revision ID: 0005_users_email_lower_unique
Revises: 0004_preview_vault_lease
Create Date: 2026-12-27 20:20:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005_users_email_lower_unique"
down_revision: str | Sequence[str] | None = "0004_preview_vault_lease"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "uq_users_email_lower",
        "users",
        [sa.text("lower(email)")],
        unique=True,
        postgresql_where=sa.text("email IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_users_email_lower",
        table_name="users",
        postgresql_where=sa.text("email IS NOT NULL"),
    )
