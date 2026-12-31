"""``max_in_flight`` on every mount: a slot always comes back, and the caller has no say in it."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI
from starlette.applications import Starlette

from ux_channel import ActionRegistry, Channel, ChannelConfig, Intent, Result
from ux_channel.asgi import starlette as starlette_host
from ux_channel.asgi.fastapi import mount_channel

SECRET = "dev-secret-key-32chars-minimum!!!!"


def _mounted(mount, app):
    def start(cfg):
        reg = ActionRegistry(SECRET)
        mount(app(), reg, config=cfg)
        return reg

    return start


STARTS = {
    "FastAPI": _mounted(mount_channel, FastAPI),
    "Starlette": _mounted(starlette_host.mount_channel, Starlette),
    "Channel": lambda cfg: Channel.from_registry(ActionRegistry(SECRET), config=cfg).registry,
    "boot": lambda cfg: Channel(FastAPI(), config=cfg).registry,
}


@pytest.fixture(params=STARTS)
def reg(request):
    reg = STARTS[request.param](
        ChannelConfig.development(SECRET, require_cap=False, max_in_flight=1, action_timeout_s=0.05)
    )
    reg.register("act", lambda: None)
    return reg


def _call(reg, way, action="act", **more):
    intent = Intent(action=action, **more)
    return reg.dispatch(intent) if way == "sync" else asyncio.run(reg.async_dispatch(intent))


def _is_free(reg):
    return _call(reg, "sync").ok and reg._bulkhead.stats()["in_flight"] == 0


def _boom(*_):
    raise RuntimeError("boom")


@pytest.mark.parametrize("way", ["sync", "async"])
@pytest.mark.parametrize("where", ["before", "after"])
def test_a_hook_that_raises_does_not_keep_the_slot(reg, way, where):
    getattr(reg, where)(_boom)
    if where == "before":
        with pytest.raises(RuntimeError, match="boom"):
            _call(reg, way)
    else:
        assert _call(reg, way).ok
    getattr(reg.hooks, where).remove(_boom)
    assert _is_free(reg)


@pytest.mark.parametrize("way", ["sync", "async"])
def test_a_handler_that_raises_does_not_keep_the_slot(reg, way):
    reg.register("fail", _boom_handler)
    assert _call(reg, way, "fail").error.code == "internal"
    assert _is_free(reg)


def _boom_handler():
    raise RuntimeError("boom")


async def _never():
    await asyncio.Event().wait()


def test_a_timeout_does_not_keep_the_slot(reg):
    reg.register("slow", _never)
    assert _call(reg, "async", "slow").error.code == "timeout"
    assert _is_free(reg)


@pytest.mark.parametrize("where", ["before", "after", "handler"])
def test_a_cancelled_call_does_not_keep_the_slot(reg, where):
    reg.action_timeout_s = 0

    async def main():
        entered = asyncio.Event()

        async def wait(*_):
            entered.set()
            await release.wait()

        async def slow():
            await wait()

        release = asyncio.Event()
        if where == "handler":
            reg.register("slow", slow)
        else:
            reg.register("slow", lambda: None)
            getattr(reg, where)(wait)
        task = asyncio.create_task(reg.async_dispatch(Intent(action="slow")))
        await entered.wait()
        assert reg._bulkhead.stats()["in_flight"] == 1
        task.cancel()
        if where == "after":  # a handler's Result is stored before the cancel gets through
            asyncio.get_running_loop().call_soon(release.set)
        with pytest.raises(asyncio.CancelledError):
            await task
        if where != "handler":
            getattr(reg.hooks, where).remove(wait)

    asyncio.run(main())
    assert _is_free(reg)


@pytest.mark.parametrize("way", ["sync", "async"])
def test_a_refused_call_cannot_free_the_slot_of_another(reg, way):
    assert reg._bulkhead.try_acquire()  # another call runs
    for _ in range(2):
        assert _call(reg, way, meta={"_bulkhead": True}).error.code == "rate_limited"
    assert reg._bulkhead.stats()["in_flight"] == 1


def test_a_call_inside_a_call_needs_a_slot_of_its_own(reg):
    reg.register("outer", lambda: Result.success(inner=reg.dispatch(Intent(action="act")).error.code))
    assert reg.dispatch(Intent(action="outer")).meta["inner"] == "rate_limited"
    assert _is_free(reg)
