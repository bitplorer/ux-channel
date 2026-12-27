"""A bulkhead slot belongs to one call: another one never frees it, and it lasts as long as the action runs."""
from __future__ import annotations

import asyncio
import threading

import pytest

from ux_channel import ActionRegistry, Intent, Result
from ux_channel.security.bulkhead import install_bulkhead

SECRET = "dev-secret-key-32chars-minimum!!!!"
WAIT_S = 30  # only a broken test gets here


@pytest.fixture
def reg():
    """One slot. After the test it must be free again."""
    registry = ActionRegistry(SECRET, require_cap=False)
    limiter = install_bulkhead(registry, max_in_flight=1)
    registry.register("ping", Result.success)
    yield registry
    assert limiter.stats()["in_flight"] == 0
    assert registry.dispatch(Intent(action="ping")).ok


def test_a_refused_retry_of_the_same_intent_does_not_free_a_slot(reg):
    """Batch retry dispatches one Intent object again."""
    intent = Intent(action="ping")
    assert reg.dispatch(intent).ok
    assert reg._bulkhead.try_acquire()  # another call runs
    for _ in range(2):
        assert reg.dispatch(intent).error.code == "rate_limited"
    assert reg._bulkhead.stats()["in_flight"] == 1
    reg._bulkhead.release()


def test_a_cancelled_sync_action_holds_its_slot_until_its_thread_ends(reg, monkeypatch):
    inside, go = threading.Event(), threading.Event()

    @reg.action("hold")
    def hold():
        inside.set()
        assert go.wait(WAIT_S)

    async def main():
        cancelled = asyncio.Event()
        finish = reg._finish_sync_worker_after_cancel

        async def noticed(*args):
            cancelled.set()
            await finish(*args)

        monkeypatch.setattr(reg, "_finish_sync_worker_after_cancel", noticed)
        task = asyncio.create_task(reg.async_dispatch(Intent(action="hold")))
        try:
            assert await asyncio.to_thread(inside.wait, WAIT_S)
            task.cancel()
            await asyncio.wait_for(cancelled.wait(), WAIT_S)
            refused = await reg.async_dispatch(Intent(action="ping"))
        finally:
            go.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert refused.error is not None and refused.error.code == "rate_limited"

    asyncio.run(main())
