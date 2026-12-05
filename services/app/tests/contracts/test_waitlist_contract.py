"""Contract test for `api.waitlist v1` and `models.waitlist-entries v1` (docs/CONTRACTS.md, BETA-01).

The open-beta waitlist (ADR 0008). Pins:

1. The ``api.waitlist v1`` ``python`` block against
   ``app/services/waitlist_service.py``: constants, the ``WaitlistInvite``
   dataclass and the three function signatures.
2. The route table against ``app.main.app``: exactly the three routes under the
   two prefixes; ``POST /api/waitlist`` resolves no caller; both admin routes
   are ``require_role("admin")``. Beta status is the existing public
   ``GET /api/auth/config`` (``registration_mode``, ``invite_required``), with
   no new status route.
3. The public route: one answer (``202``, ``{"status": "received"}``) for a new
   address, a duplicate and a honeypot hit (no enumeration); trim and
   lowercase; blank optionals become ``None``; lengths checked after the trim;
   unknown fields refused; the per-IP limit answers the app-wide ``429``.
4. The service: one ``INSERT … ON CONFLICT (email) DO NOTHING`` (first write
   wins, nothing updated); the honeypot writes nothing; no log call carries the
   submitted values; the invite locks the row, mints through
   ``invite_service.create_email_invite`` and refuses a second invite.
5. The admin routes: the list and invite response shapes, query bounds, the
   delete (``204``/``404``, any status, the linked invite untouched), the
   ``409`` body, ``404``, the commit-then-send order of the existing send route.
6. Fail-closed limiter prefix, the config default, the four metrics.
8. Account deletion deletes the entry carrying the user's normalised email
   through ``waitlist_service.delete_by_email(reason="account_deletion")``,
   before the ``users`` row and without committing (one transaction).
7. ``waitlist_entries``: columns, unique normalised email, status check,
   invite FK ``ON DELETE SET NULL``, no ``user_id``, classified as unowned.

Red by design until ``data`` lands the model and migration (BETA-02) and
``backend`` the service, routes, limiter prefix and setting (BETA-03). The
beta-status pins (section 2) are green today: they guard the reuse.
"""

import ast
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.routing import APIRoute
from prometheus_client import REGISTRY
from sqlalchemy import CheckConstraint, DateTime, String
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.dml import Insert, Update

from tests._routes import api_routes
from tests.contracts._weakspot_docs import (
    APP_ROOT,
    PACKAGE_ROOT,
    constants,
    contract_section,
    dataclass_decorator,
    dataclass_fields,
    python_block,
    signature,
    table_rows,
    top_level,
)

HEADING = "### api.waitlist v1"
MODEL_HEADING = "### models.waitlist-entries v1"
SERVICE_PATH = PACKAGE_ROOT / "services" / "waitlist_service.py"
VERSIONS_DIR = APP_ROOT / "alembic" / "versions"
FUNCTIONS = (
    "submit",
    "list_entries",
    "invite_entry",
    "delete_entry",
    "delete_by_email",
    "request_removal",
)
DATACLASSES = ("WaitlistInvite",)

PUBLIC_PATH = "/api/waitlist"
ADMIN_LIST_PATH = "/api/admin/waitlist"
ADMIN_INVITE_PATH = "/api/admin/waitlist/{entry_id}/invite"
ADMIN_ENTRY_PATH = "/api/admin/waitlist/{entry_id}"
EXPECTED_ROUTES = {
    ("POST", PUBLIC_PATH),
    ("GET", ADMIN_LIST_PATH),
    ("POST", ADMIN_INVITE_PATH),
    ("DELETE", ADMIN_ENTRY_PATH),
    ("POST", "/api/waitlist/removal-requests"),
}
REMOVAL_PATH = "/api/waitlist/removal-requests"

ACCEPTED = {"status": "received"}
#: Headers that differ on every response whatever the outcome; anything else must not.
PER_REQUEST_HEADERS = frozenset({"date", "x-request-id"})
RATE_LIMIT_DEFAULT = "5/minute;30/hour"
RATE_LIMIT_GLOBAL_DEFAULT = "200/hour;2000/day"
RATE_LIMIT_REMOVAL_DEFAULT = "3/minute;10/hour"
EMAIL = "Visitor.One@Example.COM"
EMAIL_NORMALISED = "visitor.one@example.com"
NAME = "Ada Visitor"
INSTITUTION = "University of Somewhere"
FIELD = "Computer Science"
ADMIN_ID = "00000000-0000-0000-0000-000000000001"  # tests/conftest.py default_test_user

ENTRY_FIELDS = {
    "id",
    "email",
    "name",
    "institution",
    "field_of_study",
    "status",
    "invite_id",
    "invited_at",
    "invite_accepted_at",
    "removal_requested_at",
    "created_at",
}


# --- fixtures -----------------------------------------------------------------


@pytest.fixture(scope="module")
def section() -> str:
    return contract_section(HEADING)


@pytest.fixture(scope="module")
def block(section) -> ast.Module:
    return python_block(section, HEADING)


