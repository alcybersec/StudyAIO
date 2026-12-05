"""Per-recipient cooldown on password-reset mail (BETA-08 A1).

One reset mail per address per five minutes. It is enforced **silently**: the
route answers the same 202 whether or not the cooldown applied, and whether or
not the address has an account, so the cooldown cannot be used to learn
anything. The point is to stop the endpoint being used to flood one mailbox.

The Redis key is an HMAC of the normalized address; the address is never
stored or logged. Redis being down fails open (the per-address rate limit on
the route still applies).
"""

import hashlib
import hmac

import structlog

from app.config import settings
from app.core.auth_metrics import AUTH_HARDENING_TOTAL
from app.core.login_throttle import LOGIN_THROTTLE_UNAVAILABLE
from app.core.utils import normalize_email

logger = structlog.get_logger()

#: Seconds between reset mails to one address.
COOLDOWN_SECONDS = 300
_KEY_PREFIX = "reset_cooldown:"


def _key(email: str) -> str:
    digest = hmac.new(
        settings.jwt_secret_key.get_secret_value().encode(),
        normalize_email(email).encode(),
        hashlib.sha256,
    ).hexdigest()
    return f"{_KEY_PREFIX}{digest}"


async def claim(email: str) -> bool:
    """Take this address's reset slot.

    Args:
        email: The address a reset was requested for.

    Returns:
        True if the caller may proceed (slot free, or the store is unreachable);
        False if a reset was already requested for it in the last five minutes.
    """
    from app.core.redis import redis_client

    try:
        taken = await redis_client.set(_key(email), "1", nx=True, ex=COOLDOWN_SECONDS)
    except Exception:
        LOGIN_THROTTLE_UNAVAILABLE.labels(action="limit").inc()
        logger.warning("reset_cooldown_unavailable")
        return True
    if not taken:
        AUTH_HARDENING_TOTAL.labels(outcome="reset_cooldown_suppressed").inc()
        return False
    return True
