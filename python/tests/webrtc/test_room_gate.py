"""Every route that touches a room refuses the same requests (#109)."""

from __future__ import annotations

import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from ux_channel import Channel, ChannelConfig
from ux_channel.asgi.fastapi import mount_channel
from ux_channel.realtime.webrtc import reset_rtc_store
from ux_channel.realtime.webrtc_metrics import rtc_metrics

BASE = "/ux-channel"
WS = "wss://app.example.com"
OWN = {"origin": "https://app.example.com"}
FOREIGN = {"origin": "https://evil.example"}
SDP = "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 0\r\na="


def _ws(client, room, query, headers):
    query = "&".join(f"{k}={v}" for k, v in {"room": room, "peer": "peer_one", **query}.items())
    try:
        with client.websocket_connect(f"{WS}{BASE}/rtc/ws?{query}", headers=headers) as ws:
            assert ws.receive_json()["type"] == "hello"
            return 200
    except WebSocketDisconnect as exc:
        assert exc.code == 1008
        return 429 if "rate" in exc.reason else 403


def _http(method, path, **kw):
    def call(client, room, query, headers):
        params = {**query, **{k: v.format(room=room) for k, v in kw.get("params", {}).items()}}
        body = {k: v.format(room=room) for k, v in kw["json"].items()} if "json" in kw else None
        return client.request(
            method, BASE + path.format(room=room), params=params, headers=headers, json=body,
            content=kw.get("content"),
        ).status_code

    return call


ROUTES = {
    "GET /rtc": _http("GET", "/rtc", params={"room": "{room}", "peer": "peer_one"}),
    "POST /rtc": _http(
        "POST", "/rtc", json={"op": "leave", "room": "{room}", "peer": "peer_one"}
    ),
    "GET /rtc/ice": _http("GET", "/rtc/ice", params={"room": "{room}"}),
    "WS /rtc/ws": _ws,
    "POST /whip/{room}": _http("POST", "/whip/{room}", content=SDP + "pub"),
    "POST /whep/{room}": _http("POST", "/whep/{room}"),
    "POST /sfu/token": _http("POST", "/sfu/token", json={"room": "{room}", "identity": "ann"}),
}
NO_ROOM_DATA = {"GET /rtc/metrics"}


@pytest.fixture(autouse=True)
def _fresh_store():
    reset_rtc_store()
    rtc_metrics.reset()
    yield
    reset_rtc_store()


def _boot(client="testclient", trusted_proxy=False, **extra):
    app = FastAPI()
    ch = Channel.boot(config=ChannelConfig.production(
        secret="prod-secret-key-at-least-32-chars!!", allow_memory_stores=True,
        whip_enabled=True, sfu_provider="livekit", sfu_url="wss://sfu.example",
        sfu_api_key="key", sfu_api_secret="secret-secret-secret-secret-1234", **extra,
    ))
    mount_channel(app, ch.registry, config=ch.config, trusted_proxy=trusted_proxy)
    return ch, TestClient(app, base_url="https://app.example.com", client=(client, 1))


@pytest.fixture(params=ROUTES)
def route(request):
    return ROUTES[request.param]


def test_the_table_lists_every_room_route():
    _, client = _boot()
    found = {
        f"{method.upper()} {path.removeprefix(BASE)}"
        for path, methods in client.app.openapi()["paths"].items()
        if "{room}" in path or path.startswith((f"{BASE}/rtc", f"{BASE}/sfu"))
        for method in methods
    }
    assert found == {r for r in ROUTES if not r.startswith("WS ")} | NO_ROOM_DATA


def test_every_room_route_refuses_what_the_ticket_does_not_cover(route):
    ch, client = _boot()
    good = ch.webrtc.sign_ticket("lobby", sub="ann")
    other_room = ch.webrtc.sign_ticket("kitchen", sub="ann")
    assert route(client, "lobby", {}, OWN) == 403
    assert route(client, "lobby", {"ticket": "nonsense"}, OWN) == 403
    assert route(client, "lobby", {"ticket": other_room}, OWN) == 403
    assert route(client, "lobby", {"ticket": good}, FOREIGN) == 403
    assert route(client, "lobby", {"ticket": good}, {"origin": "null"}) == 403
    # 404: let in, nobody publishes yet
    assert route(client, "lobby", {"ticket": good}, OWN) in (200, 202, 404)
    assert route(client, "lobby", {"ticket": good}, {}) in (200, 202, 404)
    ch.revoke_ticket(good)
    assert route(client, "lobby", {"ticket": good}, OWN) == 403


