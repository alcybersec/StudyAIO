"""Tests for scripts/preflight-check.sh.

The script is the last gate before a beta deploy, so its checks are worth
guarding. It is bash, so these run it as a subprocess against generated .env
fixtures and assert on exit code and output.
"""

import base64
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[4] / "scripts" / "preflight-check.sh"


def _script_default(pattern: str) -> str:
    """Read a default value out of the script instead of duplicating it here.

    Two reasons not to inline these literals: a copy here can drift from the
    script it is meant to test, and secret scanners flag a newly-introduced
    credential-shaped string even in a test fixture.
    """
    match = re.search(pattern, SCRIPT.read_text())
    assert match, f"could not find {pattern!r} in {SCRIPT}"
    value = match.group(1)
    # Belt and braces: the capture group is `[^"]+` (one-or-more), so an
    # empty match should be structurally impossible — but if a future edit
    # to the pattern ever allowed one, silently returning "" here would
    # flip every "is the default" test into a false negative.
    assert value, f"{pattern!r} matched but captured an empty string in {SCRIPT}"
    return value


DEFAULT_JWT_SECRET = _script_default(r'"\$JWT_SECRET" == "([^"]+)"')
DEFAULT_DB_PASSWORD = _script_default(r'"\$DB_PASS" == "([^"]+)"')

# A well-formed Fernet key (44 chars url-safe base64), built rather than written
# out so no credential-shaped literal sits in the tree. Not a real secret.
VALID_FERNET_KEY = base64.urlsafe_b64encode(bytes(range(32))).decode()
VALID_FERNET_KEY_2 = base64.urlsafe_b64encode(bytes(range(32, 64))).decode()

BASE_ENV = {
    "SETTINGS_ENCRYPTION_KEY": VALID_FERNET_KEY,
    "JWT_SECRET_KEY": "<test-placeholder>",
    "POSTGRES_PASSWORD": "<test-placeholder>",
    "CORS_ORIGINS": "https://studyaio.example.com",
    "SELF_HOSTED": "false",
    "REGISTRATION_MODE": "invite",
    "SMTP_HOST": "smtp.resend.com",
    "SMTP_FROM_EMAIL": "beta@example.com",
    "COOKIE_SECURE": "true",
    "OPENAPI_ENABLED": "false",
    "GLOBAL_MAX_AI_CALLS_PER_DAY": "300",
    "BACKUP_ENABLED": "true",
}


def _write_env(tmp_path: Path, **overrides) -> Path:
    """Write a .env fixture: BASE_ENV plus overrides. A None value omits a key."""
    values = {**BASE_ENV, **overrides}
    path = tmp_path / ".env"
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items() if v is not None))
    return path


def _write_raw_env(tmp_path: Path, text: str) -> Path:
    """Write a literal .env body verbatim — for fixtures that need quoting
    _write_env can't produce (single- or double-quoted values, comments
    placed outside the quotes), e.g. reproducing
    secret-manager dotenv exports.
    """
    path = tmp_path / ".env"
    path.write_text(text)
    return path


# Same shape as BASE_ENV, but every value is single-quoted — the format
# secret-manager dotenv exports commonly emit.
QUOTED_BASE_ENV = {
    "SETTINGS_ENCRYPTION_KEY": VALID_FERNET_KEY,
    "JWT_SECRET_KEY": "<test-placeholder>",
    "POSTGRES_PASSWORD": "<test-placeholder>",
    "CORS_ORIGINS": "https://studyaio.example.com",
    "SELF_HOSTED": "false",
    "REGISTRATION_MODE": "invite",
    "SMTP_HOST": "smtp.resend.com",
    "SMTP_FROM_EMAIL": "beta@example.com",
    "COOKIE_SECURE": "true",
    "OPENAPI_ENABLED": "false",
    "GLOBAL_MAX_AI_CALLS_PER_DAY": "300",
    "BACKUP_ENABLED": "true",
    "AGENT_BACKEND": "claude_code",
}


def _quoted_env_text(**overrides) -> str:
    """Render QUOTED_BASE_ENV plus overrides as single-quoted KEY='value'
    lines. A None value omits the key. For fixtures needing double quotes or
    a comment outside the quotes, build the literal text by hand instead and
    pass it straight to _write_raw_env.
    """
    values = {**QUOTED_BASE_ENV, **overrides}
    return "".join(f"{k}='{v}'\n" for k, v in values.items() if v is not None)


