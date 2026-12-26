"""Redis pubsub intent sync + connection resilience + soft-fail."""

from __future__ import annotations


import pytest
from fastapi import FastAPI

from helpers.waiting import wait_until
from ux_channel import Channel, ChannelConfig, Intent
from ux_channel.transport.intent_sync import (
    MemoryIntentSyncBus,
    attach_intent_sync,
)
from ux_channel.devtools.intent_log import attach_intent_log
from ux_channel.redis_extra.resilience import RedisUnavailable, ResilientRedis


SECRET = "sync-resilience-secret-key-32b!!"


def _ch():
    app = FastAPI()
    return Channel.boot(
        app,
        config=ChannelConfig.development(
            secret=SECRET, allow_memory_stores=True, require_cap=False
        ),
    )


def test_memory_intent_sync_pubsub_style():
    ch = _ch()
    seen = []
    bus = attach_intent_sync(ch, bus=MemoryIntentSyncBus())
    bus.subscribe(lambda m: seen.append(m.action))

    @ch.on
    def go():
        return ch.done(notice="n")

    ch.registry.dispatch(Intent(action="go", args={}, cap=ch.mint("go", {})))
    assert "go" in seen


def test_redis_intent_sync_with_fakeredis():
    fakeredis = pytest.importorskip("fakeredis")
    from ux_channel.transport.intent_sync import RedisIntentSyncBus, attach_intent_sync

    r = fakeredis.FakeRedis(decode_responses=True)
    ch = _ch()
    bus = RedisIntentSyncBus(r, prefix="t:sync:", worker_id="A")
    remote_seen = []
    bus_b = RedisIntentSyncBus(r, prefix="t:sync:", worker_id="B")
    bus_b.subscribe(remote_seen.append)
    wait_until(lambda: dict(r.pubsub_numsub(bus_b.channel))[bus_b.channel] == 1, "not subscribed")
    attach_intent_sync(ch, bus=bus)

    @ch.on
    def act():
        return ch.done(notice="z")

    ch.registry.dispatch(Intent(action="act", args={}, cap=ch.mint("act", {})))
    wait_until(lambda: remote_seen, "no sync message arrived")
    assert [(m.worker, m.action, m.ok) for m in remote_seen] == [("A", "act", True)]
    bus_b.close()


def test_resilient_redis_soft_fail_bad_url():
    rr = ResilientRedis("redis://127.0.0.1:1/0", soft_fail=True)
    # should not raise hard on soft_fail
    try:
        rr.ping()
    except RedisUnavailable:
        pass
