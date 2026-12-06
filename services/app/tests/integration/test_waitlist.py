"""Open-beta waitlist against real Postgres (`api.waitlist v1`, ADR 0008).

The waitlist's guarantees are all about what the database does when two requests
meet: `INSERT ... ON CONFLICT DO NOTHING` for the public form, `SELECT ... FOR
UPDATE` for the invite, and one transaction for account deletion. A mocked
session would assert that the code calls `execute` and prove none of that, so
every test here commits through independent sessions and connections, exactly as
two real requests would, and cleans up after itself.
"""

import asyncio
import os
import secrets
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.core.auth import ACCESS_TOKEN_COOKIE, create_access_token
from app.core.database import async_session_factory, engine
from app.core.rate_limit import limiter
from app.core.utils import generate_id
from app.main import app
from app.models.invite_code import InviteCode
from app.models.user import User
from app.models.waitlist_entry import WaitlistEntry
from app.services import account_service, invite_service, waitlist_service

pytestmark = pytest.mark.asyncio(loop_scope="session")

ACCEPTED = {"status": "received"}
APP_DIR = Path(__file__).resolve().parents[2]


def _tag() -> str:
    return secrets.token_hex(5)


@pytest.fixture(autouse=True)
def _no_submit_throttle(monkeypatch):
    """The per-IP limit has its own tests; here every request shares one address."""
    monkeypatch.setattr(settings, "rate_limit_waitlist", "1000/minute")
    monkeypatch.setattr(settings, "rate_limit_waitlist_removal", "1000/minute")
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture(loop_scope="session")
async def cleanup(_run_migrations):
    """Collect emails/user ids/invite ids a test created and remove them after."""
    emails: list[str] = []
    user_ids: list[str] = []
    yield {"emails": emails, "user_ids": user_ids}
    async with async_session_factory() as session:
        for uid in user_ids:
            await account_service.delete_user_account(session, uid)
        await session.execute(
            text("DELETE FROM waitlist_entries WHERE email = ANY(:e)"), {"e": emails}
        )
        await session.execute(text("DELETE FROM invite_codes WHERE email = ANY(:e)"), {"e": emails})
        await session.commit()


