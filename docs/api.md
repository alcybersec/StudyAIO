# StudyAIO API Reference

> Base URL: `http://localhost:8000`
> Interactive docs: `http://localhost:8000/docs` (Swagger UI)

---

## Health

### `GET /health`

Check API server status.

**Response** `200`
```json
{ "status": "ok" }
```

### `GET /health/live`

Liveness probe — confirms the process is running. Never touches the database.

**Response** `200`
```json
{ "status": "ok" }
```

### `GET /health/ready`

Readiness probe — verifies Postgres and Redis connectivity. Used by the Docker
Compose healthchecks and by the deploy workflow's post-deploy check.

**Response** `200` when both are reachable, `503` when either is not:
```json
{
  "status": "degraded",
  "checks": { "database": "ok", "redis": "unavailable" }
}
```

### `GET /metrics`

Prometheus exposition endpoint. Only mounted when `PROMETHEUS_ENABLED=true`
(default `false`).

---

## Authentication

All auth endpoints use HttpOnly cookies for session management. Access tokens expire in 15 minutes, refresh tokens in 7 days.

### `GET /api/auth/config`

Public endpoint (no auth required). Returns auth configuration for the frontend.

**Response** `200`
```json
{
  "self_hosted": true,
  "registration_enabled": false,
  "oauth_providers": [],
  "demo_enabled": false,
  "registration_mode": "open",
  "invite_required": false
}
```

`registration_mode` is one of `open`, `invite`, `closed` (env: `REGISTRATION_MODE`).
`invite_required` is a convenience flag for the sign-up form — it is `true` exactly
when the mode is `invite`. The gate itself is enforced server-side on
`POST /api/auth/register`; this endpoint only tells the frontend what to render.
The public landing page shows "Closed beta" whenever `registration_mode` is not `open`.

### `POST /api/waitlist`

Public endpoint (no auth required). Join the open-beta waitlist (contract `api.waitlist v1`, ADR 0008).

**Body** `{ email: string (≤254), name?: string (≤100), institution?: string (≤200), field_of_study?: string (≤100), website?: string }`
— unknown fields are rejected; `website` is a honeypot and must be left empty.

**Response** `202` `{ "status": "received" }` — the same for a new email, an email already on the list,
and a honeypot hit, so the endpoint cannot be used to check who has signed up
**Response** `422` validation error
**Response** `429` rate limited: per client network (IPv4 address, IPv6 /64; `RATE_LIMIT_WAITLIST`, default
`5/minute;30/hour`) and, shared by every caller, a global ceiling (`RATE_LIMIT_WAITLIST_GLOBAL`, default
`200/hour;2000/day`). The body is the same for both.
**Response** `503` `Retry-After: 5` — the rate limiter's store is unavailable; the endpoint fails closed

### `POST /api/waitlist/removal-requests`

Public endpoint (no auth required). Ask for a waitlist entry to be removed (contract `api.waitlist v1`).
Flags the entry for an admin to delete; nothing is deleted here.

**Body** `{ email: string (≤254), website?: string }` — unknown fields are rejected; `website` is a honeypot.

**Response** `202` `{ "status": "received" }` — the same whether the address was flagged, was already
flagged, is not listed, or the honeypot was filled
**Response** `422` validation error
**Response** `429` rate limited per client network (`RATE_LIMIT_WAITLIST_REMOVAL`, default `3/minute;10/hour`)
**Response** `503` `Retry-After: 5` — the rate limiter's store is unavailable; the endpoint fails closed

### `GET /api/auth/demo-login`

Auto-authenticate as the demo user and redirect to dashboard. Rate limited: 10/minute. Requires `demo_enabled=true` in config and a seeded demo user (ID `00000000-0000-0000-0000-000000000002`).

**Response** `302` Redirect to `/` with Set-Cookie (access_token, refresh_token)
**Response** `404` if demo mode is disabled or demo user not found

### `POST /api/auth/register`

Register a new user. Rate limited: 3/minute. Mints a 24-hour email verification
token and delivers the link best-effort after the commit — delivery failures
never fail registration (see `POST /api/auth/resend-verification`).

Gated by `REGISTRATION_MODE`:

| Mode | Behaviour |
|---|---|
| `open` (default) | Anyone may register; `invite_code` is ignored. |
| `invite` | `invite_code` is required and must be redeemable, else `400`. |
| `closed` | Always `403`, invite code or not. |

In `invite` mode the code is redeemed *before* the user is created, so an invalid
code costs nothing; the redeemed invite's ID is recorded on `users.invite_code_id`.

`invite_code` accepts either flavour: a shared code (`BETA-7F3KQ2MN`) or the raw
token from an emailed invite link, which is 43 characters.

**An emailed invite is redeemable only by the address it was sent to.** Receiving
a forwarded link is not entitlement: `email` must match the invited address,
compared case-insensitively after trimming. A mismatch is refused **without
consuming the single use**, so a stranger with a forwarded link cannot destroy an
invitation the real invitee has not accepted yet. Shared codes name no recipient
and are unaffected.

**Body** `RegisterRequest` — `{ email, username, password, invite_code? }`
**Response** `201` `UserProfileResponse` + Set-Cookie (access_token, refresh_token)
**Response** `400` invite code missing, unknown, expired, revoked, or used up —
all reported identically, so a stranger cannot tell a real code from a guess. A
valid token presented with the wrong `email` is reported distinctly, since
reaching that branch already requires holding the token.
**Response** `403` registration is closed

### `POST /api/auth/login`

Authenticate with email and password. Rate limited: 5/minute. If MFA is enabled, `totp_code` is required. `password` is at most 128 characters (the same ceiling as register and change-password; longer is `422`). An unknown address, and an account with no password, cost one password verify like any other, so response time does not reveal which addresses have accounts.

**Body** `LoginRequest`
**Response** `200` `UserProfileResponse` + Set-Cookie | `401` invalid credentials | `403` MFA code required/invalid

### `POST /api/auth/logout`

Clear auth cookies.

**Response** `200` `{ "detail": "Logged out" }`

### `POST /api/auth/refresh`

Rotate access and refresh tokens using the refresh token cookie.

**Response** `200` `{ "detail": "Tokens refreshed" }` + Set-Cookie | `401` invalid/missing refresh token

### `GET /api/auth/me`

Get current user profile. Requires authentication.

**Response** `200` `UserProfileResponse` | `401` not authenticated

### `PUT /api/auth/me`

Update current user profile. Requires authentication.

**Body** `UpdateProfileRequest`
**Response** `200` `UserProfileResponse`

### `POST /api/auth/change-password`

Change password. Requires authentication.

**Ends every session, including the caller's.** The change stamps
`users.tokens_valid_from`, revoking every token issued up to that moment — the
right posture when the reason for the change is that somebody else has the old
password. The endpoint therefore clears the auth cookies and returns
`session_ended: true`; the client is expected to drop its cached user and send
the caller to `/login` with an explanation. The UI redirects to
`/login?reason=password_changed`.

**Body** `ChangePasswordRequest`
**Response** `200` `{ "detail": "Password changed; please sign in again", "session_ended": true }` with cookie-clearing `Set-Cookie` headers | `401` wrong current password (session left intact)

### `POST /api/auth/forgot-password`

Request password reset. Mints a one-hour, single-use token and emails a link to
`{APP_BASE_URL}/reset-password?token=…`. Always returns 202 — whether or not the
address belongs to an account, and whether or not the mail server accepted the
message — so it cannot be used to enumerate users. Rate limited: 3/minute. The mail is sent after the response, so timing does not reveal whether the account exists. Each address also has a silent cooldown of one reset mail per 5 minutes: a repeat request inside the window gets the same 202 and sends nothing.

Requires `SMTP_HOST` + `SMTP_FROM_EMAIL` to actually deliver; see
`docs/deployment.md` § Transactional Email for the log lines that tell you what
happened.

**Body** `ForgotPasswordRequest`
**Response** `202`

### `POST /api/auth/reset-password`

Reset password with magic link token. Rate limited: 3/minute.

**Body** `ResetPasswordRequest`
**Response** `200` | `401` invalid/expired/used token

### `POST /api/auth/verify-email`

Verify email with magic link token. Tokens come from registration or
`POST /api/auth/resend-verification`; they last 24 hours, are single-use, and
arrive as links to `{APP_BASE_URL}/verify-email?token=…`. OAuth accounts are
verified at signup and never receive one. Nothing gates on the flag — it is a
trust signal.

**Body** `VerifyEmailRequest`
**Response** `200` | `401` invalid/expired/used token

### `POST /api/auth/resend-verification`

Resend the email verification link to the current user. Requires
authentication (so it cannot be used to enumerate or spam arbitrary
addresses). No-op with the same 202 when the email is already verified. Rate
limited: 3/minute. Delivery is best-effort and never changes the response.

**Response** `202` | `401` not authenticated

### `POST /api/auth/mfa/setup`

Generate TOTP secret and QR code. Requires authentication.

**Response** `200` `MFASetupResponse`

### `POST /api/auth/mfa/verify`

Verify TOTP code and enable MFA. Returns backup codes. Requires authentication.

**Body** `MFAVerifyRequest`
**Response** `200` `{ "detail": "MFA enabled", "backup_codes": [...] }`

### `POST /api/auth/mfa/disable`

Disable MFA. Requires authentication.

**Ends every session, including the caller's** — same mechanism and same
contract as `change-password` above. The UI redirects to
`/login?reason=mfa_disabled`.

