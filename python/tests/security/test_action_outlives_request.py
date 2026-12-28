"""A cancelled request ends at once; its action ends in a task of its own (#345)."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import threading
from contextlib import asynccontextmanager

import anyio
import pytest
from fastapi import FastAPI

from ux_channel import Channel, ChannelConfig, Intent, Principal, Result
from ux_channel.security.bulkhead import install_bulkhead

WAIT_S = 30  # only a broken test gets here


@pytest.fixture
def app():
    return FastAPI()


@pytest.fixture
def ch(app):
    return Channel.boot(app, config=ChannelConfig.development("s" * 40, require_cap=False))


class Held:
    """A sync action ``hold`` that waits for ``go``."""

    def __init__(self, ch, then=Result.success):
        self.inside, self.go = threading.Event(), threading.Event()

        @ch.on("hold")
        def hold():
            self.inside.set()
            assert self.go.wait(WAIT_S)
            return then()

    async def reached(self):
        assert await asyncio.to_thread(self.inside.wait, WAIT_S)


async def _cancelled(ch, held, **who):
    """The call of a request that is cancelled while its action runs."""
    call = asyncio.create_task(ch.registry.async_dispatch(Intent(action="hold"), **who))
    await held.reached()
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call


def test_a_time_limit_that_repeats_its_cancel_does_not_keep_the_loop_busy(ch):
    held = Held(ch)

    async def main():
        scope = anyio.CancelScope()

        async def request():
            with scope:
                await ch.registry.async_dispatch(Intent(action="hold"))

        call = asyncio.create_task(request())
        await held.reached()
        scope.cancel()
        await asyncio.wait_for(call, WAIT_S)  # the action still runs
        assert len(ch.registry._running) == 1
        held.go.set()
        await ch.registry.join_actions(WAIT_S)
        assert not ch.registry._running

    asyncio.run(main())


def test_a_slot_is_taken_until_the_action_ends(ch):
    held, limiter = Held(ch), install_bulkhead(ch.registry, max_in_flight=1)

    async def main():
        await _cancelled(ch, held)
        assert limiter.stats()["in_flight"] == 1
        held.go.set()
        await ch.registry.join_actions(WAIT_S)
        assert limiter.stats()["in_flight"] == 0

    asyncio.run(main())


def test_the_action_keeps_who_it_is_for(ch):
    seen, app_var = [], contextvars.ContextVar("app_var")

    def look():
        seen.append((ch.registry._resolve_principal().id, app_var.get()))
        return Result.success()

    held = Held(ch, then=look)

    async def main():
        app_var.set("of the request")
        await _cancelled(ch, held, principal=Principal(id="ann"))
        app_var.set("of the next one")
        held.go.set()
        await ch.registry.join_actions(WAIT_S)

    asyncio.run(main())
    assert seen == [("ann", "of the request")]


def test_an_error_after_the_request_is_gone_is_logged_once(ch, caplog):
    held, unseen = Held(ch), []

    async def main():
        asyncio.get_running_loop().set_exception_handler(lambda loop, info: unseen.append(info))
        finish = ch.registry._dispatch_whole

        async def fails(*args):
            try:
                await finish(*args)
            except asyncio.CancelledError:
                raise RuntimeError("boom") from None

        ch.registry._dispatch_whole = fails
        await _cancelled(ch, held)
        held.go.set()
        await ch.registry.join_actions(WAIT_S)
        await asyncio.sleep(0)

    asyncio.run(main())
    logged = [r for r in caplog.records if r.exc_info and "boom" in str(r.exc_info[1])]
    assert len(logged) == 1 and not unseen


def test_a_dispatch_inside_an_action_is_part_of_it(ch):
    counts = []

    @ch.on("inner")
    async def inner():
        counts.append(len(ch.registry._running))
        return Result.success()

    @ch.on("outer")
    async def outer():
        return await ch.registry.async_dispatch(Intent(action="inner"))

    assert asyncio.run(ch.registry.async_dispatch(Intent(action="outer"))).ok
    assert counts == [1]


@pytest.mark.parametrize("ends", [True, False])
def test_the_shutdown_waits_for_it_before_the_app_closes_and_says_what_it_leaves(ends, monkeypatch, caplog):
    order = []

    @asynccontextmanager
    async def lifespan(app):
        yield
        order.append("app closed")

    app = FastAPI(lifespan=lifespan)
    ch = Channel.boot(app, config=ChannelConfig.development("s" * 40, require_cap=False))
    held = Held(ch, then=lambda: order.append("action ended"))
    waits, join = [], ch.registry.join_actions

    async def joined(timeout):
        waits.append(timeout)
        if ends:
            held.go.set()
        await join(WAIT_S if ends else 0)

    monkeypatch.setattr(ch.registry, "join_actions", joined)

    async def main():
        async with app.router.lifespan_context(app):
            await _cancelled(ch, held)
        held.go.set()

    with caplog.at_level(logging.WARNING):
        asyncio.run(main())
    assert waits == [3]
    assert order == (["action ended", "app closed"] if ends else ["app closed", "action ended"])
    assert [r.getMessage() for r in caplog.records if "shutdown" in r.getMessage()] == (
        [] if ends else ["shutdown does not wait any longer for 1 running action(s)"]
    )
