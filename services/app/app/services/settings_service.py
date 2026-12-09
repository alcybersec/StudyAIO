"""Settings service — DB-backed per-user configuration with env defaults.

Settings are stored per-user in the `user_settings` table (JSONB).
When a user has no stored setting for a key, the environment-based
default from `app.config.settings` is used.

For pipeline tasks (synchronous context without a DB session),
`get_effective_setting()` falls back to env defaults only.

Provider selection has two shapes, and the difference is a security boundary:

* ``studyaio`` — "StudyAIO provided". The instance's own backend and
  credentials, configured through the environment/secret store and never
  readable through this API. This is the default for every account.
* any other backend — the user's own provider. Their credential is the only
  one used; the instance credential is never inherited. That inheritance was
  the root of issue #30, where every authenticated account could read (and
  spend) the operator's key.

Credentials are therefore write-only: `get_user_settings` returns
``<key>_configured`` booleans, never values.
"""

import asyncio
import json
import shutil
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core import secret_box
from app.core.ai_settings import (  # noqa: F401  (re-exported for existing importers)
    BACKEND_REQUIRED_KEY,
    STUDYAIO_BACKEND,
    _defaults,
    get_effective_setting,
)
from app.core.clock import valid_timezone
from app.core.url_safety import UnsafeURLError, validate_outbound_url
from app.core.utils import generate_id
from app.models.user_settings import UserSettings

#: Zone used when a user has stored none (matches the column default).
_DEFAULT_TIMEZONE = "UTC"

logger = structlog.get_logger()

# Keys that can be modified via the settings API
ALLOWED_KEYS = {
    "agent_backend",
    "anthropic_api_key",
    "openai_api_key",
    "openai_model",
    "zai_api_key",
    "zai_model",
    "zai_base_url",
    "ollama_base_url",
    "ollama_model",
    "claude_cli_credentials",
    "classification_confidence_threshold",
    "flashcard_count_per_week",
    "quiz_question_count_per_week",
    "chunk_size_tokens",
    "chunk_overlap_tokens",
    "max_upload_size_mb",
}

#: Operator-only (SEC-01, GL#11). `claude_code_path` is the executable the
#: worker runs; `claude_model` rides with it. They come from the environment
#: (`CLAUDE_CODE_PATH`, `CLAUDE_MODEL`) and never from a user's stored row: a
#: PUT naming one is rejected, and a value stored before this rule is ignored
#: on every read path. Do not add them back to ALLOWED_KEYS.
OPERATOR_ONLY_KEYS = frozenset({"claude_code_path", "claude_model"})

#: Endpoints the worker will fetch on a user's behalf (SEC-03, GL#14). When the
#: deployment is not self-hosted they are operator-only like the keys above;
#: when it is, they must be public http(s) URLs (`core.url_safety`), checked at
#: PUT time and again whenever a stored value is turned into an agent config.
USER_URL_KEYS = frozenset({"zai_base_url", "ollama_base_url"})

VALID_MODELS = {"opus", "sonnet", "haiku"}

#: Interface languages the app ships translations for, as BCP-47 short tags.
#: An unknown tag is rejected rather than stored: a typo would otherwise
#: reach a prompt as "Write in xx".
SUPPORTED_LANGUAGES = {"en", "ru"}

#: What the app is authored in. Content is generated in this language unless
#: a user asks for another *and* opts their study material in.
DEFAULT_LANGUAGE = "en"

VALID_BACKENDS = {STUDYAIO_BACKEND, "claude_code", "anthropic_api", "openai", "zai", "ollama"}

#: Deliberately absent from ALLOWED_KEYS: `embedding_backend`. It is instance-wide
#: (`EMBEDDING_BACKEND`), read by `agents.embeddings.get_embedding_provider`, and
#: must not come back here as a per-user choice — issue #32. All of a deployment's
#: vectors share one `vector(384)` column and are only comparable when one model
#: produced them, so a per-user encoder needs a provenance column, a model-scoped
#: filter on every similarity query, and a re-index pipeline before the selection
#: means anything. Until that exists, offering the choice promises what it cannot
#: honour: the old dropdown let a user pick OpenAI, which was then called and
#: billed for vectors pgvector refused to store.

#: Never returned by the API. Written only, and only by the owning user.
SECRET_KEYS = frozenset(
    {
        "anthropic_api_key",
        "openai_api_key",
        "zai_api_key",
        "claude_cli_credentials",
    }
)

