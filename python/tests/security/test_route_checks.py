"""No route under the Channel's path without its checks (#400)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.testclient import TestClient
from starlette.websockets import WebSocket, WebSocketDisconnect

from ux_channel import Channel, ChannelConfig, Principal
from ux_channel.asgi import add_route, add_socket, mount_enhance_routes, routes as seam

SECRET = "route-checks-secret-key-32-bytes!!!"
BASE = "/ux-channel"
JSON = {"x-channel": "1", "content-type": "application/json"}

# Routes that do not come from add_route, and what checks them. Do not add one here: use add_route or add_socket.
OPEN = "says nothing about a visitor"
ROOM = "authorize_rtc: a room ticket, or the Origin if none is required, and a limit; see test_room_gate.py"
TRACE = "trace_authorized: the trace token, or none configured, a config that says development and the Origin"
AGENT = "resolve_mcp_auth: the agent token or a session ticket"
PUSH = "a push ticket or token, a public topic, or push_require_auth is off"
OTHERS = {
    "POST /action": "preflight_action",
    "POST /batch": "preflight_action",
    "POST /upload": "preflight_action; see test_uploads.py",
    "GET /health": OPEN, "GET /ready": f"{OPEN}; the version and what is on: {TRACE}", "GET /static": OPEN,
    "GET /version": TRACE, "GET /metrics": TRACE, "GET /rtc/metrics": TRACE, "GET /docs/howto": OPEN,
    "GET /catalog": "nothing: only there in development or with health_list_actions",
    "GET /push/{topic}": f"{PUSH}; see test_push_security.py",
    "WS /ws": f"{PUSH}; the Origin and a limit; see test_websocket_security.py",
    "GET /rtc": ROOM, "GET /rtc/ice": ROOM,
    "GET /dx": f"{TRACE}; in production only with inspect_enabled",
    "GET /trace": TRACE, "DELETE /trace": TRACE, "GET /trace/conversations": TRACE, "POST /trace/client": TRACE,
    "GET /mcp/tools": AGENT, "POST /mcp/tools/call": AGENT, "POST /mcp/rpc": AGENT,
    "GET /mcp/resources": AGENT, "GET /mcp/resources/read": AGENT, "GET /mcp/resources/subscribe": AGENT,
    "POST /mcp/session": "the agent token", "POST /mcp/session/revoke": AGENT,
}
STARLETTE = {"POST /action", "POST /upload", "GET /health", "GET /ready", "GET /version", "GET /static"}
HOSTS = {"fastapi": FastAPI, "starlette": Starlette}


def boot(host, **fields):
    app = HOSTS[host]()
    return app, Channel.boot(app, host=host, config=ChannelConfig.development(SECRET, **fields))


def everything(host):
    """The host with every option that adds a route."""
    more = {} if host == "starlette" else dict(
        mount_agent_mcp=True, agent_token="tok", agent_principal=Principal(id="bot"), whip_enabled=True,
        trace_enabled=True, trace_http=True,
    )
    app, ch = boot(host, **more)
    mount_enhance_routes(app, ch.registry)
    return app


def routes(router):
    """``{"POST /action": its endpoint}`` of the Channel's path."""
    found = {}
    for route in router.routes:
        if hasattr(route, "original_router"):  # how a newer FastAPI keeps an included router
            found |= routes(route.original_router)
        elif route.path.startswith(BASE):
            other = "GET" if route.path == f"{BASE}/static" else "WS"
            for method in set(getattr(route, "methods", None) or [other]) - {"HEAD"}:
                found[f"{method} {route.path.removeprefix(BASE)}"] = getattr(route, "endpoint", None)
    return found


