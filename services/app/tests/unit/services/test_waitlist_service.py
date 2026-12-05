"""Waitlist service edges the contract file does not reach."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services import waitlist_service


async def test_delete_by_email_refuses_an_unknown_reason_before_touching_the_database():
    session = AsyncMock()
    with pytest.raises(ValueError):
        await waitlist_service.delete_by_email(session, "a@example.com", reason="because")
    session.execute.assert_not_awaited()


@pytest.mark.parametrize("reason", waitlist_service.WAITLIST_DELETION_REASONS)
async def test_delete_by_email_counts_under_the_given_reason(reason):
    from prometheus_client import REGISTRY

    session = AsyncMock()
    result = MagicMock()
    result.rowcount = 1
    session.execute.return_value = result
    labels = {"reason": reason}
    before = REGISTRY.get_sample_value("studyaio_waitlist_deletions_total", labels) or 0.0

    assert await waitlist_service.delete_by_email(session, "a@example.com", reason=reason) == 1

    after = REGISTRY.get_sample_value("studyaio_waitlist_deletions_total", labels)
    assert after == before + 1
