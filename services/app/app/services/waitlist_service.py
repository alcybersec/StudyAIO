"""Open-beta waitlist: submit, list, invite and delete (``api.waitlist v1``, ADR 0008).

An entry is written by an anonymous visitor before any account exists, so it
belongs to no user and carries no ``user_id``. Only admin routes read or change
a row. Nothing here logs an email, name, institution, field of study or
honeypot value: the only log fields are an outcome, an entry id and an invite
id.
"""

import time
from dataclasses import dataclass
from datetime import UTC, datetime

import structlog
from prometheus_client import Counter, Histogram
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import WaitlistAlreadyInvitedError
from app.core.utils import generate_id, normalize_email
from app.models.waitlist_entry import WaitlistEntry
from app.services import invite_service
from app.services.invite_service import MintedInvite

logger = structlog.get_logger()

WAITLIST_STATUSES = ("waiting", "invited")
WAITLIST_SUBMIT_OUTCOMES = ("created", "duplicate", "honeypot")
WAITLIST_INVITE_OUTCOMES = ("sent", "not_sent", "already_invited")
WAITLIST_DELETION_REASONS = ("admin", "account_deletion")
WAITLIST_REMOVAL_OUTCOMES = ("flagged", "no_change", "honeypot")
WAITLIST_ACCEPTED_BODY = {"status": "received"}
WAITLIST_HONEYPOT_FIELD = "website"
WAITLIST_EMAIL_MAX = 254
WAITLIST_NAME_MAX = 100
WAITLIST_INSTITUTION_MAX = 200
WAITLIST_FIELD_OF_STUDY_MAX = 100

WAITLIST_SUBMISSIONS = Counter(
    "studyaio_waitlist_submissions_total",
    "Waitlist submissions by outcome.",
    ["outcome"],
)
WAITLIST_SUBMIT_SECONDS = Histogram(
    "studyaio_waitlist_submit_seconds",
    "Wall time of a waitlist submit call.",
)
WAITLIST_INVITES = Counter(
    "studyaio_waitlist_invites_total",
    "Admin invites issued from the waitlist, by outcome.",
    ["outcome"],
)
WAITLIST_REMOVAL_REQUESTS = Counter(
    "studyaio_waitlist_removal_requests_total",
    "Waitlist removal requests by outcome.",
    ["outcome"],
)
WAITLIST_DELETIONS = Counter(
    "studyaio_waitlist_deletions_total",
    "Waitlist rows deleted, by reason.",
    ["reason"],
)


@dataclass(frozen=True)
class WaitlistInvite:
    """An entry that was just invited and the invite minted for it."""

    entry: WaitlistEntry
    minted: MintedInvite


def _blank_to_none(value: str | None) -> str | None:
    """Trim a value; an empty result becomes None."""
    if value is None:
        return None
    value = value.strip()
    return value or None


def record_invite_outcome(outcome: str) -> None:
    """Count one admin invite that reached the service.

    Args:
        outcome: One of `WAITLIST_INVITE_OUTCOMES`.
    """
    WAITLIST_INVITES.labels(outcome=outcome).inc()


async def submit(
    session: AsyncSession,
    *,
    email: str,
    name: str | None = None,
    institution: str | None = None,
    field_of_study: str | None = None,
    honeypot: str | None = None,
) -> str:
    """Record a visitor on the waitlist, first write wins.

    One ``INSERT ... ON CONFLICT (email) DO NOTHING RETURNING id``, so a new
    address and a duplicate cost the same single statement and a duplicate
    updates nothing. A non-blank honeypot writes nothing at all. Does not commit.

    Args:
        session: Database session.
        email: The visitor's address (normalised here again).
        name: Optional name.
        institution: Optional institution.
        field_of_study: Optional field of study.
        honeypot: The hidden ``website`` field; non-blank means a bot.

    Returns:
        ``"created"``, ``"duplicate"`` or ``"honeypot"``.
    """
    started = time.perf_counter()
    outcome = "honeypot"
    try:
        if _blank_to_none(honeypot) is None:
            now = datetime.now(UTC)
            statement = (
                pg_insert(WaitlistEntry)
                .values(
                    id=generate_id(),
                    email=normalize_email(email),
                    name=_blank_to_none(name),
                    institution=_blank_to_none(institution),
                    field_of_study=_blank_to_none(field_of_study),
                    status="waiting",
                    created_at=now,
                    updated_at=now,
                )
                .on_conflict_do_nothing(index_elements=["email"])
                .returning(WaitlistEntry.id)
            )
            inserted = (await session.execute(statement)).scalar_one_or_none()
            outcome = "created" if inserted is not None else "duplicate"
        return outcome
    finally:
        WAITLIST_SUBMISSIONS.labels(outcome=outcome).inc()
        WAITLIST_SUBMIT_SECONDS.observe(time.perf_counter() - started)
        logger.info("waitlist_submission", outcome=outcome)


async def list_entries(
    session: AsyncSession,
    *,
    status: str | None = None,
    removal_requested: bool | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[WaitlistEntry], int]:
    """List entries oldest first, with each entry's linked invite loaded.

    Args:
        session: Database session.
        status: Optional status filter.
        removal_requested: True for flagged entries only, False for unflagged only.
        offset: Rows to skip.
        limit: Page size.

    Returns:
        The page and the total number of rows matching the filter.
    """
    listing = select(WaitlistEntry).options(selectinload(WaitlistEntry.invite))
    counting = select(func.count()).select_from(WaitlistEntry)
    if status is not None:
        listing = listing.where(WaitlistEntry.status == status)
        counting = counting.where(WaitlistEntry.status == status)
    if removal_requested is not None:
        flagged = WaitlistEntry.removal_requested_at.is_not(None)
        condition = flagged if removal_requested else ~flagged
        listing = listing.where(condition)
        counting = counting.where(condition)
    listing = (
        listing.order_by(WaitlistEntry.created_at.asc(), WaitlistEntry.id.asc())
        .offset(offset)
        .limit(limit)
    )
    page = list((await session.execute(listing)).scalars().all())
    total = await session.scalar(counting)
    return page, int(total or 0)