@pytest.mark.parametrize("host", HOSTS)
def test_every_route_comes_from_add_route_or_is_listed(host):
    found = routes(everything(host))
    checked = {name: endpoint.without for name, endpoint in found.items() if hasattr(endpoint, "without")}
    # What each one turned off. More here needs a reason that a reviewer can read.
    room = {"POST /rtc": {"header", "limit"}, "POST /sfu/token": {"header", "limit"}, "WS /rtc/ws": {"limit"}}
    room |= {f"POST /{name}/{{room}}": {"header", "limit", "json"} for name in ("whip", "whep")}
    assert {name: set(without) for name, without in checked.items()} == {
        "POST /hello": {"access"}, **(room if host == "fastapi" else {}),
    }
    assert found.keys() - checked.keys() == (OTHERS.keys() if host == "fastapi" else STARLETTE)


async def answer(request, body, address):
    said = body.decode() if isinstance(body, bytes) else body
    return JSONResponse({"body": said, "again": (await request.body()).decode(), "address": address})


async def named(request):
    if request.headers.get("x-name") != "ann":
        return JSONResponse({"error": "who?"}, status_code=401)


ALL = {"per_minute": 100, "access": named}
ANN = {**JSON, "x-name": "ann"}
FOREIGN = {"origin": "https://evil.example"}


@pytest.fixture(params=HOSTS)
def site(request):
    def build(settings, **fields):
        app, ch = boot(request.param, **{"address_limit_per_minute": 1000, **fields})
        add_route(app, ch.registry, "/x", answer, **settings)
        return TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.1", 1))

    return build


@pytest.mark.parametrize("headers, body, status", [
    (ANN, b'{"a": 1}', 200),
    (ANN, b"", 200),
    ({**ANN, **FOREIGN}, b"{}", 403),
    ({**ANN, "origin": "null"}, b"{}", 403),
    ({**ANN, "x-channel": "0"}, b"{}", 403),
    ({**JSON, "x-name": "bob"}, b"{}", 401),
    ({**ANN, "content-type": "image/png"}, b"{}", 400),
    ({**ANN, "content-type": "application/x-www-form-urlencoded"}, b"a=1", 400),
    (ANN, b"[1]", 400),
    (ANN, b"{", 400),
    (ANN, b'{"a": "' + b"a" * 3000 + b'"}', 413),
])
def test_each_check_refuses(site, headers, body, status):
    http = site(ALL, max_request_bytes=2000, require_channel_header=False)
    got = http.post(f"{BASE}/x", content=body, headers=headers)
    assert got.status_code == status, got.text
    if status == 200:
        assert got.json() == {"body": {"a": 1} if body else {}, "again": body.decode(), "address": "192.0.2.1"}


@pytest.mark.parametrize("off, headers, body, status", [
    ("header", {**ANN, "x-channel": "0"}, b"{}", 200),
    ("access", JSON, b"{}", 200),
    ("json", {**ANN, "content-type": "application/sdp"}, b"v=0", 200),
    *((off, {**ANN, **FOREIGN}, b"{}", 403) for off in ("header", "limit", "access", "json")),
    *((off, ANN, b"a" * 3000, 413) for off in ("header", "limit", "access", "json")),
])
def test_only_the_named_check_is_off(site, off, headers, body, status):
    given = {k: v for k, v in ALL.items() if (off, k) not in (("limit", "per_minute"), ("access", "access"))}
    http = site({**given, "without": {off: "a test"}}, max_request_bytes=2000)
    assert http.post(f"{BASE}/x", content=body, headers=headers).status_code == status


def test_the_limit_counts_an_address_and_comes_before_access(site):
    http = site({**ALL, "per_minute": 2})
    got = [http.post(f"{BASE}/x", headers=JSON) for _ in range(3)]
    assert [r.status_code for r in got] == [401, 401, 429] and "retry-after" in got[2].headers
    http = site({**ALL, "per_minute": 2}, address_limit_per_minute=0)  # the app's own word
    assert [http.post(f"{BASE}/x", headers=ANN).status_code for _ in range(3)] == [200] * 3


