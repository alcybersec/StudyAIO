"""BETA-06/BETA-REC: the app's unauthenticated surface, pinned (ADR 0008).

BETA-06 was reviewed on the premise that every request reached the app through
an auth proxy, which would let only the landing page past. BETA-REC (2026-12-07,
ADR 0008 amendment (d)) found otherwise: the public hostname has no auth proxy,
by design, and every route below has faced the internet since before BETA.
Nothing here is "kept behind a proxy". Each unauthenticated route is classified
by the in-app control that makes it safe to face the internet; the record is
``docs/security/threat-model.md`` § 5 (BETA-06, BETA-06c and BETA-REC).

* **The unauthenticated set is closed.** Every API route whose dependency tree
  resolves no caller is classified here, with the control it relies on. A new
  unauthenticated route fails this file until ``safety`` classifies it,
  whatever the unit guard's allowlist says.
* **What the landing routes can return.** Their response models are pinned
  field by field, so nothing new reaches the internet by a schema edit.
* **The waitlist brake.** Keyed on the transport peer that uvicorn's
  proxy-header layer resolved (never a header the app reads itself), per
  network (IPv6 /64), fails closed. The submit is no looser than
  ``5/minute;30/hour`` per network and ``200/hour;2000/day`` for everyone
  together; the removal request no looser than ``3/minute;10/hour``.
* **No amplification.** Neither public waitlist route sends mail, enqueues a
  task or makes an AI call.
* **Floor 1.** Only the waitlist service and the admin router touch
  ``WaitlistEntry``; the public route returns no row.
* **Floor 2.** No log call in the waitlist code paths carries a submitted value,
  and the removal metric's only label is ``outcome``, set from literals.
* **Floor 4.** A waitlist entry is not content. Its deletes touch only its own
  table and no storage, a removal request deletes nothing, and account deletion
  removes it before the users row.
"""

from __future__ import annotations

import ast

import pytest
from limits import parse_many
from slowapi.util import get_remote_address

from tests._routes import api_routes
from tests.safety._source import APP_ROOT, app_modules, dotted, parse, rel
from tests.safety.test_floor1_tenant_isolation import _requires_user

#: The landing page's API routes (ADR 0008). Each is unauthenticated by design
#: and returns no row of any table; their response fields are pinned below.
LANDING_ROUTES: dict[str, str] = {
    "GET /api/auth/config": (
        "the SPA needs it before anything renders: without it the client falls back to "
        "self-hosted and shows the app shell; returns instance flags only"
    ),
    "POST /api/waitlist": "ADR 0008: the waitlist form; answers one constant 202",
    "POST /api/waitlist/removal-requests": (
        "ADR 0008 / BETA-03b: asks for removal from the waitlist; one flag-only UPDATE, "
        "answers the same constant 202 whatever happened"
    ),
}

#: BETA-07 "funnel" tier: the unauthenticated half of the sign-up and sign-in
#: funnel. It faces the internet (it did before BETA; BETA-REC), gated in the app
#: by invite-only registration and BETA-08's F1-F4/A1-A3, which are load-bearing.
#: Pinned here so the tier cannot grow silently; test_beta07_signup_funnel.py pins
#: what each route relies on.
FUNNEL_ROUTES: dict[str, str] = {
    "POST /api/auth/login": "password sign-in; per-address limit and per-account throttle",
    "POST /api/auth/register": "invite-only registration; the invite is redeemed first",
    "POST /api/auth/logout": "clears this browser's cookies; nothing else",
    "POST /api/auth/refresh": "authenticates by the refresh cookie; 401 without one",
    "POST /api/auth/forgot-password": "public mail trigger, existing accounts only",
    "POST /api/auth/reset-password": "authenticates by the emailed single-use token",
    "POST /api/auth/verify-email": "authenticates by the emailed single-use token",
}

