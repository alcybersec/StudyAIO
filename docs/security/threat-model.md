# StudyAIO threat model

**Owner:** `safety` · **First written:** 2026-10-11 (M32 gate) · **Last delta:** 2026-12-10 (IMG-02, prod runs no Claude CLI)

This is a living document. Every gate's Floors file links to it and adds a dated delta (§5).
The floors are quoted in `docs/strategy.md` §6. The floor-to-test map is
`services/app/tests/safety/FLOORS.md`. Risks are tracked in `docs/risk-register.md` (R-nnn).

## 1. Assets

| Asset | Where | Why it matters |
|---|---|---|
| Users' uploads and generated content (summaries, versions, flashcards, quizzes, study history) | `data/` (blob), Postgres | Floor 4. The product's value; some of it cannot be regenerated (study history) |
| Per-user AI credentials (API keys, Claude CLI OAuth JSON) | `user_settings.settings_json`, `enc:v1:` Fernet ciphertext since SEC-06 | Floor 2. They spend the user's money and identify them to a provider |
| Instance AI credentials (`ZAI_API_KEY` and others, Claude service login) | env from the secret manager; `/run/claude-host` read-only mount | Floor 2 and cost. Prod runs metered `zai` |
| `SETTINGS_ENCRYPTION_KEY`, `JWT_SECRET_KEY`, DB password | env from the secret manager → the deploy directory's `.env` | Losing the key means losing every stored credential. Leaking the JWT key means session forgery (floor 1) |
| Calendar tokens, TOTP seed | `calendar_syncs`, `users.mfa_secret`; `enc:v1:` ciphertext under the same key since SEC-005 | Floor 2. The calendar tokens reach the user's Google Calendar; the seed is their second factor |
| OAuth sign-in tokens (Google, GitHub) | Not stored since SEC-013: used once inside the callback to fetch the userinfo, then discarded. `oauth_accounts.access_token`/`refresh_token` stay one release, always NULL, `EncryptedText` (dropped by `models.secrets-at-rest v3`) | Floor 2. Already-issued tokens stay valid at the provider until expiry or revocation (sign-in scopes only); the copies in pre-SEC-013 dumps are ciphertext |
| Telegram pairing code | `telegram_links.link_token`, SHA-256 digest since SEC-014; the plaintext exists only in the `POST /api/notifications/telegram/link` response to its own user | Whoever holds a pending code can pair their own chat with the account and receive its notifications. Codes never expire (R-048, open) |
| AI-processing consent record (SEC-08, GL#38) | `users.ai_processing_consent_at` / `_version` | Evidence that the user agreed to the disclosure in force before their content left the instance. Only `ai_consent_required` is exposed by the API; the raw record is not |
| AI feedback votes and comments (GL#36) | `ai_feedback` | Owned by the voter. The comment is free text and may hold personal data; it is shown to admins in the aggregate, never logged and never copied into usage events |
| Usage events (GL#37) | `usage_events` | Owned by the actor. Event name from a fixed list, scalar properties under an allowlist, no content; read cross-user only as admin aggregates with no user id |
| Weak-spot state (ADR 0007) | `study_plans`, `targeted_generations`, item provenance on `flashcards`/`quiz_questions` | Owned by the learner; derived from their study history. A generation row names the course and week it targets, so a cross-user read would leak what someone is struggling with |
| User-authored and edited study items (GL#48) | `flashcards`/`quiz_questions` with `origin="user"`; originals kept with `archived_at` | Floor 4: an edit or delete must never destroy the generated original or its review and attempt history |
| Telegram bot token, webhook secret | env (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, both `SecretStr`). The token is in every Bot API URL (`/bot<token>/…`); the secret is registered with `setWebhook` by `python -m app.cli register-telegram-webhook` | The token is full control of the bot: read its updates and message every paired chat as StudyAIO. The secret is what tells Telegram's webhook calls from anyone else's (SEC-015) |
| Outgoing mail | SMTP, never stored | Reset, verification and invite links are bearer tokens. Since GL#53 each one appears in both the HTML and the plain-text part |
| Database dumps | the deploy directory's `backups/` (predeploy + nightly), readable only by the deploy user and the DB container | They hold everything above except the env secrets. AI credentials in them are ciphertext |

## 2. Actors

- **Anonymous internet caller.** Reaches the app on the public hostname through a CDN edge and two reverse
  proxies, with **no auth proxy** in the path (deliberate; §5, 2026-12-07, BETA-REC). Every route is
  reachable; the app's own authentication is the boundary. On prod, registration is invite-only
  (`REGISTRATION_MODE=invite`) and no OAuth provider is configured. The internal hostname is behind an
  auth proxy and admin-only; it is not this caller's path.
- **Authenticated user (tenant).** Can be malicious toward other tenants (floor 1) or toward the operator's budget.
- **Uploaded content.** This is attacker-controlled text that reaches the AI (prompt injection) and the parsers
  (PDF, DOCX and PPTX parsing in the worker pools, non-root uid 999 since SEC-006).
- **AI provider.** Its error text can echo credentials back (R-012). Its output is untrusted (citations, JSON).
- **Operator.** Trusted. Holds the env and the host.
- **Supply chain.** Python and npm dependencies, base images, and GitLab CI.

## 3. Trust boundaries and controls

| # | Boundary | Controls (pinned in `tests/safety` unless noted) | Residual |
|---|---|---|---|
| B1 | Internet → API | JWT cookie auth on every user route (unit `test_endpoint_authn_guard.py`). Since SEC-05, `SELF_HOSTED` is authenticated, and anonymous-as-admin needs `SINGLE_USER_MODE` (`test_floor1_anonymous_caller.py`). Startup refuses the committed JWT key whenever login is on (`test_floor2_jwt_default_secret.py`). Redis-backed rate limits fail closed on `/api/auth/*` (SEC-10) | Rate limits key on `request.client.host` and depend on `FORWARDED_ALLOW_IPS` (issue #39; startup warns only). `BIND_HOST` is declared by the operator, not observed, so a mis-declared loopback bind with a published port passes the single-user guard |
| B2 | Tenant → tenant | Floor-1 route sweep over the effective routes of lazy includes (135 method+path pairs, 113 reaching owned tables at M34; OpenAPI cross-check against a blind walker), function-level unscoped-query and optional-caller detectors (C6), owner-routed SSE events, worker-job pins (recovery, nudges, webhook) | R-010 closed in M35: `review_items` and `quiz_attempts` carry their own `user_id` and every statement filters on it (`test_floor1_r010_direct_ownership.py`). Legacy `review_items` the migration could not attribute keep a NULL `user_id`: invisible to everyone (fail-closed), and not removed by account deletion, but they were already unowned before it. Opted-in leaderboard rows are visible by the user's own choice |
| B3 | API/worker → AI provider | Floor 3: `get_agent` and `get_embedding_provider` only at the ADR 0003 and ADR 0005 sites. Adapter-boundary redaction with `from None`. Global `AgentError` handler withholds the text (C4). User base URLs are public-only, re-checked at use, with no redirects (SEC-03) | DNS rebinding is narrowed (checked when the config is built and again before connecting), not closed by pinning |
| B4 | Worker → `claude -p` child | `--tools ""`, `--strict-mcp-config`, an allowlisted env, a fresh empty cwd per call, operator-only binary and model (SEC-01), a fixed system prompt, and the host-login copy redacted and removed. Since SEC-006 (option F) every worker pool runs as uid 999, so no pool can drop the child to 10001; instead the adapter **refuses** the CLI before reading any login or spawning (`ClaudeCliUnavailableError`, counted on `studyaio_claude_cli_spawn_refusals_total`) on a non-root multi-user worker, unless the operator sets `CLAUDE_CLI_SHARED_UID_ACCEPTED` or runs `SINGLE_USER_MODE`. `CLAUDE_CLI_UID` on a non-root worker is refused outright. A root worker keeps the AGENT-01 drop to `CLAUDE_CLI_UID` with `extra_groups=[]`. The CLI's `HOME` is a uid-999 `0700` tmpfs (`test_floor2_cli_shared_uid_refusal.py`, `test_floor2_worker_pools_nonroot.py`). Since IMG-01/IMG-02 prod (`docker-compose.prod.yml`) runs the slim api image, built with `INSTALL_CLAUDE_CLI=false`: there is no `claude` binary and no Claude login mount in any prod pool, and a slim pool that mounts a login fails the floor tier (`test_floor2_claude_login_mounts.py`) | **Prod: does not apply.** No CLI and no login mount, so there is no child and no login to read; the `CLAUDE_HOST_*` paths left in its environment name files that are not there. **Self-host and dev** (full image, CLI by default, pinned) keep this residual: with the opt-in (or single-user) the child runs **at the worker's uid**: it can read `/proc/<worker>/environ` (JWT key, DB URL, `SETTINGS_ENCRYPTION_KEY`), the login mount and every tenant's `data/`. Its only containment then is `--tools ""` and the env allowlist. Prod users who chose `claude_code` lose it until the CLI sidecar (option B) lands; on prod the settings API reports it unavailable because the binary is absent (IMG-01b). The refusal is a runtime error, not a startup one. Since `f3a43d4` the settings API reports `claude_code_available` with a secret-free reason, refuses a new choice of `claude_code`, and `test-ai` answers 422 without spawning; that view is the API process's, so it is right only while the API and the AI pools share env and uid (they do in every stack) |
| B5 | App → storage (`data/`, DB) | Floor 4: every blob delete is classified against ADR 0004. Re-summarize and regeneration keep versions and history. The account purge sweeps every summary blob, including deleted courses' (C5 ledger, id-shaped segments only) | Courses deleted before `a3ab6ce` are unattributable (R-020 residual). On prod `data/` is `750`, owned by uid 999, with a group that has no members and setgid (R-054, closed 2026-10-18): only the app uid and root reach tenant files |
| B6 | Credentials at rest | SEC-06: `enc:v1:` MultiFernet. A multi-user start refuses with no key and refuses the all-zero test key outside pytest. Ciphertext-shaped input is never stored verbatim. Export never returns credentials | Since SEC-005 the calendar tokens and the TOTP seed are ciphertext too (`EncryptedText`); since SEC-013 the OAuth sign-in tokens are not stored at all, and since SEC-014 the Telegram pairing code is a SHA-256 digest; a value that cannot be decrypted reads as `None` and is never written back. Rotation is manual (`encrypt-user-secrets`, which exits 2 while any value is unreadable). The key lives in the same `.env` as every other secret, so it does not protect against a host compromise, only against a leaked dump or backup. The migration's downgrade removes at-rest protection (§5, SEC-005) |
| B7 | Billing webhook | Stripe signature, dedupe by event id (unique claim in `stripe_webhook_events`, same transaction as the effect), per-customer ordering under a per-customer advisory lock, customer-scoped mutation (BILL-01, SEC-008, floor-1 pins) | Since M34-S2-SEC-008 the state is in Postgres and kept indefinitely, so a Redis flush no longer reopens replay or reordering. Events in the same second are not ordered. An event with no `id` is applied without a claim row, so it is neither deduped nor a watermark (Stripe always sends one) |
| B8 | Cost | Per-user quota, global daily ceilings and metering on upload, batch, retry, reclassify, merge, review-resolve, CourseOps, chat, Q&A, concepts and, since `421dfa9`, the instance-provider path of `POST /api/settings/test-ai` (QUOTA-01/COST-01, M32 G1). Every ADR 0003 request-time site's route checks the caller's quota before the spend and records against the caller (`test_floor3_request_time_ai_quota.py`) | Own-credential test-ai is rate limited (5/min) but not quota-checked, by design: it spends the user's money. Concepts records only a successful call; a failed provider call there is not metered |
| B9 | CI/CD → prod | Images by SHA from GHCR. `deploy.sh` refuses without the encryption key (exit 68) or without a good pre-migration dump (exit 67), and migrates in a one-off container before start (R-028). `dependency-audit` CI job (pip-audit on the lock, npm audit high/critical; allowlist empty). Since IMG-01, CI publishes **two api images** from one Dockerfile behind the same gates: `studyaio-api` (default build, CLI included; self-host) and `studyaio-api-slim` (`INSTALL_CLAUDE_CLI=false`; prod). The Dockerfile default (`true`), the one CI job allowed to turn it off, and which compose files may run the slim image are floor-2 pins (IMG-02) | Since `8c64d1c` the key check runs the image's own `secret_box.check_startup()` (validity and test-key refusal) and `pip-audit` is pinned (`2.10.1`). The host's `deploy.sh` is a manually installed copy and can drift from the repo. The two images share a tag but are separate repositories: a host pulling the wrong one gets, or loses, the CLI. The deploy pulls the overlay's named image, and the floor tier pins which overlay names which |
| B10 | Telegram → bot webhook | Since SEC-015, `X-Telegram-Bot-Api-Secret-Token` is checked with `hmac.compare_digest` against `TELEGRAM_WEBHOOK_SECRET` before anything runs. Unset on a multi-user instance means every call is refused. An authentic update can only pair its chat with the row whose digest matches a `/start` code (SEC-014). Pinned in `test_floor2_telegram_webhook_secret.py` | Single-user with no secret accepts (ruled acceptable, SEC-015 §3). F1 and F2 are fixed: `configure_logging` caps every URL- or credential-logging library (`httpx`, `httpcore`, `googleapiclient`, `stripe`, `requests_oauthlib`, `oauthlib`, `botocore`, `boto3`, `urllib3`) at `WARNING` whatever `LOG_LEVEL` says. The secret must be 32-256 chars of `[A-Za-z0-9_-]` or the app refuses to start. Pairing codes never expire (R-048) |
| B11 | Internet → the app's unauthenticated surface: the landing routes `GET /api/auth/config`, `POST /api/waitlist`, `POST /api/waitlist/removal-requests` (ADR 0008, BETA), the sign-in funnel, OAuth, webhooks and probes | No auth proxy on the public hostname (BETA-REC). Every unauthenticated route is classified with the in-app control it relies on, and the three landing routes' response fields are pinned (`test_beta_public_surface.py`). The funnel rests on invite-only registration and BETA-08 (F1-F4, A1-A3), which are load-bearing (`test_beta07_signup_funnel.py`). Both waitlist routes answer one constant `202 {"status": "received"}` whatever happened. The submit is `INSERT … ON CONFLICT DO NOTHING`, so the first write wins; the removal request is one flag-only `UPDATE … WHERE removal_requested_at IS NULL` and deletes nothing. Per network (`waitlist_client_key`: the resolved peer, IPv6 by its /64): submit `5/minute;30/hour`, removal `3/minute;10/hour`; plus one shared bucket on the submit, `200/hour;2000/day`. All fail closed (`503`). No mail, task or AI call on either public trigger. Admin list, invite and delete are `require_role("admin")`. No submitted value in a log line or metric label | The per-network key is only as good as `FORWARDED_ALLOW_IPS` and the proxy chain (B1); the client address arrives from the CDN edge and cannot be forged by a client (BETA-REC item 1). A holder of a /48 or wider has many /64 buckets; the global ceiling bounds the inserts they can make, not the removal flags. The global ceiling lets a flood lock out real visitors for up to a day (accepted: a waitlist outage harms no data). A duplicate costs one WAL flush less than a new address (timing, §5). Anyone who knows an address can flag its entry for removal; an admin acts on the flag. The access log records the caller's address and time, which the table does not |

## 4. Out of scope or accepted

- Prompt injection that changes *the injector's own* summary is accepted. The CLI has no tools and the API backends
  have no tool use, so injected text cannot reach another tenant's data or any secret.
- `SINGLE_USER_MODE` on loopback, or with `I_UNDERSTAND_NO_AUTH`, is the operator's choice.

## 5. Deltas

### 2026-10-11, M32 gate

New surfaces and their judgement. Detail is in `docs/gates/M32/floors.md`.

1. **Per-user encrypted credentials and key handling (SEC-06).** Closed for floor 2 and mutation-checked. New risk:
   the key is a single point of loss. There is no key escrow outside the secret manager. Backups are useless for credentials
   without the key.
2. **Single-user mode (SEC-05).** Opt-in only. Startup refuses a non-loopback declared bind. A floor-1 pin was added
   at this gate (B1).
3. **Redis rate limiter, fail-closed on auth (SEC-10).** Brute-force protection survives a Redis outage, at the cost
   of auth availability. While Redis is down, the rate-limited auth routes return 503: register, login,
   forgot/reset password, resend verification, OAuth MFA completion, demo login and account delete. `/refresh` has no
   limit, so existing sessions continue. The per-account login throttle still fails open, but login is refused
   before it runs.
4. **CLI sandbox at uid 10001 (AGENT-01).** Closed and mutation-checked. Residuals are in B4 (since IMG-02 they apply to
   self-host and dev only; prod ships no CLI).
5. **Re-embed, recovery and backup worker jobs.** Re-embed embeds before it deletes, in one transaction, per user.
   Recovery is worker-only, resumes as the row owner and never deletes (pinned). Backup scrubs the DB password from
   output, and its retention prunes only backup copies, outside `data/`.
6. **Dependency audit in CI (SEC-07).** Green, with an empty allowlist. A lift of a security-relevant framework
   silently disabled the floor-1 sweep once (R-040). Any dependency lift now re-runs the floor tier and compares
   sweep counts. At this gate the counts after the pytest 9.1.1 lift are 149 `/api` routes, 115 swept pairs and
   99 owned-reaching, against 149, 115 and 98 before it.
7. **`deploy.sh` guards.** Both refusals fired on the first wave-2 deploy (two refused runs) and left the old
   stack untouched, then the third run deployed. Residuals are in B9 (two api images since IMG-01).

### 2026-10-11, G1 follow-up (M33-S1-SAFETY-005)

1. **`POST /api/settings/test-ai` is no longer an open cost surface.** Backend `421dfa9` checks
   `check_ai_quota(session, user.id, user.tier)` (per-user quota and global ceilings) before `get_agent` when the
   caller is on the instance provider, records `record_ai_call` against the caller on success and on provider
   failure, and rate limits every path to 5/minute. The own-credential path is unmetered, and it cannot reach the
   operator's key: the factory refuses an own-provider config with no credential (`ProviderCredentialError`).
   Refusals are the generic 402/429 bodies and name no credential. Provider errors stay redacted
   (`test_floor2_provider_error_never_echoes_a_stored_credential[POST /api/settings/test-ai]`). The ADR 0003 site count is
   unchanged at five. M32 N-1 is **resolved**; `docs/gates/M32/floors.md` is left as the gate record.
2. **Pinned structurally.** Every ADR 0003 request-time `get_agent` site is mapped to the routes that reach it,
   and each route must check the caller's quota before the spend (unconditionally, or behind only "the caller's
   config is None") and record against the caller. A sixth site cannot be added to the ADR without a route entry
   here (`services/app/tests/safety/FLOORS.md`, floor 3).
3. **Worker and api metrics (G3).** Labels are `stage`, `outcome` and
   `error_class` only. `error_class` is `type(exc).__name__`, a class name fixed by code, so it cannot carry a
   message. The api's Instrumentator labels by route template (`/api/courses/{code}`) and groups unmatched paths
   as `none`, so no id, course code or email reaches a scrape. Pinned in `test_floor2_metrics_labels.py`. The
   multiprocess tmpfs holds only sample files (metric name, labels, value), not secrets. Residual: it is mounted
   `mode=1777`, so the uid-10001 CLI child could write into it if it ever had tools. It has none (`--tools ""`,
   B4), but `0700` would be enough because the worker runs as root (devops). Both `/metrics` endpoints are
   unauthenticated and the api's is reachable on the private network at `:8000`. That exposes route-level traffic volume and
   latency, which identify no one.

### 2026-10-11, M33 S1 (M33-S1-SAFETY-033)

1. **AI-processing consent (SEC-08, GL#38).** A 403 `ai_consent_required` now precedes every AI spend and every
   enqueue of AI pipeline work. The gated route set is derived from code, not listed: any route whose handler
   reaches `check_ai_quota`, `get_agent`, `run_pipeline`, `resume_pipeline`, `.apply_async` or `.delay` must
   depend on `require_ai_consent` (13 routes). The dependency runs before the handler, so nothing is spent or
   queued for an unconsented caller. Single-user mode is the only bypass; role, tier and `SELF_HOSTED` are not.
   A consent to older wording counts as none. Extends B3 and B8.
2. **Email addresses out of logs.** Call sites log `user_id`, not addresses (floor-tier AST sweep, wider than
   the unit one). The structlog `redact_emails` processor and the stdlib `EmailRedactingFilter` are a backstop
   with two holes, recorded as strict `xfail`s: (F1) `log.exception(...)` makes stdlib append a second,
   unredacted traceback; (F2) the Celery worker never calls `configure_logging`, so worker logs (notifications,
   email delivery, pipeline) are not redacted at all. Neither is a floor breach: the call-site rule holds, and an
   address only reaches a log through exception text. Both are closed (see M33-S1-SAFETY-040 below). Still
   unfiltered: handlers that loggers such as `uvicorn.access` attach for themselves, and any handler added after
   `configure_logging`.
3. **AI feedback and usage events (GL#36, GL#37).** New user-owned tables, both deleted with the account. Votes
   land only on the caller's own targets; a foreign and a missing target return the same 404. Usage events are
   always keyed on the caller, and a client may report only two view events, for its own course. The two admin
   aggregates are cross-user by design and return no user id. Residual: `recent_negative` hands admins
   free-text comments with the target's `course_id`, which an admin can trace to an owner. That is acceptable
   for triage, but the response is an untyped `list[dict]`, so only the floor test stops a user id being added.
4. **Retrieval floor and follow-ups (GL#35).** Search is always keyed on the caller. A follow-up query folds in
   only the caller's previous message from the caller's own session. A below-floor turn returns a fixed reply,
   builds no agent and is not metered. The quota check still runs before it, so a fixed reply cannot be used to
   skip quota on a real call. No new AI or embedding call site.
5. **Disclosure accuracy (frontend `ConsentDialog`, reviewed against the prompts).** The code backs "only your
   own content": every prompt input is read from the caller's own rows. Three claims need tighter wording.
   (a) The account email and username are never put into a prompt, but anything inside an uploaded file or a
   file name is sent verbatim. (b) "What is sent" leaves out file names, course codes and week numbers, the
   recent chat history sent with each chat turn, course documents (outlines, syllabi) sent for deadline
   extraction, and AI-generated summaries sent back to generate flashcards and quizzes. (c) With a remote
   embedding backend, lecture text and questions also go to the embedding provider, which can differ from the
   chat provider.

### 2026-10-12, M33 S1 (M33-S1-SAFETY-040)

1. **F1 and F2 closed (SEC-08, GL#38).** `EmailRedactingFilter` now renders `exc_text` before the stdlib
   Formatter does and scrubs it and `stack_info`, so `log.exception(...)` emits no address (`06c4fcb`). The
   worker connects `configure_logging` to Celery's `setup_logging` signal, which also stops Celery from
   replacing the root logger; worker and beat both fire it, and prefork children inherit the configured
   handlers (`344ce7e`). Both pins are plain floor-tier tests now, plus a runtime test that fires the signal.
   Limit unchanged: the filter covers only handlers that carry it, so a handler attached after
   `configure_logging` (or one a library attaches to its own logger) must add the filter itself.

### 2026-10-12, M33 S1 (M33-S1-SAFETY-050)

1. **Rate limits count with a moving window (SEC-10, `b1e20d9`).** A fixed window forgets every hit when it
   closes, so a caller could spend the login budget at the end of one window and again just after it: ten
   guesses in 0.2 s against a 5/minute limit. CI hit the accidental version of this (a sixth login allowed).
   Every limit is now moving-window, through the one factory (`build_limiter`), on both the `memory://` and the
   Redis store. No limit was loosened and the outage policy is unchanged: `/api/auth/*` fails closed (503),
   everything else fails open. All three are pinned in the floor tier (`services/app/tests/safety/FLOORS.md`,
   "SEC-10") with a controlled limiter clock, and mutation-checked. Cost: one stored timestamp per allowed hit,
   negligible at these budgets.
2. **The per-account login throttle was off in the whole unit tier.** The unit Redis fake had no `incr`, so
   `record_failure` raised, logged `login_throttle_unavailable` and returned 0 in every unit test, and nothing
   failed. Production was not affected (real Redis has `incr`), but no unit test exercised the throttle while
   the gap existed. The fake now implements `incr`/`expire`/`ttl`, and the floor tier fails if the throttle calls
   a Redis method the fake lacks, or if the throttle does not count and engage under the fake.
3. **Asymmetric outage policy: accepted, no owner decision needed.** On a Redis outage the per-address auth
   limiter fails closed and the per-account login throttle fails open (documented in `login_throttle.py`). With
   the default configuration both use the same Redis, so when the throttle is down the limiter is too, and login
   is already a 503 before the throttle runs (M32 delta 3). The throttle fails open while login still works only
   on a partial outage, or when `RATE_LIMIT_STORAGE_URI` points the limiter at a different store. The
   per-address 5/minute limit then still holds; only the per-account brake against guesses spread over many
   addresses is lost. Failing the throttle closed would add a second way for a cache fault to lock every user
   out of login, for a short-lived gain. Residual, for `backend`: `login_throttle_unavailable` is a log line
   only, with no counter, so a sustained fail-open is visible only to someone reading logs. A counter is
   recommended, not required. B1 is unchanged.

### 2026-10-15, M33 S2 (M33-S2-SAFETY-024, GL#45)

Weak-spot engine (ADR 0007 Decision 8): two new tables (`targeted_generations`, `study_plans`), six
routes under `/api/weak-spots` and `/api/study-plan`, `GET /api/study/items`, and one new worker task
with a beat recovery job. Verdict: PASS with notes, after the floor-4 defect in item 5 was
fixed in M33-S2-AI-053. Pins in `services/app/tests/safety/FLOORS.md`, "Weak-spot engine".

1. **The worker acts as the row's owner.** The task receives only the `targeted_generations` id. `_claim`
   loads that row by id (classified, worker-only); every later read, the adapter's credentials, usage
   metering and every insert act as `row.user_id`, and the source lookups are owner-scoped, so a row
   naming another user's course fails `no_source` without an AI call. Recovery (`_recover_stuck`) is a
   cross-user beat UPDATE to `failed`/`timeout`; `_persist` re-checks `status = 'running'` under a row
   lock (refreshed since item 5), so a recovered row gets nothing inserted later.
2. **Delimited, not escaped (accepted).** The targeted prompts mark the topic, missed-question and
   already-have blocks as untrusted data, but the block delimiters are not escaped. A slide title or
   stem containing `</missed_questions>` can close its block early. Every span comes from the owner's
   own uploads and items and is spent on the owner's own credentials, so the reach is self-only.
   Escaping is recommended to `ai`, not required.
3. **`error_code` is returned, and that is safe.** `GET /api/weak-spots/targeted/{id}` returns
   `error_code`, although the response model's docstring says it is "stored, not returned". Every value
   is a literal from a fixed set (`no_source`, `empty_output`, `superseded`, `timeout`, `ai_unavailable`,
   `ai_error`, `internal_error`, `enqueue_failed`), and provider text reaches neither the row, the logs
   (`error_class` is a type name) nor the metrics. The docstring is worth correcting (`backend`).
4. **Daily cap is count-then-insert (accepted).** Two concurrent requests for different units can both
   pass a count of 5 and make 7 rows that day. The in-flight unique index stops duplicates for one unit,
   and the tier's AI quota still bounds spend, so the excess is one generation at most per race.
5. **Floor 4 was red: the re-check read a stale object (fixed).** Sessions do not expire on commit
   (`expire_on_commit=False`), so `_persist`'s `SELECT … FOR UPDATE` returned the identity-map copy
   `_claim` loaded, still `running`, and a row the recovery job failed mid-generation got items
   inserted and was flipped back to `completed`. Found by `qa`; fixed in M33-S2-AI-053
   (`.execution_options(populate_existing=True)` on the `_persist` and `_claim` re-selects). The floor
   pin runs on an identity-map session; it fails with `populate_existing` removed from `_persist`.

### 2026-10-15, M33 gate

Roll-up of every M33 surface since the M32 gate, with the S3 tail (AI-067, GL#53, FRONTEND-063,
QA-064) reviewed for the first time. Detail and the mutation table are in `docs/gates/M33/floors.md`.

1. **Consent, feedback, usage events (S1).** Unchanged since the S1 deltas above. Re-mutated at the
   gate: dropping `require_ai_consent` from the targeted route, and dropping the caller's ownership
   from the feedback target lookup, each turn floor pins red.
2. **Weak-spot API and targeted queue (S2).** No request-time AI site was added (ADR 0007 Decision 5,
   ADR 0003 unchanged at five). The worker acts as the row owner. Re-mutated at the gate: an
   unscoped `get_targeted` and a missing `populate_existing` are each red.
3. **Study-item CRUD and upload placement (S3).** Owner-scoped, soft delete only, no existence oracle
   (SAFETY-059). Re-mutated at the gate: unscoped `_owned_item`, code-only `get_or_create_course`
   and a hard delete in `archive_flashcard` are each red.
4. **Three worker pools and the credential split (GL#51).** `worker` and `worker-ondemand` hold the
   Claude login; `worker-maintenance` holds none and, since `1815812`, runs as the image user, not
   root. It still receives `.env` (instance AI keys, `SETTINGS_ENCRYPTION_KEY`) because re-embed may
   need the embedding key. The static routing pins assume the broker delivers each message only to
   its routed queue. Before AI-067 (`2bed33a`, R-044) every queue was a bare `Queue(name)` sharing one
   exchange and routing key. Celery's own publish uses the anonymous exchange keyed on the queue name,
   so tasks still reached one queue and the fault stayed latent. A publisher that addressed an AI
   queue's declared exchange, though, would also have delivered to `maintenance`, whose pool has no
   login. That would have meant a failed task, or a call on instance keys through the adapter. No
   floor would have been crossed, but the split's floor-2 premise would not have held. A delivery
   pin now publishes every AI task both ways (as `send_task` and to the declared address) on an
   in-memory broker. It fails if the task lands anywhere but its routed queue.
5. **Outgoing mail (GL#53).** `Date`, `Message-ID` (sender domain only) and a `text/plain` part
   derived from the HTML body. The plain part repeats each link as a visible URL, so a reset,
   verification or invite token now appears twice per message. Logging is unchanged: `email_sent`
   and `email_send_failed` carry the subject only, and subjects carry no address or token. A runtime
   pin sends each token-bearing mail through the real logging configuration at DEBUG, on success and
   on SMTP failures that name the recipient, and finds neither the address, the token nor the body
   in the stream. Residual (pre-M33): the pipeline-complete and exam-reminder subjects carry a file
   name, course code or exam title, which reach the `email_sent` line.
6. **Russian locale on demand (FRONTEND-063).** The loader is a fixed map from a supported tag to a
   bundled chunk. No URL, user input or credential is involved. No floor surface.
7. **e2e session minting (QA-064).** `services/ui/e2e/seed_e2e.py session` writes a consented
   user (resetting the password of an existing one with that address) and prints access and refresh
   tokens signed with whatever `JWT_SECRET_KEY` it is given. It is test-only by location: neither
   image contains it (the UI runtime stage copies only `dist/` and `nginx.conf`; the API build context
   is `services/app`), and only Playwright fixtures call it, in the CI `e2e-tests` job against its
   own throwaway Postgres. Against production config it gives nothing an operator lacks: minting a
   valid token needs the production signing key and a DB connection, which is already full control.
   Without that key it signs with the committed default, which production refuses at startup, so its
   tokens are rejected. Residual: the script has no guard of its own. Pointed at a real database, it
   would reset the named user's password. Recommendation (`qa`): refuse unless an explicit e2e marker
   is set, or the target database is not the configured production one.
8. **Floor-1 sweep growth.** 169 `/api` routes, 133 swept pairs and 111 owned-reaching, against
   149, 115 and 99 at M32. The only violation is still the ruled opt-in leaderboard. No dependency
   moved in M33, so the R-040 lift rule did not apply.

### 2026-10-16, M34 S2 (M34-S2-SEC-005, secrets at rest)

Third-party tokens and the TOTP seed are encrypted at rest (`models.secrets-at-rest v1`). Review:
`docs/gates/M34/sec005-safety.md`. Verdict: APPROVE.

1. **Scope.** `oauth_accounts.access_token`/`refresh_token`, `calendar_syncs.access_token`/`refresh_token`
   and `users.mfa_secret` are `secret_box.EncryptedText`: `enc:v1:` MultiFernet ciphertext under
   `SETTINGS_ENCRYPTION_KEY`, the SEC-06 scheme. A database dump or a `backups/` file no longer hands over
   anyone's Google or GitHub access or their second factor. `calendar_syncs.sync_token` and
   `telegram_links.link_token` are reviewed and stay plaintext (`test_floor2_tokens_at_rest.py`).
2. **Unreadable reads as `None`, and fails closed.** A value written under a key that is no longer configured,
   or tampered with, loads as `None` and logs `secret_at_rest_undecryptable` with the column name only. For
   the seed, `mfa_enabled` alone decides whether a second factor is required: a TOTP code against a `None`
   seed is refused exactly like a wrong code and counted by the login throttle, on the password and the OAuth
   path. Backup codes still sign in. `disable_mfa` refuses and changes nothing; recovery is the admin
   `clear_mfa`.
3. **Rotation works on stored strings.** `encrypt-user-secrets` reads and writes the five columns through
   Core over plain `Text` columns, never the mapped attribute, so an unreadable value is left byte-for-byte
   as stored and is counted. The command exits 2 while the count is above 0. **Do not drop an old key until a
   dry run reports `re-keyed: 0` and exits 0.**
4. **Error text.** Both engines (`app/core/database.py`, `alembic/env.py`) set `hide_parameters=True`, and the
   logging backstop redacts any `[parameters: ...]` section. Before this change a failed flush in the OAuth
   callback logged the plaintext provider tokens.
5. **Upgrade.** Revision `b2d4f6a8c0e1` calls `secret_box.check_startup()` first. A multi-user instance with no
   key aborts before any column is touched. A single-user instance with no key keeps its values and prints
   how many remain plaintext and the `encrypt-user-secrets --apply` command. It never prints a value.
6. **Downgrade.** The downgrade removes at-rest protection: it decrypts every value of the five columns and
   writes it back as plaintext, then narrows the OAuth columns to `String(1000)` and `mfa_secret` to
   `String(64)`. It runs in the single migration transaction and aborts, changing nothing, when ciphertext
   exists and no key is set, when any value cannot be decrypted, or when a decrypted value is longer than the
   narrowed width. An operator runs it only to roll the application back to a release older than SEC-005,
   because that code cannot read ciphertext: it would send `enc:v1:...` to Google as a bearer token and
   compare TOTP codes against ciphertext. It is an explicit operator act, never a step in a routine redeploy.
   After it, every token and seed is plaintext in the database and in every later dump; re-run the upgrade as
   soon as the rollback is over, and treat dumps taken in between as holding live credentials.
7. **Residual.** The key sits in the same `.env` as the database password, so this protects dumps and backups,
   not a compromised host. Nothing in `app/` reads `oauth_accounts` tokens after login; not storing them at
   all (contracts-safety R1) remains the stronger follow-up for `backend`.

### 2026-10-16, M34 S2 (M34-S2-SEC-006, option F)

The AI pools run non-root; the CLI's lost uid drop becomes a refusal. Review and options:
`docs/gates/M34/sec006-safety.md`. Code: devops `fef057f` (cherry of `b27fc19`), ai `36ebc83`.
Verdict: APPROVE (option F, with the §5 pins in this change).

1. **Parsing is no longer root.** `worker`, `worker-ondemand` and `worker-maintenance` (and `api`, `beat`
   through the image's `USER studyaio`) run as uid 999 in every stack: base, `prod`, `production`,
   `selfhosted` and `selfhosted`+`production`, merged with `!reset`/`!override` honoured. A parser RCE on an
   upload still reads every tenant's data and the worker env (it did at root too) but no longer gets root's
   persistence in `/usr/local`/`/app`, root-owned writes into bind mounts, or the default capability set.
   M32 N-3 is met.
2. **The CLI is refused, not contained.** A uid-999 process cannot `setuid`/`chown`, so the AGENT-01 drop to
   10001 (R-030) is impossible on these pools. `ensure_claude_cli_spawnable()` is the first statement of
   `ClaudeCodeAdapter._run_once`: non-root + multi-user + no opt-in raises `ClaudeCliUnavailableError`
   (a plain, non-retryable `AgentError`) before the setup token, the host login or the user's credentials
   are opened, before any temp dir, chown or spawn. The stage fails once, and its `pipeline_runs` row names
   the remedy and no credential. This holds for the instance login and per-user `claude_code` alike,
   directly, through `get_agent` and through `classify`. Mutation-checked in a scratch copy: deleting the
   guard call turns 30 pins red, and so do a guard that allows non-root and a guard that checks the
   opt-in before `CLAUDE_CLI_UID`.
3. **R-030 under F.** The control R-030 closed (child at 10001, denied on `/app/data` and
   `/run/claude-host`, verified on the prod host 2026-10-10) no longer exists on the AI pools. What replaces
   it: on prod, multi-user and without the opt-in, the CLI never runs, so there is no child to contain. If an
   operator sets `CLAUDE_CLI_SHARED_UID_ACCEPTED=true`, the child runs at 999 and R-030's isolation is gone
   by that operator's explicit choice. Compose and `.env.example` must never default the opt-in on (pinned).
   R-030 should be annotated "superseded by SEC-006 F: refused, not isolated; re-closed by option B".
4. **The 2026-10-10 `data/` `750` decision.** `750` with owner 999 kept uid 10001 out of tenants' files. Under
   F it protects **nothing** against the CLI: a spawned child is uid 999, the owner. It still protects
   against other host and container uids, so keep it. Against the CLI, the protection is the refusal: only
   while the opt-in is off. Under option B the sidecar has no `data/` mount and the point is moot.
5. **HOME and the login dir.** The CLI's `HOME` on each AI pool is `/tmp/claude-home`, a tmpfs with
   `uid=999` and `mode=0700`, never `/`, `/root`, `/app`, `data/` or the login mount. The host login dir is
   owned by 999 at `0700`/`0600`; the preflight and setup scripts never suggest a wider `chmod` (pinned).
   Residual: the single-file mounts at `/root/.claude/*` are now unreachable (uid 999 cannot enter `/root`),
   so the host-login fallback reads `CLAUDE_HOST_CREDENTIALS_FILE` under `/run/claude-host` only. That is an
   availability point, not a floor one.
6. **Pins assume uid 999 for `studyaio`.** The Dockerfile allocates it with `useradd -r` (first system
   account on python:3.12-slim, observed 999). A pin holds that it stays the first system account; pinning
   `-u 999 -g 999` explicitly is recommended (`devops`).
7. **Metrics.** `studyaio_claude_cli_spawn_refusals_total{stage,outcome,error_class}` carries only literals and
   a class name; it is the one reviewed `error_class=<local>` site in `test_floor2_metrics_labels.py`.
8. **Floor-tier repair.** Twenty-seven spawn pins and ten more (37 in all) hit the guard on a non-root
   developer run, and the Sentry pin passed *vacuously* (a refusal is an `AgentError` too). Each now names
   the deployment it is about: `cli_shared_uid_opt_in` (non-root pool, opt-in; the path prod reaches when
   it spawns) or `cli_root_worker` (the AGENT-01 drop). Both pin `os.geteuid`, so the tier means the same as
   root (CI) and as a developer, and the Sentry pin asserts the CLI was reached.

### 2026-10-16, M34 S2/S3 (M34-S2-SEC-008, M34-S3-BACKEND-012)

Stripe dedupe and ordering in Postgres; case-insensitive course lookup on card/quiz add; the
`LOGIN_THROTTLE_UNAVAILABLE{action}` counter; `GET`/`PATCH /api/onboarding`. Review:
`docs/gates/M34/sec008-012-safety.md`. Verdict: APPROVE.

1. **B7 hardened.** Claim (insert-or-skip on the unique event id) and effect share one transaction: a failed
   effect rolls the claim back, so Stripe's retry applies, and a crash can no longer leave a dedupe mark
   without its effect. The watermark is read under `pg_advisory_xact_lock` on the customer (contracts-safety
   R2), and an event naming no customer skips ordering. A stale event is committed as `stale`, so its replay
   is a no-op.
2. **`stripe_webhook_events` belongs to nobody.** It holds Stripe's event id, type, customer id, `created` and
   our decision: no `user_id`, payload or email. No route reads it. It is in `GLOBAL_TABLES` (the account
   delete loop skips it) and `_tenant.UNOWNED_TABLES` (the floor-1 sweep classifies it).
3. **Account deletion unlinks, never deletes (R4).** `_unlink_stripe_events` nulls `stripe_customer_id` with an
   `UPDATE` on the deleted user's customers, read from `subscriptions` before that table's rows go. The event
   rows and their dedupe survive (ruling 3, floor 4); the pseudonymous link to the person does not.
4. **Onboarding (floor 1).** Every statement binds the caller. The `quiz_attempts` branch filters
   `quiz_attempts.user_id` directly since R-010 (M35); it joined `quiz_questions` to `courses` before. `PATCH` updates `users` keyed on
   `users.id == caller`; the body forbids extra fields, so it cannot name a target.
5. **`LOGIN_THROTTLE_UNAVAILABLE{action}` (floor 2).** One label, values `read`, `record`, `clear`, `limit`,
   all literals. Closes the M33-S1-SAFETY-050 residual (a sustained fail-open is now visible on a scrape).
   `ENUM_LABELS` in `test_floor2_metrics_labels.py` holds the closed set.
6. **Residual (pre-existing, not floor 2).** `billing_service` logs Stripe customer ids
   (`subscription_created`, `checkout_completed`, `webhook_subscription_not_found`). A customer id is a
   pseudonymous identifier, not a credential; recommended for `backend`: drop it from those lines, or log a
   hash. The advisory-lock key is a bound parameter carrying the customer id; the request
   engine's `hide_parameters=True` (C6, `app/core/database.py`) keeps it out of error text.

### 2026-10-16, M34 S2 (M34-S2-SEC-013, M34-S2-SEC-014)

OAuth sign-in tokens are no longer stored (`models.secrets-at-rest v2`); Telegram pairing codes are stored as
SHA-256 digests (`models.telegram-pairing-code v1`). Revision `c3e5a7b9d1f2`. Review:
`docs/gates/M34/sec013-014-safety.md`. Verdict: APPROVE.

1. **OAuth tokens (contracts-safety R1).** The callback uses the provider's token once, to fetch the userinfo,
   and discards it. `create_or_link_oauth` takes no token; the link branch stores none; the known-identity
   branch writes `None`, which sweeps a value the previous release wrote during the deploy window. Google is
   no longer asked for `access_type=offline`. The upgrade nulls both columns on every row with one Core
   `UPDATE`; no row is deleted and the identity link (`user_id`, `provider`, `provider_user_id`) is unchanged,
   so sign-in works as before.
2. **Columns kept one release.** `deploy.sh` migrates while the old api still serves and relies on migrations
   being backwards-compatible for one release; the old api's ORM `SELECT` on `oauth_accounts` would fail on a
   dropped column. So the columns stay, always NULL and still `EncryptedText` (a straggler write is
   ciphertext), and stay in `MUST_ENCRYPT` and `RAW_SECRET_COLUMNS`. `models.secrets-at-rest v3` drops them.
3. **Downgrade (OAuth).** It changes nothing: the nulled tokens **cannot be restored**. Nothing in `app/` ever
   read them after login, so no older release needs them. The last copies are ciphertext in the pre-deploy dump.
4. **Pairing code.** `generate_link_token` stores only `hash_magic_link_token(code)` and returns the plaintext
   once to its own user. `verify_link` looks up by digest in SQL; presenting the stored digest is a miss, so a
   database dump no longer lets anyone pair a chat with an account. Neither the code nor its digest is logged.
   The upgrade nulls every pending code (unused codes stop working, per the user's 2026-10-16 decision) and
   keeps every linked chat.
5. **Downgrade (Telegram).** It nulls every digest too: the older code compares plaintext, so a stored digest
   presented as a code would match. Pending codes are lost on rollback; users click "Link Telegram" again.
6. **Floor 4.** Provider tokens and pending pairing codes are credentials, not uploads or generated content;
   the revision deletes no row in either table.
7. **Residual, accepted.** (a) Already-issued provider tokens stay valid at Google/GitHub until expiry or
   revocation; their scopes are sign-in only, and nothing revokes them at deploy. (b) Deploy window: the old
   api may still write ciphertext tokens (swept on that user's next sign-in, or by v3) and plaintext pairing
   codes (never matched by the new lookup, so inert; the downgrade nulls them); a digest written by the new
   api could be presented to the old api's plaintext comparison by someone reading the database in that
   window. (c) Pairing codes still never expire (R-048, open). (d) Pre-existing, outside this change (not floor
   2 now that a forged `/start` needs the plaintext code): the Telegram webhook's "secret" header is compared
   against `telegram_webhook_url` itself, a URL derivable from the public host, with `!=` rather than
   `hmac.compare_digest`. Recommended for `backend`: a random `TELEGRAM_WEBHOOK_SECRET` registered with
   `setWebhook(secret_token=...)` and compared in constant time. Done in SEC-015, next delta.

### 2026-10-16, M34 S2 (M34-S2-SEC-015, R-052)

The Telegram webhook is authenticated by a dedicated secret (new boundary B10). Review:
`docs/gates/M34/sec015-safety.md`. Verdict: APPROVE.

1. **Check.** `TELEGRAM_WEBHOOK_SECRET` (`SecretStr`) is compared with `hmac.compare_digest` against the header,
   before the body is parsed or the handler runs. A wrong or missing header gets the same 403 as before. The
   webhook URL is no longer the secret: it was derivable from the public host, and the link endpoint returns
   its last segment to every user.
2. **Fail closed.** On a multi-user instance (`SELF_HOSTED` included), an unset secret means every call is
   refused, with one valueless warning per process. Telegram pairing stops until the operator sets the secret
   and runs `python -m app.cli register-telegram-webhook`.
3. **Single-user ruling.** With no secret, single-user mode accepts. That instance has one tenant, and anyone
   who reaches it is already its admin (`check_single_user_mode`). A set secret is still enforced there.
4. **What an authentic update can do (floor 1).** Only `/start <code>`, which pairs the sending chat with the one
   row whose digest matches. A forged update carrying a valid code is now refused before any statement.
5. **Secrets out of output (floor 2).** The secret and the bot token are read only at reviewed sites, never
   returned, never logged by app code. The CLI prints only an httpx error's type name, never its text (which
   can name the bot-token URL). Pinned in a fresh process across success, connect error, timeout, rejection
   and non-JSON reply. The send path's `exc_info` on a refused connection carries no token.
6. **Finding F1, not blocking.** httpx's own INFO line prints the `setWebhook` URL, bot token included.
   It is unreachable: the only caller is the CLI, which logs at WARNING, and both facts are pinned. It is a
   strict `xfail` until `backend` caps the `httpx`/`httpcore` loggers in `configure_logging`.
7. **Residual.** `bot_username` is derived from the webhook URL (functional bug, not a floor). The secret's
   strength is not validated (Telegram enforces 1-256 `[A-Za-z0-9_-]` at registration only). A secret rotation
   refuses updates until re-registration. Pairing codes never expire (R-048).

### 2026-10-22, M34 gate

Consolidates the five M34 deltas above against the deployed code (`main` @ `b637dd2`, deployed 2026-10-18).
Gate review: `docs/gates/M34/floors.md`. Verdict: APPROVE.

1. **What landed after the per-change deltas.** SEC-015 F1 (`9e5e4f7`) and F2 (`5e1eda8`): `configure_logging`
   caps `httpx`, `httpcore`, `googleapiclient`, `stripe`, `requests_oauthlib`, `oauthlib`, `botocore`, `boto3`
   and `urllib3` at `WARNING` whatever `LOG_LEVEL` says, so no `DEBUG` setting puts a bot token, refresh token,
   client secret, STS header or Web Push capability path in the log. `Settings` hides input in validation
   errors, and `TELEGRAM_WEBHOOK_SECRET` must be 32-256 characters of `[A-Za-z0-9_-]`. The deep link uses
   `TELEGRAM_BOT_USERNAME`, so the webhook URL is no longer returned to users. Both strict `xfail`s are plain
   tests now.
2. **SEC-006 F is complete.** The settings API reports Claude Code availability with a secret-free reason,
   refuses a new choice of `claude_code` where the CLI would be refused, and `test-ai` answers 422 without
   spawning (`f3a43d4`). The Dockerfile pins `studyaio` to 999:999. On prod every app-image pool runs as 999
   (Orchestrator, after the deploy). The residual stays as B4 states: with the opt-in or in single-user mode,
   the child shares the worker's uid until the sidecar (option B) lands. Superseded for prod on 2026-12-10
   (IMG-02): prod runs no CLI, so the residual is self-host and dev only.
3. **`data/` on prod** is `750`, owned by 999, with a group that has no members and setgid (R-054, closed
   2026-10-18). Before this, the group was a host system group whose member (the log collector) could list
   `data/`. Under F, this protects tenant files from every host uid except the app's and root.
4. **CI/CD (B9).** `deploy.sh` runs the image's own `secret_box.check_startup()` before migrating, so a
   malformed or test key stops the deploy before the schema changes. `pip-audit` is pinned. The host copy of
   `deploy.sh` can still drift from the repo. Since IMG-01 CI ships two api images (see the 2026-12-10 delta).
5. **Route guards after the dependency lift (B2).** The guards walk effective routes, and an OpenAPI
   cross-check catches a walker that misses a documented operation. At the gate: 171 `/api` routes, 135 swept
   pairs, 113 reaching owned tables, the same as the old walker on the old FastAPI.
6. **Index embed/store split (AI-010).** Vectors are computed before the old chunks are replaced, in one
   transaction, and nothing stored means nothing deleted. A failed or empty embed leaves the index as it was.
   Chunks are a derived index, so this is an availability property (unit-pinned), not floor 4.
7. **Still open.** R-048 (pairing codes never expire). (R-010, join-scoped `review_items` and
   `quiz_attempts` since M31, is closed in M35: see B2.) Every pool still gets the whole `.env`. The `models.secrets-at-rest v3` column drop is due in
   the next release. Option B is in the backlog.

### 2026-12-05, BETA-06 (public landing page and open-beta waitlist, ADR 0008)

Reviewed `task/BETA-landing-waitlist` @ `1648e71` against `origin/main`: `api.waitlist v1`,
`models.waitlist-entries v1`, ADR 0008 with its amendment, the model and migration, `waitlist_service`,
`api/waitlist.py`, the admin waitlist routes, the account-deletion change, the limiter, the guard-test
edits and the UI (`LandingPage`, `components/landing/*`, `WaitlistPanel`, `ProtectedRoute`). Pins:
`services/app/tests/safety/test_beta_public_surface.py`. Verdict: APPROVE, with the operator
conditions in item 9.

> **Corrected by BETA-REC (2026-12-07).** This review assumed every request passed an auth proxy and
> that BETA would open a short path list past it. The public hostname has no auth proxy: the whole
> app, the login funnel included, already faced the internet before BETA. Items 1, 8, 9 and 10(a)
> are corrected in place. Items 2-7 never relied on the proxy and stand. The APPROVE stands.

1. **What changes.** BETA adds the landing page and the public waitlist routes (B11). This review
   treated them as the first requests to reach the app without an auth proxy. That was wrong
   (BETA-REC): the app's own login, MFA and registration already faced the internet, gated in the app
   by invite-only registration.
2. **Floor 1 holds.** `waitlist_entries` has no owner and joins `UNOWNED_TABLES` and
   `GLOBAL_TABLES`. The public route inserts and returns only `{"status": "received"}`. The three
   admin routes are `require_role("admin")`, which is the same scope as `invite_codes`. The scoping-guard exemptions
   for invite and delete are justified: no caller owns an entry, and erasure must reach any of them.
   Only `waitlist_service` and the admin router touch `WaitlistEntry`. A mass-assignment attempt fails:
   both bodies are `extra="forbid"`, `status` and `invite_id` are not request fields, and the invite
   address is the entry's, never the body's.
3. **Floor 2 holds.** Log lines carry an outcome, an entry id, an invite id or a deletion reason,
   never an address, name, institution, field or honeypot value. Metric labels are `outcome` and
   `reason`, both closed sets. The 409 body carries an invite id, and only to an admin. The invite URL goes to the admin who
   minted it, as `POST /api/admin/invites/send` already does. The token is stored only as a hash.
   Nothing new in the tree resembles a secret. The UI bundle inlines only `VITE_SENTRY_*` (a DSN is
   public by design) and `VITE_GOOGLE_CLIENT_ID` (public), and the build emits no source maps.
4. **Floor 3 untouched.** No adapter, gateway or `get_agent` site changed. The public submit reaches no
   mail, no queued task and no AI (pinned).
5. **Floor 4 holds.** A waitlist entry is neither an upload nor generated content, so it is not in
   `CONTENT_MODELS` (pinned in this file and in the contract test). Its two delete sites remove rows from
   `waitlist_entries` only, import no storage, and touch nothing under `data/`. Account deletion removes
   the entry carrying the user's normalised email after reading it from the users row and before
   deleting that row, in the same transaction with no commit of its own. Account deletion is the floor's own exception in
   any case. Deleting an invite sets the entry's `invite_id` to NULL and never removes the entry.
6. **Enumeration.** The body, status and headers are identical for new, duplicate and honeypot.
   Shape errors (`422`) never consult stored rows. The rate limit is per IP, never per address. Timing
   differs: a new address costs an insert and a WAL flush at commit, a duplicate costs an index probe,
   and a honeypot hit costs no statement at all. The gap is well under a millisecond on the
   database against tens of milliseconds of network jitter. Separating it would take hundreds of samples per address at
   30 per hour per IP. Each probe of an address not on the list also *adds* it, so the attacker
   poisons the answer for the next probe. **Accepted at this scale**; revisit if the list
   becomes sensitive (for example, if it ever stores who was rejected).
7. **Abuse.** The brakes are the per-IP limit (fail-closed, moving window), the honeypot, the unique
   index and the 200/254-character caps. Residuals: (a) a validation failure is answered before the
   limiter counts, so `422` traffic is unthrottled, although it writes nothing; (b) request bodies
   are read in full before validation, so the body-size cap is the reverse proxy's job (optional
   hardening, BETA-REC item 5); (c) an IPv6 client
   controls a /64, which is 2^64 separate buckets; (d) there is no global ceiling, so a botnet can fill the table, though only an admin ever sees it
   and every row can be deleted; (e) first write wins, so someone who knows an address can
   pre-register it with a junk name before its owner does. The admin sees the junk, but the invite email
   carries only the admin's note, so nothing the visitor typed is sent to anyone.
8. **CSRF, CORS and the SPA.** The submit takes no cookie, so cross-site submission is no stronger
   than a direct one. It needs a JSON body, so a plain HTML form post answers `422`. Admin routes keep the
   existing `SameSite=Lax` cookies and CORS allowlist, unchanged. Visitor text reaches the admin
   panel only as React text and attributes, never as HTML. The SPA bundle is the same for every path,
   so opening `/` publishes the code of every page, admin pages included. That is acceptable because the API enforces
   every role. The shell must have `GET /api/auth/config`: if that route is blocked, the client treats the
   instance as self-hosted and renders the app shell (whose API calls then answer 401), not the
   landing page. An anonymous visitor's `GET /api/auth/me` (and the `POST /api/auth/refresh` it
   triggers) answer 401 from the app; the client then treats the visitor as signed out.
9. **BETA-OPS: operator path list for the auth proxy. Withdrawn by BETA-REC.** There is no auth
   proxy on the public hostname, so there is nothing to open and nothing to keep closed; both tables
   below are kept only as the record of what was reviewed. The conditions that still apply are
   re-assessed in BETA-REC item 3. As reviewed: open these and nothing else. Match each one
   as an exact path, with the method restricted, after the proxy's own path normalisation; never
   use a prefix or regex on `/api/`:

   | Open past the proxy | Method | Why |
   |---|---|---|
   | `/` (exact) | GET, HEAD | the landing page (`index.html`) |
   | `/assets/*` | GET, HEAD | hashed JS/CSS bundles |
   | `/vite.svg`, `/apple-touch-icon.png`, `/pwa-192x192.png`, `/pwa-512x512.png`, `/manifest.webmanifest` | GET, HEAD | icons and manifest the shell references |
   | `/api/auth/config` | GET | beta status and login options; six instance flags (pinned) |
   | `/api/waitlist` | POST | the waitlist form |
   | `/api/waitlist/removal-requests` | POST | the removal-request form (added BETA-06c, below) |

   Keep behind the proxy (the default is everything else; these are listed because each is tempting
   or dangerous):

   | Path | Why it stays closed |
   |---|---|
   | `/login`, `/register`, `/forgot-password`, `/reset-password`, `/verify-email`, every other SPA path | not needed for the landing page. Opening one serves only the same shell, but its forms would post to closed routes |
   | `/api/auth/*` other than `GET /api/auth/config` | the login funnel. Opening it makes the app's own auth the internet boundary; see conditions below |
   | `/api/admin/*` | admin waitlist and everything else; cookie plus role is not to be the only gate at BETA |
   | `/api/auth/demo-login` | mints a session |
   | `/health`, `/health/*` | reports database and Redis state |
   | `/metrics`, `/docs`, `/redoc`, `/openapi.json` | route inventory and traffic; `OPENAPI_ENABLED` defaults to true |
   | `/sw.js` | not needed by an anonymous visitor; leave it with the app |
   | all webhooks (`/api/billing/webhook`, `/api/calendar/webhook`, `/api/notifications/telegram/webhook`) | not BETA's decision; each has its own authentication and its own exposure review |

   Conditions before opening, checked by the operator:

   - **Real client address.** With the bypass live, submit from two different networks. The access
     log's `client_ip` must show each true address, not the proxy's. A request with a forged
     `X-Forwarded-For: 203.0.113.9` must not show `203.0.113.9`. `FORWARDED_ALLOW_IPS` must list
     every hop between the edge and the API, and nothing a client can reach directly. If the edge
     reaches the API through the UI container, both hops count. Otherwise the per-IP limit becomes one bucket for the
     whole internet (B1): five sign-ups a minute in total, and the same for login and registration.
   - **Body size.** The proxy caps the request body on `POST /api/waitlist` (a few KB is ample).
   - **IPv6.** Either the public listener has no IPv6, or the proxy rate-limits `POST /api/waitlist`
     per /64 in addition to the app's per-address limit.
   - **Unchanged elsewhere.** `JWT_SECRET_KEY` is not the default (startup refuses it anyway),
     `COOKIE_SECURE=true` and `REGISTRATION_MODE` is `invite` or `closed`.
   - **Watch.** `studyaio_waitlist_submissions_total` by outcome and the `limit` series of
     `studyaio_login_throttle_unavailable_total`. A rising `honeypot` or `created` rate is the cue
     for item 10(b).

   **Opening the login funnel is a separate decision.** [BETA-REC: it was already open; the review
   asked for here is BETA-07, and its conditions are re-assessed in BETA-REC item 3.] If the operator
   later opens `/api/auth/*` (for example so that invitees can register, item 10(a)), the app's own
   auth becomes the internet boundary, and that needs its own `safety` review. The preconditions to review then are: per-IP
   limits on every credential route keyed on the real client address, failing closed (SEC-10, in
   place); the per-account login throttle (in place, fails open by design); MFA required for every
   admin account, enforced by an operator check because the app does not enforce it; registration
   kept invite-only; `forgot-password` and `resend-verification` reviewed as public mail triggers;
   OAuth callback URLs restricted to the public origin; `OPENAPI_ENABLED=false`.
10. **Advisory findings (non-blocking).**
    (a) ~~An invite links to `/register?invite=…`, which is behind the proxy.~~ **Withdrawn by BETA-REC:**
    `/register` is public, so an invitee redeems the link on the public site. There is no gap and no
    proxy account to provision.
    (b) `backend`: add a global ceiling on waitlist inserts (for example a second limit keyed on a
    constant) and an IPv6 /64 key for the public route, so the brake does not rest on an edge limit
    (done in BETA-03b, BETA-06c item 5).
    (c) `frontend`: the privacy line says "We store only what you enter here", but the access log
    also records the submitter's IP address and time (`AccessLogMiddleware`), and so do the reverse
    proxies.
    Reword it, for example to "The waitlist stores only what you enter here; our server logs keep your IP
    address briefly to stop abuse", and add the contact address (the `TODO(BETA-04)`) before launch:
    erasure for someone with no account depends on it.
    (d) Account deletion erases the waitlist entry only when the account's email matches it. A person
    who registered with a different address keeps the entry until an admin deletes it. This is documented in the
    ADR consequences and accepted.

### 2026-12-05, BETA-07 (the sign-up funnel past the auth proxy)

> **Corrected by BETA-REC (2026-12-07).** The 2026-12-05 ruling that set this review aside ("the funnel
> stays closed behind the proxy", BETA-06c item 1) rested on a false premise. The public hostname has no
> auth proxy, so Tier F and Tier A were both open before this review was written: it describes the
> deployed exposure, not a future one. Its required conditions C1 and C2 (F1, F2) are met, and F3, F4
> and A1-A3 are resolved too (BETA-08, BETA-06c item 6), all deployed. They are **load-bearing**. The
> parts that assumed a proxy (item 3 entirely; C3's "stays closed", C4's "`/api/admin/*` stays behind
> the proxy", C6's deny list and decoding test; "`/api/auth/oauth/*` stays behind the proxy") do not
> hold and are re-assessed against the app's own controls in BETA-REC item 3.

On 2026-12-05 the user chose to open the sign-up funnel past the auth proxy, so that people invited from the
waitlist can register. This resolves BETA-06 finding 10(a). It makes the app's own authentication the internet
boundary for the first time [BETA-REC: it already was]. Reviewed `task/BETA-landing-waitlist` @ `4abb987`. Pins:
`services/app/tests/safety/test_beta07_signup_funnel.py`, plus the `FUNNEL_ROUTES` tier in
`test_beta_public_surface.py`. Verdict: **APPROVE-WITH-CONDITIONS** (item 5). Until every condition holds,
the funnel stays closed. [BETA-REC: the funnel was never closed; the required conditions C1 and C2 are met
and deployed, and the verdict is re-stated in BETA-REC item 6.]

1. **The funnel alone is not enough.** After registering or signing in, the SPA goes to `/` and calls the
   whole user API: courses, uploads, study, settings and so on. A person with no proxy account who passes
   only the funnel gets a session they cannot use. So the decision has two tiers:
   - **Tier F (funnel):** the pages and routes in item 2;
   - **Tier A (the app):** every other SPA path and every user API route, so that the app's session is the
     only gate in front of tenant data.

   Tier A is safe to open on the app's side. Every route outside `PUBLIC_BY_DESIGN` answers 401 without a
   session (unit `test_endpoint_authn_guard.py`), and floor 1 scopes every owned row to the caller. Tier A
   moves the proxy from **allow-list** to **deny-list**, so the deny list in item 3 becomes load-bearing.
   Opening Tier F without Tier A is safe but useless to an invitee. [BETA-REC: on the public hostname
   both tiers are open and there is no allow list or deny list. The app-side argument above is the
   control that holds.]
2. **Tier F: open in addition to BETA-06.** Exact path, with the method restricted. Query strings pass
   through: `?invite=`, `?token=`, `?error=`, `?mfa=`.

   | Path | Method | Called by |
   |---|---|---|
   | `/login`, `/register`, `/forgot-password`, `/reset-password`, `/verify-email` | GET, HEAD | the SPA pages; their chunks are under `/assets/*`, already open |
   | `/api/auth/login` | POST | password sign-in, **and** the TOTP or backup-code step (the same route with `totp_code`/`backup_code`; there is no separate MFA route) |
   | `/api/auth/register` | POST | `/register?invite=…` |
   | `/api/auth/refresh` | POST | the client's silent refresh on a 401 |
   | `/api/auth/logout` | POST | sign-out |
   | `/api/auth/me` | GET | the session check on every page load (401 when anonymous, pinned) |
   | `/api/auth/forgot-password` | POST | `/forgot-password` |
   | `/api/auth/reset-password` | POST | `/reset-password?token=…` |
   | `/api/auth/verify-email` | POST | `/verify-email?token=…` |
   | `/api/auth/resend-verification` | POST | `/verify-email`; needs a session |

   MFA enrolment (`/api/auth/mfa/setup`, `/mfa/verify`, `/mfa/disable`), `/api/auth/consent`, `PUT /api/auth/me`,
   `/api/auth/change-password` and `/api/auth/account*` are Settings and app calls, so they belong to Tier A.
3. **Stays closed in either tier. Withdrawn by BETA-REC:** there is no proxy deny list on the public
   hostname, and every path below is reachable. The app-side control for each is in BETA-REC item 3.
   As reviewed: use a prefix deny, matched on the path **after** the proxy has percent-decoded
   and normalised it. Uvicorn decodes `%61` to `a` before routing, so a raw-path deny on `/api/admin/` would
   pass `/api/%61dmin/…`.

   | Path | Why |
   |---|---|
   | `/api/admin/*` | every admin power lives here, and only here (pinned both ways). Behind the proxy, a stolen admin password plus a missing MFA still meets the proxy |
   | `/api/auth/oauth/*` (all three routes) | finding F3: OAuth sign-up ignores `REGISTRATION_MODE`. Also `oauth_account_exists` tells a stranger an address has a password account |
   | `/api/auth/demo-login` | mints a session |
   | `/metrics`, `/docs`, `/redoc`, `/openapi.json`, `/health*` | as BETA-06 |
   | `/api/billing/webhook`, `/api/calendar/webhook`, `/api/notifications/telegram/webhook` | unchanged from today; each is its own exposure decision |
4. **Preconditions.** Each is marked **[code: true]** (already true, pinned), **[code: change, owner]** or
   **[operator]**.
   - **Admin MFA.** [code: change, `backend`] It is optional: `require_role` checks the role only
     (`services/app/app/api/deps.py:189`), pinned as a strict xfail (F4). Proposed change:
     `require_role("admin")` answers 403 `{"code": "mfa_required"}` when `user.mfa_enabled` is false,
     except in `SINGLE_USER_MODE`, behind a setting `ADMIN_REQUIRE_MFA` that defaults to true. Until
     that lands: [operator] every admin account has enrolled MFA (the admin user list shows
     `mfa_enabled`), and `/api/admin/*` stays behind the proxy. F4 is a **blocking** precondition for ever
     opening `/api/admin/*`, and advisory while it stays closed. [BETA-REC: `/api/admin/*` is public and
     answers 401 to an anonymous caller; F4 is deployed and is the blocking control it was meant to be.]
   - **OpenAPI.** [operator] `OPENAPI_ENABLED=false` (default true, `config.py:135`). The paths are also on the
     deny list.
   - **Login throttle.** [code: true] Per address: `5/minute` on login, `3/minute` on register,
     forgot-password, reset-password and resend-verification. All fail closed (503) on a store outage
     (SEC-10, pinned). Per account: free for 5 failures, then a doubling delay capped at 5 s within a
     15-minute window. It applies before the password check, so it cannot enumerate, and it fails open.
     Wrong TOTP and backup codes count as failures. There is no lockout, by design (it would be a DoS
     primitive). Residual: the delay holds one request, not the account, so a distributed guesser's rate
     is bounded only by addresses × 5/minute. Every verify of an existing account costs one Argon2id
     hash (64 MiB, argon2-cffi defaults); that is a CPU and memory amplifier at the same rate.
   - **Invite-only and bound.** [operator] `REGISTRATION_MODE=invite`. [code: true] Register redeems
     the invite **before** it creates the user or sends any mail. An email invite (the waitlist's, and
     `/admin/invites/send`'s) is redeemable only by the address it was sent to, and a wrong address
     does not spend it (pinned). [operator] Shared codes (`BETA-XXXXXXXX`, `POST /api/admin/invites`)
     are bearer codes, bound to no address and possibly multi-use. Revoke the unused ones and issue only
     email invites while the funnel is public.
   - **Mail triggers.** [code: true] A stranger cannot make the server mail an arbitrary address.
     Register mails only after a valid invite bound to that address. Resend-verification needs a
     session and mails only the session's own address. The waitlist mails nobody. Forgot-password mails
     only existing accounts, at 3/minute per address, failing closed. Residual, [code: change, `backend`,
     advisory]: there is no per-recipient cooldown, so anyone who knows a member's address can send
     them a reset mail every 20 s from each source address. A silent cooldown (one mail per recipient
     per 5 minutes, same 202) closes it.
   - **Enumeration.** [code: true] Login answers "Invalid email or password" for an unknown address,
     an OAuth-only account and a wrong password alike. Forgot-password answers the same 202 and body
     (pinned). A stranger without a valid bound invite never reaches register's duplicate check.
     [code: change, `backend`, **blocking**]:
     - **F1:** `authenticate_user` raises for an unknown address before any password verify
       (`services/app/app/services/user_service.py:156-160`). A known address costs an Argon2id verify of
       tens of milliseconds, so one login request tells the two apart. Fix: verify against a fixed dummy
       hash on the unknown and no-password branches.
     - **F2:** `forgot_password` awaits the SMTP send inline for a known address only
       (`services/app/app/api/auth.py:425-429`), a gap of hundreds of milliseconds. Fix: deliver out of
       band (FastAPI `BackgroundTasks` or a worker task) so the response never waits on mail.

     Advisory: a holder of a *shared* code can probe register for existing addresses (409); this goes
     away with the shared-code revocation above.
   - **Password policy.** [code: true] 8-128 characters on register, reset and change, stored as
     Argon2id. No breached-password check (advisory). [code: change, `backend`, advisory]
     `LoginRequest.password` has no `max_length` (`services/app/app/api/auth_schemas.py:30`); add 128.
     Meanwhile the proxy's body cap bounds it. [Done by A2; BETA-REC.]
   - **Cookies and CSRF.** [code: true] Every auth cookie is `HttpOnly`, `SameSite=Lax` and
     `Secure=settings.cookie_secure`, and none is set outside `app/api/auth.py`. Every JSON-body funnel
     route refuses `text/plain`, form-urlencoded and multipart bodies with 422, before any database
     call. A cross-site HTML form therefore cannot sign a victim in or out of an account, reset a
     password or redeem an invite. Cross-origin `fetch` meets the CORS allowlist (all pinned).
     [operator] `COOKIE_SECURE=true` (default false, `config.py:112`). Without it, session cookies
     travel over plain HTTP. Advisory, `backend`: refuse to start when `APP_BASE_URL` is `https` and
     `COOKIE_SECURE` is false. Advisory: `POST /api/auth/logout` takes no body, so a cross-site form
     can sign a user out (nuisance only).
   - **`/me` and `/refresh` for anonymous callers.** [code: true] Both answer 401 and set no cookie
     (pinned). `/refresh` has no rate limit; it checks a JWT signature, which cannot be guessed. A refresh
     token is good for 7 days and is revoked only by a password change, a reset or an MFA disable
     (`tokens_valid_from`). Logout clears the browser's cookies but does not revoke the token (accepted).
   - **SPA headers.** [code: true] nginx sets `X-Frame-Options: DENY`, CSP `frame-ancestors 'none'`,
     `form-action 'self'` and `Referrer-Policy: strict-origin-when-cross-origin` at server level. The
     SPA-fallback location declares no `add_header` of its own, so `index.html` keeps them. The API adds
     the same frame and referrer headers (pinned). The referrer policy keeps `?token=` and `?invite=`
     out of cross-origin `Referer`. Advisory, `frontend`/`devops`: CSP `script-src` allows
     `'unsafe-inline'` for the theme snippet in `index.html`; replace it with a hash.
   - **Admin UI.** [code: true] The admin pages ship in the public bundle. That is fine: every admin
     power is under `/api/admin/` and needs `require_role("admin")` (pinned both ways), and, since F4, an
     admin with MFA. [BETA-REC: the prefix is public; it is not behind a proxy.]
   - **Tokens in URLs.** [operator] Reset (1 h), verification and invite tokens travel in query
     strings. The app's access log records the path only. The reverse proxies must not log query strings
     on `/register`, `/reset-password` and `/verify-email`, or must keep those logs briefly.
   - **From BETA-06, now load-bearing for login.** [operator] Verify the real client address
     (two networks, and a forged `X-Forwarded-For` ignored). Set a body-size cap on
     `/api/auth/*`. Rate-limit per IPv6 /64 at the proxy. `DEMO_ENABLED=false`. Unset the OAuth client ids
     while OAuth is closed, so the login page shows no OAuth buttons that lead into the proxy. [BETA-REC:
     the client ids are unset in prod, so no OAuth flow can start (pinned); see BETA-REC item 3, C3.]
     [code: true] The JWT secret cannot be the default (startup refuses).
5. **Conditions to open Tier F + A** (APPROVE-WITH-CONDITIONS). [BETA-REC: both tiers were already
   open. C1 and C2 are met and deployed; C3, C4, C6 and C7 assumed a proxy; each is re-assessed in
   BETA-REC item 3.]
   - **C1** (`backend`): fix F1, the login timing oracle. The strict xfail
     `test_beta07_login_costs_one_password_verify_whatever_the_address` flips.
   - **C2** (`backend`): fix F2, so forgot-password does not wait on mail. The strict xfail
     `test_beta07_forgot_password_does_not_send_mail_inline` flips.
   - **C3** (operator): `/api/auth/oauth/*` stays closed and the OAuth client ids are unset. Re-opening
     needs F3 fixed (`backend`: OAuth creates a user only when `REGISTRATION_MODE` allows it, and in
     `invite` mode only through a bound invite) and its own review.
   - **C4** (operator): `/api/admin/*` stays behind the proxy, and every admin account has MFA
     enrolled.
   - **C5** (operator): `COOKIE_SECURE=true`, `REGISTRATION_MODE=invite`, `OPENAPI_ENABLED=false`,
     `DEMO_ENABLED=false`; unused shared invite codes revoked; the BETA-06 client-address check passed.
   - **C6** (operator): a body-size cap on `/api/auth/*`, no query-string logging on the token pages,
     and the deny list in item 3 matched after decoding. Test that `/api/%61dmin/users` is stopped by
     the proxy.
   - **C7** (Orchestrator/user): open Tier F and Tier A together, knowingly. Tier F alone leaves an
     invitee with an account they cannot use.

   Advisory, not conditions: F4 (admin MFA in code), the forgot-password per-recipient cooldown, the
   login `max_length`, the `COOKIE_SECURE` startup check, the CSP hash and logout CSRF.
6. **Parallel work.** `architect` is amending `api.waitlist` for a public removal-request form and
   tighter limits. Any new unauthenticated route fails
   `test_beta_every_unauthenticated_route_is_classified` (renamed by BETA-REC) until `safety`
   classifies it.
   That is intended: it is a new public surface and gets the same review as the submit route.

### 2026-12-05, BETA-06c (removal route, tighter brakes, and the invite-path ruling)

Reviewed `task/BETA-landing-waitlist` @ `b2da125`: BETA-03b (`POST /api/waitlist/removal-requests`, the
global ceiling on the submit, the per-network key), `api.waitlist v1` as amended, and ADR 0008
amendment (c). Pins: `services/app/tests/safety/test_beta_public_surface.py`. Verdict: **APPROVE**.

> **Corrected by BETA-REC (2026-12-07).** Items 1 and 2 record a ruling whose premise was false: the
> public hostname has no auth proxy, so the funnel was never closed and no invitee needs a proxy
> account. Item 3's "defence in depth" is wrong: BETA-08 is load-bearing. Item 6's last bullet is
> withdrawn. The removal route and the brakes (items 4 and 5) stand; their mentions of the proxy path
> list are corrected in place. The APPROVE stands.

1. **[Withdrawn by BETA-REC.] User ruling, 2026-12-05: the self-service sign-up funnel stays CLOSED.** BETA-07's Tier F and
   Tier A are not opened. Login, register, the password and verification flows, OAuth, `/api/admin/*`
   and every other route stay behind the auth proxy. The proxy bypasses exactly the BETA-06 item 9
   list, which now includes the removal route. Opening the funnel later needs a new ADR 0008
   amendment and a fresh `safety` review; BETA-07's conditions alone do not authorise it.
2. **The invite path. [Withdrawn by BETA-REC:** there is no proxy step. The admin uses the waitlist
   Invite action and the invitee registers on the public site with the link (ADR 0008 Decision 22).
   The operator steps below, creating a proxy account per invitee and removing it later, lapse.**]**
   As ruled: inviting from the waitlist still issues an app invite bound to the entry's
   address. Invitees still pass the auth proxy to reach `/register`, so the operator creates an
   auth-proxy account for each invitee **before** sending the invite. The app neither creates nor
   manages proxy accounts. This resolves BETA-06 finding 10(a). Consequences: each invitee holds two
   credentials (proxy and app); invitations are manual and low-volume (accepted for a closed beta);
   and the proxy remains the internet boundary in front of the app's own login, so a weakness in the
   app's auth is reachable only by people the operator has admitted. [operator] When an invitee's
   app account is deleted, or an invite is revoked, remove their proxy account too.
3. **The auth hardening ships anyway, as BETA-08.** F1 (login timing oracle), F2 (forgot-password
   waits on mail), F3 (OAuth sign-up ignores `REGISTRATION_MODE`), F4 (admin routes require MFA,
   `ADMIN_REQUIRE_MFA`, default true), A1 (forgot-password per-recipient cooldown), A2 (consistent
   password length bounds, including `LoginRequest.password`) and A3 (refuse to start with an `https`
   base URL and insecure cookies) are implemented as defence in depth, so the proxy is not the
   only control on login, reset and admin access. [BETA-REC: there is no proxy in front of login,
   reset or the admin API on the public hostname; these are the controls, and load-bearing.] BETA-08 landed on the branch the same day; its
   review is item 6.
4. **Public-surface delta: `POST /api/waitlist/removal-requests`.** Unauthenticated and
   internet-facing, classified in `LANDING_ROUTES` (renamed from `PROXY_BYPASS_ROUTES` by BETA-REC) as
   an exact path, POST only (pinned: a GET would let a link or
   a crawler file requests).
   - **Response.** `202 {"status": "received"}` for flagged, no-change (unknown or already flagged)
     and honeypot alike; the response model's fields are pinned to `{"status"}`. Shape errors (`422`)
     never consult stored rows.
   - **Write.** One `UPDATE waitlist_entries SET removal_requested_at = now WHERE email = :email AND
     removal_requested_at IS NULL`. Each entry is written at most once, however often it is asked, so
     the route cannot be used to churn the table. A honeypot hit issues no statement.
   - **Brake.** `rate_limit_waitlist_removal = "3/minute;10/hour"`, keyed by `waitlist_client_key`
     and by nothing else, failing closed under the `/api/waitlist` prefix. Pinned: the default string,
     the key function, the windows as ceilings, and that the route reads that setting. No global
     ceiling: it inserts nothing, and its writes are bounded by the number of entries.
   - **Floor 1.** Returns no row; only `waitlist_service` touches the table (pinned, unchanged).
   - **Floor 2.** One log event, `waitlist_removal_request`, with `outcome` only.
     `studyaio_waitlist_removal_requests_total` has the single label `outcome`, and every increment
     passes a literal from `WAITLIST_REMOVAL_OUTCOMES` (`flagged`, `no_change`, `honeypot`). Pinned by
     AST, so a label carrying a submitted value fails the suite.
   - **Floor 3.** No mail, task or AI call (the no-amplification pin now covers both routes).
   - **Floor 4.** The request deletes nothing and updates only `waitlist_entries` (pinned). Removal
     stays an admin action or account deletion, as in BETA-06 item 5.
   - **Enumeration.** Timing differs as for the submit (an `UPDATE` with a WAL flush, against an index
     probe, against no statement), and is accepted on the same grounds (BETA-06 item 6), at 10 per hour
     per network.
   - **Abuse, residual (accepted).** The caller is not authenticated, so anyone who knows an address
     can flag its entry. The flag only queues it for an admin; nothing is lost if the admin declines.
     Advisory, operator: for a flagged entry that has not been invited yet, deleting is harmless; for
     an invited one, confirm by mail to the address first.
   - **CSRF.** No cookie is read and the body must be JSON, so a cross-site form gains nothing.
5. **BETA-06 residuals closed by BETA-03b.** Item 7(c): the per-network key buckets IPv6 by its /64 and
   an IPv4-mapped address with its IPv4 address (pinned with examples; the key reads no header,
   pinned). Item 7(d): the submit now has a shared bucket, `200/hour;2000/day` keyed on a constant
   (pinned as ceilings, plus the exact default). New residual: a flood that spends the shared bucket
   keeps real visitors off the waitlist for up to a day. Accepted: it loses no data, and the operator
   can raise the setting. The proxy-side /64 limit in BETA-06 item 9 becomes defence in depth rather
   than a condition. [BETA-REC: an edge rate limit on the two waitlist POSTs is optional hardening,
   BETA-REC item 5.]
6. **BETA-08 reviewed: BETA-07 F1-F4 and A1-A3 resolved.** Reviewed at `0d9ccee`. The four strict
   xfails in `test_beta07_signup_funnel.py` XPASSed and are replaced by behavioural pins; every pin
   below was watched failing with its fix reverted.
   - **F1, resolved.** `authenticate_user` runs one Argon2id verify on every path: against the
     stored hash, or against a per-process dummy hash for an unknown address or a password-less
     account, which is then refused whatever the verify returns. Pinned for both branches.
   - **F2, resolved.** `forgot_password` mints the token, commits, then queues the mail with
     `BackgroundTasks`; no SMTP send is awaited in the handler. Delivery failures are logged, never
     raised.
   - **F3, resolved.** `create_or_link_oauth` raises `RegistrationClosedError` before creating a user
     unless `REGISTRATION_MODE=open`; `invite` mode refuses too, since a redirect carries no invite.
     Known identities and existing password-less accounts are unaffected. Pinned for `invite` and
     `closed`: no row is added.
   - **F4, resolved.** `require_role("admin")` raises `MfaRequiredError` (403, `code: mfa_required`)
     for an admin without MFA, behind `ADMIN_REQUIRE_MFA`, default true (pinned), except in
     `SINGLE_USER_MODE`. [operator] Enrol MFA on every admin account before deploying BETA-08, or
     the admin panel locks them out until they do (enrolment is a Tier A Settings call and still works).
   - **A1, resolved.** Forgot-password takes a per-recipient slot first: `SET NX EX 300` on
     `reset_cooldown:` plus an HMAC-SHA256 of the normalised address, keyed with the JWT secret, so
     the store never holds the address. A request inside the window answers the same 202 and body,
     mints no token and sends no mail (pinned). A store outage fails open, counted on
     `studyaio_login_throttle_unavailable_total{action="limit"}`; the route's per-address `3/minute`
     still applies and fails closed.
   - **A2, resolved.** `LoginRequest.password` is capped at 128, the same ceiling as register, reset
     and change-password (pinned at 128 and 129).
   - **A3, resolved.** `check_cookie_secure()` runs in the lifespan startup and refuses to start when
     `APP_BASE_URL` is `https` (any case) and `COOKIE_SECURE` is false (pinned, and pinned as called).
   - **New counter, floor 2.** `studyaio_auth_hardening_total{outcome}` (`app/core/auth_metrics.py`).
     The only label is `outcome`, an existing allowed name, and every `.labels(...)` site passes a
     literal from the closed set `login_dummy_verify`, `reset_cooldown_suppressed`,
     `oauth_signup_refused`, `oauth_link_refused`, `admin_mfa_required`. The generic
     `test_floor2_metrics_labels.py` already covers it (allowed label, value a literal or the
     reviewed local `outcome`); a specific pin in `test_beta07_signup_funnel.py` also holds the
     closed set and that every outcome is in use. No address, user id or provider text.
   - ~~**Still closed, by ruling, not by these conditions.**~~ **Withdrawn by BETA-REC.** The funnel
     and `/api/auth/oauth/*` were never behind a proxy on the public hostname. BETA-07's C1 and C2 are
     met and F3 is fixed; C3-C7 are re-assessed in BETA-REC item 3. Leave the OAuth client ids unset
     until a provider is enabled with its own review (BETA-REC item 3, C3).

### 2026-12-07, BETA-REC (the real public exposure; BETA approvals re-assessed)

Reviewed `task/BETA-REC-records-fix` @ `d7039dc` (ADR 0008 amendment (d), Decisions 19-24) against the
deployment as the Orchestrator verified it on 2026-12-07 from the operator's reverse-proxy configuration
and from live requests made from the internet. `safety` made no live requests and read no deployment
secrets; the code facts below were checked at `389aedf`, the commit deployed to prod. Pins:
`test_beta_public_surface.py` (reclassified) and `test_beta07_signup_funnel.py` (two new OAuth pins).
Verdict: **APPROVE**, with condition N1 (item 6).

1. **What is deployed.** The public hostname has **no auth proxy**, deliberately. A request goes from a
   CDN edge to an edge reverse proxy, then to an internal reverse proxy, then to the app. The app owns
   authentication, and registration is gated only in the app, by `REGISTRATION_MODE=invite`. Live, from
   the internet: `/` answers 200 (the landing page); `GET /api/auth/config` answers 200 with invite mode
   and no OAuth providers; `GET /api/admin/waitlist` answers 401 from the app. The client address
   reaches the app as a single `X-Forwarded-For` value, set from the CDN's connecting-IP header. The
   edge reverse proxy accepts traffic from the CDN only, so a client cannot forge that value. A second,
   internal hostname sits behind an auth proxy and is restricted to admins; it is not the public path.
2. **What that means.** The whole sign-in funnel was public before BETA: login, invite registration,
   password reset, email verification and the OAuth routes. So was every user API route (Tier A),
   answering 401 without a session. BETA-06, BETA-07 and BETA-06c were written on the premise that an
   auth proxy stood in front of all of it. That premise was false, and the 2026-12-05 ruling built on
   it ("the funnel stays closed behind the proxy; a proxy account per invitee") has no effect: there
   was nothing to keep closed and no proxy to give invitees accounts on. Consequences:
   - **BETA-08 is load-bearing.** F1 (login timing oracle), F2 (forgot-password waits on mail), F3
     (OAuth sign-up ignores `REGISTRATION_MODE`), F4 (admin routes require MFA, `ADMIN_REQUIRE_MFA`
     default true), A1 (per-recipient reset cooldown), A2 (login password ceiling) and A3 (refuse
     `https` with insecure cookies) are the controls on the public funnel and the admin API, not defence
     in depth. All seven are in `389aedf` (checked: the dummy-hash verify, the `BackgroundTasks` reset
     mail, `reset_cooldown.claim`, `RegistrationClosedError` in `create_or_link_oauth`, and
     `admin_require_mfa` in `require_role`). Removing or weakening any of them, `ADMIN_REQUIRE_MFA`
     included, needs an ADR 0008 amendment and a `safety` review (Decision 21).
   - **Invite-only registration is the only gate on account creation** (`register` redeems a bound
     invite before it creates a user or sends mail; F3 closes the OAuth side door). Setting
     `REGISTRATION_MODE=open` needs a new amendment and review (Decision 23).
   - Between the funnel's opening (before BETA) and BETA-08's deploy, F1 and F2 let a stranger tell
     registered addresses from unregistered ones by timing, F3 would have let OAuth create accounts
     had a provider been configured (none was), and admin MFA was optional. That window is closed;
     whether any admin account lacked MFA during it is for the operator to judge from the admin list.
3. **BETA-07's conditions, re-assessed against the real exposure.**
   - **C1 (F1): met, deployed.** Pinned by `test_beta08_f1_login_costs_one_password_verify_whatever_the_address`.
   - **C2 (F2): met, deployed.** Pinned by `test_beta08_f2_forgot_password_sends_mail_after_the_response`.
   - **C3 (OAuth stays closed, client ids unset): its premise does not hold, its intent does.** The
     OAuth routes are public, as they always were. What holds instead, all in the app:
     (i) no provider has a client id in prod (live `GET /api/auth/config`), so
     `GET /api/auth/oauth/{provider}` answers 400 with no redirect and no state cookie, and no flow can
     start (new pin `test_betarec_oauth_redirect_refuses_an_unconfigured_provider`);
     (ii) the callback needs a state bound to this browser's cookie and to Redis, which only a started
     flow mints, and code exchange fails without a client id;
     (iii) F3: a new identity creates no user unless `REGISTRATION_MODE=open`, so even a configured
     provider cannot create accounts in invite mode (`test_beta08_f3_…`);
     (iv) the BETA-07 enumeration note on `oauth_account_exists` is closed: "sign-up refused" and
     "link required" answer with the same redirect and cookies (new pin
     `test_betarec_oauth_callback_refusals_are_indistinguishable`);
     (v) `POST /api/auth/oauth/mfa` needs a signed pending-MFA cookie that only a provider leg mints,
     and is throttled per address and per account.
     New rule replacing C3: **enabling an OAuth provider in prod is a `safety` review**, not an env
     change: callback URL restricted to the public origin, and a check that F3 still refuses in invite
     mode on the deployed build.
   - **C4 (`/api/admin/*` behind the proxy, admins enrolled in MFA): first half does not hold.**
     `/api/admin/*` is public on the public hostname and answers 401 anonymous (live). The controls are
     `require_role("admin")` on every admin power, all of which live under the one prefix
     (`test_beta07_every_admin_power_lives_under_api_admin`), plus F4. F4 fails closed: an admin without
     MFA is refused (403 `mfa_required`), not let through. It is only as strong as `ADMIN_REQUIRE_MFA`
     staying true in the prod env, which `safety` cannot observe from outside: condition N1.
   - **C5 (operator settings).** `REGISTRATION_MODE=invite`: verified live. `COOKIE_SECURE=true`:
     enforced by A3 whenever `APP_BASE_URL` is `https` (startup refuses otherwise). `DEMO_ENABLED=false`,
     `OPENAPI_ENABLED=false`, unused shared invite codes revoked, and the real-client-address log check:
     not observed by `safety`; carried into N1 as verifications. The header source is settled (item 1);
     what remains is that `FORWARDED_ALLOW_IPS` trusts every hop between the edge and the app and nothing
     a client reaches directly, shown by two networks' requests logging two true addresses.
   - **C6 (body cap, no query-string logging on token pages, decoded deny list).** The deny list and its
     `%61dmin` test are withdrawn: there is no deny list, and `require_role` does not depend on how the
     path was spelled. The body cap is optional hardening (item 5); A2 already bounds the password field.
     Query strings on `/register`, `/reset-password` and `/verify-email` carry bearer tokens; the reverse
     proxies should not log them, or keep those logs briefly (advisory, operator, unchanged).
   - **C7 (open both tiers together): moot.** Both were open.
   - **BETA-07 advisories:** F4, the reset cooldown, the login `max_length` and the `COOKIE_SECURE`
     startup check are done (BETA-08). Still open and still advisory: the CSP `'unsafe-inline'` hash
     (`frontend`/`devops`) and logout CSRF (nuisance only, accepted).
   - **BETA-06 operator conditions:** the path lists of BETA-06 item 9 and the proxy-side /64 limit are
     withdrawn (the app keys on the /64 itself, BETA-03b). The "unchanged elsewhere" and "watch" items
     stand, in N1 and as they were.
4. **Operator steps that no longer apply.** Opening proxy paths for the landing page (BETA-06 item 9);
   keeping the funnel, `/api/auth/oauth/*` or `/api/admin/*` behind a proxy deny list and testing it
   with an encoded path (BETA-07 item 3, C4, C6); creating an auth-proxy account for each invitee before
   inviting, and removing it when the account is deleted or the invite revoked (BETA-06c item 2). The
   invite path is the waitlist Invite action and the public `/register?invite=…` link (Decision 22).
5. **Advisories (non-blocking).**
   - **Body cap, operator.** The reverse proxy caps the request body on `POST /api/waitlist` and
     `POST /api/waitlist/removal-requests` at a few KB (Decision 24). The app reads a body in full before
     validation, so without a cap a 422 costs the app the whole body. If the request path passes the
     SPA's nginx, its default 1 MB limit already applies to every `/api/` body.
   - **Edge rate limit, operator.** A rate-limit rule at the CDN edge for those two POSTs, in front of
     the app's own fail-closed limits (Decision 24).
   - **BETA-REC-3, `backend` — closed (MR !67, `3c8a73f`, `safety` APPROVE 2026-12-07).** (a)
     `GET /api/auth/oauth/{provider}` (`oauth_redirect`) used to write an OAuth state key to Redis
     before checking that the provider was configured, with no rate limit, so an anonymous caller could
     write keys at line rate with OAuth off; Redis also backs the fail-closed auth limiter. It now builds
     the authorize URL (which checks configuration) before `store_oauth_state`, so an unconfigured or
     unknown provider answers 400 and writes nothing, and it is limited to `10/minute` per client
     address. (b) `POST /api/calendar/webhook` used to act on any existing sync id with no channel
     token. It now checks `X-Goog-Channel-Token` with `gcal_service.verify_channel_token` (constant
     time, against `channel_token_for(sync_id)`: HMAC-SHA256 over the sync id, keyed by a subkey of the
     server secret under a domain-separation label) **before** any lookup, so a missing, wrong or
     foreign-channel token answers 401 whether or not the sync exists, and no pull runs. Rejections
     count in `studyaio_gcal_webhook_rejected_total` (unlabelled) and log the reason, never the token.
     Pinned by `tests/integration/test_calendar_sync.py` (missing / wrong / foreign token → 401, no
     pull). Verified on prod after deploy: an unknown provider → 400; a channel id with no token → 401.
     Neither touches a floor. Residual advisories:
     - The webhook has no rate limit. A flood of bad tokens costs one HMAC, one counter increment and
       one log line each (log volume only; no lookup, no pull).
     - No route-specific pin proves the OAuth redirect's limit fails closed when Redis is down; it
       relies on the shared limiter's behaviour.
     - Nothing registers a Google watch channel today. Any future watch registration must pass
       `channel_token_for(sync_id)` as the channel `token`, and every channel must be re-registered
       after a JWT secret rotation, since the token derives from that secret and old channels would
       then be refused with 401.
   - **Probes and docs.** `/health/ready` reports database and Redis up or down; `/docs`,
     `/redoc` and `/openapi.json` exist while `OPENAPI_ENABLED` is true. The SPA's nginx proxies only
     `/api/`, so on that path they fall through to the SPA shell. If a reverse proxy routes them to the
     app directly, they are public: check in N1.
6. **Verdict on the BETA approvals.**
   - BETA-06 (landing page and waitlist): **APPROVE stands.** Its floor findings never relied on the
     proxy.
   - BETA-06c (removal route and brakes): **APPROVE stands** for items 4-6; items 1-2 withdrawn.
   - BETA-07 (the funnel as an internet boundary): the required conditions C1 and C2 are met and
     deployed, F3 and F4 are deployed, and the proxy-dependent conditions are replaced by the app-side
     controls in item 3. **APPROVE**, with one new condition:
   - **N1 (operator, task BETA-REC-OPS; Orchestrator to schedule):** confirm, without printing any
     secret, that in the prod env `ADMIN_REQUIRE_MFA` is unset or true and `DEMO_ENABLED` is false
     (`demo_enabled` in the public `GET /api/auth/config` shows it), that `/docs`, `/redoc`,
     `/openapi.json`, `/metrics` and `/health/ready` do not reach the app from the internet, that no
     unused shared invite code is live, and that the access log shows the true client address for
     requests from two different networks. **If `ADMIN_REQUIRE_MFA` is false in prod, this verdict is
     VETO** until it is set back: the admin API would then sit on the internet behind a password alone.
     The other N1 items are hardening checks whose failure is an advisory, not a veto.

### 2026-12-10, IMG-02 (prod runs no Claude CLI; two api images)

Follow-up to IMG-01 (`51ffb66`), which moved `docker-compose.prod.yml` to `studyaio-api-slim` (the same
Dockerfile built with `INSTALL_CLAUDE_CLI=false`) and removed the worker Claude-login mounts there.

1. **B4 on prod is closed by absence.** Prod's AI pools ran non-root with no shared-uid opt-in, so the adapter
   already refused `claude_code` there (SEC-006 F). Now there is no binary to refuse and no login mounted: the
   residual (a child at the worker's uid reading `/proc/<worker>/environ`, the login mount and every tenant's
   `data/`) cannot occur on prod. It still applies to self-host and dev with the opt-in or in single-user mode,
   which keep the full image and the login mount.
2. **The leftover `CLAUDE_HOST_*` variables on prod are inert.** `CLAUDE_HOST_OAUTH_TOKEN_FILE` and
   `CLAUDE_HOST_CREDENTIALS_FILE` still name paths under `/run/claude-host/`, which is not mounted. Nothing
   reads them without the CLI. The pins now let a CLI-less pool drop them, and still fail on a repoint, on base
   losing them, or on any pool that ships the CLI dropping them. "CLI-less" is derived from the tracked CI file
   and the overlay's image, not from a list of overlay names, so a future overlay on the full image stays pinned.
3. **New floor-2 pins** (`test_floor2_claude_login_mounts.py`): the Dockerfile default is `true`; only one CI
   job, under its own image name, turns it off; no service on the slim image mounts a Claude login; only
   `docker-compose.prod.yml` may run the slim image, so self-host and dev cannot lose the CLI silently. Each was
   watched to fail against a deliberately broken tree (FLOORS.md rows).
4. **B9: two api images.** Both are built from one commit behind the same gate jobs and share the SHA tag, as
   separate repositories. Residual: a host that pulls the other repository gains or loses the CLI. The overlay
   names the image and the floor tier pins which overlay may name the slim one.