#: Resolved from the user's own settings only — never from instance defaults.
USER_ONLY_KEYS = frozenset(SECRET_KEYS | {"ollama_base_url"})

# Validation rules: (type, min, max)
_VALIDATORS: dict[str, tuple[type, Any, Any]] = {
    "agent_backend": (str, None, None),
    "anthropic_api_key": (str, None, None),
    "claude_cli_credentials": (str, None, None),
    "openai_api_key": (str, None, None),
    "openai_model": (str, None, None),
    "zai_api_key": (str, None, None),
    "zai_model": (str, None, None),
    "zai_base_url": (str, None, None),
    "ollama_base_url": (str, None, None),
    "ollama_model": (str, None, None),
    "classification_confidence_threshold": (float, 0.0, 1.0),
    "flashcard_count_per_week": (int, 1, 100),
    "quiz_question_count_per_week": (int, 1, 100),
    "chunk_size_tokens": (int, 50, 248),
    "chunk_overlap_tokens": (int, 0, 124),
    "max_upload_size_mb": (int, 1, 1000),
}


_CLI_MISSING_REASON = (
    "the Claude Code backend is unavailable: this image was built without the Claude Code CLI."
)


def claude_code_availability() -> tuple[bool, str | None]:
    """Whether the Claude Code backend may be chosen on this deployment.

    Asks the adapter's own `claude_cli_unavailable_reason()`, which reads
    ``SINGLE_USER_MODE`` (via settings), ``CLAUDE_CLI_SHARED_UID_ACCEPTED``,
    ``CLAUDE_CLI_UID`` and the process euid. That is the *API* process's view.
    The worker's refusal (`ensure_claude_cli_spawnable`) stays authoritative; this
    answer is only right when both read the same inputs, i.e. the API and the AI
    pool share the same env file and run as the same user (the compose stacks run
    both as the image's ``studyaio``, uid 999). It never spawns anything and never
    calls `get_agent`. The binary check is a `shutil.which` lookup of
    ``claude_code_path`` (a PATH name or an absolute path to an executable), so a
    slim image built without the CLI reports unavailable instead of failing later.

    Returns:
        ``(available, reason)``; ``reason`` is secret-free and None when available.
    """
    from app.agents.claude_code import claude_cli_unavailable_reason  # lazy: heavy module

    reason = claude_cli_unavailable_reason()
    if reason is None and shutil.which(str(get_effective_setting("claude_code_path"))) is None:
        reason = _CLI_MISSING_REASON
    return reason is None, reason


def validate_setting(key: str, value: Any) -> Any:
    """Validate a single setting key/value.

    Args:
        key: Setting key name.
        value: Proposed value.

    Returns:
        Coerced value.

    Raises:
        ValueError: If key is unknown or value is invalid.
    """
    if key in OPERATOR_ONLY_KEYS:
        raise ValueError(f"{key} is configured by the operator and cannot be changed")
    if key not in ALLOWED_KEYS:
        raise ValueError(f"Unknown setting: {key}")
    if key in USER_URL_KEYS:
        if not settings.self_hosted:
            raise ValueError(f"{key} is configured by the operator and cannot be changed")
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{key} must be a non-empty string")
        try:
            return validate_outbound_url(value)
        except UnsafeURLError as e:
            raise ValueError(f"{key}: {e}") from e

    expected_type, min_val, max_val = _VALIDATORS[key]

    if key == "agent_backend":
        if value not in VALID_BACKENDS:
            raise ValueError(
                f"agent_backend must be one of {sorted(VALID_BACKENDS)}, got '{value}'"
            )
        return value

    if key == "claude_cli_credentials":
        if not isinstance(value, str):
            raise ValueError("claude_cli_credentials must be a JSON string")
        value = value.strip()
        if not value:
            return ""  # Allow clearing
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as e:
            raise ValueError(f"claude_cli_credentials must be valid JSON: {e}") from e
        if not isinstance(parsed, dict):
            raise ValueError("claude_cli_credentials must be a JSON object")
        oauth = parsed.get("claudeAiOauth", {})
        if not oauth.get("accessToken") or not oauth.get("refreshToken"):
            raise ValueError(
                "claude_cli_credentials must contain claudeAiOauth.accessToken "
                "and claudeAiOauth.refreshToken"
            )
        return value

    if key == "anthropic_api_key":
        if not isinstance(value, str):
            raise ValueError("anthropic_api_key must be a string")
        return value.strip()

    if key == "openai_api_key":
        if not isinstance(value, str):
            raise ValueError("openai_api_key must be a string")
        return value.strip()

    if key == "openai_model":
        if not isinstance(value, str) or not value.strip():
            raise ValueError("openai_model must be a non-empty string")
        return value.strip()

    if key == "ollama_model":
        if not isinstance(value, str) or not value.strip():
            raise ValueError("ollama_model must be a non-empty string")
        return value.strip()

    # Numeric types
    if expected_type is float:
        try:
            value = float(value)
        except (TypeError, ValueError) as e:
            raise ValueError(f"{key} must be a number") from e
        if min_val is not None and value < min_val:
            raise ValueError(f"{key} must be >= {min_val}")
        if max_val is not None and value > max_val:
            raise ValueError(f"{key} must be <= {max_val}")
        return value

    if expected_type is int:
        if isinstance(value, float) and not value.is_integer():
            raise ValueError(f"{key} must be an integer")
        try:
            value = int(value)
        except (TypeError, ValueError) as e:
            raise ValueError(f"{key} must be an integer") from e
        if min_val is not None and value < min_val:
            raise ValueError(f"{key} must be >= {min_val}")
        if max_val is not None and value > max_val:
            raise ValueError(f"{key} must be <= {max_val}")
        return value

    return value