#: Every other unauthenticated route, with the in-app control it relies on. None
#: is behind a proxy on the public hostname (BETA-REC); each value names what
#: makes it safe there. Changing a route's control is a safety review.
OTHER_UNAUTHENTICATED: dict[str, str] = {
    "GET /health": "constant {'status': 'ok'}; the SPA path does not proxy it",
    "GET /health/live": "constant {'status': 'ok'}",
    "GET /health/ready": "DB and Redis up or down, nothing more; the SPA path does not proxy it",
    "GET /api/auth/oauth/{provider}": (
        "400 with no redirect and no state cookie while the provider has no client id "
        "(pinned, BETA-REC); unconfigured in prod"
    ),
    "GET /api/auth/oauth/{provider}/callback": (
        "state bound to the browser cookie and to Redis; F3 refuses a new identity unless "
        "REGISTRATION_MODE=open; refusals indistinguishable (pinned, BETA-REC)"
    ),
    "POST /api/auth/oauth/mfa": (
        "needs the signed mfa_pending cookie a provider leg minted; per-address and "
        "per-account throttled"
    ),
    "GET /api/auth/demo-login": "404 unless DEMO_ENABLED (default false; unit test_demo_login)",
    "POST /api/billing/webhook": "Stripe signature, event-id dedupe (B7)",
    "POST /api/calendar/webhook": (
        "acts only on an existing calendar sync id (uuid7) and only re-pulls that sync; "
        "no channel token checked (advisory, BETA-REC)"
    ),
    "POST /api/notifications/telegram/webhook": "secret header, compare_digest (SEC-015, B10)",
    "GET /api/notifications/push/vapid-key": "a public key by definition",
}

#: Fields each landing route may return. A new field reaches the internet.
LANDING_RESPONSE_FIELDS: dict[str, frozenset[str]] = {
    "GET /api/auth/config": frozenset(
        {
            "self_hosted",
            "registration_enabled",
            "oauth_providers",
            "demo_enabled",
            "registration_mode",
            "invite_required",
        }
    ),
    "POST /api/waitlist": frozenset({"status"}),
    "POST /api/waitlist/removal-requests": frozenset({"status"}),
}

#: ADR 0008 § 3 and § Amendment 10: a setting may get stricter, never looser.
WAITLIST_LIMIT_CEILINGS = {60: 5, 3600: 30}
#: User decision 2026-12-05 (BETA-06 review): one bucket all callers share.
WAITLIST_GLOBAL_CEILINGS = {3600: 200, 86400: 2000}
#: BETA-03b: removal requests insert nothing; per network only.
WAITLIST_REMOVAL_CEILINGS = {60: 3, 3600: 10}
#: The exact strings shipped as defaults; a change is a safety review.
WAITLIST_LIMIT_DEFAULTS = {
    "rate_limit_waitlist": "5/minute;30/hour",
    "rate_limit_waitlist_global": "200/hour;2000/day",
    "rate_limit_waitlist_removal": "3/minute;10/hour",
}

#: Names whose value is something a visitor typed (or the honeypot).
SUBMITTED = frozenset({"email", "name", "institution", "field_of_study", "website", "honeypot"})
#: Objects that hold submitted values; logging one whole is a leak.
SUBMITTED_HOLDERS = frozenset({"body", "entry", "request"})
LOG_METHODS = frozenset(
    {"debug", "info", "warning", "warn", "error", "exception", "critical", "msg", "log"}
)

WAITLIST_API = APP_ROOT / "api" / "waitlist.py"
WAITLIST_SERVICE = APP_ROOT / "services" / "waitlist_service.py"
ADMIN_API = APP_ROOT / "api" / "admin.py"
ACCOUNT_SERVICE = APP_ROOT / "services" / "account_service.py"


def _app():
    from app.main import app

    return app


def _unauthenticated() -> dict[str, object]:
    out = {}
    for route in api_routes(_app()):
        if _requires_user(route):
            continue
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            out[f"{method} {route.path}"] = route
    return out


def _function(tree: ast.Module, name: str) -> ast.AsyncFunctionDef | ast.FunctionDef:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} not found")


def _names(node: ast.AST) -> set[str]:
    """Every identifier and attribute name under ``node``."""
    out: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name):
            out.add(sub.id)
        elif isinstance(sub, ast.Attribute):
            out.add(sub.attr)
    return out


# ── the unauthenticated set ───────────────────────────────────────────────


def test_beta_every_unauthenticated_route_is_classified():
    found = set(_unauthenticated())
    known = set(LANDING_ROUTES) | set(FUNNEL_ROUTES) | set(OTHER_UNAUTHENTICATED)
    new = sorted(found - known)
    assert not new, (
        "Unauthenticated route(s) nobody has classified:\n  "
        + "\n  ".join(new)
        + "\nThe public hostname has no auth proxy (BETA-REC): an unauthenticated route "
        "faces the internet. Add auth, or classify the route and its in-app control in "
        "tests/safety/test_beta_public_surface.py (safety review)."
    )
    stale = sorted(known - found)
    assert not stale, f"classified routes no longer unauthenticated, unlist them: {stale}"


