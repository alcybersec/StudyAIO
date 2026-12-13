"""BETA-07/BETA-08/BETA-REC: the app's own authentication is the internet boundary.

BETA-07 reviewed the sign-up and sign-in funnel as if it would be opened past an
auth proxy. BETA-REC (2026-12-07, ADR 0008 amendment (d)) found that the public
hostname has no auth proxy at all: login, invite registration, password reset and
the OAuth routes were already internet-facing, gated only in the app
(``REGISTRATION_MODE=invite``). The auth hardening BETA-07 asked for shipped as
BETA-08 and is deployed; it is load-bearing, not defence in depth. The record is
in ``docs/security/threat-model.md`` § 5 (BETA-07, BETA-06c and BETA-REC). The
route tiers are classified in ``test_beta_public_surface.py`` (``FUNNEL_ROUTES``).

F1-F4 began as strict ``xfail`` pins and were unmarked when BETA-08 landed; each is
now behavioural, so reverting its fix fails here.

Already true (plain tests):

* every admin power is under ``/api/admin/``, and everything there needs the
  admin role (and, F4, MFA), so one prefix carries every admin power and the
  app's role check guards all of it;
* the credential routes carry their per-address limits (ceilings: SEC-10);
  the token-only routes take a 256-bit single-use token;
* auth cookies are ``HttpOnly``, ``SameSite=lax`` and ``Secure`` from settings;
* a JSON-body funnel route refuses a CORS-simple content type, so a cross-site HTML
  form cannot post to it (login CSRF);
* anonymous ``/me`` and ``/refresh`` answer 401 and set no cookie;
* invite-only registration redeems the invite, bound to the submitted address,
  before it creates a user or sends mail;
* login and forgot-password answer identically for an unknown and a known
  address (body and status);
* the SPA's security headers survive nginx's ``add_header`` inheritance: they
  live in one snippet the UI image installs, included at server level and in
  every location that sets its own header (``index.html``'s location sets none).

Resolved by BETA-08 (plain tests): F1 the login timing oracle, F2 the
forgot-password timing oracle, F3 OAuth sign-up ignoring ``REGISTRATION_MODE``, F4
admin MFA enforced in code; A1 the per-recipient reset cooldown, A2 the login
password ceiling, A3 the https/insecure-cookie startup refusal; and the
``studyaio_auth_hardening_total`` counter's closed outcome set.

BETA-REC (plain tests): the OAuth routes, which BETA-07 meant to keep behind the
proxy, refuse to start a flow for an unconfigured provider, and the callback's
"sign-up refused" and "link required" outcomes are indistinguishable.
"""

from __future__ import annotations

import ast
import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from tests._routes import api_routes
from tests.safety._source import APP_ROOT, SERVICE_ROOT, dotted, parse

AUTH_API = APP_ROOT / "api" / "auth.py"
DEPS = APP_ROOT / "api" / "deps.py"
USER_SERVICE = APP_ROOT / "services" / "user_service.py"
NGINX_CONF = SERVICE_ROOT.parent / "ui" / "nginx.conf"
NGINX_HEADERS_SNIPPET = SERVICE_ROOT.parent / "ui" / "nginx-security-headers.conf"
UI_DOCKERFILE = SERVICE_ROOT.parent / "ui" / "Dockerfile"

#: Funnel routes with a JSON body. A body a cross-site form can send must be refused.
JSON_FUNNEL_ROUTES = (
    "/api/auth/login",
    "/api/auth/register",
    "/api/auth/forgot-password",
    "/api/auth/reset-password",
    "/api/auth/verify-email",
)
#: Content types a cross-site ``<form>`` can send without a CORS preflight.
SIMPLE_CONTENT_TYPES = ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data")

#: Funnel endpoints that must carry a per-address limit (values: SEC-10 ceilings).
LIMITED_FUNNEL_ENDPOINTS = (
    "app.api.auth.login",
    "app.api.auth.register",
    "app.api.auth.forgot_password",
    "app.api.auth.reset_password",
    "app.api.auth.resend_verification",
)


def _app():
    from app.main import app

    return app


def _function(tree: ast.AST, name: str) -> ast.AsyncFunctionDef | ast.FunctionDef:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} not found")


