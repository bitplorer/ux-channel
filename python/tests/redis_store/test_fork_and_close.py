"""Threads start again in a forked worker, and end when the app shuts down."""

from __future__ import annotations

import asyncio
import atexit
import copy
import gc
import json
import os
import queue
import subprocess
import sys
import threading
import time
import weakref
from contextlib import asynccontextmanager
from unittest.mock import MagicMock

import fakeredis
import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.testclient import TestClient

from ux_channel import redis_extra
from ux_channel.asgi.fastapi import mount_channel
from ux_channel.asgi.starlette import mount_channel_starlette
from ux_channel.host.registry import ActionRegistry
from ux_channel.redis_extra import (
    RedisIdempotencyStore,
    RedisPushBackend,
    RedisPushBus,
    RedisRtcStore,
)
from ux_channel.transport.intent_sync import IntentSyncMessage, RedisIntentSyncBus

HANG = 30  # only decides when a hang fails


@pytest.fixture
def client():
    return fakeredis.FakeRedis(decode_responses=True)


def _until(ready) -> None:
    end = time.monotonic() + HANG
    while not ready():
        assert time.monotonic() < end
        threading.Event().wait(0.01)


def _ended(backend: RedisPushBackend) -> None:
    _until(lambda: backend._publisher is None and backend._thread is None)


def test_forked_sync_buses_get_each_others_messages(client) -> None:
    here, there = queue.Queue(), queue.Queue()
    parent = RedisIntentSyncBus(client, worker_id="w")
    parent.subscribe(here.put)
    child = copy.copy(parent)  # what a fork copies: no thread, but the same id
    child._handlers = [there.put]
    child._after_fork()
    try:
        _until(lambda: dict(client.pubsub_numsub(parent.channel))[parent.channel] == 2)
        parent.publish(IntentSyncMessage(1, "parent", True))
        child.publish(IntentSyncMessage(2, "child", True))
        for got in (here, there):
            assert sorted(got.get(timeout=HANG).action for _ in range(2)) == ["child", "parent"]
    finally:
        parent.close()
        child.close()


def test_a_forked_idempotency_store_leaves_lost_claims_to_the_parent(client) -> None:
    store = RedisIdempotencyStore(client)
    store._repairer = threading.current_thread()  # runs in the parent only
    store._lost["token"] = (lambda: None, 0)
    store._start_fresh()
    assert store._lost == {} and store._repairer is None


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
def test_the_listeners_run_in_a_real_fork() -> None:
    script = """
import json, os, time
from ux_channel.redis_extra import RedisRtcStore
from ux_channel.transport.intent_sync import RedisIntentSyncBus

class Redis:
    def pubsub(self, **kwargs): return self
    def subscribe(self, *channels): pass
    psubscribe = subscribe
    def __enter__(self): return self
    def __exit__(self, *exc): pass
    def get_message(self, timeout):
        time.sleep(0.01)
        return {"type": "message", "data": json.dumps({"worker": "x", "action": "a", "room": "r", "to": "p"})}

class Socket:
    def put_nowait(self, message): got.add(("rtc", os.getpid()))

got = set()  # no lock that the fork could copy while it is held
bus = RedisIntentSyncBus(Redis(), worker_id="w")
bus.subscribe(lambda message: got.add(("sync", os.getpid())))
rtc = RedisRtcStore(Redis())
rtc._subs["r"] = {"p": [Socket()]}
child = os.fork()
end = time.monotonic() + 30
while not {("rtc", os.getpid()), ("sync", os.getpid())} <= got and time.monotonic() < end:
    time.sleep(0.01)
who = "parent" if child else "child"
mine = sorted(name for name, pid in got if pid == os.getpid())
os.write(1, (json.dumps([who, mine, bus.worker == "w"]) + chr(10)).encode())
if child:
    os.waitpid(child, 0)
"""
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120)
    lines = sorted(map(json.loads, done.stdout.splitlines()))
    assert lines == [["child", ["rtc", "sync"], False], ["parent", ["rtc", "sync"], True]], done.stderr


def test_close_sends_the_waiting_pushes_and_ends_the_threads(client) -> None:
    backend = RedisPushBackend(client)
    inbox: queue.Queue = queue.Queue()
    for first in (1, 3):  # the second time, the threads start again
        backend.subscribe_local("t", inbox)

        async def push() -> None:
            backend.publish("t", {"n": first})
            backend.publish("t", {"n": first + 1})

        asyncio.run(push())
        assert [inbox.get(timeout=HANG)["n"] for _ in range(2)] == [first, first + 1]
        backend.close()
        assert backend._publisher is None
        assert backend._thread is not None  # a reader is still there
        backend.unsubscribe_local("t", inbox)
        backend.close()
        _ended(backend)
    gone = weakref.ref(backend)
    del backend, push

    def freed() -> bool:
        gc.collect()
        return gone() is None

    _until(freed)


def test_the_listener_ends_when_the_last_reader_leaves_after_close(client) -> None:
    backend, inbox = RedisPushBackend(client), queue.Queue()
    backend.subscribe_local("t", inbox)
    backend.close()
    for n in (1, 2):  # with the second one, the listener has seen the reader after close
        client.publish("uidch:push:t", json.dumps({"n": n}))
        assert inbox.get(timeout=HANG) == {"n": n}
    backend.unsubscribe_local("t", inbox)
    _ended(backend)