@pytest.fixture(scope="module")
def service_tree() -> ast.Module:
    assert SERVICE_PATH.is_file(), f"{SERVICE_PATH.name} does not exist yet (`backend`, BETA-03)"
    return ast.parse(SERVICE_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def service():
    try:
        from app.services import waitlist_service
    except ImportError as exc:  # red until BETA-03
        pytest.fail(f"app.services.waitlist_service does not exist yet (`backend`): {exc}")
    return waitlist_service


@pytest.fixture(scope="module")
def app_routes() -> dict[tuple[str, str], APIRoute]:
    from app.main import app

    out: dict[tuple[str, str], APIRoute] = {}
    for route in api_routes(app):
        for method in route.methods:
            out[(method, route.path)] = route
    return out


@pytest.fixture
async def admin_client(async_client, default_test_user):
    """``async_client`` with ``get_current_user`` resolved to the admin test user."""
    from app.api.deps import get_current_user
    from app.main import app

    async def override_user():
        return default_test_user

    app.dependency_overrides[get_current_user] = override_user
    yield async_client  # async_client's teardown clears every override


def _sample(name: str, labels: dict[str, str] | None = None) -> float:
    return REGISTRY.get_sample_value(name, labels or {}) or 0.0


# --- 1. the block ---------------------------------------------------------------


def test_block_is_complete(block):
    defs = top_level(block)
    assert set(FUNCTIONS) | set(DATACLASSES) <= set(defs)
    consts = constants(block)
    assert consts["WAITLIST_ACCEPTED_BODY"] == ACCEPTED
    assert consts["WAITLIST_HONEYPOT_FIELD"] == "website"
    assert consts["WAITLIST_STATUSES"] == ("waiting", "invited")


def test_constants_match(block, service_tree):
    want, got = constants(block), constants(service_tree)
    diff = {k: (v, got.get(k)) for k, v in want.items() if got.get(k) != v}
    assert not diff, f"constants differ from {HEADING}: {diff}"


def test_dataclasses_match(block, service_tree):
    want, got = top_level(block), top_level(service_tree)
    for name in DATACLASSES:
        assert name in got, f"{name} missing from waitlist_service"
        assert dataclass_fields(got[name]) == dataclass_fields(want[name]), name
        assert dataclass_decorator(got[name]) == dataclass_decorator(want[name]), name


def test_function_signatures_match(block, service_tree):
    want, got = top_level(block), top_level(service_tree)
    diff = {
        n: (signature(want[n]), signature(got[n]) if n in got else None)
        for n in FUNCTIONS
        if n not in got or signature(want[n]) != signature(got[n])
    }
    assert not diff, f"signatures differ from {HEADING}: {diff}"


# --- 2. routes and beta status ------------------------------------------------------


def _dependency_calls(route) -> set[object]:
    calls: set[object] = set()
    stack = list(route.dependant.dependencies)
    while stack:
        dep = stack.pop()
        if dep.call is not None:
            calls.add(dep.call)
        stack.extend(dep.dependencies)
    return calls


def _allowed_roles(route) -> frozenset[str] | None:
    """Roles a ``require_role(...)`` on the route permits (read from its closure)."""
    roles: set[str] = set()
    found = False
    for call in _dependency_calls(route):
        if getattr(call, "__qualname__", "") != "require_role.<locals>._check_role":
            continue
        found = True
        cells = dict(
            zip(call.__code__.co_freevars, (c.cell_contents for c in call.__closure__), strict=True)
        )
        roles |= set(cells["allowed_roles"])
    return frozenset(roles) if found else None


def _identity_dependencies() -> frozenset[object]:
    from app.api.deps import get_current_user, get_current_user_or_default

    return frozenset({get_current_user, get_current_user_or_default})


def test_route_table_in_the_entry(section):
    rows = table_rows(section, "Method")
    assert {(r[0].strip("`"), r[1].strip("`")) for r in rows} == EXPECTED_ROUTES


def test_routes_exist_and_nothing_else_under_the_prefixes(app_routes):
    missing = sorted(EXPECTED_ROUTES - set(app_routes))
    assert not missing, f"routes in {HEADING} the app does not serve: {missing}"
    extra = sorted(
        k
        for k in app_routes
        if k[1].startswith((PUBLIC_PATH, ADMIN_LIST_PATH)) and k not in EXPECTED_ROUTES
    )
    assert not extra, f"unlisted routes under the waitlist prefixes: {extra}"


def test_submit_is_public(app_routes):
    route = app_routes.get(("POST", PUBLIC_PATH))
    assert route is not None, "POST /api/waitlist not served yet"
    assert not (_dependency_calls(route) & _identity_dependencies()), (
        "POST /api/waitlist must resolve no caller: it is reachable past the auth proxy"
    )


@pytest.mark.parametrize(
    "key", [("GET", ADMIN_LIST_PATH), ("POST", ADMIN_INVITE_PATH), ("DELETE", ADMIN_ENTRY_PATH)]
)
def test_admin_routes_are_admin_only(app_routes, key):
    route = app_routes.get(key)
    assert route is not None, f"{key} not served yet"
    assert _allowed_roles(route) == frozenset({"admin"}), f"{key}: not require_role('admin')"


def test_beta_status_reuses_the_public_auth_config(app_routes):
    """No new status route: ``GET /api/auth/config`` already says closed beta."""
    from app.api.auth_schemas import AuthConfigResponse

    route = app_routes.get(("GET", "/api/auth/config"))
    assert route is not None
    assert not (_dependency_calls(route) & _identity_dependencies()), "auth config is not public"
    fields = AuthConfigResponse.model_fields
    assert {"registration_mode", "invite_required"} <= set(fields)
    status_like = [
        k
        for k in app_routes
        if k[0] == "GET"
        and not k[1].startswith("/api/admin/")
        and ("beta" in k[1] or k[1].startswith(PUBLIC_PATH))
    ]
    assert not status_like, f"{HEADING} reuses /api/auth/config; unexpected route(s): {status_like}"


async def test_auth_config_answers_registration_mode_to_a_logged_out_client(async_client):
    response = await async_client.get("/api/auth/config")
    assert response.status_code == 200
    body = response.json()
    assert body["registration_mode"] in ("open", "invite", "closed")
    assert body["invite_required"] == (body["registration_mode"] == "invite")


# --- 3. the public route --------------------------------------------------------------


def _submit_mock(service, outcome: str = "created") -> AsyncMock:
    return AsyncMock(return_value=outcome)


async def _post(client, **fields):
    return await client.post(PUBLIC_PATH, json=fields)


async def test_one_answer_for_new_duplicate_and_honeypot(async_client, service):
    answers = []
    for outcome, extra in (("created", {}), ("duplicate", {}), ("honeypot", {"website": "x.test"})):
        with patch.object(service, "submit", new=_submit_mock(service, outcome)):
            response = await _post(async_client, email=EMAIL, name=NAME, **extra)
        answers.append(response)

    for response in answers:
        assert response.status_code == 202, response.text
        assert response.json() == ACCEPTED
    first = answers[0]
    for other in answers[1:]:
        assert other.content == first.content, "the body varies by outcome (enumeration)"
        varying = {
            h
            for h in set(first.headers) | set(other.headers)
            if h not in PER_REQUEST_HEADERS and first.headers.get(h) != other.headers.get(h)
        }
        assert not varying, f"headers vary by outcome (enumeration): {sorted(varying)}"


async def test_submit_is_handed_normalised_values(async_client, service):
    mock = _submit_mock(service)
    with patch.object(service, "submit", new=mock):
        response = await _post(
            async_client,
            email=f"  {EMAIL}  ",
            name=f"  {NAME} ",
            institution="   ",
            field_of_study=f"\t{FIELD}\n",
        )
    assert response.status_code == 202, response.text
    assert mock.await_args is not None, "submit was not called"
    kwargs = mock.await_args.kwargs
    assert kwargs.get("email") == EMAIL_NORMALISED
    assert kwargs.get("name") == NAME
    assert kwargs.get("institution") is None, "a blank optional must become None"
    assert kwargs.get("field_of_study") == FIELD
    assert kwargs.get("honeypot") is None


async def test_honeypot_value_reaches_the_service_and_answers_the_same(async_client, service):
    mock = _submit_mock(service, "honeypot")
    with patch.object(service, "submit", new=mock):
        response = await _post(async_client, email=EMAIL, website="https://spam.example")
    assert response.status_code == 202 and response.json() == ACCEPTED
    assert mock.await_args.kwargs.get("honeypot") == "https://spam.example"


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({}, id="email-missing"),
        pytest.param({"email": "not-an-email"}, id="email-malformed"),
        pytest.param({"email": "a@" + ("b" * 50 + ".") * 5 + "com"}, id="email-over-254"),
        pytest.param({"email": EMAIL, "name": "n" * 101}, id="name-101"),
        pytest.param({"email": EMAIL, "institution": "i" * 201}, id="institution-201"),
        pytest.param({"email": EMAIL, "field_of_study": "f" * 101}, id="field-101"),
        pytest.param({"email": EMAIL, "website": "w" * 201}, id="honeypot-201"),
        pytest.param({"email": EMAIL, "phone": "123"}, id="unknown-field"),
    ],
)
async def test_invalid_requests_are_422_and_never_reach_the_service(async_client, service, fields):
    mock = _submit_mock(service)
    with patch.object(service, "submit", new=mock):
        response = await async_client.post(PUBLIC_PATH, json=fields)
    assert response.status_code == 422, response.text
    assert isinstance(response.json().get("detail"), list)
    mock.assert_not_awaited()


