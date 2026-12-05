"""BETA-07: what the sign-up funnel relies on before it is opened past the auth proxy.

The user chose (2026-12-05) to open the sign-up and sign-in funnel past the auth
proxy so that people invited from the waitlist can register. That makes the app's
own authentication the internet boundary for the first time. The operator path list
and the conditions are in ``docs/security/threat-model.md`` § 5 (2026-12-05, BETA-07).
The route tiers are classified in ``test_beta_public_surface.py`` (``FUNNEL_ROUTES``).

This file pins what is **already true** and must stay true once the funnel is
public, and records the open conditions as strict ``xfail`` pins. Each one turns
into a failure ("XPASS strict") the moment the code fix lands, so ``safety`` has to
look at it and unmark it rather than let the record go stale.

Already true (plain tests):

* every admin power is under ``/api/admin/``, and everything there needs the
  admin role, so the proxy can keep the whole admin API closed with one rule;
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
* the SPA's security headers survive nginx's ``add_header`` inheritance on the
  page that serves ``index.html``.

Open (strict xfail): the login timing oracle, the forgot-password timing oracle,
OAuth sign-up ignoring ``REGISTRATION_MODE``, and admin MFA not enforced in code.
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


# ── the admin API is one proxy rule ─────────────────────────────────────


def test_beta07_every_admin_power_lives_under_api_admin():
    """The proxy keeps ``/api/admin/*`` closed; that must cover every admin power."""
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


def _nginx_blocks(conf: str) -> dict[str, str]:
    blocks = {}
    for match in re.finditer(r"location\s+([^{]+)\{", conf):
        depth, i = 1, match.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(conf[i], 0)
            i += 1
        blocks[match.group(1).strip()] = conf[match.end() : i - 1]
    return blocks


def test_beta07_spa_shell_keeps_its_security_headers():
    """The login page is public: no framing, no token in a cross-origin Referer.

    nginx drops every server-level ``add_header`` in a location that declares its
    own, so the location serving ``index.html`` must declare none.
    """
    conf = NGINX_CONF.read_text(encoding="utf-8")
    server_level = conf.split("location", 1)[0]
    assert re.search(r'add_header X-Frame-Options "DENY" always;', server_level)
    assert "frame-ancestors 'none'" in server_level
    assert re.search(r'add_header Referrer-Policy "strict-origin-when-cross-origin"', server_level)
    assert "form-action 'self'" in server_level
    spa = _nginx_blocks(conf).get("/")
    assert spa is not None and "try_files" in spa, "the SPA fallback location moved"
    assert "add_header" not in spa, "location / would drop the server-level security headers"


# ── open conditions (strict xfail until fixed) ──────────────────────────


@pytest.mark.xfail(
    strict=True,
    reason="BETA-07 F1 (backend): an unknown address skips the Argon2 verify, so login "
    "timing tells a stranger which addresses have accounts",
)
async def test_beta07_login_costs_one_password_verify_whatever_the_address():
    from app.core.exceptions import AuthenticationError
    from app.services import user_service

    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    session = AsyncMock()
    session.execute.return_value = result
    with patch.object(user_service, "verify_password", MagicMock(return_value=False)) as verify:
        with pytest.raises(AuthenticationError):
            await user_service.authenticate_user(session, "nobody@example.com", "pw")
    assert verify.call_count == 1


@pytest.mark.xfail(
    strict=True,
    reason="BETA-07 F2 (backend): forgot-password awaits the SMTP send inline for a known "
    "address only, so response time tells a stranger which addresses have accounts",
)
def test_beta07_forgot_password_does_not_send_mail_inline():
    func = _function(parse(AUTH_API), "forgot_password")
    inline = [
        ast.unparse(n)
        for n in ast.walk(func)
        if isinstance(n, ast.Await) and "deliver_password_reset" in ast.unparse(n)
    ]
    assert not inline, inline


@pytest.mark.xfail(
    strict=True,
    reason="BETA-07 F3 (backend): the OAuth callback creates a new user whatever "
    "REGISTRATION_MODE says, so OAuth is an open sign-up door on an invite-only instance",
)
def test_beta07_oauth_sign_up_respects_registration_mode():
    sources = ast.unparse(_function(parse(AUTH_API), "oauth_callback")) + ast.unparse(
        _function(parse(USER_SERVICE), "create_or_link_oauth")
    )
    assert "registration_mode" in sources


@pytest.mark.xfail(
    strict=True,
    reason="BETA-07 F4 (backend, advisory while /api/admin/* stays behind the proxy): "
    "require_role('admin') does not require MFA",
)
def test_beta07_admin_role_requires_mfa():
    assert "mfa_enabled" in ast.unparse(_function(parse(DEPS), "require_role"))
