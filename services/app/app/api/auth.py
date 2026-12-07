"""Authentication API endpoints."""

import structlog
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth_schemas import (
    AccountDeletedResponse,
    AccountDeleteRequest,
    AuthConfigResponse,
    ChangePasswordRequest,
    ConsentRequest,
    ConsentResponse,
    ForgotPasswordRequest,
    LoginRequest,
    MFADisableRequest,
    MFASetupResponse,
    MFAVerifyRequest,
    OAuthMFARequest,
    RegisterRequest,
    ResetPasswordRequest,
    SessionEndedResponse,
    UpdateProfileRequest,
    UserProfileResponse,
    VerifyEmailRequest,
)
from app.api.deps import get_current_user, get_current_user_or_default
from app.config import settings
from app.core import login_throttle, reset_cooldown
from app.core.auth import (
    ACCESS_TOKEN_COOKIE,
    MFA_PENDING_COOKIE,
    MFA_PENDING_TOKEN_EXPIRE_MINUTES,
    REFRESH_TOKEN_COOKIE,
    create_access_token,
    create_mfa_pending_token,
    create_refresh_token,
    decode_token,
    is_token_invalidated,
    verify_password,
)
from app.core.database import get_session
from app.core.exceptions import (
    AuthenticationError,
    AuthorizationError,
    OAuthAccountLinkRequiredError,
    OAuthEmailUnverifiedError,
    RegistrationClosedError,
    SessionRevokedError,
)
from app.core.oauth import (
    OAUTH_STATE_COOKIE,
    OAUTH_STATE_COOKIE_PATH,
    STATE_TTL_SECONDS,
    VALID_PROVIDERS,
    build_authorize_url,
    exchange_code_for_token,
    fetch_userinfo,
    generate_oauth_state,
    state_matches_cookie,
    store_oauth_state,
    validate_oauth_state,
)
from app.core.rate_limit import limiter
from app.core.security import generate_qr_code_base64, setup_totp, verify_totp
from app.models.user import User
from app.services import account_service, consent_service, invite_service, user_service

logger = structlog.get_logger()

router = APIRouter(prefix="/auth")

# Cookie settings
_COOKIE_SAMESITE = "lax"
_COOKIE_HTTPONLY = True


def _set_auth_cookies(response: Response, user: User) -> None:
    """Set HttpOnly access and refresh token cookies."""
    access_token = create_access_token(user.id, user.role, user.tier)
    refresh_token = create_refresh_token(user.id)

    response.set_cookie(
        key=ACCESS_TOKEN_COOKIE,
        value=access_token,
        httponly=_COOKIE_HTTPONLY,
        secure=settings.cookie_secure,
        samesite=_COOKIE_SAMESITE,
        path="/",
        max_age=settings.jwt_access_token_expire_minutes * 60,
    )
    response.set_cookie(
        key=REFRESH_TOKEN_COOKIE,
        value=refresh_token,
        httponly=_COOKIE_HTTPONLY,
        secure=settings.cookie_secure,
        samesite=_COOKIE_SAMESITE,
        path="/",
        max_age=settings.jwt_refresh_token_expire_days * 86400,
    )


def _clear_auth_cookies(response: Response) -> None:
    """Clear auth cookies."""
    response.delete_cookie(ACCESS_TOKEN_COOKIE, path="/")
    response.delete_cookie(REFRESH_TOKEN_COOKIE, path="/")


def _set_oauth_state_cookie(response: Response, state: str) -> None:
    """Mirror the OAuth state into a short-lived cookie on this browser.

    The pair is what binds the flow to one browser: Redis proves we minted the
    state, the cookie proves the browser at the callback is the one we minted
    it for. See ``app.core.oauth.OAUTH_STATE_COOKIE``.
    """
    response.set_cookie(
        key=OAUTH_STATE_COOKIE,
        value=state,
        httponly=_COOKIE_HTTPONLY,
        secure=settings.cookie_secure,
        samesite=_COOKIE_SAMESITE,
        path=OAUTH_STATE_COOKIE_PATH,
        max_age=STATE_TTL_SECONDS,
    )


