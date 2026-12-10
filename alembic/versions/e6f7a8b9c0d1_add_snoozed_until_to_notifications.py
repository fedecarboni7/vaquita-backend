"""add snoozed_until to notifications

Revision ID: e6f7a8b9c0d1
Revises: c3f2a1b4d5e6
Create Date: 2026-12-10 00:00:00.000000

"""

from typing import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "e6f7a8b9c0d1"
down_revision: str | Sequence[str] | None = "c3f2a1b4d5e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "notifications",
        sa.Column("snoozed_until", sa.Date(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("notifications", "snoozed_until")
