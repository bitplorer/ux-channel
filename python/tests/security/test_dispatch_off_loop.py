"""An async dispatch does not hold the event loop while a store waits, and loses nothing by it."""

from __future__ import annotations

import asyncio
import contextvars
import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from ux_channel import ActionError, Channel, ChannelConfig, Intent, Principal, Result
from ux_channel.devtools.intent_log import MemoryIntentLog, attach_intent_log
from ux_channel.host import off_loop
from ux_channel.host.idempotency import MemoryIdempotencyStore
from ux_channel.host.nonce import StateNonceStore
from ux_channel.host.stores import FileStateStore, MemoryStateStore
from ux_channel.security.ratelimit import MemoryRateLimiter, visitor_key
from ux_channel.transport.intent_sync import MemoryIntentSyncBus, attach_intent_sync

HANG = 30  # only decides when a hang fails
who = contextvars.ContextVar("who", default=None)


class Held:
    """A store of the app: its first call of ``held`` answers only once ``answers`` is set."""

    def __init__(self, held: str, **options) -> None:
        super().__init__(**options)
        self.held, self.asked, self.answers = held, threading.Event(), threading.Event()
        self.calls, self.seen = [], []

    def _call(self, name, *args, **kwargs):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            pytest.fail(f"{name} runs on the event loop")
        self.calls.append(name)
        self.seen.append(who.get())
        if name == self.held and not self.asked.is_set():
            self.asked.set()
            assert self.answers.wait(HANG)
        return getattr(super(), name)(*args, **kwargs)


class HeldLimiter(Held, MemoryRateLimiter):
    def wait(self, *args, **kwargs):
        return self._call("wait", *args, **kwargs)


class HeldKeys(Held, MemoryIdempotencyStore):
    def claim(self, *args, **kwargs):
        return self._call("claim", *args, **kwargs)

    def set(self, *args, **kwargs):
        return self._call("set", *args, **kwargs)

    def release(self, *args, **kwargs):
        return self._call("release", *args, **kwargs)


class HeldLog(Held, MemoryIntentLog):
    def append(self, *args, **kwargs):
        return self._call("append", *args, **kwargs)


class HeldBus(Held, MemoryIntentSyncBus):
    def next_seq(self):
        return self._call("next_seq")

    def publish(self, *args, **kwargs):
        return self._call("publish", *args, **kwargs)


class Nonces:  # not a MemoryNonceStore: the Cap Host uses only one that workers share
    def __init__(self) -> None:
        self.used = set()

    def use_once(self, key, *, ttl_s=3600):
        return key not in self.used and not self.used.add(key)


class HeldNonces(Held, Nonces):
    def use_once(self, *args, **kwargs):
        return self._call("use_once", *args, **kwargs)


@pytest.fixture(params=["require", "off"])
def ch(request):
    ch = Channel.boot(
        config=ChannelConfig.development(
            "off-loop-secret-32-bytes-long!!!", cek=request.param, max_in_flight=8
        )
    )
    ch.ran = []

    @ch.on("act")
    async def act(fail: bool = False):
        ch.ran.append("act")
        if fail:
            return ch.fail("no")

    @ch.on("other")
    async def other():
        return None

    return ch


def hold(ch, name):
    if name == "wait":
        ch.registry.action_limiter = HeldLimiter(name, rate_per_minute=600, burst=60)
        return ch.registry.action_limiter
    if name == "use_once":
        ch.registry.nonce_store = HeldNonces(name)
        return ch.registry.nonce_store
    if name == "append":
        return attach_intent_log(ch, log=HeldLog(name))
    if name in ("next_seq", "publish"):
        return attach_intent_sync(ch, bus=HeldBus(name))
    ch.registry.idempotency_store = HeldKeys(name)
    return ch.registry.idempotency_store


def call(ch, action="act", key="k", **args):
    once = {"cap": ch.registry.mint(action, args, once=True)}
    intent = Intent(action=action, args=args, idempotency_key=key, **once)
    return ch.registry.async_dispatch(intent, principal=Principal(id="u1"), client="10.0.0.1")


async def reached(store, first):
    """Until ``first`` waits for the store; its error at once if it ended before."""
    first.add_done_callback(lambda _: store.asked.set())
    assert await asyncio.to_thread(store.asked.wait, HANG)
    if first.done():
        pytest.fail(f"the call ended before the store: {first.result()}")


