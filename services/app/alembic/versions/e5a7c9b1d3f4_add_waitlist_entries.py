"""Add waitlist_entries for the public open-beta waitlist.

Backs `POST /api/waitlist` (ADR 0008). A row is written before any account
exists, so it carries no user_id, no client address and no user agent. The
unique index on the normalised email makes the first submission win.

`invite_id` is ON DELETE SET NULL: deleting an invite must not delete the
person's entry. The downgrade drops the table; it holds only waitlist rows.

Revision ID: e5a7c9b1d3f4
Revises: d4f6b8c0e2a3
Create Date: 2026-12-05 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e5a7c9b1d3f4"
down_revision: str | None = "d4f6b8c0e2a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "waitlist_entries",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=True),
        sa.Column("institution", sa.String(length=200), nullable=True),
        sa.Column("field_of_study", sa.String(length=100), nullable=True),
        sa.Column(
            "status", sa.String(length=20), server_default=sa.text("'waiting'"), nullable=False
        ),
        sa.Column("invite_id", sa.String(length=36), nullable=True),
        sa.Column("invited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("removal_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('waiting', 'invited')", name="ck_waitlist_entries_status"),
        sa.ForeignKeyConstraint(["invite_id"], ["invite_codes.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_waitlist_entries_email", "waitlist_entries", ["email"], unique=True)
    op.create_index("ix_waitlist_entries_invite_id", "waitlist_entries", ["invite_id"])
    op.create_index(
        "ix_waitlist_entries_status_created_at", "waitlist_entries", ["status", "created_at"]
    )
    op.create_index(
        "ix_waitlist_entries_removal_requested_at", "waitlist_entries", ["removal_requested_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_waitlist_entries_removal_requested_at", table_name="waitlist_entries")
    op.drop_index("ix_waitlist_entries_status_created_at", table_name="waitlist_entries")
    op.drop_index("ix_waitlist_entries_invite_id", table_name="waitlist_entries")
    op.drop_index("ix_waitlist_entries_email", table_name="waitlist_entries")
    op.drop_table("waitlist_entries")
