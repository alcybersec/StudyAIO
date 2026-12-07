"""Tests for calendar sync API endpoints."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from tests.conftest import isolated_storage


@pytest.fixture
async def cal_client(mock_session, default_test_user):
    """Async client for calendar API tests."""
    from app.api.deps import get_current_user, get_current_user_or_default
    from app.core.database import get_session
    from app.core.rate_limit import limiter
    from app.main import app

    async def override_session():
        yield mock_session

    async def override_user():
        return default_test_user

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[get_current_user_or_default] = override_user
    app.dependency_overrides[get_current_user] = override_user

    limiter.reset()

    with isolated_storage():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            yield client

    app.dependency_overrides.clear()


class TestConnectEndpoint:
    """Tests for POST /api/calendar/connect."""

    @pytest.mark.asyncio
    async def test_connect_endpoint(self, cal_client):
        """Connect endpoint calls service and returns sync info."""
        mock_sync = MagicMock()
        mock_sync.id = "sync-001"
        mock_sync.google_calendar_id = "cal@group.calendar.google.com"

        with patch(
            "app.api.calendar_sync.gcal_service.connect_google_calendar",
            new_callable=AsyncMock,
            return_value=mock_sync,
        ):
            response = await cal_client.post(
                "/api/calendar/connect",
                json={"auth_code": "test-code"},
            )

        assert response.status_code == 200
        data = response.json()
        assert data["sync_id"] == "sync-001"
        assert data["calendar_id"] == "cal@group.calendar.google.com"


class TestStatusEndpoint:
    """Tests for GET /api/calendar/status."""

    @pytest.mark.asyncio
    async def test_status_endpoint_returns_calendars(self, cal_client):
        """Status endpoint returns list of connected calendars."""
        with patch(
            "app.api.calendar_sync.gcal_service.get_sync_status",
            new_callable=AsyncMock,
            return_value=[
                {
                    "id": "sync-001",
                    "google_calendar_id": "cal@group.calendar.google.com",
                    "sync_direction": "push",
                    "last_synced_at": "2026-03-06T12:00:00",
                    "event_count": 5,
                }
            ],
        ):
            response = await cal_client.get("/api/calendar/status")

        assert response.status_code == 200
        data = response.json()
        assert len(data["calendars"]) == 1
        assert data["calendars"][0]["event_count"] == 5


class TestDisconnectEndpoint:
    """Tests for DELETE /api/calendar/disconnect/{sync_id}."""

    @pytest.mark.asyncio
    async def test_disconnect_endpoint(self, cal_client, default_test_user):
        """Disconnect endpoint calls the service, scoped to the caller."""
        with patch(
            "app.api.calendar_sync.gcal_service.disconnect_calendar",
            new_callable=AsyncMock,
            return_value=True,
        ) as mock_disconnect:
            response = await cal_client.delete("/api/calendar/disconnect/sync-001")

        assert response.status_code == 200
        assert response.json()["detail"] == "Calendar disconnected"
        # sync_id comes from the path, so the lookup has to carry the caller's
        # identity or any user can disconnect anyone's calendar. The mock
        # returns True regardless, so the 200 above proves nothing by itself.
        assert mock_disconnect.await_args.args[1:] == (default_test_user.id, "sync-001")


class TestSyncEndpoint:
    """Tests for POST /api/calendar/sync."""

    @pytest.mark.asyncio
    async def test_sync_endpoint(self, cal_client):
        """Sync endpoint triggers sync and returns results."""
        with (
            patch(
                "app.api.calendar_sync.gcal_service.get_sync_status",
                new_callable=AsyncMock,
                return_value=[{"id": "sync-001"}],
            ),
            patch(
                "app.api.calendar_sync.gcal_service.sync_calendar",
                new_callable=AsyncMock,
                return_value={"pushed": 3, "pulled": 1},
            ),
        ):
            response = await cal_client.post("/api/calendar/sync")

        assert response.status_code == 200
        data = response.json()
        assert data["pushed"] == 3
        assert data["pulled"] == 1


class TestWebhookEndpoint:
    """Tests for POST /api/calendar/webhook (stateless channel token)."""

    _PATCH = "app.api.calendar_sync.gcal_service.handle_gcal_webhook"

    @staticmethod
    def _headers(token: str | None, channel: str = "sync-001") -> dict[str, str]:
        headers = {"x-goog-channel-id": channel, "x-goog-resource-id": "resource-123"}
        if token is not None:
            headers["x-goog-channel-token"] = token
        return headers

    @pytest.mark.asyncio
    async def test_webhook_with_valid_token_is_handled(self, cal_client):
        from app.services.gcal_service import channel_token_for

        with patch(self._PATCH, new_callable=AsyncMock) as mock_webhook:
            response = await cal_client.post(
                "/api/calendar/webhook",
                headers=self._headers(channel_token_for("sync-001")),
            )

        assert response.status_code == 200
        mock_webhook.assert_awaited_once_with(
            mock_webhook.call_args[0][0],  # session
            "sync-001",
            "resource-123",
        )

    @pytest.mark.asyncio
    async def test_webhook_without_token_has_no_side_effect(self, cal_client):
        with patch(self._PATCH, new_callable=AsyncMock) as mock_webhook:
            response = await cal_client.post("/api/calendar/webhook", headers=self._headers(None))

        assert response.status_code == 401
        mock_webhook.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_webhook_with_wrong_token_has_no_side_effect(self, cal_client):
        with patch(self._PATCH, new_callable=AsyncMock) as mock_webhook:
            response = await cal_client.post(
                "/api/calendar/webhook", headers=self._headers("not-the-token")
            )

        assert response.status_code == 401
        mock_webhook.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_webhook_token_for_another_sync_is_rejected(self, cal_client):
        """A token is bound to its sync id; another channel's token does not transfer."""
        from app.services.gcal_service import channel_token_for

        with patch(self._PATCH, new_callable=AsyncMock) as mock_webhook:
            response = await cal_client.post(
                "/api/calendar/webhook",
                headers=self._headers(channel_token_for("sync-002"), channel="sync-001"),
            )

        assert response.status_code == 401
        mock_webhook.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_webhook_rejection_is_counted(self, cal_client):
        from app.core.auth_metrics import AUTH_HARDENING_TOTAL

        before = AUTH_HARDENING_TOTAL.labels(outcome="gcal_webhook_bad_token")._value.get()
        with patch(self._PATCH, new_callable=AsyncMock):
            await cal_client.post("/api/calendar/webhook", headers=self._headers("nope"))
        after = AUTH_HARDENING_TOTAL.labels(outcome="gcal_webhook_bad_token")._value.get()
        assert after == before + 1

    @pytest.mark.asyncio
    async def test_webhook_missing_channel_id_is_400(self, cal_client):
        with patch(self._PATCH, new_callable=AsyncMock) as mock_webhook:
            response = await cal_client.post("/api/calendar/webhook")
        assert response.status_code == 400
        mock_webhook.assert_not_awaited()


class TestChannelToken:
    def test_token_is_deterministic_and_per_sync(self):
        from app.services.gcal_service import channel_token_for

        assert channel_token_for("a") == channel_token_for("a")
        assert channel_token_for("a") != channel_token_for("b")

    def test_token_depends_on_the_server_secret(self):
        from pydantic import SecretStr

        from app.config import settings
        from app.services.gcal_service import channel_token_for

        before = channel_token_for("a")
        with patch.object(settings, "jwt_secret_key", SecretStr("another-secret-value-xyz")):
            assert channel_token_for("a") != before