async def test_lengths_are_checked_after_the_trim(async_client, service):
    mock = _submit_mock(service)
    with patch.object(service, "submit", new=mock):
        response = await _post(
            async_client,
            email=EMAIL,
            name=f"  {'n' * 100}  ",
            institution=f" {'i' * 200} ",
            field_of_study=f" {'f' * 100} ",
        )
    assert response.status_code == 202, response.text
    assert mock.await_args.kwargs.get("name") == "n" * 100


async def test_per_ip_limit_answers_the_app_wide_429(async_client, service):
    with patch.object(service, "submit", new=_submit_mock(service)):
        statuses = [
            (await _post(async_client, email=f"v{i}@example.com")).status_code for i in range(5)
        ]
        over = await _post(async_client, email="v5@example.com")
    assert statuses == [202] * 5, statuses
    assert over.status_code == 429, over.text
    assert over.json()["error"].startswith("Rate limit exceeded")


async def test_real_service_end_to_end_answers_the_constant(async_client, service, mock_session):
    response = await _post(async_client, email=EMAIL, name=NAME)
    assert response.status_code == 202, response.text
    assert response.json() == ACCEPTED


# --- 4. the service ----------------------------------------------------------------------


def _recording_session(returned_id: object = None, entry: object = None):
    """Session that records statements; the insert returns ``returned_id``."""
    statements: list[object] = []
    gets: list[tuple[tuple, dict]] = []

    def _result(stmt) -> MagicMock:
        statements.append(stmt)
        hit = returned_id if isinstance(stmt, Insert) else entry
        result = MagicMock()
        result.scalar_one_or_none.return_value = hit
        result.scalar.return_value = hit if hit is not None else 0
        result.scalar_one.return_value = hit if hit is not None else 0
        result.first.return_value = (hit,) if hit is not None else None
        result.one_or_none.return_value = (hit,) if hit is not None else None
        result.fetchone.return_value = (hit,) if hit is not None else None
        result.all.return_value = []
        result.rowcount = 1 if hit is not None else 0
        result.scalars.return_value.all.return_value = [entry] if entry is not None else []
        result.scalars.return_value.first.return_value = entry
        result.scalars.return_value.one_or_none.return_value = entry
        result.unique.return_value = result
        return result

    async def execute(stmt, *_a, **_k):
        return _result(stmt)

    async def scalar(stmt, *_a, **_k):
        return _result(stmt).scalar()

    async def get(*args, **kwargs):
        gets.append((args, kwargs))
        return entry

    session = AsyncMock()
    session.add = MagicMock()
    session.execute = AsyncMock(side_effect=execute)
    session.scalar = AsyncMock(side_effect=scalar)
    session.get = AsyncMock(side_effect=get)
    return session, statements, gets


def _sql(stmt) -> tuple[str, list[object]]:
    compiled = stmt.compile(dialect=postgresql.dialect())
    return " ".join(str(compiled).split()), list(compiled.params.values())


async def test_honeypot_writes_nothing(service):
    session, statements, gets = _recording_session()
    before = _sample("studyaio_waitlist_submissions_total", {"outcome": "honeypot"})
    outcome = await service.submit(session, email=EMAIL, honeypot="https://spam.example")
    assert outcome == "honeypot"
    assert not statements and not gets, "a honeypot hit touched the database"
    session.add.assert_not_called()
    session.commit.assert_not_awaited()
    after = _sample("studyaio_waitlist_submissions_total", {"outcome": "honeypot"})
    assert after == before + 1


@pytest.mark.parametrize(("returned", "outcome"), [("new-id", "created"), (None, "duplicate")])
async def test_submit_is_one_insert_on_conflict_do_nothing(service, returned, outcome):
    session, statements, _gets = _recording_session(returned_id=returned)
    counted = _sample("studyaio_waitlist_submissions_total", {"outcome": outcome})
    timed = _sample("studyaio_waitlist_submit_seconds_count")

    got = await service.submit(
        session, email=f" {EMAIL} ", name=NAME, institution=INSTITUTION, field_of_study=FIELD
    )

    assert got == outcome
    inserts = [s for s in statements if isinstance(s, Insert)]
    assert len(inserts) == 1, f"expected one INSERT, got {len(statements)} statement(s)"
    assert not [s for s in statements if isinstance(s, Update)], "a duplicate must update nothing"
    session.add.assert_not_called()
    sql, params = _sql(inserts[0])
    assert "INSERT INTO waitlist_entries" in sql, sql
    assert "ON CONFLICT (email) DO NOTHING" in sql, f"first write must win: {sql}"
    assert EMAIL_NORMALISED in params, "the stored email is not normalised"
    assert _sample("studyaio_waitlist_submissions_total", {"outcome": outcome}) == counted + 1
    assert _sample("studyaio_waitlist_submit_seconds_count") == timed + 1


async def test_submit_maps_blank_optionals_to_none(service):
    session, statements, _gets = _recording_session(returned_id="new-id")
    await service.submit(session, email=EMAIL, name="  ", institution="", field_of_study=None)
    _sql_text, params = _sql(next(s for s in statements if isinstance(s, Insert)))
    assert "" not in params and "  " not in params, params


_LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "msg"}
_PII_NAMES = {"email", "name", "institution", "field_of_study", "honeypot", "website", "body"}


def _log_calls_mentioning_pii(tree: ast.AST) -> list[str]:
    found = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _LOG_METHODS
            and isinstance(node.func.value, ast.Name)
            and "log" in node.func.value.id.lower()
        ):
            continue
        for sub in ast.walk(ast.Module(body=[ast.Expr(a) for a in node.args], type_ignores=[])):
            if isinstance(sub, ast.Name) and sub.id in _PII_NAMES:
                found.append(ast.unparse(node))
            if isinstance(sub, ast.Attribute) and sub.attr in _PII_NAMES:
                found.append(ast.unparse(node))
        for kw in node.keywords:
            names = {n.id for n in ast.walk(kw.value) if isinstance(n, ast.Name)}
            attrs = {n.attr for n in ast.walk(kw.value) if isinstance(n, ast.Attribute)}
            if kw.arg in _PII_NAMES or (names | attrs) & _PII_NAMES:
                found.append(ast.unparse(node))
    return found


def test_service_never_logs_submitted_values(service_tree):
    leaks = _log_calls_mentioning_pii(service_tree)
    assert not leaks, "log calls carrying submitted values:\n" + "\n".join(leaks)


def test_public_route_never_logs_submitted_values(app_routes):
    import inspect

    route = app_routes.get(("POST", PUBLIC_PATH))
    assert route is not None, "POST /api/waitlist not served yet"
    source = inspect.getsource(inspect.unwrap(route.endpoint))
    leaks = _log_calls_mentioning_pii(ast.parse(_dedent(source)))
    assert not leaks, "the route logs submitted values:\n" + "\n".join(leaks)


def _dedent(source: str) -> str:
    import textwrap

    return textwrap.dedent(source)


async def test_submit_logs_carry_no_submitted_value_at_runtime(service, monkeypatch):
    records: list[tuple[str, tuple, dict]] = []

    class _Recorder:
        def __getattr__(self, level):
            def _log(*args, **kwargs):
                records.append((level, args, kwargs))

            return _log

    if hasattr(service, "logger"):
        monkeypatch.setattr(service, "logger", _Recorder())
    session, _statements, _gets = _recording_session(returned_id="new-id")
    await service.submit(session, email=EMAIL, name=NAME, institution=INSTITUTION)
    text = repr(records).lower()
    for value in (EMAIL_NORMALISED, NAME.lower(), INSTITUTION.lower()):
        assert value not in text, f"a log record carries {value!r}"