def _roles(route) -> set[tuple[str, ...]]:
    stack, out = [route.dependant], set()
    while stack:
        dep = stack.pop()
        if getattr(dep.call, "__qualname__", "").startswith("require_role."):
            for cell in dep.call.__closure__ or ():
                if isinstance(cell.cell_contents, tuple):
                    out.add(cell.cell_contents)
        stack.extend(dep.dependencies)
    return out


def _client(session: AsyncMock | None = None) -> httpx.AsyncClient:
    from app.core.database import get_session

    app = _app()
    app.dependency_overrides[get_session] = lambda: session or AsyncMock()
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.fixture
def no_overrides_left():
    yield
    _app().dependency_overrides.clear()


# ── every admin power is under one guarded prefix ──────────────────────


def test_beta07_every_admin_power_lives_under_api_admin():
    """``/api/admin/*`` is public and answers 401; every admin power must live behind its guard."""
    outside, unguarded = [], []
    for route in api_routes(_app()):
        roles = _roles(route)
        admin_only = bool(roles) and all(r == ("admin",) for r in roles)
        under = route.path.startswith("/api/admin/") or route.path == "/api/admin"
        if any("admin" in r for r in roles) and not under:
            outside.append(route.path)
        if under and not admin_only:
            unguarded.append(route.path)
    assert not outside, f"admin-role routes outside /api/admin/: {sorted(set(outside))}"
    assert not unguarded, f"/api/admin/ routes without require_role('admin'): {unguarded}"


# ── throttles and tokens ────────────────────────────────────────────────


@pytest.mark.parametrize("endpoint", LIMITED_FUNNEL_ENDPOINTS)
def test_beta07_credential_routes_carry_a_per_address_limit(endpoint):
    from app.core.rate_limit import FAIL_CLOSED_PREFIXES, limiter

    assert limiter._dynamic_route_limits.get(endpoint) or limiter._route_limits.get(endpoint), (
        f"{endpoint} has lost its rate limit"
    )
    assert "/api/auth/login".startswith(FAIL_CLOSED_PREFIXES)


def test_beta07_token_routes_take_a_256_bit_single_use_token():
    """``verify-email`` has no rate limit; it is safe only while the token is unguessable."""
    from app.core.auth import generate_magic_link_token

    tokens = {generate_magic_link_token() for _ in range(64)}
    assert len(tokens) == 64
    assert min(len(t) for t in tokens) >= 43  # 32 random bytes, url-safe base64


# ── cookies and CSRF ────────────────────────────────────────────────────


def test_beta07_auth_cookies_are_httponly_lax_and_secure_from_settings():
    from app.api import auth

    assert auth._COOKIE_HTTPONLY is True
    assert auth._COOKIE_SAMESITE in {"lax", "strict"}
    calls = [
        node
        for node in ast.walk(parse(AUTH_API))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "set_cookie"
    ]
    assert len(calls) >= 4, "set_cookie sites moved; re-check this pin"
    for call in calls:
        kw = {k.arg: dotted(k.value) for k in call.keywords}
        where = f"app/api/auth.py:{call.lineno}"
        assert kw.get("httponly") == "_COOKIE_HTTPONLY", f"{where}: httponly"
        assert kw.get("samesite") == "_COOKIE_SAMESITE", f"{where}: samesite"
        assert kw.get("secure") == "settings.cookie_secure", f"{where}: secure"
    others = [
        p
        for p in APP_ROOT.rglob("*.py")
        if p != AUTH_API and "set_cookie(" in p.read_text(encoding="utf-8")
    ]
    assert not others, f"cookies set outside app/api/auth.py: {others}"


@pytest.mark.parametrize("path", JSON_FUNNEL_ROUTES)
@pytest.mark.parametrize("content_type", SIMPLE_CONTENT_TYPES)
async def test_beta07_funnel_refuses_a_cross_site_form_post(path, content_type, no_overrides_left):
    body = json.dumps(
        {
            "email": "victim@example.com",
            "password": "attacker-password",
            "username": "victim",
            "token": "x" * 43,
            "new_password": "attacker-password",
            "invite_code": "BETA-AAAAAAAA",
        }
    )
    session = AsyncMock()
    async with _client(session) as client:
        response = await client.post(path, content=body, headers={"content-type": content_type})
    assert response.status_code == 422, f"{path} accepted {content_type}: {response.status_code}"
    session.execute.assert_not_awaited()
    assert not response.headers.get_list("set-cookie")