async def _get_or_create_user_settings(session: AsyncSession, user_id: str) -> UserSettings:
    """Get existing UserSettings or create with defaults.

    Args:
        session: Database session.
        user_id: User UUID.

    Returns:
        UserSettings instance.
    """
    result = await session.execute(select(UserSettings).where(UserSettings.user_id == user_id))
    user_settings = result.scalar_one_or_none()
    if user_settings:
        return user_settings

    user_settings = UserSettings(
        id=generate_id(),
        user_id=user_id,
        settings_json={},
        theme="system",
    )
    session.add(user_settings)
    await session.flush()
    logger.info("user_settings_created", user_id=user_id)
    return user_settings


REDACTED = "[redacted]"
_MIN_SECRET_LEN = 6


def strip_secret_keys(settings_json: dict[str, Any] | None) -> dict[str, Any]:
    """Return a copy of a ``settings_json`` blob without any credential key.

    Args:
        settings_json: Stored per-user overrides.

    Returns:
        The blob minus every key in ``SECRET_KEYS``.
    """
    return {k: v for k, v in (settings_json or {}).items() if k not in SECRET_KEYS}


def _string_leaves(value: Any) -> list[str]:
    """Collect every string inside a (possibly JSON-encoded) credential value."""
    if isinstance(value, str):
        leaves = [value]
        try:
            decoded = json.loads(value)
        except ValueError:
            return leaves
        if isinstance(decoded, (dict, list)):
            leaves.extend(_string_leaves(decoded))
        return leaves
    if isinstance(value, dict):
        return [leaf for v in value.values() for leaf in _string_leaves(v)]
    if isinstance(value, list):
        return [leaf for v in value for leaf in _string_leaves(v)]
    return []


async def redact_user_secrets(session: AsyncSession, user_id: str, text: str) -> str:
    """Remove this user's stored credential values (and the instance's) from ``text``.

    Provider SDK errors can echo the key that was sent. Anything about to be
    logged or returned from a provider failure goes through here first.

    Args:
        session: Database session.
        user_id: The user whose stored credentials to scrub.
        text: Message to scrub.

    Returns:
        ``text`` with each credential value, and each string inside a JSON
        credential, replaced by ``[redacted]``.
    """
    result = await session.execute(select(UserSettings).where(UserSettings.user_id == user_id))
    row = result.scalar_one_or_none()
    stored = (row.settings_json or {}) if row else {}
    values: list[str] = []
    for key in SECRET_KEYS:
        values.extend(_string_leaves(_plain_secret(stored.get(key), key)))
    for env_secret in (
        settings.anthropic_api_key,
        settings.openai_api_key,
        settings.zai_api_key,
    ):
        values.append(env_secret.get_secret_value())
    # Longest first so a value containing another is fully removed.
    for value in sorted({v for v in values if len(v) >= _MIN_SECRET_LEN}, key=len, reverse=True):
        text = text.replace(value, REDACTED)
    return text