def _entry(status: str = "waiting", invite_id: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        id="entry-0001",
        email=EMAIL_NORMALISED,
        name=NAME,
        institution=INSTITUTION,
        field_of_study=FIELD,
        status=status,
        invite_id=invite_id,
        invited_at=None,
        removal_requested_at=None,
        invite=None,
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
        updated_at=datetime(2026, 12, 1, tzinfo=UTC),
    )


def _invite(invite_id: str = "inv-0001") -> SimpleNamespace:
    now = datetime(2026, 12, 5, tzinfo=UTC)
    return SimpleNamespace(
        id=invite_id,
        code="BETA-ABCDEFGH",
        note=None,
        email=EMAIL_NORMALISED,
        sent_at=None,
        accepted_at=None,
        max_uses=1,
        used_count=0,
        uses_remaining=1,
        is_redeemable=lambda now=None: True,
        expires_at=None,
        revoked_at=None,
        created_at=now,
        is_email_invite=True,
    )


def _locked(statements, gets) -> bool:
    if any(kwargs.get("with_for_update") for _args, kwargs in gets):
        return True
    return any(getattr(s, "_for_update_arg", None) is not None for s in statements)


async def test_invite_entry_unknown_is_none(service):
    session, _statements, _gets = _recording_session(entry=None)
    with patch("app.services.invite_service.create_email_invite", new=AsyncMock()) as mint:
        got = await service.invite_entry(session, "missing", created_by=ADMIN_ID)
    assert got is None
    mint.assert_not_awaited()


async def test_invite_entry_locks_mints_through_the_invite_service_and_marks_invited(service):
    from app.services.invite_service import MintedInvite

    entry = _entry()
    session, statements, gets = _recording_session(entry=entry)
    minted = MintedInvite(invite=_invite(), raw_token="raw-token")
    with patch(
        "app.services.invite_service.create_email_invite", new=AsyncMock(return_value=minted)
    ) as mint:
        got = await service.invite_entry(
            session, entry.id, created_by=ADMIN_ID, expires_in_days=7, note="hello"
        )

    assert _locked(statements, gets), "the entry is not read FOR UPDATE"
    assert mint.await_count == 1, "the invite was not minted through create_email_invite"
    kwargs = mint.await_args.kwargs
    email = kwargs.get("email", mint.await_args.args[1] if len(mint.await_args.args) > 1 else None)
    assert email == EMAIL_NORMALISED
    assert kwargs.get("created_by") == ADMIN_ID
    assert kwargs.get("expires_in_days") == 7
    assert entry.status == "invited"
    assert entry.invite_id == "inv-0001"
    assert entry.invited_at is not None
    assert got.entry is entry and got.minted is minted


async def test_invite_entry_refuses_a_second_invite(service):
    from app.core import exceptions

    error = getattr(exceptions, "WaitlistAlreadyInvitedError", None)
    assert error is not None, "core.exceptions.WaitlistAlreadyInvitedError missing (`backend`)"
    assert issubclass(error, exceptions.StudyAIOError)
    entry = _entry(status="invited", invite_id="inv-0001")
    session, _statements, _gets = _recording_session(entry=entry)
    with patch("app.services.invite_service.create_email_invite", new=AsyncMock()) as mint:
        with pytest.raises(error) as info:
            await service.invite_entry(session, entry.id, created_by=ADMIN_ID)
    assert info.value.invite_id == "inv-0001"
    mint.assert_not_awaited()


async def test_list_entries_orders_oldest_first_and_filters(service):
    session, statements, _gets = _recording_session(entry=None)
    page, total = await service.list_entries(session, status="invited", offset=5, limit=10)
    assert list(page) == [] and isinstance(total, int)
    selects = [_sql(s) for s in statements]
    listing = [(sql, p) for sql, p in selects if "ORDER BY" in sql]
    assert listing, "no ordered SELECT issued"
    sql, params = listing[0]
    order = sql.split("ORDER BY", 1)[1]
    assert "waitlist_entries.created_at" in order and "DESC" not in order.split("LIMIT")[0], sql
    assert "waitlist_entries.id" in order, "ties must break on id"
    assert "invited" in params, "the status filter is not applied"
    assert 5 in params and 10 in params, "offset/limit not applied"


# --- 5. the admin routes ------------------------------------------------------------------


def _listable_entry() -> SimpleNamespace:
    entry = _entry(status="invited", invite_id="inv-0001")
    entry.invited_at = datetime(2026, 12, 5, tzinfo=UTC)
    entry.invite = _invite()
    entry.invite.accepted_at = datetime(2026, 12, 6, tzinfo=UTC)
    return entry


async def test_admin_list_shape_and_defaults(admin_client, service):
    mock = AsyncMock(return_value=([_listable_entry()], 1))
    with patch.object(service, "list_entries", new=mock):
        response = await admin_client.get(ADMIN_LIST_PATH)
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"entries", "total", "offset", "limit"}
    assert body["total"] == 1 and body["offset"] == 0 and body["limit"] == 50
    assert set(body["entries"][0]) == ENTRY_FIELDS
    assert body["entries"][0]["invite_accepted_at"] is not None
    kwargs = mock.await_args.kwargs
    assert kwargs.get("status") is None and kwargs.get("offset") == 0 and kwargs.get("limit") == 50
    assert kwargs.get("removal_requested") is None


async def test_admin_list_passes_filters(admin_client, service):
    mock = AsyncMock(return_value=([], 0))
    with patch.object(service, "list_entries", new=mock):
        response = await admin_client.get(
            ADMIN_LIST_PATH, params={"status": "invited", "offset": 5, "limit": 10}
        )
    assert response.status_code == 200, response.text
    kwargs = mock.await_args.kwargs
    assert (kwargs.get("status"), kwargs.get("offset"), kwargs.get("limit")) == ("invited", 5, 10)


@pytest.mark.parametrize(
    "params", [{"status": "bogus"}, {"limit": 0}, {"limit": 101}, {"offset": -1}]
)
async def test_admin_list_rejects_out_of_bounds_queries(admin_client, service, params):
    mock = AsyncMock(return_value=([], 0))
    with patch.object(service, "list_entries", new=mock):
        response = await admin_client.get(ADMIN_LIST_PATH, params=params)
    assert response.status_code == 422, response.text
    mock.assert_not_awaited()


def _invite_path(entry_id: str = "entry-0001") -> str:
    return ADMIN_INVITE_PATH.replace("{entry_id}", entry_id)


