"""A handler that succeeded keeps its idempotency key, whatever goes wrong after it."""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from ux_channel import ActionRegistry, Channel
from ux_channel.host.config import ChannelConfig
from ux_channel.protocol.types import Result
from ux_channel.redis_extra import RedisIdempotencyStore

NO = {"ok": False, "error": {"code": "validation", "message": "no"}}


@pytest.fixture(params=["memory", "redis"])
def ch(request):
    config = ChannelConfig.development(
        secret="kept-idempotency-key-secret-32-chars", allow_memory_stores=True, require_cap=False, cek="off"
    )
    registry = ActionRegistry.from_config(config)
    if request.param == "redis":
        fakeredis = pytest.importorskip("fakeredis")
        registry.idempotency_store = RedisIdempotencyStore(fakeredis.FakeRedis())
    return Channel(registry)


def call(ch, how, action="pay"):
    intent = {"action": action, "args": {}, "idempotency_key": "k"}
    if how == "async":
        return asyncio.run(ch.registry.async_dispatch(intent))
    return ch.registry.dispatch(intent)


def test_after_a_timeout_the_repeat_gets_the_result(ch):
    ch.registry.action_timeout_s = 0.05
    runs, seen = [], []
    ch.registry.after(lambda intent, result: seen.append(result.ok))

    @ch.registry.action("pay")
    def pay():
        runs.append(1)
        time.sleep(0.3)
        return Result.success({"op": "toast", "message": "paid", "level": "info"})

    first = call(ch, "sync")
    assert (first.error.code, first.meta["action"]) == ("timeout", "pay")
    again = call(ch, "sync")
    assert again.ok and again.ops[0]["message"] == "paid"
    assert len(runs) == 1
    assert seen == [True, True]


@pytest.mark.parametrize("end", ["raises", "says no"])
def test_after_a_timeout_a_handler_that_failed_can_run_again(ch, end):
    ch.registry.action_timeout_s = 0.05
    runs = []

    @ch.registry.action("pay")
    def pay():
        runs.append(1)
        time.sleep(0.2)
        if end == "raises":
            raise RuntimeError("no")
        return Result.failure("validation", "no")

    assert call(ch, "sync").error.code == "timeout"
    assert call(ch, "sync").error.code == "timeout"
    assert len(runs) == 2


def pays(ch, runs, kind, **options):
    if kind == "async def":

        @ch.on("pay", **options)
        async def pay():
            runs.append(1)

    else:

        @ch.on("pay", **options)
        def pay():
            runs.append(1)


@pytest.mark.parametrize("how, kind", [("sync", "def"), ("async", "def"), ("async", "async def")])
@pytest.mark.parametrize("fault", ["the region", "the patch"])
def test_a_refresh_that_fails_does_not_free_the_key(ch, monkeypatch, how, kind, fault):
    def fails(*args, **kwargs):
        raise RuntimeError("cannot paint")

    ch.region("total")(fails if fault == "the region" else lambda ctx: "<b>1</b>")
    if fault == "the patch":
        monkeypatch.setattr(ch, "patch", fails)
    runs = []
    pays(ch, runs, kind, refresh=["total"])
    assert call(ch, how).error.code in ("render_error", "internal")
    assert call(ch, how).error.code == "unavailable"
    assert len(runs) == 1


@pytest.mark.parametrize("how", ["sync", "async"])
def test_a_handler_that_returns_a_failure_can_run_again(ch, how):
    runs = []

    @ch.on("pay", refresh=["total"])
    def pay():
        runs.append(1)
        return NO

    assert [call(ch, how).error.code for _ in range(2)] == ["validation"] * 2
    assert len(runs) == 2


def test_a_cancel_while_a_refresh_fails_does_not_free_the_key(ch):
    runs, painting, go = [], threading.Event(), threading.Event()

    @ch.region("total")
    def total(ctx):
        painting.set()
        go.wait(5)
        raise RuntimeError("cannot paint")

    pays(ch, runs, "async def", refresh=["total"])

    async def main():
        intent = {"action": "pay", "args": {}, "idempotency_key": "k"}
        task = asyncio.create_task(ch.registry.async_dispatch(intent))
        await asyncio.to_thread(painting.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        go.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        # The dispatch runs on behind its cancelled caller.
        await asyncio.gather(*asyncio.all_tasks() - {asyncio.current_task()}, return_exceptions=True)
        return await ch.registry.async_dispatch(intent)

    assert asyncio.run(main()).error.code == "unavailable"
    assert len(runs) == 1


@pytest.mark.parametrize("how, kind", [("sync", "def"), ("sync late", "def"), ("async", "def"), ("async", "async def")])
@pytest.mark.parametrize(
    "answer, status",
    [(NO, "failed"), ({"result": Result.failure("validation", "no")}, "failed"), ({"toast": "paid"}, "ok"), (None, "ok")],
)
def test_the_audit_says_what_the_handler_answered(ch, how, kind, answer, status):
    def pay():
        if how == "sync late":
            time.sleep(0.2)
        return answer

    async def pay_async():
        return answer

    if how == "sync late":
        ch.registry.action_timeout_s = 0.05
    ch.on("pay", audit=True)(pay if kind == "def" else pay_async)
    call(ch, how.split()[0])
    assert [e.detail["status"] for e in ch.audit_log.list()] == [status]