async def invite_entry(
    session: AsyncSession,
    entry_id: str,
    *,
    created_by: str,
    expires_in_days: int | None = 14,
    note: str | None = None,
) -> WaitlistInvite | None:
    """Mint an invite for a waiting entry and mark it invited.

    The row is read ``FOR UPDATE`` so two concurrent calls serialise and exactly
    one mints. Does not commit; the route commits before it sends the email.

    Args:
        session: Database session.
        entry_id: The waitlist entry.
        created_by: The admin issuing the invite.
        expires_in_days: Days until the invite expires.
        note: Free-text label on the invite.

    Returns:
        The entry and minted invite, or None for an unknown id.

    Raises:
        WaitlistAlreadyInvitedError: If the entry is not ``waiting``.
        InviteError: From the invite service.
    """
    entry = (
        await session.execute(
            select(WaitlistEntry).where(WaitlistEntry.id == entry_id).with_for_update()
        )
    ).scalar_one_or_none()
    if entry is None:
        return None
    if entry.status != "waiting":
        raise WaitlistAlreadyInvitedError(entry.invite_id)

    minted = await invite_service.create_email_invite(
        session,
        email=entry.email,
        created_by=created_by,
        expires_in_days=expires_in_days,
        note=note,
    )
    entry.status = "invited"
    entry.invite_id = minted.invite.id
    entry.invited_at = datetime.now(UTC)
    # Assigned (not lazy-loaded) so the caller can read `accepted_at` without a
    # second query inside an async session.
    entry.invite = minted.invite
    await session.flush()
    logger.info("waitlist_invited", entry_id=entry.id, invite_id=minted.invite.id)
    return WaitlistInvite(entry=entry, minted=minted)


async def delete_entry(session: AsyncSession, entry_id: str) -> bool:
    """Delete one entry in any status. Leaves the linked invite alone; no commit.

    Args:
        session: Database session.
        entry_id: The waitlist entry.

    Returns:
        True when a row was deleted.
    """
    table = WaitlistEntry.__table__
    result = await session.execute(delete(table).where(table.c.id == entry_id))
    deleted = int(result.rowcount or 0)
    if deleted:
        WAITLIST_DELETIONS.labels(reason="admin").inc(deleted)
        logger.info("waitlist_entry_deleted", entry_id=entry_id, reason="admin")
    return bool(deleted)


async def delete_by_email(session: AsyncSession, email: str, *, reason: str) -> int:
    """Delete the entry carrying ``email`` (normalised). Leaves the invite; no commit.

    Args:
        session: Database session.
        email: The address to erase.
        reason: One of `WAITLIST_DELETION_REASONS`.

    Returns:
        The number of rows deleted.

    Raises:
        ValueError: If ``reason`` is not in `WAITLIST_DELETION_REASONS`.
    """
    if reason not in WAITLIST_DELETION_REASONS:
        raise ValueError(f"unknown waitlist deletion reason: {reason!r}")
    table = WaitlistEntry.__table__
    result = await session.execute(delete(table).where(table.c.email == normalize_email(email)))
    deleted = int(result.rowcount or 0)
    if deleted:
        # Literal label values at every call site, as the floor-2 label guard requires.
        if reason == "admin":
            WAITLIST_DELETIONS.labels(reason="admin").inc(deleted)
        else:
            WAITLIST_DELETIONS.labels(reason="account_deletion").inc(deleted)
        logger.info("waitlist_entry_deleted", reason=reason)
    return deleted


async def request_removal(
    session: AsyncSession,
    *,
    email: str,
    honeypot: str | None = None,
) -> str:
    """Flag the entry for ``email`` for removal; an admin acts on the flag.

    One ``UPDATE ... WHERE email = :email AND removal_requested_at IS NULL``. An
    unknown address writes nothing, and a repeat keeps the first request's time.
    A non-blank honeypot issues no statement. Does not commit.

    Args:
        session: Database session.
        email: The address to flag (normalised here).
        honeypot: The hidden ``website`` field; non-blank means a bot.

    Returns:
        ``"flagged"``, ``"no_change"`` or ``"honeypot"``.
    """
    outcome = "honeypot"
    if _blank_to_none(honeypot) is None:
        table = WaitlistEntry.__table__
        now = datetime.now(UTC)
        result = await session.execute(
            update(table)
            .where(table.c.email == normalize_email(email), table.c.removal_requested_at.is_(None))
            .values(removal_requested_at=now, updated_at=now)
        )
        outcome = "flagged" if result.rowcount else "no_change"
    if outcome == "flagged":
        WAITLIST_REMOVAL_REQUESTS.labels(outcome="flagged").inc()
    elif outcome == "no_change":
        WAITLIST_REMOVAL_REQUESTS.labels(outcome="no_change").inc()
    else:
        WAITLIST_REMOVAL_REQUESTS.labels(outcome="honeypot").inc()
    logger.info("waitlist_removal_request", outcome=outcome)
    return outcome
