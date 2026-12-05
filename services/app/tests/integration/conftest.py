"""Integration test fixtures.

These tests run against a **real** Postgres (with pgvector) and a **real** Redis.
Both are addressed through environment variables that must already be exported
when the pytest process starts:

    DATABASE_URL        postgresql+asyncpg://<user>:<pass>@<host>:<port>/<db>
    DATABASE_URL_SYNC   postgresql://<user>:<pass>@<host>:<port>/<db>
    REDIS_URL           redis://<host>:<port>/0

`make test-integration` starts both services and exports all three for you.
CI does the same thing with service containers and a job-level `env:` block, so
local runs and CI take exactly the same code path.

File storage is handled for you and needs no environment of its own. `DATA_DIR`
defaults to `/app/data`, which on a developer machine can be a real, populated
upload directory — and this suite calls `purge_user_storage`, whose job is
deleting files. `services/app/conftest.py` therefore redirects `DATA_DIR` to a
throwaway directory before `app.config` is first imported, and refuses to run if
`settings.data_dir` is not disposable; `scripts/test-integration.sh` exports the
same thing so subprocesses agree (issue #100). Individual tests still take a
`tmp_path`-rooted storage fixture for per-test isolation.

Why the environment must be set *before* pytest starts
------------------------------------------------------
`app.config.settings` is a module-level singleton that reads the environment
once, at first import. `app.core.database.engine` and `app.core.redis.redis_client`
are built at *their* import time from that singleton. By the time any fixture
runs, both objects exist and are frozen against whatever the environment said
back then.

This conftest used to start testcontainers inside a session fixture and then
`importlib.reload()` `app.config` and `app.core.database` to make the app notice.
That never worked: reloading a module rebinds names *in that module*, not in the
dozen modules that already did `from app.core.database import async_session_factory`,
and the already-constructed engine keeps the URL it was created with. The app
stayed pointed at the compose default `db:5432`, a hostname that does not resolve
outside compose, so every test hung until it timed out (issue #56).

Rather than fight that, the fixtures now *verify* it: if the app's resolved
database URL does not match what the environment configured, the suite fails
immediately with an explanation instead of 35 opaque `TimeoutError`s.
"""

import os
from datetime import UTC, datetime
from unittest.mock import patch

import pytest
import pytest_asyncio

# ── Environment contract ─────────────────────────────────────────────

REQUIRED_ENV = ("DATABASE_URL", "DATABASE_URL_SYNC", "REDIS_URL")

_HOW_TO_RUN = """\
How to run the integration suite:

    make test-integration                 # starts Postgres + Redis, exports the
                                          # variables, runs pytest, cleans up

    # or point it at services you already have:
    DATABASE_URL=postgresql+asyncpg://user:pass@127.0.0.1:5432/testdb \\
    DATABASE_URL_SYNC=postgresql://user:pass@127.0.0.1:5432/testdb \\
    REDIS_URL=redis://127.0.0.1:6379/0 \\
    pytest tests/integration

The variables must be exported *before* pytest starts. Setting them from inside
a fixture is too late: app.config.settings, app.core.database.engine and
app.core.redis.redis_client are all built at import time (see this file's
module docstring, and issue #56)."""


def _redact(url: str) -> str:
    """Hide the password in a database URL before putting it in a message."""
    from sqlalchemy.engine import make_url

    try:
        return make_url(url).render_as_string(hide_password=True)
    except Exception:
        return url


@pytest.fixture(scope="session")
def _require_env() -> dict[str, str]:
    """Fail loudly, and early, when the suite has not been given its services."""
    missing = [name for name in REQUIRED_ENV if not os.environ.get(name)]
    if missing:
        raise RuntimeError(
            "Integration tests need a real Postgres and Redis, addressed by "
            "environment variables.\n\n"
            f"Missing: {', '.join(missing)}\n\n" + _HOW_TO_RUN
        )
    return {name: os.environ[name] for name in REQUIRED_ENV}


TEST_USER_ID = "00000000-0000-0000-0000-000000000099"


def _url_identity(url) -> tuple:
    """The parts of a URL that decide *which server and database* it reaches."""
    return (url.drivername, url.host, url.port, url.database, url.username)