async def test_beta07_anonymous_me_and_refresh_are_401_and_set_no_cookie(no_overrides_left):
    async with _client() as client:
        me = await client.get("/api/auth/me")
        refresh = await client.post("/api/auth/refresh")
    for response in (me, refresh):
        assert response.status_code == 401
        assert not response.headers.get_list("set-cookie")
        assert response.headers.get("x-frame-options") == "DENY"


# ── invite-only registration ────────────────────────────────────────────


def test_beta07_register_redeems_the_bound_invite_before_creating_or_mailing():
    func = _function(parse(AUTH_API), "register")
    lines: dict[str, int] = {}
    redeem_email = None
    for node in ast.walk(func):
        if isinstance(node, ast.Call):
            name = dotted(node.func)
            if name in {
                "invite_service.redeem_invite",
                "user_service.register_user",
                "user_service.create_email_verification_link",
                "user_service.deliver_email_verification",
            }:
                lines.setdefault(name, node.lineno)
            if name == "invite_service.redeem_invite":
                redeem_email = {k.arg: dotted(k.value) for k in node.keywords}.get("email")
    assert redeem_email == "body.email", "the invite must be checked against the submitted address"
    order = [
        "invite_service.redeem_invite",
        "user_service.register_user",
        "user_service.create_email_verification_link",
        "user_service.deliver_email_verification",
    ]
    assert all(n in lines for n in order), lines
    assert [lines[n] for n in order] == sorted(lines[n] for n in order), lines
    source = ast.unparse(func)
    assert "mode == 'closed'" in source and "RegistrationClosedError" in source
    assert "mode == 'invite'" in source


async def test_beta07_an_email_invite_is_redeemable_only_by_its_address():
    from app.core.exceptions import InviteError
    from app.services import invite_service

    invite = SimpleNamespace(
        id="inv-1",
        email="invited@example.com",
        max_uses=1,
        is_email_invite=True,
        used_count=0,
        accepted_at=None,
        is_redeemable=lambda now=None: True,
    )
    result = MagicMock()
    result.scalar_one_or_none.return_value = invite
    session = AsyncMock()
    session.execute.return_value = result
    with pytest.raises(InviteError):
        await invite_service.redeem_invite(session, "t" * 43, email="someone-else@example.com")
    assert invite.used_count == 0 and invite.accepted_at is None
    await invite_service.redeem_invite(session, "t" * 43, email="Invited@Example.com ")
    assert invite.used_count == 1


# ── enumeration: what is equal ──────────────────────────────────────────


async def test_beta07_login_message_is_the_same_for_unknown_and_wrong_password():
    from app.core.auth import hash_password
    from app.core.exceptions import AuthenticationError
    from app.services import user_service

    def session_returning(user):
        result = MagicMock()
        result.scalar_one_or_none.return_value = user
        session = AsyncMock()
        session.execute.return_value = result
        return session

    known = SimpleNamespace(hashed_password=hash_password("right-password"), is_active=True)
    oauth_only = SimpleNamespace(hashed_password=None, is_active=True)
    messages = set()
    for user in (None, known, oauth_only):
        with pytest.raises(AuthenticationError) as caught:
            await user_service.authenticate_user(
                session_returning(user), "a@example.com", "wrong-password"
            )
        messages.add(str(caught.value))
    assert messages == {"Invalid email or password"}


async def test_beta07_forgot_password_answers_alike_for_unknown_and_known(no_overrides_left):
    minted = SimpleNamespace(raw_token="r" * 43)
    answers = []
    for result in (None, minted):
        with (
            patch(
                "app.services.user_service.request_password_reset",
                AsyncMock(return_value=result),
            ),
            patch("app.services.user_service.deliver_password_reset", AsyncMock()),
            patch("app.core.rate_limit.limiter.enabled", False),
        ):
            async with _client() as client:
                response = await client.post(
                    "/api/auth/forgot-password", json={"email": "a@example.com"}
                )
        answers.append((response.status_code, response.text))
    assert answers[0] == answers[1] and answers[0][0] == 202


# ── the SPA's headers ───────────────────────────────────────────────────