@pytest_asyncio.fixture(loop_scope="session")
async def public(_run_migrations):
    """An anonymous client on the real app with its own database sessions."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


async def _admin(cleanup) -> User:
    uid = generate_id()
    async with async_session_factory() as session:
        user = User(
            id=uid,
            email=f"wl-admin-{uid[-10:]}@example.com",
            username=f"wl_admin_{uid[-10:]}",
            role="admin",
            tier="pro",
            is_active=True,
            email_verified=True,
            mfa_enabled=True,
        )
        session.add(user)
        await session.commit()
    cleanup["user_ids"].append(uid)
    return user


def _admin_client(user: User) -> httpx.AsyncClient:
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    client.cookies.set(ACCESS_TOKEN_COOKIE, create_access_token(user.id, user.role, user.tier))
    return client


async def _rows(email: str) -> list[WaitlistEntry]:
    async with async_session_factory() as session:
        return list(
            (await session.execute(select(WaitlistEntry).where(WaitlistEntry.email == email)))
            .scalars()
            .all()
        )


async def _seed_entry(cleanup, **fields) -> WaitlistEntry:
    email = f"wl-{_tag()}@example.com"
    cleanup["emails"].append(email)
    async with async_session_factory() as session:
        entry = WaitlistEntry(email=email, status="waiting", **fields)
        session.add(entry)
        await session.commit()
        return entry


class TestPublicSubmit:
    async def test_concurrent_duplicates_write_one_row_and_get_identical_202s(
        self, public, cleanup
    ):
        email = f"wl-{_tag()}@example.com"
        cleanup["emails"].append(email)
        payload = {"email": email, "name": "Ada", "institution": "Uni", "field_of_study": "CS"}

        responses = await asyncio.gather(
            *(public.post("/api/waitlist", json=payload) for _ in range(10))
        )

        assert {r.status_code for r in responses} == {202}
        assert all(r.json() == ACCEPTED for r in responses)
        rows = await _rows(email)
        assert len(rows) == 1
        assert (rows[0].name, rows[0].institution, rows[0].field_of_study) == ("Ada", "Uni", "CS")
        assert rows[0].status == "waiting"

    async def test_concurrent_submits_with_different_fields_keep_one_whole_submission(
        self, public, cleanup
    ):
        """Whichever request wins, the row is that request's fields, never a blend."""
        email = f"wl-{_tag()}@example.com"
        cleanup["emails"].append(email)
        variants = [
            {
                "email": email,
                "name": f"Name{i}",
                "institution": f"Inst{i}",
                "field_of_study": f"Field{i}",
            }
            for i in range(8)
        ]

        responses = await asyncio.gather(*(public.post("/api/waitlist", json=v) for v in variants))

        assert [r.json() for r in responses] == [ACCEPTED] * 8
        (row,) = await _rows(email)
        winner = row.name.removeprefix("Name")
        assert row.institution == f"Inst{winner}"
        assert row.field_of_study == f"Field{winner}"

    async def test_duplicate_does_not_overwrite_the_first_submissions_fields(self, public, cleanup):
        email = f"wl-{_tag()}@example.com"
        cleanup["emails"].append(email)
        first = await public.post(
            "/api/waitlist", json={"email": email, "name": "First", "institution": "Alpha"}
        )
        (before,) = await _rows(email)

        # Same address, different case and padding, new values for every field.
        second = await public.post(
            "/api/waitlist",
            json={
                "email": f"  {email.upper()} ",
                "name": "Second",
                "institution": "Beta",
                "field_of_study": "Law",
            },
        )

        assert (first.status_code, second.status_code) == (202, 202)
        assert second.json() == first.json() == ACCEPTED
        (after,) = await _rows(email)
        assert (after.id, after.name, after.institution, after.field_of_study) == (
            before.id,
            "First",
            "Alpha",
            None,
        )
        assert after.updated_at == before.updated_at
        assert after.created_at == before.created_at

    async def test_honeypot_hit_answers_the_same_202_and_writes_nothing(self, public, cleanup):
        email = f"wl-{_tag()}@example.com"
        cleanup["emails"].append(email)

        bot = await public.post(
            "/api/waitlist", json={"email": email, "website": "http://spam.test"}
        )
        human = await public.post("/api/waitlist", json={"email": f"h-{email}"})
        cleanup["emails"].append(f"h-{email}")

        assert (bot.status_code, bot.json()) == (human.status_code, human.json()) == (202, ACCEPTED)
        assert await _rows(email) == []
        assert len(await _rows(f"h-{email}")) == 1

    async def test_invalid_email_is_422_and_writes_nothing(self, public):
        async with async_session_factory() as session:
            before = await session.scalar(select(func.count()).select_from(WaitlistEntry))
        response = await public.post("/api/waitlist", json={"email": "nope"})
        async with async_session_factory() as session:
            after = await session.scalar(select(func.count()).select_from(WaitlistEntry))
        assert response.status_code == 422
        assert after == before


class TestInvite:
    @pytest.fixture(autouse=True)
    def _mail(self, monkeypatch):
        send = AsyncMock(return_value=False)
        monkeypatch.setattr("app.api.admin.email_service.send_invite", send)
        self.send = send

    async def test_concurrent_invites_mint_exactly_one_invite(self, cleanup, monkeypatch):
        admin = await _admin(cleanup)
        entry = await _seed_entry(cleanup, name="Race")

        # Hold the winner inside the locked region long enough that, without
        # `FOR UPDATE`, the loser would read `waiting` too and mint a second invite.
        real = invite_service.create_email_invite

        async def slow(*args, **kwargs):
            await asyncio.sleep(0.4)
            return await real(*args, **kwargs)

        monkeypatch.setattr(invite_service, "create_email_invite", slow)

        async with _admin_client(admin) as a, _admin_client(admin) as b:
            first, second = await asyncio.gather(
                a.post(f"/api/admin/waitlist/{entry.id}/invite", json={}),
                b.post(f"/api/admin/waitlist/{entry.id}/invite", json={}),
            )

        assert sorted([first.status_code, second.status_code]) == [201, 409]
        loser = first if first.status_code == 409 else second
        winner = second if loser is first else first
        assert loser.json()["code"] == "waitlist_already_invited"
        assert loser.json()["invite_id"] == winner.json()["invite"]["id"]

        async with async_session_factory() as session:
            minted = (
                (await session.execute(select(InviteCode).where(InviteCode.email == entry.email)))
                .scalars()
                .all()
            )
        assert len(minted) == 1
        (row,) = await _rows(entry.email)
        assert (row.status, row.invite_id) == ("invited", minted[0].id)
        assert row.invited_at is not None
        assert self.send.await_count == 1  # the 409 sent nothing

    async def test_invite_survives_a_failed_email_and_marks_the_entry_invited(self, cleanup):
        admin = await _admin(cleanup)
        entry = await _seed_entry(cleanup)
        async with _admin_client(admin) as client:
            response = await client.post(f"/api/admin/waitlist/{entry.id}/invite", json={})

        assert response.status_code == 201
        body = response.json()
        assert body["email_sent"] is False
        assert body["entry"]["status"] == "invited"
        assert "/register?invite=" in body["invite_url"]
        (row,) = await _rows(entry.email)
        assert row.status == "invited"

    async def test_invite_of_unknown_entry_is_404(self, cleanup):
        admin = await _admin(cleanup)
        async with _admin_client(admin) as client:
            response = await client.post(f"/api/admin/waitlist/{generate_id()}/invite", json={})
        assert response.status_code == 404

    async def test_a_non_admin_cannot_invite(self, cleanup):
        entry = await _seed_entry(cleanup)
        uid = generate_id()
        async with async_session_factory() as session:
            session.add(
                User(
                    id=uid,
                    email=f"wl-user-{uid[-10:]}@example.com",
                    username=f"wl_user_{uid[-10:]}",
                    role="user",
                    tier="free",
                    is_active=True,
                    email_verified=True,
                    mfa_enabled=False,
                )
            )
            await session.commit()
        cleanup["user_ids"].append(uid)
        user = User(id=uid, role="user", tier="free")
        async with _admin_client(user) as client:
            response = await client.post(f"/api/admin/waitlist/{entry.id}/invite", json={})
        assert response.status_code == 403
        (row,) = await _rows(entry.email)
        assert row.status == "waiting"