@pytest.mark.parametrize(("sent", "outcome"), [(True, "sent"), (False, "not_sent")])
async def test_admin_invite_commits_sends_and_answers_201(
    admin_client, service, mock_session, sent, outcome, default_test_user
):
    from app.config import settings
    from app.services.invite_service import MintedInvite

    entry = _entry(status="invited", invite_id="inv-0001")
    entry.invited_at = datetime(2026, 12, 5, tzinfo=UTC)
    minted = MintedInvite(invite=_invite(), raw_token="raw/token+1")
    entry.invite = minted.invite
    result = SimpleNamespace(entry=entry, minted=minted)

    order: list[str] = []
    mock_session.commit = AsyncMock(side_effect=lambda: order.append("commit"))

    async def _send(**_kwargs):
        order.append("send")
        if not sent:
            raise RuntimeError("smtp down")
        return True

    counted = _sample("studyaio_waitlist_invites_total", {"outcome": outcome})
    with (
        patch.object(service, "invite_entry", new=AsyncMock(return_value=result)) as invite,
        patch("app.services.email_service.send_invite", new=AsyncMock(side_effect=_send)),
        patch("app.services.invite_service.mark_invite_sent", new=AsyncMock()) as mark,
    ):
        response = await admin_client.post(
            _invite_path(), json={"expires_in_days": 7, "note": "welcome"}
        )

    assert response.status_code == 201, response.text
    body = response.json()
    assert set(body) == {"entry", "invite", "invite_url", "email_sent"}
    assert set(body["entry"]) == ENTRY_FIELDS
    assert body["entry"]["status"] == "invited"
    assert body["invite"]["id"] == "inv-0001"
    assert body["invite_url"].startswith(f"{settings.app_base_url.rstrip('/')}/register?invite=")
    assert body["invite_url"].endswith("raw%2Ftoken%2B1"), "token not quote_plus-encoded"
    assert body["email_sent"] is sent

    args, kwargs = invite.await_args.args, invite.await_args.kwargs
    entry_id = kwargs.get("entry_id", args[1] if len(args) > 1 else None)
    assert entry_id == "entry-0001"
    assert kwargs.get("created_by") == default_test_user.id  # load-bearing
    assert kwargs.get("expires_in_days") == 7 and kwargs.get("note") == "welcome"

    assert order[:2] == ["commit", "send"], f"must commit before sending: {order}"
    assert mark.await_count == (1 if sent else 0)
    assert _sample("studyaio_waitlist_invites_total", {"outcome": outcome}) == counted + 1


async def test_admin_invite_second_call_is_409(admin_client, service):
    from app.core import exceptions

    error = getattr(exceptions, "WaitlistAlreadyInvitedError", None)
    assert error is not None, "core.exceptions.WaitlistAlreadyInvitedError missing (`backend`)"
    counted = _sample("studyaio_waitlist_invites_total", {"outcome": "already_invited"})
    with (
        patch.object(service, "invite_entry", new=AsyncMock(side_effect=error("inv-0001"))),
        patch("app.services.email_service.send_invite", new=AsyncMock()) as send,
    ):
        response = await admin_client.post(_invite_path(), json={})
    assert response.status_code == 409, response.text
    assert response.json() == {
        "detail": "This waitlist entry has already been invited.",
        "code": "waitlist_already_invited",
        "invite_id": "inv-0001",
    }
    send.assert_not_awaited()
    assert _sample("studyaio_waitlist_invites_total", {"outcome": "already_invited"}) == counted + 1


async def test_admin_invite_unknown_entry_is_404(admin_client, service):
    with patch.object(service, "invite_entry", new=AsyncMock(return_value=None)):
        response = await admin_client.post(_invite_path("missing"), json={})
    assert response.status_code == 404, response.text
    assert response.json() == {"detail": "Waitlist entry not found"}


async def test_admin_invite_invite_error_is_400(admin_client, service):
    from app.core.exceptions import InviteError

    with patch.object(
        service,
        "invite_entry",
        new=AsyncMock(side_effect=InviteError("An email address is required")),
    ):
        response = await admin_client.post(_invite_path(), json={})
    assert response.status_code == 400, response.text


@pytest.mark.parametrize(
    "body",
    [{"expires_in_days": 0}, {"expires_in_days": 366}, {"note": "n" * 201}, {"email": "x@y.z"}],
)
async def test_admin_invite_rejects_bad_bodies(admin_client, service, body):
    mock = AsyncMock()
    with patch.object(service, "invite_entry", new=mock):
        response = await admin_client.post(_invite_path(), json=body)
    assert response.status_code == 422, response.text
    mock.assert_not_awaited()


# --- 6. limiter, config, metrics ---------------------------------------------------------


def _limiter_call(monkeypatch, path: str):
    from slowapi import Limiter

    from app.core.rate_limit import build_limiter

    def _store_down(self, request, endpoint_func, in_middleware=True):
        raise ConnectionError("store unreachable")

    monkeypatch.setattr(Limiter, "_check_request_limit", _store_down)
    limiter = build_limiter("memory://")

    class _Request(dict):
        state = type("State", (), {})()

    return lambda: limiter._check_request_limit(_Request(path=path), None)


def test_waitlist_limiter_fails_closed(monkeypatch):
    from app.core.exceptions import RateLimiterUnavailableError
    from app.core.rate_limit import FAIL_CLOSED_PREFIXES

    assert "/api/waitlist" in FAIL_CLOSED_PREFIXES
    before = _sample("studyaio_login_throttle_unavailable_total", {"action": "limit"})
    with pytest.raises(RateLimiterUnavailableError):
        _limiter_call(monkeypatch, PUBLIC_PATH)()
    assert _sample("studyaio_login_throttle_unavailable_total", {"action": "limit"}) == before + 1


def test_admin_waitlist_keeps_the_fail_open_default(monkeypatch):
    assert _limiter_call(monkeypatch, ADMIN_LIST_PATH)() is None


def test_rate_limit_setting_default():
    from app.config import Settings

    field = Settings.model_fields.get("rate_limit_waitlist")
    assert field is not None, "settings.rate_limit_waitlist missing (`backend`)"
    assert field.default == RATE_LIMIT_DEFAULT


def test_metrics_are_defined_as_contracted(service):
    from prometheus_client import Counter, Histogram

    by_name = {}
    for value in vars(service).values():
        if isinstance(value, (Counter, Histogram)):
            by_name[value._name] = value
    submissions = by_name.get("studyaio_waitlist_submissions")
    invites = by_name.get("studyaio_waitlist_invites")
    seconds = by_name.get("studyaio_waitlist_submit_seconds")
    assert submissions is not None and submissions._type == "counter"
    assert tuple(submissions._labelnames) == ("outcome",)
    assert invites is not None and invites._type == "counter"
    assert tuple(invites._labelnames) == ("outcome",)
    assert seconds is not None and seconds._type == "histogram"
    assert tuple(seconds._labelnames) == ()
    deletions = by_name.get("studyaio_waitlist_deletions")
    assert deletions is not None and deletions._type == "counter"
    assert tuple(deletions._labelnames) == ("reason",)
    removals = by_name.get("studyaio_waitlist_removal_requests")
    assert removals is not None and removals._type == "counter"
    assert tuple(removals._labelnames) == ("outcome",)


# --- 7. the table --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def table():
    import app.models  # noqa: F401
    from app.core.database import Base

    found = Base.metadata.tables.get("waitlist_entries")
    assert found is not None, "waitlist_entries not mapped yet (`data`, BETA-02)"
    return found


def test_model_heading_present():
    assert contract_section(MODEL_HEADING)


@pytest.mark.parametrize(
    ("column", "length", "nullable"),
    [
        ("id", 36, False),
        ("email", 255, False),
        ("name", 100, True),
        ("institution", 200, True),
        ("field_of_study", 100, True),
        ("status", 20, False),
        ("invite_id", 36, True),
    ],
)
def test_string_columns(table, column, length, nullable):
    col = table.c.get(column)
    assert col is not None, f"waitlist_entries.{column} missing"
    assert isinstance(col.type, String) and col.type.length == length, (column, col.type)
    assert col.nullable is nullable, column


