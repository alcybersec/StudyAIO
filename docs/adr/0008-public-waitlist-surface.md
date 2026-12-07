# ADR 0008 — A public, unauthenticated waitlist surface: landing page and `POST /api/waitlist`

**Status** Accepted (2026-12-05, by the user; see § Amendment 2026-12-05, (b) and (c)); amended 2026-12-07 by (d), which supersedes (c) in part · **Date** 2026-12-05 · **Kit version** 1.10.3

**Decisions implemented:** `docs/strategy.md` §11, "BETA — Public landing page and open-beta
waitlist", decisions by the user on 2026-12-05: the landing page and the waitlist endpoint are
reachable without the auth proxy, everything else stays behind it; landing at `/` for logged-out
visitors; email required, name, institution and field of study optional; an admin list that can send
an invite; the page says plainly that StudyAIO is in closed beta. The user settled *that* there is a
public surface. This ADR records *how narrow* it is and what it may and may not do. The interface is
in `docs/CONTRACTS.md` `api.waitlist v1` and `models.waitlist-entries v1`.

## Context

Until now every request reached the app through the auth proxy, so an unauthenticated route was
"public" only to people the proxy had already let in. `PUBLIC_BY_DESIGN` in
`tests/unit/api/test_endpoint_authn_guard.py` lists the routes that need no session (the login
funnel, webhooks, probes), but in practice none of them faced the open internet.

BETA changes that for the first time. The proxy will bypass `/`, the SPA's static assets,
`GET /api/auth/config` and `POST /api/waitlist`. The waitlist route is new in three ways at once:

- it is reachable by anyone on the internet;
- it **writes** a row for every caller, with no account, no captcha and no emailed confirmation to
  slow it down;
- it collects personal data (an email address and, optionally, a name and an institution) from
  people who have no account and so cannot see, correct or delete what they gave.

The obvious answer is to treat it like registration: one more public route with a rate limit. That
misses two things. Registration fails on a duplicate email because the person must learn that an
account exists. A waitlist has no such need, so if it says "already on the list" it lets any
stranger test whether an address has signed up. Second, the existing limiter fails **open** on every
path outside `/api/auth/`. On a route that writes a row per request, that would make a Redis outage
an unbounded write path.

Two floors are in play. Floor 1 (tenant isolation) applies to user-owned rows, and a waitlist entry
belongs to no user. Floor 2 (no secrets in the tree) covers the invite token the admin flow mints.

## Decision

1. **The public surface is exactly two routes, and one of them already exists.** `POST
   /api/waitlist` is the only new unauthenticated route. Logged-out clients learn that StudyAIO is in
   closed beta from the existing `GET /api/auth/config` (`registration_mode != "open"`). No new status
   endpoint is added, so there is nothing new to expose and nothing new for the proxy to bypass.
   Everything else stays behind the proxy, the admin routes included.
2. **The submit route answers one constant.** For a new address, a duplicate and a honeypot hit
   alike, the answer is `202 {"status": "received"}`. The write is
   `INSERT … ON CONFLICT (email) DO NOTHING`, so the first submission wins and a stranger cannot
   overwrite someone else's details. Only request-shape validation (`422`) differs, and it never
   consults stored rows.
3. **The rate limit fails closed.** The limit is per IP, `5/minute;30/hour` and configurable.
   `/api/waitlist` joins `/api/auth/` in `FAIL_CLOSED_PREFIXES`, so a limiter-store outage answers
   `503` rather than lifting the only brake on a public write. The limit is counted on the existing
   `studyaio_login_throttle_unavailable_total{action="limit"}`.
4. **A honeypot field, no captcha.** A hidden `website` field gets the same constant answer and
   writes nothing. A third-party captcha would send every visitor's address and fingerprint to
   another processor, which is more than a waitlist justifies at this scale.
5. **Data minimisation.** The table holds the address, the three optional fields, a status and the
   invite link. It does not store the client address or user agent. Logs carry the outcome only,
   never the address or name.