**Body** `MFADisableRequest`
**Response** `200` `{ "detail": "MFA disabled; please sign in again", "session_ended": true }` with cookie-clearing `Set-Cookie` headers | `403` invalid TOTP code (session left intact)

### `GET /api/auth/oauth/{provider}`

Start an OAuth login. Generates a CSRF state token, stores it in Redis for 10 minutes, mirrors it into a short-lived state cookie, and redirects to the provider's consent screen. `provider` must be `google` or `github`. Rate limited: 10/minute per client address. The provider's configuration is checked before any state is stored, so an unknown or unconfigured provider writes nothing.

**Response** `302` Redirect to the provider, with the state cookie | `400` unknown provider or provider not configured | `429` rate limited | `503` `Retry-After: 5` — the rate limiter's store is unavailable; `/api/auth/` fails closed

### `GET /api/auth/oauth/{provider}/callback`

Provider callback. Validates the state token, exchanges the code for an access token, fetches user info, creates or links the account (filling in the avatar if missing), sets auth cookies, and redirects to `/`.

Signing in with an identity already linked, or linking to an existing account with no password, works in every `REGISTRATION_MODE`. **Creating a new account** follows `REGISTRATION_MODE` like `POST /register`: unless it is `open`, a new identity with no existing user is refused. A redirect cannot carry an invite code, so in `invite` mode invitees register with their invite link. The refusal is the same `302` to `/login?error=oauth_failed` as a provider error, and so is the refusal to link to an account protected by a password: `oauth_account_exists` is no longer returned, so the response cannot be used to find out which addresses have accounts.

**Query** `code`, `state` — or `error` when the user declines

**Response** `302` to `/` with Set-Cookie | `302` to `/login?error=oauth_failed` on a provider error or missing code/state | `400` unknown provider, or no email returned by the provider | `403` invalid or expired state

### `GET /api/auth/account/export`

Download everything the authenticated account owns as a single JSON document.
Covers the same tables account deletion removes, so export and delete cannot
disagree about what is owned. Credential columns (password hash, MFA secret,
magic-link hashes, Stripe IDs) are excluded.

**Response** `200` `{ exported_at, user_id, tables: { <table>: [ …rows ] } }`
with `Content-Disposition: attachment`

### `DELETE /api/auth/account`

Permanently delete the authenticated account and every row it owns, then purge
its uploaded and generated files from storage. Immediate and irreversible —
there is no grace period. Rate limited: 3/minute.

Re-authenticates first: accounts with a password must supply it; OAuth-only
accounts (`has_password: false` on the profile) confirm by sending their own
username in `confirm_username`.

**Body** `AccountDeleteRequest` — `{ password? }` or `{ confirm_username? }`
**Response** `200` `{ detail, rows_deleted }` + cleared auth cookies
**Response** `401` wrong password, or username confirmation did not match

---

## Admin — invite codes

All three require `role=admin`.

### `POST /api/admin/users`

Create an account. The admin never chooses or sees a password: the account is
created with none, and a single-use link lets the new user set their own. The
link is **always** returned, not only emailed — a beta instance often has no
working SMTP, and an admin who cannot deliver the link cannot onboard anyone.

**Body** `{ email, username, role?: "user"|"admin", tier?: "free"|"pro" }`
**Response** `201` `{ user, setup_url, email_sent }` — `setup_url` is a
`/reset-password?token=…` link valid for 24 hours, single use
**Response** `409` email or username already taken
**Response** `400` unknown role or tier

### `DELETE /api/admin/users/{user_id}`

Permanently delete a user and every row they own, reusing the same purge as
`DELETE /api/auth/account`. Irreversible.

Refuses to delete the acting admin (that is what Settings → Data & Privacy is
for) or the last active admin — an admin panel that can lock everyone out of
the instance is a footgun, not a feature.

**Response** `200` `{ detail, rows_deleted }`
**Response** `400` self-deletion, or the last active admin
**Response** `404` unknown user

### `POST /api/admin/users/{user_id}/password-reset`

Mint a password reset link for a locked-out user. Valid 24 hours (longer than a
self-service reset, since an admin has to relay it).

**Response** `200` `{ detail, url, email_sent }`
**Response** `404` unknown user

### `POST /api/admin/users/{user_id}/resend-verification`

Re-issue an email verification link.

**Response** `200` `{ detail, url, email_sent }`
**Response** `400` the email is already verified
**Response** `404` unknown user

> Role, tier and active status are changed through the existing
> `PATCH /api/admin/users/{user_id}`.

### `POST /api/admin/invites`

Mint a registration invite code.

**Body** `{ max_uses?: int = 1, expires_in_days?: int | null = 30, note?: string }`
**Response** `201` `InviteResponse` — `{ id, code, note, max_uses, used_count, uses_remaining, is_redeemable, expires_at, revoked_at, created_at }`

Codes look like `BETA-7F3KQ2MN` and use an alphabet with no `0/O` or `1/I/L`, so
they survive being read off a screen and typed by hand.

### `GET /api/admin/invites`

List every invite code with its redemption state.

**Response** `200` `{ invites: InviteResponse[], total }`

### `DELETE /api/admin/invites/{invite_id}`

Revoke a code so it can no longer be redeemed. Idempotent. The row is kept, not
deleted — the record of who registered with which code is the point.

**Response** `200` `InviteResponse`
**Response** `404` unknown invite

### `GET /api/admin/waitlist`

List open-beta waitlist entries, oldest first (contract `api.waitlist v1`, ADR 0008).

**Query** `status?: "waiting" | "invited"`, `removal_requested?: bool` (`true`: only entries a visitor asked
to have removed; `false`: only the others), `offset?: int = 0`, `limit?: int = 50` (max 100)
**Response** `200` `{ entries, total, offset, limit }`; each entry carries `removal_requested_at` (when a removal
was first requested, or `null`). The invite response's `entry` carries it too.

### `POST /api/admin/waitlist/{entry_id}/invite`

Send an email invite to a waitlist entry through the email-invite service and mark it `invited`.

**Response** `201` `{ entry, invite, invite_url, email_sent }` — `email_sent: false` means the invite exists but the email failed; share `invite_url` by hand
**Response** `400` the invite could not be created
**Response** `404` unknown entry
**Response** `409` `{ detail, code: "waitlist_already_invited", invite_id }` — use the invite resend route instead

### `DELETE /api/admin/waitlist/{entry_id}`

Erase a waitlist entry, whatever its status. A linked invite is left alone; revoke it with
`DELETE /api/admin/invites/{invite_id}`.

**Response** `204`
**Response** `404` unknown entry

---

## Dashboard

### `GET /api/dashboard`

Aggregated dashboard data: pending review count, recent pipeline activity, and course list with stats.

**Response** `200`
```json
{
  "pending_review_count": 3,
  "recent_activity": [
    {
      "pipeline_run_id": "0192...",
      "artifact_id": "0192...",
      "filename": "Week1_Lecture.pdf",
      "stage": "summarize",
      "status": "completed",
      "started_at": "2026-02-28T10:00:00",
      "completed_at": "2026-02-28T10:01:30",
      "duration_ms": 90000
    }
  ],
  "courses": [
    {
      "id": "0192...",
      "code": "CSIT302",
      "name": "Cybersecurity",
      "term": "2025-S1",
      "created_at": "2026-02-28T09:00:00",
      "updated_at": "2026-02-28T10:00:00",
      "weeks_covered": 8,
      "total_artifacts": 13,
      "last_updated": "2026-02-28T10:00:00"
    }
  ]
}
```

---

## Courses

### `GET /api/courses`

List all courses with aggregate stats.

**Response** `200` — `CourseListItem[]`

Each item includes `weeks_covered`, `total_artifacts`, and `last_updated` in addition to base course fields.

---

### `GET /api/courses/{course_code}`

Get course detail with per-week breakdown.

**Path Parameters**
| Param | Type | Description |
|-------|------|-------------|
| `course_code` | string | Course code (e.g. `CSIT302`) |

**Response** `200`
```json
{
  "course": {
    "id": "0192...",
    "code": "CSIT302",
    "name": "Cybersecurity",
    "term": "2025-S1",
    "created_at": "...",
    "updated_at": "..."
  },
  "weeks": [
    {
      "week": 1,
      "titles": ["Introduction to Security"],
      "artifact_count": 2,
      "summary_status": "completed",
      "summary_id": "0192...",
      "flashcard_count": 0,
      "quiz_count": 0
    }
  ]
}
```

**Errors**
| Status | Detail |
|--------|--------|
| 404 | Course not found |

---

### `GET /api/courses/{course_code}/weeks/{week}`

Full detail for a specific course week: course info, summary (if generated), and artifact list.

**Path Parameters**
| Param | Type | Description |
|-------|------|-------------|
| `course_code` | string | Course code |
| `week` | int | Week number |

**Response** `200`
```json
{
  "course": { "...": "CourseResponse" },
  "week": 1,
  "summary": {
    "id": "0192...",
    "course_id": "0192...",
    "week": 1,
    "content_md": "# CSIT302 — Week 1: Introduction...",
    "version": 1,
    "source_artifacts": ["0192..."],
    "created_at": "...",
    "updated_at": "..."
  },
  "artifacts": [
    {
      "id": "0192...",
      "course_id": "0192...",
      "week": 1,
      "title": "Introduction to Security",
      "original_filename": "Week1.pdf",
      "file_type": "pdf",
      "sha256": "abc123...",
      "file_size_bytes": 1048576,
      "status": "summarized",
      "created_at": "..."
    }
  ]
}
```

