"""BETA-08: auth hardening from the BETA-07 safety review (F1-F4, A1-A3).

One test group per finding. Each asserts behaviour, not the status line alone.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import ValidationError

from app.api.auth_schemas import ChangePasswordRequest, LoginRequest, RegisterRequest
from app.api.deps import require_role
from app.config import Settings
from app.core.exceptions import (
    AuthenticationError,
    AuthorizationError,
    OAuthAccountLinkRequiredError,
    RegistrationClosedError,
)
from app.services import user_service


def _session_returning(user):
    result = MagicMock()
    result.scalar_one_or_none.return_value = user
    session = AsyncMock()
    session.execute.return_value = result
    return session


# -- F1: login spends one password verify whatever the address ----------


class TestLoginConstantWork:
    @pytest.mark.asyncio
    async def test_unknown_email_still_verifies_once_against_a_dummy_hash(self):
        with patch.object(user_service, "verify_password", MagicMock(return_value=False)) as v:
            with pytest.raises(AuthenticationError, match="Invalid email or password"):
                await user_service.authenticate_user(
                    _session_returning(None), "n@example.com", "pw"
                )
        assert v.call_count == 1
        assert v.call_args.args[0] == "pw"
        assert v.call_args.args[1].startswith("$argon2")

    @pytest.mark.asyncio
    async def test_passwordless_user_still_verifies_once_against_a_dummy_hash(self):
        user = SimpleNamespace(hashed_password=None, is_active=True)
        with patch.object(user_service, "verify_password", MagicMock(return_value=False)) as v:
            with pytest.raises(AuthenticationError, match="Invalid email or password"):
                await user_service.authenticate_user(
                    _session_returning(user), "n@example.com", "pw"
                )
        assert v.call_count == 1
        assert v.call_args.args[1].startswith("$argon2")

    @pytest.mark.asyncio
    async def test_dummy_hash_never_accepts_even_when_verify_says_true(self):
        """A fake-positive verify on the dummy must not log anyone in."""
        with patch.object(user_service, "verify_password", MagicMock(return_value=True)):
            with pytest.raises(AuthenticationError):
                await user_service.authenticate_user(_session_returning(None), "n@example.com", "x")

    @pytest.mark.asyncio
    async def test_known_user_verifies_against_their_own_hash(self):
        user = SimpleNamespace(hashed_password="$argon2id$real", is_active=True)
        with patch.object(user_service, "verify_password", MagicMock(return_value=False)) as v:
            with pytest.raises(AuthenticationError):
                await user_service.authenticate_user(
                    _session_returning(user), "a@example.com", "pw"
                )
        assert v.call_args.args[1] == "$argon2id$real"


# -- F2 + A1: forgot-password ---------------------------------------------


class TestForgotPasswordBackground:
    @pytest.mark.asyncio
    async def test_response_returns_before_delivery_runs(self, async_client, mock_session):
        minted = user_service.MintedMagicLink(link=MagicMock(), raw_token="reset-token-123")
        order: list[str] = []
        with (
            patch(
                "app.api.auth.user_service.request_password_reset",
                AsyncMock(return_value=minted),
            ),
            patch(
                "app.api.auth.user_service.deliver_password_reset",
                AsyncMock(side_effect=lambda *a: order.append("deliver")),
            ),
            patch("app.api.auth.BackgroundTasks.add_task") as add_task,
        ):
            response = await async_client.post(
                "/api/auth/forgot-password", json={"email": "real@example.com"}
            )
        assert response.status_code == 202
        assert order == []  # nothing ran inline
        add_task.assert_called_once()

    @pytest.mark.asyncio
    async def test_unknown_and_known_bodies_are_identical(self, async_client, mock_session):
        minted = user_service.MintedMagicLink(link=MagicMock(), raw_token="t" * 43)
        answers = []
        for i, result in enumerate((None, minted)):
            with (
                patch(
                    "app.api.auth.user_service.request_password_reset",
                    AsyncMock(return_value=result),
                ),
                patch("app.api.auth.user_service.deliver_password_reset", AsyncMock()),
            ):
                r = await async_client.post(
                    "/api/auth/forgot-password", json={"email": f"x{i}@example.com"}
                )
            answers.append((r.status_code, r.text))
        assert answers[0] == answers[1]


class TestResetCooldown:
    @pytest.mark.asyncio
    async def test_second_request_inside_five_minutes_sends_nothing_but_looks_the_same(
        self, async_client, mock_session
    ):
        minted = user_service.MintedMagicLink(link=MagicMock(), raw_token="t" * 43)
        with (
            patch(
                "app.api.auth.user_service.request_password_reset",
                AsyncMock(return_value=minted),
            ) as request_reset,
            patch("app.api.auth.user_service.deliver_password_reset", AsyncMock()) as deliver,
        ):
            first = await async_client.post(
                "/api/auth/forgot-password", json={"email": "cool@example.com"}
            )
            second = await async_client.post(
                "/api/auth/forgot-password", json={"email": "COOL@example.com"}
            )
        assert (first.status_code, first.text) == (second.status_code, second.text)
        assert request_reset.await_count == 1
        assert deliver.await_count == 1

    @pytest.mark.asyncio
    async def test_cooldown_applies_to_unknown_addresses_too(self, async_client, mock_session):
        with patch(
            "app.api.auth.user_service.request_password_reset", AsyncMock(return_value=None)
        ) as request_reset:
            for _ in range(2):
                await async_client.post(
                    "/api/auth/forgot-password", json={"email": "ghost@example.com"}
                )
        assert request_reset.await_count == 1

    @pytest.mark.asyncio
    async def test_key_is_hashed_and_expires_in_five_minutes(self):
        from app.core import reset_cooldown
        from app.core.redis import redis_client

        assert await reset_cooldown.claim("Someone@Example.com") is True
        assert await reset_cooldown.claim("someone@example.com") is False
        keys = [k for k in type(redis_client)._store if k.startswith("reset_cooldown:")]
        assert len(keys) == 1
        assert "someone" not in keys[0] and "example" not in keys[0]
        assert 0 < await redis_client.ttl(keys[0]) <= 300

    @pytest.mark.asyncio
    async def test_redis_outage_fails_open_and_never_logs_the_address(self):
        from app.core import reset_cooldown

        broken = MagicMock()
        broken.set = AsyncMock(side_effect=RuntimeError("down"))
        with (
            patch("app.core.redis.redis_client", broken),
            patch.object(reset_cooldown, "logger") as log,
        ):
            assert await reset_cooldown.claim("secret-person@example.com") is True
        assert "secret-person" not in repr(log.mock_calls)


# -- F3: OAuth sign-up respects REGISTRATION_MODE ---------------------------


class TestOAuthRegistrationMode:
    def _session(self):
        session = AsyncMock()
        session.add = MagicMock()
        none = MagicMock()
        none.scalar_one_or_none.return_value = None
        session.execute = AsyncMock(side_effect=[none, none, none])
        return session

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["invite", "closed"])
    async def test_new_identity_without_a_user_is_refused(self, mode):
        session = self._session()
        with patch("app.services.user_service.settings") as s:
            s.registration_mode = mode
            with pytest.raises(RegistrationClosedError):
                await user_service.create_or_link_oauth(
                    session, "github", "gh-1", "new@example.com", email_verified=True
                )
        session.add.assert_not_called()

    @pytest.mark.asyncio
    async def test_open_mode_still_creates(self):
        session = self._session()
        with (
            patch("app.services.user_service.settings") as s,
            patch(
                "app.services.user_service.notification_service.seed_default_preferences",
                AsyncMock(),
            ),
        ):
            s.registration_mode = "open"
            user = await user_service.create_or_link_oauth(
                session, "github", "gh-1", "new@example.com", email_verified=True
            )
        assert user.email == "new@example.com"

    @pytest.mark.asyncio
    async def test_existing_oauth_identity_still_signs_in_when_closed(self):
        existing = SimpleNamespace(user_id="u1", access_token="a", refresh_token="b")
        found = MagicMock()
        found.scalar_one_or_none.return_value = existing
        session = AsyncMock()
        session.execute = AsyncMock(return_value=found)
        user = SimpleNamespace(last_login_at=None, avatar_url=None)
        with (
            patch("app.services.user_service.settings") as s,
            patch("app.services.user_service.get_user_by_id", AsyncMock(return_value=user)),
        ):
            s.registration_mode = "closed"
            got = await user_service.create_or_link_oauth(
                session, "github", "gh-1", "a@example.com", email_verified=True
            )
        assert got is user

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "exc", [RegistrationClosedError(), OAuthAccountLinkRequiredError("exists")]
    )
    async def test_callback_gives_one_generic_outcome(self, async_client, mock_session, exc):
        from app.core.oauth import OAUTH_STATE_COOKIE, OAuthUserInfo

        info = OAuthUserInfo(
            provider_user_id="1",
            email="o@example.com",
            name="O",
            avatar_url=None,
            email_verified=True,
        )
        with (
            patch("app.api.auth.validate_oauth_state", AsyncMock(return_value=True)),
            patch("app.api.auth.exchange_code_for_token", AsyncMock(return_value={"t": "x"})),
            patch("app.api.auth.fetch_userinfo", AsyncMock(return_value=info)),
            patch("app.api.auth.user_service.create_or_link_oauth", AsyncMock(side_effect=exc)),
        ):
            response = await async_client.get(
                "/api/auth/oauth/github/callback?code=a&state=s",
                cookies={OAUTH_STATE_COOKIE: "s"},
                follow_redirects=False,
            )
        assert response.status_code == 302
        assert "error=oauth_failed" in response.headers["location"]
        assert "oauth_account_exists" not in response.headers["location"]
        cookies = response.headers.get_list("set-cookie")
        assert all("access_token" not in c for c in cookies)


# -- F4: admin role requires MFA -------------------------------------------


class TestAdminRequiresMfa:
    async def _call(self, user, require=True, single=False):
        check = require_role("admin")
        with patch("app.api.deps.settings") as s:
            s.admin_require_mfa = require
            s.single_user_mode = single
            return await check(user)

    @pytest.mark.asyncio
    async def test_admin_without_mfa_gets_mfa_required(self):
        user = SimpleNamespace(role="admin", mfa_enabled=False)
        with pytest.raises(AuthorizationError) as caught:
            await self._call(user)
        assert type(caught.value).__name__ == "MfaRequiredError"

    @pytest.mark.asyncio
    async def test_mfa_required_is_403_with_a_stable_code(self, async_client, default_test_user):
        from app.api.deps import get_current_user
        from app.main import app

        default_test_user.role = "admin"
        default_test_user.mfa_enabled = False
        app.dependency_overrides[get_current_user] = lambda: default_test_user
        try:
            response = await async_client.get("/api/admin/users")
        finally:
            app.dependency_overrides.pop(get_current_user, None)
        assert response.status_code == 403
        assert response.json()["code"] == "mfa_required"

    @pytest.mark.asyncio
    async def test_admin_with_mfa_passes(self):
        user = SimpleNamespace(role="admin", mfa_enabled=True)
        assert await self._call(user) is user

    @pytest.mark.asyncio
    async def test_single_user_mode_is_exempt(self):
        user = SimpleNamespace(role="admin", mfa_enabled=False)
        assert await self._call(user, single=True) is user

    @pytest.mark.asyncio
    async def test_flag_off_is_exempt(self):
        user = SimpleNamespace(role="admin", mfa_enabled=False)
        assert await self._call(user, require=False) is user

    @pytest.mark.asyncio
    async def test_non_admin_routes_do_not_need_mfa(self):
        user = SimpleNamespace(role="user", mfa_enabled=False)
        check = require_role("user")
        with patch("app.api.deps.settings") as s:
            s.admin_require_mfa = True
            s.single_user_mode = False
            assert await check(user) is user

    def test_setting_defaults_true(self):
        assert Settings.model_fields["admin_require_mfa"].default is True


# -- A2: password length bounds are consistent -------------------------------


class TestPasswordBounds:
    def test_login_rejects_over_128(self):
        with pytest.raises(ValidationError):
            LoginRequest(email="a@example.com", password="x" * 129)

    def test_login_accepts_128(self):
        LoginRequest(email="a@example.com", password="x" * 128)

    def test_all_password_inputs_share_the_same_ceiling(self):
        with pytest.raises(ValidationError):
            ChangePasswordRequest(old_password="x" * 129, new_password="y" * 8)
        with pytest.raises(ValidationError):
            ChangePasswordRequest(old_password="x", new_password="y" * 129)
        with pytest.raises(ValidationError):
            RegisterRequest(email="a@example.com", username="abc", password="x" * 129)
        ChangePasswordRequest(old_password="x" * 128, new_password="y" * 128)


# -- A3: https base URL needs secure cookies ---------------------------------


class TestSecureCookieStartup:
    def test_https_without_secure_cookie_refuses_to_boot(self):
        from app.main import check_cookie_secure

        with patch("app.main.settings") as s:
            s.app_base_url = "https://study.example.com"
            s.cookie_secure = False
            with pytest.raises(RuntimeError, match="COOKIE_SECURE"):
                check_cookie_secure()

    @pytest.mark.parametrize(
        ("url", "secure"),
        [
            ("https://study.example.com", True),
            ("http://localhost:3001", False),
            ("http://localhost:3001", True),
        ],
    )
    def test_other_combinations_boot(self, url, secure):
        from app.main import check_cookie_secure

        with patch("app.main.settings") as s:
            s.app_base_url = url
            s.cookie_secure = secure
            check_cookie_secure()

    def test_check_runs_in_lifespan(self):
        import inspect

        from app.main import lifespan

        assert "check_cookie_secure()" in inspect.getsource(lifespan)