class TestDelete:
    async def test_delete_removes_the_row_and_leaves_the_invite(self, cleanup, monkeypatch):
        monkeypatch.setattr(
            "app.api.admin.email_service.send_invite", AsyncMock(return_value=False)
        )
        admin = await _admin(cleanup)
        entry = await _seed_entry(cleanup)
        async with _admin_client(admin) as client:
            invited = await client.post(f"/api/admin/waitlist/{entry.id}/invite", json={})
            invite_id = invited.json()["invite"]["id"]

            deleted = await client.delete(f"/api/admin/waitlist/{entry.id}")
            again = await client.delete(f"/api/admin/waitlist/{entry.id}")

        assert (invited.status_code, deleted.status_code, again.status_code) == (201, 204, 404)
        assert await _rows(entry.email) == []
        async with async_session_factory() as session:
            invite = await session.get(InviteCode, invite_id)
        assert invite is not None
        assert invite.email == entry.email
        assert invite.revoked_at is None

    async def test_deleting_the_invite_leaves_the_entry_with_a_null_link(
        self, cleanup, monkeypatch
    ):
        monkeypatch.setattr(
            "app.api.admin.email_service.send_invite", AsyncMock(return_value=False)
        )
        admin = await _admin(cleanup)
        entry = await _seed_entry(cleanup)
        async with _admin_client(admin) as client:
            invite_id = (
                await client.post(f"/api/admin/waitlist/{entry.id}/invite", json={})
            ).json()["invite"]["id"]
        async with async_session_factory() as session:
            await session.execute(text("DELETE FROM invite_codes WHERE id = :i"), {"i": invite_id})
            await session.commit()
        (row,) = await _rows(entry.email)
        assert (row.status, row.invite_id) == ("invited", None)


class TestRemovalRequest:
    """`POST /api/waitlist/removal-requests` flags one row and always answers alike."""

    URL = "/api/waitlist/removal-requests"

    async def test_a_matching_entry_is_flagged_and_others_are_untouched(self, public, cleanup):
        target = await _seed_entry(cleanup)
        bystander = await _seed_entry(cleanup)

        response = await public.post(self.URL, json={"email": target.email})

        assert response.status_code == 202 and response.json() == ACCEPTED
        (flagged,) = await _rows(target.email)
        (other,) = await _rows(bystander.email)
        assert flagged.removal_requested_at is not None
        assert flagged.status == "waiting"
        assert other.removal_requested_at is None

    async def test_match_is_case_insensitive_on_the_address(self, public, cleanup):
        target = await _seed_entry(cleanup)

        response = await public.post(self.URL, json={"email": f"  {target.email.upper()} "})

        assert response.status_code == 202
        (row,) = await _rows(target.email)
        assert row.removal_requested_at is not None

    async def test_unknown_address_gets_the_identical_202_and_writes_nothing(self, public, cleanup):
        known = await _seed_entry(cleanup)
        ghost = f"wl-ghost-{_tag()}@example.com"
        cleanup["emails"].append(ghost)

        hit = await public.post(self.URL, json={"email": known.email})
        miss = await public.post(self.URL, json={"email": ghost})

        assert (miss.status_code, miss.json()) == (hit.status_code, hit.json()) == (202, ACCEPTED)
        assert miss.headers.get("content-type") == hit.headers.get("content-type")
        assert await _rows(ghost) == []

    async def test_a_repeat_keeps_the_first_requests_time(self, public, cleanup):
        target = await _seed_entry(cleanup)
        await public.post(self.URL, json={"email": target.email})
        (first,) = await _rows(target.email)

        again = await public.post(self.URL, json={"email": target.email})

        assert again.status_code == 202
        (second,) = await _rows(target.email)
        assert second.removal_requested_at == first.removal_requested_at

    async def test_honeypot_hit_answers_202_and_flags_nothing(self, public, cleanup):
        target = await _seed_entry(cleanup)

        response = await public.post(self.URL, json={"email": target.email, "website": "http://x"})

        assert response.status_code == 202 and response.json() == ACCEPTED
        (row,) = await _rows(target.email)
        assert row.removal_requested_at is None

    async def test_invalid_email_is_422(self, public):
        response = await public.post(self.URL, json={"email": "not-an-email"})
        assert response.status_code == 422


