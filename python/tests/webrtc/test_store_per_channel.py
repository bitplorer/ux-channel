"""Each Channel has its own WebRTC store; one that is dropped or closed ends its listener (#230)."""

from __future__ import annotations

import gc

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig
from ux_channel.redis_extra import RedisRtcStore

HEADERS = {"x-uid-channel": "1"}


@pytest.fixture
def server(monkeypatch):
    server = fakeredis.FakeServer()
    monkeypatch.setattr(
        "ux_channel.redis_extra._client",
        lambda url: fakeredis.FakeRedis(server=server, decode_responses=True),
    )
    return server


def boot(path, max_peers, redis_url=None):
    app = FastAPI()
    ch = Channel.boot(app, config=ChannelConfig.development(
        "dev-secret-key-32chars-minimum!!!!", path=path, webrtc_max_peers=max_peers, redis_url=redis_url
    ))
    return ch, TestClient(app)


def poll(client, path, peer):
    return client.get(f"{path}/rtc", params={"room": "lobby", "peer": peer}, headers=HEADERS)


@pytest.mark.parametrize("redis_url", [None, "redis://cache:6379/0"])
def test_another_channels_requests_do_not_replace_the_store(server, redis_url):
    (a, client_a), (b, client_b) = boot("/a", 2, redis_url), boot("/b", 3, redis_url)
    assert poll(client_a, "/a", "ann").status_code == poll(client_a, "/a", "cat").status_code == 200
    before = a.webrtc.store()
    sent = client_a.post("/a/rtc", headers=HEADERS, json={
        "op": "signal", "room": "lobby", "from": "ann", "to": "cat", "kind": "ice-done", "payload": {},
    })
    assert sent.status_code == 200
    poll(client_b, "/b", "ann")  # with memory stores, a different "lobby"
    got = poll(client_a, "/a", "cat").json()
    assert [s["from"] for s in got["signals"]] == ["ann"]
    assert a.webrtc.store() is before is not b.webrtc.store()
    assert (a.webrtc.store().max_peers, b.webrtc.store().max_peers) == (2, 3)


@pytest.mark.parametrize("end", ["drop", "close"])
def test_the_listener_ends_with_its_store(server, end):
    store = RedisRtcStore("redis://cache:6379/0")
    listener = store._pubsub_thread
    if end == "close":
        store.close()
    else:
        del store
        gc.collect()
    listener.join(15)
    assert not listener.is_alive()


def test_close_leaves_a_client_of_the_app_open():
    client = fakeredis.FakeRedis(decode_responses=True)
    closed = []
    client.close = lambda: closed.append(1)  # a ping would not tell: it connects again
    RedisRtcStore(client).close()
    assert closed == []
