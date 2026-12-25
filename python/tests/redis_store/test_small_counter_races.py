"""Counters keep every increment and expire, and edit_retry returns its own value (#142)."""
from __future__ import annotations

import threading

import fakeredis
import pytest

from ux_channel.devtools.metrics_prom import PrometheusMetrics
from ux_channel.devtools.observability import InMemoryMetrics
from ux_channel.host.stores import FileStateStore, MemoryStateStore
from ux_channel.redis_extra import RedisRateLimiter
from ux_channel.transport.ws_limits import WsRateLimiter


@pytest.mark.parametrize("which", ["action", "ws"])
def test_a_rate_limit_key_always_expires(which, monkeypatch):
    fake = fakeredis.FakeRedis(decode_responses=True)

    def lost(*_args, **_kw):
        raise ConnectionError("lost after INCR")

    monkeypatch.setattr(fake, "expire", lost)
    if which == "action":
        limiter = RedisRateLimiter(fake, rate_per_minute=2, burst=0)
        allow = lambda: limiter.allow("k")  # noqa: E731
    else:
        limiter = WsRateLimiter(max_connect_per_minute=2)
        limiter._redis = fake
        allow = lambda: limiter.allow_connect("k")[0]  # noqa: E731
    try:
        answers = [allow() for _ in range(3)]
    except ConnectionError:
        answers = None
    keys = fake.keys("*")
    assert len(keys) == 1 and 0 < fake.ttl(keys[0]) <= 120
    assert answers == [True, True, False]


@pytest.mark.parametrize("cls", [PrometheusMetrics, InMemoryMetrics])
def test_two_increments_at_once_both_count(cls):
    metrics = cls()
    other = threading.Thread(target=metrics.incr, args=("hits",))

    class One(float):
        """Added between the read and the write: the other thread increments there."""

        def __radd__(self, current):
            other.start()
            other.join(1)  # with a lock it can only finish later
            return current + 1.0

    metrics.incr("hits", One())
    other.join()
    assert metrics.counters == {"hits": 2.0}


@pytest.mark.parametrize("kind", ["memory", "file"])
def test_edit_retry_returns_the_value_it_stored(kind, tmp_path, monkeypatch):
    store = MemoryStateStore() if kind == "memory" else FileStateStore(tmp_path / "s.db")
    get = store.get

    def after_another_writer(key, default=None):
        store.set(key, "theirs")
        return get(key, default)

    monkeypatch.setattr(store, "get", after_another_writer)
    assert store.edit_retry("k", lambda _old: ["mine"]) == ["mine"]
    assert get("k") == ["mine"]


def test_edit_retry_returns_a_copy():
    store = MemoryStateStore()
    store.edit_retry("k", lambda _old: ["mine"]).append("later")
    assert store.get("k") == ["mine"]