@pytest.mark.parametrize(
    ("column", "nullable"), [("invited_at", True), ("created_at", False), ("updated_at", False)]
)
def test_timestamp_columns(table, column, nullable):
    col = table.c.get(column)
    assert col is not None, f"waitlist_entries.{column} missing"
    assert isinstance(col.type, DateTime) and col.type.timezone is True, column
    assert col.nullable is nullable, column


def test_columns_are_exactly_the_contracted_ones(table):
    assert set(table.c.keys()) == {
        "id",
        "email",
        "name",
        "institution",
        "field_of_study",
        "status",
        "invite_id",
        "invited_at",
        "removal_requested_at",
        "created_at",
        "updated_at",
    }, "no user_id, no client address, nothing beyond the entry"


def test_primary_key_and_defaults(table):
    assert [c.name for c in table.primary_key.columns] == ["id"]
    assert table.c.id.default is not None, "id has no generate_id default"
    status_default = table.c.status.server_default
    assert status_default is not None and "waiting" in str(status_default.arg)


def test_email_is_unique(table):
    unique = table.c.email.unique or any(
        idx.unique and [c.name for c in idx.columns] == ["email"] for idx in table.indexes
    )
    assert unique, "waitlist_entries.email must be unique"
    names = {idx.name for idx in table.indexes}
    assert "ix_waitlist_entries_email" in names, names


def test_indexes(table):
    by_name = {idx.name: [c.name for c in idx.columns] for idx in table.indexes}
    assert by_name.get("ix_waitlist_entries_invite_id") == ["invite_id"], by_name
    assert by_name.get("ix_waitlist_entries_status_created_at") == ["status", "created_at"], by_name


def test_status_check_constraint(table):
    checks = {c.name: str(c.sqltext) for c in table.constraints if isinstance(c, CheckConstraint)}
    text = checks.get("ck_waitlist_entries_status")
    assert text is not None, f"ck_waitlist_entries_status missing: {checks}"
    assert "'waiting'" in text and "'invited'" in text, text


def test_invite_fk_sets_null(table):
    fks = list(table.c.invite_id.foreign_keys)
    assert len(fks) == 1
    assert fks[0].target_fullname == "invite_codes.id"
    assert (fks[0].ondelete or "").upper() == "SET NULL"


def test_table_is_classified_unowned():
    from app.services.account_service import GLOBAL_TABLES
    from tests.safety._tenant import UNOWNED_TABLES, user_owned_tables

    assert "waitlist_entries" in GLOBAL_TABLES, "account_service.GLOBAL_TABLES (`backend`)"
    assert "waitlist_entries" in UNOWNED_TABLES, "tests/safety/_tenant.py (`safety`)"
    assert "waitlist_entries" not in user_owned_tables()


def test_a_revision_creates_and_drops_the_table():
    texts = [p.read_text(encoding="utf-8") for p in Path(VERSIONS_DIR).glob("*.py")]
    hits = [t for t in texts if "waitlist_entries" in t]
    assert hits, "no Alembic revision mentions waitlist_entries (`data`, BETA-02)"
    assert any("create_table" in t and "drop_table" in t for t in hits)


# --- 5b. deleting an entry ----------------------------------------------------------------


def _entry_path(entry_id: str = "entry-0001") -> str:
    return ADMIN_ENTRY_PATH.replace("{entry_id}", entry_id)


async def test_admin_delete_is_204_and_commits(admin_client, service, mock_session):
    with patch.object(service, "delete_entry", new=AsyncMock(return_value=True)) as delete:
        response = await admin_client.delete(_entry_path())
    assert response.status_code == 204, response.text
    assert response.content == b""
    args, kwargs = delete.await_args.args, delete.await_args.kwargs
    entry_id = kwargs.get("entry_id", args[1] if len(args) > 1 else None)
    assert entry_id == "entry-0001"
    mock_session.commit.assert_awaited()


async def test_admin_delete_unknown_is_404(admin_client, service):
    with patch.object(service, "delete_entry", new=AsyncMock(return_value=False)):
        response = await admin_client.delete(_entry_path("missing"))
    assert response.status_code == 404, response.text
    assert response.json() == {"detail": "Waitlist entry not found"}


class _Rowcount:
    def __init__(self, n: int) -> None:
        self.rowcount = n


def _delete_session(rowcount: int):
    statements: list[object] = []

    async def execute(stmt, *_a, **_k):
        statements.append(stmt)
        return _Rowcount(rowcount)

    session = AsyncMock()
    session.execute = AsyncMock(side_effect=execute)
    return session, statements


def _only_waitlist_deletes(statements) -> list[object]:
    from sqlalchemy.sql.dml import Delete

    deletes = [s for s in statements if isinstance(s, Delete)]
    assert len(deletes) == 1, f"expected one DELETE, got {len(deletes)} of {len(statements)}"
    assert deletes[0].table.name == "waitlist_entries", deletes[0].table
    touched = [s for s in statements if "invite_codes" in _sql(s)[0]]
    assert not touched, "deleting an entry must leave the linked invite alone"
    return deletes


@pytest.mark.parametrize(("rowcount", "deleted"), [(1, True), (0, False)])
async def test_delete_entry_is_one_delete_by_id_in_any_status(service, rowcount, deleted):
    session, statements = _delete_session(rowcount)
    before = _sample("studyaio_waitlist_deletions_total", {"reason": "admin"})
    got = await service.delete_entry(session, "entry-0001")
    assert got is deleted
    (delete,) = _only_waitlist_deletes(statements)
    sql, params = _sql(delete)
    assert "waitlist_entries.id" in sql and "entry-0001" in params, sql
    assert "status" not in sql, "an invited entry must be deletable too (erasure)"
    session.commit.assert_not_awaited()
    after = _sample("studyaio_waitlist_deletions_total", {"reason": "admin"})
    assert after == before + rowcount


@pytest.mark.parametrize("rowcount", [1, 0])
async def test_delete_by_email_normalises_and_counts(service, rowcount):
    session, statements = _delete_session(rowcount)
    label = {"reason": "account_deletion"}
    before = _sample("studyaio_waitlist_deletions_total", label)
    got = await service.delete_by_email(session, f"  {EMAIL} ", reason="account_deletion")
    assert got == rowcount
    (delete,) = _only_waitlist_deletes(statements)
    sql, params = _sql(delete)
    assert "waitlist_entries.email" in sql and EMAIL_NORMALISED in params, sql
    session.commit.assert_not_awaited()
    assert _sample("studyaio_waitlist_deletions_total", label) == before + rowcount


# --- 8. account deletion ------------------------------------------------------------------

DELETED_USER_ID = "user-wl-0001"