**Errors**
| Status | Detail |
|--------|--------|
| 404 | Course not found |

---

## Uploads

### `POST /api/uploads`

Upload a lecture file and start the processing pipeline. Accepts PDF, DOCX, and PPTX files.

**Request** — `multipart/form-data`
| Field | Type | Description |
|-------|------|-------------|
| `file` | binary | Lecture file (.pdf, .docx, .pptx) |

**Response** `201`
```json
{
  "artifact_id": "pending",
  "filename": "Week1_Lecture.pdf",
  "status": "processing",
  "pipeline_task_id": "abc123-..."
}
```

**Errors**
| Status | Detail |
|--------|--------|
| 400 | Missing filename or unsupported file type |
| 409 | Duplicate file (SHA-256 match). Body includes `existing_artifact_id`. |
| 500 | Failed to save file |

---

### `POST /api/uploads/batch`

Batch upload multiple lecture files in a single request. Returns per-file results with succeeded/failed/duplicate counts. Rate limited: `RATE_LIMIT_UPLOADS` (default 10/minute).

**Request** — `multipart/form-data`
| Field | Type | Description |
|-------|------|-------------|
| `files` | binary[] | Multiple lecture files (.pdf, .docx, .pptx) |

**Response** `201`
```json
{
  "total": 5,
  "succeeded": 3,
  "duplicates": 1,
  "failed": 1,
  "results": [
    { "filename": "Week1.pdf", "status": "processing", "artifact_id": "pending" },
    { "filename": "Week2.pdf", "status": "processing", "artifact_id": "pending" },
    { "filename": "Week3.pdf", "status": "processing", "artifact_id": "pending" },
    { "filename": "Week1.pdf", "status": "duplicate", "artifact_id": "0192..." },
    { "filename": "notes.txt", "status": "error", "error": "Unsupported file type: .txt" }
  ]
}
```

**Errors**
| Status | Detail |
|--------|--------|
| 400 | No files provided |

---

### `GET /api/uploads/{artifact_id}/status`

Get pipeline run history for an uploaded artifact.

**Path Parameters**
| Param | Type | Description |
|-------|------|-------------|
| `artifact_id` | string | Artifact UUID |

**Response** `200` — `PipelineRunResponse[]`
```json
[
  {
    "id": "0192...",
    "artifact_id": "0192...",
    "stage": "ingest",
    "status": "completed",
    "error_message": null,
    "started_at": "2026-02-28T10:00:00",
    "completed_at": "2026-02-28T10:00:05",
    "duration_ms": 5000
  }
]
```

**Errors**
| Status | Detail |
|--------|--------|
| 404 | Artifact not found |

---

### `POST /api/uploads/{artifact_id}/retry`

Retry a failed artifact, resuming from the stage that failed rather than from the start. The artifact status is reset to the state that precedes that stage (`classify` → `ingested`, `extract` → `classified`, `summarize` → `extracted`, `index` → `summarized`, `assets` → `indexed`).

**Response** `200` `RetryResponse`
```json
{
  "artifact_id": "0192...",
  "status": "extracted",
  "retrying_from_stage": "summarize"
}
```

**Errors**
| Status | Detail |
|--------|--------|
| 400 | Artifact status is not `failed`, or no failed pipeline run exists |
| 404 | Artifact not found |

---

### `GET /api/uploads/pipeline-events`

Server-Sent Events (SSE) stream for real-time pipeline progress.

Scoped to the caller: the stream subscribes only to the caller's own event
channel (`pipeline:events:{user_id}`), so it can never carry another user's
events. `artifact_id` narrows that stream further — it cannot widen it, and
naming another user's artifact yields nothing.

The connection re-checks the caller's session every 30 seconds and closes if the
account is deactivated or the session has been revoked (password change, MFA
disable), so a revoked session does not keep an open stream.

**Query Parameters**
| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `artifact_id` | string | `""` | Narrow events to one of the caller's artifacts (empty = all of the caller's) |

**Event Format**
```
event: pipeline
data: {"artifact_id": "0192...", "stage": "classify", "status": "completed"}
```

`message` is present on some events and is safe to display. Raw exception text
is deliberately not published — a failed stage sends `status: "failed"` with no
`message`, and the detail stays in the server logs.

---

## Summaries

### `GET /api/summaries/{summary_id}`

Get a generated weekly summary by ID.

**Path Parameters**
| Param | Type | Description |
|-------|------|-------------|
| `summary_id` | string | Summary UUID |

**Response** `200`
```json
{
  "id": "0192...",
  "course_id": "0192...",
  "week": 1,
  "content_md": "# CSIT302 — Week 1: Introduction\n\n## Key Concepts\n...",
  "version": 1,
  "source_artifacts": ["0192..."],
  "created_at": "...",
  "updated_at": "..."
}
```

**Errors**
| Status | Detail |
|--------|--------|
| 404 | Summary not found |

---

## Review Items

### `GET /api/review-items`

List review items, filtered by status.

**Query Parameters**
| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `status` | string | `"pending"` | Filter: `pending`, `resolved`, `dismissed` |

**Response** `200` — `ReviewItemResponse[]`
```json
[
  {
    "id": "0192...",
    "review_type": "low_confidence_classification",
    "entity_type": "lecture_artifact",
    "entity_id": "0192...",
    "payload_json": { "filename": "lecture.pdf", "raw_text_snippet": "..." },
    "suggested_values": { "course_code": "CSIT302", "week": 1, "confidence": 0.45 },
    "status": "pending",
    "resolution_json": null,
    "created_at": "...",
    "resolved_at": null
  }
]
```

---

### `GET /api/review-items/{review_id}`

Get a single review item by ID.

**Errors**
| Status | Detail |
|--------|--------|
| 404 | Review item not found |

---

### `POST /api/review-items/{review_id}/resolve`

Resolve a review item. Applies the resolution to the referenced entity (e.g., updates artifact classification fields), marks the review as resolved, and resumes the pipeline from the extract stage.

