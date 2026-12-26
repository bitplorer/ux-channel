"""A push from an event loop does not wait for Redis; order and failures are kept."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import queue
import subprocess
import sys
import threading

import fakeredis
import pytest
import redis

from ux_channel.redis_extra import RedisPushBackend
from ux_channel.redis_extra.resilience import RedisUnavailable

HANG = 30  # only decides when a hang fails


class SilentRedis(fakeredis.FakeRedis):
    """Answers a publish only once ``answers`` is set."""

    def __init__(self, server) -> None:
        super().__init__(server=server, decode_responses=True)
        self.asked, self.answers, self.in_time = threading.Event(), threading.Event(), []

    def publish(self, *args, **kwargs):
        self.asked.set()
        self.in_time.append(self.answers.wait(HANG))
        return super().publish(*args, **kwargs)


@pytest.fixture
def server():
    server = fakeredis.FakeServer()
    yield server
    server.connected = True  # else a push listener retries, and logs it, until the process ends


@pytest.fixture
def silent(server):
    redis = SilentRedis(server)
    yield redis
    redis.answers.set()


def _reader_on_another_worker(server, topic: str) -> queue.Queue:
    inbox: queue.Queue = queue.Queue()
    other = RedisPushBackend(fakeredis.FakeRedis(server=server, decode_responses=True))
    other.subscribe_local(topic, inbox)
    return inbox


def test_pushes_of_a_loop_and_of_a_thread_arrive_in_order(server, silent) -> None:
    inbox = _reader_on_another_worker(server, "t")
    backend = RedisPushBackend(silent)
    payload = {"n": 0}

    async def run() -> None:
        backend.publish("t", payload)
        payload["n"] = "changed later"
        backend.publish("t", {"n": 1})
        assert await asyncio.to_thread(silent.asked.wait, HANG)
        in_thread = asyncio.create_task(asyncio.to_thread(backend.publish, "t", {"n": 2}))
        async with asyncio.timeout(HANG):
            while backend._outgoing.qsize() < 2:
                await asyncio.sleep(0.01)
        silent.answers.set()
        assert await in_thread == 1  # off the loop: how many workers got it

    asyncio.run(run())
    assert [inbox.get(timeout=HANG)["n"] for _ in range(3)] == [0, 1, 2]
    assert all(silent.in_time)


def test_a_reader_here_gets_the_push_while_redis_is_down(server) -> None:
    backend = RedisPushBackend(fakeredis.FakeRedis(server=server, decode_responses=True))
    server.connected = False

    async def run() -> None:
        inbox: asyncio.Queue = asyncio.Queue()
        await backend.subscribe_local("t", inbox)
        payload = {"meta": {"n": 1}}
        assert backend.publish("t", payload) == 1
        payload["meta"]["n"] = "changed later"
        assert await asyncio.wait_for(inbox.get(), HANG) == {"meta": {"n": 1}}

    asyncio.run(run())


@pytest.mark.parametrize("why", ["down", "full"])
def test_a_push_that_fails_is_logged_with_its_topic(server, silent, caplog, why) -> None:
    caplog.set_level(logging.WARNING, "ux_channel.redis")
    backend = RedisPushBackend(silent)
    silent.answers.set()
    if why == "down":
        server.connected = False
    else:
        backend._outgoing = queue.Queue(maxsize=1)
        backend._outgoing.put(None)
        backend._publisher = threading.current_thread()  # nothing takes from the queue

    async def run() -> None:
        backend.publish("t", {"n": 1})

    asyncio.run(run())
    assert backend.publish("other", {"n": 2}) == 0  # off the loop, after the first one
    assert "push publish failed topic=t:" in caplog.text
    assert "push publish failed topic=other:" in caplog.text


def test_off_the_loop_a_failure_is_raised_without_soft_fail(server) -> None:
    backend = RedisPushBackend(fakeredis.FakeRedis(server=server), soft_fail=False)
    server.connected = False
    with pytest.raises(RedisUnavailable):
        backend.publish("t", {"n": 1})


def test_off_the_loop_a_push_ends_while_redis_hangs(silent, caplog) -> None:
    backend = RedisPushBackend(silent)
    backend._wait_s = 0.1
    assert backend.publish("t", {"n": 1}) == 0
    assert not silent.answers.is_set()
    assert "push publish failed topic=t:" in caplog.text
    # On a busy machine the thread may not have taken the first one in time.
    assert any("may still arrive" in caplog.text or backend.publish("t", {"n": 1}) for _ in range(100))


def test_a_sending_thread_that_could_not_start_is_started_by_the_next_push(server, monkeypatch) -> None:
    inbox = _reader_on_another_worker(server, "t")
    backend = RedisPushBackend(fakeredis.FakeRedis(server=server, decode_responses=True))

    def no_thread(self) -> None:
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", no_thread)
        with pytest.raises(RuntimeError):
            backend.publish("t", {"n": 1})
    backend._wait_s = HANG
    assert backend.publish("t", {"n": 2}) == 1
    assert inbox.get(timeout=HANG) == {"n": 2}


def test_a_push_that_a_stalled_redis_runs_late_does_not_replace_a_newer_one(server, caplog) -> None:
    caplog.set_level(logging.DEBUG, "ux_channel.redis")
    late = []

    class Stalls(fakeredis.FakeRedis):
        def publish(self, channel, message):
            if '"n":1}' in message:
                late.append((channel, message))
                raise redis.TimeoutError("Timeout reading from socket")
            return super().publish(channel, message)

    here, there = queue.Queue(), _reader_on_another_worker(server, "t")
    backend = RedisPushBackend(Stalls(server=server, decode_responses=True))
    backend.subscribe_local("t", here)
    for n in (1, 2, 3):
        backend.publish("t", {"n": n})
    assert [here.get(timeout=HANG)["n"] for _ in range(3)] == [1, 2, 3]
    backend.unsubscribe_local("t", here)  # the page is reloaded
    backend.subscribe_local("t", here)
    fakeredis.FakeRedis(server=server).publish(*late[0])
    backend.publish("t", {"n": 4})
    assert here.get(timeout=HANG)["n"] == 4
    assert f"push dropped topic=t sender={backend._id}" in caplog.text
    assert [there.get(timeout=HANG)["n"] for _ in range(3)] == [2, 3, 4]


def test_a_push_reported_as_failed_while_it_waits_is_not_sent(server, silent, caplog) -> None:
    inbox = _reader_on_another_worker(server, "t")
    backend = RedisPushBackend(silent, soft_fail=False)

    async def first() -> None:
        backend.publish("t", {"n": 1})  # Redis hangs on this one

    asyncio.run(first())
    assert silent.asked.wait(HANG)
    backend._wait_s = 0.1
    with pytest.raises(TimeoutError):
        backend.publish("t", {"n": 2})
    assert "may still arrive" not in caplog.text
    silent.answers.set()
    backend._wait_s = HANG
    backend.publish("t", {"n": 2})
    backend.publish("t", {"n": 3})
    assert [inbox.get(timeout=HANG)["n"] for _ in range(3)] == [1, 2, 3]


def test_what_is_kept_per_sender_is_bounded(server) -> None:
    backend = RedisPushBackend(fakeredis.FakeRedis(server=server, decode_responses=True))
    inbox: queue.Queue = queue.Queue()
    backend.subscribe_local("t", inbox)
    assert all(backend._is_newer("t", f"worker {n}", 1) for n in range(100))
    assert len(backend._newest["t"]) == 64
    assert not backend._is_newer("t", "worker 99", 1)
    assert all(backend._is_newer(f"topic {n}", "worker", 1) for n in range(5000))
    assert len(backend._newest) == 4096


def test_a_forked_worker_sends_under_its_own_id(server) -> None:
    inbox = _reader_on_another_worker(server, "t")
    backend = RedisPushBackend(fakeredis.FakeRedis(server=server, decode_responses=True))
    for n in (1, 2, 3):
        backend.publish("t", {"n": n})
    backend._start_fresh()  # what a fork runs in the child
    backend.publish("t", {"n": 4})
    assert [inbox.get(timeout=HANG)["n"] for _ in range(4)] == [1, 2, 3, 4]


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
def test_a_real_fork_leaves_the_waiting_pushes_to_the_parent() -> None:
    script = """
