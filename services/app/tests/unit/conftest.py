"""Unit-test fixtures.

`.claude/rules/tests.md` requires `tests/unit/` to be fast and free of external
dependencies. Several endpoints reach Redis on the side — the dashboard cache,
SSE event publishing, OAuth state — so without this file those "unit" tests
quietly need a live server.

The failure mode was not a clean error, either: `redis://redis:6379/0` is a
Docker Compose hostname, so outside Compose the client blocks on connect and the
test **hangs forever** instead of failing. CI hid it by providing Redis as a
service container.

`fake_redis` (autouse) swaps in an in-memory stand-in everywhere `Redis` is
imported, so the real cache/oauth/event code still executes — and is still
covered — without a socket.
"""

import fnmatch
import time

import pytest

# Modules that do `from redis.asyncio import Redis` and construct their own
# client. Each binds `Redis` into its own namespace, so each must be patched.
REDIS_IMPORTING_MODULES = (
    "app.core.cache",
    "app.core.oauth",
    "app.core.redis",
    "app.api.uploads",
    "app.services.event_service",
)


class FakeRedis:
    """Minimal in-memory stand-in for `redis.asyncio.Redis`.

    Implements only what the app actually calls: get/set/setex/incr/expire/ttl/delete/scan/ping,
    publish, pubsub and aclose. Anything else should raise loudly rather than
    silently pass, so a new Redis call site is noticed here rather than
    discovered as a hang on someone's laptop.
    """

    # Shared across instances: the app builds a new client per call, but a
    # value written by one must be readable by the next, like a real server.
    _store: dict[str, tuple[str, float | None]] = {}
    published: list[tuple[str, str]] = []

    def __init__(self, *args, **kwargs) -> None:
        self.closed = False

    @classmethod
    def from_url(cls, *args, **kwargs) -> "FakeRedis":
        return cls()

    @classmethod
    def reset(cls) -> None:
        cls._store = {}
        cls.published = []

    def _live(self, key: str) -> str | None:
        entry = self._store.get(key)
        if entry is None:
            return None
        value, expires_at = entry
        if expires_at is not None and time.monotonic() > expires_at:
            del self._store[key]
            return None
        return value

    async def ping(self) -> bool:
        return True

    async def get(self, key: str) -> str | None:
        return self._live(key)

    async def set(
        self, key: str, value: str, nx: bool = False, ex: int | None = None
    ) -> bool | None:
        if nx and self._live(key) is not None:
            return None
        self._store[key] = (value, None if ex is None else time.monotonic() + ex)
        return True

    async def incr(self, key: str) -> int:
        """Atomically increment (single-threaded here); keeps any existing TTL."""
        current = self._live(key)
        expires_at = self._store[key][1] if current is not None else None
        value = int(current or 0) + 1
        self._store[key] = (str(value), expires_at)
        return value

    async def expire(self, key: str, seconds: int) -> bool:
        if self._live(key) is None:
            return False
        self._store[key] = (self._store[key][0], time.monotonic() + seconds)
        return True

    async def ttl(self, key: str) -> int:
        """Seconds left; -2 if the key is missing, -1 if it has no expiry."""
        if self._live(key) is None:
            return -2
        expires_at = self._store[key][1]
        if expires_at is None:
            return -1
        return max(int(expires_at - time.monotonic() + 0.999), 0)

    async def setex(self, key: str, ttl: int, value: str) -> bool:
        self._store[key] = (value, time.monotonic() + ttl)
        return True

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if self._store.pop(key, None) is not None:
                removed += 1
        return removed

    async def scan(self, cursor: int = 0, match: str = "*", count: int = 100):
        keys = [k for k in list(self._store) if fnmatch.fnmatch(k, match)]
        return 0, keys

    async def publish(self, channel: str, message: str) -> int:
        self.published.append((channel, message))
        return 1

    def pubsub(self) -> "FakePubSub":
        return FakePubSub()

    async def aclose(self) -> None:
        self.closed = True

    async def close(self) -> None:
        self.closed = True


class FakePubSub:
    """Stand-in for a Redis pub/sub subscription that yields nothing."""

    async def subscribe(self, *channels: str) -> None:
        return None

    async def unsubscribe(self, *channels: str) -> None:
        return None

    async def get_message(self, *args, **kwargs) -> None:
        return None

    async def aclose(self) -> None:
        return None

    async def close(self) -> None:
        return None

    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