EVERY_CALL = ["wait", "claim", "use_once", "append", "next_seq", "publish", "set", "release"]


@pytest.mark.parametrize("before_hook", [False, True])
@pytest.mark.parametrize("name", EVERY_CALL)
def test_another_call_ends_while_a_store_waits(ch, name, before_hook):
    store = hold(ch, name)
    if before_hook:
        ch.before(lambda intent, args: None)

    async def main():
        who.set("this visitor")
        first = asyncio.create_task(call(ch, fail=name == "release"))
        await reached(store, first)
        assert (await asyncio.wait_for(call(ch, "other", key=None), HANG)).ok
        assert not first.done()
        store.answers.set()
        assert (await first).ok is (name != "release")

    asyncio.run(main())
    assert set(store.seen) == {"this visitor"}  # the thread has the context of the call
    assert ch.registry._bulkhead.stats()["in_flight"] == 0


@pytest.mark.parametrize("name", EVERY_CALL)
def test_a_cancel_waits_for_the_store_and_leaves_nothing_behind(ch, name):
    store = hold(ch, name)

    async def main():
        intent = Intent(
            action="act",
            args={"fail": True} if name == "release" else {},
            idempotency_key="k",
            cap=ch.registry.mint("act", {"fail": True} if name == "release" else {}, once=True),
        )

        def again():
            return ch.registry.async_dispatch(intent, principal=Principal(id="u1"), client="10.0.0.1")

        first = asyncio.create_task(again())
        await reached(store, first)
        [run] = ch.registry._running
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        run.cancel()  # a second cancel does not cut it short either
        await asyncio.sleep(0)
        assert not run.done()
        assert ch.registry._bulkhead.stats()["in_flight"] == 1
        store.answers.set()
        await ch.registry.join_actions(HANG)
        assert ch.registry._bulkhead.stats()["in_flight"] == 0
        return await again()

    second = asyncio.run(main())
    if name in ("wait", "claim"):  # it never started: the Cap is unspent and the key is free
        assert second.ok and ch.ran == ["act"]
    elif name in ("append", "next_seq", "publish", "set"):  # it ran: a repeat gets its Result
        assert second.ok and ch.ran == ["act"]
    else:  # the Cap is spent, the key is free
        assert second.error.code == "unauthorized"
        assert ch.ran == ([] if name == "use_once" else ["act"])


@pytest.mark.parametrize("end", ["act", "raises", "unknown", "bad cap"])
def test_a_cancel_during_the_log_entry_does_not_skip_the_later_hooks(ch, end):
    store, later = hold(ch, "append"), []
    ch.after(lambda intent, result: later.append(result.ok))

    @ch.on("raises")
    async def raises():
        raise ActionError("nope", "no")

    async def main():
        if end in ("act", "raises"):
            going = call(ch, end)
        else:
            intent = Intent(action=end if end == "unknown" else "act", cap="bad")
            going = ch.registry.async_dispatch(intent, client="10.0.0.1")
        first = asyncio.create_task(going)
        await reached(store, first)
        first.cancel()
        await asyncio.sleep(0)
        store.answers.set()
        with pytest.raises(asyncio.CancelledError):
            await first

    asyncio.run(main())
    assert later == [end == "act"]
    assert ch.registry._bulkhead.stats()["in_flight"] == 0


@pytest.mark.parametrize("why", ["bad cap", "unknown", "full", "rate limit"])
def test_the_entry_of_a_refused_call_takes_no_thread_from_a_good_one(ch, why, monkeypatch):
    for pool in ("_pool", "_refused_pool"):
        monkeypatch.setattr(off_loop, pool, ThreadPoolExecutor(1))
    store, reg = hold(ch, "append"), ch.registry

    async def main():
        intent = Intent(action="unknown" if why == "unknown" else "act", cap="bad")
        if why == "rate limit":
            reg.action_limiter = MemoryRateLimiter(rate_per_minute=0.001, burst=1)
            reg.action_limiter.wait(visitor_key(Principal(id="u1"), None) + ":act")
        elif why == "full":
            assert all(reg._bulkhead.try_acquire() for _ in range(8))
        going = call(ch) if why in ("full", "rate limit") else reg.async_dispatch(intent)
        refused = asyncio.create_task(going)
        await reached(store, refused)
        reg.action_limiter = None
        if why == "full":
            for _ in range(8):
                reg._bulkhead.release()
        assert (await asyncio.wait_for(call(ch), HANG)).ok
        assert not refused.done()
        store.answers.set()
        assert not (await refused).ok

    asyncio.run(main())
    assert [entry.ok for entry in store.since()] == [True, False]  # none is lost


