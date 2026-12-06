"""Application configuration loaded from environment variables."""

import re

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings

_TELEGRAM_SECRET_RE = re.compile(r"[A-Za-z0-9_-]{32,256}")


class Settings(BaseSettings):
    """StudyAIO application settings."""

    # Database
    database_url: str = "postgresql+asyncpg://studyaio:studyaio@db:5432/studyaio"
    database_url_sync: str = "postgresql://studyaio:studyaio@db:5432/studyaio"
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_pool_recycle: int = 1800  # 30 minutes
    #: Seconds asyncpg waits to establish a connection. Its own default is 60,
    #: which means an unreachable database hangs every request for a full minute
    #: before failing — long enough to look like a deadlock rather than an
    #: outage. Same reasoning as `redis_socket_timeout` below.
    db_connect_timeout: float = 10.0

    # Redis
    redis_url: str = "redis://redis:6379/0"

    # Public origin of the frontend. Used to build links that are emailed to
    # users (password reset, and any future magic link), so it must be the URL
    # the user's browser can reach — not the container hostname.
    app_base_url: str = "http://localhost:3001"

    # File storage
    data_dir: str = "/app/data"
    storage_backend: str = "local"  # "local" or "s3"

    # S3-compatible storage (used when storage_backend = "s3")
    s3_bucket: str = ""
    s3_region: str = "us-east-1"
    s3_access_key_id: str = ""
    s3_secret_access_key: SecretStr = SecretStr("")
    s3_endpoint_url: str = ""  # For MinIO/LocalStack
    s3_prefix: str = ""  # Optional key prefix inside the bucket
    cdn_base_url: str = ""  # CDN URL for serving S3 files

    # Logging
    log_level: str = "INFO"
    log_format: str = "auto"  # "auto", "json", or "console"

    # Claude Code
    claude_code_path: str = "claude"
    claude_model: str = "opus"

    # Agent backend
    agent_backend: str = "claude_code"
    anthropic_api_key: SecretStr = SecretStr("")

    # OpenAI
    openai_api_key: SecretStr = SecretStr("")
    openai_model: str = "gpt-4o"

    # Z.ai (GLM) — OpenAI-compatible endpoint
    zai_api_key: SecretStr = SecretStr("")
    zai_model: str = "glm-5.3"
    zai_base_url: str = "https://api.z.ai/api/paas/v4/"
    # "disabled" by default: GLM's thinking mode roughly doubles output verbosity,
    # which blows the summarize stage's token cap before the response structure
    # completes (measured: 2/8 required sections, truncated mid-sentence, no
    # footer). Disabling it produces a complete, on-length response within the
    # existing cap. Set to "enabled" to restore GLM's default reasoning behavior.
    zai_thinking: str = "disabled"

    # Ollama
    ollama_base_url: str = "http://ollama:11434"
    ollama_model: str = "llama3.2"

    # Embedding backend
    embedding_backend: str = "sentence_transformers"

    # Pipeline tuning
    classification_confidence_threshold: float = 0.7
    flashcard_count_per_week: int = 15
    quiz_question_count_per_week: int = 8
    chunk_size_tokens: int = 200
    chunk_overlap_tokens: int = 30

    # Embeddings
    # This default is read by services/app/Dockerfile at build time and baked
    # into the image's model cache, so the two cannot drift. Pointing
    # EMBEDDING_MODEL at anything else means the replacement is downloaded at
    # run time — which works in the worker (uid 0) and fails in the api, whose
    # user cannot write a cache. See the note in .env.example.
    embedding_model: str = "all-MiniLM-L6-v2"
    embedding_dimensions: int = 384
    search_top_k: int = 10
    # Minimum cosine similarity (1 - pgvector cosine distance) for a retrieved
    # chunk to be used by chat and Q&A. all-MiniLM-L6-v2 scores unrelated
    # text around 0.0-0.15, loosely topical text 0.2-0.3 and a passage that
    # actually answers the question typically >= 0.35. 0.25 sits at the top of
    # the noise band: weak topical neighbours are dropped, genuine matches
    # stay. Re-tune if EMBEDDING_MODEL changes; 0 disables the floor.
    retrieval_min_similarity: float = 0.25
    # Floor for a question scoped to a course but no week. A week-scoped turn
    # bypasses the floor entirely (its chunks are relevant by construction);
    # a whole course is a wider net, so a lower floor than the unscoped one
    # still drops noise (unrelated text scores 0.0-0.15) while letting broad
    # "what is this course about" questions through.
    retrieval_course_scope_min_similarity: float = 0.15

    # Security
    cookie_secure: bool = False
    max_upload_size_mb: int = 100
    # `max_upload_size_mb` bounds the *compressed* upload. DOCX and PPTX are ZIP
    # archives, so these bound what one is allowed to expand to in the worker;
    # see app/extractors/archive.py. The defaults sit well clear of real lecture
    # material (a 200-slide deck is tens of MB over a few thousand entries)
    # while keeping a bomb's cost finite.
    max_archive_decompressed_mb: int = 500
    max_archive_entries: int = 10_000
    cors_origins: str = "http://localhost:3000,http://localhost:3001"

    # Rate limiting
    rate_limit_uploads: str = "10/minute"
    rate_limit_qa: str = "20/minute"
    #: Generous enough that a tester reporting three things in a row is
    #: never blocked, tight enough that the endpoint is not a spam vector.
    rate_limit_feedback: str = "10/minute"
    rate_limit_usage_events: str = "60/minute"
    #: Per IP, on the public waitlist form. Its only brake (no account, no
    #: captcha), so the limiter fails closed on this path.
    rate_limit_waitlist: str = "5/minute;30/hour"
    #: One bucket for every caller on the submit route: bounds what many networks
    #: together can write.
    rate_limit_waitlist_global: str = "200/hour;2000/day"
    #: Removal requests insert nothing, so only a per-network limit applies.
    rate_limit_waitlist_removal: str = "3/minute;10/hour"

    # OpenAPI
    openapi_enabled: bool = True

    # Observability
    prometheus_enabled: bool = False
    #: Port on which the Celery worker serves Prometheus metrics, aggregated
    #: across prefork children via PROMETHEUS_MULTIPROC_DIR. 0 disables it.
    #: The api runs single-process uvicorn, so its /metrics needs no
    #: multiprocess collector.
    worker_metrics_port: int = 0

    # Backup
    backup_enabled: bool = False
    backup_schedule_hour: int = 2  # Hour of day (UTC) for daily backup
    backup_retention: int = 7

    # Demo mode
    demo_enabled: bool = False

    # Authentication
    jwt_secret_key: SecretStr = SecretStr("changeme-in-production-use-a-real-secret")
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = 15
    jwt_refresh_token_expire_days: int = 7
    #: Deployment flavour: no billing/quota, operator-managed URLs, mail links
    #: logged. It does NOT disable authentication (SEC-05, GL#25): the default
    #: is False so a fresh install is authenticated; see `single_user_mode`.
    self_hosted: bool = False
    #: Explicit opt-in "no login" mode: unauthenticated callers act as the
    #: default admin. Implies `self_hosted`. Startup refuses it unless the API
    #: is bound to loopback (`bind_host`) or `i_understand_no_auth` is set.
    single_user_mode: bool = False
    #: Wording version of the AI-processing disclosure (SEC-08, GL#38). Bump it
    #: when the disclosure text changes materially; every user whose recorded
    #: version is lower is asked again before the next AI action.
    ai_consent_version: int = 1
    i_understand_no_auth: bool = False
    #: Mirror of uvicorn's `--host`. The app cannot see its own bind address, so
    #: the operator declares it; the default is the conservative "exposed".
    bind_host: str = "0.0.0.0"
    # Fernet key(s) for per-user AI credentials at rest (SEC-06). Comma-separated
    # for rotation: first encrypts, all decrypt. Required unless SINGLE_USER_MODE.
    settings_encryption_key: SecretStr = SecretStr("")
    # "open" | "invite" | "closed" — gates POST /api/auth/register
    registration_mode: str = "open"
    #: `require_role("admin")` answers 403 `mfa_required` for an admin with no
    #: MFA enrolled (BETA-08 F4). `SINGLE_USER_MODE` is exempt: there the
    #: caller is the default admin without signing in, so there is no factor.
    admin_require_mfa: bool = True

    #: Rate-limit counters live in Redis so every worker process shares them
    #: (SEC-10, GL#28). Empty means `redis_url`. On a Redis outage auth
    #: endpoints fail closed (503); every other endpoint fails open.
    rate_limit_storage_uri: str = ""

    # Redis socket timeouts (seconds). Cache/event/OAuth-state writes are all
    # best-effort, so a slow or unreachable Redis must fail fast and degrade
    # rather than block the request. Without these the client waits forever.
    redis_socket_timeout: float = 2.0

    # Error monitoring (Sentry). Inert when sentry_dsn is empty.
    sentry_dsn: str = ""
    sentry_environment: str = "development"
    sentry_traces_sample_rate: float = 0.0
    sentry_release: str = ""

    # Tier limits. 0 means unlimited. Pipeline AI calls count toward
    # *_max_ai_calls_per_day, and one upload costs about
    # PIPELINE_AI_CALLS_PER_UPLOAD calls (classify + summarize + flashcards + quiz).
    # Per-account login throttling (issue #37). Rate limiting keys on the source
    # address, which a distributed attacker simply spreads across; these count
    # failures against the account being attacked. A delay rather than a lock,
    # because locking is itself a denial-of-service primitive against a user
    # whose email someone knows.
    login_throttle_free_attempts: int = 5
    login_throttle_base_delay: float = 0.5
    login_throttle_max_delay: float = 5.0
    login_throttle_window_seconds: int = 900

    free_max_courses: int = 1
    free_max_uploads_per_month: int = 5
    free_max_ai_calls_per_day: int = 100
    pro_max_courses: int = 0
    pro_max_uploads_per_month: int = 0
    pro_max_ai_calls_per_day: int = 0

    # Instance-wide daily ceiling. 0 disables it. This is an operator cost
    # guard, so unlike the per-tier limits it applies to every tier and in
    # self-hosted mode too. On by default (COST-01): a metered backend such as
    # zai or anthropic_api otherwise has no bound on the bill. Override with
    # GLOBAL_MAX_AI_CALLS_PER_DAY / GLOBAL_MAX_AI_TOKENS_PER_DAY; 0 turns one off.
    global_max_ai_calls_per_day: int = 2000
    global_max_ai_tokens_per_day: int = 10_000_000

    # Floor for the token estimate recorded for an AI call whose adapter reports
    # no usage (CLI backend, streaming chat). Chat/Q&A prompts carry retrieved
    # context the API layer does not see, so the floor stands in for it. Real
    # tokens always win when the adapter returns them.
    ai_call_estimate_min_tokens: int = 1500

    # Stripe billing
    stripe_api_key: SecretStr = SecretStr("")
    stripe_webhook_secret: SecretStr = SecretStr("")
    stripe_pro_price_id: str = ""
    stripe_portal_return_url: str = "http://localhost:3001/settings"

    # Notifications
    # On by default (PROD-03): per-user preferences still gate every send.
    notifications_enabled: bool = True
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_webhook_url: str = ""
    #: Bot handle (without `@`) used for the `t.me/<username>?start=` deep link.
    #: Unset means the link endpoint refuses with a clear 400.
    telegram_bot_username: str = ""
    #: Shared secret Telegram echoes in `X-Telegram-Bot-Api-Secret-Token` on every
    #: webhook call (SEC-015). Random, 32-256 chars of [A-Za-z0-9_-]; never the URL.
    #: Unset in multi-user mode means the webhook rejects every call.
    telegram_webhook_secret: SecretStr = SecretStr("")
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_from_email: str = ""
    smtp_from_name: str = "StudyAIO"
    smtp_use_tls: bool = True

    # Web Push (VAPID)
    vapid_public_key: str = ""
    vapid_private_key: SecretStr = SecretStr("")
    vapid_admin_email: str = "admin@studyaio.local"

    # OAuth providers
    google_client_id: str = ""
    google_client_secret: SecretStr = SecretStr("")
    google_calendar_scopes: str = "https://www.googleapis.com/auth/calendar"
    github_client_id: str = ""
    github_client_secret: SecretStr = SecretStr("")
    oauth_redirect_base_url: str = (
        ""  # e.g. "https://app.studyaio.com" — defaults to http://localhost:8000
    )

    # `hide_input_in_errors`: a ValidationError must never echo a rejected secret.
    model_config = {"env_file": ".env", "extra": "ignore", "hide_input_in_errors": True}

    @property
    def uploads_dir(self) -> str:
        return f"{self.data_dir}/uploads"

    @property
    def extractions_dir(self) -> str:
        return f"{self.data_dir}/extractions"

    @property
    def summaries_dir(self) -> str:
        return f"{self.data_dir}/summaries"

    @model_validator(mode="after")
    def _single_user_implies_self_hosted(self) -> "Settings":
        """Single-user mode is a self-hosted mode (no billing, no quota)."""
        if self.single_user_mode:
            self.self_hosted = True
        return self

    @field_validator("telegram_webhook_secret")
    @classmethod
    def _validate_telegram_webhook_secret(cls, value: SecretStr) -> SecretStr:
        """Refuse a secret Telegram would reject: 32-256 chars of [A-Za-z0-9_-].

        Unset stays allowed (the webhook then fails closed). The message names the
        rule only, never the value.
        """
        raw = value.get_secret_value()
        if raw and not _TELEGRAM_SECRET_RE.fullmatch(raw):
            raise ValueError(
                "TELEGRAM_WEBHOOK_SECRET must be 32-256 characters of A-Z, a-z, 0-9, _ and -"
            )
        return value

    @field_validator("registration_mode")
    @classmethod
    def _validate_registration_mode(cls, value: str) -> str:
        """Reject an unrecognized registration mode at startup.

        Without this, `REGISTRATION_MODE=invit` would fall through every check
        and silently behave as `open` — a typo would throw a closed beta open.
        """
        allowed = {"open", "invite", "closed"}
        normalized = value.strip().lower()
        if normalized not in allowed:
            raise ValueError(f"REGISTRATION_MODE must be one of {sorted(allowed)}, got {value!r}")
        return normalized


settings = Settings()