def _clear_oauth_state_cookie(response: Response) -> None:
    """Drop the state cookie. Every exit from the callback does this."""
    response.delete_cookie(OAUTH_STATE_COOKIE, path=OAUTH_STATE_COOKIE_PATH)


def _oauth_failure_redirect(reason: str) -> RedirectResponse:
    """Bounce back to the login page with a reason, clearing flow state.

    Built through one helper so no failure path can forget the cookie: a state
    left behind would be replayable for its full ten minutes.
    """
    redirect = RedirectResponse(url=f"/login?error={reason}", status_code=302)
    _clear_oauth_state_cookie(redirect)
    return redirect


def _totp_matches(user: User, code: str) -> bool:
    """Check a TOTP code, failing closed when the seed is unreadable.

    ``mfa_enabled`` is the only switch for demanding a second factor. A ``None``
    seed on such an account (undecryptable at rest) is a refused code, never
    "MFA off"; the caller counts it as a failed attempt.
    """
    if not user.mfa_secret:
        # Fresh proxy on purpose: a module logger is cached on first use and then
        # ignores structlog.testing.capture_logs, which the contract tests rely on.
        structlog.get_logger().warning("mfa_secret_unavailable", user_id=user.id)
        return False
    return verify_totp(user.mfa_secret, code)


def _set_mfa_pending_cookie(response: Response, user: User) -> None:
    """Hand the browser a half-finished sign-in awaiting its second factor."""
    response.set_cookie(
        key=MFA_PENDING_COOKIE,
        value=create_mfa_pending_token(user.id),
        httponly=_COOKIE_HTTPONLY,
        secure=settings.cookie_secure,
        samesite=_COOKIE_SAMESITE,
        path="/",
        max_age=MFA_PENDING_TOKEN_EXPIRE_MINUTES * 60,
    )


def _clear_mfa_pending_cookie(response: Response) -> None:
    """Drop the pending-MFA cookie."""
    response.delete_cookie(MFA_PENDING_COOKIE, path="/")


@router.get("/config")
async def get_auth_config() -> AuthConfigResponse:
    """Return public auth configuration (no auth required)."""
    providers: list[str] = []
    if settings.google_client_id:
        providers.append("google")
    if settings.github_client_id:
        providers.append("github")

    mode = settings.registration_mode
    return AuthConfigResponse(
        self_hosted=settings.self_hosted,
        registration_enabled=not settings.single_user_mode and mode != "closed",
        oauth_providers=providers,
        demo_enabled=settings.demo_enabled,
        registration_mode=mode,
        invite_required=mode == "invite",
    )


