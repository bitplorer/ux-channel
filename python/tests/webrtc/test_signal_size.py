"""One size limit for a signal, with every store and on every way in (#217)."""

from __future__ import annotations

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig
from ux_channel.realtime import webrtc
from ux_channel.redis_extra import RedisRtcStore


@pytest.fixture(params=["memory", "redis"])
def client(request, monkeypatch):
    if request.param == "redis":
        store = RedisRtcStore(fakeredis.FakeRedis(decode_responses=True))
        monkeypatch.setattr(webrtc, "MemoryRtcStore", lambda **_kw: store)
    webrtc.reset_rtc_store()
    app = FastAPI()
    Channel.boot(app, config=ChannelConfig.development("s" * 40, rate_limit_per_minute=0))
    yield TestClient(app)
    webrtc.reset_rtc_store()


def body(size, kind="offer"):
    """A signal whose payload is *size* bytes of JSON."""
    payload = {"type": "offer", "sdp": "v=0"} if kind == "offer" else {"candidate": ""}
    key = "sdp" if kind == "offer" else "candidate"
    payload[key] += "x" * (size - webrtc._json_size(payload))
    return {"op": "signal", "room": "room", "from": "a", "to": "b", "kind": kind, "payload": payload}


@pytest.mark.parametrize("kind", ["offer", "ice"])
def test_a_signal_over_the_limit_is_refused_and_not_stored(client, kind):
    limit = webrtc.MAX_PAYLOAD_BYTES
    refusal = f"{kind} payload too large (max {limit} bytes of JSON)"
    posted = client.post("/ux-channel/rtc", json=body(limit + 1, kind))
    assert (posted.status_code, posted.json()["error"]) == (400, refusal)
    with client.websocket_connect("/ux-channel/rtc/ws?room=room&peer=a") as ws:
        ws.receive_json()
        ws.send_json(body(limit + 1, kind))
        assert ws.receive_json() == {"type": "error", "error": refusal}
        ws.send_json(body(limit, kind))
        assert ws.receive_json()["type"] == "ack"
    inbox = client.get("/ux-channel/rtc?room=room&peer=b").json()["signals"]
    assert [webrtc._json_size(s["payload"]) for s in inbox] == [limit]