async def test_account_deletion_deletes_the_waitlist_entry_in_the_same_transaction(
    service, monkeypatch
):
    from sqlalchemy.sql.dml import Delete

    from app.services import account_service

    order: list[str] = []
    user = SimpleNamespace(id=DELETED_USER_ID, email=EMAIL)

    class _Result:
        rowcount = 1

        def scalar_one_or_none(self):
            return EMAIL

        def scalar(self):
            return EMAIL

        def scalar_one(self):
            return EMAIL

        def first(self):
            return (EMAIL,)

        def one_or_none(self):
            return (EMAIL,)

        def scalars(self):
            return SimpleNamespace(first=lambda: user, one_or_none=lambda: user, all=lambda: [user])

    async def execute(stmt, *_a, **_k):
        if isinstance(stmt, Delete) and stmt.table.name == "users":
            order.append("delete users")
        return _Result()

    async def get(*_a, **_k):
        return user

    session = AsyncMock()
    session.execute = AsyncMock(side_effect=execute)
    session.get = AsyncMock(side_effect=get)
    session.scalar = AsyncMock(return_value=EMAIL)

    async def _delete_by_email(sess, email, *, reason):
        order.append("delete waitlist")
        return 1

    monkeypatch.setattr(
        account_service, "collect_owned_ids", AsyncMock(return_value=MagicMock()), raising=True
    )
    monkeypatch.setattr(account_service, "purge_user_storage", AsyncMock(return_value=0))
    monkeypatch.setattr(account_service, "_unlink_stripe_events", AsyncMock(return_value=0))
    monkeypatch.setattr(account_service, "_ordered_tables", lambda: [])
    with patch.object(service, "delete_by_email", new=AsyncMock(side_effect=_delete_by_email)) as d:
        await account_service.delete_user_account(session, DELETED_USER_ID, storage=MagicMock())

    assert d.await_count == 1, "account deletion did not delete the waitlist entry"
    args, kwargs = d.await_args.args, d.await_args.kwargs
    assert args[0] is session, "must run in the account deletion's own session/transaction"
    email = kwargs.get("email", args[1] if len(args) > 1 else None)
    assert email is not None and email.strip().lower() == EMAIL_NORMALISED
    assert kwargs.get("reason") == "account_deletion"
    assert order.index("delete waitlist") < order.index("delete users"), order
    session.commit.assert_not_awaited()


def test_waitlist_entries_stays_out_of_the_generic_account_loop():
    from app.services.account_service import GLOBAL_TABLES

    assert "waitlist_entries" in GLOBAL_TABLES, "the explicit delete_by_email is the only path"


def test_waitlist_entry_is_not_floor4_content():
    from tests.safety.test_floor4_user_data_never_lost import CONTENT_MODELS

    assert "WaitlistEntry" not in CONTENT_MODELS


# --- 9. removal requests (BETA-01b) --------------------------------------------------------


def test_removal_route_is_public(app_routes):
    route = app_routes.get(("POST", REMOVAL_PATH))
    assert route is not None, f"POST {REMOVAL_PATH} not served yet"
    assert not (_dependency_calls(route) & _identity_dependencies()), (
        f"POST {REMOVAL_PATH} must resolve no caller: it is reachable past the auth proxy"
    )


async def test_removal_request_answers_one_constant(async_client, service):
    answers = []
    for outcome, extra in (
        ("flagged", {}),
        ("no_change", {}),
        ("honeypot", {"website": "x.example"}),
    ):
        with patch.object(service, "request_removal", new=AsyncMock(return_value=outcome)):
            answers.append(await async_client.post(REMOVAL_PATH, json={"email": EMAIL, **extra}))
    for response in answers:
        assert response.status_code == 202, response.text
        assert response.json() == ACCEPTED
    first = answers[0]
    for other in answers[1:]:
        assert other.content == first.content, "the body varies by outcome (enumeration)"
        varying = {
            h
            for h in set(first.headers) | set(other.headers)
            if h not in PER_REQUEST_HEADERS and first.headers.get(h) != other.headers.get(h)
        }
        assert not varying, f"headers vary by outcome (enumeration): {sorted(varying)}"


async def test_removal_request_is_handed_normalised_values(async_client, service):
    mock = AsyncMock(return_value="no_change")
    with patch.object(service, "request_removal", new=mock):
        response = await async_client.post(
            REMOVAL_PATH, json={"email": f"  {EMAIL} ", "website": "  "}
        )
    assert response.status_code == 202, response.text
    kwargs = mock.await_args.kwargs
    assert kwargs.get("email") == EMAIL_NORMALISED
    assert kwargs.get("honeypot") is None


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({}, id="email-missing"),
        pytest.param({"email": "not-an-email"}, id="email-malformed"),
        pytest.param({"email": "a@" + ("b" * 50 + ".") * 5 + "com"}, id="email-over-254"),
        pytest.param({"email": EMAIL, "website": "w" * 201}, id="honeypot-201"),
        pytest.param({"email": EMAIL, "name": NAME}, id="unknown-field"),
    ],
)
async def test_removal_request_invalid_is_422(async_client, service, body):
    mock = AsyncMock()
    with patch.object(service, "request_removal", new=mock):
        response = await async_client.post(REMOVAL_PATH, json=body)
    assert response.status_code == 422, response.text
    mock.assert_not_awaited()


async def test_removal_request_per_network_limit(async_client, service):
    with patch.object(service, "request_removal", new=AsyncMock(return_value="no_change")):
        statuses = [
            (await async_client.post(REMOVAL_PATH, json={"email": f"r{i}@example.com"})).status_code
            for i in range(3)
        ]
        over = await async_client.post(REMOVAL_PATH, json={"email": "r3@example.com"})
    assert statuses == [202] * 3, statuses
    assert over.status_code == 429, over.text


def _update_session(rowcount: int):
    statements: list[object] = []

    async def execute(stmt, *_a, **_k):
        statements.append(stmt)
        result = MagicMock()
        result.rowcount = rowcount
        return result

    session = AsyncMock()
    session.add = MagicMock()
    session.execute = AsyncMock(side_effect=execute)
    return session, statements


@pytest.mark.parametrize(("rowcount", "outcome"), [(1, "flagged"), (0, "no_change")])
async def test_request_removal_is_one_flag_only_update(service, rowcount, outcome):
    from sqlalchemy.sql.dml import Delete

    session, statements = _update_session(rowcount)
    label = {"outcome": outcome}
    before = _sample("studyaio_waitlist_removal_requests_total", label)
    got = await service.request_removal(session, email=f" {EMAIL} ")
    assert got == outcome
    assert len(statements) == 1, f"expected one statement, got {len(statements)}"
    (stmt,) = statements
    assert isinstance(stmt, Update), "a removal request flags; it never inserts or deletes"
    assert not isinstance(stmt, (Insert, Delete))
    assert stmt.table.name == "waitlist_entries"
    sql, params = _sql(stmt)
    assert "removal_requested_at" in sql.split("WHERE", 1)[0], sql
    where = sql.split("WHERE", 1)[1]
    assert "waitlist_entries.email" in where and EMAIL_NORMALISED in params, sql
    assert "removal_requested_at IS NULL" in where, "the first request's time must be kept"
    assert "status" not in sql.split("WHERE", 1)[0], "a flag must not change the status"
    session.add.assert_not_called()
    session.commit.assert_not_awaited()
    assert _sample("studyaio_waitlist_removal_requests_total", label) == before + 1


async def test_request_removal_honeypot_touches_nothing(service):
    session, statements = _update_session(1)
    before = _sample("studyaio_waitlist_removal_requests_total", {"outcome": "honeypot"})
    got = await service.request_removal(session, email=EMAIL, honeypot="https://spam.example")
    assert got == "honeypot"
    assert not statements
    assert (
        _sample("studyaio_waitlist_removal_requests_total", {"outcome": "honeypot"}) == before + 1
    )


async def test_admin_list_filters_on_removal_requested(admin_client, service):
    mock = AsyncMock(return_value=([], 0))
    with patch.object(service, "list_entries", new=mock):
        response = await admin_client.get(ADMIN_LIST_PATH, params={"removal_requested": "true"})
    assert response.status_code == 200, response.text
    assert mock.await_args.kwargs.get("removal_requested") is True


