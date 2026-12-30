"""A body that a POST route cannot read is a 400, and nothing runs (#190, #215)."""

from __future__ import annotations

import copy
import json
import secrets
from itertools import product

import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.datastructures import FormData
from starlette.requests import Request
from starlette.testclient import TestClient

from ux_channel import Channel, ChannelConfig, Principal, Result
from ux_channel.agent_runtime import AgentPolicy, agent_tool
from ux_channel.asgi.core import handle_action_asgi
from ux_channel.asgi.enhance_routes import MAX_HELLO_BYTES, mount_enhance_routes
from ux_channel.devtools.trace import get_tracer
from ux_channel.transport.backoff import compute_backoff_ms

SECRET = "bad-bodies-secret-key-32-bytes-min!"
JSON = "application/json"
FORM = "application/x-www-form-urlencoded"
HEADERS = {"x-channel-agent-token": "tok", "x-channel": "1"}


class Site:
    def __init__(self, host="fastapi", **fields):
        cfg = ChannelConfig.development(SECRET, require_cap=False, **fields)
        self.ran = []
        if host == "asgi":
            ch = Channel.boot(config=cfg)

            async def app(scope, receive, send):
                await handle_action_asgi(scope, receive, send, ch.registry)
        else:
            app = {"fastapi": FastAPI, "starlette": Starlette}[host]()
            ch = Channel.boot(app, host=host, config=cfg)
            # No budget: these tests make more calls than one allows.
            app.state.uid_agent_policy = AgentPolicy(
                allow_all=True, max_calls_per_session=10**6, max_calls_per_minute=10**6
            )
            if host == "fastapi":
                mount_enhance_routes(app, ch.registry)
        self.app = app
        self.sessions = ch.registry.mcp_sessions
        self.room = secrets.token_hex(4)  # the RTC store is one per process

        @ch.on("run")
        @agent_tool("Run")
        def run(**args):
            self.ran.append(args)
            return Result.success()

        self.client = TestClient(app, base_url="http://127.0.0.1")

    def post(self, path, body, content_type=JSON, headers=HEADERS):
        path = path.replace("{room}", self.room)
        content = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.client.post(path, content=content, headers={**headers, "content-type": content_type})


@pytest.fixture
def full():
    """Every POST route the FastAPI host has."""
    yield Site(
        whip_enabled=True, mount_agent_mcp=True, agent_token="tok",
        agent_principal=Principal(id="bot", scopes=("a",)), agent_rooms=("r",), trace_enabled=True, trace_http=True,
        sfu_provider="livekit", sfu_url="wss://sfu.example", sfu_api_key="key", sfu_api_secret="s" * 32,
        rate_limit_per_minute=0, webrtc_rate_per_minute=10**6, webrtc_rate_burst=10**6,
    )
    get_tracer().clear()


