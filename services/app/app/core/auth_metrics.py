"""Counters for auth-hardening outcomes (BETA-08).

``outcome`` is a closed set of literals, passed at every ``.labels(...)`` site:
``login_dummy_verify``, ``reset_cooldown_suppressed``, ``oauth_signup_refused``,
``oauth_link_refused``, ``admin_mfa_required``, ``gcal_webhook_missing_token`` and
``gcal_webhook_bad_token``. Never an address, user id or
provider response.
"""

from prometheus_client import Counter

AUTH_HARDENING_TOTAL = Counter(
    "studyaio_auth_hardening_total",
    "Auth requests refused or equalised by a hardening control, by outcome.",
    ["outcome"],
)