async def redacted_error(session: AsyncSession, user_id: str, exc: BaseException) -> str:
    """Render ``exc`` as text that is safe to log or return.

    Args:
        session: Database session.
        user_id: The user whose stored credentials to scrub.
        exc: The provider failure.

    Returns:
        ``str(exc)`` with credential values removed. If the scrub itself
        fails the text is withheld entirely rather than risk echoing a key.
    """
    try:
        return await redact_user_secrets(session, user_id, str(exc))
    except Exception:
        return f"{type(exc).__name__} (details withheld)"


def _plain_secret(value: Any, key: str) -> str:
    """Decrypt one stored credential, or "" if it cannot be trusted.

    Args:
        value: The stored value (ciphertext, legacy plaintext, or empty).
        key: Setting name, for the log line only.

    Returns:
        The plaintext; "" when empty or when decryption fails. The failure is
        logged without any value.
    """
    if not value or not isinstance(value, str):
        return ""
    try:
        return secret_box.decrypt(value)
    except secret_box.SecretDecryptError:
        logger.warning("user_secret_undecryptable", key=key)
        return ""


def _reencrypt_legacy(row: UserSettings | None) -> None:
    """Encrypt, in place, any credential still stored as plaintext (or under a retired key).

    Called from the agent-config read paths so a legacy row is rewritten the
    first time it is used. Only the owner's own row is touched. The change is
    flushed with the caller's transaction, not committed here.

    Args:
        row: The user's settings row, or None.
    """
    if row is None or not secret_box.is_configured():
        return
    stored = row.settings_json or {}
    updated = dict(stored)
    for key in SECRET_KEYS:
        value = stored.get(key)
        if not value or not isinstance(value, str):
            continue
        if not secret_box.is_encrypted(value):
            updated[key] = secret_box.encrypt(value)
        elif secret_box.needs_rotation(value):
            plain = _plain_secret(value, key)
            if plain:
                updated[key] = secret_box.encrypt(plain)
    if updated != stored:
        row.settings_json = updated
        logger.info("user_secrets_reencrypted", user_id=getattr(row, "user_id", None))


def _stored_url(overrides: dict[str, Any], key: str) -> str:
    """Return a stored user URL if it may still be used, else "".

    Not self-hosted: the user's value is never used. Self-hosted: it is
    re-validated now, so a row written before the rule, or a hostname whose DNS
    has since moved to a private range, is dropped rather than trusted.

    Args:
        overrides: The user's stored `settings_json`.
        key: One of `USER_URL_KEYS`.

    Returns:
        The usable URL, or "" meaning "no user value".
    """
    value = overrides.get(key)
    if not value or not settings.self_hosted:
        return ""
    try:
        return validate_outbound_url(str(value))
    except UnsafeURLError:
        logger.warning("stored_user_url_rejected", key=key)
        return ""


def _public_view(overrides: dict[str, Any]) -> dict[str, Any]:
    """Build the credential-free settings view for a set of user overrides.

    Secrets collapse to `<key>_configured` booleans reflecting whether *this
    user* stored one. The instance credential is never represented at all, so
    there is nothing for a response to leak.

    Args:
        overrides: The user's stored `settings_json`.

    Returns:
        Dict of readable settings plus the `*_configured` flags.
    """
    merged = {k: v for k, v in _defaults().items() if k not in SECRET_KEYS}

    for key in ALLOWED_KEYS - SECRET_KEYS - USER_ONLY_KEYS - USER_URL_KEYS:
        if key in overrides:
            merged[key] = overrides[key]

    # zai_base_url falls back to the instance's endpoint when the user has none.
    merged["zai_base_url"] = _stored_url(overrides, "zai_base_url") or merged.get(
        "zai_base_url", ""
    )

    # An explicitly chosen provider is entirely the user's own, so these
    # show what they stored rather than what the instance is configured with.
    for key in USER_ONLY_KEYS - SECRET_KEYS:
        merged[key] = (
            _stored_url(overrides, key) if key in USER_URL_KEYS else overrides.get(key, "")
        )

    # Everyone defaults to "StudyAIO provided", whatever the instance backend is.
    merged["agent_backend"] = overrides.get("agent_backend", STUDYAIO_BACKEND)
    if merged["agent_backend"] not in VALID_BACKENDS:
        merged["agent_backend"] = STUDYAIO_BACKEND

    for key in SECRET_KEYS:
        merged[f"{key}_configured"] = bool(str(overrides.get(key) or "").strip())

    return merged