@router.post("/register", status_code=201)
@limiter.limit(lambda: "3/minute")
async def register(
    request: Request,
    body: RegisterRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> UserProfileResponse:
    """Register a new user account.

    Gated by `REGISTRATION_MODE`: "open" accepts anyone, "invite" requires a
    valid invite code, "closed" rejects everything. Enforced here rather than in
    the UI — `/config` only tells the frontend what to render.
    """
    mode = settings.registration_mode

    if mode == "closed":
        raise RegistrationClosedError()

    invite = None
    if mode == "invite":
        # Redeem before creating the user so an invalid code costs nothing, and
        # so a failed registration below rolls the use back with the same
        # transaction.
        invite = await invite_service.redeem_invite(
            session, body.invite_code or "", email=body.email
        )

    user = await user_service.register_user(session, body.email, body.username, body.password)

    if invite is not None:
        user.invite_code_id = invite.id
    minted = await user_service.create_email_verification_link(session, user)
    await session.commit()
    _set_auth_cookies(response, user)

    # Deliver after the commit so the link can never arrive before its token is
    # durable. Failures are swallowed — registration must not fail over email.
    try:
        await user_service.deliver_email_verification(body.email, minted.raw_token)
    except Exception:
        logger.warning("email_verification_delivery_failed", exc_info=True)

    return UserProfileResponse.model_validate(user)


@router.post("/login")
@limiter.limit(lambda: "5/minute")
async def login(
    request: Request,
    body: LoginRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> UserProfileResponse:
    """Authenticate with email and password."""
    # Slow down guessing against *this account*, whatever address it comes from
    # (issue #37). Deliberately before the password is checked, so an address
    # with no account is indistinguishable from one with an account.
    await login_throttle.apply_delay(body.email)

    # Set only when a backup code was spent, so the response can tell the user
    # how many are left. 0 is a real value here -- test against None, never
    # truthiness, or the last code silently reports nothing.
    backup_codes_remaining: int | None = None

    try:
        user = await user_service.authenticate_user(session, body.email, body.password)

        # Check MFA if enabled. Either second factor is accepted, and both are
        # reached only after the password verified above: neither field is a way
        # around the first factor.
        if user.mfa_enabled:
            if body.totp_code:
                if not _totp_matches(user, body.totp_code):
                    raise AuthorizationError("Invalid MFA code")
            elif body.backup_code:
                backup_codes_remaining = await user_service.consume_backup_code(
                    session, user, body.backup_code
                )
                if backup_codes_remaining is None:
                    # Deliberately the same error as a wrong TOTP code. A caller
                    # must not be able to tell a wrong recovery code from a
                    # wrong authenticator code, from an account with no codes
                    # left, or from an account that never enrolled any.
                    raise AuthorizationError("Invalid MFA code")
            else:
                raise AuthorizationError("MFA code required")
    except (AuthenticationError, AuthorizationError):
        # A correct password with a wrong second factor is still a failed
        # attempt: an attacker holding the password must not get unlimited
        # codes to guess. This covers backup codes too -- they are the weaker
        # of the two factors on offer, so they need the throttle more.
        await login_throttle.record_failure(body.email)
        raise

    await login_throttle.clear(body.email)
    await session.commit()
    _set_auth_cookies(response, user)

    profile = UserProfileResponse.model_validate(user)
    if backup_codes_remaining is None:
        return profile

    logger.info("login_with_backup_code", user_id=user.id, remaining=backup_codes_remaining)
    return profile.model_copy(update={"backup_codes_remaining": backup_codes_remaining})


@router.post("/logout")
async def logout(response: Response) -> dict[str, str]:
    """Log out by clearing auth cookies."""
    _clear_auth_cookies(response)
    return {"detail": "Logged out"}


@router.post("/refresh")
async def refresh_tokens(
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    """Rotate access and refresh tokens."""
    token = request.cookies.get(REFRESH_TOKEN_COOKIE)
    if not token:
        raise AuthenticationError("No refresh token")

    payload = decode_token(token)
    if payload.get("type") != "refresh":
        raise AuthenticationError("Invalid token type")

    user_id = payload.get("sub")
    user = await user_service.get_user_by_id(session, user_id)
    if not user or not user.is_active:
        raise AuthenticationError("User not found or inactive")

    # The refresh token itself must postdate the last password reset/change
    # or MFA disable — otherwise a stolen refresh token would keep minting
    # fresh access tokens after the user tried to lock it out.
    if is_token_invalidated(payload, user.tokens_valid_from):
        raise SessionRevokedError("Session invalidated by password change; please sign in again")

    _set_auth_cookies(response, user)
    return {"detail": "Tokens refreshed"}


@router.get("/me")
async def get_me(user: User = Depends(get_current_user)) -> UserProfileResponse:
    """Get current user profile."""
    return UserProfileResponse.model_validate(user)


@router.post("/consent")
async def record_ai_consent(
    body: ConsentRequest | None = None,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user_or_default),
) -> ConsentResponse:
    """Record the caller's consent to AI processing of their content.

    Stores now and the current disclosure version. A client that echoes the
    version it displayed gets 409 if the wording has since changed, so a stale
    page can never record consent to text the user did not see.
    """
    if (
        body is not None
        and body.version is not None
        and body.version != settings.ai_consent_version
    ):
        raise HTTPException(
            status_code=409,
            detail="The AI-processing disclosure has changed; reload and review it again",
        )
    await consent_service.record_consent(session, user)
    return ConsentResponse(
        ai_consent_required=consent_service.consent_required(user),
        ai_consent_version=settings.ai_consent_version,
    )


@router.put("/me")
async def update_me(
    body: UpdateProfileRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> UserProfileResponse:
    """Update current user profile."""
    updated = await user_service.update_profile(
        session, user.id, username=body.username, avatar_url=body.avatar_url
    )
    await session.commit()
    return UserProfileResponse.model_validate(updated)


@router.post("/change-password")
async def change_password(
    body: ChangePasswordRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> SessionEndedResponse:
    """Change password for the current user, ending every session.

    ``change_password`` stamps ``tokens_valid_from``, which revokes the
    caller's own cookies along with every other session — the right posture
    when the reason for the change is that somebody else has the old password.
    Clearing the cookies here makes that deliberate: the client gets a flagged
    sign-out to act on instead of discovering a 401 on its next request.
    """
    await user_service.change_password(session, user.id, body.old_password, body.new_password)
    await session.commit()
    _clear_auth_cookies(response)
    logger.info("password_changed_session_ended", user_id=user.id)
    return SessionEndedResponse(detail="Password changed; please sign in again")


_FORGOT_PASSWORD_DETAIL = "If an account exists with that email, a reset link has been sent"


async def _deliver_reset_in_background(email: str, raw_token: str) -> None:
    """Send the reset mail after the response. Failures are logged, never raised."""
    try:
        await user_service.deliver_password_reset(email, raw_token)
    except Exception:
        logger.warning("password_reset_delivery_failed", exc_info=True)


@router.post("/forgot-password", status_code=202)
@limiter.limit(lambda: "3/minute")
async def forgot_password(
    request: Request,
    body: ForgotPasswordRequest,
    background: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    """Request a password reset email. Always returns 202 (no email leak).

    One mail per address per five minutes, enforced silently (BETA-08 A1): a
    second request inside the window answers the same 202 and does nothing.
    """
    if not await reset_cooldown.claim(body.email):
        return {"detail": _FORGOT_PASSWORD_DETAIL}

    minted = await user_service.request_password_reset(session, body.email)
    await session.commit()

    # Deliver after the commit so the link can never arrive before its token is
    # durable, and after the response, so SMTP latency cannot tell a stranger
    # whether the account exists (BETA-08 F2).
    if minted is not None:
        background.add_task(_deliver_reset_in_background, body.email, minted.raw_token)

    return {"detail": _FORGOT_PASSWORD_DETAIL}


@router.post("/reset-password")
@limiter.limit(lambda: "3/minute")
async def reset_password(
    request: Request,
    body: ResetPasswordRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    """Reset password using a magic link token."""
    await user_service.reset_password_with_token(session, body.token, body.new_password)
    await session.commit()
    return {"detail": "Password reset successfully"}


@router.post("/verify-email")
async def verify_email(
    body: VerifyEmailRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    """Verify email address using a magic link token."""
    await user_service.verify_email_token(session, body.token)
    await session.commit()
    return {"detail": "Email verified"}


@router.post("/resend-verification", status_code=202)
@limiter.limit(lambda: "3/minute")
async def resend_verification(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, str]:
    """Resend the email verification link for the current user.

    Always 202 for an unverified account so mail outages stay invisible; an
    already-verified account is told so, since the caller is authenticated and
    there is nothing to hide from them.
    """
    if user.email_verified:
        return {"detail": "Email is already verified"}

    minted = await user_service.create_email_verification_link(session, user)
    await session.commit()

    try:
        await user_service.deliver_email_verification(user.email, minted.raw_token)
    except Exception:
        logger.warning("email_verification_delivery_failed", exc_info=True)

    return {"detail": "Verification email sent"}


@router.post("/mfa/setup")
async def mfa_setup(
    user: User = Depends(get_current_user),
) -> MFASetupResponse:
    """Generate a TOTP secret and QR code for MFA setup."""
    secret, uri = setup_totp(user.email)
    qr_b64 = generate_qr_code_base64(uri)
    return MFASetupResponse(
        secret=secret,
        qr_code_base64=qr_b64,
        provisioning_uri=uri,
    )


@router.post("/mfa/verify")
async def mfa_verify(
    body: MFAVerifyRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """Verify TOTP code and enable MFA. Returns backup codes, once.

    The codes appear in this response and nowhere else -- only their hashes are
    stored, so it cannot be reissued. Losing them is not a lockout: a user who
    still has their authenticator can disable and re-enable MFA for a fresh set,
    and one who has lost both needs an admin (`/admin/users/{id}/mfa-reset`).
    """
    try:
        backup_codes = await user_service.enable_mfa(session, user.id, body.totp_code, body.secret)
    except ValueError as exc:
        # Refusing to re-enroll over live MFA is a client error, not a 500.
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await session.commit()
    return {"detail": "MFA enabled", "backup_codes": backup_codes}


@router.post("/mfa/disable")
async def mfa_disable(
    body: MFADisableRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> SessionEndedResponse:
    """Disable MFA for the current user, ending every session.

    Same shape as change-password: ``disable_mfa`` stamps
    ``tokens_valid_from``, so the caller's cookies are dead the moment it
    returns. Clear them rather than leaving the client to trip over a 401.
    """
    try:
        await user_service.disable_mfa(session, user.id, body.totp_code)
    except ValueError as exc:
        # MFA not enabled is a client error, matching /mfa/verify -- not a 500.
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await session.commit()
    _clear_auth_cookies(response)
    logger.info("mfa_disabled_session_ended", user_id=user.id)
    return SessionEndedResponse(detail="MFA disabled; please sign in again")


@router.get("/oauth/{provider}")
@limiter.limit(lambda: "10/minute")
async def oauth_redirect(request: Request, provider: str) -> Response:
    """Redirect the user to an OAuth provider's consent screen.

    Generates a CSRF state token, stores it in Redis, mirrors it into a
    short-lived cookie so the callback can tell this browser from any other,
    and returns a redirect to the provider's authorization URL.

    The authorization URL is built (which checks the provider is configured)
    *before* the state is stored, so an unconfigured provider writes nothing to
    Redis. Limited to 10/minute per client address: a real sign-in needs one
    hit, and Redis also backs the auth limiter, so unbounded state writes
    would become a login outage.
    """
    if provider not in VALID_PROVIDERS:
        raise HTTPException(status_code=400, detail=f"Unknown OAuth provider: {provider}")

    state = generate_oauth_state()
    try:
        url = build_authorize_url(provider, state)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await store_oauth_state(state, provider)

    logger.info("oauth_redirect", provider=provider)
    redirect = RedirectResponse(url=url, status_code=302)
    _set_oauth_state_cookie(redirect, state)
    return redirect


@router.get("/oauth/{provider}/callback")
async def oauth_callback(
    provider: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> Response:
    """Handle the OAuth provider callback after user consent.

    Validates the state token against both Redis and the browser's state
    cookie, exchanges the authorization code for an access token, fetches user
    info, creates or links the user account, challenges MFA if the account has
    it, and otherwise sets auth cookies and redirects to the frontend.
    """
    if provider not in VALID_PROVIDERS:
        raise HTTPException(status_code=400, detail=f"Unknown OAuth provider: {provider}")

    # Extract query params
    code = request.query_params.get("code")
    state = request.query_params.get("state")
    error = request.query_params.get("error")

    if error:
        logger.warning("oauth_callback_error", provider=provider, error=error)
        return _oauth_failure_redirect("oauth_failed")

    if not code or not state:
        return _oauth_failure_redirect("oauth_failed")

    # Bind the state to *this* browser before spending the Redis entry. A state
    # minted for someone else's browser is a login-CSRF attempt, not an expired
    # flow, and consuming the Redis key on its behalf would be doing the
    # attacker's cleanup for them.
    if not state_matches_cookie(state, request.cookies.get(OAUTH_STATE_COOKIE)):
        logger.warning(
            "oauth_state_cookie_mismatch",
            provider=provider,
            cookie_present=OAUTH_STATE_COOKIE in request.cookies,
        )
        raise HTTPException(status_code=403, detail="Invalid or expired OAuth state")

    # Validate CSRF state
    if not await validate_oauth_state(state, provider):
        logger.warning("oauth_invalid_state", provider=provider)
        raise HTTPException(status_code=403, detail="Invalid or expired OAuth state")

    try:
        # Exchange code for token
        token = await exchange_code_for_token(provider, code)

        # Fetch user info from provider
        userinfo = await fetch_userinfo(provider, token)

        if not userinfo.email:
            raise HTTPException(
                status_code=400,
                detail=f"No email returned from {provider}. Check your account privacy settings.",
            )

        # Create or link user. `email_verified` is passed through rather than
        # assumed: the service refuses to create or link on an address the
        # provider will not vouch for.
        user = await user_service.create_or_link_oauth(
            session,
            provider=provider,
            provider_user_id=userinfo.provider_user_id,
            email=userinfo.email,
            email_verified=userinfo.email_verified,
            avatar_url=userinfo.avatar_url,
        )
        await session.commit()

        # A second factor is a second factor whichever door the first one came
        # through. The password path challenges TOTP before it sets cookies;
        # skipping it here would mean anyone who took over the user's Google or
        # GitHub account walked straight past the factor the user believes is
        # protecting this one. There is nowhere to type a code inside a
        # redirect, so the browser gets a pending-MFA token instead and
        # finishes at POST /auth/oauth/mfa.
        if user.mfa_enabled:
            logger.info("oauth_mfa_challenge", provider=provider, user_id=user.id)
            redirect = RedirectResponse(url="/login?mfa=required", status_code=302)
            _clear_oauth_state_cookie(redirect)
            _set_mfa_pending_cookie(redirect, user)
            return redirect

        # Set cookies and redirect to dashboard
        redirect = RedirectResponse(url="/", status_code=302)
        _clear_oauth_state_cookie(redirect)
        _set_auth_cookies(redirect, user)
        logger.info("oauth_login_success", provider=provider, user_id=user.id)
        return redirect

    except OAuthEmailUnverifiedError:
        logger.warning("oauth_email_unverified", provider=provider)
        return _oauth_failure_redirect("oauth_email_unverified")
    except (OAuthAccountLinkRequiredError, RegistrationClosedError):
        # One generic outcome for "no account and sign-up is not open" and for
        # "an account with a password holds this address": telling them apart
        # would let a stranger probe which addresses are registered (BETA-08
        # F3). The refusal is logged and counted server-side.
        logger.warning("oauth_refused", provider=provider)
        return _oauth_failure_redirect("oauth_failed")
    except HTTPException:
        raise
    except Exception:
        logger.exception("oauth_callback_failed", provider=provider)
        return _oauth_failure_redirect("oauth_failed")


@router.post("/oauth/mfa")
@limiter.limit(lambda: "5/minute")
async def oauth_mfa_complete(
    request: Request,
    body: OAuthMFARequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> UserProfileResponse:
    """Finish an OAuth sign-in that the callback stopped to challenge MFA.

    The pending-MFA cookie is the first factor, already proved against the
    provider; this supplies the second. Nothing here can stand in for the
    provider leg — the cookie names the user and cannot be minted by the
    caller — so the two factors stay two factors.

    Throttled per account as well as per address, like the password path: an
    attacker holding a hijacked provider account must not get unlimited guesses
    at the code that is supposed to stop them.
    """
    token = request.cookies.get(MFA_PENDING_COOKIE)
    if not token:
        raise AuthenticationError("No sign-in awaiting a second factor")

    payload = decode_token(token)
    if payload.get("type") != "mfa_pending":
        raise AuthenticationError("Invalid token type")

    user = await user_service.get_user_by_id(session, payload.get("sub"))
    if not user or not user.is_active:
        raise AuthenticationError("User not found or inactive")

    # Disabling MFA, changing a password and an admin MFA reset all stamp
    # `tokens_valid_from`, so a pending token that predates any of them is
    # answering a challenge the account no longer has.
    if is_token_invalidated(payload, user.tokens_valid_from):
        _clear_mfa_pending_cookie(response)
        raise SessionRevokedError("This sign-in expired; please start again")

    if not user.mfa_enabled:
        _clear_mfa_pending_cookie(response)
        raise AuthenticationError("This sign-in expired; please start again")

    await login_throttle.apply_delay(user.email)

    backup_codes_remaining: int | None = None
    try:
        if body.totp_code:
            if not _totp_matches(user, body.totp_code):
                raise AuthorizationError("Invalid MFA code")
        elif body.backup_code:
            backup_codes_remaining = await user_service.consume_backup_code(
                session, user, body.backup_code
            )
            if backup_codes_remaining is None:
                # Same error as a wrong TOTP code, for the same reason as the
                # password path: the caller must not learn which of the two
                # kinds of code they got wrong, or that there are none left.
                raise AuthorizationError("Invalid MFA code")
        else:
            raise AuthorizationError("MFA code required")
    except AuthorizationError:
        await login_throttle.record_failure(user.email)
        raise

    await login_throttle.clear(user.email)
    await session.commit()

    _clear_mfa_pending_cookie(response)
    _set_auth_cookies(response, user)
    logger.info("oauth_mfa_completed", user_id=user.id)

    profile = UserProfileResponse.model_validate(user)
    if backup_codes_remaining is None:
        return profile

    logger.info("oauth_login_with_backup_code", user_id=user.id, remaining=backup_codes_remaining)
    return profile.model_copy(update={"backup_codes_remaining": backup_codes_remaining})


DEMO_USER_ID = "00000000-0000-0000-0000-000000000002"


@router.get("/demo-login")
@limiter.limit(lambda: "10/minute")
async def demo_login(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> Response:
    """Auto-authenticate as the demo user and redirect to dashboard.

    Returns 404 if demo mode is disabled or the demo user doesn't exist.
    """
    if not settings.demo_enabled:
        return JSONResponse(status_code=404, content={"detail": "Demo mode is not enabled"})

    user = await user_service.get_user_by_id(session, DEMO_USER_ID)
    if not user:
        return JSONResponse(status_code=404, content={"detail": "Demo user not found"})

    redirect = RedirectResponse(url="/", status_code=302)
    _set_auth_cookies(redirect, user)
    logger.info("demo_login", user_id=DEMO_USER_ID)
    return redirect


@router.get(
    "/account/export",
    summary="Export my data",
    description="Download everything this account owns as JSON.",
)
async def export_account_data(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> Response:
    """Export the caller's data as a JSON attachment.

    Covers the same tables account deletion removes, so "download my data" and
    "delete my data" can never disagree about what is owned. Credential columns
    (password hash, MFA secret, tokens) are excluded.
    """
    data = await account_service.export_user_data(session, user.id)
    filename = f"studyaio-export-{user.id}.json"
    logger.info("account_data_exported", user_id=user.id)
    return JSONResponse(
        content=data,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.delete(
    "/account",
    response_model=AccountDeletedResponse,
    summary="Delete my account",
    description="Permanently delete this account and all of its data.",
)
@limiter.limit(lambda: "3/minute")
async def delete_account(
    request: Request,
    body: AccountDeleteRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> AccountDeletedResponse:
    """Permanently delete the caller's account and every row they own.

    Irreversible and immediate — there is no grace period, so the request is
    re-authenticated first: with the account password, or, for OAuth-only
    accounts that have none, by typing the username back.
    """
    if user.hashed_password:
        if not body.password or not verify_password(body.password, user.hashed_password):
            raise AuthenticationError("Password is incorrect")
    elif (body.confirm_username or "").strip() != user.username:
        raise AuthenticationError("Type your username to confirm deletion")

    user_id = user.id
    counts = await account_service.delete_user_account(session, user_id)
    await session.commit()

    _clear_auth_cookies(response)
    logger.info("account_deleted", user_id=user_id, tables_touched=len(counts))
    return AccountDeletedResponse(
        detail="Your account and all of its data have been permanently deleted",
        rows_deleted=sum(counts.values()),
    )