#: Every security header the UI may set. They live only in the snippet; a copy of
#: any of them in nginx.conf is a second source that drifts from it.
SECURITY_HEADER_NAMES = frozenset(
    {
        "content-security-policy",
        "cross-origin-embedder-policy",
        "cross-origin-opener-policy",
        "cross-origin-resource-policy",
        "permissions-policy",
        "referrer-policy",
        "strict-transport-security",
        "x-content-type-options",
        "x-frame-options",
        "x-xss-protection",
    }
)
_ADD_HEADER = re.compile(r"\badd_header\s+([A-Za-z0-9-]+)\s+(\"[^\"]*\"|'[^']*'|\S+)([^;]*);")
_INCLUDE = re.compile(r"\binclude\s+([^;\s]+)\s*;")


def _strip_comments(text: str) -> str:
    """Drop ``#`` comments, so a commented-out directive never counts."""
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


def _location_spans(conf: str) -> list[tuple[str, int, int, int]]:
    """``(name, block start, body start, body end)`` for each top-level location."""
    spans, pos = [], 0
    for match in re.finditer(r"location\s+([^{]+)\{", conf):
        if match.start() < pos:
            continue
        depth, i = 1, match.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(conf[i], 0)
            i += 1
        spans.append((match.group(1).strip(), match.start(), match.end(), i - 1))
        pos = i
    return spans


def _nginx_blocks(conf: str) -> dict[str, str]:
    return {name: conf[body:end] for name, _, body, end in _location_spans(conf)}


def _server_level(conf: str) -> str:
    """The server block's own directives, with every ``location`` block cut out."""
    out, pos = [], 0
    for _, start, _, end in _location_spans(conf):
        out.append(conf[pos:start])
        pos = end + 1
    out.append(conf[pos:])
    return "".join(out)


def _nginx_conf() -> str:
    return _strip_comments(NGINX_CONF.read_text(encoding="utf-8"))


def _snippet_headers() -> dict[str, tuple[str, str]]:
    """Header name (lower case) -> (value as written, trailing flags), from the snippet."""
    snippet = _strip_comments(NGINX_HEADERS_SNIPPET.read_text(encoding="utf-8"))
    return {m.group(1).lower(): (m.group(2), m.group(3)) for m in _ADD_HEADER.finditer(snippet)}


def _snippet_install_path() -> str:
    """Where the UI image's final stage copies the snippet (its ``COPY`` target)."""
    dockerfile = _strip_comments(UI_DOCKERFILE.read_text(encoding="utf-8"))
    final_stage = re.split(r"(?im)^\s*FROM\s", dockerfile)[-1]
    targets = []
    for line in final_stage.splitlines():
        words = line.split()
        if not words or words[0].upper() != "COPY":
            continue
        args = [w for w in words[1:] if not w.startswith("--")]
        if NGINX_HEADERS_SNIPPET.name in args[:-1]:
            targets.append(args[-1])
    assert len(targets) == 1, f"the UI image must COPY {NGINX_HEADERS_SNIPPET.name} once: {targets}"
    return targets[0]


def test_beta07_spa_shell_keeps_its_security_headers():
    """The login page is public: no framing, no token in a cross-origin Referer.

    The values live in one snippet, included at server level. nginx drops every
    server-level ``add_header`` in a location that declares its own, so the
    location serving ``index.html`` must declare none.
    """
    headers = _snippet_headers()
    frame = headers.get("x-frame-options")
    assert frame is not None and frame[0] == '"DENY"' and "always" in frame[1].split(), frame
    referrer = headers.get("referrer-policy")
    assert referrer is not None and referrer[0] == '"strict-origin-when-cross-origin"', referrer
    csp = headers.get("content-security-policy")
    assert csp is not None, "the snippet lost its Content-Security-Policy"
    assert "frame-ancestors 'none'" in csp[0]
    assert "form-action 'self'" in csp[0]

    conf = _nginx_conf()
    assert _snippet_install_path() in _INCLUDE.findall(_server_level(conf)), (
        "the server block no longer includes the security-header snippet"
    )
    spa = _nginx_blocks(conf).get("/")
    assert spa is not None and "try_files" in spa, "the SPA fallback location moved"
    assert "add_header" not in spa, "location / would drop the server-level security headers"


