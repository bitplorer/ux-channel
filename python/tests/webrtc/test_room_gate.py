"""Every route that touches a room refuses the same requests (#109)."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import time

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from itsdangerous import URLSafeTimedSerializer
from starlette.websockets import WebSocketDisconnect

from ux_channel import Channel, ChannelConfig
from ux_channel.asgi.fastapi import mount_channel
from ux_channel.realtime import webrtc
from ux_channel.realtime.webrtc_metrics import rtc_metrics
from ux_channel.redis_extra import RedisRtcStore
from ux_channel.security.ratelimit import client_ip_from_scope
from ux_channel.workplace import issue_mesh_membership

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


@pytest.fixture(autouse=True, params=["memory", "redis"])
def _fresh_store(request, monkeypatch):
    rtc_metrics.reset()
    if request.param == "redis":
        redis = fakeredis.FakeRedis(decode_responses=True)
        monkeypatch.setattr(webrtc, "MemoryRtcStore", lambda **kw: RedisRtcStore(redis, **kw))
    yield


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
    good = ch.webrtc.sign_ticket("lobby", sub="ann", publish=True)
    other_room = ch.webrtc.sign_ticket("kitchen", sub="ann", publish=True)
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


def test_another_site_needs_an_allowed_origin_also_in_development(route):
    for allowed, status in (((), {403}), (("https://evil.example",), {200, 202, 404})):
        app = FastAPI()
        ch = Channel.boot(app, config=ChannelConfig.development(
            "dev-secret-key-at-least-32-chars!!!", webrtc_require_ticket=True, allowed_origins=allowed,
            whip_enabled=True, sfu_provider="livekit", sfu_url="wss://sfu.example",
            sfu_api_key="key", sfu_api_secret="secret-secret-secret-secret-1234",
        ))
        client = TestClient(app, base_url="https://app.example.com")
        ticket = {"ticket": ch.webrtc.sign_ticket("lobby", sub="ann", publish=True)}
        assert route(client, "lobby", ticket, FOREIGN) in status
        # OBS, a native WHIP client or a server sends no Origin: the ticket is enough.
        assert route(client, "lobby", ticket, {}) in (200, 202, 404)
        assert route(client, "lobby", {}, {}) == 403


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
    ann, bob = (ch.webrtc.sign_ticket("lobby", sub=s, publish=True) for s in ("ann", "bob"))
    assert _post(client, "/whip/lobby", ann, SDP + "ann").status_code == 202
    played = _post(client, "/whep/lobby", bob)
    assert (played.status_code, played.text) == (201, SDP + "ann")
    client.post(f"{BASE}/rtc", params={"ticket": bob}, json={
        "op": "signal", "room": "lobby", "from": "member", "to": _publisher(client, bob),
        "kind": "answer", "payload": {"type": "answer", "sdp": SDP + "answer"},
    }).raise_for_status()
    answered = _post(client, "/whip/lobby", ann, SDP + "ann")
    assert (answered.status_code, answered.text) == (201, SDP + "answer")


def test_another_member_cannot_take_or_read_the_publishers_session():
    ch, client = _boot()
    ann, bob = (ch.webrtc.sign_ticket("lobby", sub=s, publish=True) for s in ("ann", "bob"))
    renewed = ch.webrtc.sign_ticket("lobby", sub="ann", publish=True)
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


def test_two_guests_of_the_same_second_hold_two_tickets(monkeypatch):
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    ch, client = _boot()
    ann, eve = (ch.webrtc.sign_ticket("lobby", publish=True) for _ in range(2))
    assert _post(client, "/whip/lobby", ann, SDP).status_code == 202
    assert _post(client, "/whip/lobby", eve, SDP).status_code == 409
    ch.revoke_ticket(eve)
    assert _post(client, "/whip/lobby", ann, SDP).status_code == 202


@pytest.mark.parametrize("route", ROUTES)
def test_a_ticket_without_its_random_part_is_refused(route):
    ch, client = _boot()
    signer = URLSafeTimedSerializer(ch.config.secret, salt=webrtc.RTC_TICKET_SALT)
    claims = {"room": "lobby", "sub": "", "publish": True, "v": 1}
    assert ROUTES[route](client, "lobby", {"ticket": signer.dumps(claims)}, {}) == 403
    assert ROUTES[route](client, "lobby", {"ticket": signer.dumps({**claims, "jti": "x"})}, {}) != 403


@pytest.mark.parametrize("path", ["/whip/lobby", "/whep/lobby"])
def test_a_full_room_is_a_clean_refusal(path):
    ch, client = _boot(webrtc_max_peers=1)
    ticket = ch.webrtc.sign_ticket("lobby", sub="ann", publish=True)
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
    cook = client.get(f"{BASE}/rtc", params=lobby).json()["peer"]
    with client.websocket_connect(f"{WS}{BASE}/rtc/ws?{query}") as ws:
        guest = ws.receive_json()["peer"]
        ws.send_json({"op": "signal", "room": "kitchen", "from": "boss", "to": cook,
                      "kind": "offer", "payload": {"type": "offer", "sdp": SDP}})
        while ws.receive_json()["type"] != "ack":
            pass
        seen = client.get(f"{BASE}/rtc", params=kitchen).json()
        assert seen["signals"] == [] and [p["id"] for p in seen["peers"]] == [seen["peer"]]
        (signal,) = client.get(f"{BASE}/rtc", params=lobby).json()["signals"]
        assert signal["from"] == guest


@pytest.mark.parametrize("path", ["/rtc/metrics", "/metrics", "/health", "/ready", "/version"])
def test_status_routes_do_not_name_rooms(path):
    ch, client = _boot(trace_token="t")
    params = {"room": "secret-board-meeting", "peer": "member",
              "ticket": ch.webrtc.sign_ticket("secret-board-meeting")}
    assert client.get(f"{BASE}/rtc", params=params).status_code == 200
    r = client.get(BASE + path, headers={"Authorization": "Bearer t"})
    assert r.status_code == 200 and "secret-board" not in r.text
    if path == "/rtc/metrics":
        assert set(r.json()["gauges"]) <= {"room_peers_max"}


# --- one name, one room ---


@pytest.mark.parametrize("name", ["org1:23", "a/b", "two words", "x" * 65, ".hidden", "a..b"])
def test_a_ticket_is_not_signed_for_a_name_that_would_be_cleaned(name):
    ch, _ = _boot()
    with pytest.raises(ValueError, match="room and peer ids"):
        ch.webrtc.sign_ticket(name, sub="ann")
    with pytest.raises(ValueError, match="room and peer ids"):
        ch.webrtc.body_attrs(room=name)


def test_every_route_refuses_a_respelled_room(route):
    ch, client = _boot()
    ticket = {"ticket": ch.webrtc.sign_ticket("team42", sub="eve")}
    for room in ("team:42", "te%61m42:", "team42."):
        assert route(client, room, ticket, OWN) in (400, 403)


def test_a_room_ticket_does_not_reach_another_room_through_a_peer_name():
    ch, client = _boot(webrtc_require_ticket=False)
    for body in ({"from": "42:bob", "to": "ann"}, {"from": "eve", "to": "42:bob"}):
        r = client.post(f"{BASE}/rtc", json={"op": "signal", "room": "team", "kind": "offer",
                                             "payload": {"type": "offer", "sdp": SDP}, **body})
        assert r.status_code == 400
    assert client.get(f"{BASE}/rtc", params={"room": "team", "peer": "42:bob"}).status_code == 400


# --- a ticket speaks for one owner (#114) ---


def _join(client, ticket, peer="tab", room="lobby"):
    r = client.get(f"{BASE}/rtc", params={"room": room, "peer": peer, "ticket": ticket})
    assert r.status_code == 200, r.text
    return r.json()


def _signal(client, ticket, sender, to, kind="offer"):
    return client.post(f"{BASE}/rtc", params={"ticket": ticket}, json={
        "op": "signal", "room": "lobby", "from": sender, "to": to, "kind": kind,
        "payload": {"type": kind, "sdp": SDP},
    })


def test_a_member_cannot_read_send_or_leave_as_another():
    ch, client = _boot()
    ann, bob, eve = (ch.webrtc.sign_ticket("lobby", sub=s) for s in ("ann", "bob", "eve"))
    ann_id, bob_id = _join(client, ann)["peer"], _join(client, bob)["peer"]
    assert _signal(client, bob, bob_id, ann_id).status_code == 200

    stolen = _join(client, eve, peer=ann_id)
    assert stolen["peer"] != ann_id and stolen["signals"] == []
    query = f"room=lobby&peer={ann_id}&ticket={eve}"
    with client.websocket_connect(f"{WS}{BASE}/rtc/ws?{query}") as ws:
        hello = ws.receive_json()
        assert hello["peer"] != ann_id and hello["signals"] == []
    client.post(f"{BASE}/rtc", params={"ticket": eve},
                json={"op": "leave", "room": "lobby", "peer": ann_id}).raise_for_status()
    assert _signal(client, eve, bob_id, ann_id).status_code == 200

    seen = _join(client, bob)
    assert ann_id in [p["id"] for p in seen["peers"]]  # eve's leave did not remove ann
    senders = [s["from"] for s in _join(client, ann, peer=ann_id)["signals"]]
    assert len(senders) == 2 and senders[0] == bob_id != senders[1]


def test_tabs_of_one_user_are_separate_peers_and_a_renewed_ticket_keeps_them():
    ch, client = _boot()
    ticket, renewed = (ch.webrtc.sign_ticket("lobby", sub="ann") for _ in range(2))
    one, two = _join(client, ticket, "tab1")["peer"], _join(client, ticket, "tab2")["peer"]
    assert one != two
    assert _signal(client, ticket, one, two).status_code == 200
    again = _join(client, renewed, "tab2")
    assert again["peer"] == two and [s["from"] for s in again["signals"]] == [one]
    assert _join(client, renewed, two)["peer"] == two  # the full id stays as it is


def test_ids_cannot_be_linked_across_rooms_or_tickets_without_a_subject():
    ch, client = _boot()
    lobby, kitchen = (ch.webrtc.sign_ticket(r, sub="ann") for r in ("lobby", "kitchen"))
    assert _join(client, lobby)["peer"] != _join(client, kitchen, room="kitchen")["peer"]
    first, second = (ch.webrtc.sign_ticket("lobby") for _ in range(2))
    assert _join(client, first)["peer"] != _join(client, second)["peer"]


def test_without_tickets_the_client_still_picks_its_id():
    ch, client = _boot(webrtc_require_ticket=False)
    assert _join(client, "")["peer"] == "tab"
    # Nobody checked this ticket, so it names nobody.
    assert _join(client, ch.webrtc.sign_ticket("lobby", sub="ann"))["peer"] == "tab"


def test_an_id_with_no_space_for_the_owner_is_refused():
    ch, client = _boot()
    params = {"room": "lobby", "ticket": ch.webrtc.sign_ticket("lobby", sub="ann")}
    codes = [
        client.get(f"{BASE}/rtc", params={**params, "peer": "x" * n}).status_code for n in (39, 40)
    ]
    assert codes == [200, 400]


def test_a_subject_is_never_cut():
    ch, _ = _boot()
    assert ch.webrtc.sign_ticket("lobby", sub="x" * 128)
    for person in ("x" * 128 + "ann", "x" * 128 + "bob"):  # one owner, if cut
        with pytest.raises(ValueError, match="sub"):
            ch.webrtc.sign_ticket("lobby", sub=person)
        with pytest.raises(ValueError, match="128"):
            issue_mesh_membership(ch, "lobby", sub=person)


def test_only_a_publish_ticket_may_publish():
    ch, client = _boot()
    member = ch.webrtc.sign_ticket("lobby", sub="ann")
    refused = _post(client, "/whip/lobby", member, SDP)
    assert refused.status_code == 403 and "publish=True" in refused.json()["error"]
    host = ch.webrtc.sign_ticket("lobby", sub="ann", publish=True)
    assert _post(client, "/whip/lobby", host, SDP).status_code == 202
    assert _post(client, "/whep/lobby", member).status_code == 201


# --- limits ---


def test_two_channels_keep_their_own_room_limits():
    (strict, a), (_, b) = _boot(**LIMIT), _boot()
    ticket = {"ticket": strict.webrtc.sign_ticket("lobby")}  # both Channels share the secret
    codes = []
    for i in range(4):
        codes.append(_names(a, ticket)["/rtc"](i).status_code)
        assert _names(b, ticket)["/rtc"](i).status_code == 200
    assert codes == [200, 200, 200, 429]


def test_sockets_of_one_ticket_share_one_message_limit():
    ch, client = _boot(ws_messages_per_minute=3)
    ch.registry.ws_limiter._msgs.rate_per_sec = 1e-9  # no refill while the test runs
    ann, bob = (ch.webrtc.sign_ticket("lobby", sub=s) for s in ("ann", "bob"))

    def answers(ticket, peer, n):
        url = f"{WS}{BASE}/rtc/ws?room=lobby&peer={peer}&ticket={ticket}"
        with client.websocket_connect(url) as ws:
            assert ws.receive_json()["type"] == "hello"
            for _ in range(n):
                ws.send_json({"op": "ping"})
            return [ws.receive_json()["type"] for _ in range(n)]

    assert answers(ann, "tab1", 2) == ["pong", "pong"]
    assert answers(ann, "tab2", 2) == ["pong", "error"]
    assert answers(bob, "tab1", 1) == ["pong"]


def test_a_dead_message_limiter_closes_the_room_socket():
    ch, client = _boot()

    def down(key):
        raise ConnectionError("redis://:hunter2@cache")

    ch.registry.ws_limiter.allow_message = down
    url = f"{WS}{BASE}/rtc/ws?room=lobby&peer=tab&ticket={ch.webrtc.sign_ticket('lobby')}"
    with client.websocket_connect(url) as ws:
        assert ws.receive_json()["type"] == "hello"
        ws.send_json({"op": "ping"})
        with pytest.raises(WebSocketDisconnect) as info:
            ws.receive_json()
    assert info.value.code == 1013 and "hunter2" not in info.value.reason


def test_workers_share_the_room_limit_and_a_dead_redis_refuses(monkeypatch):
    redis = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr("ux_channel.redis_extra._client", lambda url: redis)
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)  # no refill
    cfg = ChannelConfig.development(
        secret="dev-secret-key-32chars-minimum!!!!", webrtc_rate_per_minute=1, webrtc_rate_burst=2
    )
    one, two = (
        Channel.boot(FastAPI(), config=cfg, redis_url="redis://cache").registry.rtc_limiter
        for _ in range(2)
    )
    allowed = [webrtc.allow_rtc_traffic(w, client_key="ip")[0] for w in (one, two, one)]
    assert allowed == [True, True, False]
    monkeypatch.setattr(redis, "eval", None)
    assert webrtc.allow_rtc_traffic(one, client_key="other") == (False, "rate limiter unavailable")


# --- the publisher slot ---


def test_a_refused_publisher_never_removes_the_real_one(monkeypatch):
    ch, client = _boot()
    ann, bob = (ch.webrtc.sign_ticket("lobby", sub=s, publish=True) for s in ("ann", "bob"))
    assert _post(client, "/whip/lobby", ann, SDP + "ann").status_code == 202
    store = ch.webrtc.store()
    during = []

    def keep_alive(real):
        def call(*args, **kw):
            if not during:  # another worker serves ann while bob is being refused
                during.append(None)
                during[0] = _post(client, "/whip/lobby", ann, SDP + "ann2").status_code
            return real(*args, **kw)

        return call

    for method in ("leave", "claim_publisher"):
        monkeypatch.setattr(store, method, keep_alive(getattr(store, method, None)), raising=False)
    assert _post(client, "/whip/lobby", bob, SDP + "bob").status_code == 409
    assert during == [202]
    assert _post(client, "/whip/lobby", bob, SDP + "bob").status_code == 409
    assert _post(client, "/whep/lobby", bob).text == SDP + "ann2"


def test_two_publishers_at_once_leave_one(monkeypatch):
    ch, client = _boot()
    ann, bob = (ch.webrtc.sign_ticket("lobby", sub=s, publish=True) for s in ("ann", "bob"))
    store, codes = ch.webrtc.store(), []
    real = store.poll

    def poll(*args, **kw):
        if not codes:  # bob asks after ann was let in and before her offer is stored
            codes.append(None)
            codes[0] = _post(client, "/whip/lobby", bob, SDP + "bob").status_code
        return real(*args, **kw)

    monkeypatch.setattr(store, "poll", poll)
    codes.append(_post(client, "/whip/lobby", ann, SDP + "ann").status_code)
    assert codes == [409, 202]


def test_revoking_the_publishers_ticket_ends_the_session():
    ch, client = _boot()
    ann, bob = (ch.webrtc.sign_ticket("lobby", sub=s, publish=True) for s in ("ann", "bob"))
    assert _post(client, "/whip/lobby", ann, SDP + "ann").status_code == 202
    ch.revoke_ticket(ann)
    assert _post(client, "/whep/lobby", bob).status_code == 404
    assert _post(client, "/whip/lobby", bob, SDP + "bob").status_code == 202
    assert _post(client, "/whep/lobby", bob).text == SDP + "bob"


def test_a_full_room_does_not_hold_the_slot():
    ch, client = _boot(webrtc_max_peers=1)
    ann, bob = (ch.webrtc.sign_ticket("lobby", sub=s, publish=True) for s in ("ann", "bob"))
    member = {"room": "lobby", "peer": "member", "ticket": ann}
    assert client.get(f"{BASE}/rtc", params=member).status_code == 200
    assert _post(client, "/whip/lobby", ann, SDP).status_code == 409
    client.post(f"{BASE}/rtc", params={"ticket": ann},
                json={"op": "leave", "room": "lobby", "peer": "member"}).raise_for_status()
    assert _post(client, "/whip/lobby", bob, SDP).status_code == 202


def test_whip_location_is_a_valid_header():
    ch, client = _boot()
    ticket = ch.webrtc.sign_ticket("caf\u00e9", sub="ann", publish=True)
    r = _post(client, "/whip/caf%C3%A9", ticket, SDP)
    assert (r.status_code, r.headers["location"]) == (202, f"{BASE}/whip/caf%C3%A9")


# --- bodies ---

POSTS = ["/rtc", "/sfu/token", "/whip/lobby", "/whep/lobby"]


def _upload(app, path, ticket=""):
    """(status, bytes read) for a 20 MiB body sent without a Content-Length."""
    read, status = 0, []

    async def receive():
        nonlocal read
        read += 65536
        return {"type": "http.request", "body": b"x" * 65536, "more_body": read < 20 << 20}

    async def send(message):
        if message["type"] == "http.response.start":
            status.append(message["status"])

    # /rtc and /sfu/token leave a bearer token for later: it may be the app's own login.
    in_body = path in ("/rtc", "/sfu/token")
    ticket_header = (b"x-channel-rtc-ticket", ticket.encode()) if in_body else (
        b"authorization", f"Bearer {ticket}".encode())
    headers = [(b"host", b"app.example.com"), ticket_header]
    asyncio.run(app({
        "type": "http", "http_version": "1.1", "method": "POST", "scheme": "https",
        "path": BASE + path, "raw_path": b"", "query_string": b"", "root_path": "",
        "headers": headers if ticket else headers[:1],
        "client": ("192.0.2.1", 1), "server": ("app.example.com", 443),
    }, receive, send))
    return status[0], read


@pytest.mark.parametrize("path", POSTS)
def test_a_bad_ticket_is_refused_before_the_body_is_read(path):
    _, client = _boot()
    assert _upload(client.app, path, "nonsense") == (403, 0)


@pytest.mark.parametrize("path", POSTS)
def test_a_body_is_read_up_to_the_request_limit(path):
    ch, client = _boot()
    limit = ch.config.max_request_bytes + 65536
    for ticket in (ch.webrtc.sign_ticket("lobby", sub="ann", publish=True), ""):
        status, read = _upload(client.app, path, ticket)
        assert status in ((413,) if ticket or path in ("/rtc", "/sfu/token") else (403,))
        assert read <= limit


@pytest.mark.parametrize("path", ["/rtc", "/sfu/token"])
def test_a_ticket_in_the_body_works_next_to_the_apps_own_bearer_token(path):
    ch, client = _boot()
    login = {"authorization": "Bearer the-apps-login-token"}
    body = {"op": "leave", "room": "lobby", "peer": "member", "identity": "ann"}

    def post(ticket):
        return client.post(BASE + path, headers=login, json={**body, "ticket": ticket}).status_code

    ok, revoked = (ch.webrtc.sign_ticket("lobby") for _ in range(2))
    assert post(ok) == 200
    ch.revoke_ticket(revoked)
    for bad in (revoked, ch.webrtc.sign_ticket("kitchen"), "nonsense", ""):
        assert post(bad) == 403


@pytest.mark.parametrize("name", ["\u0906\u0930\u0924\u0940", "cafe\u0301", "a..b", "team:42"])
def test_the_refusal_of_a_name_says_what_to_use_instead(name):
    ch, _ = _boot()
    with pytest.raises(ValueError, match="combining marks.*use an id, not a display name"):
        ch.webrtc.sign_ticket(name)


@pytest.mark.parametrize("path", ["/rtc", "/sfu/token"])
def test_a_ticket_that_is_not_text_is_an_ordinary_refusal(path):
    _, client = _boot()
    body = b'{"op":"leave","room":"lobby","peer":"p","identity":"p","ticket":"\\ud800"}'
    r = client.post(BASE + path, content=body, headers={"content-type": "application/json"})
    assert r.status_code in (400, 403)


# --- SFU ---


def _sfu(client, ticket, **body):
    return client.post(f"{BASE}/sfu/token", json={"room": "lobby", "identity": "ann", **body},
                       headers={"authorization": f"Bearer {ticket}"})


def _sfu_claims(r):
    assert r.status_code == 200, r.text
    payload = r.json()["token"].split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    assert r.json()["identity"] == claims["sub"]
    assert r.json()["canPublish"] is claims["video"]["canPublish"]
    return claims


def test_an_sfu_token_names_the_owner_of_the_ticket():
    ch, client = _boot()
    ask = {"identity": "ann", "name": "Ann"}
    bob = _sfu_claims(_sfu(client, ch.webrtc.sign_ticket("lobby", sub="bob"), **ask))
    assert (bob["sub"], bob["name"]) == ("bob", "bob")
    one, two = ch.webrtc.sign_ticket("lobby"), ch.webrtc.sign_ticket("lobby")
    guests = [_sfu_claims(_sfu(client, t, **ask)) for t in (one, one, two)]
    assert all(re.fullmatch(r"guest\.[0-9a-f]{24}", g["sub"]) and g["name"] == g["sub"] for g in guests)
    assert guests[0]["sub"] == guests[1]["sub"] != guests[2]["sub"]


@pytest.mark.parametrize("sign", [lambda ch, sub: ch.webrtc.sign_ticket("lobby", sub=sub),
                                  lambda ch, sub: ch.media.plugin("lobby", sub=sub)])
def test_nobody_can_take_the_name_of_a_guest(sign):
    ch, client = _boot()
    guest = _sfu_claims(_sfu(client, ch.webrtc.sign_ticket("lobby")))["sub"]
    with pytest.raises(ValueError, match="starts with 'guest.'"):
        sign(ch, guest)
    assert sign(ch, "guest-7")


@pytest.mark.parametrize("publish", [False, True])
def test_an_sfu_token_grants_what_the_ticket_allows(publish):
    ch, client = _boot()
    ticket = ch.webrtc.sign_ticket("lobby", sub="ann", publish=publish)
    ask = {"can_publish": True, "canPublishData": True, "canUpdateOwnMetadata": True,
           "roomAdmin": True, "hidden": True, "recorder": True}
    grants = {"roomJoin": True, "room": "lobby", "canPublish": publish,
              "canPublishData": publish, "canSubscribe": True}
    assert _sfu_claims(_sfu(client, ticket, **ask, video=ask))["video"] == grants
    less = _sfu_claims(_sfu(client, ticket, can_publish=False, can_subscribe=False))["video"]
    assert less == {**grants, "canPublish": False, "canPublishData": False, "canSubscribe": False}


def test_an_sfu_token_is_for_the_room_of_the_ticket():
    ch, client = _boot(sfu_room_prefix="app-")
    ticket = ch.webrtc.sign_ticket("lobby", sub="ann")
    assert _sfu(client, ticket, room="kitchen").status_code == 403
    assert _sfu_claims(_sfu(client, ticket))["video"]["room"] == "app-lobby"


@pytest.mark.parametrize("tickets", [
    {"webrtc_require_ticket": False}, {"webrtc_require_ticket": False, "sfu_require_ticket": True},
])
def test_an_sfu_token_without_a_required_ticket_is_for_a_listening_guest(tickets):
    ch, client = _boot(**tickets)
    ask = {"room": "lobby", "identity": "ann", "can_publish": True}
    r = client.post(f"{BASE}/sfu/token", json=ask)
    if "sfu_require_ticket" in tickets:
        assert r.status_code == 403
    else:
        first, second = _sfu_claims(r), _sfu_claims(client.post(f"{BASE}/sfu/token", json=ask))
        assert first["sub"].startswith("guest.") and first["sub"] != second["sub"]
        assert first["video"]["canPublish"] is False
    # A ticket that is sent counts, also where none is required.
    ann = _sfu_claims(_sfu(client, ch.webrtc.sign_ticket("lobby", sub="ann", publish=True)))
    assert (ann["sub"], ann["video"]["canPublish"]) == ("ann", True)
    assert _sfu(client, "nonsense").status_code == 403


def test_turn_credentials_name_the_owner_of_the_ticket_and_the_server_sets_their_life(monkeypatch):
    monkeypatch.setenv("UX_CHANNEL_TURN_URLS", "turn:t.example:3478")
    monkeypatch.setenv("UX_CHANNEL_TURN_SECRET", "sec")
    monkeypatch.delenv("UX_CHANNEL_TURN_TTL", raising=False)

    def ask(client, **ticket):
        r = client.get(f"{BASE}/rtc/ice",
                       params={"room": "lobby", "sub": "ann", "ttl": 86400, **ticket})
        expires, user = r.json()["iceServers"][-1]["username"].split(":")
        assert int(expires) <= time.time() + 300
        return user

    ch, client = _boot()
    guest = ch.webrtc.sign_ticket("lobby")
    bob = ask(client, ticket=ch.webrtc.sign_ticket("lobby", sub="bob"))
    assert re.fullmatch(r"bob-[0-9a-f]{16}", bob)
    assert ask(client, ticket=guest) == ask(client, ticket=guest)
    assert ask(client, ticket=guest).startswith("guest.")
    _, unchecked = _boot(webrtc_require_ticket=False)
    assert ask(unchecked).startswith("guest.") and ask(unchecked, ticket=guest) != ask(client, ticket=guest)


@pytest.mark.parametrize("ttl_s, want", [(None, 300), (10**9, 300), (60, 60), (-5, 1)])
def test_an_sfu_token_ends_with_its_room_ticket(ttl_s, want):
    ch, client = _boot()
    claims = _sfu_claims(_sfu(client, ch.webrtc.sign_ticket("lobby", sub="ann"), ttl_s=ttl_s))
    assert claims["exp"] - claims["nbf"] == want


def test_an_sfu_ttl_that_is_not_a_number_is_refused():
    ch, client = _boot()
    assert _sfu(client, ch.webrtc.sign_ticket("lobby", sub="ann"), ttl_s="soon").status_code == 400


@pytest.mark.parametrize("header, ip", [
    ("[2001:db8::1]:5555", "2001:db8::/64"),
    ("[2001:db8::1]", "2001:db8::/64"),
    ("2001:db8::1", "2001:db8::/64"),
    ("192.0.2.7:5555, 10.0.0.1", "192.0.2.7"),
])
def test_a_forwarded_port_is_not_part_of_the_address(header, ip):
    scope = {"headers": [(b"x-forwarded-for", header.encode())], "client": ("10.0.0.1", 1)}
    assert client_ip_from_scope(scope, trusted_proxy=True) == ip