6. **Admins invite through the existing path.** `POST /api/admin/waitlist/{id}/invite` calls
   `invite_service.create_email_invite`, so the invite is single-use, bound to the address, stored
   only as a token hash, and delivered by the same email and commit order as
   `POST /api/admin/invites/send`. There is no second invite mechanism. A second invite for one entry
   is `409`; reissuing goes through the existing resend route.
7. **The table is unowned and admin-scoped.** It has no `user_id`. It joins `UNOWNED_TABLES`
   (`safety`) and `account_service.GLOBAL_TABLES` (`backend`) in the same change as the model. Floor 1
   is not weakened: the public route returns no row, and every route that reads a row requires the
   admin role, the same scope as `invite_codes`.

## Consequences

- The SPA shell becomes reachable without the proxy. Every API route except the two above still
  requires the proxy and a session. `safety` reviews the threat-model delta (BETA-06) before the
  operator opens the proxy (BETA-OPS); this ADR does not authorise the operator change by itself.
- A legitimate visitor on a busy shared network (a campus NAT) can hit the per-IP limit. The limit
  is a setting, and the page tells them to try again shortly. During a Redis outage nobody can join
  the waitlist, which is accepted.
- The constant answer means a person who mistyped their address gets no feedback. The success
  message says an invitation will come by email if a place opens, not that the address was verified.
- The waitlist holds personal data until an admin deletes the entry or the person's account is
  deleted (§ Amendment 2026-12-05). There is no self-service removal for someone who never got an
  account; they ask an admin, who uses the delete route.
- Reversing this is cheap: remove the proxy bypass and the route becomes proxy-only again. The table
  and admin flow are useful behind the proxy as well.

## Alternatives considered

- **A dedicated `GET /api/beta-status` endpoint.** Lost: `GET /api/auth/config` already answers the
  question publicly. A second endpoint would be a second thing for the proxy to bypass and for
  `safety` to review, for no new information.
- **Tell the visitor "you're already on the list".** Lost: it is an enumeration oracle for every
  address, on a public route. It is the same reason `forgot-password` answers identically for
  unknown addresses.
- **Update the stored details on a duplicate submission.** Lost: anyone who knows an address could
  rewrite its name and institution. The person who signed up can still be corrected by an admin.
- **Keep the limiter's fail-open default for this path.** Lost: the route writes a row per request,
  and fail-open would turn a cache outage into an unbounded public write path. Auth already fails
  closed for the analogous reason.
- **A captcha service.** Lost for now: it adds a third-party processor of visitors' personal data
  and a dependency for the page to load. The honeypot plus the per-IP limit plus the unique index
  bound the damage. Revisit if spam gets past them (`studyaio_waitlist_submissions_total` shows it).
- **Double opt-in (email a confirmation link before listing).** Lost for now: it needs mail on a
  public, unauthenticated trigger, which makes the app an email cannon aimed at any address. The
  admin invite is already the confirmation step: an address that is not the visitor's never accepts.
- **Store the waitlist as invite codes with no token.** Lost: `invite_codes` means "a credential that
  admits someone". Mixing in unvetted public submissions would blur that meaning, and the funnel
  counts would read waitlist rows as issued invites.

## Amendment 2026-12-05

On accepting this ADR the user answered its open questions (`docs/decisions.md` § Rulings,
2026-12-05):

8. **Admins can delete an entry.** `DELETE /api/admin/waitlist/{entry_id}` (admin only) deletes one
   row, whether it is `waiting` or `invited`, so an erasure request can always be met. The linked
   invite is left alone; an admin revokes it through the existing invite revoke route if wanted.
9. **Account deletion deletes the entry with the same address.** `account_service.delete_user_account`
   removes the `waitlist_entries` row whose email equals the user's normalised email, in the same
   transaction as the rest of the account. Floor 4 (user data is never lost) is not engaged: a
   waitlist entry is neither an upload nor generated content, and account deletion is in any case
   the floor's one explicit exception. `safety` confirms this in BETA-06.
10. **The rate limit stays `5/minute;30/hour` per IP**, as a setting.

