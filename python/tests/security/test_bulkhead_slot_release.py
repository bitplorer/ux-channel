"""A bulkhead slot goes back when its dispatch ends, however it ends (#138)."""
from __future__ import annotations

import asyncio
import threading

import pytest

from ux_channel import ActionRegistry, Result
from ux_channel.host.registry import AsyncDispatchRequired
from ux_channel.protocol.types import Intent
from ux_channel.security.bulkhead import install_bulkhead

SECRET = "dev-secret-key-32chars-minimum!!!!"
WAIT_S = 30  # only a broken test gets here

both = pytest.mark.parametrize("mode", ["sync", "async"])


@pytest.fixture
def reg():
    """One slot. After the test it must be free, once."""
    registry = ActionRegistry(secret=SECRET, require_cap=False)
    lim = install_bulkhead(registry, max_in_flight=1)
    registry.register("ping", Result.success)
    yield registry
    assert lim.stats()["in_flight"] == 0
    assert lim.try_acquire()
    assert not lim.try_acquire()


def _ping():
    return Intent(action="ping", args={})


def _boom(*_args):
    raise RuntimeError("boom")


def _call(reg, mode, intent):
    if mode == "sync":
        return reg.dispatch(intent)
    return asyncio.run(reg.async_dispatch(intent))


@both
def test_a_later_before_hook_raises(reg, mode):
    reg.before(_boom)
    with pytest.raises(RuntimeError, match="boom"):
        _call(reg, mode, _ping())


@both
def test_a_later_before_hook_refuses(reg, mode):
    reg.before(lambda intent, args: Result.failure("forbidden", "no"))
    assert _call(reg, mode, _ping()).error.code == "forbidden"


@both
def test_an_after_hook_raises(reg, mode):
    reg.hooks.after.insert(0, _boom)
    with pytest.raises(RuntimeError, match="boom"):
        _call(reg, mode, _ping())


@both
def test_the_action_is_gone_after_the_before_hooks(reg, mode):
    def unregister(intent, args):
        reg.unregister("ping")

    reg.before(unregister)
    assert _call(reg, mode, _ping()).error.code == "not_found"


@both
def test_the_handler_raises(reg, mode):
    reg.register("bad", lambda: _boom())
    assert _call(reg, mode, Intent(action="bad", args={})).error.code == "internal"


def test_the_handler_ends_the_thread(reg):
    @reg.action("exit")
    def leave():
        raise SystemExit

    with pytest.raises(SystemExit):
        reg.dispatch(Intent(action="exit", args={}))


def test_an_async_action_in_a_sync_dispatch(reg):
    @reg.action("later")
    async def later():
        pass

    with pytest.raises(AsyncDispatchRequired):
        reg.dispatch(Intent(action="later", args={}))


def test_one_intent_object_in_two_calls_at_once():
    """Batch retry and queues send one Intent object more than once."""
    reg = ActionRegistry(secret=SECRET, require_cap=False)
    lim = install_bulkhead(reg, max_in_flight=2)
    reg.register("ping", Result.success)
    both_in, go = threading.Barrier(3), threading.Event()

    def hold(intent, args):
        both_in.wait(WAIT_S)
        assert go.wait(WAIT_S)

    reg.before(hold)
    intent = _ping()
    threads = [threading.Thread(target=reg.dispatch, args=(intent,)) for _ in range(2)]
    for thread in threads:
        thread.start()
    both_in.wait(WAIT_S)
    assert lim.stats()["in_flight"] == 2
    go.set()
    for thread in threads:
        thread.join()
    assert lim.stats()["in_flight"] == 0


def test_a_call_inside_an_action_gives_back_only_its_own_slot():
    reg = ActionRegistry(secret=SECRET, require_cap=False)
    lim = install_bulkhead(reg, max_in_flight=2)
    reg.register("ping", Result.success)
    seen = []

    @reg.action("outer")
    def outer():
        assert reg.dispatch(_ping()).ok
        seen.append(lim.stats()["in_flight"])

    assert reg.dispatch(Intent(action="outer", args={})).ok
    assert seen == [1]
    assert lim.stats()["in_flight"] == 0


@pytest.mark.parametrize("where", ["before", "handler", "after"])
def test_the_call_is_cancelled(reg, where):
    async def main():
        inside, go = asyncio.Event(), asyncio.Event()

        async def wait(*_args):
            inside.set()
            await go.wait()
            _boom()

        action = "ping"
        if where == "before":
            reg.before(wait)
        elif where == "after":
            reg.hooks.after.insert(0, wait)
        else:
            action = "wait"

            @reg.action("wait")
            async def handler():
                await wait()

        task = asyncio.create_task(reg.async_dispatch(Intent(action=action, args={})))
        await inside.wait()
        assert reg._bulkhead.stats()["in_flight"] == 1
        task.cancel()
        if where == "after":  # a cancel waits for the after-hooks
            asyncio.get_running_loop().call_soon(go.set)
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())


def test_a_cancelled_sync_action_holds_its_slot_until_its_thread_ends(reg):
    inside, go = threading.Event(), threading.Event()

    @reg.action("hold")
    def hold():
        inside.set()
        assert go.wait(WAIT_S)

    async def main():
        task = asyncio.create_task(reg.async_dispatch(Intent(action="hold", args={})))
        assert await asyncio.to_thread(inside.wait, WAIT_S)
        task.cancel()
        refused = await reg.async_dispatch(_ping())
        go.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert refused.error is not None and refused.error.code == "rate_limited"

    asyncio.run(main())


def test_the_client_disconnects(reg):
    """A server or middleware that sees the disconnect cancels the request's task."""
    httpx = pytest.importorskip("httpx")
    fastapi = pytest.importorskip("fastapi")
    from ux_channel.asgi import mount_channel

    app = fastapi.FastAPI()
    mount_channel(app, reg)

    async def main():
        inside = asyncio.Event()

        @reg.action("wait")
        async def wait():
            inside.set()
            await asyncio.Event().wait()

        def post(action):
            return client.post(
                "/ux-channel/action", json={"v": "1", "action": action, "args": {}}
            )

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"X-Channel": "1"},
        ) as client:
            request = asyncio.create_task(post("wait"))
            waiting = asyncio.create_task(inside.wait())
            await asyncio.wait({request, waiting}, return_when=asyncio.FIRST_COMPLETED)
            assert inside.is_set(), request.result().text
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
            answer = await post("ping")
            assert answer.json()["ok"], answer.text

    asyncio.run(main())
