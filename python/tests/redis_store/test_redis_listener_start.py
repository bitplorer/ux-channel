"""The push and intent-sync listeners start once and join every topic.

A rival call runs on a second thread inside the gap. Without the lock it runs
to its end there; with the lock it waits, so ``join`` returns on its timeout.
"""

from __future__ import annotations

import queue
import threading
import time

import fakeredis
import pytest

from ux_channel.redis_extra import RedisPushBackend
from ux_channel.transport.intent_sync import IntentSyncMessage, RedisIntentSyncBus


def _run_in_gap(fn) -> threading.Thread:
    rival = threading.Thread(target=fn, daemon=True)
    rival.start()
    rival.join(0.5)
    return rival


def _until(ready, what: str) -> None:
    end = time.monotonic() + 15
    while not ready():
        assert time.monotonic() < end, what
        threading.Event().wait(0.01)


def _started(monkeypatch, name: str) -> list:
    """Record each listener thread that starts."""
    seen: list = []
    start = threading.Thread.start

    def record(self):
        if self.name == name:
            seen.append(self)
        start(self)

    monkeypatch.setattr(threading.Thread, "start", record)
    return seen


def _gap_at_start_check(cls, rival):
    """*cls*, with *rival* run right after the first read that decides to start."""

    class Gapped(cls):
        def __getattribute__(self, name):
            value = super().__getattribute__(name)
            if name in ("_started", "_thread") and not self.__dict__.get("rival"):
                self.__dict__["rival"] = True
                self.__dict__["rival"] = _run_in_gap(lambda: rival(self))
            return value

    return Gapped


@pytest.fixture
def server():
    return fakeredis.FakeServer()


def _client(server):
    return fakeredis.FakeRedis(server=server, decode_responses=True)


def _receives(server, be, topic: str, q: queue.Queue) -> None:
    """A push of another worker on *topic* reaches *q*."""
    channel = be._ch(topic)
    other = _client(server)
    _until(lambda: dict(other.pubsub_numsub(channel))[channel] == 1, f"{topic} never subscribed")
    RedisPushBackend(other).publish(topic, {"topic": topic})
    assert q.get(timeout=15) == {"topic": topic}


def test_topic_that_arrives_while_the_push_listener_starts_is_subscribed(server) -> None:
    be = RedisPushBackend(_client(server))
    qa, qb = queue.Queue(), queue.Queue()
    real, rivals = be._rr.client, []

    def client():
        if not rivals:
            rivals.append(None)
            rivals.append(_run_in_gap(lambda: be.subscribe_local("b", qb)))
        return real()

    be._rr.client = client
    be.subscribe_local("a", qa)
    rivals[1].join(15)
    _receives(server, be, "a", qa)
    _receives(server, be, "b", qb)


def test_two_first_push_subscribers_start_one_listener(server, monkeypatch) -> None:
    started = _started(monkeypatch, "ux-redis-push")
    qa, qb = queue.Queue(), queue.Queue()
    be = _gap_at_start_check(RedisPushBackend, lambda b: b.subscribe_local("b", qb))(_client(server))
    be.subscribe_local("a", qa)
    be.rival.join(15)
    assert len(started) == 1
    _receives(server, be, "a", qa)
    _receives(server, be, "b", qb)


def test_push_topic_added_during_an_outage_joins_when_redis_is_back(server) -> None:
    be = RedisPushBackend(_client(server))
    server.connected = False
    q: queue.Queue = queue.Queue()
    be.subscribe_local("a", q)
    be.publish("a", {"n": 1})
    assert q.get_nowait() == {"n": 1}  # this process still gets its own pushes
    server.connected = True
    _receives(server, be, "a", q)


def test_push_topic_added_when_the_listener_lost_redis_joins_later(server) -> None:
    be = RedisPushBackend(_client(server))
    qa, qb = queue.Queue(), queue.Queue()
    be.subscribe_local("a", qa)
    server.connected = False
    be.subscribe_local("b", qb)
    server.connected = True
    _receives(server, be, "a", qa)
    _receives(server, be, "b", qb)


def test_push_subscribe_without_soft_fail_raises_and_keeps_no_queue(server) -> None:
    be = RedisPushBackend(_client(server), soft_fail=False)
    server.connected = False
    with pytest.raises(Exception, match="(?i)connect"):
        be.subscribe_local("a", queue.Queue())
    assert be._local == {}


@pytest.mark.parametrize("new_first", [True, False])
def test_push_topic_outlives_its_last_reader(server, new_first) -> None:
    be = RedisPushBackend(_client(server))
    old, new = queue.Queue(), queue.Queue()
    be.subscribe_local("a", old)
    steps = [lambda: be.subscribe_local("a", new), lambda: be.unsubscribe_local("a", old)]
    for step in steps if new_first else reversed(steps):
        step()
    _receives(server, be, "a", new)
    assert old.empty()


def test_two_first_sync_subscribers_start_one_listener(server, monkeypatch) -> None:
    started = _started(monkeypatch, "uid-intent-sync")
    got: queue.Queue = queue.Queue()
    bus = _gap_at_start_check(RedisIntentSyncBus, lambda b: b.subscribe(lambda m: None))(
        _client(server), worker_id="w1"
    )
    try:
        bus.subscribe(got.put)
        bus.rival.join(15)
        assert len(started) == 1
        other = _client(server)
        _until(lambda: dict(other.pubsub_numsub(bus.channel))[bus.channel] == 1, "not subscribed")
        sender = RedisIntentSyncBus(other, worker_id="w2")
        sender.publish(IntentSyncMessage(1, "first", True))
        sender.publish(IntentSyncMessage(2, "second", True))
        assert [got.get(timeout=15).action for _ in range(2)] == ["first", "second"]
    finally:
        bus.close()


def test_sync_bus_closed_while_its_listener_connects_leaves_no_subscription(server) -> None:
    client = _client(server)
    bus = RedisIntentSyncBus(client, worker_id="w1")
    real = client.pubsub

    def pubsub(**kwargs):
        bus.close()
        return real(**kwargs)

    client.pubsub = pubsub
    bus.subscribe(lambda m: None)
    bus._thread.join(15)
    assert not bus._thread.is_alive()
    assert dict(_client(server).pubsub_numsub(bus.channel))[bus.channel] == 0