@pytest.fixture(scope="session")
def _verify_app_wiring(_require_env):
    """Assert the app is actually wired to the database the fixtures prepared.

    This runs *before* migrations on purpose. `alembic/env.py` resolves the URL
    from `app.config.settings` itself, so a mis-wired app fails inside
    `command.upgrade()` — as a bare `TimeoutError` after a 60s hang against
    `db:5432`, with nothing to say the environment was the problem.
    """
    from sqlalchemy.engine import make_url

    from app.config import settings
    from app.core.database import engine

    expected = make_url(_require_env["DATABASE_URL"])
    actual = engine.url

    if _url_identity(expected) != _url_identity(actual):
        raise RuntimeError(
            "The application is not connected to the integration test database.\n\n"
            f"  DATABASE_URL says          : {expected.render_as_string(hide_password=True)}\n"
            f"  app.core.database.engine is: {actual.render_as_string(hide_password=True)}\n\n"
            "app.core.database builds its engine at import time from "
            "app.config.settings, which reads the environment once. If the engine "
            "above shows the compose default (host `db`), the environment was not "
            "set before pytest started — and `db` only resolves inside docker "
            "compose, so every test would hang until it timed out.\n\n" + _HOW_TO_RUN
        )

    # The Redis client is built at import time from the same settings object, so
    # it can drift the same way — and `redis:6379` hangs exactly like `db:5432`.
    if settings.redis_url != _require_env["REDIS_URL"]:
        raise RuntimeError(
            "The application is not connected to the integration test Redis.\n\n"
            f"  REDIS_URL says            : {_require_env['REDIS_URL']}\n"
            f"  app.config.settings says  : {settings.redis_url}\n\n" + _HOW_TO_RUN
        )


@pytest.fixture(scope="session")
def _run_migrations(_verify_app_wiring, _require_env):
    """Create the pgvector extension, run Alembic migrations, seed a test user."""
    import sqlalchemy

    sync_url = _require_env["DATABASE_URL_SYNC"]

    try:
        engine = sqlalchemy.create_engine(sync_url, connect_args={"connect_timeout": 10})
        with engine.connect() as conn:
            conn.execute(sqlalchemy.text("CREATE EXTENSION IF NOT EXISTS vector"))
            conn.commit()
        engine.dispose()
    except Exception as exc:
        raise RuntimeError(
            "Could not connect to the integration test database.\n\n"
            f"  DATABASE_URL_SYNC = {_redact(sync_url)}\n"
            f"  error             = {type(exc).__name__}: {exc}\n\n"
            "Is Postgres running and reachable at that address?\n\n" + _HOW_TO_RUN
        ) from exc

    from alembic import command
    from alembic.config import Config

    # No set_main_option here: alembic/env.py overwrites `sqlalchemy.url` with
    # `settings.database_url` when it is imported, and connects with its own
    # async engine. The migration target is therefore whatever the environment
    # said at import time — which _verify_app_wiring has already checked.
    alembic_cfg = Config(os.path.join(os.path.dirname(__file__), "..", "..", "alembic.ini"))

    # alembic/env.py drives its async engine with `asyncio.run()`, which on exit
    # unsets this thread's current event loop. Put back whatever was current, or
    # the next async test fails with "There is no current event loop" whenever a
    # loop-bound test ran before the first one that needed the database.
    import asyncio
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        try:
            current_loop = asyncio.get_event_loop_policy().get_event_loop()
        except RuntimeError:
            current_loop = None
    try:
        command.upgrade(alembic_cfg, "head")
    finally:
        if current_loop is not None and not current_loop.is_closed():
            asyncio.set_event_loop(current_loop)

    # Seed a test user for integration tests (multi-tenant FK requirement)
    engine2 = sqlalchemy.create_engine(sync_url)
    with engine2.connect() as conn:
        conn.execute(
            sqlalchemy.text(
                "INSERT INTO users (id, email, username, role, tier, is_active, email_verified, mfa_enabled, "
                "ai_processing_consent_at, ai_processing_consent_version) "
                "VALUES (:id, :email, :username, 'admin', 'free', true, false, false, now(), 1) "
                "ON CONFLICT (id) DO NOTHING"
            ),
            {
                "id": TEST_USER_ID,
                "email": "integration@test.local",
                "username": "integration_test",
            },
        )
        conn.commit()
    engine2.dispose()


@pytest.fixture(scope="session")
def test_user_id():
    """Return the ID of the seeded integration test user."""
    return TEST_USER_ID


# ── File storage ──────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _per_test_storage_root(tmp_path):
    """Give every integration test its own storage root, fixture or not.

    The root conftest guarantees the *suite* never resolves a real directory.
    This narrows that to one directory per test, which is what the tests going
    through the API need: `POST /api/uploads` and `artifact_service.ingest_file`
    call `get_storage()` themselves and take no storage argument, so before this
    they all wrote into one shared root and left their files there for the rest
    of the run (#100).

    `reset_storage()` on both sides is the part that is easy to forget: the
    backend is memoised in `app.core.storage._storage_instance`, so patching
    `data_dir` after it has been built does nothing at all.
    """
    from app.core.storage import reset_storage

    root = tmp_path / "storage"
    root.mkdir()
    with patch("app.config.settings.data_dir", str(root)):
        reset_storage()
        try:
            yield root
        finally:
            reset_storage()