class TestAdminRemovalFilter:
    async def _listed(self, client, cleanup, flag):
        response = await client.get(
            "/api/admin/waitlist", params={"removal_requested": flag, "limit": 100}
        )
        assert response.status_code == 200
        mine = set(cleanup["emails"])
        return {e["email"]: e for e in response.json()["entries"] if e["email"] in mine}

    async def test_filter_true_false_and_absent_partition_the_rows(self, public, cleanup):
        flagged = await _seed_entry(cleanup)
        plain = await _seed_entry(cleanup)
        await public.post("/api/waitlist/removal-requests", json={"email": flagged.email})
        admin = await _admin(cleanup)

        async with _admin_client(admin) as client:
            only_flagged = await self._listed(client, cleanup, "true")
            only_plain = await self._listed(client, cleanup, "false")
            everything = (await client.get("/api/admin/waitlist", params={"limit": 100})).json()[
                "entries"
            ]

        assert set(only_flagged) == {flagged.email}
        assert only_flagged[flagged.email]["removal_requested_at"] is not None
        assert set(only_plain) == {plain.email}
        assert only_plain[plain.email]["removal_requested_at"] is None
        assert {flagged.email, plain.email} <= {e["email"] for e in everything}

    async def test_a_non_admin_cannot_use_the_filter(self, cleanup):
        user = User(id=generate_id(), role="user", tier="free")
        async with _admin_client(user) as client:
            response = await client.get("/api/admin/waitlist", params={"removal_requested": "true"})
        assert response.status_code in (401, 403)


class TestAccountDeletion:
    async def _user_with_entry(self, cleanup) -> tuple[str, str, str]:
        tag = _tag()
        uid, email = f"{tag}-user", f"wl-acct-{tag}@example.com"
        other = f"wl-other-{tag}@example.com"
        cleanup["emails"] += [email, other]
        async with async_session_factory() as session:
            session.add(
                User(id=uid, email=email, username=f"wl_{tag}", hashed_password="x", role="user")
            )
            await session.flush()
            session.add(WaitlistEntry(email=email, status="waiting"))
            session.add(WaitlistEntry(email=other, status="waiting"))
            await session.commit()
        cleanup["user_ids"].append(uid)
        return uid, email, other

    async def test_deletion_removes_only_the_matching_entry(self, cleanup, storage):
        uid, email, other = await self._user_with_entry(cleanup)

        async with async_session_factory() as session:
            counts = await account_service.delete_user_account(session, uid, storage=storage)
            await session.commit()

        assert counts["waitlist_entries"] == 1
        assert await _rows(email) == []
        assert len(await _rows(other)) == 1
        async with async_session_factory() as session:
            assert await session.get(User, uid) is None

    async def test_rollback_leaves_both_the_account_and_the_entry(self, cleanup, storage):
        uid, email, _ = await self._user_with_entry(cleanup)

        async with async_session_factory() as session:
            await account_service.delete_user_account(session, uid, storage=storage)
            # Inside the transaction the entry is already gone ...
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(WaitlistEntry)
                    .where(WaitlistEntry.email == email)
                )
                == 0
            )
            await session.rollback()

        # ... and the rollback restores it together with the user.
        assert len(await _rows(email)) == 1
        async with async_session_factory() as session:
            assert await session.get(User, uid) is not None

    async def test_entry_that_exists_only_in_other_case_is_still_matched(self, cleanup, storage):
        tag = _tag()
        uid, email = f"{tag}-user", f"wl-case-{tag}@example.com"
        cleanup["emails"].append(email)
        async with async_session_factory() as session:
            session.add(
                User(
                    id=uid,
                    email=email.upper(),
                    username=f"wl_{tag}",
                    hashed_password="x",
                    role="user",
                )
            )
            await session.flush()
            session.add(WaitlistEntry(email=email, status="waiting"))
            await session.commit()
        cleanup["user_ids"].append(uid)

        async with async_session_factory() as session:
            await account_service.delete_user_account(session, uid, storage=storage)
            await session.commit()

        assert await _rows(email) == []