async def test_list_entries_removal_filter_in_sql(service):
    session, statements, _gets = _recording_session(entry=None)
    await service.list_entries(session, removal_requested=True)
    sqls = [_sql(s)[0] for s in statements]
    assert sqls and all("removal_requested_at IS NOT NULL" in q for q in sqls), sqls
    session, statements, _gets = _recording_session(entry=None)
    await service.list_entries(session, removal_requested=False)
    sqls = [_sql(s)[0] for s in statements]
    assert sqls and all("removal_requested_at IS NULL" in q for q in sqls), sqls


def test_removal_requested_at_column(table):
    col = table.c.get("removal_requested_at")
    assert col is not None, "waitlist_entries.removal_requested_at missing (`data`)"
    assert isinstance(col.type, DateTime) and col.type.timezone is True
    assert col.nullable is True
    by_name = {idx.name: [c.name for c in idx.columns] for idx in table.indexes}
    assert by_name.get("ix_waitlist_entries_removal_requested_at") == ["removal_requested_at"]


def test_revision_adds_removal_requested_at_in_place():
    revision = Path(VERSIONS_DIR) / "e5a7c9b1d3f4_add_waitlist_entries.py"
    assert revision.is_file(), "revision e5a7c9b1d3f4 is the one to amend (not on main yet)"
    text = revision.read_text(encoding="utf-8")
    assert "removal_requested_at" in text
    assert "ix_waitlist_entries_removal_requested_at" in text


# --- 10. spam brakes (BETA-01b) -----------------------------------------------------------


class _Req(dict):
    """The minimum of a Starlette request ``get_remote_address`` reads."""

    def __init__(self, host: str | None, headers: dict[str, str] | None = None) -> None:
        super().__init__(type="http", path=PUBLIC_PATH, headers=[])
        self.client = SimpleNamespace(host=host) if host is not None else None
        self.headers = headers or {}


@pytest.fixture(scope="module")
def client_key():
    from app.core import rate_limit

    found = getattr(rate_limit, "waitlist_client_key", None)
    assert found is not None, "app.core.rate_limit.waitlist_client_key missing (`backend`)"
    return found


@pytest.mark.parametrize(
    ("host", "key"),
    [
        ("203.0.113.9", "203.0.113.9"),
        ("2001:db8:abcd:12:1:2:3:4", "2001:db8:abcd:12::/64"),
        ("2001:db8:abcd:12::99", "2001:db8:abcd:12::/64"),
        ("2001:db8:abcd:13::1", "2001:db8:abcd:13::/64"),
        ("::ffff:203.0.113.9", "203.0.113.9"),
        ("fe80::1%eth0", "fe80::/64"),
        ("testclient", "testclient"),
    ],
)
def test_client_key_examples(client_key, host, key):
    assert client_key(_Req(host)) == key


def test_client_key_reads_no_forwarding_header(client_key):
    forged = {
        "x-forwarded-for": "198.51.100.7",
        "forwarded": "for=198.51.100.7",
        "x-real-ip": "198.51.100.7",
    }
    assert client_key(_Req("203.0.113.9", forged)) == "203.0.113.9"


def test_global_key_is_a_constant():
    from app.core import rate_limit

    assert getattr(rate_limit, "WAITLIST_GLOBAL_KEY", None) == "waitlist:global"
    key = getattr(rate_limit, "waitlist_global_key", None)
    assert key is not None, "app.core.rate_limit.waitlist_global_key missing (`backend`)"
    assert key(_Req("203.0.113.9")) == key(_Req("2001:db8::1")) == "waitlist:global"


def test_default_key_for_other_routes_is_unchanged():
    from slowapi.util import get_remote_address

    from app.core.rate_limit import limiter

    assert limiter._key_func is get_remote_address


def test_spam_setting_defaults():
    from app.config import Settings

    fields = Settings.model_fields
    assert "rate_limit_waitlist_global" in fields, "settings.rate_limit_waitlist_global missing"
    assert fields["rate_limit_waitlist_global"].default == RATE_LIMIT_GLOBAL_DEFAULT
    assert "rate_limit_waitlist_removal" in fields, "settings.rate_limit_waitlist_removal missing"
    assert fields["rate_limit_waitlist_removal"].default == RATE_LIMIT_REMOVAL_DEFAULT
    assert fields["rate_limit_waitlist"].default == RATE_LIMIT_DEFAULT


def test_removal_path_fails_closed():
    from app.core.rate_limit import FAIL_CLOSED_PREFIXES

    assert REMOVAL_PATH.startswith(FAIL_CLOSED_PREFIXES)


@pytest.fixture
async def client_from(mock_session):
    """Factory: an ASGI client whose transport reports a given client address."""
    import httpx

    from app.core.database import get_session
    from app.core.rate_limit import limiter
    from app.main import app

    async def override_session():
        yield mock_session

    app.dependency_overrides[get_session] = override_session
    limiter.reset()
    opened: list[httpx.AsyncClient] = []

    def _make(host: str) -> httpx.AsyncClient:
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=(host, 40000)),
            base_url="http://test",
        )
        opened.append(client)
        return client

    yield _make
    for client in opened:
        await client.aclose()
    limiter.reset()
    app.dependency_overrides.clear()


async def test_global_ceiling_is_shared_by_every_client(client_from, service, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "rate_limit_waitlist_global", "2/hour", raising=False)
    hosts = ("203.0.113.1", "198.51.100.2", "2001:db8:1::1")
    with patch.object(service, "submit", new=AsyncMock(return_value="created")):
        statuses = [
            (
                await client_from(h).post(PUBLIC_PATH, json={"email": f"g{i}@example.com"})
            ).status_code
            for i, h in enumerate(hosts)
        ]
    assert statuses == [202, 202, 429], f"the global ceiling did not trip: {statuses}"


async def test_one_ipv6_slash64_is_one_bucket(client_from, service, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "rate_limit_waitlist", "2/minute")
    with patch.object(service, "submit", new=AsyncMock(return_value="created")):
        a = await client_from("2001:db8:abcd:12::1").post(
            PUBLIC_PATH, json={"email": "a@example.com"}
        )
        b = await client_from("2001:db8:abcd:12::2").post(
            PUBLIC_PATH, json={"email": "b@example.com"}
        )
        c = await client_from("2001:db8:abcd:12:ffff::3").post(
            PUBLIC_PATH, json={"email": "c@example.com"}
        )
        d = await client_from("2001:db8:abcd:13::1").post(
            PUBLIC_PATH, json={"email": "d@example.com"}
        )
    assert (a.status_code, b.status_code) == (202, 202)
    assert c.status_code == 429, "a second address in the same /64 got its own bucket"
    assert d.status_code == 202, "a different /64 must have its own bucket"


async def test_removal_route_keys_on_the_slash64(client_from, service, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "rate_limit_waitlist_removal", "1/minute", raising=False)
    with patch.object(service, "request_removal", new=AsyncMock(return_value="no_change")):
        a = await client_from("2001:db8:abcd:12::1").post(REMOVAL_PATH, json={"email": EMAIL})
        b = await client_from("2001:db8:abcd:12::2").post(REMOVAL_PATH, json={"email": EMAIL})
    assert a.status_code == 202, a.text
    assert b.status_code == 429, "the removal route does not key on the /64"
