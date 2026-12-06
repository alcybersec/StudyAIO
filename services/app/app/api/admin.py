"""Admin API endpoints — user management and system metrics."""

from datetime import datetime
from typing import Literal
from urllib.parse import quote_plus

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_role
from app.config import settings
from app.core.cache import DASHBOARD_TTL_SECONDS, cache_get, cache_set
from app.core.database import get_session
from app.core.exceptions import InviteError, WaitlistAlreadyInvitedError
from app.models.invite_code import InviteCode
from app.models.user import User
from app.models.waitlist_entry import WaitlistEntry
from app.services import (
    admin_service,
    email_service,
    invite_service,
    user_service,
    waitlist_service,
)

logger = structlog.get_logger()

router = APIRouter()


# ── Schemas ───────────────────────────────────────────────────────


class UserResponse(BaseModel):
    """Admin view of a user."""

    id: str
    email: str
    username: str | None
    role: str
    tier: str
    is_active: bool
    #: Whether the account has TOTP configured. A boolean about the account's
    #: own setup — never the secret or the backup codes, which
    #: `UserProfileResponse` deliberately excludes and which must stay excluded.
    #: Lets the admin UI disable "Reset MFA" for users who have none, instead of
    #: discovering it from the response after the click.
    mfa_enabled: bool = False
    created_at: str | None
    last_login_at: str | None


class UserUpdateResponse(UserResponse):
    """A PATCH result, which knows something a list row cannot.

    `sessions_revoked` lives here rather than on `UserResponse` because on a
    list row it would be a fact-shaped non-fact: listing a user revokes nothing,
    so the field could only ever be a meaningless `False`. A PATCH is the one
    place the server actually knows the answer.

    The admin UI used to state this consequence from its own model of the
    transition, which is right only while its copy of the row is fresh. Now it
    can report what happened.
    """

    sessions_revoked: bool


class UserListResponse(BaseModel):
    """Paginated user list."""

    users: list[UserResponse]
    total: int
    offset: int
    limit: int


class UserUpdateRequest(BaseModel):
    """Request to update a user's role, tier, active status, or email."""

    role: str | None = None
    tier: str | None = None
    is_active: bool | None = None
    email: EmailStr | None = None


class SystemMetricsResponse(BaseModel):
    """Aggregate system metrics."""

    total_users: int
    total_artifacts: int
    total_courses: int
    pipeline_runs_24h: int
    total_storage_bytes: int
    total_storage_mb: float
    ai_calls_today: int = 0
    ai_tokens_today: int = 0
    #: 0 means no ceiling configured.
    ai_calls_ceiling: int = 0
    ai_tokens_ceiling: int = 0


# ── User Detail Schemas ──────────────────────────────────────────


class BetaFunnelResponse(BaseModel):
    """Where invited testers stop, derived from data already recorded.

    Every field comes from tables the app already writes, so this answers
    questions about testers who signed up before anyone thought to measure them.
    """

    invites_issued: int
    invites_redeemed: int
    people_invited: int
    invites_sent: int
    invites_accepted: int
    registered: int
    verified: int
    uploaded: int
    processed: int
    returned: int
    active_7d: int
    #: Registered and never uploaded. The single most actionable number here.
    stalled_after_registering: int
    #: Returned so the steps reconcile against `GET /admin/metrics`, which
    #: counts every account.
    excluded_admins: int
    excluded_demo: int
    include_admins: bool


class UserProfileSection(BaseModel):
    """User profile data (always present)."""

    id: str
    email: str
    username: str | None
    role: str
    tier: str
    is_active: bool
    email_verified: bool
    mfa_enabled: bool
    #: Providers linked to this account, e.g. ``["google"]``. Names only — the
    #: "Change email" dialog needs to say *which* links it will break, not to
    #: see anything from the provider account itself.
    #:
    #: ``[]`` means nothing is linked, so the dialog can drop the unlink warning
    #: entirely. ``None`` means the lookup failed and the answer is unknown —
    #: distinct on purpose, because defaulting that to ``[]`` would state
    #: "this unlinks nothing" about a destructive action on no evidence.
    oauth_providers: list[str] | None = None
    avatar_url: str | None
    last_login_at: str | None
    created_at: str | None