def test_beta07_every_header_setting_location_includes_the_security_snippet():
    """A location with its own ``add_header`` inherits none from the server block.

    So each such location includes the snippet itself; a new location that adds a
    header without it would serve its responses with no security headers at all.
    """
    path = _snippet_install_path()
    setting = {n: b for n, b in _nginx_blocks(_nginx_conf()).items() if "add_header" in b}
    assert setting, "no location sets a header: the parse broke, not the config"
    missing = sorted(name for name, body in setting.items() if path not in _INCLUDE.findall(body))
    assert not missing, f"these locations drop the security headers: {missing}"


def test_beta07_ui_image_installs_the_security_snippet_where_nginx_includes_it():
    """The include names a path inside the image; the Dockerfile must put the snippet there."""
    path = _snippet_install_path()
    includes = set(_INCLUDE.findall(_nginx_conf()))
    assert includes == {path}, f"nginx includes {sorted(includes)}, the image installs {path}"


def test_beta07_security_headers_live_only_in_the_snippet():
    """A literal security header in nginx.conf is a second copy that drifts."""
    names = _snippet_headers().keys()
    assert names >= {"x-frame-options", "referrer-policy", "content-security-policy"}, names
    stray = sorted(
        m.group(0)
        for m in _ADD_HEADER.finditer(_nginx_conf())
        if m.group(1).lower() in SECURITY_HEADER_NAMES | names
    )
    assert not stray, f"security headers outside the snippet: {stray}"


# ── BETA-08: the conditions BETA-07 raised, now fixed ───────────────────


def _session_returning_nothing() -> AsyncMock:
    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    session = AsyncMock()
    session.execute.return_value = result
    session.add = MagicMock()
    return session


@pytest.mark.parametrize("has_user", ["unknown", "no_password"])
async def test_beta08_f1_login_costs_one_password_verify_whatever_the_address(has_user):
    """F1: an unknown address and a password-less account each cost one verify."""
    from app.core.exceptions import AuthenticationError
    from app.services import user_service

    session = _session_returning_nothing()
    if has_user == "no_password":
        user = SimpleNamespace(hashed_password=None, is_active=True)
        session.execute.return_value.scalar_one_or_none.return_value = user
    with patch.object(user_service, "verify_password", MagicMock(return_value=True)) as verify:
        with pytest.raises(AuthenticationError, match="Invalid email or password"):
            await user_service.authenticate_user(session, "nobody@example.com", "pw")
    assert verify.call_count == 1, "the Argon2 verify is skipped, so timing tells them apart"


def test_beta08_f2_forgot_password_sends_mail_after_the_response():
    """F2: the SMTP send is a background task, never awaited inside the handler."""
    func = _function(parse(AUTH_API), "forgot_password")
    inline = [
        ast.unparse(n)
        for n in ast.walk(func)
        if isinstance(n, ast.Await) and "deliver" in ast.unparse(n)
    ]
    assert not inline, inline
    queued = [
        n
        for n in ast.walk(func)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "add_task"
        and n.args
        and dotted(n.args[0]) == "_deliver_reset_in_background"
    ]
    assert len(queued) == 1, "the reset mail is no longer queued as a background task"
    helper = _function(parse(AUTH_API), "_deliver_reset_in_background")
    assert "deliver_password_reset" in ast.unparse(helper)


@pytest.mark.parametrize("mode", ["invite", "closed"])
async def test_beta08_f3_oauth_creates_no_user_unless_registration_is_open(mode):
    """F3: a new OAuth identity on an invite-only or closed instance is refused."""
    from app.core.exceptions import RegistrationClosedError
    from app.services import user_service

    session = _session_returning_nothing()
    with (
        patch.object(user_service.settings, "registration_mode", mode),
        patch.object(user_service, "get_user_by_email", AsyncMock(return_value=None)),
    ):
        with pytest.raises(RegistrationClosedError):
            await user_service.create_or_link_oauth(
                session, "google", "pid-1", "new@example.com", email_verified=True
            )
    session.add.assert_not_called()
    session.flush.assert_not_called()


def _admin_check():
    from app.api.deps import require_role

    return require_role("admin")


async def test_beta08_f4_admin_role_requires_mfa():
    """F4: an admin without MFA is refused with 403 ``mfa_required``; with MFA, allowed."""
    from app.api import deps
    from app.core.exceptions import MfaRequiredError

    check = _admin_check()
    with (
        patch.object(deps.settings, "admin_require_mfa", True),
        patch.object(deps.settings, "single_user_mode", False),
    ):
        with pytest.raises(MfaRequiredError):
            await check(user=SimpleNamespace(role="admin", mfa_enabled=False))
        enrolled = SimpleNamespace(role="admin", mfa_enabled=True)
        assert await check(user=enrolled) is enrolled


