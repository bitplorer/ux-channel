"""A push from an event loop does not wait for Redis; order and failures are kept."""

from __future__ import annotations

import asyncio
import logging
import queue
import subprocess
import sys
import threading

import fakeredis
import pytest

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
    return fakeredis.FakeServer()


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
    assert done.stdout.split() == ["sent", '{"n":1}'], done.stderr