The interface is `api.waitlist v1` and `models.waitlist-entries v1` in `docs/CONTRACTS.md`,
amended before implementation (nothing was built against the first text, so no version bump).

## Amendment 2026-12-05 (b)

After `safety`'s BETA-06 review (`docs/security/threat-model.md` § 5, "2026-12-05, BETA-06",
APPROVE with advisories), the user decided on 2026-12-05 (`docs/decisions.md` § Rulings):

11. **A removal-request form, not a contact address.** Someone with no account needs a way to
    have their entry erased. Instead of publishing an email address, the landing page carries a
    small "Remove me from the waitlist" form that posts to a third public route,
    `POST /api/waitlist/removal-requests`. It answers the same constant `202` as the submit, never
    deletes, and never reveals whether the address is listed. It sets `removal_requested_at` on
    the matching entry only (one `UPDATE`; an unknown address writes nothing, so no data about
    people who are not on the list is stored). An admin sees the flag, can filter on it, and deletes
    with the existing route. Anyone can flag anyone's entry. That is accepted, because nothing is
    deleted without an admin acting and a false flag costs only an admin's look. This supersedes
    Decision 1's "exactly two routes": the public surface is now `GET /api/auth/config`,
    `POST /api/waitlist` and `POST /api/waitlist/removal-requests`. `safety` classifies the third
    route and adds it to the BETA-OPS path list before it is opened.
12. **Tighter spam brakes (`safety` A2(b), (c)).** The submit gets a global ceiling,
    `200/hour;2000/day` across all callers (a second limit keyed on a constant). It fails closed
    like the rest. When it trips, everyone gets the same `429` until the window moves; that trades
    availability for a bounded table, which is acceptable for a non-critical form. Both public
    waitlist routes key their per-client limit on the IPv6 /64 (IPv4 unchanged, IPv4-mapped
    addresses as IPv4), so one IPv6 customer cannot multiply its budget by 2^64. The limiter's
    default key for every other route is unchanged.
13. **Privacy wording (`safety` A3).** The waitlist table keeps only the form fields and our own
    status and timestamps. The app's access log and the auth proxy's log also record each request's
    IP address and time. No retention period for those logs is documented for the self-hosted
    deployment, so the page names the logs and does not promise a period.
14. **Pending, not decided here.** The user chose to open the sign-up funnel past the auth proxy
    later, so that invitees can register (BETA-06 item 10(a)). `safety` is reviewing that
    separately, against the preconditions in BETA-06 item 9. Neither this ADR nor
    `api.waitlist v1` covers it; it gets its own decision.

The contracts stay `api.waitlist v1` and `models.waitlist-entries v1`, amended again before release.
None of this is on `main` yet, so the version is not bumped (the precedent above), and
`removal_requested_at` is added to revision `e5a7c9b1d3f4` in place.

## Amendment 2026-12-05 (c) — superseded in part by (d)

> Superseded in part by § Amendment 2026-12-07 (d): Decisions 15 and 16, the proxy-account cost in
> Decision 18, and the "defence in depth" framing of Decision 17 rest on a false premise about the
> deployment and no longer hold. The text below is kept as it was ruled.

After `safety`'s BETA-07 review of the sign-up funnel (`docs/security/threat-model.md` § 5,
"2026-12-05, BETA-07"), the user ruled on 2026-12-05 on the question Decision 14 left open:

15. **The sign-up funnel stays closed behind the auth proxy.** The proxy bypasses exactly the
    landing page, the SPA's static assets, `GET /api/auth/config`, `POST /api/waitlist` and
    `POST /api/waitlist/removal-requests`. Login, register, the password and verification flows, OAuth
    and every other route stay behind the proxy. This settles Decision 14: BETA-07's Tier F and
    Tier A are not opened.
16. **The invite path is an app invite plus a proxy account.** Inviting from the waitlist
    (`POST /api/admin/waitlist/{entry_id}/invite`) still issues an app invite code through
    `invite_service.create_email_invite`, unchanged from Decision 6. Because the invitee must pass the
    auth proxy to reach `/register`, the operator also creates an auth-proxy account for each invitee
    before sending the invite. The app does not create or manage proxy accounts; that step is the
    operator's, outside the codebase.