def test_every_room_route_is_rate_limited(route):
    ch, client = _boot(webrtc_rate_per_minute=1, webrtc_rate_burst=3)
    ticket = {"ticket": ch.webrtc.sign_ticket("lobby", sub="ann")}
    assert 429 in [route(client, "lobby", ticket, OWN) for _ in range(4)]


LIMIT = {"webrtc_rate_per_minute": 1, "webrtc_rate_burst": 3}


def _names(client, ticket, headers=None):
    """Four requests to each route that takes a name, always under a new name."""
    def get(path, **params):
        return client.get(BASE + path, params={"room": "lobby", **ticket, **params}, headers=headers)

    def sfu(i):
        return client.post(f"{BASE}/sfu/token", params=ticket, headers=headers,
                           json={"room": "lobby", "identity": f"name{i}"})

    return {
        "/rtc": lambda i: get("/rtc", peer=f"name{i}"),
        "/rtc/ice": lambda i: get("/rtc/ice", sub=f"name{i}"),
        "/sfu/token": sfu,
    }


@pytest.mark.parametrize("path", ["/rtc", "/rtc/ice", "/sfu/token"])
def test_the_limit_counts_the_ticket_not_the_name_asked_for(path):
    ch, client = _boot(**LIMIT)
    ask = _names(client, {"ticket": ch.webrtc.sign_ticket("lobby")})[path]
    assert 429 in [ask(i).status_code for i in range(4)]


def test_one_member_cannot_use_up_the_limit_of_another():
    ch, client = _boot(**LIMIT)
    ann, bob = ({"ticket": ch.webrtc.sign_ticket("lobby", sub=s)} for s in ("ann", "bob"))
    assert 429 in [_names(client, ann)["/rtc"](i).status_code for i in range(4)]
    assert _names(client, bob)["/rtc"](0).status_code == 200


OPEN = {**LIMIT, "webrtc_require_ticket": False}
SPOOFED = [{"x-real-ip": f"10.0.0.{i}", "x-forwarded-for": f"10.0.0.{i}"} for i in range(4)]


def test_without_tickets_the_limit_counts_the_client_address():
    _, client = _boot(client="192.0.2.1", **OPEN)
    other = TestClient(client.app, base_url=str(client.base_url), client=("192.0.2.2", 1))
    # No proxy is trusted, so a client cannot pick its address.
    codes = [_names(client, {}, h)["/rtc"](i).status_code for i, h in enumerate(SPOOFED)]
    assert codes == [200, 200, 200, 429]
    assert _names(other, {})["/rtc"](0).status_code == 200


def test_a_trusted_proxy_names_the_client():
    _, client = _boot(trusted_proxy=True, **OPEN)
    codes = [_names(client, {}, h)["/rtc"](i).status_code for i, h in enumerate(SPOOFED)]
    assert codes == [200] * 4
    assert 429 in [_names(client, {}, SPOOFED[0])["/rtc"](i).status_code for i in range(4)]


def _post(client, path, ticket, content=""):
    """As a WHIP client outside a browser: bearer ticket, no Origin."""
    return client.post(
        BASE + path, content=content, headers={"authorization": f"Bearer {ticket}"}
    )


def _publisher(client, ticket):
    peers = client.get(
        f"{BASE}/rtc", params={"room": "lobby", "peer": "member", "ticket": ticket}
    ).json()["peers"]
    (pub,) = [p["id"] for p in peers if p["name"] == "whip-publisher"]
    return pub


def test_whip_client_outside_a_browser_publishes_and_plays():
    ch, client = _boot()
    ann, bob = (ch.webrtc.sign_ticket("lobby", sub=s) for s in ("ann", "bob"))
    assert _post(client, "/whip/lobby", ann, SDP + "ann").status_code == 202
    played = _post(client, "/whep/lobby", bob)
    assert (played.status_code, played.text) == (201, SDP + "ann")
    client.post(f"{BASE}/rtc", params={"ticket": bob}, json={
        "op": "signal", "room": "lobby", "from": "member", "to": _publisher(client, bob),
        "kind": "answer", "payload": {"type": "answer", "sdp": SDP + "answer"},
    }).raise_for_status()
    answered = _post(client, "/whip/lobby", ann, SDP + "ann")
    assert (answered.status_code, answered.text) == (201, SDP + "answer")


@pytest.fixture
def next_second(monkeypatch):
    """Tickets signed for one room and subject in the same second are the same ticket."""
    now = time.time()

    def step():
        nonlocal now
        now += 1
        monkeypatch.setattr(time, "time", lambda: now)

    step()
    return step