def test_without_a_config_the_limit_holds():
    app = Starlette()
    add_route(app, SimpleNamespace(config=None), "/x", answer, per_minute=2, access=named)
    http = TestClient(app, base_url="http://127.0.0.1")
    assert [http.post(f"{BASE}/x", headers=ANN).status_code for _ in range(3)] == [200, 200, 429]


def test_a_get_needs_no_header_but_the_rest(site):
    http = site({**ALL, "method": "GET"})
    assert http.get(f"{BASE}/x", headers={"x-name": "ann"}).status_code == 200
    assert http.get(f"{BASE}/x").status_code == 401
    assert http.get(f"{BASE}/x", headers={"x-name": "ann", **FOREIGN}).status_code == 403


def test_a_route_can_only_lower_the_body_limit(site):
    big = b'{"a": "' + b"a" * 3000 + b'"}'
    for max_bytes, most in ((100, 5000), (5000, 2000)):
        http = site({**ALL, "max_bytes": max_bytes}, max_request_bytes=most)
        assert http.post(f"{BASE}/x", content=big, headers=ANN).status_code == 413


def test_access_cannot_read_the_body(site):
    async def reads(request):
        await request.body()

    with pytest.raises(RuntimeError):
        site({**ALL, "access": reads}).post(f"{BASE}/x", content=b"{}", headers=ANN)


@pytest.mark.parametrize("settings", [
    {},
    {"per_minute": 1},
    {"access": named},
    {**ALL, "per_minute": 0},
    {**ALL, "without": {"limit": "no"}},
    {**ALL, "without": {"access": "no"}},
    {**ALL, "without": {"header": ""}},
    {**ALL, "without": {"origin": "no"}},
    {**ALL, "without": {"size": "no"}},
    {**ALL, "path": "/elsewhere"},
])
def test_a_forgotten_check_stops_the_mount(site, settings):
    with pytest.raises(ValueError):
        site(settings)


@pytest.mark.parametrize("host", HOSTS)
def test_hello_works_on_both_hosts(host):
    http = TestClient(everything(host), base_url="http://127.0.0.1")
    assert http.post(f"{BASE}/hello", json={"surfaces": ["dom.toast"]}, headers=JSON).json()["session_id"]
    assert http.post(f"{BASE}/hello", json={}).status_code == 403


# --- sockets ---


async def echo(socket, address):
    async for message in socket:
        await socket.send({"got": message, "address": address, "query": socket.request.query_params.get("q")})


async def ticket_of(request):
    ticket = request.query_params.get("ticket", "")
    if not ticket:
        raise PermissionError("no ticket")
    return ticket


GUARDED = {"per_minute": 100, "access": ticket_of}


@pytest.fixture(params=HOSTS)
def sockets(request):
    def build(settings=GUARDED, handler=echo, **fields):
        app, ch = boot(request.param, **{"address_limit_per_minute": 1000, **fields})
        add_socket(app, ch.registry, "/s", handler, **settings)
        http = TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.1", 1))
        return ch, lambda query="ticket=t1&q=1", **headers: http.websocket_connect(
            f"ws://127.0.0.1{BASE}/s?{query}", headers=headers
        )

    return build


def closed(connect):
    """The code and reason with which a socket ends that gets no message."""
    with pytest.raises(WebSocketDisconnect) as info:
        with connect as ws:
            ws.receive_json()
    return info.value.code, info.value.reason


def test_a_socket_gets_the_messages_of_who_may_come_in(sockets):
    _, connect = sockets()
    with connect() as ws:
        ws.send_json({"a": 1})
        assert ws.receive_json() == {"got": {"a": 1}, "address": "192.0.2.1", "query": "1"}
    assert closed(connect("")) == (1008, "no ticket")
    assert closed(connect(**FOREIGN))[0] == 1008