async def get_user_settings(session: AsyncSession, user_id: str) -> dict[str, Any]:
    """Get the readable settings for a user — no credential values.

    Args:
        session: Database session.
        user_id: User UUID.

    Returns:
        Dict of all readable settings plus `*_configured` booleans.
    """
    user_settings = await _get_or_create_user_settings(session, user_id)
    merged = _public_view(user_settings.settings_json or {})
    # Include theme and dashboard_layout
    merged["theme"] = user_settings.theme
    merged["claude_code_available"], merged["claude_code_unavailable_reason"] = (
        claude_code_availability()
    )
    merged["language"] = user_settings.language
    merged["content_language"] = user_settings.content_language
    merged["timezone"] = getattr(user_settings, "timezone", None) or _DEFAULT_TIMEZONE
    # getattr: tolerant of lightweight settings stand-ins; the column defaults to False
    merged["leaderboard_opt_in"] = bool(getattr(user_settings, "leaderboard_opt_in", False))
    merged["dashboard_layout"] = user_settings.dashboard_layout
    return merged


async def update_user_settings(
    session: AsyncSession, user_id: str, updates: dict[str, Any]
) -> dict[str, Any]:
    """Validate and persist per-user setting updates.

    Args:
        session: Database session.
        user_id: User UUID.
        updates: Dict of key/value pairs to update.

    Returns:
        Full merged settings after update.

    Raises:
        ValueError: If any key or value is invalid.
    """
    updates = dict(updates)

    # Handle special non-settings-json keys
    theme = updates.pop("theme", None)
    language = updates.pop("language", None)
    content_language = updates.pop("content_language", None)
    timezone = updates.pop("timezone", None)
    leaderboard_opt_in = updates.pop("leaderboard_opt_in", None)
    dashboard_layout = updates.pop("dashboard_layout", None)
    clear_secrets = updates.pop("clear_secrets", None) or []

    # A credential is write-only, so the UI cannot echo the stored value back
    # on the next save. An empty submission therefore has to mean "leave it
    # alone" — otherwise every unrelated edit would wipe the stored key.
    # Removing one is an explicit act: `clear_secrets`.
    for key in SECRET_KEYS:
        if key in updates and not str(updates[key] or "").strip():
            del updates[key]

    for key in clear_secrets:
        if key not in SECRET_KEYS:
            raise ValueError(f"clear_secrets may only name a credential, got '{key}'")

    # Validate remaining settings
    validated: dict[str, Any] = {}
    for key, value in updates.items():
        if key in USER_URL_KEYS:
            # Resolves DNS (blocking); keep it off the event loop.
            validated[key] = await asyncio.to_thread(validate_setting, key, value)
        else:
            validated[key] = validate_setting(key, value)

    user_settings = await _get_or_create_user_settings(session, user_id)

    # SEC-006 option F: refuse a *new* choice of a backend that cannot run. A
    # stored claude_code is left alone (re-submitting it is not a change).
    if validated.get("agent_backend") == "claude_code" and (
        (user_settings.settings_json or {}).get("agent_backend") != "claude_code"
    ):
        available, reason = claude_code_availability()
        if not available:
            raise ValueError(reason)

    # Credentials are encrypted before they touch the row (SEC-06).
    for key in SECRET_KEYS & validated.keys():
        try:
            validated[key] = secret_box.encrypt(validated[key])
        except secret_box.SecretBoxError as e:
            raise ValueError(f"{key} cannot be stored: {e}") from e

    # Update settings_json
    if validated or clear_secrets:
        current = dict(user_settings.settings_json or {})
        current.update(validated)
        for key in clear_secrets:
            current.pop(key, None)
        user_settings.settings_json = current

    # Update theme
    if theme is not None:
        if theme not in ("light", "dark", "system"):
            raise ValueError("theme must be one of: light, dark, system")
        user_settings.theme = theme

    # Update language
    if language is not None:
        if language not in SUPPORTED_LANGUAGES:
            raise ValueError(
                f"language must be one of {sorted(SUPPORTED_LANGUAGES)}, got '{language}'"
            )
        user_settings.language = language

    if timezone is not None:
        if not valid_timezone(timezone):
            raise ValueError(f"timezone must be a valid IANA time zone name, got '{timezone}'")
        user_settings.timezone = timezone

    if content_language is not None:
        if not isinstance(content_language, bool):
            raise ValueError("content_language must be a boolean")
        user_settings.content_language = content_language

    if leaderboard_opt_in is not None:
        if not isinstance(leaderboard_opt_in, bool):
            raise ValueError("leaderboard_opt_in must be a boolean")
        user_settings.leaderboard_opt_in = leaderboard_opt_in

    # Update dashboard layout
    if dashboard_layout is not None:
        user_settings.dashboard_layout = dashboard_layout

    user_settings.updated_at = datetime.now(UTC)
    await session.commit()
    logger.info(
        "user_settings_updated",
        user_id=user_id,
        keys=sorted(validated.keys()),
        cleared=sorted(clear_secrets),
    )

    return await get_user_settings(session, user_id)


