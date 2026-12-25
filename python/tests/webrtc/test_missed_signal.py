"""A signal that was not pushed to an open /rtc/ws still arrives, once and in order (#205)."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import ux_channel
from ux_channel import Channel, ChannelConfig
from ux_channel.realtime import webrtc
from ux_channel.redis_extra import RedisRtcStore

SDP = {"type": "offer", "sdp": "v=0"}


@pytest.fixture(autouse=True)
def fresh_store():
    webrtc.reset_rtc_store()
    yield
    webrtc.reset_rtc_store()


def use(monkeypatch, store):
    # Not get_rtc_store: a module first imported during the test would keep the replacement.
    monkeypatch.setattr(webrtc, "MemoryRtcStore", lambda **_kw: store)
    return store


@pytest.fixture(params=["memory", "redis"])
def store(request, monkeypatch):
    if request.param == "memory":
        made = webrtc.MemoryRtcStore()
    else:
        made = RedisRtcStore(fakeredis.FakeRedis(decode_responses=True))
    return use(monkeypatch, made)


@contextmanager
def joined():
    app = FastAPI()
    Channel.boot(app, config=ChannelConfig.development("s" * 40, rate_limit_per_minute=0))
    with TestClient(app).websocket_connect("/ux-channel/rtc/ws?room=room&peer=b") as sock:
        assert sock.receive_json()["type"] == "hello"
        yield sock


@pytest.fixture
def ws(store):
    with joined() as sock:
        yield sock


def signal(store, kind="ice", to="b"):
    payload = SDP if kind == "offer" else {"candidate": "c"}
    return store.signal("room", from_peer="a", to_peer=to, kind=kind, payload=payload)["id"]


def lost(store, monkeypatch, kind="offer"):
    """Write a signal to the inbox without a push, as while the Redis listener reconnects."""
    with monkeypatch.context() as patch:
        patch.setattr(store, "_subs", {})
        patch.setattr(store, "_publish", lambda *a: None, raising=False)
        return signal(store, kind)


def pushed(store, sock):
    """The ids of the signals the socket got for everything pushed so far."""
    for q in store._subs["room"]["b"]:
        q.put({"type": "marker"})
    return ids_until(sock, "marker")


def polled(sock, since):
    """The ids the socket gets for the 5 s poll of ux-webrtc.js."""
    sock.send_json({"op": "poll", "since": since})
    return ids_until(sock, "roster")


def ids_until(sock, last):
    ids = []
    while (msg := sock.receive_json())["type"] != last:
        if msg["type"] == "signal":
            ids.append(msg["id"])
    return ids


def test_a_lost_signal_arrives_with_the_next_one(store, ws, monkeypatch):
    offer = lost(store, monkeypatch)
    ice = signal(store)
    got = pushed(store, ws)
    assert got + polled(ws, max(got)) == [offer, ice]


def test_the_clients_own_signal_does_not_hide_a_lost_one(store, ws, monkeypatch):
    offer = lost(store, monkeypatch)
    ws.send_json({"op": "signal", "to": "a", "kind": "ice-done"})
    assert polled(ws, 0) == [offer]


def test_a_signal_between_the_snapshot_and_the_subscription_arrives(store, monkeypatch, request):
    subscribe, missed = store.subscribe, []

    def late(room, peer, q):
        missed.append(signal(store, "offer"))
        subscribe(room, peer, q)

    monkeypatch.setattr(store, "subscribe", late)
    sock = request.getfixturevalue("ws")
    ice = signal(store)
    got = pushed(store, sock)
    assert got + polled(sock, max(got)) == [*missed, ice]


def test_the_heartbeat_sends_what_it_finds(store, monkeypatch, request):
    wait, idle = webrtc.await_rtc_inbox, threading.Event()

    async def quiet(inbox, **kw):
        if idle.is_set():
            idle.clear()
            return None  # 20 s without a message
        return await wait(inbox, **kw)

    monkeypatch.setattr(webrtc, "await_rtc_inbox", quiet)
    sock = request.getfixturevalue("ws")
    offer = lost(store, monkeypatch)
    idle.set()
    assert pushed(store, sock) + pushed(store, sock) == [offer]

def test_each_signal_is_sent_once(store, ws, monkeypatch):
    if isinstance(store, RedisRtcStore):  # pushed here, and again by the listener of this worker

        def publish(room, peer, message):
            store._fan_in({"type": "pmessage", "data": json.dumps({"room": room, "to": peer, "message": message})})

        monkeypatch.setattr(store, "_publish", publish)
    sent = [signal(store, "offer"), signal(store)]
    got = pushed(store, ws)
    assert got + polled(ws, 0) + polled(ws, max(got)) == sent

def test_a_store_that_fails_once_does_not_end_the_socket(store, ws, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(store, "inbox", lambda *a: 1 / 0)
        offer = signal(store, "offer")
        assert pushed(store, ws) == []
    assert polled(ws, 0) == [offer]


def later(monkeypatch, seconds):
    monkeypatch.setattr("time.time", lambda now=webrtc._now() + seconds: now)


def test_ids_rise_when_a_room_moves_to_another_server(monkeypatch):
    """A page that stays open skips ids up to the last it has seen."""
    older = webrtc.MemoryRtcStore()
    signal(older)
    later(monkeypatch, 1)
    seen = [signal(webrtc.MemoryRtcStore()) for _ in range(2)][-1]
    later(monkeypatch, 1)
    assert signal(older) > seen
    assert signal(webrtc.MemoryRtcStore()) > seen


@pytest.mark.parametrize("comes_back", ["empty", "from an older snapshot"])
def test_an_open_socket_gets_new_signals_after_redis_lost_data(monkeypatch, comes_back):
    store = use(monkeypatch, RedisRtcStore(fakeredis.FakeRedis(decode_responses=True)))
    signal(store)
    snapshot = {key: store.r.dump(key) for key in store.r.keys("*seq*")}
    with joined() as sock:
        seen = [signal(store) for _ in range(5)]
        assert pushed(store, sock) == seen
        store.r.flushall()
        for key, value in snapshot.items():
            if comes_back != "empty":
                store.r.restore(key, 0, value)
        later(monkeypatch, 1)
        new = [signal(store, "offer"), signal(store)]
        assert pushed(store, sock) == new
        assert new[0] > seen[-1]


_RUNNER = """
globalThis.document = {readyState: "complete", body: null, addEventListener() {}};
globalThis.location = {protocol: "https:", host: "app.example.com"};
globalThis.setInterval = () => 0;
let socket;
globalThis.WebSocket = class {
  constructor() { this.readyState = 1; socket = this; setImmediate(() => { this.onopen(); hello([1, 2]); }); }
  send() {}
};
const sig = id => ({type: "signal", id, from: "a", kind: "offer", payload: {type: "offer", sdp: "" + id}});
const say = m => socket.onmessage({data: JSON.stringify(m)});
const hello = ids => say({type: "hello", peer: "b", peers: [{id: "a"}, {id: "b"}], signals: ids.map(sig)});
const applied = [];
globalThis.RTCPeerConnection = class {
  constructor() { this.signalingState = "stable"; }
  createDataChannel() { return {}; }
  async createAnswer() { return {type: "answer", sdp: ""}; }
  async setLocalDescription(d) { this.localDescription = d; }
  async setRemoteDescription(d) { applied.push(Number(d.sdp)); }
};
globalThis.fetch = async () => ({ok: true, json: async () => ({peers: [{id: "a"}], signals: [2, 3, 4].map(sig)})});
require(process.argv[1]);
(async () => {
  const room = await globalThis.UxWebRTC.join({peerId: "b"});
  const poll = room._poll();   // answered after the socket is back
  hello([1, 2, 3]);            // the socket opened again: the whole inbox
  await poll;
  say(sig(5));
  await new Promise(setImmediate);
  console.log(JSON.stringify({applied, since: room.since}));
  process.exit(0);
})();
"""


def test_the_client_applies_a_repeated_signal_once():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    script = Path(ux_channel.__file__).parent / "static" / "ux-webrtc.js"
    proc = subprocess.run(
        [node, "-e", _RUNNER, str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"applied": [1, 2, 3, 4, 5], "since": 5}