def test_beta_the_landing_surface_is_exactly_three_routes():
    assert set(LANDING_ROUTES) == {
        "GET /api/auth/config",
        "POST /api/waitlist",
        "POST /api/waitlist/removal-requests",
    }
    tiers = (LANDING_ROUTES, FUNNEL_ROUTES, OTHER_UNAUTHENTICATED)
    for i, a in enumerate(tiers):
        for b in tiers[i + 1 :]:
            assert not set(a) & set(b), set(a) & set(b)


def test_beta07_the_funnel_tier_is_exactly_the_reviewed_routes():
    """Growing the funnel needs a safety review (BETA-07). OAuth and demo are not funnel
    routes: each has its own control in ``OTHER_UNAUTHENTICATED``."""
    assert set(FUNNEL_ROUTES) == {
        "POST /api/auth/login",
        "POST /api/auth/register",
        "POST /api/auth/logout",
        "POST /api/auth/refresh",
        "POST /api/auth/forgot-password",
        "POST /api/auth/reset-password",
        "POST /api/auth/verify-email",
    }
    assert not any("oauth" in key or "demo" in key for key in FUNNEL_ROUTES)


@pytest.mark.parametrize("key", sorted(LANDING_RESPONSE_FIELDS))
def test_beta_landing_routes_return_only_their_pinned_fields(key):
    route = _unauthenticated().get(key)
    assert route is not None, f"{key} must stay unauthenticated (the landing page needs it)"
    model = route.response_model
    assert model is not None, f"{key}: an untyped response could return anything"
    assert frozenset(model.model_fields) == LANDING_RESPONSE_FIELDS[key], (
        f"{key}: the fields reaching the internet changed; safety reviews the new set"
    )


@pytest.mark.parametrize(
    ("key", "func"),
    [
        ("POST /api/waitlist", "join_waitlist"),
        ("POST /api/waitlist/removal-requests", "request_waitlist_removal"),
    ],
)
def test_beta_waitlist_routes_resolve_no_caller_and_read_no_cookie(key, func):
    route = _unauthenticated()[key]
    names = _names(_function(parse(WAITLIST_API), func))
    assert "cookies" not in names, "the public route must not read a session cookie"
    params = {p.name for p in route.dependant.query_params + route.dependant.cookie_params}
    assert not params, f"{key} takes no query or cookie input: {params}"


def test_beta_the_removal_route_is_post_only():
    """Exact path, one method: a GET would let a link or a crawler file requests."""
    methods = {
        method
        for route in api_routes(_app())
        if route.path == "/api/waitlist/removal-requests"
        for method in route.methods - {"HEAD", "OPTIONS"}
    }
    assert methods == {"POST"}, methods


# ── the brake ────────────────────────────────────────────────────────────


def test_beta_waitlist_limit_keys_on_the_resolved_transport_peer():
    """The key is ``request.client.host``, never a header the app parses.

    Uvicorn's proxy-header layer rewrites ``request.client`` from
    ``X-Forwarded-For`` only for peers in ``FORWARDED_ALLOW_IPS``. A key func
    that read the header itself would let any caller pick its own bucket.
    """
    from app.core.rate_limit import limiter

    assert limiter._key_func is get_remote_address


def test_beta_waitlist_client_key_reads_no_header():
    """The per-network key derives from the resolved peer, never a request header."""
    names = _names(_function(parse(APP_ROOT / "core" / "rate_limit.py"), "waitlist_client_key"))
    assert "get_remote_address" in names
    assert not names & {"headers", "cookies", "query_params", "body", "json"}, names


def _request(host: str):
    from starlette.requests import Request

    return Request({"type": "http", "client": (host, 1234), "headers": []})


@pytest.mark.parametrize(
    ("host", "bucket"),
    [
        ("203.0.113.7", "203.0.113.7"),
        ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:ffff::9", "2001:db8:1:2::/64"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
    ],
)
def test_beta_waitlist_client_key_buckets_ipv6_by_its_64(host, bucket):
    from app.core.rate_limit import waitlist_client_key

    assert waitlist_client_key(_request(host)) == bucket


def _limit_group(endpoint: str, key_func):
    from app.core.rate_limit import limiter

    groups = [
        g
        for g in limiter._dynamic_route_limits.get(f"app.api.waitlist.{endpoint}", [])
        if g.key_function is key_func
    ]
    assert len(groups) == 1, (
        f"{endpoint}: expected one limit keyed by {key_func.__name__}, found {len(groups)}"
    )
    return groups[0]