@pytest.fixture(autouse=True)
def fake_redis(monkeypatch):
    """Replace Redis with an in-memory fake in every module that imports it.

    Autouse: a unit test must never open a socket, and opting in per test is
    exactly the kind of thing that gets forgotten.
    """
    FakeRedis.reset()

    for module_path in REDIS_IMPORTING_MODULES:
        module = pytest.importorskip(module_path)
        if hasattr(module, "Redis"):
            monkeypatch.setattr(module, "Redis", FakeRedis)
        # app.core.redis builds a module-level client at import time.
        if hasattr(module, "redis_client"):
            monkeypatch.setattr(module, "redis_client", FakeRedis())

    yield FakeRedis

    FakeRedis.reset()


class NoDatabaseInUnitTests(RuntimeError):
    """Raised when a unit test tries to open a database connection."""


@pytest.fixture(autouse=True)
def no_real_database():
    """A unit test must never open a database socket (GL#6).

    Endpoints normally take their session from the `get_session` dependency,
    which a test overrides. Some code does not: `POST /api/uploads` awards XP
    through its own `async_session_factory()` session, and the SSE stream
    re-checks authorisation through another. Neither is reachable by overriding
    the dependency, so in the unit suite both dialled the compose hostname
    `db:5432` and waited out **asyncpg's 60-second default connect timeout** —
    once per test. `tests/unit/api/test_uploads.py` took minutes, and under
    `-n 4` the whole suite looked deadlocked.

    This hooks SQLAlchemy's `do_connect`, which fires at the one moment a socket
    would be opened, and raises instead. Everything else is the **real**
    `AsyncSession` behaving normally.

    That matters, because the first three attempts at this guard replaced the
    session with a hand-written stand-in and each time drew the line in the
    wrong place — refusing construction, then `commit`, then `flush`. None of
    those opens a connection: sessions are lazy, and committing or flushing one
    with nothing pending acquires nothing. Every revision broke a test that was
    not doing anything wrong, and two of them only failed under one xdist
    distribution, so a green feature branch was not evidence.

    Hooking the real boundary removes the guesswork: there is no list of
    permitted methods to maintain, and no second binding to patch in
    `app.api.uploads`, because the interception is at the engine rather than the
    factory.

    Sibling of `fake_redis` above, for the same reason and with the same autouse
    rationale: opting in per test is exactly what gets forgotten.
    """
    from sqlalchemy import event

    database = pytest.importorskip("app.core.database")
    engine = database.engine.sync_engine

    def _refuse(dialect, conn_rec, cargs, cparams):
        raise NoDatabaseInUnitTests(
            "A unit test tried to open a database connection. Unit tests must "
            "not open sockets — override the `get_session` dependency, or patch "
            "`async_session_factory` if the code under test deliberately opens "
            "its own session. See tests/unit/conftest.py::no_real_database "
            "(GL#6)."
        )

    event.listen(engine, "do_connect", _refuse)
    try:
        yield
    finally:
        event.remove(engine, "do_connect", _refuse)


@pytest.fixture(autouse=True)
def _reset_sse_exit_event():
    """Leave no loop-bound sse_starlette state behind (R-064b).

    ``sse_starlette.sse.AppStatus.should_exit_event`` is a class attribute that
    the first ``EventSourceResponse`` lazily binds to the running loop and never
    clears, so a later SSE test in the same process on a fresh loop fails with
    "bound to a different event loop". Clearing it before and after every test
    lets sse_starlette create a fresh event on whichever loop runs next.
    Mirrors ``tests/safety/conftest.py::_reset_sse_exit_event``.
    """
    try:
        from sse_starlette.sse import AppStatus
    except ImportError:  # pragma: no cover - sse_starlette is a hard dependency
        yield
        return

    AppStatus.should_exit_event = None
    yield
    AppStatus.should_exit_event = None


@pytest.fixture(autouse=True)
def _reset_structlog_state():
    """Un-cache module loggers so ``capture_logs`` always sees them (R-065).

    ``configure_logging`` sets ``cache_logger_on_first_use=True``. Any test that
    runs it (the safety tier does, and restores only the config) leaves every
    module-level ``structlog.get_logger()`` that logged meanwhile bound to the
    real processor chain, so a later ``capture_logs()`` captures nothing. A lazy
    proxy caches by storing ``bind`` on the instance; dropping that attribute
    makes it resolve the current config again.
    """
    import sys

    from structlog._config import BoundLoggerLazyProxy

    for module in list(sys.modules.values()):
        if not getattr(module, "__name__", "").startswith("app."):
            continue
        for value in list(vars(module).values()):
            if isinstance(value, BoundLoggerLazyProxy):
                value.__dict__.pop("bind", None)
    yield