def test_close_ends_while_redis_hangs(client, caplog, monkeypatch) -> None:
    taken_back = []
    monkeypatch.setattr(atexit, "unregister", taken_back.append)
    answers, sending = threading.Event(), threading.Event()
    client.publish = lambda *args: sending.set() or answers.wait(HANG) and 0
    backend = RedisPushBackend(client)

    async def push() -> None:
        backend.publish("t", {"n": 1})
        assert await asyncio.to_thread(sending.wait, HANG)
        backend.publish("t", {"n": 2})

    asyncio.run(push())
    backend.close(timeout=0.1)
    assert not answers.is_set()
    assert "Redis did not take the last pushes before exit: 2" in caplog.text
    assert taken_back == []  # what still waits gets its time at exit
    answers.set()
    _ended(backend)
    backend.close()
    assert taken_back == [backend._flush]


@pytest.mark.parametrize("make, mount", [(FastAPI, mount_channel), (Starlette, mount_channel_starlette)])
def test_the_app_closes_the_push_bus_after_its_own_shutdown(client, make, mount) -> None:
    registry = ActionRegistry("fork-and-close-secret-key-32-bytes!")
    registry.push_bus = RedisPushBus(client)
    backend = registry.push_bus.backend
    other, inbox = RedisPushBackend(client), queue.Queue()
    other.subscribe_local("t", inbox)

    @asynccontextmanager
    async def lifespan(app):
        yield {"mine": "kept"}
        registry.push_bus.publish("t", {"ok": True})

    app = make(lifespan=lifespan)
    mount(app, registry)
    for _ in range(2):
        with TestClient(app) as http:
            assert http.app_state == {"mine": "kept"}
        assert backend._publisher is None
        assert inbox.get(timeout=HANG)["ok"] is True


@pytest.mark.parametrize("make, mount", [(FastAPI, mount_channel), (Starlette, mount_channel_starlette)])
@pytest.mark.parametrize("own", [True, False], ids=["from a URL", "client of the app"])
def test_the_app_closes_its_rtc_store(client, monkeypatch, make, mount, own) -> None:
    monkeypatch.setattr(redis_extra, "_client", lambda _url: client)
    closed = []
    client.close = lambda: closed.append(True)
    registry = ActionRegistry("fork-and-close-secret-key-32-bytes!")
    app = make()
    mount(app, registry)
    store = registry.rtc_store = RedisRtcStore("redis://cache" if own else client)
    inbox: queue.Queue = queue.Queue()
    for n in (1, 2):  # the second time, the listener starts again
        with TestClient(app):
            store.subscribe("room", "bob", inbox)
            # Not numpat: fakeredis still counts the pattern of the listener that ended.
            _until(lambda: client.publish(store._fan_ch("room", "nobody"), "{}") == 1)
            store._publish("room", "bob", {"n": n})
            assert inbox.get(timeout=HANG) == {"n": n}
            store.unsubscribe("room", "bob", inbox)
        _until(lambda: not store._pubsub_thread.is_alive())
        assert len(closed) == (n if own else 0)


def test_the_last_app_of_a_registry_closes_it(client) -> None:
    registry = ActionRegistry("fork-and-close-secret-key-32-bytes!")
    registry.push_bus = RedisPushBus(client)
    backend, store = registry.push_bus.backend, RedisRtcStore(client)
    registry.rtc_store = store

    @asynccontextmanager
    async def broken(app):
        raise RuntimeError("no start")
        yield

    first, second, failed, unused = FastAPI(), Starlette(), FastAPI(lifespan=broken), FastAPI()
    mount_channel_starlette(second, registry)
    for app in (first, failed, unused):
        mount_channel(app, registry)
    pushes, signals = queue.Queue(), queue.Queue()
    for n in (1, 2):  # the apps can start again
        with TestClient(first):
            backend.subscribe_local("t", pushes)
            store.subscribe("room", "bob", signals)
            _until(lambda: client.publish(store._fan_ch("room", "nobody"), "{}") == 1)
            with TestClient(second):
                pass
            with pytest.raises(RuntimeError, match="no start"), TestClient(failed):
                pass
            registry.push_bus.publish("t", {"n": n})
            store._publish("room", "bob", {"n": n})
            assert pushes.get(timeout=HANG)["n"] == signals.get(timeout=HANG)["n"] == n
            backend.unsubscribe_local("t", pushes)
            store.unsubscribe("room", "bob", signals)
        _ended(backend)
        _until(lambda: not store._pubsub_thread.is_alive())


def test_an_rtc_listener_that_was_closed_delivers_no_more() -> None:
    """After a restart, the new listener delivers the same message."""
    store, redis, stopped = MagicMock(), MagicMock(), threading.Event()
    pub = redis.pubsub.return_value.__enter__.return_value
    pub.get_message.side_effect = lambda **_kw: stopped.set() or {"type": "pmessage"}
    held = iter([store, None])  # the second look ends the loop in any case
    redis_extra._rtc_listen(lambda: next(held), stopped, redis, "fan:*")
    store._fan_in.assert_not_called()
