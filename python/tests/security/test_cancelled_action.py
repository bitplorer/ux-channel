"""An action that is cancelled while it runs: one audit entry, then the cancel goes on."""

from __future__ import annotations

import asyncio
import threading

import pytest
from fastapi import FastAPI

from ux_channel import Channel, ChannelConfig, Result
from ux_channel.devtools.audit import attach_audit
from ux_channel.protocol.types import Intent
from ux_channel.transport.intent_sync import attach_intent_sync


@pytest.fixture
def ch():
    ch = Channel.boot(FastAPI(), config=ChannelConfig.development("s" * 40, require_cap=False))
    attach_audit(ch)
    ch.ran = []
    return ch


def _logged(ch):
    return [(e.ok, e.error_code) for e in ch.audit.log.since(0)]


CANCELLED = (False, "cancelled")


def _waits(ch):
    """An async action whose first call never ends."""
    started = asyncio.Event()

    @ch.on("act")
    async def act():
        ch.ran.append(1)
        started.set()
        if len(ch.ran) == 1:
            await asyncio.Event().wait()
        return Result.success()

    return started


async def _cancel(ch, started, **intent):
    call = asyncio.create_task(ch.registry.async_dispatch(Intent(action="act", **intent)))
    await started.wait()
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    await ch.registry.join_actions(30)


def test_an_async_action_leaves_one_entry(ch):
    messages = []
    attach_intent_sync(ch, on_sync=messages.append)

    async def main():
        await _cancel(ch, _waits(ch))

    asyncio.run(main())
    assert _logged(ch) == [CANCELLED]
    assert [(m.ok, m.op_kinds) for m in messages] == [(False, ())]


def test_the_claim_is_free_and_the_cap_stays_spent(ch):
    async def main():
        cap = ch.mint("act", once=True)
        await _cancel(ch, _waits(ch), cap=cap, idempotency_key="k")
        spent = await ch.registry.async_dispatch(Intent(action="act", cap=cap, idempotency_key="k"))
        assert spent.error.code == "unauthorized" and ch.ran == [1]
        again = Intent(action="act", cap=ch.mint("act", once=True), idempotency_key="k")
        assert (await ch.registry.async_dispatch(again)).ok

    asyncio.run(main())
    assert ch.ran == [1, 1]
    assert _logged(ch) == [CANCELLED, (False, "unauthorized"), (True, None)]


@pytest.mark.parametrize("ends", ["returns", "raises"])
def test_a_sync_action_runs_on_and_leaves_one_entry(ch, ends):
    release = threading.Event()

    async def main():
        loop, started = asyncio.get_running_loop(), asyncio.Event()

        @ch.on("act")
        def act():
            ch.ran.append(1)
            loop.call_soon_threadsafe(started.set)
            assert release.wait(30)
            if ends == "raises":
                raise RuntimeError("boom")
            return Result.success()

        call = asyncio.create_task(ch.registry.async_dispatch(Intent(action="act")))
        await started.wait()
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        assert _logged(ch) == []
        release.set()
        await ch.registry.join_actions(30)

    asyncio.run(main())
    assert _logged(ch) == [CANCELLED if ends == "raises" else (True, None)]


@pytest.mark.parametrize("way", ["sync", "async", "async action"])
def test_an_action_that_raises_the_cancel_itself(ch, way):
    if way == "async action":

        @ch.on("act")
        async def act():
            raise asyncio.CancelledError
    else:

        @ch.on("act")
        def act():
            raise asyncio.CancelledError

    intent = Intent(action="act")
    with pytest.raises(asyncio.CancelledError):
        ch.registry.dispatch(intent) if way == "sync" else asyncio.run(ch.registry.async_dispatch(intent))
    assert _logged(ch) == [CANCELLED]


def test_a_second_cancel_waits_for_the_hooks(ch):
    async def main():
        in_hook, gate = asyncio.Event(), asyncio.Event()

        async def slow(intent, result):
            in_hook.set()
            await gate.wait()

        ch.registry.hooks.after.insert(0, slow)
        started = _waits(ch)
        call = asyncio.create_task(ch.registry.async_dispatch(Intent(action="act")))
        await started.wait()
        [run] = ch.registry._running
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        await in_hook.wait()
        run.cancel()  # the server ends its loop
        gate.set()
        await ch.registry.join_actions(30)

    asyncio.run(main())
    assert _logged(ch) == [CANCELLED]


def test_a_timeout_of_the_app_stays_a_timeout(ch):
    async def main():
        started = _waits(ch)
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(None) as scope:
                call = asyncio.create_task(started.wait())
                call.add_done_callback(lambda _: scope.reschedule(asyncio.get_running_loop().time()))
                await ch.registry.async_dispatch(Intent(action="act"))
        await ch.registry.join_actions(30)

    asyncio.run(main())
    assert _logged(ch) == [CANCELLED]


def test_our_own_timeout_is_no_cancel(ch):
    ch.registry.action_timeout_s = 0.01

    async def main():
        _waits(ch)
        return await ch.registry.async_dispatch(Intent(action="act"))

    assert asyncio.run(main()).error.code == "timeout"
    assert _logged(ch) == [(False, "timeout")]
