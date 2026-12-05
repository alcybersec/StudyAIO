"""FastAPI authentication dependencies."""

from collections.abc import Callable

import structlog
from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.auth import ACCESS_TOKEN_COOKIE, decode_token, is_token_invalidated
from app.core.auth_metrics import AUTH_HARDENING_TOTAL
from app.core.constants import DEFAULT_ADMIN_ID
from app.core.database import get_session
from app.core.exceptions import (
    AuthenticationError,
    AuthorizationError,
    MfaRequiredError,
    SessionRevokedError,
)
from app.models.user import User
from app.services import consent_service, settings_service, user_service

logger = structlog.get_logger()

# Default admin user for self-hosted mode (matches migration backfill);
# DEFAULT_ADMIN_ID lives in core.constants so services need not import api.
DEFAULT_ADMIN_EMAIL = "admin@studyaio.local"
DEFAULT_ADMIN_USERNAME = "admin"

# In-memory cache for the default user (avoids DB hit per request in self-hosted)
_default_user_cache: User | None = None


async def get_current_user(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> User:
    """Extract and validate the access token from cookies, return the User.

    Raises:
        AuthenticationError: If no token, invalid token, or user not found.
        SessionRevokedError: If the token predates the user's session cutoff.
    """
    token = request.cookies.get(ACCESS_TOKEN_COOKIE)
    if not token:
        raise AuthenticationError("Not authenticated")

    payload = decode_token(token)

    if payload.get("type") != "access":
        raise AuthenticationError("Invalid token type")

    user_id = payload.get("sub")
    if not user_id:
        raise AuthenticationError("Invalid token payload")

    user = await user_service.get_user_by_id(session, user_id)
    if not user:
        raise AuthenticationError("User not found")

    if not user.is_active:
        raise AuthenticationError("Account is deactivated")

    # Reject tokens minted before the last password reset/change or MFA
    # disable (user.tokens_valid_from). None means no restriction. This is a
    # distinct exception type so self-hosted's default-admin fallback cannot
    # swallow it — see get_current_user_or_default.
    if is_token_invalidated(payload, user.tokens_valid_from):
        raise SessionRevokedError("Session invalidated by password change; please sign in again")

    return user


async def get_optional_user(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> User | None:
    """Same as get_current_user but returns None instead of raising.

    A revoked session is no exception: returning None grants no identity, so
    the caller sees an anonymous request, which is exactly what a revoked
    token should get on an endpoint where authentication is optional.

    Returns:
        The authenticated User, or None if authentication failed for any
        reason (including a revoked session).
    """
    try:
        return await get_current_user(request, session)
    except AuthenticationError:
        return None


async def _get_or_create_default_user(session: AsyncSession) -> User:
    """Fetch or create the default admin user for self-hosted mode.

    Returns:
        The default admin User instance.
    """
    global _default_user_cache
    if _default_user_cache is not None:
        # Merge cached user into current session to avoid DetachedInstanceError
        return await session.merge(_default_user_cache, load=False)

    result = await session.execute(select(User).where(User.id == DEFAULT_ADMIN_ID))
    user = result.scalar_one_or_none()

    if not user:
        # First admin user — find any existing admin, or create one
        result = await session.execute(select(User).where(User.role == "admin").limit(1))
        user = result.scalar_one_or_none()

        if not user:
            user = User(
                id=DEFAULT_ADMIN_ID,
                email=DEFAULT_ADMIN_EMAIL,
                username=DEFAULT_ADMIN_USERNAME,
                role="admin",
                tier="pro",
                is_active=True,
                email_verified=True,
            )
            session.add(user)
            await session.flush()
            logger.info("default_admin_created", user_id=user.id)

    _default_user_cache = user
    return user


async def get_current_user_or_default(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> User:
    """Get the current authenticated user, or the default admin in single-user mode.

    Only the explicit opt-in `settings.single_user_mode` (SEC-05, GL#25) returns
    the default admin without authentication; `self_hosted` alone does not.
    Otherwise delegates to get_current_user, which requires a valid JWT cookie.

    Returns:
        A User instance (always real, never None).

    Raises:
        AuthenticationError: In SaaS mode, if authentication fails.
        SessionRevokedError: In either mode, if the presented token was
            revoked by a password reset/change or MFA disable.
    """
    if settings.single_user_mode:
        # Try JWT auth first (user may have logged in even in self-hosted)
        try:
            return await get_current_user(request, session)
        except SessionRevokedError:
            # A revoked session is a deliberate act by the user, not the
            # "never logged in" case the fallback exists for. Falling back
            # here would hand the caller the (admin) default identity — an
            # upgrade, not a rejection.
            raise
        except AuthenticationError:
            return await _get_or_create_default_user(session)
    else:
        return await get_current_user(request, session)


async def require_ai_consent(
    user: User = Depends(get_current_user_or_default),
) -> User:
    """Refuse with 403 ``ai_consent_required`` unless the caller has consented.

    Attach as a route-level ``dependencies=[Depends(require_ai_consent)]`` on every
    endpoint that spends AI or enqueues AI pipeline work for the caller (SEC-08,
    GL#38). It reuses ``get_current_user_or_default``, so it sees the same caller
    the handler does and a revoked session is rejected first.

    Raises:
        AiConsentRequiredError: The caller has no current-version consent.
    """
    consent_service.require_consent(user)
    return user


async def get_user_tz(
    user: User = Depends(get_current_user_or_default),
    session: AsyncSession = Depends(get_session),
) -> str:
    """Resolve the caller's IANA time zone once per request (R-023 clock policy).

    Returns:
        The zone stored in the caller's settings, "UTC" when none is stored.
    """
    return await settings_service.get_user_timezone(session, user.id)


def require_role(*allowed_roles: str) -> Callable:
    """Dependency factory that checks if the current user has one of the allowed roles.

    Args:
        *allowed_roles: Roles that are permitted (e.g., "admin", "user").

    Returns:
        A FastAPI dependency function.
    """

    async def _check_role(user: User = Depends(get_current_user)) -> User:
        if user.role not in allowed_roles:
            raise AuthorizationError(
                f"Role '{user.role}' is not authorized. Required: {', '.join(allowed_roles)}"
            )
        # BETA-08 F4: admin power needs a second factor. Single-user mode has
        # no sign-in at all, so there is nothing to enrol there.
        if (
            "admin" in allowed_roles
            and settings.admin_require_mfa
            and not settings.single_user_mode
            and not user.mfa_enabled
        ):
            AUTH_HARDENING_TOTAL.labels(outcome="admin_mfa_required").inc()
            raise MfaRequiredError()
        return user

    return _check_role


def require_plan(*allowed_tiers: str) -> Callable:
    """Dependency factory that checks tier, with self_hosted bypass.

    Args:
        *allowed_tiers: Tiers that are permitted (e.g., "pro").

    Returns:
        A FastAPI dependency function.
    """

    async def _check_plan(user: User = Depends(get_current_user)) -> User:
        # Self-hosted mode bypasses tier checks
        if settings.self_hosted:
            return user
        if user.tier not in allowed_tiers:
            raise AuthorizationError(
                f"Tier '{user.tier}' is not authorized. Required: {', '.join(allowed_tiers)}"
            )
        return user

    return _check_plan