@pytest.fixture
def storage(tmp_path):
    """A storage backend rooted in a throwaway directory, for one test.

    Pass it explicitly wherever the code under test accepts a backend —
    `account_service.delete_user_account(..., storage=storage)` and friends. An
    explicit argument beats the ambient default: the deletion tests are asserting
    on bytes, and it should be impossible to misread which files they mean.
    """
    from app.core.storage import LocalStorageBackend

    return LocalStorageBackend(str(tmp_path / "explicit-storage"))


# ── Function-scoped fixtures ──────────────────────────────────────────


@pytest_asyncio.fixture(loop_scope="session")
async def db_session(_run_migrations):
    """Provide an async session with SAVEPOINT isolation.

    Each test runs in a nested transaction that is rolled back after the test,
    keeping the database clean between tests.
    """
    from app.core.database import engine

    async with engine.connect() as conn:
        trans = await conn.begin()
        from sqlalchemy.ext.asyncio import AsyncSession

        session = AsyncSession(bind=conn, expire_on_commit=False)

        # Start a SAVEPOINT
        nested = await conn.begin_nested()

        yield session

        # Rollback SAVEPOINT and outer transaction
        await session.close()
        if nested.is_active:
            await nested.rollback()
        if trans.is_active:
            await trans.rollback()


@pytest_asyncio.fixture(loop_scope="session")
async def integration_client(db_session, test_user_id):
    """Async HTTP client wired to the real database via SAVEPOINT.

    Overrides get_session to return the test session and
    get_current_user_or_default to return the seeded test user.
    """
    import httpx

    from app.api.deps import get_current_user_or_default
    from app.core.database import get_session
    from app.main import app
    from app.models.user import User

    async def override_session():
        yield db_session

    # Build a User object matching the seeded row
    test_user = User(
        id=test_user_id,
        email="integration@test.local",
        username="integration_test",
        role="admin",
        tier="free",
        is_active=True,
        email_verified=False,
        mfa_enabled=False,
        ai_processing_consent_at=datetime.now(UTC),
        ai_processing_consent_version=1,
    )

    async def override_user(
        request=None,  # noqa: ARG001
        session=None,  # noqa: ARG001
    ):
        return test_user

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[get_current_user_or_default] = override_user
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        yield client
    app.dependency_overrides.clear()


# ── Real-auth clients and user factories ──────────────────────────────
#
# `integration_client` above short-circuits authentication with a fixed user.
# The fixtures below do the opposite: requests carry a real signed access-token
# cookie, so the whole `get_current_user` chain (JWT decode, user lookup,
# role/tier checks) runs, and a test can hold several users at once. That is
# what tenant-isolation tests need, and the only way to reach role-gated routes
# such as /api/admin/*, which depend on `get_current_user` directly.


@pytest_asyncio.fixture(loop_scope="session")
async def make_user(db_session):
    """Factory: insert a real user row (inside the test's SAVEPOINT) and return it."""
    from app.core.auth import hash_password
    from app.core.utils import generate_id
    from app.models.user import User

    hashes: dict[str, str] = {}  # Argon2 is deliberately slow; hash each distinct password once

    async def _make(
        *,
        email: str | None = None,
        username: str | None = None,
        password: str = "correct-horse-battery",
        role: str = "user",
        tier: str = "free",
        email_verified: bool = True,
        is_active: bool = True,
        consented: bool = True,
        mfa_enabled: bool = False,
        created_at: datetime | None = None,
    ) -> User:
        uid = generate_id()
        user = User(
            id=uid,
            email=email or f"u-{uid[-12:]}@example.com",
            username=username or f"user_{uid[-12:]}",
            hashed_password=hashes.setdefault(password, hash_password(password)),
            role=role,
            tier=tier,
            is_active=is_active,
            email_verified=email_verified,
            mfa_enabled=mfa_enabled,
            # AI-spending routes are 403 without consent (GL#38); pass
            # consented=False to exercise the gate.
            ai_processing_consent_at=datetime.now(UTC) if consented else None,
            ai_processing_consent_version=1 if consented else None,
        )
        if created_at is not None:
            user.created_at = created_at
        db_session.add(user)
        await db_session.flush()
        return user

    return _make