def test_beta08_f4_admin_mfa_is_on_by_default_and_answers_403():
    from app.config import Settings
    from app.core.exceptions import AuthorizationError, MfaRequiredError

    assert Settings.model_fields["admin_require_mfa"].default is True
    assert issubclass(MfaRequiredError, AuthorizationError)
    handler = _function(parse(APP_ROOT / "main.py"), "mfa_required_handler")
    source = ast.unparse(handler)
    assert "status_code=403" in source and "'mfa_required'" in source, source


async def test_beta08_a1_reset_cooldown_is_set_nx_ex_300_on_an_hmac_of_the_address():
    """A1: one reset mail per address per five minutes; the key never holds the address."""
    from app.core import reset_cooldown

    store = AsyncMock()
    store.set.side_effect = [True, None]
    with patch("app.core.redis.redis_client", store):
        assert await reset_cooldown.claim("Victim@Example.com") is True
        assert await reset_cooldown.claim("victim@example.com") is False
    first, second = store.set.await_args_list
    assert first.kwargs == {"nx": True, "ex": 300} == second.kwargs
    key = first.args[0]
    assert key == second.args[0], "the key is not taken over the normalised address"
    assert key.startswith("reset_cooldown:")
    assert re.fullmatch(r"reset_cooldown:[0-9a-f]{64}", key), key
    assert "victim" not in key.lower() and "example" not in key.lower()
    assert reset_cooldown.COOLDOWN_SECONDS == 300


async def test_beta08_a1_a_cooled_down_request_answers_identically_and_does_nothing(
    no_overrides_left,
):
    """A1: the cooldown is silent: same status and body, no token minted, no mail."""
    minted = SimpleNamespace(raw_token="r" * 43)
    answers, minted_calls, mailed = [], [], []
    for claimed in (True, False):
        mint = AsyncMock(return_value=minted)
        deliver = AsyncMock()
        with (
            patch("app.core.reset_cooldown.claim", AsyncMock(return_value=claimed)),
            patch("app.services.user_service.request_password_reset", mint),
            patch("app.services.user_service.deliver_password_reset", deliver),
            patch("app.core.rate_limit.limiter.enabled", False),
        ):
            async with _client() as client:
                response = await client.post(
                    "/api/auth/forgot-password", json={"email": "a@example.com"}
                )
        answers.append((response.status_code, response.text))
        minted_calls.append(mint.await_count)
        mailed.append(deliver.await_count)
    assert answers[0] == answers[1] and answers[0][0] == 202
    assert minted_calls == [1, 0] and mailed == [1, 0], (minted_calls, mailed)


def test_beta08_a2_login_password_is_capped_at_128():
    """A2: Argon2 is never fed an unbounded password on the public login route."""
    from pydantic import ValidationError

    from app.api.auth_schemas import LoginRequest

    LoginRequest(email="a@example.com", password="p" * 128)
    with pytest.raises(ValidationError):
        LoginRequest(email="a@example.com", password="p" * 129)


@pytest.mark.parametrize(
    ("base_url", "secure", "refused"),
    [
        ("https://app.example.com", False, True),
        ("HTTPS://app.example.com", False, True),
        ("https://app.example.com", True, False),
        ("http://localhost:3001", False, False),
    ],
)
def test_beta08_a3_https_with_insecure_cookies_refuses_to_start(base_url, secure, refused):
    import app.main as main

    with (
        patch.object(main.settings, "app_base_url", base_url),
        patch.object(main.settings, "cookie_secure", secure),
    ):
        if refused:
            with pytest.raises(RuntimeError, match="COOKIE_SECURE"):
                main.check_cookie_secure()
        else:
            main.check_cookie_secure()


def test_beta08_a3_the_cookie_check_runs_at_startup():
    lifespan = _function(parse(APP_ROOT / "main.py"), "lifespan")
    calls = {dotted(n.func) for n in ast.walk(lifespan) if isinstance(n, ast.Call)}
    assert "check_cookie_secure" in calls