@pytest.mark.parametrize("off", ["limit", "access"])
def test_no_socket_goes_without_the_origin(sockets, off):
    kept = {k: v for k, v in GUARDED.items() if (off, k) not in (("limit", "per_minute"), ("access", "access"))}
    _, connect = sockets({**kept, "without": {off: "a test"}})
    assert closed(connect(**FOREIGN))[0] == 1008
    with connect() as ws:
        ws.send_json({})
        assert ws.receive_json()["got"] == {}


def test_new_sockets_of_one_address_are_limited_before_access(sockets):
    _, connect = sockets({**GUARDED, "per_minute": 2})
    assert [closed(connect(""))[1] for _ in range(3)] == ["no ticket", "no ticket", "Too many requests"]


def test_a_bad_message_gets_an_answer_and_does_not_reach_the_handler(sockets):
    _, connect = sockets(ws_max_message_bytes=100)
    with connect() as ws:
        for bad in ("{", "[1]", '{"a": "' + "a" * 200 + '"}'):
            ws.send_text(bad)
            assert ws.receive_json() == {"type": "error", "error": "invalid json"}
        ws.send_json({"a": 1})
        assert ws.receive_json()["got"] == {"a": 1}


def test_messages_are_counted_per_ticket(sockets):
    ch, connect = sockets(ws_messages_per_minute=2)
    if ch.registry.ws_limiter is None:  # a Starlette mount has none until the first socket
        with connect("ticket=first"):
            pass
    ch.registry.ws_limiter._msgs.rate_per_sec = 1e-9  # no refill while the test runs

    def answers(ticket):
        with connect(f"ticket={ticket}") as ws:
            ws.send_json({})
            return "got" in ws.receive_json()

    assert [answers(t) for t in ("a", "a", "a", "b")] == [True, True, False, True]


def test_a_dead_limiter_closes_the_socket_and_keeps_its_text(sockets):
    ch, connect = sockets()

    def down(key):
        raise ConnectionError("redis://:hunter2@cache")

    with connect() as ws:
        ch.registry.ws_limiter.allow_message = down
        ws.send_json({})
        with pytest.raises(WebSocketDisconnect) as info:
            ws.receive_json()
    assert (info.value.code, info.value.reason) == (1013, "rate limiter unavailable")


def test_a_revoke_ends_the_socket_and_its_handler_cleans_up(sockets):
    ended = []

    async def waits(socket, address):
        try:
            async for _ in socket:
                pass
        finally:
            ended.append(address)

    ch, connect = sockets(handler=waits)
    with connect() as ws:
        ch.revoke_ticket("t1")
        with pytest.raises(WebSocketDisconnect) as info:
            ws.receive_json()
    assert (info.value.code, info.value.reason) == (1008, "ticket revoked")
    assert ended == ["192.0.2.1"]


def test_a_closed_socket_leaves_no_callback(sockets):
    ch, connect = sockets()
    with connect():
        assert ch.registry.revocations._hooks
    assert not ch.registry.revocations._hooks


def test_a_revoked_handler_only_cleans_up_while_the_socket_closes(sockets, monkeypatch):
    steps, during_close, cleaned, close = [], [], [], WebSocket.close

    async def works(socket, address):
        try:
            while True:
                steps.append(1)
                await asyncio.sleep(0)
        finally:
            for _ in range(50):  # longer than the close
                await asyncio.sleep(0)
            cleaned.append(1)

    async def slow(self, code=1000, reason=None):
        before = len(steps)
        for _ in range(20):
            await asyncio.sleep(0)
        during_close.append(len(steps) - before)
        await close(self, code, reason)

    monkeypatch.setattr(WebSocket, "close", slow)
    ch, connect = sockets(handler=works)
    with connect() as ws:
        ch.revoke_ticket("t1")
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    assert during_close[0] == 0
    assert cleaned == [1]