async def get_effective_setting_async(session: AsyncSession, user_id: str, key: str) -> Any:
    """Get the effective value of a single readable setting for a user.

    Credentials are not readable here: this reads the public view, so a secret
    key returns None rather than a value.

    Args:
        session: Database session.
        user_id: User UUID.
        key: Setting key name.

    Returns:
        The effective value (user override > env default).
    """
    all_settings = await get_user_settings(session, user_id)
    return all_settings.get(key, getattr(settings, key, None))


# ── User agent config helper ──────────────────────────────────────────


# Keys relevant to AI agent configuration
_AGENT_CONFIG_KEYS = {
    "agent_backend",
    "anthropic_api_key",
    "openai_api_key",
    "openai_model",
    "zai_api_key",
    "zai_model",
    "zai_base_url",
    "ollama_base_url",
    "ollama_model",
    "claude_cli_credentials",
}


async def _get_row(session: AsyncSession, user_id: str) -> UserSettings | None:
    """Read a user's settings row without creating one.

    Args:
        session: Database session.
        user_id: User UUID.

    Returns:
        The row, or None if the user has never saved a setting.
    """
    result = await session.execute(select(UserSettings).where(UserSettings.user_id == user_id))
    return result.scalar_one_or_none()


async def get_user_timezone(session: AsyncSession, user_id: str) -> str:
    """Get the IANA time zone a user's "today" is computed in.

    Look this up once per request and pass it down; do not call it in a loop.

    Args:
        session: Database session.
        user_id: User UUID.

    Returns:
        The stored zone, or "UTC" when the user has no settings row.
    """
    row = await _get_row(session, user_id)
    return (getattr(row, "timezone", None) if row else None) or _DEFAULT_TIMEZONE


async def _get_overrides(session: AsyncSession, user_id: str) -> dict[str, Any]:
    """Read a user's stored settings without creating a row.

    Args:
        session: Database session.
        user_id: User UUID.

    Returns:
        The stored `settings_json`, or an empty dict.
    """
    row = await _get_row(session, user_id)
    if not row:
        return {}
    return row.settings_json or {}


def resolve_backend(overrides: dict[str, Any]) -> str:
    """Resolve which provider a set of overrides selects.

    Args:
        overrides: The user's stored `settings_json`.

    Returns:
        A backend name; `STUDYAIO_BACKEND` when nothing valid is selected.
    """
    backend = overrides.get("agent_backend") or STUDYAIO_BACKEND
    if backend not in VALID_BACKENDS:
        return STUDYAIO_BACKEND
    return backend


async def uses_instance_provider(session: AsyncSession, user_id: str) -> bool:
    """Whether this user's AI spend lands on the operator's credentials.

    The global daily ceiling exists to bound the operator's bill, so it is
    scoped to exactly the users this returns True for. A user on their own key
    costs the operator nothing and is therefore exempt — their per-tier limits
    still apply, as abuse control.

    Args:
        session: Database session.
        user_id: User UUID.

    Returns:
        True when the user is on "StudyAIO provided".
    """
    overrides = await _get_overrides(session, user_id)
    return resolve_backend(overrides) == STUDYAIO_BACKEND


