"""The RTC listener subscribes again after it loses Redis."""

from __future__ import annotations

import queue
import threading
from types import FunctionType, SimpleNamespace

import fakeredis
import pytest
from redis.exceptions import ConnectionError as RedisDown
from redis.exceptions import TimeoutError as RedisTimeout

from ux_channel import redis_extra
from ux_channel.redis_extra import RedisRtcStore


class _Broken:
    """A subscription whose connection fails at one step."""

    def __init__(self, step, error):
        self.step, self.error = step, error

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        pass

    def psubscribe(self, *_patterns):
        if self.step == "subscribe":
            raise self.error

    def get_message(self, **_kw):
        raise self.error

    def listen(self):
        raise self.error


@pytest.mark.parametrize(
    "step, error",
    [("read", RedisTimeout("quiet")), ("read", RedisDown("gone")), ("subscribe", RedisDown("down"))],
)
def test_signals_of_other_workers_arrive_after_the_listener_lost_redis(monkeypatch, step, error):
    server = fakeredis.FakeServer()
    client = fakeredis.FakeRedis(server=server, decode_responses=True)
    real, opened, back = client.pubsub, [], threading.Event()

    def pubsub(**kw):
        opened.append(None)
        if len(opened) < 3:
            return _Broken(step, error)
        sub = real(**kw)
        psubscribe = sub.psubscribe

        def subscribed(*patterns):
            psubscribe(*patterns)
            back.set()

        sub.psubscribe = subscribed
        return sub

    client.pubsub = pubsub
    pauses = []
    # Its listener gets a `time` of its own. The module's is also used by the
    # listeners that other tests left behind (#269).
    listen = FunctionType(
        redis_extra._rtc_listen.__code__,
        {**vars(redis_extra), "time": SimpleNamespace(sleep=pauses.append)},
    )
    monkeypatch.setattr(redis_extra, "_rtc_listen", listen)
    store, inbox = RedisRtcStore(client), queue.Queue()
    store.subscribe("room", "b", inbox)
    assert back.wait(15), "the listener never subscribed again"
    assert pauses == [1.0, 1.0]

    other = RedisRtcStore(fakeredis.FakeRedis(server=server, decode_responses=True))
    other.r.publish(other._fan_ch("room", "b"), "[]")  # not ours: skipped, not fatal
    other.signal("room", from_peer="a", to_peer="b", kind="ice-done", payload=None)
    assert inbox.get(timeout=15)["from"] == "a"
    assert len(opened) == 3