def _windows(group) -> dict[int, int]:
    return {item.limit.get_expiry(): item.limit.amount for item in group}


def _assert_no_looser(windows: dict[int, int], ceilings: dict[int, int], what: str) -> None:
    for window, ceiling in ceilings.items():
        assert window in windows, f"the {window}s window is gone from {what}"
        assert windows[window] <= ceiling, (
            f"{what} allows {windows[window]} per {window}s, above {ceiling}"
        )


def test_beta_waitlist_limit_defaults_are_the_reviewed_strings():
    from app.config import Settings

    for name, value in WAITLIST_LIMIT_DEFAULTS.items():
        assert Settings.model_fields[name].default == value, f"{name} default changed"


def test_beta_waitlist_submit_is_keyed_per_network():
    from app.core.rate_limit import waitlist_client_key

    _assert_no_looser(
        _windows(_limit_group("join_waitlist", waitlist_client_key)),
        WAITLIST_LIMIT_CEILINGS,
        "POST /api/waitlist (per network)",
    )


def test_beta_waitlist_submit_has_the_global_ceiling():
    """One bucket for the whole internet bounds what many networks can write."""
    from app.config import settings
    from app.core.rate_limit import waitlist_global_key

    group = _limit_group("join_waitlist", waitlist_global_key)
    _assert_no_looser(_windows(group), WAITLIST_GLOBAL_CEILINGS, "POST /api/waitlist (global)")
    live = {i.get_expiry(): i.amount for i in parse_many(settings.rate_limit_waitlist_global)}
    assert _windows(group) == live, "the route does not read rate_limit_waitlist_global"
    assert waitlist_global_key(_request("203.0.113.7")) == waitlist_global_key(
        _request("2001:db8::1")
    ), "the global key must be one constant bucket"


def test_beta_waitlist_removal_limit_is_attached_per_network_and_no_looser():
    from app.config import settings
    from app.core.rate_limit import limiter, waitlist_client_key

    groups = limiter._dynamic_route_limits.get("app.api.waitlist.request_waitlist_removal", [])
    assert groups, "POST /api/waitlist/removal-requests has lost its rate limit"
    assert {g.key_function for g in groups} == {waitlist_client_key}, (
        "the removal route is keyed per network and by nothing else"
    )
    group = _limit_group("request_waitlist_removal", waitlist_client_key)
    _assert_no_looser(_windows(group), WAITLIST_REMOVAL_CEILINGS, "rate_limit_waitlist_removal")
    live = {i.get_expiry(): i.amount for i in parse_many(settings.rate_limit_waitlist_removal)}
    assert _windows(group) == live, "the route does not read rate_limit_waitlist_removal"


def test_beta_waitlist_limit_fails_closed():
    from app.core.rate_limit import FAIL_CLOSED_PREFIXES

    assert "/api/waitlist".startswith(FAIL_CLOSED_PREFIXES)
    assert "/api/waitlist/removal-requests".startswith(FAIL_CLOSED_PREFIXES)
    assert not "/api/admin/waitlist".startswith(FAIL_CLOSED_PREFIXES)


def test_beta_waitlist_limit_is_attached_and_no_looser_than_the_ruling():
    from app.config import settings
    from app.core.rate_limit import limiter

    attached = limiter._dynamic_route_limits.get("app.api.waitlist.join_waitlist", [])
    assert attached, "POST /api/waitlist has lost its rate limit"
    limits = {item.get_expiry(): item.amount for item in parse_many(settings.rate_limit_waitlist)}
    for window, ceiling in WAITLIST_LIMIT_CEILINGS.items():
        assert window in limits, f"the {window}s window is gone from rate_limit_waitlist"
        assert limits[window] <= ceiling, (
            f"rate_limit_waitlist allows {limits[window]} per {window}s, above {ceiling}"
        )


# ── no amplification ─────────────────────────────────────────────────────

#: A public trigger must not fan out into mail, queued work or AI spend.
AMPLIFIERS = frozenset(
    {
        "email_service",
        "send_invite",
        "send_email",
        "get_agent",
        "get_embedding_provider",
        "delay",
        "apply_async",
        "send_task",
    }
)