def _output_language_from_row(row: UserSettings | None) -> str | None:
    """Resolve the content language from a settings row.

    Args:
        row: The user's settings row, or None.

    Returns:
        A supported language tag, or None for English / content translation off.
    """
    if not row or not row.content_language:
        return None

    language = row.language or DEFAULT_LANGUAGE
    if language == DEFAULT_LANGUAGE or language not in SUPPORTED_LANGUAGES:
        return None
    return language


async def get_user_output_language(session: AsyncSession, user_id: str) -> str | None:
    """Get the language AI-generated content should be written in, if not English.

    Returns a tag only when the user both chose a non-default language *and*
    opted their study material in, so call sites never have to know the toggle
    exists: `None` means "write it the way you always have".

    This is deliberately not part of `get_user_agent_config`, which returns
    `None` for every user on instance credentials (issue #30). A language
    preference is not a credential, and riding inside that dict would have
    delivered it only to the minority running their own API keys.

    Args:
        session: Database session.
        user_id: User UUID.

    Returns:
        A supported language tag, or None for English / content translation off.
    """
    return _output_language_from_row(await _get_row(session, user_id))


async def get_user_ai_context(
    session: AsyncSession, user_id: str
) -> tuple[dict[str, Any] | None, str | None]:
    """Get a user's provider config and content language in one query.

    Both live on the same `user_settings` row, and every AI call site needs
    both, so reading them separately would double the queries on the hot path
    for no gain.

    Args:
        session: Database session.
        user_id: User UUID.

    Returns:
        `(agent config or None, language tag or None)` — as
        `get_user_agent_config` and `get_user_output_language` respectively.
    """
    row = await _get_row(session, user_id)
    _reencrypt_legacy(row)
    overrides = (row.settings_json or {}) if row else {}
    return _agent_config_from_overrides(overrides), _output_language_from_row(row)


async def get_user_agent_config(session: AsyncSession, user_id: str) -> dict[str, Any] | None:
    """Get the AI config for a user, or None to mean "use the instance".

    Used by pipeline stages and API endpoints to pass per-user credentials to
    the agent factory.

    A returned config never contains an instance credential. `USER_ONLY_KEYS`
    come from the user's own settings or not at all — the factory then refuses
    a selection with nothing behind it rather than quietly spending the
    operator's key, which is what issue #30 was.

    Args:
        session: Database session.
        user_id: User UUID.

    Returns:
        Dict of AI settings when the user runs their own provider; None when
        they are on "StudyAIO provided".
    """
    row = await _get_row(session, user_id)
    _reencrypt_legacy(row)
    return _agent_config_from_overrides((row.settings_json or {}) if row else {})


def _agent_config_from_overrides(overrides: dict[str, Any]) -> dict[str, Any] | None:
    """Build the agent config for a set of stored overrides.

    Args:
        overrides: The user's stored `settings_json`.

    Returns:
        Dict of AI settings when the user runs their own provider; None when
        they are on "StudyAIO provided". Credentials are decrypted here and
        nowhere else.
    """
    backend = resolve_backend(overrides)
    if backend == STUDYAIO_BACKEND:
        return None

    defaults = _defaults()
    config: dict[str, Any] = {}
    for key in _AGENT_CONFIG_KEYS:
        if key in USER_URL_KEYS:
            config[key] = _stored_url(overrides, key)
        elif key in SECRET_KEYS:
            config[key] = _plain_secret(overrides.get(key), key)
        elif key in USER_ONLY_KEYS:
            config[key] = overrides.get(key, "")
        else:
            config[key] = overrides.get(key, defaults.get(key, ""))
    config["agent_backend"] = backend
    return config


# ── Sync fallback for pipeline consumers ──────────────────────────────


# ── Backward compatibility ────────────────────────────────────────────
# These sync functions are kept for existing code that hasn't been
# migrated to async per-user settings yet.


def get_all_settings() -> dict[str, Any]:
    """Get merged settings using env defaults only (sync, no user context).

    Returns:
        Dict of all configurable settings with default values.
    """
    return _defaults()


def update_settings(updates: dict[str, Any]) -> dict[str, Any]:
    """Validate settings (sync, no persistence — backward compat).

    Args:
        updates: Dict of key/value pairs to validate.

    Returns:
        Full defaults (updates are validated but not persisted in sync mode).

    Raises:
        ValueError: If any key or value is invalid.
    """
    for key, value in updates.items():
        validate_setting(key, value)
    # In sync mode without DB, just return defaults
    # The API layer should use the async version
    return _defaults()