CALL = {"name": "run", "arguments": {}}
# A body that works, per route: the bad ones are made from it.
GOOD = {
    "/action": {"action": "run", "args": {}},
    "/batch": {"intents": [{"action": "run"}], "max_retries": 1, "retry_backoff_ms": 1,
               "retry_backoff_max_ms": 1, "retry_backoff_factor": 1, "retry_backoff_strategy": "fixed",
               "retry_after_mode": "max", "retry_retryable": True},
    "/hello": {"peer_id": "p", "session_id": "s", "surfaces": ["dom.toast"], "features": ["continuations"]},
    "/mcp/rpc": {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": CALL},
    "/mcp/session": {"room": "r", "sub": "bot", "scopes": ["a"], "verticals": ["pos"], "ttl_s": 60},
    "/mcp/session/revoke": {"ticket": "t"},
    "/mcp/tools/call": {**CALL, "dry_run": False, "id": "1"},
    "/rtc": {"op": "signal", "room": "r", "from": "a", "to": "b", "kind": "offer",
             "payload": {"type": "offer", "sdp": "v=0"}},
    "/sfu/token": {"room": "r", "identity": "ann", "name": "Ann", "ttl_s": 60},
    "/trace/client": {"frames": [{"kind": "k", "summary": "s", "detail": {}}]},
    "/whep/{room}": {"sdp": "v=0"},
    "/whip/{room}": {"sdp": "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n", "type": "offer"},
}
RUNS = {"/action", "/batch", "/mcp/rpc", "/mcp/tools/call"}
SDP = {"/whep/{room}", "/whip/{room}"}
BASE = "/ux-channel"


def traced():
    return [f for f in get_tracer().frames() if f.kind == "k"]


def deep(levels):
    return b'{"id":' * levels + b"1" + b"}" * levels


def test_the_list_of_routes_is_complete(full):
    paths = full.app.openapi()["paths"].items()
    others = {"/upload"}  # its body is no JSON object: see test_uploads.py
    assert {BASE + r for r in GOOD.keys() | others} == {p for p, methods in paths if "post" in methods}


@pytest.mark.parametrize("route", GOOD)
def test_a_post_from_another_site_is_refused(full, route):
    """Also in development, where no route needs a ticket. The right one works: see the next test."""
    foreign = {"origin": "https://evil.example", "x-channel": "1"}
    response = full.post(BASE + route, GOOD[route], headers=foreign)
    assert response.status_code in (401, 403), response.text
    assert full.ran == []
    assert not full.sessions._by_id
    assert not traced()


@pytest.mark.parametrize("route", GOOD)
def test_the_good_bodies_are_good(full, route):
    want = {"/whip/{room}": 202, "/whep/{room}": 404}.get(route, 200)
    response = full.post(BASE + route, GOOD[route])
    assert response.status_code == want, response.text
    assert bool(full.ran) == (route in RUNS)
    assert bool(full.sessions._by_id) == (route == "/mcp/session")
    assert bool(traced()) == (route == "/trace/client")


@pytest.mark.parametrize("route", GOOD)
def test_a_body_that_cannot_be_read_is_a_400(full, route):
    good = json.dumps(GOOD[route]).encode()
    for name, bad in {
        "cut off": good[:-1],
        "list": b"[" + good + b"]",
        "number": b"5",
        "null": b"null",
        "half a pair": good[:-1] + b', "id": "\\ud800"}',
        "half a pair as key": good[:-1] + b', "\\udfff": 1}',
        "deep": good[:-1] + b', "id": ' + deep(40) + b"}",
        "very deep": good[:-1] + b', "id": ' + deep(20_000) + b"}",
        "NaN": good[:-1] + b', "id": NaN}',
        "infinity": good[:-1] + b', "id": 1e999}',
        "not UTF-8": good[:-1] + b', "id": "\xff"}',
        "UTF-16": good.decode().encode("utf-16"),
    }.items():
        response = full.post(BASE + route, bad)
        # /whep does not need the body: there is no publisher.
        want = 404 if "whep" in route else 413 if route == "/hello" and len(bad) > MAX_HELLO_BYTES else 400
        assert response.status_code == want, (name, response.text)
    assert full.ran == []
    assert not full.sessions._by_id
    assert not traced()


def fields(value, path=()):
    """The path to every value inside *value*."""
    for key, inner in value.items() if isinstance(value, dict) else enumerate(value):
        yield (*path, key)
        if isinstance(inner, (dict, list)):
            yield from fields(inner, (*path, key))


SUBSCRIBE = {"jsonrpc": "2.0", "id": 1, "method": "resources/subscribe", "params": {"uris": ["u"], "uri": "u"}}


@pytest.mark.parametrize("route, good", [
    *GOOD.items(), ("/mcp/rpc", SUBSCRIBE), ("/mcp/tools/call", SUBSCRIBE),
    ("/mcp/rpc", {**SUBSCRIBE, "params": {"uri": "u"}}),
])
def test_a_field_of_the_wrong_type_is_never_a_5xx(full, route, good):
    junk = (5, -1, True, None, "x", "nan", "inf", "é", [], [5], ["x"], [[]], {}, {"x": 5}, 2**64, 10**400)
    for path, value in product(fields(good), junk):
        body = copy.deepcopy(good)
        place = body
        for key in path[:-1]:
            place = place[key]
        place[path[-1]] = value
        response = full.post(BASE + route, body)
        assert response.status_code < 500 and response.status_code != 429, (path, value, response.text)


WRONG = [
    *(("/action", {"action": "run", key: value}) for key, value in [
        ("args", 0), ("args", ["ab"]), ("form", 0), ("form", ["ab"]), ("cap", []), ("idempotency_key", []),
        ("v", "marker"),
    ]),
    *(("/batch", {"intents": [{"action": "run"}], key: value}) for key, value in [
        ("intents", 0), ("intents", None), ("intents", [{"action": "run", "args": []}]), ("max_retries", "marker"),
        ("retry_backoff_ms", "marker"), ("retry_require_idempotent", 0), ("retry_backoff_factor", True),
    ]),
    ("/batch", {}), ("/batch", {"batch": [{"action": "run"}]}),
    *((route, {"name": "run", key: value}) for route, (key, value) in product(
        ["/mcp/tools/call", "/mcp/rpc"],
        [("arguments", []), ("arguments", 0), ("arguments", ""), ("dry_run", []), ("name", [])],
    )),
    *(("/sfu/token", {"identity": "ann", key: value}) for key, value in [("room", []), ("ttl_s", [])]),
    ("/rtc", {**GOOD["/rtc"], "room": []}),
    *(("/mcp/session/revoke", body) for body in [
        *({"ticket": value} for value in (None, 0, [], {}, False, "")), {"tikcet": "x"},
    ]),
    ("/trace/client", {"frames": {}}),
    *(("/trace/client", {"frames": [{"kind": "k"}, {"kind": "k", key: value}]}) for key, value in [
        ("kind", 5), ("summary", ["marker"]), ("request_id", ["marker"]), ("trace_id", {}), ("action", 5),
        ("duration_ms", "marker"), ("duration_ms", {}), ("duration_ms", True), ("ok", "marker"), ("ok", 1), ("detail", []),
    ]),
]


@pytest.mark.parametrize("route, body", WRONG, ids=str)
def test_a_wrong_value_is_not_read_as_left_out(full, route, body):
    own = full.post(BASE + "/mcp/session", {}).json()["ticket"]
    headers = {"x-channel-mcp-ticket": own} if "revoke" in route else HEADERS
    if route == "/mcp/rpc":
        response = full.post(BASE + route, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": body})
        assert response.json()["error"]["code"] == -32602
    else:
        response = full.post(BASE + route, body, headers=headers)
        assert response.status_code == 400, response.text
    assert "marker" not in response.text
    assert full.ran == []
    assert not traced()
    assert full.sessions.get_by_ticket(own)


@pytest.mark.parametrize("host", ["fastapi", "starlette", "asgi"])
def test_a_number_the_answer_cannot_hold_is_refused(host):
    """orjson, when installed, writes the answer and stops at 64 bits."""
    site = Site(host)
    for number, status in [(2**64 - 1, 200), (-(2**63), 200), (2**64, 400), (-(2**63) - 1, 400)]:
        site.ran.clear()
        response = site.post("/ux-channel/action", {"action": "run", "request_id": number})
        assert response.status_code == status, (number, response.text)
        assert bool(site.ran) == (status == 200)


def test_a_huge_retry_factor_waits_no_longer_than_the_limit():
    assert compute_backoff_ms(5, strategy="exponential", base_ms=1, max_ms=7, factor=1e300) == 7


def test_a_batch_with_one_bad_entry_does_not_run_the_others(full):
    response = full.post(BASE + "/batch", {"intents": [{"action": "run"}, 5]})
    assert response.status_code == 400
    assert full.ran == []


@pytest.mark.parametrize("route", sorted(GOOD.keys() - SDP - {"/action"}))
@pytest.mark.parametrize("content_type", [FORM, "multipart/form-data; boundary=x", "application/sdp", ""])
def test_only_action_takes_a_form(full, route, content_type):
    response = full.post(BASE + route, GOOD[route], content_type)
    assert response.status_code == 400
    assert f"HTTP {route} requires a JSON Content-Type" in response.text
    assert full.ran == []


@pytest.mark.parametrize("host, path", [
    ("fastapi", "/ux-channel/action"), ("fastapi", "/ux-channel/batch"),
    ("starlette", "/ux-channel/action"), ("asgi", "/"),
])
@pytest.mark.parametrize("content_type", [JSON, "text/plain", FORM, "multipart/form-data; boundary=x"])
def test_json_never_runs_without_the_channel_header(host, path, content_type):
    site = Site(host, require_channel_header=True)
    body = {"action": "run", "intents": [{"action": "run"}]}
    status = site.post(path, body, content_type, headers={"origin": "http://127.0.0.1"}).status_code
    if content_type in (JSON, "text/plain"):
        assert status == 403
        assert site.post(path, body, content_type).status_code == 200 and site.ran
    else:
        assert status in (400, 503) and site.ran == []  # 503: python-multipart is not installed


@pytest.mark.parametrize("host", ["starlette", "asgi"])
@pytest.mark.parametrize("bad", [
    b'{"action": "run"', b"[]", b'{"action": "run", "request_id": "\\ud800"}',
    b'{"action": "run", "meta": ' + deep(20_000) + b"}", b'{"action": "run", "target": "\xff"}',
], ids=["cut off", "list", "half a pair", "very deep", "not UTF-8"])
def test_the_other_hosts_refuse_the_same_bodies(host, bad):
    site = Site(host)
    response = site.post("/ux-channel/action", bad)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "bad_request"
    assert site.ran == []


@pytest.mark.parametrize("host", ["fastapi", "starlette"])
def test_a_form_can_hold_half_a_pair_too(host, monkeypatch):
    """Some Starlette versions decode a multipart form with any charset the client names."""
    async def form(_request):
        return FormData([("action", "run"), ("a", "\ud800")])

    monkeypatch.setattr(Request, "form", form)
    monkeypatch.setattr("ux_channel.asgi.pipeline.forms_available", lambda: True)
    site = Site(host)
    response = site.post("/ux-channel/action", b"x", FORM)
    assert response.status_code == 400
    assert site.ran == []
