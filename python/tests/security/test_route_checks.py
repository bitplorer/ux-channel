"""No route under the Channel's path without its checks (#400)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

from ux_channel import Channel, ChannelConfig, Principal
from ux_channel.asgi import add_route, mount_enhance_routes

SECRET = "route-checks-secret-key-32-bytes!!!"
BASE = "/ux-channel"
JSON = {"x-channel": "1", "content-type": "application/json"}

# Routes that do not come from add_route, and what checks them. Do not add one here: use add_route.
OPEN = "says nothing about a visitor"
ROOM = "authorize_rtc: a room ticket, or the Origin if none is required, and a limit; see test_room_gate.py"
TRACE = "trace_authorized: the trace token, or none configured, a config that says development and the Origin"
AGENT = "resolve_mcp_auth: the agent token or a session ticket"
PUSH = "a push ticket or token, a public topic, or push_require_auth is off"
OTHERS = {
    "POST /action": "preflight_action",
    "POST /batch": "preflight_action",
    "GET /health": OPEN, "GET /ready": f"{OPEN}; the version and what is on: {TRACE}", "GET /static": OPEN,
    "GET /version": TRACE, "GET /metrics": TRACE, "GET /rtc/metrics": TRACE, "GET /docs/howto": OPEN,
    "GET /catalog": "nothing: only there in development or with health_list_actions",
    "GET /push/{topic}": f"{PUSH}; see test_push_security.py",
    "WS /ws": f"{PUSH}; the Origin and a limit; see test_websocket_security.py",
    "GET /rtc": ROOM, "WS /rtc/ws": ROOM, "GET /rtc/ice": ROOM,
    "GET /dx": f"{TRACE}; in production only with inspect_enabled",
    "GET /trace": TRACE, "DELETE /trace": TRACE, "GET /trace/conversations": TRACE, "POST /trace/client": TRACE,
    "GET /mcp/tools": AGENT, "POST /mcp/tools/call": AGENT, "POST /mcp/rpc": AGENT,
    "GET /mcp/resources": AGENT, "GET /mcp/resources/read": AGENT, "GET /mcp/resources/subscribe": AGENT,
    "POST /mcp/session": "the agent token", "POST /mcp/session/revoke": AGENT,
}
STARLETTE = {"POST /action", "GET /health", "GET /ready", "GET /version", "GET /static"}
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
    seam = {name: endpoint.without for name, endpoint in found.items() if hasattr(endpoint, "without")}
    # What each one turned off. More here needs a reason that a reviewer can read.
    room = {"POST /rtc": {"header", "limit"}, "POST /sfu/token": {"header", "limit"}}
    room |= {f"POST /{name}/{{room}}": {"header", "limit", "json"} for name in ("whip", "whep")}
    assert {name: set(without) for name, without in seam.items()} == {
        "POST /hello": {"access"}, **(room if host == "fastapi" else {}),
    }
    assert found.keys() - seam.keys() == (OTHERS.keys() if host == "fastapi" else STARLETTE)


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
