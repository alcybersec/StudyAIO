"""Waitlist entry model for the public open-beta waitlist (ADR 0008)."""

from datetime import UTC, datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.core.utils import generate_id


class WaitlistEntry(Base):
    """One visitor who asked to join the closed beta.

    Written before any account exists, so the row belongs to no user: there is
    no `user_id`, and no client address or user agent is stored. Only admin
    routes read or change a row, the same scope as `invite_codes`. `email` is
    normalised by the service and unique, so the first submission wins.

    `invite_id` is set to NULL if the linked invite is deleted; the entry
    outlives its invite.
    """

    __tablename__ = "waitlist_entries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_id)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    institution: Mapped[str | None] = mapped_column(String(200), nullable=True)
    field_of_study: Mapped[str | None] = mapped_column(String(100), nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'waiting'")
    )
    invite_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("invite_codes.id", ondelete="SET NULL"), nullable=True
    )
    invited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    removal_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    # Relationships
    invite: Mapped["InviteCode | None"] = relationship(foreign_keys=[invite_id])

    __table_args__ = (
        Index("ix_waitlist_entries_email", "email", unique=True),
        Index("ix_waitlist_entries_invite_id", "invite_id"),
        Index("ix_waitlist_entries_status_created_at", "status", "created_at"),
        Index("ix_waitlist_entries_removal_requested_at", "removal_requested_at"),
        CheckConstraint("status IN ('waiting', 'invited')", name="ck_waitlist_entries_status"),
    )