def _make_login_dir(base: Path, *, token: bool = True, mode: int = 0o700) -> Path:
    """A prepared Claude service-login dir, as setup-claude-login.sh leaves it."""
    d = base / "claude-login"
    d.mkdir()
    for name in ("settings.json", ".credentials.json"):
        (d / name).write_text("{}\n")
        (d / name).chmod(0o600)
    if token:
        (d / "oauth-token").write_text("<test-placeholder>\n")
        (d / "oauth-token").chmod(0o600)
    d.chmod(mode)
    return d


@pytest.fixture
def login_dir(tmp_path) -> Path:
    return _make_login_dir(tmp_path)


@pytest.fixture(autouse=True)
def _default_login_dir(login_dir, monkeypatch):
    """Point the check at a prepared tmp dir so tests never depend on /opt/studyaio."""
    monkeypatch.setenv("STUDYAIO_CLAUDE_LOGIN_DIR", str(login_dir))


def _run(env_file: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    """Run the script against an env file, optionally overriding the process env."""
    process_env = None
    if env:
        process_env = {**os.environ, **env}
    return subprocess.run(
        ["bash", str(SCRIPT), str(env_file)],
        capture_output=True,
        text=True,
        env=process_env,
    )


@pytest.fixture(autouse=True)
def _requires_bash():
    if shutil.which("bash") is None:  # pragma: no cover - CI always has bash
        pytest.skip("bash not available")


class TestSettingsEncryptionKey:
    """SEC-06: startup refuses a missing or malformed key outside single-user mode."""

    def test_valid_key_passes(self, tmp_path):
        result = _run(_write_env(tmp_path))
        assert result.returncode == 0, result.stdout
        assert "SETTINGS_ENCRYPTION_KEY is set (1 key(s)" in result.stdout

    def test_missing_key_is_an_error(self, tmp_path):
        result = _run(_write_env(tmp_path, SETTINGS_ENCRYPTION_KEY=None))
        assert result.returncode == 1
        assert "SETTINGS_ENCRYPTION_KEY is unset" in result.stdout

    def test_malformed_key_is_an_error_and_is_not_echoed(self, tmp_path):
        result = _run(_write_env(tmp_path, SETTINGS_ENCRYPTION_KEY="not-a-fernet-key"))
        assert result.returncode == 1
        assert "SETTINGS_ENCRYPTION_KEY is malformed" in result.stdout
        assert "not-a-fernet-key" not in result.stdout

    def test_rotation_list_passes(self, tmp_path):
        key = f"{VALID_FERNET_KEY},{VALID_FERNET_KEY_2}"
        result = _run(_write_env(tmp_path, SETTINGS_ENCRYPTION_KEY=key))
        assert result.returncode == 0, result.stdout
        assert "2 key(s)" in result.stdout

    def test_one_bad_key_in_a_list_is_an_error(self, tmp_path):
        key = f"{VALID_FERNET_KEY},short"
        result = _run(_write_env(tmp_path, SETTINGS_ENCRYPTION_KEY=key))
        assert result.returncode == 1
        assert "malformed" in result.stdout

    def test_single_user_mode_does_not_require_it(self, tmp_path):
        result = _run(
            _write_env(
                tmp_path,
                SETTINGS_ENCRYPTION_KEY=None,
                SINGLE_USER_MODE="true",
                BIND_HOST="127.0.0.1",
            )
        )
        assert "SETTINGS_ENCRYPTION_KEY" not in result.stdout


class TestProviderCredential:
    """The selected AGENT_BACKEND must have the key it needs."""

    def test_zai_without_a_key_fails(self, tmp_path):
        result = _run(_write_env(tmp_path, AGENT_BACKEND="zai"))
        assert result.returncode == 1
        assert "ZAI_API_KEY" in result.stdout

    def test_zai_with_a_key_passes(self, tmp_path):
        result = _run(_write_env(tmp_path, AGENT_BACKEND="zai", ZAI_API_KEY="<test-placeholder>"))
        assert result.returncode == 0, result.stdout
        assert "AGENT_BACKEND=zai with ZAI_API_KEY set" in result.stdout

    def test_openai_without_a_key_fails(self, tmp_path):
        result = _run(_write_env(tmp_path, AGENT_BACKEND="openai"))
        assert result.returncode == 1
        assert "OPENAI_API_KEY" in result.stdout

    def test_anthropic_api_without_a_key_fails(self, tmp_path):
        result = _run(_write_env(tmp_path, AGENT_BACKEND="anthropic_api"))
        assert result.returncode == 1
        assert "ANTHROPIC_API_KEY" in result.stdout

    def test_claude_code_needs_no_key(self, tmp_path):
        result = _run(_write_env(tmp_path, AGENT_BACKEND="claude_code"))
        assert result.returncode == 0, result.stdout
        assert "dedicated service-login dir" in result.stdout

    def test_ollama_needs_no_key(self, tmp_path):
        result = _run(_write_env(tmp_path, AGENT_BACKEND="ollama"))
        assert result.returncode == 0, result.stdout
        assert "no API key required" in result.stdout

    def test_unset_backend_defaults_to_claude_code(self, tmp_path):
        """An operator who never set AGENT_BACKEND is on the CLI default."""
        result = _run(_write_env(tmp_path, AGENT_BACKEND=None))
        assert result.returncode == 0, result.stdout
        assert "AGENT_BACKEND=claude_code" in result.stdout

    def test_an_unknown_backend_fails(self, tmp_path):
        result = _run(_write_env(tmp_path, AGENT_BACKEND="gpt5-turbo-max"))
        assert result.returncode == 1
        assert "[FAIL]" in result.stdout
        assert "is not one of" in result.stdout

    def test_a_trailing_inline_comment_does_not_break_a_valid_backend(self, tmp_path):
        """.env.example ships AGENT_BACKEND commented out with a trailing
        `# claude_code | anthropic_api | ...` hint; uncommenting it as-is is
        the obvious operator action and must not be read as part of the value.
        """
        result = _run(
            _write_env(
                tmp_path,
                AGENT_BACKEND="claude_code   # claude_code | anthropic_api | openai | zai | ollama",
            )
        )
        assert result.returncode == 0, result.stdout
        assert "AGENT_BACKEND=claude_code" in result.stdout


class TestClaudeLoginDir:
    """The worker's dedicated Claude login dir (R-025/R-026)."""

    def _run_cc(self, tmp_path, login_dir, **env):
        return _run(
            _write_env(tmp_path, AGENT_BACKEND="claude_code"),
            {"STUDYAIO_CLAUDE_LOGIN_DIR": str(login_dir), **env},
        )

    def test_prepared_dir_passes(self, tmp_path, login_dir):
        result = self._run_cc(tmp_path, login_dir)
        assert result.returncode == 0, result.stdout
        assert "oauth-token present" in result.stdout

    def test_missing_dir_fails(self, tmp_path):
        result = self._run_cc(tmp_path, tmp_path / "nope")
        assert result.returncode == 1
        assert "is missing" in result.stdout

    def test_prod_overlay_skips_the_check_even_with_dir_missing(self, tmp_path):
        """The prod overlay runs the slim image: no CLI, no login to validate."""
        result = self._run_cc(
            tmp_path,
            tmp_path / "nope",
            COMPOSE_FILE="docker-compose.yml:docker-compose.prod.yml",
        )
        assert result.returncode == 0, result.stdout
        assert "check skipped" in result.stdout
        assert "is missing" not in result.stdout

    def test_prod_overlay_in_env_file_also_skips(self, tmp_path):
        env = _write_env(
            tmp_path,
            AGENT_BACKEND="claude_code",
            COMPOSE_FILE="docker-compose.yml:docker-compose.prod.yml",
        )
        result = _run(env, {"STUDYAIO_CLAUDE_LOGIN_DIR": str(tmp_path / "nope")})
        assert result.returncode == 0, result.stdout
        assert "check skipped" in result.stdout

    def test_selfhosted_overlay_still_fails_on_missing_dir(self, tmp_path):
        result = self._run_cc(
            tmp_path,
            tmp_path / "nope",
            COMPOSE_FILE="docker-compose.yml:docker-compose.selfhosted.yml",
        )
        assert result.returncode == 1
        assert "is missing" in result.stdout
        assert "check skipped" not in result.stdout

    def test_world_readable_dir_fails(self, tmp_path, login_dir):
        login_dir.chmod(0o755)
        result = self._run_cc(tmp_path, login_dir)
        assert result.returncode == 1
        assert "world-accessible" in result.stdout

    def test_missing_token_fails(self, tmp_path):
        (tmp_path / "x").mkdir()
        d = _make_login_dir(tmp_path / "x", token=False)
        result = self._run_cc(tmp_path, d)
        assert result.returncode == 1
        assert "no oauth-token" in result.stdout

    def test_fallback_credentials_only_warns(self, tmp_path):
        (tmp_path / "x").mkdir()
        d = _make_login_dir(tmp_path / "x", token=False)
        (d / ".credentials.json").write_text('{"k": "v"}\n')
        result = self._run_cc(tmp_path, d)
        assert result.returncode == 0, result.stdout
        assert "fallback" in result.stdout

    @pytest.mark.parametrize("body", ["{ }\n", "\n{\n}\n", " {} "])
    def test_settings_empty_object_any_whitespace_passes(self, tmp_path, login_dir, body):
        (login_dir / "settings.json").write_text(body)
        result = self._run_cc(tmp_path, login_dir)
        assert result.returncode == 0, result.stdout
        assert "settings.json is an empty {}" in result.stdout

    @pytest.mark.parametrize(
        "body", ['{"hooks": {}}', '{"permissions": {"allow": ["Bash"]}}', "", "[]"]
    )
    def test_settings_not_empty_object_fails(self, tmp_path, login_dir, body):
        (login_dir / "settings.json").write_text(body)
        result = self._run_cc(tmp_path, login_dir)
        assert result.returncode == 1
        assert "settings.json" in result.stdout and "not exactly {}" in result.stdout

    def test_settings_missing_fails(self, tmp_path, login_dir):
        (login_dir / "settings.json").unlink()
        result = self._run_cc(tmp_path, login_dir)
        assert result.returncode == 1
        assert "not exactly {}" in result.stdout

    def test_token_not_0600_fails(self, tmp_path, login_dir):
        (login_dir / "oauth-token").chmod(0o644)
        result = self._run_cc(tmp_path, login_dir)
        assert result.returncode == 1
        assert "oauth-token is mode 644" in result.stdout

    def test_dir_that_is_home_claude_fails(self, tmp_path):
        home = tmp_path / "home"
        (home / ".claude").mkdir(parents=True)
        result = self._run_cc(tmp_path, home / ".claude", HOME=str(home))
        assert result.returncode == 1
        assert "dedicated directory" in result.stdout

    def test_dir_that_contains_home_claude_fails(self, tmp_path):
        home = tmp_path / "home"
        (home / ".claude").mkdir(parents=True)
        home.chmod(0o700)
        result = self._run_cc(tmp_path, home, HOME=str(home))
        assert result.returncode == 1
        assert "CONTAINS" in result.stdout


class TestSpendCeiling:
    """SaaS mode without a ceiling is a warning, not an error."""

    def test_warns_when_both_ceilings_are_unset(self, tmp_path):
        result = _run(
            _write_env(
                tmp_path,
                AGENT_BACKEND="zai",
                ZAI_API_KEY="<test-placeholder>",
                GLOBAL_MAX_AI_CALLS_PER_DAY=None,
            )
        )
        assert result.returncode == 0, result.stdout
        assert any("[WARN]" in ln and "GLOBAL_MAX_AI" in ln for ln in result.stdout.splitlines())

    def test_warns_when_both_ceilings_are_zero(self, tmp_path):
        """0 means unlimited, which is the same exposure as unset."""
        result = _run(
            _write_env(
                tmp_path,
                AGENT_BACKEND="zai",
                ZAI_API_KEY="<test-placeholder>",
                GLOBAL_MAX_AI_CALLS_PER_DAY="0",
                GLOBAL_MAX_AI_TOKENS_PER_DAY="0",
            )
        )
        assert result.returncode == 0, result.stdout
        assert "GLOBAL_MAX_AI" in result.stdout

    def test_a_token_ceiling_alone_is_enough(self, tmp_path):
        result = _run(
            _write_env(
                tmp_path,
                AGENT_BACKEND="zai",
                ZAI_API_KEY="<test-placeholder>",
                GLOBAL_MAX_AI_CALLS_PER_DAY="0",
                GLOBAL_MAX_AI_TOKENS_PER_DAY="2000000",
            )
        )
        assert result.returncode == 0, result.stdout
        assert "Spend ceiling set" in result.stdout

    def test_self_hosted_is_not_warned(self, tmp_path):
        """A single-user box paying its own bill needs no ceiling."""
        result = _run(
            _write_env(
                tmp_path,
                SELF_HOSTED="true",
                AGENT_BACKEND="claude_code",
                SMTP_HOST=None,
                SMTP_FROM_EMAIL=None,
                GLOBAL_MAX_AI_CALLS_PER_DAY=None,
            )
        )
        assert result.returncode == 0, result.stdout
        assert "GLOBAL_MAX_AI" not in result.stdout
        assert "Spend ceiling not enforced" in result.stdout

    def test_an_inline_comment_on_zero_still_warns(self, tmp_path):
        """A whitespace-preceded inline comment must not defeat the "0 counts
        as unlimited" comparison — this is the exact failure mode the fix in
        get_val exists to close.
        """
        result = _run(
            _write_env(
                tmp_path,
                AGENT_BACKEND="zai",
                ZAI_API_KEY="<test-placeholder>",
                GLOBAL_MAX_AI_CALLS_PER_DAY="0   # 0 = unlimited",
                GLOBAL_MAX_AI_TOKENS_PER_DAY="0   # 0 = unlimited",
            )
        )
        assert result.returncode == 0, result.stdout
        assert any("[WARN]" in ln and "GLOBAL_MAX_AI" in ln for ln in result.stdout.splitlines())


class TestQuotedValues:
    """Secret-manager dotenv exports single-quote every
    value. get_val must strip both quote styles, or every SaaS-mode branch
    below silently takes the self-hosted path instead.
    """

    def test_self_hosted_false_single_quoted_with_no_smtp_is_a_hard_fail(self, tmp_path):
        """The headline case: SELF_HOSTED='false' must still read as SaaS
        mode, so a missing SMTP config is a [FAIL], not a [WARN].
        """
        text = _quoted_env_text(SMTP_HOST=None, SMTP_FROM_EMAIL=None)
        result = _run(_write_raw_env(tmp_path, text))
        assert any("[FAIL]" in ln and "SMTP" in ln for ln in result.stdout.splitlines())
        assert result.returncode == 1

    def test_self_hosted_false_single_quoted_with_no_ceilings_is_a_warn(self, tmp_path):
        """SaaS mode with both spend ceilings absent must be the
        GLOBAL_MAX_AI [WARN], not the "not enforced (self-hosted...)" [ OK ]
        line that only applies to self-hosted installs.
        """
        text = _quoted_env_text(GLOBAL_MAX_AI_CALLS_PER_DAY=None)
        result = _run(_write_raw_env(tmp_path, text))
        assert any("[WARN]" in ln and "GLOBAL_MAX_AI" in ln for ln in result.stdout.splitlines())
        assert "not enforced (self-hosted" not in result.stdout

    def test_jwt_default_single_quoted_in_saas_mode_is_a_fail(self, tmp_path):
        text = _quoted_env_text(JWT_SECRET_KEY=DEFAULT_JWT_SECRET)
        result = _run(_write_raw_env(tmp_path, text))
        assert any("[FAIL]" in ln and "JWT_SECRET_KEY" in ln for ln in result.stdout.splitlines())
        assert result.returncode == 1

    def test_postgres_password_default_single_quoted_is_a_warn(self, tmp_path):
        text = _quoted_env_text(POSTGRES_PASSWORD=DEFAULT_DB_PASSWORD)
        result = _run(_write_raw_env(tmp_path, text))
        assert any(
            "[WARN]" in ln and "POSTGRES_PASSWORD" in ln for ln in result.stdout.splitlines()
        )

    def test_registration_mode_open_single_quoted_is_recognised_and_warned(self, tmp_path):
        """Before the fix, `cut`+sed left the literal quotes in the value,
        so the case statement fell through to the `*)` branch and reported
        REGISTRATION_MODE as an invalid value instead of recognising 'open'.
        """
        text = _quoted_env_text(REGISTRATION_MODE="open")
        result = _run(_write_raw_env(tmp_path, text))
        assert any(
            "[WARN]" in ln and "REGISTRATION_MODE=open" in ln for ln in result.stdout.splitlines()
        )
        assert "is not one of" not in result.stdout

    def test_double_quoted_self_hosted_false_behaves_like_single_quoted(self, tmp_path):
        """Double quotes must parse the same way as single quotes."""
        text = (
            "JWT_SECRET_KEY='<test-placeholder>'\n"
            "POSTGRES_PASSWORD='<test-placeholder>'\n"
            "CORS_ORIGINS='https://studyaio.example.com'\n"
            'SELF_HOSTED="false"\n'
            "REGISTRATION_MODE='invite'\n"
            "COOKIE_SECURE='true'\n"
            "OPENAPI_ENABLED='false'\n"
            "GLOBAL_MAX_AI_CALLS_PER_DAY='300'\n"
            "AGENT_BACKEND='claude_code'\n"
        )
        result = _run(_write_raw_env(tmp_path, text))
        assert any("[FAIL]" in ln and "SMTP" in ln for ln in result.stdout.splitlines())
        assert result.returncode == 1

    def test_a_hash_inside_quotes_is_kept_as_part_of_the_value(self, tmp_path):
        """A `#` inside quotes is not a comment marker — python-dotenv (and
        now get_val) treats it as literal value content. Must not be
        truncated into something that happens to equal the default, and
        must not leave stray quote/hash fragments in the output.
        """
        text = _quoted_env_text(POSTGRES_PASSWORD="<pl#aceholder>")
        result = _run(_write_raw_env(tmp_path, text))
        assert any(
            "[ OK ]" in ln and "POSTGRES_PASSWORD is set to a custom value" in ln
            for ln in result.stdout.splitlines()
        )
        assert not any(
            "[WARN]" in ln and "POSTGRES_PASSWORD" in ln for ln in result.stdout.splitlines()
        )
        assert "aceholder>'" not in result.stdout
        assert "'<pl" not in result.stdout

    def test_unquoted_inline_comment_still_strips_no_regression(self, tmp_path):
        """Not a new scenario (TestSpendCeiling already covers this) — a
        cheap guard here that the quote-handling rewrite didn't regress the
        unquoted path.
        """
        text = _quoted_env_text(AGENT_BACKEND=None)
        text += (
            "AGENT_BACKEND=claude_code   # claude_code | anthropic_api | openai | zai | ollama\n"
        )
        result = _run(_write_raw_env(tmp_path, text))
        assert any(
            "[ OK ]" in ln and "AGENT_BACKEND=claude_code" in ln
            for ln in result.stdout.splitlines()
        )

    def test_quoted_value_with_trailing_comment_outside_the_quotes(self, tmp_path):
        """A comment placed after the closing quote (not inside it) must
        still be discarded, and the quoted value read correctly.
        """
        text = (
            "JWT_SECRET_KEY='<test-placeholder>'\n"
            "POSTGRES_PASSWORD='<test-placeholder>'\n"
            "CORS_ORIGINS='https://studyaio.example.com'\n"
            "SELF_HOSTED='false'   # SaaS\n"
            "REGISTRATION_MODE='invite'\n"
            "COOKIE_SECURE='true'\n"
            "OPENAPI_ENABLED='false'\n"
            "GLOBAL_MAX_AI_CALLS_PER_DAY='300'\n"
            "AGENT_BACKEND='claude_code'\n"
        )
        result = _run(_write_raw_env(tmp_path, text))
        assert any("[FAIL]" in ln and "SMTP" in ln for ln in result.stdout.splitlines())
        assert result.returncode == 1


class TestPerUserLimitVersusCeiling:
    """A per-user limit close to the instance ceiling does nothing (issue #35)."""

    def test_warns_when_one_user_can_exhaust_the_ceiling(self, tmp_path):
        """200 per user against a 300 ceiling: one user spends everyone's budget."""
        result = _run(
            _write_env(
                tmp_path,
                AGENT_BACKEND="zai",
                ZAI_API_KEY="<test-placeholder>",
                GLOBAL_MAX_AI_CALLS_PER_DAY="300",
                FREE_MAX_AI_CALLS_PER_DAY="200",
            )
        )
        assert result.returncode == 0, result.stdout
        assert any(
            "[WARN]" in ln and "FREE_MAX_AI_CALLS_PER_DAY" in ln
            for ln in result.stdout.splitlines()
        ), result.stdout

    def test_quiet_when_the_ceiling_leaves_room(self, tmp_path):
        result = _run(
            _write_env(
                tmp_path,
                AGENT_BACKEND="zai",
                ZAI_API_KEY="<test-placeholder>",
                GLOBAL_MAX_AI_CALLS_PER_DAY="300",
                FREE_MAX_AI_CALLS_PER_DAY="30",
            )
        )
        assert result.returncode == 0, result.stdout
        assert not any(
            "[WARN]" in ln and "FREE_MAX_AI_CALLS_PER_DAY" in ln
            for ln in result.stdout.splitlines()
        ), result.stdout

    def test_unlimited_per_user_is_not_compared(self, tmp_path):
        """0 means unlimited; dividing by it would be a crash, not a warning."""
        result = _run(
            _write_env(
                tmp_path,
                AGENT_BACKEND="zai",
                ZAI_API_KEY="<test-placeholder>",
                GLOBAL_MAX_AI_CALLS_PER_DAY="300",
                FREE_MAX_AI_CALLS_PER_DAY="0",
            )
        )
        assert result.returncode == 0, result.stdout
        assert "FREE_MAX_AI_CALLS_PER_DAY" not in result.stdout

    def test_unlimited_ceiling_is_not_compared(self, tmp_path):
        result = _run(
            _write_env(
                tmp_path,
                AGENT_BACKEND="zai",
                ZAI_API_KEY="<test-placeholder>",
                GLOBAL_MAX_AI_CALLS_PER_DAY="0",
                FREE_MAX_AI_CALLS_PER_DAY="200",
            )
        )
        assert result.returncode == 0, result.stdout
        assert not any(
            "[WARN]" in ln and "FREE_MAX_AI_CALLS_PER_DAY" in ln
            for ln in result.stdout.splitlines()
        ), result.stdout

    def test_self_hosted_is_not_compared(self, tmp_path):
        """Self-hosted skips per-user quotas, so the ratio is meaningless."""
        result = _run(
            _write_env(
                tmp_path,
                SELF_HOSTED="true",
                AGENT_BACKEND="zai",
                ZAI_API_KEY="<test-placeholder>",
                GLOBAL_MAX_AI_CALLS_PER_DAY="300",
                FREE_MAX_AI_CALLS_PER_DAY="200",
            )
        )
        assert result.returncode == 0, result.stdout
        assert not any(
            "[WARN]" in ln and "FREE_MAX_AI_CALLS_PER_DAY" in ln
            for ln in result.stdout.splitlines()
        ), result.stdout


class TestPerUserProviderOverrides:
    """AGENT_BACKEND is only the default; users may run their own (issue #26)."""

    def test_reports_the_check_as_unperformed_without_a_database(self, tmp_path):
        """The script must say it could not look, rather than implying none exist.

        Silence here is what made #26 hard to see: preflight reported the env
        backend as correct while a user's pipeline ran on something else.
        """
        result = _run(
            _write_env(
                tmp_path,
                AGENT_BACKEND="zai",
                ZAI_API_KEY="<test-placeholder>",
            ),
            env={"PREFLIGHT_DB_CONTAINER": "studyaio-db-does-not-exist"},
        )
        assert result.returncode == 0, result.stdout
        assert "Per-user provider overrides not checked" in result.stdout


class TestMultiLineValues:
    """A quoted value runs to its closing quote, not to the end of the line.

    python-dotenv reads it that way, so a PEM private key or a pretty-printed
    JSON blob is one value spanning several lines. `get_val` read a single
    line, which handed every check below a fragment: not empty, so an "is it
    set?" test passes, and a comparison then fails for a reason that appears
    nowhere in the output (issue #60, item 4).

    Nothing in `.env` is multi-line today. These pin the behaviour for the day
    one is, because the failure is silent when it arrives.
    """

    def test_a_multi_line_value_is_read_whole(self, tmp_path):
        """CORS_ORIGINS is the one check that echoes its value back, so it is
        the one place the truncation is directly observable."""
        text = _quoted_env_text(CORS_ORIGINS=None)
        text += "CORS_ORIGINS='https://first.example.com\nhttps://second.example.com'\n"
        result = _run(_write_raw_env(tmp_path, text))
        assert "https://first.example.com" in result.stdout, result.stdout
        assert "https://second.example.com" in result.stdout, result.stdout

    def test_a_check_reads_the_continuation_lines_not_just_the_first(self, tmp_path):
        """The headline case: truncation gives a *wrong answer*, not an error.

        With `localhost` on the second line of a multi-line CORS_ORIGINS, a
        one-line read sees only the production origin and reports [ OK ] — the
        exact misconfiguration this check exists to catch, waved through.
        """
        text = _quoted_env_text(CORS_ORIGINS=None)
        text += "CORS_ORIGINS='https://studyaio.example.com\nhttp://localhost:3001'\n"
        result = _run(_write_raw_env(tmp_path, text))
        assert any("[WARN]" in ln and "localhost" in ln for ln in result.stdout.splitlines()), (
            result.stdout
        )

    def test_an_early_match_in_a_large_value_is_not_lost_to_sigpipe(self, tmp_path):
        """Deterministic reproduction of the flake the test above showed.

        `echo "$CORS" | grep -q` under `set -o pipefail`: grep exits at its
        first match, echo is killed by SIGPIPE, the pipeline "fails" and the
        localhost warning vanishes. With a tiny value that race is rarely lost;
        a value larger than the pipe buffer (64K) with the match up front loses
        it every time.
        """
        padding = "\n".join(f"https://pad{i}.example.com" for i in range(6000))
        text = _quoted_env_text(CORS_ORIGINS=None)
        text += f"CORS_ORIGINS='http://localhost:3001\n{padding}'\n"
        result = _run(_write_raw_env(tmp_path, text))
        assert any("[WARN]" in ln and "localhost" in ln for ln in result.stdout.splitlines()), (
            result.stdout[-500:]
        )

    def test_keys_after_a_multi_line_value_are_still_read(self, tmp_path):
        """Guards the new reader rather than the old bug.

        Spanning lines makes the reader stateful, and a stateful reader can
        swallow the keys that follow the value it was collecting. Every check
        after the multi-line block must still see its own key.
        """
        text = "PEM_LIKE_VALUE='<test-placeholder-line-1>\n<test-placeholder-line-2>'\n"
        text += _quoted_env_text(SMTP_HOST=None, SMTP_FROM_EMAIL=None)
        result = _run(_write_raw_env(tmp_path, text))
        # SELF_HOSTED, REGISTRATION_MODE and the SMTP pair all sit after the
        # multi-line value; the SMTP [FAIL] needs all of them read correctly.
        assert any("[FAIL]" in ln and "SMTP" in ln for ln in result.stdout.splitlines())
        assert any(
            "[ OK ]" in ln and "REGISTRATION_MODE=invite" in ln for ln in result.stdout.splitlines()
        ), result.stdout

    def test_an_unterminated_quote_does_not_read_as_an_unset_key(self, tmp_path):
        """Also a guard on the new reader, not a reproduction of the old bug.

        A quote that is never closed leaves the line-spanning reader at EOF
        with a half-collected value, and returning "" there would report the
        key as *missing* — sending the operator to look for a line that is
        right there in the file. It prints what it collected instead, so the
        value fails a comparison loudly rather than vanishing.
        """
        text = _quoted_env_text(JWT_SECRET_KEY=None)
        text += "JWT_SECRET_KEY='<test-placeholder-unterminated\n"
        result = _run(_write_raw_env(tmp_path, text))
        assert "JWT_SECRET_KEY is not set" not in result.stdout, result.stdout


class TestBackupEnabledGate:
    """W1-07: a production deployment with the nightly backup off is an error."""

    @staticmethod
    def _lines(result, tag):
        return [ln for ln in result.stdout.splitlines() if tag in ln and "BACKUP_ENABLED" in ln]

    def test_production_without_backup_enabled_is_an_error(self, tmp_path):
        result = _run(_write_env(tmp_path, BACKUP_ENABLED=None))
        assert result.returncode == 1
        assert self._lines(result, "[FAIL]")

    def test_production_with_backup_enabled_false_is_an_error(self, tmp_path):
        result = _run(_write_env(tmp_path, BACKUP_ENABLED="false"))
        assert result.returncode == 1
        assert self._lines(result, "[FAIL]")

    def test_production_with_backup_enabled_true_passes(self, tmp_path):
        result = _run(_write_env(tmp_path))
        assert result.returncode == 0, result.stdout
        assert "BACKUP_ENABLED=true" in result.stdout

    def test_self_hosted_without_backup_enabled_only_warns(self, tmp_path):
        result = _run(_write_env(tmp_path, SELF_HOSTED="true", BACKUP_ENABLED=None))
        assert not self._lines(result, "[FAIL]")
        assert self._lines(result, "[WARN]")
