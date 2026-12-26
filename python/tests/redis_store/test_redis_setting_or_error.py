"""A Redis that is set but cannot be used is an error, never memory; an outage is logged once (#246)."""

from __future__ import annotations

import logging
import sys
import threading
import traceback
from types import SimpleNamespace

import fakeredis
import pytest
import redis

from ux_channel.mcp.sessions import build_session_store
from ux_channel.realtime.webrtc import rtc_store_from_config
from ux_channel.redis_extra import RedisIntentLog, RedisPushBackend
from ux_channel.redis_extra.resilience import ResilientRedis
from ux_channel.transport.intent_sync import IntentSyncMessage, RedisIntentSyncBus
from ux_channel.transport.outbox import attach_outbox

GOOD = "redis://:hunter2pw@127.0.0.1:1/0"
WRONG = [
    "hunter2pw@cache:6379",
    "redis://:hunter2pw#x@cache:6379/0",  # redis-py quotes a part of this password in its error
    "redis://:hunter2pw/x@cache:6379/0",
    "redis://:x?hunter2pw=1@cache:6379/0",
    "redis://:hunter2pw@cache:99999999/0",
    "redis://:hunter2pw@cache/0?socket_timeout=abc",
    "redis://:hunter2pw@cache/0?no_such_option=1",  # redis-py finds this only when it connects
    "redis://:hunter2pw@cache/0?protocol=9",
]
USERS = {
    "rooms": lambda url: rtc_store_from_config(SimpleNamespace(redis_url=url)),
    "outbox": lambda url: attach_outbox(SimpleNamespace(config=SimpleNamespace(redis_url=url))),
    "mcp sessions": lambda url: build_session_store(url, secret="s"),
    "push": RedisPushBackend,
    "intent log": RedisIntentLog,
    "intent sync": RedisIntentSyncBus,
}


@pytest.mark.parametrize("build", USERS.values(), ids=USERS)
def test_a_wrong_url_or_a_missing_package_is_an_error(build, monkeypatch):
    with pytest.raises(ValueError, match="redis_url.*REDIS_URL"):
        build(WRONG[0])
    monkeypatch.setitem(sys.modules, "redis", None)  # import redis -> ImportError
    with pytest.raises(ImportError, match=r"redis_url.*REDIS_URL.*ux-channel\[redis\]"):
        build(GOOD)


@pytest.mark.parametrize("url", WRONG)
def test_the_error_does_not_show_the_password(url):
    with pytest.raises(ValueError, match="redis_url.*REDIS_URL") as err:
        ResilientRedis(url)
    assert "hunter2pw" not in "".join(traceback.format_exception(err.value))
    assert err.value.__context__ is None  # error trackers read it even after "from None"


def test_the_check_does_not_connect(monkeypatch):
    connects = []
    monkeypatch.setattr(redis.connection.AbstractConnection, "connect", lambda *a, **k: connects.append(1))
    ResilientRedis(GOOD)
    assert connects == []


@pytest.fixture
def server():
    return fakeredis.FakeServer()


def lines(caplog):
    return [r.getMessage().split(":")[0] for r in caplog.records if r.name.startswith("ux_channel")]


CALLS = {
    "push": (RedisPushBackend, lambda b: b.publish("t", {})),
    "intent log": (RedisIntentLog, lambda b: b.append({"action": "a"}, None)),
    "intent sync": (RedisIntentSyncBus, lambda b: b.publish(IntentSyncMessage(seq=1, action="a", ok=True))),
}


@pytest.mark.parametrize("build,call", CALLS.values(), ids=CALLS)
def test_an_outage_is_one_line_when_it_starts_and_one_when_it_is_over(server, caplog, build, call):
    user = build(fakeredis.FakeRedis(server=server, decode_responses=True))
    with caplog.at_level(logging.INFO):
        for _ in range(2):
            server.connected = False
            for _ in range(5):
                call(user)
            server.connected = True
            user._rr._open_until = 0  # the pause after three failures is over
            for _ in range(5):
                call(user)
    assert lines(caplog) == ["Redis is down", "Redis is back"] * 2


LISTENERS = {
    "push": (RedisPushBackend, lambda b: b.subscribe_local("t", object())),
    "intent sync": (RedisIntentSyncBus, lambda b: b.subscribe(lambda m: None)),
}


@pytest.mark.parametrize("build,listen", LISTENERS.values(), ids=LISTENERS)
def test_a_listener_does_not_log_each_try(server, monkeypatch, build, listen):
    user = build(fakeredis.FakeRedis(server=server, decode_responses=True))
    tries, logged, tried, back = [], [], threading.Event(), threading.Event()
    client = user._rr.client

    def count_client():
        tries.append(1)
        if len(tries) == 4:
            tried.set()
        return client()

    class Watch(logging.Handler):
        def emit(self, record):
            logged.append(record.getMessage().split(":")[0])
            if logged[-1] == "Redis is back":
                back.set()

    watch, log = Watch(), logging.getLogger("ux_channel.redis")
    listen(user)
    monkeypatch.setattr(user._rr, "client", count_client)
    log.addHandler(watch)
    try:
        server.connected = False
        assert tried.wait(30)
        server.connected = True
        assert back.wait(30)
    finally:
        log.removeHandler(watch)
    assert logged == ["Redis is down", "Redis is back"]