def test_another_member_cannot_take_or_read_the_publishers_session(next_second):
    ch, client = _boot()
    ann, bob = (ch.webrtc.sign_ticket("lobby", sub=s) for s in ("ann", "bob"))
    next_second()
    renewed = ch.webrtc.sign_ticket("lobby", sub="ann")
    assert renewed != ann
    assert _post(client, "/whip/lobby", ann, SDP + "ann").status_code == 202
    assert _post(client, "/whip/lobby", bob, SDP + "bob").status_code == 409
    pub = _publisher(client, bob)
    query = {"ticket": bob}
    for slot in (pub, "whip-sub"):
        assert client.get(
            f"{BASE}/rtc", params={"room": "lobby", "peer": slot, **query}
        ).status_code == 403
        assert _ws(client, "lobby", {"peer": slot, **query}, {}) == 403
        for body in (
            {"op": "leave", "peer": slot, "from": "member"},
            {"op": "signal", "from": slot, "peer": "member", "to": "whip-sub", "kind": "offer",
             "payload": {"type": "offer", "sdp": SDP + "bob"}},
        ):
            r = client.post(f"{BASE}/rtc", params=query, json={"room": "lobby", **body})
            assert r.status_code == 403
    # A member's own signal to the viewers' inbox is not the publisher's offer.
    client.post(f"{BASE}/rtc", params=query, json={
        "op": "signal", "room": "lobby", "from": "member", "to": "whip-sub", "kind": "offer",
        "payload": {"type": "offer", "sdp": SDP + "bob"},
    }).raise_for_status()
    assert _post(client, "/whep/lobby", bob).text == SDP + "ann"
    assert _post(client, "/whip/lobby", renewed, SDP + "ann2").status_code == 202
    assert _post(client, "/whep/lobby", bob).text == SDP + "ann2"


def test_tickets_without_a_subject_do_not_share_a_publisher_slot(next_second):
    ch, client = _boot()
    first = ch.webrtc.sign_ticket("lobby")
    next_second()
    second = ch.webrtc.sign_ticket("lobby")
    assert _post(client, "/whip/lobby", first, SDP).status_code == 202
    assert _post(client, "/whip/lobby", second, SDP).status_code == 409


@pytest.mark.parametrize("path", ["/whip/lobby", "/whep/lobby"])
def test_a_full_room_is_a_clean_refusal(path):
    ch, client = _boot(webrtc_max_peers=1)
    ticket = ch.webrtc.sign_ticket("lobby", sub="ann")
    params = {"room": "lobby", "peer": "member", "ticket": ticket}
    assert client.get(f"{BASE}/rtc", params=params).status_code == 200
    r = _post(client, path, ticket, SDP)
    assert (r.status_code, r.json()) == (409, {"error": "room full (max 1 peers)"})


def test_a_socket_cannot_signal_into_another_room_or_as_another_peer():
    ch, client = _boot()
    kitchen = {"room": "kitchen", "peer": "cook", "ticket": ch.webrtc.sign_ticket("kitchen")}
    lobby = {"room": "lobby", "peer": "cook", "ticket": ch.webrtc.sign_ticket("lobby")}
    for member in (kitchen, lobby):
        assert client.get(f"{BASE}/rtc", params=member).status_code == 200
    query = "&".join(f"{k}={v}" for k, v in {**lobby, "peer": "guest"}.items())
    with client.websocket_connect(f"{WS}{BASE}/rtc/ws?{query}") as ws:
        assert ws.receive_json()["type"] == "hello"
        ws.send_json({"op": "signal", "room": "kitchen", "from": "boss", "to": "cook",
                      "kind": "offer", "payload": {"type": "offer", "sdp": SDP}})
        while ws.receive_json()["type"] != "ack":
            pass
        seen = client.get(f"{BASE}/rtc", params=kitchen).json()
        assert seen["signals"] == [] and [p["id"] for p in seen["peers"]] == ["cook"]
        (signal,) = client.get(f"{BASE}/rtc", params=lobby).json()["signals"]
        assert signal["from"] == "guest"


@pytest.mark.parametrize("path", ["/rtc/metrics", "/metrics", "/health", "/ready", "/version"])
def test_public_status_routes_do_not_name_rooms(path):
    ch, client = _boot()
    params = {"room": "secret-board-meeting", "peer": "member",
              "ticket": ch.webrtc.sign_ticket("secret-board-meeting")}
    assert client.get(f"{BASE}/rtc", params=params).status_code == 200
    r = client.get(BASE + path)
    assert r.status_code == 200 and "secret-board" not in r.text
    if path == "/rtc/metrics":
        assert r.json()["gauges"] == {"room_peers_max": 1.0}
