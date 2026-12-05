"""Waitlist routes beyond the contract file: wiring, enumeration, logs, outage.

The contract file (`tests/contracts/test_waitlist_contract.py`) pins shapes and
counters. These tests pin what a mock that returns the same thing for any input
could hide: that the admin dependency is what guards the admin routes, that the
entry id reaches the service, and that nothing a visitor typed reaches a log.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import structlog

from app.services import waitlist_service

PUBLIC = "/api/waitlist"
EMAIL = "Secret.Person@Example.COM"
NAME = "Hidden Name"
INSTITUTION = "Obscure Institute"
FIELD = "Underwater Basketry"
HONEYPOT = "http://spam.invalid/buy"
ENTRY_ID = "entry-wiring-0001"


def _user(role: str) -> MagicMock:
    user = MagicMock()
    user.id = f"{role}-001"
    user.role = role
    user.is_active = True
    user.email_verified = True
    return user


@pytest.fixture
async def client_as(mock_session):
    """Factory: an HTTP client whose `get_current_user` resolves to a given role."""
    from app.api.deps import get_current_user
    from app.core.database import get_session
    from app.core.rate_limit import limiter
    from app.main import app

    async def override_session():
        yield mock_session

    app.dependency_overrides[get_session] = override_session
    limiter.reset()
    clients: list[httpx.AsyncClient] = []

    def make(role: str | None) -> httpx.AsyncClient:
        if role is not None:
            user = _user(role)

            async def override_user():
                return user

            app.dependency_overrides[get_current_user] = override_user
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        clients.append(client)
        return client

    yield make
    for client in clients:
        await client.aclose()
    app.dependency_overrides.clear()


# ── admin routes: the admin dependency is enforced ────────────────────────


@pytest.mark.parametrize(
    ("method", "path", "kwargs"),
    [
        ("GET", "/api/admin/waitlist", {}),
        ("POST", f"/api/admin/waitlist/{ENTRY_ID}/invite", {"json": {}}),
        ("DELETE", f"/api/admin/waitlist/{ENTRY_ID}", {}),
    ],
)
async def test_admin_routes_refuse_a_non_admin_and_never_reach_the_service(
    client_as, method, path, kwargs
):
    client = client_as("user")
    with (
        patch.object(waitlist_service, "list_entries", new=AsyncMock()) as listing,
        patch.object(waitlist_service, "invite_entry", new=AsyncMock()) as invite,
        patch.object(waitlist_service, "delete_entry", new=AsyncMock()) as delete,
    ):
        response = await client.request(method, path, **kwargs)
    assert response.status_code == 403, response.text
    listing.assert_not_awaited()  # load-bearing: the role check, not the mock, said no
    invite.assert_not_awaited()
    delete.assert_not_awaited()


async def test_delete_threads_the_entry_id_into_the_lookup(client_as):
    client = client_as("admin")
    with patch.object(waitlist_service, "delete_entry", new=AsyncMock(return_value=False)) as mock:
        response = await client.delete(f"/api/admin/waitlist/{ENTRY_ID}")
    assert response.status_code == 404
    assert response.json() == {"detail": "Waitlist entry not found"}
    assert mock.await_args.args[1] == ENTRY_ID  # load-bearing


async def test_invite_threads_the_entry_id_and_the_admin_into_the_lookup(client_as):
    client = client_as("admin")
    with patch.object(waitlist_service, "invite_entry", new=AsyncMock(return_value=None)) as mock:
        response = await client.post(f"/api/admin/waitlist/{ENTRY_ID}/invite", json={})
    assert response.status_code == 404
    assert response.json() == {"detail": "Waitlist entry not found"}
    assert mock.await_args.args[1] == ENTRY_ID  # load-bearing
    assert mock.await_args.kwargs["created_by"] == "admin-001"


async def test_list_passes_the_filter_and_page_and_serialises_accepted_at(client_as):
    client = client_as("admin")
    accepted = datetime(2026, 12, 6, tzinfo=UTC)
    entry = SimpleNamespace(
        id=ENTRY_ID,
        email="a@example.com",
        name=None,
        institution=None,
        field_of_study=None,
        status="invited",
        invite_id="inv-1",
        removal_requested_at=datetime(2026, 12, 7, tzinfo=UTC),
        invited_at=datetime(2026, 12, 5, tzinfo=UTC),
        invite=SimpleNamespace(accepted_at=accepted),
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
    )
    with patch.object(
        waitlist_service, "list_entries", new=AsyncMock(return_value=([entry], 7))
    ) as mock:
        response = await client.get(
            "/api/admin/waitlist",
            params={"status": "invited", "removal_requested": "true", "offset": 3, "limit": 2},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["total"], body["offset"], body["limit"]) == (7, 3, 2)
    assert body["entries"][0]["invite_accepted_at"].startswith("2026-12-06")
    assert body["entries"][0]["removal_requested_at"].startswith("2026-12-07")
    assert mock.await_args.kwargs == {
        "status": "invited",
        "removal_requested": True,
        "offset": 3,
        "limit": 2,
    }


async def test_invite_error_is_400_with_the_message(client_as):
    from app.core.exceptions import InviteError

    client = client_as("admin")
    with patch.object(
        waitlist_service, "invite_entry", new=AsyncMock(side_effect=InviteError("nope"))
    ):
        response = await client.post(f"/api/admin/waitlist/{ENTRY_ID}/invite", json={})
    assert response.status_code == 400
    assert response.json() == {"detail": "nope"}


# ── public route: no enumeration ──────────────────────────────────────────


async def test_new_duplicate_and_honeypot_are_byte_identical_through_the_real_service(
    async_client, mock_session
):
    """Drive the real service, varying only what the database says."""

    def database_says(inserted_id):
        result = MagicMock()
        result.scalar_one_or_none.return_value = inserted_id
        mock_session.execute.return_value = result

    answers = []
    for inserted_id, extra in (("new-id", {}), (None, {}), (None, {"website": HONEYPOT})):
        database_says(inserted_id)
        answers.append(await async_client.post(PUBLIC, json={"email": EMAIL, **extra}))

    first = answers[0]
    assert first.status_code == 202 and first.json() == {"status": "received"}
    skip = {"date", "x-request-id"}
    for other in answers[1:]:
        assert other.status_code == first.status_code
        assert other.content == first.content
        assert {k: v for k, v in other.headers.items() if k not in skip} == {
            k: v for k, v in first.headers.items() if k not in skip
        }


# ── public route: no PII in logs ──────────────────────────────────────────


@pytest.mark.parametrize("outcome_row", ["new-id", None])
async def test_no_submitted_value_reaches_any_log_event(async_client, mock_session, outcome_row):
    result = MagicMock()
    result.scalar_one_or_none.return_value = outcome_row
    mock_session.execute.return_value = result

    with structlog.testing.capture_logs() as logs:
        for extra in ({}, {"website": HONEYPOT}):
            response = await async_client.post(
                PUBLIC,
                json={
                    "email": EMAIL,
                    "name": NAME,
                    "institution": INSTITUTION,
                    "field_of_study": FIELD,
                    **extra,
                },
            )
            assert response.status_code == 202

    events = [e for e in logs if e["event"] == "waitlist_submission"]
    assert len(events) == 2
    assert {e["outcome"] for e in events} <= {"created", "duplicate", "honeypot"}
    for event in events:
        assert set(event) <= {"event", "outcome", "log_level"}, event
    blob = repr(logs).lower()
    for secret in (EMAIL, NAME, INSTITUTION, FIELD, HONEYPOT):
        assert secret.lower() not in blob, f"a log event carries {secret!r}"


async def test_admin_delete_logs_the_id_and_reason_only(client_as):
    client = client_as("admin")
    with structlog.testing.capture_logs() as logs:
        response = await client.delete(f"/api/admin/waitlist/{ENTRY_ID}")
    # the real service runs; mock_session.execute's MagicMock rowcount is truthy
    assert response.status_code == 204
    deleted = [e for e in logs if e["event"] == "waitlist_entry_deleted"]
    assert deleted and all(set(e) <= {"event", "entry_id", "reason", "log_level"} for e in deleted)
    assert all(e["reason"] == "admin" for e in deleted)


# ── public route: the limiter fails closed on an outage ───────────────────


async def test_store_outage_on_the_public_route_is_503_and_nothing_is_written(async_client):
    from slowapi import Limiter

    def store_down(self, request, endpoint_func, in_middleware=True):
        raise ConnectionError("store unreachable")

    with (
        patch.object(Limiter, "_check_request_limit", store_down),
        patch.object(waitlist_service, "submit", new=AsyncMock(return_value="created")) as submit,
    ):
        response = await async_client.post(PUBLIC, json={"email": EMAIL})
    assert response.status_code == 503, response.text
    assert response.headers["retry-after"] == "5"
    assert response.json() == {"detail": "Service temporarily unavailable. Please retry shortly."}
    submit.assert_not_awaited()  # load-bearing: failing open would have written the row


# -- removal requests (BETA-01b) ------------------------------------------------

REMOVAL = "/api/waitlist/removal-requests"


async def test_removal_outcomes_are_byte_identical_through_the_real_service(
    async_client, mock_session
):
    answers = []
    for rowcount, extra in ((1, {}), (0, {}), (0, {"website": HONEYPOT})):
        result = MagicMock()
        result.rowcount = rowcount
        mock_session.execute.return_value = result
        answers.append(await async_client.post(REMOVAL, json={"email": EMAIL, **extra}))
    first = answers[0]
    assert first.status_code == 202 and first.json() == {"status": "received"}
    skip = {"date", "x-request-id"}
    for other in answers[1:]:
        assert other.content == first.content
        assert {k: v for k, v in other.headers.items() if k not in skip} == {
            k: v for k, v in first.headers.items() if k not in skip
        }


async def test_removal_request_logs_the_outcome_only(async_client, mock_session):
    result = MagicMock()
    result.rowcount = 1
    mock_session.execute.return_value = result
    with structlog.testing.capture_logs() as logs:
        await async_client.post(REMOVAL, json={"email": EMAIL})
        await async_client.post(REMOVAL, json={"email": EMAIL, "website": HONEYPOT})
    events = [e for e in logs if e["event"] == "waitlist_removal_request"]
    assert len(events) == 2
    assert all(set(e) <= {"event", "outcome", "log_level"} for e in events)
    blob = repr(logs).lower()
    assert EMAIL.lower() not in blob and HONEYPOT.lower() not in blob


async def test_removal_store_outage_is_503_and_nothing_is_written(async_client):
    from slowapi import Limiter

    def store_down(self, request, endpoint_func, in_middleware=True):
        raise ConnectionError("store unreachable")

    with (
        patch.object(Limiter, "_check_request_limit", store_down),
        patch.object(
            waitlist_service, "request_removal", new=AsyncMock(return_value="flagged")
        ) as removal,
    ):
        response = await async_client.post(REMOVAL, json={"email": EMAIL})
    assert response.status_code == 503
    removal.assert_not_awaited()


@pytest.mark.parametrize(
    ("host", "key"),
    [
        ("2001:db8:abcd:12:1:2:3:4", "2001:db8:abcd:12::/64"),
        ("2001:db8:abcd:12::99", "2001:db8:abcd:12::/64"),
        ("::ffff:203.0.113.9", "203.0.113.9"),
        ("203.0.113.9", "203.0.113.9"),
        ("fe80::1%eth0", "fe80::/64"),
        ("testclient", "testclient"),
    ],
)
def test_client_key_buckets_ipv6_by_slash64(host, key):
    from app.core.rate_limit import waitlist_client_key

    request = SimpleNamespace(
        client=SimpleNamespace(host=host), headers={"x-forwarded-for": "1.2.3.4"}
    )
    assert waitlist_client_key(request) == key


async def test_global_ceiling_trips_below_the_per_client_limit(
    async_client, monkeypatch
):
    """Three submits are under 5/minute per client; only the global 2/hour can stop the third."""
    from app.config import settings
    from app.core.rate_limit import limiter

    monkeypatch.setattr(settings, "rate_limit_waitlist_global", "2/hour")
    limiter.reset()
    with patch.object(waitlist_service, "submit", new=AsyncMock(return_value="created")):
        statuses = [
            (await async_client.post(PUBLIC, json={"email": f"g{i}@example.com"})).status_code
            for i in range(3)
        ]
    assert statuses == [202, 202, 429]