@pytest_asyncio.fixture(loop_scope="session")
async def client_factory(db_session):
    """Factory for HTTP clients on the real auth path.

    `client_factory(user)` returns a client holding that user's access-token
    cookie; `client_factory()` returns an anonymous one. Only `get_session` is
    overridden (to share the test SAVEPOINT); the auth dependencies are real.
    The per-IP rate limiter is reset so tests do not trip each other's limits.
    """
    import httpx

    from app.core.auth import ACCESS_TOKEN_COOKIE, create_access_token
    from app.core.database import get_session
    from app.core.rate_limit import limiter
    from app.main import app

    async def override_session():
        yield db_session

    app.dependency_overrides[get_session] = override_session
    limiter.reset()
    clients: list[httpx.AsyncClient] = []

    def _make(user=None) -> httpx.AsyncClient:
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        if user is not None:
            client.cookies.set(
                ACCESS_TOKEN_COOKIE, create_access_token(user.id, user.role, user.tier)
            )
        clients.append(client)
        return client

    yield _make
    for client in clients:
        await client.aclose()
    app.dependency_overrides.clear()
    limiter.reset()


# ── Embeddings ────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _fixed_embeddings():
    """Never load a real sentence-transformers model in the integration suite.

    The provider is bound by name into several modules at import time, so each
    binding is patched. Tests that need different behaviour patch on top of this.
    """
    from tests.integration._support import FixedEmbeddings

    provider = FixedEmbeddings()
    targets = (
        "app.agents.embeddings.get_embedding_provider",
        "app.api.qa.get_embedding_provider",
        "app.services.chat_service.get_embedding_provider",
        "app.pipeline.index.get_embedding_provider",
    )
    patches = [patch(t, return_value=provider) for t in targets]
    for p in patches:
        p.start()
    try:
        yield provider
    finally:
        for p in patches:
            p.stop()


# ── Shared two-tenant world ───────────────────────────────────────────


@pytest_asyncio.fixture(loop_scope="session")
async def two_tenants(make_user, db_session):
    """Two users who each own a 'NET101' course with distinct content."""
    from tests.integration._support import seed_course

    alice, bob = await make_user(), await make_user()
    a = await seed_course(db_session, alice.id, code="NET101", week=3)
    b = await seed_course(db_session, bob.id, code="NET101", week=3, flashcards=1, quizzes=1)
    # Make the content distinguishable by owner.
    a.summary.content_md = "# ALICE-ONLY summary of sockets"
    b.summary.content_md = "# BOB-ONLY summary of sockets"
    a.flashcards[0].front = "ALICE card"
    b.flashcards[0].front = "BOB card"
    await db_session.flush()
    return alice, bob, a, b


# ── Committed users (for code that opens its own sessions) ─────────────


@pytest_asyncio.fixture(loop_scope="session")
async def committed_user():
    """Factory for users that really exist in the database (committed).

    Celery tasks and scheduled jobs open their own sessions, so they cannot see
    rows living inside the `db_session` SAVEPOINT. Everything created here is
    deleted, with all data the user owns, when the test ends.
    """
    from app.core.database import async_session_factory
    from app.core.utils import generate_id
    from app.models.user import User
    from app.services import account_service

    created: list[str] = []

    async def _make(*, tier: str = "free", role: str = "user") -> User:
        uid = generate_id()
        async with async_session_factory() as session:
            user = User(
                id=uid,
                email=f"c-{uid[-12:]}@example.com",
                username=f"c_{uid[-12:]}",
                role=role,
                tier=tier,
                is_active=True,
                email_verified=True,
                mfa_enabled=False,
                ai_processing_consent_at=datetime.now(UTC),
                ai_processing_consent_version=1,
            )
            session.add(user)
            await session.commit()
        created.append(uid)
        return user

    yield _make

    for uid in created:
        async with async_session_factory() as session:
            # delete_user_account cannot yet cope with course documents/assessments
            # (see test_account_deletion_courseops.py); clear them first.
            from sqlalchemy import text

            for table in ("deadlines", "assessments", "course_documents"):
                await session.execute(
                    text(
                        f"DELETE FROM {table} WHERE course_id IN "
                        "(SELECT id FROM courses WHERE user_id = :u)"
                    ),
                    {"u": uid},
                )
            await session.commit()
            await account_service.delete_user_account(session, uid)
            await session.commit()


# ── Event-loop anchor ─────────────────────────────────────────────────


@pytest_asyncio.fixture(loop_scope="session", scope="session", autouse=True)
async def _session_loop_anchor():
    """Create the session-scoped event loop before the first test runs.

    Every async test here declares `loop_scope="session"`. pytest-asyncio only
    builds that loop when a session-scoped async fixture asks for it, which until
    now happened as a side effect of the first test that used `db_session`. A test
    with no such fixture that happened to run first (a pure-logic test, `-k`, a
    reordered run) ran fine, and then every later test failed with "There is no
    current event loop". Anchoring the loop here makes the suite independent of
    which test runs first.
    """
    yield
