"""add email digest preferences and digests

Revision ID: b7c1d2e3f4a5
Revises: d4e5f6a7b8c9
Create Date: 2026-12-02 00:00:00.000000

"""

from typing import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "b7c1d2e3f4a5"
down_revision: str | Sequence[str] | None = "d4e5f6a7b8c9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("email_reminders_enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column(
        "users",
        sa.Column("email_card_alerts_enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
    )

    op.create_table(
        "email_digests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("digest_date", sa.Date(), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "digest_date", name="uq_email_digests_user_date"),
    )


def downgrade() -> None:
    op.drop_table("email_digests")
    op.drop_column("users", "email_card_alerts_enabled")
    op.drop_column("users", "email_reminders_enabled")