def test_a_before_hook_that_answers_spends_the_cap_off_the_loop(ch):
    store = hold(ch, "use_once")
    store.answers.set()
    ch.before(lambda intent, args: Result.success())
    assert asyncio.run(call(ch, key=None)).ok
    assert store.calls == ["use_once"] and ch.ran == []


def test_a_state_store_of_the_app_is_asked_for_a_cap_off_the_loop():
    class State(Held, MemoryStateStore):
        def get(self, *args, **kwargs):
            return self._call("get", *args, **kwargs)

        def set_if_absent(self, key, value, *, ttl_s):
            self._call("get", key)
            new = key not in self.data
            self.data[key] = value
            return new

        data = {}

    state = State("nothing")
    ch = Channel.boot(
        config=ChannelConfig.development("off-loop-secret-32-bytes-long!!!"), state=state
    )

    @ch.on("act")
    async def act():
        return None

    cap = ch.registry.mint("act", {}, once=True)
    first, second = [
        asyncio.run(ch.registry.async_dispatch(Intent(action="act", cap=cap)))
        for _ in range(2)
    ]
    assert first.ok and second.error.code == "unauthorized"
    assert state.calls


def test_a_file_store_may_wait_and_ours_in_memory_does_not(tmp_path):
    file = FileStateStore(tmp_path / "state.db")
    try:
        assert off_loop.may_wait(StateNonceStore(file))
    finally:
        file.close()
    assert not off_loop.may_wait(StateNonceStore(MemoryStateStore()))


@pytest.mark.parametrize("way", ["sync", "async"])
def test_a_slot_comes_before_the_budget_and_goes_back_at_once(ch, way):
    reg = ch.registry
    reg.require_cap = False
    reg.register("act2", lambda: None)
    reg.action_limiter = MemoryRateLimiter(rate_per_minute=0.001, burst=1)

    def go():
        intent = Intent(action="act2")
        if way == "sync":
            return reg.dispatch(intent, client="10.0.0.1")
        return asyncio.run(reg.async_dispatch(intent, client="10.0.0.1"))

    held = [reg._bulkhead.try_acquire() for _ in range(8)]
    assert all(held)
    assert go().error.message.startswith("channel at capacity")
    for _ in held:
        reg._bulkhead.release()
    assert go().ok  # the refusal for a full channel took nothing from the budget
    for _ in range(20):  # more than there are slots
        assert go().error.message.startswith("Too many requests")
        assert reg._bulkhead.stats()["in_flight"] == 0


@pytest.fixture
def no_threads(monkeypatch):
    class Pool:
        def submit(self, *args, **kwargs):
            pytest.fail("takes a thread")

    monkeypatch.setattr(off_loop, "_pool", Pool())


def test_a_full_channel_refuses_without_waiting_for_a_thread(ch, no_threads):
    store = hold(ch, "claim")
    assert all(ch.registry._bulkhead.try_acquire() for _ in range(8))
    assert asyncio.run(call(ch)).error.message.startswith("channel at capacity")
    assert store.calls == []


def test_stores_in_memory_need_no_thread(ch, no_threads):
    log, seen = attach_intent_log(ch), []
    attach_intent_sync(ch, on_sync=seen.append)
    assert asyncio.run(call(ch)).ok
    assert len(log) == len(seen) == 1


def test_the_log_off_the_loop_names_the_principal_and_keeps_the_order_of_the_hooks(ch):
    log = attach_intent_log(ch, log=HeldLog("nothing"))
    ch.after(lambda intent, result: order.append(len(log)))
    order = []
    assert asyncio.run(call(ch)).ok
    assert [entry.principal for entry in log.since()] == ["u1"]
    assert order == [1]


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
def test_a_forked_worker_has_threads_of_its_own():
    script = """
import asyncio, json, os
from ux_channel.host.off_loop import off_loop

class Store: pass

def ask(): return asyncio.run(asyncio.wait_for(off_loop([Store()], os.getpid), 30))

assert ask() == os.getpid()
child = os.fork()
os.write(1, (json.dumps(ask() == os.getpid()) + chr(10)).encode())
if child:
    os.waitpid(child, 0)
"""
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120)
    assert list(map(json.loads, done.stdout.splitlines())) == [True, True], done.stderr