class SubscriptionSection(BaseModel):
    """User subscription info."""

    plan: str
    status: str
    current_period_start: str | None
    current_period_end: str | None
    cancel_at_period_end: bool


class StorageSection(BaseModel):
    """User storage usage."""

    total_bytes: int
    total_mb: float
    total_files: int
    status_breakdown: dict[str, int]


class UsagePeriod(BaseModel):
    """Usage metrics for a time period."""

    ai_calls: int
    tokens_input: int
    tokens_output: int
    uploads: int


class UsageSection(BaseModel):
    """User API/AI usage."""

    today: UsagePeriod
    last_30_days: UsagePeriod


class PipelineStageBreakdown(BaseModel):
    """Pipeline stats for a single stage."""

    stage: str
    total: int
    success: int
    failed: int


class PipelineFailure(BaseModel):
    """Recent pipeline failure."""

    stage: str
    error_message: str | None
    started_at: str | None


class PipelineSection(BaseModel):
    """User pipeline health."""

    total_runs: int
    success_count: int
    failed_count: int
    avg_duration_ms: int
    stages: list[PipelineStageBreakdown]
    recent_failures: list[PipelineFailure]


class StudySection(BaseModel):
    """User study activity."""

    total_sessions: int
    cards_reviewed: int
    quiz_questions_answered: int
    quiz_correct: int
    quiz_accuracy_pct: float
    total_study_hours: float


class CourseBreakdown(BaseModel):
    """Per-course content breakdown."""

    code: str
    name: str | None
    artifact_count: int


class ContentSection(BaseModel):
    """User content overview."""

    courses_count: int
    artifacts_count: int
    exams_count: int
    per_course: list[CourseBreakdown]


class GamificationSection(BaseModel):
    """User gamification stats."""

    total_xp: int
    level: int
    achievements_count: int


class ChatSection(BaseModel):
    """User chat usage."""

    total_sessions: int
    total_messages: int
    total_tokens: int


class UserDetailResponse(BaseModel):
    """Comprehensive user detail for admin view."""

    profile: UserProfileSection
    subscription: SubscriptionSection | None = None
    storage: StorageSection | None = None
    usage: UsageSection | None = None
    pipeline: PipelineSection | None = None
    study: StudySection | None = None
    content: ContentSection | None = None
    gamification: GamificationSection | None = None
    chat: ChatSection | None = None


# ── Endpoints ─────────────────────────────────────────────────────


@router.get(
    "/admin/users",
    response_model=UserListResponse,
    summary="List users",
    description="List all users with optional filters. Admin only.",
)
async def list_users(
    role: str | None = Query(None, description="Filter by role (admin, user, demo)"),
    tier: str | None = Query(None, description="Filter by tier (free, pro)"),
    is_active: bool | None = Query(None, description="Filter by active status"),
    offset: int = Query(0, ge=0, description="Pagination offset"),
    limit: int = Query(50, ge=1, le=100, description="Pagination limit"),
    _admin: User = Depends(require_role("admin")),
    session: AsyncSession = Depends(get_session),
) -> UserListResponse:
    """List users with optional filters (admin only)."""
    users, total = await admin_service.list_users(
        session, role=role, tier=tier, is_active=is_active, offset=offset, limit=limit
    )
    return UserListResponse(users=users, total=total, offset=offset, limit=limit)


