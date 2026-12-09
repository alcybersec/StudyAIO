"""R-064b: no loop-bound sse_starlette state may leak between unit tests.

``AppStatus.should_exit_event`` is a class attribute that the first
``EventSourceResponse`` binds to the running loop and never clears. The autouse
``_reset_sse_exit_event`` fixture in ``tests/unit/conftest.py`` clears it, so a
later SSE test on a different loop does not fail with "bound to a different
event loop". The two tests below run in file order: the first leaves a stale
event behind, the second streams. Without the fixture the second one fails.
"""

import asyncio

import httpx
import pytest
from fastapi import FastAPI
from sse_starlette.sse import AppStatus, EventSourceResponse


def _bind_event_to_dead_loop() -> asyncio.Event:
    """Return an Event bound to a loop that has already been closed."""
    event = asyncio.Event()

    async def _bind() -> None:
        # A blocking wait is what binds the event to the running loop.
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(event.wait(), timeout=0.01)

    asyncio.run(_bind())
    return event


def test_leaves_stale_loop_bound_event_behind() -> None:
    AppStatus.should_exit_event = _bind_event_to_dead_loop()
    assert AppStatus.should_exit_event is not None


@pytest.mark.asyncio
async def test_sse_stream_completes_after_stale_event_left_by_earlier_test() -> None:
    app = FastAPI()

    @app.get("/stream")
    async def stream() -> EventSourceResponse:
        async def gen():
            yield {"event": "token", "data": "hello"}

        return EventSourceResponse(gen())

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await asyncio.wait_for(client.get("/stream"), timeout=5)

    assert response.status_code == 200
    assert "hello" in response.text