Only `entity_type: "lecture_artifact"` can be resolved here — it is the only type with an apply-branch, and the only type anything creates. Any other type returns `400`; dismiss it instead. This previously fell through to a `200` that changed nothing, so the UI reported success for a no-op (#63).

**Request Body**
```json
{
  "resolution": {
    "course_code": "CSIT302",
    "week": 3,
    "title": "Network Security Fundamentals"
  }
}
```

**Response** `200` — Updated `ReviewItemResponse`

**Errors**
| Status | Detail |
|--------|--------|
| 400 | Review item already resolved/dismissed, or its `entity_type` has no apply-branch |
| 404 | Review item or referenced entity not found |

---

### `POST /api/review-items/{review_id}/dismiss`

Dismiss a review item without applying changes.

**Response** `200` — Updated `ReviewItemResponse`

**Errors**
| Status | Detail |
|--------|--------|
| 400 | Review item already resolved/dismissed |

---

## Files

Files are read through the storage backend, so these endpoints work the same on
local disk and on S3.

### `GET /api/files/uploads/artifacts/{artifact_id}`

Download the original uploaded file for an artifact, with its original filename.

**Response** `200` — File download | `404` artifact not found

### `GET /api/files/uploads/artifacts/{artifact_id}/view`

Serve the original file inline with its real MIME type (PDF/DOCX/PPTX), for viewing in the browser rather than downloading.

**Response** `200` — File | `404` artifact not found

### `GET /api/files/uploads/artifacts/{artifact_id}/preview`

Serve a PDF suitable for inline preview: the original for PDFs, or a cached LibreOffice conversion for PPTX/DOCX.

**Response** `200` — `application/pdf`

**Errors**
| Status | Detail |
|--------|--------|
| 404 | Artifact not found |
| 415 | No inline preview for this file type |
| 422 | Preview could not be generated |

### `GET /api/files/courseops/documents/{document_id}`

Download a course or assessment document by ID, with its original filename.

**Response** `200` — File download | `404` document not found

### `GET /api/files/{file_type}/{path}`

Serve a file the caller owns from the data directories by relative path. Used for
rendering images embedded in summaries.

Requires authentication, and the first path segment must name an object the caller
owns — the artifact id for `extractions/<artifact_id>/...`, the course id for
`summaries/<course_id>/...`. Anything else is `404`, not `403`, so the route is
not an existence oracle.

The summary segment was the course *code* until #92. Codes are unique only per
user, so two users with `CSIT302` shared one key and one file, and the ownership
check passed for both. Keys are `summaries/<course_id>/Week<N>.md` now; the old
code-shaped paths are not served, and the backfill
(`scripts/backfill_summary_files.py`) removes those files.

`uploads` and `courseops` are **not** served here. Use the owner-scoped
id-addressed routes above (`/api/files/uploads/artifacts/{id}`,
`/api/files/courseops/documents/{id}`) instead.

**Path Parameters**
| Param | Type | Description |
|-------|------|-------------|
| `file_type` | string | One of: `extractions`, `summaries` |
| `path` | string | Relative path within the type directory; its first segment identifies the owning object |

**Response** `200` — File download (FileResponse)

**Errors**
| Status | Detail |
|--------|--------|
| 400 | Invalid file type |
| 401 | Not authenticated |
| 403 | Path traversal detected |
| 404 | File not found, or not owned by the caller |

---

## Error Format

All error responses use a consistent JSON format:

```json
{
  "detail": "Human-readable error message"
}
```

The `409 Conflict` response for duplicate uploads also includes:
```json
{
  "detail": "File already exists as artifact ...",
  "existing_artifact_id": "0192..."
}
```

---

## Study (Spaced Repetition)

### `GET /api/study/due`

Get flashcards due for spaced repetition review. Returns new cards (never reviewed) and overdue cards, sorted with new cards first.

**Query Parameters**
| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `course_code` | string | — | Filter by course code |
| `week` | integer | — | Filter by week number |
| `limit` | integer | 20 | Max cards to return (1-100) |

**Response** `200` — `DueCardResponse[]`

---

### `POST /api/study/review`

Record a flashcard review with quality rating. Updates SM-2 scheduling state.

**Request Body**
```json
{
  "flashcard_id": "0192...",
  "quality": 3
}
```
Quality: 0 (blackout) to 5 (perfect). Ratings < 3 reset the card.

**Response** `200`
```json
{
  "id": "0192...",
  "flashcard_id": "0192...",
  "ease_factor": 2.5,
  "interval_days": 6,
  "repetition_count": 2,
  "next_review_at": "2026-03-08T10:00:00",
  "last_reviewed_at": "2026-03-02T10:00:00"
}
```

**Errors:** `404` if flashcard not found, `422` if quality out of range.

---

### `GET /api/study/stats`

Get study statistics for a scope.

**Query Parameters**
| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `course_code` | string | — | Filter by course code |
| `week` | integer | — | Filter by week number |

**Response** `200`
```json
{
  "total": 50,
  "due_today": 12,
  "mastered": 20,
  "learning": 15,
  "new": 15
}
```

---

### `POST /api/study/quiz-attempt`

Record a quiz question attempt. Optionally scoped to an exam.

**Request Body**
```json
{
  "quiz_question_id": "0192...",
  "selected_answer": "B",
  "is_correct": true,
  "exam_id": null,
  "time_spent_ms": 15000
}
```

**Response** `201`
```json
{
  "id": "0192...",
  "quiz_question_id": "0192...",
  "is_correct": true,
  "created_at": "2026-03-03T10:00:00"
}
```

**Errors:** `404` if quiz question not found.

---

### `GET /api/study/streak`

Get global study streak data.

**Query Parameters**
| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `course_code` | string | — | Filter streak by course |

**Response** `200`
```json
{
  "current_streak": 5,
  "longest_streak": 12,
  "last_study_date": "2026-03-03"
}
```

---

### `POST /api/study/timed-plan`

Generate a time-budgeted study plan with an optimal mix of flashcards and quiz questions for the given time budget.

**Request Body**
```json
{
  "minutes": 30,
  "course_code": "CSIT302",
  "exam_id": null
}
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `minutes` | integer | Yes | Available study time (5-180) |
| `course_code` | string | No | Scope to a specific course |
| `exam_id` | string | No | Scope to exam week range |

**Response** `200`
```json
{
  "total_minutes": 30,
  "card_ids": ["0192...", "0192..."],
  "quiz_ids": ["0192...", "0192..."],
  "estimated_card_minutes": 18,
  "estimated_quiz_minutes": 12,
  "course_code": "CSIT302",
  "exam_id": null
}
```

Time allocation: ~60% flashcards (~2 min each), ~40% quizzes (~3 min each). Prioritizes due/weak cards first.

---

## Exports

### `GET /api/exports/obsidian/{course_code}`

Export a course as an Obsidian-compatible vault (zip archive with YAML frontmatter, wiki-links, and interconnected markdown files).

**Path Parameters**
| Param | Type | Description |
|-------|------|-------------|
| `course_code` | string | Course code (e.g. `CSIT302`) |

**Query Parameters**
| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `weeks` | string | `""` | Comma-separated week numbers to include (empty = all) |

**Response** `200` — `application/zip` file download

Vault structure:
```
CourseCode/
├── _Index.md          # Course index with wiki-links to all weeks
├── Week01.md          # Summary with YAML frontmatter
├── Week02.md
├── Flashcards/
│   ├── Week01.md      # Flashcards as callout blocks
│   └── Week02.md
└── Quizzes/
    ├── Week01.md      # Quizzes with collapsible answers
    └── Week02.md
```

**Errors**
| Status | Detail |
|--------|--------|
| 400 | Invalid weeks parameter |
| 404 | Course not found |

---

## Exams

### `POST /api/exams`

Create a new exam with date, week scope, and mastery target.

**Request Body**
```json
{
  "course_code": "CSIT302",
  "title": "Midterm Exam",
  "exam_date": "2026-04-15T09:00:00",
  "weeks_scope": [1, 2, 3, 4, 5],
  "target_mastery_pct": 80
}
```

**Response** `201` — `ExamResponse`

**Errors:** `400` if course not found or exam date is in the past.

---

### `GET /api/exams`

List exams with optional filters.

**Query Parameters**
| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `course_code` | string | — | Filter by course code |
| `status` | string | — | Filter by status: `active`, `completed`, `archived` |

**Response** `200` — `ExamResponse[]`

---

### `GET /api/exams/{exam_id}`

Get exam detail with comprehensive progress metrics.

**Response** `200` — `ExamProgressResponse`
```json
{
  "exam_id": "0192...",
  "title": "Midterm Exam",
  "course_id": "0192...",
  "exam_date": "2026-04-15T09:00:00",
  "status": "active",
  "days_remaining": 14,
  "mastery_pct": 45.5,
  "target_mastery_pct": 80,
  "quiz_accuracy": 65.0,
  "quiz_total": 20,
  "quiz_correct": 13,
  "flashcard_total": 50,
  "flashcard_mastered": 22,
  "weak_weeks": [2, 4],
  "session_count": 8,
  "weeks_scope": [1, 2, 3, 4, 5]
}
```

**Errors:** `404` if exam not found.

---

### `PUT /api/exams/{exam_id}`

Update exam fields (title, date, scope, target).

**Request Body** — All fields optional.
```json
{
  "title": "Updated Title",
  "exam_date": "2026-04-20T09:00:00",
  "weeks_scope": [1, 2, 3],
  "target_mastery_pct": 90
}
```

**Response** `200` — `ExamResponse`

**Errors:** `404` if exam not found.

---

### `DELETE /api/exams/{exam_id}`

Soft-delete (archive) an exam.

**Response** `204` — No content.

**Errors:** `404` if exam not found.

---

### `GET /api/exams/{exam_id}/schedule`

Get adaptive study schedule for the next N days.

**Query Parameters**
| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `days` | integer | 7 | Days to plan ahead (1-30) |

**Response** `200` — `DailyPlanResponse[]`
```json
[
  {
    "date": "2026-03-03",
    "days_until_exam": 14,
    "priority": "medium",
    "card_target": 12,
    "quiz_target": 6,
    "focus_weeks": [2, 4]
  }
]
```

Priority scales: `critical` (<=3 days), `high` (<=7), `medium` (<=14), `low` (>14).

**Errors:** `404` if exam not found.

---

### `GET /api/exams/{exam_id}/today`

Get today's adaptive study plan.

**Response** `200` — `DailyPlanResponse`

**Errors:** `404` if exam not found.

---

### `GET /api/exams/{exam_id}/weak-topics`

Identify weak topics by quiz accuracy and flashcard ease.

**Response** `200` — `WeakTopicResponse[]`
```json
[
  {
    "week": 3,
    "quiz_accuracy": null,
    "quiz_attempts": 0,
    "avg_ease": null,
    "reasons": ["unstudied"],
    "weakness_score": 100.0
  }
]
```

Sorted weakest-first. Reasons: `low_quiz_accuracy` (<70%), `low_flashcard_ease` (<2.0), `unstudied`.

**Errors:** `404` if exam not found.

---

### `POST /api/exams/{exam_id}/sessions`

Record a completed study session for an exam.

**Request Body**
```json
{
  "cards_reviewed": 15,
  "quiz_questions_answered": 8,
  "quiz_correct": 6,
  "duration_seconds": 1200
}
```

**Response** `201` — `StudySessionResponse`

**Errors:** `404` if exam not found.

---

### `GET /api/exams/{exam_id}/history`

Get daily study session aggregates.

**Query Parameters**
| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `days` | integer | 30 | Days of history (1-365) |

**Response** `200` — `StudyHistoryDayResponse[]`
```json
[
  {
    "date": "2026-03-03",
    "cards_reviewed": 25,
    "quiz_answered": 10,
    "quiz_correct": 8,
    "duration_seconds": 1800,
    "session_count": 2
  }
]
```

---

## CourseOps

### `POST /api/courseops/documents`

Upload a course document (outline, rubric, handbook) for AI extraction of assessments and deadlines.

**Request** — `multipart/form-data`
| Field | Type | Description |
|-------|------|-------------|
| `file` | binary | Course document (.pdf, .docx, .pptx) |

**Query Parameters**
| Param | Type | Description |
|-------|------|-------------|
| `course_code` | string | Course code (e.g. `CSIT302`) |
| `document_type` | string | One of: `outline`, `rubric`, `handbook`, `other` |

**Response** `201`
```json
{
  "id": "0192...",
  "course_id": "0192...",
  "document_type": "outline",
  "title": "Outline.pdf",
  "status": "pending",
  "created_at": "2026-03-03T10:00:00"
}
```

**Errors**
| Status | Detail |
|--------|--------|
| 400 | Missing file, unsupported type, or course not found |
| 409 | Duplicate document (SHA-256 match) |

---

### `GET /api/courseops/documents`

List course documents.

**Query Parameters**
| Param | Type | Description |
|-------|------|-------------|
| `course_code` | string | Course code |

**Response** `200` — `CourseDocumentResponse[]`

---

### `GET /api/courseops/documents/{document_id}`

Get a course document with its extracted assessments and deadlines.

**Response** `200` — `CourseDocumentDetailResponse`

**Errors:** `404` if document not found.

---

### `DELETE /api/courseops/documents/{document_id}`

Delete a course or assessment document, and its stored file when no other
document of the same user still points at it — one handbook attached to two
courses is two rows and, because the key carries the content hash, one blob.

A file written before the #107 re-keying (`courseops/<sha256[:16]>_<name>`, with
no owner in the key) is left on disk: it may be shared with another account, and
a reference count over this user's rows says nothing about theirs.
`scripts/backfill_courseops_files.py` gives each owner their own copy, after
which deletion reaches it normally.

**Response** `204` — No content.

**Errors:** `404` if document not found.

---

### `GET /api/courseops/assessments`

List extracted assessments for a course.

**Query Parameters**
| Param | Type | Description |
|-------|------|-------------|
| `course_code` | string | Course code |

**Response** `200` — `AssessmentResponse[]`

---

### `POST /api/courseops/assessments`

Manually add an assessment to a course, rather than having it extracted from an outline.

**Query Parameters**
| Param | Type | Description |
|-------|------|-------------|
| `course_code` | string | Course code (required) |

**Request Body** `AssessmentCreateRequest`
```json
{
  "title": "Assignment 2",
  "assessment_type": "other",
  "weight_pct": 25,
  "description": "Group report",
  "weeks_relevant": [5, 6]
}
```
Only `title` is required; `weight_pct` must be 0–100.

**Response** `201` — `AssessmentResponse`

**Errors:** `404` if course not found.

---

### `PATCH /api/courseops/assessments/{assessment_id}`

Edit an assessment's title, type, weight, description, or relevant weeks. All fields optional.

**Request Body** `AssessmentUpdateRequest`

**Response** `200` — `AssessmentResponse`

**Errors:** `404` if assessment not found.

---

### `GET /api/courseops/assessments/{assessment_id}/documents`

List the reference documents attached to an assessment (brief, rubric, guideline, …).

**Response** `200` — `CourseDocumentResponse[]`

---

### `POST /api/courseops/assessments/{assessment_id}/documents`

Attach a reference document to an assessment. Unlike `POST /api/courseops/documents`, no AI extraction is run — the file is stored and linked. Rate limited like uploads.

**Request** — `multipart/form-data`
| Field | Type | Description |
|-------|------|-------------|
| `file` | binary | Document (.pdf, .docx, .pptx) |

**Query Parameters**
| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `document_type` | string | `brief` | One of: `brief`, `rubric`, `guideline`, `handbook`, `other` |

**Response** `201` — `CourseDocumentResponse`

**Errors**
| Status | Detail |
|--------|--------|
| 400 | Missing filename or unsupported file type |
| 404 | Assessment not found |
| 409 | Duplicate document (SHA-256 match) |

---

### `GET /api/courseops/deadlines`

List extracted deadlines for a course.

**Query Parameters**
| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `course_code` | string | — | Course code |
| `upcoming` | bool | `false` | Only show future deadlines |

**Response** `200` — `DeadlineResponse[]`

---

### `POST /api/courseops/deadlines`

Manually add a deadline to a course. Created confirmed by default.

**Query Parameters**
| Param | Type | Description |
|-------|------|-------------|
| `course_code` | string | Course code (required) |

**Request Body** `DeadlineCreateRequest`
```json
{
  "title": "Assignment 2 due",
  "due_date": "2026-04-20",
  "deadline_type": "other",
  "description": null
}
```
`title` and `due_date` are required.

**Response** `201` — `DeadlineResponse`

**Errors:** `404` if course not found.

---

### `PUT /api/courseops/deadlines/{deadline_id}`

Update or confirm a deadline.

**Request Body** — All fields optional.
```json
{
  "title": "Updated Title",
  "due_date": "2026-04-20",
  "deadline_type": "assignment",
  "description": "Updated description",
  "is_confirmed": true
}
```

**Response** `200` — `DeadlineResponse`

**Errors:** `404` if deadline not found.

---

### `DELETE /api/courseops/deadlines/{deadline_id}`

Delete an AI-extracted deadline.

**Response** `204` — No content.

**Errors:** `404` if deadline not found.

---

### `POST /api/courseops/deadlines/{deadline_id}/create-exam`

Create an Exam entity from a deadline. Marks the deadline as confirmed.

**Response** `201`
```json
{
  "exam_id": "0192...",
  "title": "Final Exam",
  "exam_date": "2026-06-15T00:00:00",
  "status": "active"
}
```

**Errors:** `404` if deadline not found.

---

### `GET /api/courseops/export/calendar/{course_code}`

Download an .ics calendar file with all deadlines for a course.

**Response** `200` — `text/calendar` file download.

**Errors:** `404` if course not found.

---

### `GET /api/courseops/export/task-plan/{course_code}`

Download a markdown task plan with assessments and deadline checklist.

**Response** `200` — `text/markdown` file download.

**Errors:** `404` if course not found.

---

## Concepts (Knowledge Graph)

### `GET /api/concepts/graph`

Get concept graph with nodes and edges for D3 visualization.

**Query Parameters**
| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `course_code` | string | — | Filter by course code |

**Response** `200`
```json
{
  "nodes": [
    {
      "id": "0192...",
      "name": "Binary Search",
      "description": "Efficient search algorithm for sorted arrays",
      "category": "algorithm",
      "mention_count": 3,
      "source_weeks": [1, 2],
      "course_id": "0192..."
    }
  ],
  "edges": [
    {
      "id": "0192...",
      "source": "0192...",
      "target": "0192...",
      "relation_type": "uses",
      "confidence": 0.9
    }
  ]
}
```

---

### `GET /api/concepts`

List concepts with optional filters.

**Query Parameters**
| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `course_code` | string | — | Filter by course code |
| `search` | string | — | Search by concept name |

**Response** `200` — `ConceptNode[]`

---

### `GET /api/concepts/{concept_id}`

Get concept detail with outgoing and incoming relations.

**Response** `200`
```json
{
  "id": "0192...",
  "name": "Binary Search",
  "description": "Efficient search algorithm",
  "category": "algorithm",
  "mention_count": 3,
  "source_artifact_ids": ["0192..."],
  "source_weeks": [1, 2],
  "course_id": "0192...",
  "outgoing_relations": [
    {
      "id": "0192...",
      "concept_id": "0192...",
      "concept_name": "Sorted Array",
      "relation_type": "uses",
      "confidence": 0.9
    }
  ],
  "incoming_relations": [],
  "created_at": "2026-03-05T10:00:00",
  "updated_at": "2026-03-05T12:00:00"
}
```

**Errors:** `404` if concept not found.

---

### `GET /api/concepts/{concept_id}/related`

Find semantically similar concepts via pgvector embedding similarity.

**Response** `200` — `SimilarConceptItem[]`
```json
[
  {
    "id": "0192...",
    "name": "Linear Search",
    "description": "Sequential search",
    "category": "algorithm",
    "course_id": "0192...",
    "similarity": 0.85
  }
]
```

**Errors:** `404` if concept not found.

---

### `POST /api/concepts/extract/{artifact_id}`

Trigger on-demand concept extraction for a specific artifact. Rate limited: 10/minute.

**Response** `200`
```json
{
  "artifact_id": "0192...",
  "concept_count": 5,
  "relation_count": 3
}
```

**Errors:** `404` if artifact not found.

---

## Schema Reference

| Schema | Description |
|--------|-------------|
| `CourseResponse` | id, code, name, term, timestamps |
| `CourseListItem` | CourseResponse + weeks_covered, total_artifacts, last_updated |
| `CourseDetailResponse` | course + weeks[] |
| `WeekSummaryRow` | week, titles[], artifact_count, summary_status/id, flashcard/quiz counts |
| `WeekDetailResponse` | course, week, summary?, artifacts[] |
| `ArtifactResponse` | id, course_id, week, title, filename, file_type, sha256, size, status, created_at |
| `UploadResponse` | artifact_id, filename, status, pipeline_task_id |
| `SummaryResponse` | id, course_id, week, content_md, version, source_artifacts, timestamps |
| `ReviewItemResponse` | id, review_type, entity_type/id, payload, suggested_values, status, resolution, timestamps |
| `PipelineRunResponse` | id, artifact_id, stage, status, error_message, timing |
| `ActivityItem` | pipeline_run_id, artifact_id, filename, stage, status, timing |
| `DashboardResponse` | pending_review_count, recent_activity[], courses[], study_stats?, active_exams[], streak |
| `DashboardStudyStats` | total, due_today, mastered, learning, new, per_course[] |
| `DashboardExamSummary` | id, title, course_code, exam_date, days_remaining, mastery_pct |
| `DashboardStreakInfo` | current_streak, longest_streak, last_study_date |
| `ResolveReviewRequest` | resolution (dict) |
| `DueCardResponse` | flashcard fields (id, front, back, tags, etc.) |
| `ReviewRequest` | flashcard_id, quality (0-5) |
| `ReviewResponse` | id, flashcard_id, ease_factor, interval_days, repetition_count, next_review_at |
| `StudyStatsResponse` | total, due_today, mastered, learning, new |
| `ExamResponse` | id, course_id, title, exam_date, weeks_scope, target_mastery_pct, status, timestamps |
| `ExamProgressResponse` | exam_id, title, course_id, exam_date, status, days_remaining, mastery/quiz/flashcard metrics, weak_weeks, weeks_scope |
| `ExamCreateRequest` | course_code, title, exam_date, weeks_scope, target_mastery_pct |
| `ExamUpdateRequest` | title?, exam_date?, weeks_scope?, target_mastery_pct? |
| `WeakTopicResponse` | week, quiz_accuracy?, quiz_attempts, avg_ease?, reasons[], weakness_score |
| `DailyPlanResponse` | date, days_until_exam, priority, card_target, quiz_target, focus_weeks |
| `StudySessionRequest` | cards_reviewed, quiz_questions_answered, quiz_correct, duration_seconds |
| `StudySessionResponse` | id, exam_id?, course_id, session_date, cards_reviewed, quiz stats, duration |
| `StudyHistoryDayResponse` | date, cards_reviewed, quiz_answered, quiz_correct, duration_seconds, session_count |
| `QuizAttemptRequest` | quiz_question_id, selected_answer, is_correct, exam_id?, time_spent_ms? |
| `QuizAttemptResponse` | id, quiz_question_id, is_correct, created_at |
| `StreakResponse` | current_streak, longest_streak, last_study_date |
| `TimedPlanRequest` | minutes (5-180), course_code?, exam_id? |
| `TimedPlanResponse` | total_minutes, card_ids[], quiz_ids[], estimated_card/quiz_minutes, course_code?, exam_id? |
| `BatchUploadFileResult` | filename, status (processing/duplicate/error), artifact_id?, error? |
| `BatchUploadResponse` | total, succeeded, duplicates, failed, results[] |
| `CourseDocumentResponse` | id, course_id, document_type, title, original_filename, file_type, status, timestamps |
| `CourseDocumentDetailResponse` | CourseDocumentResponse + assessments[], deadlines[] |
| `AssessmentResponse` | id, course_id, source_document_id, title, assessment_type, weight_pct, description, weeks_relevant |
| `DeadlineResponse` | id, course_id, assessment_id, source_document_id, title, due_date, deadline_type, description, is_confirmed |
| `DeadlineUpdateRequest` | title?, due_date?, deadline_type?, description?, is_confirmed? |
| `UpcomingDeadlineItem` | course_code, deadline (DeadlineResponse) |
| `RegisterRequest` | email (EmailStr), username (3-100), password (8-128) |
| `LoginRequest` | email (EmailStr), password, totp_code? |
| `ChangePasswordRequest` | old_password, new_password (8-128) |
| `ForgotPasswordRequest` | email (EmailStr) |
| `ResetPasswordRequest` | token, new_password (8-128) |
| `VerifyEmailRequest` | token |
| `MFASetupResponse` | secret, qr_code_base64, provisioning_uri |
| `MFAVerifyRequest` | totp_code (6 chars), secret |
| `MFADisableRequest` | totp_code (6 chars) |
| `MagicLinkRequest` | email (EmailStr) |
| `UpdateProfileRequest` | username? (3-100), avatar_url? |
| `UserProfileResponse` | id, email, username, role, tier, is_active, email_verified, mfa_enabled, avatar_url, last_login_at, created_at |
| `ConceptNode` | id, name, description, category, mention_count, source_weeks[], course_id |
| `ConceptEdge` | id, source, target, relation_type, confidence |
| `ConceptGraphResponse` | nodes (ConceptNode[]), edges (ConceptEdge[]) |
| `ConceptRelationItem` | id, concept_id, concept_name, relation_type, confidence |
| `ConceptDetailResponse` | ConceptNode + source_artifact_ids[], outgoing_relations[], incoming_relations[], timestamps |
| `SimilarConceptItem` | id, name, description, category, course_id, similarity |
| `ConceptExtractionResponse` | artifact_id, concept_count, relation_count |
| `CalendarConnectRequest` | auth_code |
| `CalendarConnectResponse` | sync_id, calendar_id |
| `CalendarSyncInfo` | id, google_calendar_id, sync_direction, last_synced_at?, event_count |
| `CalendarSyncStatusResponse` | calendars (CalendarSyncInfo[]) |
| `CalendarSyncResult` | pushed, pulled |

---

## Calendar Sync

Google Calendar bidirectional sync. Push deadlines/exams to GCal, pull class schedules.

### `POST /api/calendar/connect`

Exchange OAuth authorization code for tokens and create a CalendarSync. Creates a "StudyAIO" calendar in Google Calendar. Rate limited: 5/minute.

**Request**
```json
{ "auth_code": "4/0AfJohX..." }
```

**Response** `200`
```json
{ "sync_id": "uuid", "calendar_id": "abc@group.calendar.google.com" }
```

### `GET /api/calendar/status`

Return connected calendars with sync status.

**Response** `200`
```json
{
  "calendars": [
    {
      "id": "uuid",
      "google_calendar_id": "abc@group.calendar.google.com",
      "sync_direction": "push",
      "last_synced_at": "2026-03-06T12:00:00",
      "event_count": 12
    }
  ]
}
```

### `POST /api/calendar/sync`

Trigger manual sync for all connected calendars. Rate limited: 5/minute.

**Response** `200`
```json
{ "pushed": 5, "pulled": 2 }
```

### `DELETE /api/calendar/disconnect/{sync_id}`

Disconnect a Google Calendar integration. Revokes token and deletes all event mappings.

**Response** `200`
```json
{ "detail": "Calendar disconnected" }
```

### `POST /api/calendar/webhook`

Google Calendar push notification handler. No auth — verified by the channel token: `X-Goog-Channel-Token` must equal the HMAC of the sync id named in `X-Goog-Channel-Id` (`gcal_service.channel_token_for`), checked before any lookup. A bad or missing token gets the same `401` whether or not the sync exists, and changes nothing. Tokens derive from the server's JWT secret, so rotating it invalidates every channel token. The app registers no watch channel today, so every call is currently rejected.

**Headers** `X-Goog-Channel-Id` (the sync id), `X-Goog-Channel-Token`, `X-Goog-Resource-Id`
**Response** `200` token valid; an incremental pull runs for that sync (an unknown sync id is ignored) | `400` missing `X-Goog-Channel-Id` | `401` missing or wrong `X-Goog-Channel-Token`

---

## Notifications

### `GET /api/notifications/preferences`

Get notification preferences for current user.

**Response** `200` `NotificationPreferencesResponse`

### `PUT /api/notifications/preferences`

Update notification preferences.

**Body** `UpdateNotificationPreferencesRequest`
**Response** `200` `NotificationPreferencesResponse`

### `POST /api/notifications/telegram/link`

Generate a Telegram deep-link token for account linking. Rate limited: 5/minute.

**Response** `200` `{ "link_url": "https://t.me/..." }`

### `DELETE /api/notifications/telegram/unlink`

Unlink Telegram account from current user.

**Response** `200` `{ "detail": "Telegram unlinked" }`

### `POST /api/notifications/telegram/webhook`

Handle incoming Telegram webhook updates (bot commands, link verification). No auth — verified via Telegram.

**Response** `200`

### `GET /api/notifications/push/vapid-key`

Get VAPID public key for Web Push subscription setup.

**Response** `200` `{ "public_key": "base64..." }`

### `POST /api/notifications/push/subscribe`

Subscribe to Web Push notifications.

**Body** `PushSubscribeRequest` (endpoint, p256dh, auth keys)
**Response** `201` `{ "detail": "Subscribed" }`

### `DELETE /api/notifications/push/unsubscribe`

Unsubscribe from Web Push notifications.

**Body** `{ "endpoint": "..." }`
**Response** `200`

### `POST /api/notifications/test`

Send a test notification via a specified channel (email, telegram, push). Rate limited: 3/minute.

**Body** `{ "channel": "email" }`
**Response** `200`

---

## Gamification

### `GET /api/gamification/xp`

Get XP summary: total XP, current level, progress percentage, next threshold, recent XP events.

**Response** `200` `XPSummaryResponse`

### `GET /api/gamification/achievements`

Get all achievements with earned/unearned status and progress.

**Response** `200` `AchievementsResponse`

### `GET /api/gamification/challenges`

Get today's daily challenge with current progress.

**Response** `200` `DailyChallengeResponse`

### `GET /api/gamification/leaderboard`

Get XP leaderboard (top users ranked by total XP).

**Response** `200` `LeaderboardResponse`

### `GET /api/gamification/achievements/unnotified`

Get achievements earned but not yet shown to the user.

**Response** `200` `AchievementsResponse`

### `POST /api/gamification/achievements/mark-notified`

Mark achievements as shown to the user.

**Body** `{ "achievement_ids": ["uuid", ...] }`
**Response** `200`

---

## Chat

### `POST /api/chat/sessions`

Create a new persistent chat session.

**Body** `CreateChatSessionRequest` (optional title, course_code)
**Response** `201` `ChatSessionResponse`

### `GET /api/chat/sessions`

List current user's chat sessions (most recent first).

**Response** `200` `ChatSessionListResponse`

### `GET /api/chat/sessions/{session_id}/messages`

Get messages for a chat session (paginated via offset/limit query params).

**Response** `200` `ChatMessagesResponse`

### `POST /api/chat/sessions/{session_id}/messages`

Send a message and receive the AI response (synchronous).

**Body** `SendMessageRequest`
**Response** `200` `ChatMessageResponse`

### `POST /api/chat/sessions/{session_id}/messages/stream`

Send a message and stream the AI response via SSE (Server-Sent Events). Returns `text/event-stream`.

**Body** `SendMessageRequest`
**Response** `200` SSE stream (events: `user_message`, `token`, `done`)

### `DELETE /api/chat/sessions/{session_id}`

Delete a chat session and all its messages.

**Response** `200`

---

## Analytics

### `GET /api/analytics/overview`

Get aggregated study statistics (total hours, mastery percentage, session count).

**Response** `200` `AnalyticsOverviewResponse`

### `GET /api/analytics/heatmap`

Get daily study totals for heatmap visualization. Query params: `days` (default 365).

**Response** `200` `HeatmapResponse`

### `GET /api/analytics/retention`

Get retention curve data grouped by review interval buckets.

**Response** `200` `RetentionResponse`

### `GET /api/analytics/mastery`

Get per-week mastery breakdown with flashcard pass/fail counts.

**Response** `200` `MasteryResponse`

### `GET /api/analytics/readiness/{exam_id}`

Get weighted exam readiness score for a specific exam.

**Response** `200` `ReadinessResponse`

---

## Billing

### `POST /api/billing/checkout`

Create a Stripe Checkout session for upgrading to Pro plan. Rate limited: 5/minute.

**Body** `{ "plan": "pro" }`
**Response** `200` `{ "checkout_url": "https://checkout.stripe.com/..." }`

### `POST /api/billing/portal`

Create a Stripe Customer Portal session for subscription management. Rate limited: 5/minute.

**Response** `200` `{ "portal_url": "https://billing.stripe.com/..." }`

### `GET /api/billing/subscription`

Get user's current subscription status, plan, period dates, and usage.

**Response** `200` `BillingOverviewResponse`

### `POST /api/billing/webhook`

Handle Stripe webhook events (subscription created/updated/deleted). Verified via Stripe signature.

**Response** `200`

---

## Admin

Requires `admin` role. Unless `SINGLE_USER_MODE` is on or `ADMIN_REQUIRE_MFA=false`, the admin must also have MFA enrolled: every route here (and any other `require_role("admin")` route) answers `403` `{ "detail": "Enrol MFA to use admin features", "code": "mfa_required" }` until they do. `ADMIN_REQUIRE_MFA` defaults to true.

### `GET /api/admin/users`

List all users with optional filters. Query params: `role`, `tier`, `offset`, `limit`.

Each row carries `mfa_enabled`, so the admin UI can tell before the click whether
`POST /admin/users/{id}/mfa-reset` has anything to reset. It is a boolean about
the account's own setup — the secret and the backup codes are never exposed here
or anywhere else.

**Response** `200` `AdminUsersResponse`

### `PATCH /api/admin/users/{user_id}`

Update a user's role, tier, active status, or email.

**Changing the role, reactivating the account, or changing the email ends that
user's sessions.** Each stamps `users.tokens_valid_from`, so every token issued
up to that moment stops working — including the 7-day refresh token, which
otherwise survives a deactivate/reactivate cycle and hands the pre-deactivation
session back intact. A role change matters even though `require_role` reads the
database: `DemoAccountMiddleware` reads `role` from the JWT claim, so a
demotion to `demo` would not bind until the access token expired. A tier change
revokes nothing. Neither does a PATCH that submits a user's current values.

An email change additionally **unlinks every OAuth account** on that user.
OAuth sign-in matches on `(provider, provider_user_id)` and never on the email,
so the identity attached to the old address would otherwise keep signing in as
that user — and it would do so with a *new* token, which no session cutoff can
reach. The user re-links by signing in with the provider again, or with their
password if the account has one.

The response carries **`sessions_revoked`**: whether this particular PATCH
actually ended the user's sessions. It is the server's answer, not a restatement
of the request — a PATCH that turns out to be a no-op (the caller's copy of the
row was stale and the user already had that role) revokes nothing and says so.
The field is on the update response only; on a list row it could never be
anything but a meaningless `false`.

**Body** `UpdateUserRequest`
**Response** `200` `AdminUserUpdateResponse`

### `GET /api/admin/users/{user_id}/details`

Comprehensive detail for a single user: profile, subscription, storage, usage, pipeline, study, content, gamification and chat sections (every section but `profile` may be null). Cached in Redis for the dashboard TTL.

`profile.oauth_providers` lists the providers linked to the account, e.g.
`["google"]`, so a caller about to change the email can name what it will unlink
instead of warning generically. Provider names only — nothing from the token or
the provider account.

Three states, and they are not interchangeable: a list names what breaks, `[]`
means nothing is linked (so the warning can be dropped entirely), and **`null`
means the lookup failed** and the answer is unknown. Treat `null` as unknown and
fall back to a generic warning; reading it as "nothing linked" would state that a
destructive action breaks no links on no evidence.

**Response** `200` `UserDetailResponse` | `404` user not found

## Feedback

### `POST /api/feedback`

Report a bug, suggest something, or say what was confusing. Authenticated, rate
limited by `RATE_LIMIT_FEEDBACK` (default `10/minute`).

Sentry records what crashed and `GET /api/admin/funnel` records that a tester
stopped after their first upload. Neither records *why* — that only comes from
the person.

**Body** `FeedbackRequest`
| Field | Type | Description |
|-------|------|-------------|
| `kind` | string | `bug`, `idea` or `confusing` |
| `message` | string | 1–4000 characters |
| `route` | string? | The route the reporter was on. Supplied by the client — the request lands on `/api/feedback` whatever page they were looking at. |
| `app_version` | string? | Commit SHA of their build, so a fixed bug reads differently to one still live. |

The user agent is taken from the request header, and the feedback is always
filed against the authenticated caller — never a client-supplied id.

Linked admins are pinged on Telegram **after** the commit, best effort: a
Telegram outage cannot roll back stored feedback, and the ping can never describe
something that was not saved. A failure there still returns `201`.

**Response** `201` `FeedbackResponse` | `400` invalid kind or message | `422` schema violation

---

### `GET /api/admin/feedback`

Everything users have sent, newest first. Admin only.

**Query Parameters**
| Param | Type | Description |
|-------|------|-------------|
| `status` | string | `new`, `triaged` or `closed` |
| `kind` | string | `bug`, `idea` or `confusing` |
| `offset`, `limit` | int | Pagination; limit max 100 |

Carries `counts` (per-status totals) so the admin UI can badge unread without a
second request, and `user_email` on each item.

**Response** `200` `FeedbackListResponse`

---

### `PATCH /api/admin/feedback/{feedback_id}`

Move one item to `triaged` or `closed`. Admin only.

Deliberately **not** scoped to the caller: an admin triages everyone's feedback,
and scoping it would mean only your own reports could be closed. Recorded in
`GUARDED_ELSEWHERE` in `tests/unit/api/test_endpoint_scoping_guard.py` with that
reason, since the IDOR guard flags every id-addressed lookup by default.

**Body** `FeedbackStatusRequest` — `{"status": "triaged"}`
**Response** `200` `FeedbackResponse` | `400` unknown status | `404` not found

---

### `GET /api/admin/funnel`

Where invited testers stop: invited → registered → verified → uploaded →
processed → returned. Admin only.

**Derived entirely from data the app already records** — `invite_codes`,
`users`, `lecture_artifacts`, `usage_records` — so it is accurate retroactively,
for testers who signed up long before anyone thought to measure them. There is no
event pipeline behind it and nothing to backfill.

**Query Parameters**
| Param | Type | Description |
|-------|------|-------------|
| `include_admins` | bool | Count admin accounts as testers. Default `false`. |

Reading the steps:

- `invites_issued` is outstanding capacity — `max_uses` summed over codes that
  are neither revoked nor expired, so a revoked code stops flattering it.
  `invites_redeemed` counts uses, including those on codes since revoked.
- `verified` is `email_verified`. A drop here is usually SMTP, not disinterest.
- `uploaded` counts *people*, not files.
- `processed` minus `uploaded` is the pipeline failing users, which is a
  different problem from users losing interest.
- `returned` is activity on **two or more distinct days**, from
  `usage_records.record_date` — the cheapest honest retention signal available
  without new instrumentation.
- `stalled_after_registering` is `registered - uploaded`: signed up, never tried
  it.

**Admins are excluded by default.** On an instance with a handful of testers the
operator's own account moves every percentage. `excluded_admins` and
`excluded_demo` are returned so the steps reconcile against
`GET /api/admin/metrics`, which counts every account — the two will not otherwise
agree, and that is expected rather than a bug. Demo accounts are never counted:
they are a product feature, not people trying the app.

**Response** `200` `BetaFunnelResponse`

### `GET /api/admin/metrics`

Get aggregate system metrics (user count, course count, artifact count, pipeline runs, storage).

**Response** `200` `SystemMetricsResponse`

---

## Settings

### `GET /api/settings`

Get all current application settings (merged defaults + user overrides).

**Response** `200` `SettingsResponse`

### `PUT /api/settings`

Partially update application settings.

**Body** `UpdateSettingsRequest`
**Response** `200` `SettingsResponse`

**Language** — two fields, because "which language" and "how far it reaches"
are separate questions:

| Field | Type | Default | Meaning |
|---|---|---|---|
| `language` | string | `"en"` | Interface language, a BCP-47 short tag. `en` or `ru`; anything else is rejected with `422`. |
| `content_language` | bool | `false` | Whether `language` also applies to AI-generated study material — summaries, flashcards, quiz questions, chat answers. |

`content_language` is off by default, so an account that only wants a Russian
interface keeps English study material. Turning it on affects material
generated from that point; nothing already written is re-generated.

Classification, course-document extraction and concept extraction stay in
English whatever these are set to: the app parses their output, so a
translated course code or category is a parse failure rather than a feature.

### `POST /api/settings/test-ai`

Verify the current user's AI credentials by sending a minimal classification prompt through the configured backend. Takes no body.

**Response** `200` `TestAIResponse`
```json
{
  "status": "ok",
  "backend": "claude_code",
  "message": "Connection successful (confidence: 0.9)"
}
```

**Response** `502` — `AI connection failed (<backend>): <error>` when the credentials are rejected or the call fails.

---

## Assets

### `GET /api/assets/flashcards`

Get flashcards for a course, optionally filtered by week. Query params: `course_code` (required), `week` (optional).

**Response** `200` `FlashcardsResponse`

### `GET /api/assets/quiz`

Get quiz questions for a course, optionally filtered by week. Query params: `course_code` (required), `week` (optional).

**Response** `200` `QuizResponse`

---

## Search

### `GET /api/search`

Global search across courses, week summaries, flashcards, and chat sessions for the current user. Rate limited: 60/minute.

**Query params:** `q` (required, non-empty), `limit` (default 10, max 50)

**Response** `200`
```json
{
  "query": "forensics",
  "results": [
    { "kind": "course", "title": "CSIT302 — Cybersecurity", "snippet": "...", "href_meta": { "course_code": "CSIT302" } },
    { "kind": "course_week", "title": "CSIT302 Week 3", "snippet": "...forensics...", "href_meta": { "course_code": "CSIT302", "week": 3 } },
    { "kind": "flashcard", "title": "...", "snippet": "...", "href_meta": {} },
    { "kind": "chat_session", "title": "forensics intro", "snippet": "...", "href_meta": { "session_id": "..." } }
  ]
}
```
**Response** `400` empty query

Result `kind` values: `course`, `course_week`, `flashcard`, `chat_session`. `href_meta` carries the identifiers the frontend needs to build a link.

---

## Q&A

### `POST /api/qa/ask`

Ask a question about indexed lecture content. The question is embedded, matched against chunks with pgvector, and answered by the configured agent with citations back to the source chunks. Counts against the AI quota. Rate limited: `RATE_LIMIT_QA` (default 20/minute).

**Body** `QARequest`
```json
{
  "question": "What is a race condition?",
  "course_code": "CSIT302",
  "week": 3,
  "top_k": 10
}
```
Only `question` is required. `top_k` defaults to 10.

**Response** `200` `QAResponse`
```json
{
  "answer": "A race condition is ...",
  "citations": [
    {
      "ref": 1,
      "chunk_id": "0192...",
      "text_snippet": "...",
      "course_code": "CSIT302",
      "week": 3,
      "page_ref": 12,
      "artifact_id": "0192..."
    }
  ],
  "chunks_searched": 8
}
```

When nothing relevant is indexed, the call still returns `200` with an explanatory `answer`, no citations, and `chunks_searched: 0`.

**Errors**
| Status | Detail |
|--------|--------|
| 404 | `course_code` given but no such course |
| 500 | Failed to embed the question, or the agent errored |
| 501 | The configured agent does not implement Q&A |

---

## Notification Inbox

In-app notification center (distinct from channel preferences under `/api/notifications/preferences`). Emitted on pipeline completion, review-item creation, achievement unlocks, and upcoming deadlines (max one per deadline per day).

### `GET /api/notifications`

List inbox notifications, newest first.

**Query params:** `unread` (bool, default false — only unread), `limit` (default 50, max 200)

**Response** `200` `NotificationResponse[]` — `{ id, kind, title, body?, href?, read_at?, created_at }`

### `GET /api/notifications/unread-count`

**Response** `200` `{ "count": 3 }`

### `POST /api/notifications/mark-read`

Marks the given notification IDs as read. Idempotent.

**Body** `{ "ids": ["..."] }`
**Response** `200` `{ "updated": 2 }`

---

## Study Plan

### `GET /api/study/plan`

Returns a 7-day plan of card/quiz/mock targets per course, scheduled from active exam dates and readiness. `done` counts come from the current week's study sessions. Days with no exams return empty `items`.

**Response** `200`
```json
{
  "days": [
    {
      "day": "2026-07-06",
      "items": [
        { "course_code": "CSIT302", "kind": "cards", "target": 30, "done": 12 },
        { "course_code": "CSIT302", "kind": "quiz", "target": 10, "done": 0 }
      ]
    }
  ]
}
```
`kind` values: `cards`, `quiz`, `mock`.

---

## Quick Capture

### `POST /api/uploads/capture`

Creates a mini text artifact from pasted text or a fetched URL (`source_type="capture"`) and runs the pipeline from the classify stage. Quota-checked like uploads. Rate limited like uploads.

**Body** `CaptureRequest` — exactly one of `text` or `url`, plus optional `title` (max 200 chars)
```json
{ "text": "raw notes...", "title": "Lecture scratchpad" }
```
**Response** `201` `UploadResponse` — `{ artifact_id, filename, status, pipeline_task_id }`
**Response** `409` duplicate capture (same SHA-256 of text)
**Response** `413` text larger than 1 MB
**Response** `422` both or neither of `text`/`url` provided

---

## Exam Readiness

### `GET /api/exams/{exam_id}/readiness`

Readiness drill-down: overall score plus topic-level breakdown (per week in the exam's scope). Shares the weak-topic math used by the exam overview.

**Response** `200`
```json
{
  "exam_id": "...",
  "title": "Final — CSIT302",
  "overall": 62,
  "topics": [
    { "topic": "Week 3", "week": 3, "accuracy": 55.0, "weight": 0.4, "card_count": 24 }
  ]
}
```
**Response** `404` exam not found (including another user's exam — tenant isolation)

---

## Artifact Reclassify

### `POST /api/artifacts/{artifact_id}/reclassify`

Moves an artifact (and its chunks/flashcards/quiz questions) to a different course/week, then enqueues summary regeneration for both affected weeks (target version increments — no duplicates).

**Body** `{ "course_code": "CSIT302", "week": 4 }` (`week` 0–52)
**Response** `200` `{ artifact_id, course_code, week, summaries_enqueued }`
**Response** `404` artifact not found | `409` artifact still processing

---

## Course Management

### `PATCH /api/courses/{course_code}`

Rename a course (code and/or display name). Children keep FK integrity.

**Body** `{ "new_code": "CSIT999", "name": "New name" }` (both optional)
**Response** `200` `CourseResponse` | `404` not found | `409` target code already exists

### `POST /api/courses/{course_code}/archive`

Soft-archives the course (hidden from default listings, data retained). Use `GET /api/courses?include_archived=1` to list archived courses.

**Response** `200` `{ "code": "CSIT302", "archived": true }`

### `DELETE /api/courses/{course_code}`

Permanently deletes the course and its children (summaries, flashcards, quiz questions, chunks). Uploaded source files stay in storage (never deleted).

**Headers:** `X-Confirm: <course_code>` required
**Response** `200` `{ "code": "CSIT302", "deleted": true, "counts": { ... } }`
**Response** `428` missing/mismatched `X-Confirm` header | `404` not found

### `POST /api/courses/{course_code}/merge`

Moves all content into the target course and archives the source. A week summarized in **both** courses is a conflict, settled during the merge by `on_conflict`:

| `on_conflict` | Effect | AI spend |
|---|---|---|
| `regenerate` *(default)* | Discards the source summary and re-summarizes the week from the merged artifact set. The only option that loses nothing, since the target now holds both courses' artifacts for that week. Runs in the background — the response returns before the new summary exists, and the target's existing summary stands until it does. | yes |
| `keep_target` | Discards the source summary; the target's stands unchanged. | no |
| `keep_source` | The source summary's content replaces the target's (version bumped, `source_artifacts` merged). The target's previous text is lost, but its artifacts survive the merge, so a later `regenerate` can rebuild it. | no |

A discarded source summary is deleted outright, row and stored markdown. Its artifacts are **not** deleted — they move to the target like everything else.

Earlier versions filed a `merge_week_conflict` review item instead of resolving anything, and `review_items_created` reported how many. That path is gone: the resolve endpoint never had an apply-branch for summaries, so those items could be dismissed but never acted on (#63). The field has been removed from the response; `POST /review-items/{id}/resolve` now returns `400` for any legacy row still carrying `entity_type: "summary"`.

**Body** `{ "into": "CSIT302", "on_conflict": "regenerate" }`
**Response** `200` `{ "moved_summaries": 5, "conflict_weeks": [3], "conflict_resolution": "regenerate", "regenerated_weeks": [3] }`
**Response** `400` invalid target | `404` course not found | `422` unknown `on_conflict`

`regenerated_weeks` lists the weeks actually queued for rebuild. It is empty for the other two policies, and a `regenerate` week whose artifacts no longer exist is omitted rather than promised.