#: ``core/auth_metrics.py``: the closed outcome set of ``studyaio_auth_hardening_total``.
AUTH_HARDENING_OUTCOMES = frozenset(
    {
        "login_dummy_verify",
        "reset_cooldown_suppressed",
        "oauth_signup_refused",
        "oauth_link_refused",
        "admin_mfa_required",
    }
)


def test_floor2_auth_hardening_counter_labels_only_outcome_with_literal_values():
    """No address, user id or provider text can reach the counter's label."""
    from app.core.auth_metrics import AUTH_HARDENING_TOTAL
    from tests.safety._source import app_modules

    assert AUTH_HARDENING_TOTAL._labelnames == ("outcome",)
    used = set()
    for path in app_modules():
        if "AUTH_HARDENING_TOTAL" not in path.read_text(encoding="utf-8"):
            continue
        for node in ast.walk(parse(path)):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "labels"
                and dotted(node.func.value) == "AUTH_HARDENING_TOTAL"
            ):
                continue
            where = f"{path.name}:{node.lineno} {ast.unparse(node)}"
            assert not node.args and [k.arg for k in node.keywords] == ["outcome"], where
            value = node.keywords[0].value
            assert isinstance(value, ast.Constant), f"non-literal outcome: {where}"
            assert value.value in AUTH_HARDENING_OUTCOMES, where
            used.add(value.value)
    assert used == AUTH_HARDENING_OUTCOMES, f"outcomes declared but never counted: {used}"


# ── the OAuth routes face the internet (BETA-REC) ───────────────────────
#
# BETA-07 asked for ``/api/auth/oauth/*`` to stay behind the auth proxy (C3).
# BETA-REC found that the public hostname has no auth proxy, so the OAuth routes
# have been internet-facing all along. The controls that hold are the app's own:
# with no provider configured no flow can start, F3 refuses a new identity in
# ``invite`` mode, and a refusal never says why.


@pytest.mark.parametrize("provider", ["google", "github"])
async def test_betarec_oauth_redirect_refuses_an_unconfigured_provider(provider, no_overrides_left):
    """No client id: 400, no redirect to the provider, no state cookie."""
    from app.api import auth
    from app.core import oauth

    with (
        patch.object(oauth.settings, "google_client_id", ""),
        patch.object(oauth.settings, "github_client_id", ""),
        patch.object(auth, "store_oauth_state", AsyncMock()),
    ):
        async with _client() as client:
            resp = await client.get(f"/api/auth/oauth/{provider}", follow_redirects=False)
    assert resp.status_code == 400
    assert "location" not in resp.headers
    assert "set-cookie" not in resp.headers


async def test_betarec_oauth_callback_refusals_are_indistinguishable(no_overrides_left):
    """The F3 refusal and link-required answer alike, so the callback is no address oracle."""
    from app.api import auth
    from app.core.exceptions import OAuthAccountLinkRequiredError, RegistrationClosedError
    from app.core.oauth import OAuthUserInfo

    info = OAuthUserInfo(
        provider_user_id="pid-1",
        email="someone@example.com",
        name=None,
        avatar_url=None,
        email_verified=True,
    )
    seen = []
    for exc in (RegistrationClosedError(), OAuthAccountLinkRequiredError("linked")):
        with (
            patch.object(auth, "state_matches_cookie", return_value=True),
            patch.object(auth, "validate_oauth_state", AsyncMock(return_value=True)),
            patch.object(auth, "exchange_code_for_token", AsyncMock(return_value="tok")),
            patch.object(auth, "fetch_userinfo", AsyncMock(return_value=info)),
            patch.object(auth.user_service, "create_or_link_oauth", AsyncMock(side_effect=exc)),
        ):
            async with _client() as client:
                resp = await client.get(
                    "/api/auth/oauth/google/callback?code=c&state=s", follow_redirects=False
                )
        # A cleared cookie carries ``expires=<now>``; drop it so a second boundary
        # between the two requests cannot fail the comparison.
        cookies = [re.sub(r"expires=[^;]*; ", "", c) for c in resp.headers.get_list("set-cookie")]
        seen.append((resp.status_code, resp.headers.get("location"), cookies))
    assert seen[0] == seen[1], seen
    assert seen[0][0] == 302, seen[0]
    assert seen[0][1] == "/login?error=oauth_failed", seen[0]
