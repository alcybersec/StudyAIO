"""R-065: a cached module logger must not defeat ``capture_logs`` in a later test.

``app.core.logging.configure_logging`` sets ``cache_logger_on_first_use=True``.
The safety tier calls it (``test_floor2_library_log_levels.py`` and
``test_floor2_telegram_webhook_secret.py``) and restores only the config, so a
module-level logger used meanwhile stays bound to the real processor chain and
``structlog.testing.capture_logs`` then sees nothing. The autouse
``_reset_structlog_state`` fixture in ``tests/unit/conftest.py`` un-caches them.
The two tests run in file order: the first leaves a cached logger behind, the
second captures from it.
"""

import structlog
from structlog.testing import capture_logs

from app.core.logging import configure_logging
from app.services import email_service


def test_leaves_cached_module_logger_behind() -> None:
    saved = structlog.get_config()
    try:
        configure_logging("INFO")
        email_service.logger.debug("r065_probe")  # first use under the caching config
    finally:
        structlog.configure(**saved)


def test_capture_logs_sees_module_logger_after_earlier_caching() -> None:
    with capture_logs() as logs:
        email_service.logger.info("r065_probe")
    assert [e["event"] for e in logs] == ["r065_probe"]
