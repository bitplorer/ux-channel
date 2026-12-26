"""A raw push that arrives on Redis is filtered like a local publish.

``PushBus.publish`` filters before it writes. Another worker can publish
the same topic straight to Redis. That copy must not reach ``/push`` with
a live ``onclick`` when this channel's policy would have removed it.
"""

from __future__ import annotations

import json
import threading

import fakeredis
from fastapi import FastAPI
from fastapi.testclient import TestClient

from helpers.waiting import wait_until
from ux_channel import Channel, ChannelConfig
from ux_channel.redis_extra import RedisPushBus

_SECRET = "redis-inbound-secret-32chars-min!"
_TOPIC = "board"
_MARK = "REDIS-MARK-9f3c"
_HTML = f'<div id="m">{_MARK}</div><div onclick="window.PWN(1)">x</div>'


def _boot(policy: str):
    app = FastAPI()
    cfg = ChannelConfig.development(
        secret=_SECRET,
        morph_html_policy=policy,
        observe="off",
        allow_memory_stores=True,
    )
    ch = Channel.boot(app, config=cfg)
    fake = fakeredis.FakeRedis(decode_responses=True)
    bus = RedisPushBus(fake)
    bus.morph_html_policy = policy
    bus._policy_bound = True
    bus.navigate_allowed_hosts = ()
    ch.registry.push_bus = bus
    ch.push_bus = bus
    return app, bus, fake


def _sse(client: TestClient, sink: list[str], ready: threading.Event) -> None:
    with client.stream("GET", f"/ux-channel/push/{_TOPIC}") as resp:
        assert resp.status_code == 200, resp.status_code
        ready.set()
        for chunk in resp.iter_text():
            sink.append(chunk)
            if _MARK in "".join(sink):
                return


def test_redis_inbound_onclick_is_filtered_on_push() -> None:
    """Publish the raw onclick on Redis, not through ``PushBus.publish``."""
    app, bus, fake = _boot("strict")
    client = TestClient(app)
    sink: list[str] = []
    ready = threading.Event()
    thread = threading.Thread(target=_sse, args=(client, sink, ready), daemon=True)
    thread.start()
    wait_until(ready.is_set, "SSE route did not open")
    wait_until(lambda: _TOPIC in bus.backend._redis_topics, "topic not joined on Redis")

    raw = {
        "ok": True,
        "ops": [{"op": "swap", "target": "#t", "html": _HTML}],
    }
    fake.publish(bus.backend._ch(_TOPIC), json.dumps(raw))

    wait_until(lambda: _MARK in "".join(sink), "no push arrived from Redis")
    body = "".join(sink)
    assert "onclick" not in body.lower(), body
    thread.join(timeout=1)