def test_beta_public_waitlist_routes_send_no_mail_enqueue_nothing_and_spend_no_ai():
    reached = set()
    for func in ("join_waitlist", "request_waitlist_removal"):
        reached |= _names(_function(parse(WAITLIST_API), func))
    for func in ("submit", "request_removal"):
        reached |= _names(_function(parse(WAITLIST_SERVICE), func))
    hit = sorted(reached & AMPLIFIERS)
    assert not hit, f"the public waitlist submit reaches {hit}"
    imports = {
        alias.name
        for node in ast.walk(parse(WAITLIST_API))
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    assert not imports & {"email_service", "invite_service"}, imports


# ── floor 1 ──────────────────────────────────────────────────────────────

WAITLIST_ENTRY_MODULES = frozenset(
    {
        "app/models/waitlist_entry.py",
        "app/models/__init__.py",
        "app/services/waitlist_service.py",
        "app/api/admin.py",
    }
)


def test_floor1_only_the_waitlist_service_and_admin_router_touch_waitlist_entries():
    users = set()
    for path in app_modules():
        source = path.read_text(encoding="utf-8")
        if "WaitlistEntry" in source or "waitlist_entries" in source:
            tree = parse(path)
            if "WaitlistEntry" in _names(tree) or any(
                isinstance(n, ast.Constant) and n.value == "waitlist_entries"
                for n in ast.walk(tree)
            ):
                users.add(rel(path))
    # account_service names the table in GLOBAL_TABLES and deletes through the
    # service; it never builds its own statement on the model.
    extra = users - WAITLIST_ENTRY_MODULES - {"app/services/account_service.py"}
    assert not extra, f"WaitlistEntry reached from outside its admin scope: {sorted(extra)}"
    account = _names(parse(ACCOUNT_SERVICE))
    assert "WaitlistEntry" not in account


def test_floor1_admin_waitlist_routes_require_the_admin_role():
    from app.api.deps import get_current_user

    for route in api_routes(_app()):
        if not route.path.startswith("/api/admin/waitlist"):
            continue
        stack, calls = [route.dependant], []
        while stack:
            dep = stack.pop()
            calls.append(dep.call)
            stack.extend(dep.dependencies)
        assert get_current_user in calls, f"{route.path} resolves no caller"
        closures = [c for c in calls if getattr(c, "__qualname__", "").startswith("require_role.")]
        roles = {
            cell.cell_contents
            for c in closures
            for cell in (c.__closure__ or ())
            if isinstance(cell.cell_contents, tuple)
        }
        assert roles == {("admin",)}, f"{route.path}: roles {roles}"


# ── floor 2 ──────────────────────────────────────────────────────────────


def _log_leaks(func: ast.AST) -> list[str]:
    leaks = []
    for node in ast.walk(func):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr not in LOG_METHODS or "log" not in dotted(node.func.value):
            continue
        for arg in [*node.args, *(kw.value for kw in node.keywords)]:
            whole = isinstance(arg, ast.Name) and arg.id in SUBMITTED_HOLDERS
            if whole or _names(arg) & SUBMITTED:
                leaks.append(ast.unparse(node))
        for kw in node.keywords:
            if kw.arg in SUBMITTED:
                leaks.append(ast.unparse(node))
    return leaks


def _waitlist_functions() -> list[tuple[str, ast.AST]]:
    out = []
    for path in (WAITLIST_API, WAITLIST_SERVICE):
        out.append((rel(path), parse(path)))
    for node in ast.walk(parse(ADMIN_API)):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and "waitlist" in node.name:
            out.append((f"app/api/admin.py:{node.name}", node))
    return out


def test_floor2_no_waitlist_log_call_carries_a_submitted_value():
    leaks = [
        f"{where}: {leak}" for where, tree in _waitlist_functions() for leak in _log_leaks(tree)
    ]
    assert not leaks, "log calls carrying a visitor's input:\n" + "\n".join(leaks)


def test_floor2_the_leak_detector_sees_a_leak():
    tree = ast.parse(
        "logger.info('x', email=e)\n"
        "log.warning('y', who=entry.email)\n"
        "logger.error('z', payload=body)\n"
        "logger.info('ok', entry_id=entry.id, outcome=outcome)"
    )
    assert len(_log_leaks(tree)) == 3


def test_floor2_waitlist_metric_labels_are_closed_sets():
    from app.services import waitlist_service as ws

    for metric in (
        ws.WAITLIST_SUBMISSIONS,
        ws.WAITLIST_INVITES,
        ws.WAITLIST_DELETIONS,
        ws.WAITLIST_REMOVAL_REQUESTS,
    ):
        assert set(metric._labelnames) <= {"outcome", "reason"}, metric._labelnames


def test_floor2_removal_metric_labels_only_outcome_with_literal_values():
    """A public route's metric must not carry anything the visitor typed."""
    from app.services import waitlist_service as ws

    assert ws.WAITLIST_REMOVAL_REQUESTS._labelnames == ("outcome",)
    assert set(ws.WAITLIST_REMOVAL_OUTCOMES) == {"flagged", "no_change", "honeypot"}
    calls = [
        n
        for n in ast.walk(parse(WAITLIST_SERVICE))
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "labels"
        and dotted(n.func.value) == "WAITLIST_REMOVAL_REQUESTS"
    ]
    assert calls, "the removal metric is never incremented; the pin is stale"
    for call in calls:
        assert not call.args, ast.unparse(call)
        assert [kw.arg for kw in call.keywords] == ["outcome"], ast.unparse(call)
        value = call.keywords[0].value
        assert isinstance(value, ast.Constant), f"non-literal label value: {ast.unparse(call)}"
        assert value.value in ws.WAITLIST_REMOVAL_OUTCOMES, ast.unparse(call)


# ── floor 4 ──────────────────────────────────────────────────────────────


def test_floor4_a_waitlist_entry_is_not_content():
    """ADR 0008 § Amendment 9: an entry is neither an upload nor generated content."""
    from tests.safety.test_floor4_user_data_never_lost import CONTENT_MODELS

    assert "WaitlistEntry" not in CONTENT_MODELS


def test_floor4_waitlist_deletes_touch_only_their_own_table_and_no_storage():
    tree = parse(WAITLIST_SERVICE)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
            imported |= {f"{node.module}.{a.name}" for a in node.names}
    banned = {m for m in imported if m.startswith(("app.core.storage", "os", "shutil", "pathlib"))}
    assert not banned, f"waitlist_service reaches storage or the filesystem: {banned}"
    models = {m for m in imported if m.startswith("app.models.")}
    assert models <= {"app.models.waitlist_entry", "app.models.waitlist_entry.WaitlistEntry"}

    for func in (_function(tree, "delete_entry"), _function(tree, "delete_by_email")):
        tables = {
            ast.unparse(n.value)
            for n in ast.walk(func)
            if isinstance(n, ast.Assign) and any(dotted(t) == "table" for t in n.targets)
        }
        deletes = [
            n
            for n in ast.walk(func)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "delete"
        ]
        assert deletes, f"{func.name}: no delete found, the pin is stale"
        for call in deletes:
            assert [dotted(a) for a in call.args] == ["table"], ast.unparse(call)
        assert tables == {"WaitlistEntry.__table__"}, f"{func.name}: deletes from {tables}"


def test_floor4_a_removal_request_deletes_nothing_and_updates_only_its_own_table():
    """BETA-03b: the public route flags; only an admin or account deletion removes."""
    func = _function(parse(WAITLIST_SERVICE), "request_removal")
    called = {
        n.func.id if isinstance(n.func, ast.Name) else n.func.attr
        for n in ast.walk(func)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name | ast.Attribute)
    }
    assert "delete" not in called, "a public request must never delete"
    assert "update" in called, "no update found, the pin is stale"
    tables = {
        ast.unparse(n.value)
        for n in ast.walk(func)
        if isinstance(n, ast.Assign) and any(dotted(t) == "table" for t in n.targets)
    }
    assert tables == {"WaitlistEntry.__table__"}, tables
    for n in ast.walk(func):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "update":
            assert [dotted(a) for a in n.args] == ["table"], ast.unparse(n)


def test_floor4_account_deletion_removes_the_entry_before_the_users_row():
    func = _function(parse(ACCOUNT_SERVICE), "delete_user_account")
    waitlist_line = users_line = None
    for node in ast.walk(func):
        if isinstance(node, ast.Call):
            if dotted(node.func) == "waitlist_service.delete_by_email":
                waitlist_line = node.lineno
                kwargs = {kw.arg: kw.value for kw in node.keywords}
                assert isinstance(kwargs.get("reason"), ast.Constant)
                assert kwargs["reason"].value == "account_deletion"
            elif (
                isinstance(node.func, ast.Name)
                and node.func.id == "delete"
                and node.args
                and dotted(node.args[0]) == "User.__table__"
            ):
                users_line = node.lineno
    assert waitlist_line is not None, "account deletion no longer erases the waitlist entry"
    assert users_line is not None
    assert waitlist_line < users_line, "the entry's email is read from the users row first"