def test_a_quiet_socket_learns_of_a_revoke_in_another_worker(sockets, monkeypatch):
    monkeypatch.setattr(seam, "_QUIET_S", 0.01)
    ch, connect = sockets()
    with connect() as ws:
        ws.send_json({})
        ws.receive_json()
        ch.registry.revocations.is_revoked = lambda ticket: ticket == "t1"  # no callback here
        with pytest.raises(WebSocketDisconnect) as info:
            ws.receive_json()
    assert info.value.code == 1008


def leave_at_the_second_send(host, handler):
    app, ch = boot(host)
    sent = []

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        sent.append(message["type"])
        if len(sent) == 3:
            raise OSError("gone")  # what a server raises then

    add_socket(app, ch.registry, "/s", handler, **GUARDED)
    scope = {
        "type": "websocket", "path": f"{BASE}/s", "raw_path": b"", "root_path": "", "scheme": "ws", "headers": [],
        "query_string": b"ticket=t1", "client": ("192.0.2.1", 1), "server": ("127.0.0.1", 80), "subprotocols": [],
    }
    asyncio.run(app(scope, receive, send))
    return sent[:3]


@pytest.mark.parametrize("host", HOSTS)
def test_only_that_its_own_client_leaves_is_no_error(host):
    async def pushes(socket, address):
        while True:
            await socket.send({"n": 1})

    async def relays(socket, address):
        try:
            await pushes(socket, address)
        except WebSocketDisconnect:
            raise WebSocketDisconnect(1006, "another socket") from None

    assert leave_at_the_second_send(host, pushes) == ["websocket.accept", "websocket.send", "websocket.send"]
    with pytest.raises(WebSocketDisconnect, match="another socket"):
        leave_at_the_second_send(host, relays)


def test_what_the_handler_raises_reaches_the_server(sockets):
    async def breaks(socket, address):
        raise LookupError("a bug")

    _, connect = sockets(handler=breaks)
    with pytest.raises(LookupError, match="a bug"):
        with connect() as ws:
            ws.receive_json()


@pytest.mark.parametrize("given", [None, True])
def test_access_that_does_not_return_a_ticket_lets_nobody_in(sockets, given):
    async def access(request):
        return given

    _, connect = sockets({**GUARDED, "access": access})
    with pytest.raises(TypeError, match="returns a ticket"):
        with connect():
            pass


@pytest.mark.parametrize("settings", [
    {},
    {"per_minute": 1},
    {"access": ticket_of},
    {**GUARDED, "without": {"limit": "no"}},
    {"per_minute": 1, "without": {"access": ""}},
    {**GUARDED, "without": {"origin": "no"}},
    {**GUARDED, "without": {"header": "no"}},
    {**GUARDED, "path": "/elsewhere"},
])
def test_a_forgotten_check_stops_the_mount_of_a_socket(sockets, settings):
    with pytest.raises(ValueError):
        sockets(settings)


def test_the_room_counts_new_sockets_per_ticket_or_else_per_address():
    def opened(app, tickets):
        http = TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.1", 1))
        got = []
        for n, ticket in enumerate(tickets):
            try:
                url = f"ws://127.0.0.1{BASE}/rtc/ws?room=lobby&peer=p{n}&ticket={ticket}"
                with http.websocket_connect(url) as ws:
                    got.append(ws.receive_json()["type"])
            except WebSocketDisconnect as exc:
                got.append(exc.code)
        return got

    limit = {"webrtc_enabled": True, "webrtc_rate_per_minute": 1, "webrtc_rate_burst": 2}
    for required in (True, False):
        app, ch = boot("fastapi", webrtc_require_ticket=required, **limit)
        ch.registry.rtc_limiter.rate_per_sec = 1e-9  # no refill while the test runs
        if required:
            people = [ch.webrtc.sign_ticket("lobby", sub=f"u{n}") for n in range(4)]
            assert opened(app, people) == ["hello"] * 4  # an office behind one address
            assert opened(app, [people[0]] * 2) == ["hello", 1008]
        else:
            assert opened(app, [""] * 4) == ["hello", "hello", 1008, 1008]
