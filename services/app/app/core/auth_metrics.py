"""Counters for auth-hardening outcomes (BETA-08).

``outcome`` is a closed set of literals, passed at every ``.labels(...)`` site:
``login_dummy_verify``, ``reset_cooldown_suppressed``, ``oauth_signup_refused``,
``oauth_link_refused`` and ``admin_mfa_required``. Never an address, user id or
provider response.
"""

from prometheus_client import Counter

AUTH_HARDENING_TOTAL = Counter(
    "studyaio_auth_hardening_total",
    "Auth requests refused or equalised by a hardening control, by outcome.",
    ["outcome"],
)

#: Unlabelled on purpose: the missing/wrong split lives in the structured log.
GCAL_WEBHOOK_REJECTED_TOTAL = Counter(
    "studyaio_gcal_webhook_rejected_total",
    "Calendar push notifications refused for a missing or wrong channel token.",
)