@router.patch(
    "/admin/users/{user_id}",
    response_model=UserUpdateResponse,
    summary="Update user",
    description=(
        "Update a user's role, tier, active status, or email. Admin only. "
        "Correcting the email resets email_verified to false — follow up with "
        "POST /admin/users/{user_id}/resend-verification to re-verify it."
    ),
)
async def update_user(
    user_id: str,
    body: UserUpdateRequest,
    admin: User = Depends(require_role("admin")),
    session: AsyncSession = Depends(get_session),
) -> UserUpdateResponse:
    """Update user role, tier, active status, or email (admin only)."""
    if body.role is None and body.tier is None and body.is_active is None and body.email is None:
        raise HTTPException(status_code=400, detail="No fields provided to update")

    try:
        result = await admin_service.update_user(
            session,
            user_id,
            role=body.role,
            tier=body.tier,
            is_active=body.is_active,
            email=body.email,
            acting_admin_id=admin.id,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    if result is None:
        raise HTTPException(status_code=404, detail="User not found")

    return UserUpdateResponse(**result)


@router.get(
    "/admin/metrics",
    response_model=SystemMetricsResponse,
    summary="System metrics",
    description="Aggregate system metrics for the admin dashboard.",
)
async def get_system_metrics(
    _admin: User = Depends(require_role("admin")),
    session: AsyncSession = Depends(get_session),
) -> SystemMetricsResponse:
    """Get aggregate system metrics (admin only)."""
    metrics = await admin_service.get_system_metrics(session)
    return SystemMetricsResponse(**metrics)


@router.get(
    "/admin/funnel",
    response_model=BetaFunnelResponse,
    summary="Beta funnel",
    description=(
        "Where invited testers stop: invited → registered → verified → "
        "uploaded → processed → returned. Derived entirely from existing data, "
        "so it is accurate retroactively. Admin only."
    ),
)
async def get_beta_funnel(
    include_admins: bool = Query(
        False,
        description=(
            "Count admin accounts as testers. Off by default: on an instance "
            "with a handful of testers the operator's own account moves every "
            "percentage."
        ),
    ),
    _admin: User = Depends(require_role("admin")),
    session: AsyncSession = Depends(get_session),
) -> BetaFunnelResponse:
    """Beta funnel counts (admin only)."""
    return BetaFunnelResponse(
        **await admin_service.get_beta_funnel(session, include_admins=include_admins)
    )


@router.get(
    "/admin/users/{user_id}/details",
    response_model=UserDetailResponse,
    summary="User details",
    description="Get comprehensive details for a single user. Admin only.",
)
async def get_user_details(
    user_id: str,
    _admin: User = Depends(require_role("admin")),
    session: AsyncSession = Depends(get_session),
) -> UserDetailResponse:
    """Get comprehensive user details (admin only)."""
    cache_key = f"cache:admin:user_detail:{user_id}"
    cached = await cache_get(cache_key)
    if cached is not None:
        return UserDetailResponse(**cached)

    result = await admin_service.get_user_details(session, user_id)
    if result is None:
        raise HTTPException(status_code=404, detail="User not found")

    response = UserDetailResponse(**result)
    await cache_set(cache_key, response.model_dump(mode="json"), ttl=DASHBOARD_TTL_SECONDS)
    return response


# ── Invite codes ──────────────────────────────────────────────────


class InviteCreateRequest(BaseModel):
    """Request to mint an invite code."""

    max_uses: int = Field(default=1, ge=1, le=1000)
    expires_in_days: int | None = Field(default=30, ge=1, le=365)
    note: str | None = Field(default=None, max_length=200)


class InviteResponse(BaseModel):
    """An invite code and its redemption state."""

    id: str
    code: str
    note: str | None
    email: str | None
    sent_at: datetime | None
    accepted_at: datetime | None
    max_uses: int
    used_count: int
    uses_remaining: int
    is_redeemable: bool
    expires_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class InviteListResponse(BaseModel):
    """A list of invite codes."""

    invites: list[InviteResponse]
    total: int


def _invite_to_response(invite: InviteCode) -> InviteResponse:
    """Serialize an invite, including its derived redemption state."""
    return InviteResponse(
        id=invite.id,
        code=invite.code,
        note=invite.note,
        email=invite.email,
        sent_at=invite.sent_at,
        accepted_at=invite.accepted_at,
        max_uses=invite.max_uses,
        used_count=invite.used_count,
        uses_remaining=invite.uses_remaining,
        is_redeemable=invite.is_redeemable(),
        expires_at=invite.expires_at,
        revoked_at=invite.revoked_at,
        created_at=invite.created_at,
    )


@router.post(
    "/admin/invites",
    response_model=InviteResponse,
    status_code=201,
    summary="Create an invite code",
    description="Mint a registration invite code. Admin only.",
)
async def create_invite(
    body: InviteCreateRequest,
    admin: User = Depends(require_role("admin")),
    session: AsyncSession = Depends(get_session),
) -> InviteResponse:
    """Mint a new invite code (admin only)."""
    invite = await invite_service.create_invite(
        session,
        created_by=admin.id,
        max_uses=body.max_uses,
        expires_in_days=body.expires_in_days,
        note=body.note,
    )
    await session.commit()
    return _invite_to_response(invite)


class InviteSendRequest(BaseModel):
    """Request to email an invite to one person."""

    email: EmailStr
    expires_in_days: int | None = Field(default=14, ge=1, le=365)
    note: str | None = Field(default=None, max_length=200)


class InviteSendResponse(BaseModel):
    """A sent invite, plus the link that was sent.

    `invite_url` is returned whether or not the email went out. An instance with
    broken SMTP must not become an instance where nobody can be onboarded — the
    admin can always copy the link and pass it on themselves. This mirrors the
    setup link `POST /admin/users` already returns.

    It is the only time the raw token is ever available: only its hash is
    stored.
    """

    invite: InviteResponse
    invite_url: str
    email_sent: bool


@router.post(
    "/admin/invites/send",
    response_model=InviteSendResponse,
    status_code=201,
    summary="Email an invite",
    description=(
        "Mint a single-use invite bound to one email address and send it. "
        "Returns the link whether or not delivery succeeded. Admin only."
    ),
)
async def send_invite(
    body: InviteSendRequest,
    admin: User = Depends(require_role("admin")),
    session: AsyncSession = Depends(get_session),
) -> InviteSendResponse:
    """Mint an addressed invite and email it (admin only)."""
    minted = await invite_service.create_email_invite(
        session,
        email=body.email,
        created_by=admin.id,
        expires_in_days=body.expires_in_days,
        note=body.note,
    )
    invite_url = (
        f"{settings.app_base_url.rstrip('/')}/register?invite={quote_plus(minted.raw_token)}"
    )

    # Deliver before the commit would risk a link that works arriving for an
    # invite that rolled back; deliver after, and a send failure cannot undo a
    # perfectly good invite. The latter is the better failure, so: commit first.
    await session.commit()

    expires_phrase = (
        f"in {body.expires_in_days} days" if body.expires_in_days is not None else "never"
    )
    try:
        email_sent = await email_service.send_invite(
            to_email=body.email,
            invite_url=invite_url,
            expires_phrase=expires_phrase,
            note=body.note,
        )
    except Exception:
        # Never fail the request over email. The link is in the response.
        logger.warning("invite_email_delivery_failed", invite_id=minted.invite.id, exc_info=True)
        email_sent = False

    if email_sent:
        await invite_service.mark_invite_sent(session, minted.invite)
        await session.commit()

    await session.refresh(minted.invite)
    return InviteSendResponse(
        invite=_invite_to_response(minted.invite),
        invite_url=invite_url,
        email_sent=email_sent,
    )


class InviteResendRequest(BaseModel):
    """Request to reissue an existing email invite."""

    expires_in_days: int | None = Field(default=14, ge=1, le=365)


@router.post(
    "/admin/invites/{invite_id}/resend",
    response_model=InviteSendResponse,
    summary="Resend an email invite",
    description=(
        "Issue a fresh link for an existing email invite and send it. The "
        "previous link stops working. Admin only."
    ),
)
async def resend_invite(
    invite_id: str,
    body: InviteResendRequest,
    _admin: User = Depends(require_role("admin")),
    session: AsyncSession = Depends(get_session),
) -> InviteSendResponse:
    """Reissue and resend an email invite (admin only)."""
    try:
        minted = await invite_service.resend_email_invite(
            session, invite_id, expires_in_days=body.expires_in_days
        )
    except InviteError as exc:
        # A shared code, a revoked invite, or one already accepted. 400 rather
        # than 404: the invite exists, this operation does not apply to it.
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if minted is None:
        raise HTTPException(status_code=404, detail="Invite code not found")

    invite_url = (
        f"{settings.app_base_url.rstrip('/')}/register?invite={quote_plus(minted.raw_token)}"
    )
    # Commit the rotation before attempting delivery. A send failure must not
    # roll back the new token, because the response carries the link and the
    # admin can pass it on by hand.
    await session.commit()

    expires_phrase = (
        f"in {body.expires_in_days} days" if body.expires_in_days is not None else "never"
    )
    try:
        email_sent = await email_service.send_invite(
            to_email=minted.invite.email or "",
            invite_url=invite_url,
            expires_phrase=expires_phrase,
            note=minted.invite.note,
        )
    except Exception:
        logger.warning("invite_resend_delivery_failed", invite_id=invite_id, exc_info=True)
        email_sent = False

    if email_sent:
        await invite_service.mark_invite_sent(session, minted.invite)
        await session.commit()

    await session.refresh(minted.invite)
    return InviteSendResponse(
        invite=_invite_to_response(minted.invite),
        invite_url=invite_url,
        email_sent=email_sent,
    )


@router.get(
    "/admin/invites",
    response_model=InviteListResponse,
    summary="List invite codes",
    description="List all invite codes and their usage. Admin only.",
)
async def list_invites(
    _admin: User = Depends(require_role("admin")),
    session: AsyncSession = Depends(get_session),
) -> InviteListResponse:
    """List every invite code with its redemption state (admin only)."""
    invites = await invite_service.list_invites(session)
    return InviteListResponse(
        invites=[_invite_to_response(i) for i in invites],
        total=len(invites),
    )


@router.delete(
    "/admin/invites/{invite_id}",
    response_model=InviteResponse,
    summary="Revoke an invite code",
    description="Revoke an invite code so it can no longer be redeemed. Admin only.",
)
async def revoke_invite(
    invite_id: str,
    _admin: User = Depends(require_role("admin")),
    session: AsyncSession = Depends(get_session),
) -> InviteResponse:
    """Revoke an invite code (admin only).

    Revoking does not delete the row — the audit trail of who registered with
    which code is worth more than the tidiness.
    """
    invite = await invite_service.revoke_invite(session, invite_id)
    if invite is None:
        raise HTTPException(status_code=404, detail="Invite code not found")
    await session.commit()
    return _invite_to_response(invite)


# ── User provisioning and lifecycle ───────────────────────────────


class UserCreateRequest(BaseModel):
    """Request to create a user account."""

    email: EmailStr
    username: str = Field(min_length=3, max_length=100)
    role: str = Field(default="user")
    tier: str = Field(default="free")


class UserCreatedResponse(BaseModel):
    """A newly created account plus the link that activates it."""

    user: UserResponse
    #: Single-use link for the new user to set their password. Always returned
    #: so an admin can relay it when SMTP is not configured.
    setup_url: str
    email_sent: bool


class UserLinkResponse(BaseModel):
    """A freshly minted link for an existing account."""

    detail: str
    url: str
    email_sent: bool


class UserDeletedResponse(BaseModel):
    """Result of deleting a user."""

    detail: str
    rows_deleted: int


class MFAClearedResponse(BaseModel):
    """Result of clearing a user's MFA enrollment."""

    detail: str
    #: False means the account already had MFA off and nothing changed.
    mfa_was_enabled: bool


def _absolute(path: str) -> str:
    """Build a user-facing URL from a path."""
    return f"{settings.app_base_url.rstrip('/')}{path}"


def _user_to_response(user: User) -> UserResponse:
    """Serialize an ORM user the way the list/patch endpoints already do.

    `UserResponse` carries ISO-8601 strings, not datetimes, and has no
    `from_attributes`, so an ORM instance cannot be validated directly.
    """
    return UserResponse(
        id=user.id,
        email=user.email,
        username=user.username,
        role=user.role,
        tier=user.tier,
        is_active=user.is_active,
        mfa_enabled=user.mfa_enabled,
        created_at=user.created_at.isoformat() if user.created_at else None,
        last_login_at=user.last_login_at.isoformat() if user.last_login_at else None,
    )


@router.post(
    "/admin/users",
    response_model=UserCreatedResponse,
    status_code=201,
    summary="Create a user",
    description="Create an account and return a single-use set-password link. Admin only.",
)
async def create_user(
    body: UserCreateRequest,
    admin: User = Depends(require_role("admin")),
    session: AsyncSession = Depends(get_session),
) -> UserCreatedResponse:
    """Create an account and mint its setup link (admin only)."""
    try:
        user, token = await admin_service.create_user(
            session, body.email, body.username, role=body.role, tier=body.tier
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await session.commit()

    setup_url = _absolute(f"/reset-password?token={quote_plus(token)}")
    # Deliver after the commit so the link can never arrive before its token
    # is durable. Failure is not fatal: the URL is in the response either way.
    email_sent = False
    try:
        email_sent = await user_service.deliver_password_reset(user.email, token)
    except Exception:
        logger.warning("admin_create_user_email_failed", user_id=user.id, exc_info=True)

    logger.info("admin_user_created", user_id=user.id, by=admin.id, email_sent=email_sent)
    return UserCreatedResponse(
        user=_user_to_response(user),
        setup_url=setup_url,
        email_sent=email_sent,
    )


@router.delete(
    "/admin/users/{user_id}",
    response_model=UserDeletedResponse,
    summary="Delete a user",
    description="Permanently delete a user and all their data. Admin only.",
)
async def delete_user(
    user_id: str,
    admin: User = Depends(require_role("admin")),
    session: AsyncSession = Depends(get_session),
) -> UserDeletedResponse:
    """Permanently delete a user and everything they own (admin only)."""
    try:
        counts = await admin_service.delete_user(session, user_id, acting_admin_id=admin.id)
    except ValueError as exc:
        message = str(exc)
        raise HTTPException(
            status_code=404 if message == "User not found" else 400, detail=message
        ) from exc

    await session.commit()
    return UserDeletedResponse(
        detail="Account and all of its data permanently deleted",
        rows_deleted=sum(counts.values()),
    )


@router.post(
    "/admin/users/{user_id}/password-reset",
    response_model=UserLinkResponse,
    summary="Send a password reset",
    description="Mint a password reset link for a user. Admin only.",
)
async def send_password_reset(
    user_id: str,
    admin: User = Depends(require_role("admin")),
    session: AsyncSession = Depends(get_session),
) -> UserLinkResponse:
    """Mint a reset link for a locked-out user (admin only)."""
    try:
        user, token = await admin_service.issue_password_reset(session, user_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    await session.commit()

    url = _absolute(f"/reset-password?token={quote_plus(token)}")
    email_sent = False
    try:
        email_sent = await user_service.deliver_password_reset(user.email, token)
    except Exception:
        logger.warning("admin_password_reset_email_failed", user_id=user_id, exc_info=True)

    logger.info("admin_password_reset_issued", user_id=user_id, by=admin.id)
    return UserLinkResponse(detail="Password reset link created", url=url, email_sent=email_sent)


@router.post(
    "/admin/users/{user_id}/resend-verification",
    response_model=UserLinkResponse,
    summary="Resend email verification",
    description="Mint a fresh email verification link for a user. Admin only.",
)
async def resend_verification(
    user_id: str,
    admin: User = Depends(require_role("admin")),
    session: AsyncSession = Depends(get_session),
) -> UserLinkResponse:
    """Re-issue an email verification link (admin only)."""
    try:
        user, token = await admin_service.issue_email_verification(session, user_id)
    except ValueError as exc:
        message = str(exc)
        raise HTTPException(
            status_code=404 if message == "User not found" else 400, detail=message
        ) from exc

    await session.commit()

    url = _absolute(f"/verify-email?token={quote_plus(token)}")
    email_sent = False
    try:
        email_sent = await user_service.deliver_email_verification(user.email, token)
    except Exception:
        logger.warning("admin_verification_email_failed", user_id=user_id, exc_info=True)

    logger.info("admin_verification_issued", user_id=user_id, by=admin.id)
    return UserLinkResponse(detail="Verification link created", url=url, email_sent=email_sent)


@router.post(
    "/admin/users/{user_id}/mfa-reset",
    response_model=MFAClearedResponse,
    summary="Clear a user's MFA enrollment",
    description=(
        "Turn MFA off for a user who has lost both their authenticator and their "
        "backup codes, ending their sessions. Admin only."
    ),
)
async def clear_user_mfa(
    user_id: str,
    admin: User = Depends(require_role("admin")),
    session: AsyncSession = Depends(get_session),
) -> MFAClearedResponse:
    """Unlock a user locked out of their own second factor (admin only).

    The account holder cannot reach this, and password reset deliberately does
    not do it: an MFA reset that anyone with mailbox access can trigger is not a
    second factor. Verifying that the requester really is the account holder is
    the administrator's job, out of band.
    """
    try:
        was_enabled = await user_service.clear_mfa(session, user_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    await session.commit()

    logger.warning("admin_cleared_mfa", user_id=user_id, by=admin.id, was_enabled=was_enabled)
    return MFAClearedResponse(
        detail=(
            "MFA cleared; the user can sign in with their password and re-enroll"
            if was_enabled
            else "MFA was already disabled for this user"
        ),
        mfa_was_enabled=was_enabled,
    )


# ── Waitlist (api.waitlist v1) ────────────────────────────────────


class WaitlistEntryResponse(BaseModel):
    """One waitlist entry as an admin sees it."""

    id: str
    email: str
    name: str | None
    institution: str | None
    field_of_study: str | None
    status: str
    invite_id: str | None
    invited_at: datetime | None
    #: When a visitor first asked to be removed (an admin acts on it), or null.
    removal_requested_at: datetime | None
    #: When the linked invite was accepted (the person registered).
    invite_accepted_at: datetime | None
    created_at: datetime


class WaitlistListResponse(BaseModel):
    """A page of waitlist entries."""

    entries: list[WaitlistEntryResponse]
    total: int
    offset: int
    limit: int


class WaitlistInviteRequest(BaseModel):
    """Options for inviting a waitlist entry. The address is the entry's, never the body's."""

    model_config = ConfigDict(extra="forbid")

    expires_in_days: int | None = Field(default=14, ge=1, le=365)
    note: str | None = Field(default=None, max_length=200)


class WaitlistInviteResponse(BaseModel):
    """An invited entry, its invite, and the link (the only time it is shown)."""

    entry: WaitlistEntryResponse
    invite: InviteResponse
    invite_url: str
    email_sent: bool


def _waitlist_entry_to_response(
    entry: WaitlistEntry, invite: InviteCode | None = None
) -> WaitlistEntryResponse:
    """Serialize an entry; `invite` overrides the relationship when already in hand."""
    linked = invite if invite is not None else entry.invite
    return WaitlistEntryResponse(
        id=entry.id,
        email=entry.email,
        name=entry.name,
        institution=entry.institution,
        field_of_study=entry.field_of_study,
        status=entry.status,
        invite_id=entry.invite_id,
        invited_at=entry.invited_at,
        removal_requested_at=entry.removal_requested_at,
        invite_accepted_at=linked.accepted_at if linked is not None else None,
        created_at=entry.created_at,
    )


@router.get(
    "/admin/waitlist",
    response_model=WaitlistListResponse,
    summary="List the waitlist",
    description="Waitlist entries, oldest first. Admin only.",
)
async def list_waitlist(
    status: Literal["waiting", "invited"] | None = None,
    removal_requested: bool | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    _admin: User = Depends(require_role("admin")),
    session: AsyncSession = Depends(get_session),
) -> WaitlistListResponse:
    """List waitlist entries (admin only)."""
    entries, total = await waitlist_service.list_entries(
        session, status=status, removal_requested=removal_requested, offset=offset, limit=limit
    )
    return WaitlistListResponse(
        entries=[_waitlist_entry_to_response(e) for e in entries],
        total=total,
        offset=offset,
        limit=limit,
    )


@router.post(
    "/admin/waitlist/{entry_id}/invite",
    response_model=WaitlistInviteResponse,
    status_code=201,
    summary="Invite a waitlist entry",
    description=(
        "Mint a single-use invite for the entry's address and email it. Returns the "
        "link whether or not delivery succeeded. 409 when already invited. Admin only."
    ),
)
async def invite_waitlist_entry(
    entry_id: str,
    body: WaitlistInviteRequest,
    admin: User = Depends(require_role("admin")),
    session: AsyncSession = Depends(get_session),
) -> WaitlistInviteResponse:
    """Invite one waitlist entry and email the link (admin only)."""
    try:
        result = await waitlist_service.invite_entry(
            session,
            entry_id,
            created_by=admin.id,
            expires_in_days=body.expires_in_days,
            note=body.note,
        )
    except WaitlistAlreadyInvitedError:
        waitlist_service.record_invite_outcome("already_invited")
        raise
    except InviteError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Waitlist entry not found")

    entry, minted = result.entry, result.minted
    invite_url = (
        f"{settings.app_base_url.rstrip('/')}/register?invite={quote_plus(minted.raw_token)}"
    )
    # Commit before sending, as `/admin/invites/send` does: a send failure must
    # not undo a good invite.
    await session.commit()

    expires_phrase = (
        f"in {body.expires_in_days} days" if body.expires_in_days is not None else "never"
    )
    try:
        email_sent = await email_service.send_invite(
            to_email=entry.email,
            invite_url=invite_url,
            expires_phrase=expires_phrase,
            note=body.note,
        )
    except Exception:
        logger.warning("invite_email_delivery_failed", invite_id=minted.invite.id, exc_info=True)
        email_sent = False

    if email_sent:
        await invite_service.mark_invite_sent(session, minted.invite)
        await session.commit()
    waitlist_service.record_invite_outcome("sent" if email_sent else "not_sent")

    await session.refresh(minted.invite)
    return WaitlistInviteResponse(
        entry=_waitlist_entry_to_response(entry, minted.invite),
        invite=_invite_to_response(minted.invite),
        invite_url=invite_url,
        email_sent=email_sent,
    )


@router.delete(
    "/admin/waitlist/{entry_id}",
    status_code=204,
    summary="Delete a waitlist entry",
    description=(
        "Erase one entry in any status. The linked invite is left alone; revoke it "
        "separately. Admin only."
    ),
)
async def delete_waitlist_entry(
    entry_id: str,
    _admin: User = Depends(require_role("admin")),
    session: AsyncSession = Depends(get_session),
) -> Response:
    """Delete one waitlist entry (admin only)."""
    if not await waitlist_service.delete_entry(session, entry_id):
        raise HTTPException(status_code=404, detail="Waitlist entry not found")
    await session.commit()
    return Response(status_code=204)