class TestSchema:
    async def test_the_table_carries_its_constraints(self, _run_migrations):
        def _inspect(sync_conn):
            insp = inspect(sync_conn)
            return (
                insp.get_indexes("waitlist_entries"),
                insp.get_check_constraints("waitlist_entries"),
                insp.get_foreign_keys("waitlist_entries"),
                {c["name"] for c in insp.get_columns("waitlist_entries")},
            )

        async with engine.connect() as conn:
            indexes, checks, fks, columns = await conn.run_sync(_inspect)

        assert any(i["unique"] and i["column_names"] == ["email"] for i in indexes)
        assert any("status" in (c["sqltext"] or "") for c in checks)
        (fk,) = fks
        assert fk["referred_table"] == "invite_codes"
        assert fk["options"].get("ondelete", "").upper() == "SET NULL"
        # Pre-account data: no owner, no client address, no user agent.
        assert not columns & {"user_id", "ip", "ip_address", "user_agent"}

    async def test_database_refuses_a_bad_status_and_a_duplicate_email(self, cleanup):
        email = f"wl-{_tag()}@example.com"
        cleanup["emails"].append(email)
        async with async_session_factory() as session:
            session.add(WaitlistEntry(email=email, status="waiting"))
            await session.commit()

        async with async_session_factory() as session:
            session.add(WaitlistEntry(email=email, status="waiting"))
            with pytest.raises(IntegrityError):
                await session.commit()
        async with async_session_factory() as session:
            session.add(WaitlistEntry(email=f"x-{email}", status="bogus"))
            cleanup["emails"].append(f"x-{email}")
            with pytest.raises(IntegrityError):
                await session.commit()


def _alembic(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=APP_DIR,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=120,
    )


class TestMigration:
    REVISION = "e5a7c9b1d3f4"
    PARENT = "d4f6b8c0e2a3"

    async def test_waitlist_migration_goes_up_down_up(self, _run_migrations):
        db_name = engine.url.database or ""
        if not db_name.startswith("test"):
            pytest.skip("destructive down/up only against a throwaway test database")

        heads = await asyncio.to_thread(_alembic, "heads")
        if self.REVISION not in heads.stdout:
            pytest.skip(
                "the waitlist revision is no longer head; down/up would cross later revisions"
            )

        async def table_exists() -> bool:
            async with engine.connect() as conn:
                return bool(
                    await conn.scalar(
                        text("SELECT to_regclass('public.waitlist_entries') IS NOT NULL")
                    )
                )

        try:
            down = await asyncio.to_thread(_alembic, "downgrade", self.PARENT)
            assert down.returncode == 0, down.stderr[-2000:]
            assert not await table_exists()
        finally:
            up = await asyncio.to_thread(_alembic, "upgrade", "head")
        assert up.returncode == 0, up.stderr[-2000:]
        assert await table_exists()

        # Round trip again from the restored schema: still reversible.
        again = await asyncio.to_thread(_alembic, "downgrade", self.PARENT)
        assert again.returncode == 0, again.stderr[-2000:]
        final = await asyncio.to_thread(_alembic, "upgrade", "head")
        assert final.returncode == 0, final.stderr[-2000:]
        assert await table_exists()


async def test_service_submit_outcomes_are_created_then_duplicate_then_honeypot(cleanup):
    email = f"wl-{_tag()}@example.com"
    cleanup["emails"].append(email)
    async with async_session_factory() as session:
        outcomes = [
            await waitlist_service.submit(session, email=email),
            await waitlist_service.submit(session, email=email.upper()),
            await waitlist_service.submit(session, email=f"b-{email}", honeypot="x"),
        ]
        await session.commit()
    assert outcomes == ["created", "duplicate", "honeypot"]
    assert await _rows(f"b-{email}") == []
