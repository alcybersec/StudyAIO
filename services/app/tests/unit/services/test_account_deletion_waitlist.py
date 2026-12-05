"""Account deletion removes the waitlist entry of the deleted user, and only that one."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.dml import Delete

from app.services import account_service

USER_ID = "user-wl-unit-1"
EMAIL = "Leaving.User@Example.COM"
NORMALISED = "leaving.user@example.com"


def _session(email: str | None):
    """Session that records DELETEs; `scalar` answers the email lookup."""
    deletes: list[tuple[str, list[object]]] = []

    async def execute(stmt, *_a, **_k):
        if isinstance(stmt, Delete):
            compiled = stmt.compile(dialect=postgresql.dialect())
            deletes.append((stmt.table.name, list(compiled.params.values())))
        result = MagicMock()
        result.rowcount = 1
        return result

    session = AsyncMock()
    session.execute = AsyncMock(side_effect=execute)
    session.scalar = AsyncMock(return_value=email)
    return session, deletes


@pytest.fixture(autouse=True)
def _neutral_account_helpers(monkeypatch):
    monkeypatch.setattr(
        account_service, "collect_owned_ids", AsyncMock(return_value=MagicMock()), raising=True
    )
    monkeypatch.setattr(account_service, "purge_user_storage", AsyncMock(return_value=0))
    monkeypatch.setattr(account_service, "_unlink_stripe_events", AsyncMock(return_value=0))
    monkeypatch.setattr(account_service, "_ordered_tables", lambda: [])


async def test_deletes_only_the_entry_with_the_users_email_before_the_user_row():
    session, deletes = _session(EMAIL)

    counts = await account_service.delete_user_account(session, USER_ID, storage=MagicMock())

    assert [name for name, _ in deletes] == ["waitlist_entries", "users"]
    waitlist_params = deletes[0][1]
    assert waitlist_params == [NORMALISED], "must match the account's own address, normalised"
    assert counts["waitlist_entries"] == 1
    session.commit.assert_not_awaited()


async def test_looks_the_email_up_by_the_deleted_users_id():
    session, _deletes = _session(EMAIL)

    await account_service.delete_user_account(session, USER_ID, storage=MagicMock())

    lookup = session.scalar.await_args.args[0]
    compiled = lookup.compile(dialect=postgresql.dialect())
    assert "users.id" in str(compiled)
    assert USER_ID in compiled.params.values()  # load-bearing: the right account's address


async def test_a_user_without_an_email_row_deletes_no_waitlist_entry():
    session, deletes = _session(None)

    counts = await account_service.delete_user_account(session, USER_ID, storage=MagicMock())

    assert [name for name, _ in deletes] == ["users"]
    assert "waitlist_entries" not in counts