import asyncio, os, threading
from ux_channel.redis_extra import RedisPushBackend

class Redis:
    def publish(self, channel, message):
        asked.set()
        answers.wait(30)
        os.write(1, (message + "\\n").encode())
        return 1

asked, answers = threading.Event(), threading.Event()
backend = RedisPushBackend(Redis())

async def main():
    backend.publish("t", "on its way")
    backend.publish("t", "waits")

asyncio.run(main())
asked.wait(30)
child = os.fork()
if child == 0:
    answers = threading.Event()  # the parent's thread may have held its lock
answers.set()
backend.publish("t", "parent" if child else "child")
if child:
    os.waitpid(child, 0)
"""
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120)
    sent: dict = {}
    for sender, count, payload in map(json.loads, done.stdout.splitlines()):
        sent.setdefault(sender, []).append((count, payload))
    assert sorted(sent.values()) == [[(1, "child")], [(1, "on its way"), (2, "waits"), (3, "parent")]], done.stderr


def test_the_last_push_before_exit_is_sent() -> None:
    script = """
import asyncio, fakeredis
from ux_channel.redis_extra import RedisPushBackend

class Slow(fakeredis.FakeRedis):
    def publish(self, *args, **kwargs):
        ending.wait(30)
        print("sent", args[1], flush=True)
        return 0

import atexit, threading
ending = threading.Event()
backend = RedisPushBackend(Slow())

async def main():
    backend.publish("t", {"n": 1})

asyncio.run(main())
atexit.register(ending.set)
"""
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120)
    assert done.stdout.startswith("sent") and '{"n":1}' in done.stdout, done.stderr