17. **The auth hardening still ships, as defence in depth.** Items F1-F4 and A1-A3 land in task
    BETA-08 even though the funnel stays closed, so the proxy is not the only control on login,
    password reset and admin access. F4: every admin route (`require_role("admin")`) requires the
    caller to have MFA enabled, behind the setting `ADMIN_REQUIRE_MFA`, default `true`.
18. **Consequence.** Invitations are manual and the volume is low: each one costs the operator a
    proxy account as well as an admin click. That is accepted for a closed beta. Opening the sign-up
    funnel past the proxy later needs a new amendment to this ADR and a fresh `safety` review; it is
    not authorised by BETA-07's conditions alone.

The contracts stay `api.waitlist v1` and `models.waitlist-entries v1`; this amendment changes no
route, field or status code.

## Amendment 2026-12-07 (d)

On 2026-12-07 the orchestrator checked the operator's reverse-proxy configuration and made live
requests from the internet. The deployment does not match the premise of amendment (c). This
amendment records what is actually deployed and supersedes (c) where they conflict.

19. **What is deployed.** The public hostname has no auth proxy in front of the app, and this is
    deliberate. Traffic goes from the CDN edge to the edge reverse proxy, then to the internal
    reverse proxy, then to the app. The app owns authentication, and registration is gated in the
    app by `REGISTRATION_MODE=invite`. The internal hostname is behind the auth proxy and is
    restricted to admins. From the internet, `/` answers `200` (the landing page),
    `GET /api/auth/config` answers `200` with `registration_mode: "invite"` and no OAuth providers,
    and `GET /api/admin/waitlist` answers `401` from the app's own authentication. The client
    address reaches the app as a single `X-Forwarded-For` value, set from the CDN's connecting-IP
    header. The edge reverse proxy accepts only CDN traffic, so a client cannot spoof that header,
    and the per-IP limits of Decisions 3 and 12 key on the real client.
20. **Supersedes Decision 15.** The sign-up funnel did not stay behind the auth proxy; the whole app
    was already public before BETA, including login, invite registration, password reset and the
    OAuth endpoints. The funnel is internet-facing and gated only in the app by invite-mode
    registration. That is exactly the exposure `safety` reviewed in BETA-07 (Tier F and Tier A).
    The Context section's statement that every request reached the app through the auth proxy, and
    Decision 1's and the Consequences' "everything else stays behind the proxy", describe the
    internal hostname only, not the public one.
21. **Supersedes Decision 17's framing.** BETA-08's fixes, F1-F4 and A1-A3, are deployed. They were
    BETA-07's conditions for this exact exposure, so they are load-bearing controls, not defence in
    depth. Removing or weakening any of them, `ADMIN_REQUIRE_MFA` included, needs a new amendment
    and a `safety` review.
22. **Supersedes Decision 16 and the proxy-account cost in Decision 18.** There is no proxy step in
    the invite path. The admin uses the waitlist Invite action
    (`POST /api/admin/waitlist/{entry_id}/invite`, unchanged from Decision 6), and the invitee
    registers on the public site with the invite link. The operator creates no auth-proxy account
    per invitee.
23. **Opening registration.** Setting `REGISTRATION_MODE=open` removes the only gate on the funnel.
    It requires a new amendment to this ADR and a fresh `safety` review; it is not authorised by
    BETA-07's conditions or by this amendment.
24. **Optional operator hardening.** Not required by this ADR, and outside the codebase: the
    reverse proxy can cap the request body on `POST /api/waitlist` and
    `POST /api/waitlist/removal-requests` at a small size, and the CDN edge can carry a rate-limit
    rule for those two POSTs in front of the app's own limits.

Decision 18's other points stand: invitations are manual and low-volume during the closed beta.
The contracts stay `api.waitlist v1` and `models.waitlist-entries v1`; this amendment changes no
route, field or status code.
