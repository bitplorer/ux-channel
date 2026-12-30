"""No route reads more of a request body than the limit, whatever the headers say (#197)."""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi import Depends, FastAPI, Request
from starlette.applications import Starlette
from starlette.testclient import TestClient

from ux_channel import Channel, ChannelConfig, Result
from ux_channel.asgi.core import handle_action_asgi
from ux_channel.asgi.enhance_routes import MAX_HELLO_BYTES, mount_enhance_routes
from ux_channel.asgi.upload import UPLOAD_TYPE
from ux_channel.host.context import Principal, _identity, _request_var

SECRET = "body-limit-secret-key-32-bytes-min!"
LIMIT = 10_000
CHUNK = 1_000


def config(**fields):
    return ChannelConfig.development(SECRET, max_request_bytes=LIMIT, **fields)


def fastapi_app():
    app = FastAPI()
    ch = Channel.boot(app, config=config(
        whip_enabled=True, mount_agent_mcp=True, agent_token="tok", agent_principal=Principal(id="bot"),
        trace_enabled=True, trace_http=True,
    ))
    mount_enhance_routes(app, ch.registry)
    return app


def starlette_app():
    app = Starlette()
    Channel.boot(app, host="starlette", config=config())
    return app


def asgi_app():
    registry = Channel.boot(config=config()).registry

    async def app(scope, receive, send):
        await handle_action_asgi(scope, receive, send, registry)

    return app


def post(app, path, receive, content_type, *headers):
    """``(status, error)`` of a POST whose body comes from *receive*, without an HTTP server."""
    sent = []

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "method": "POST", "path": path, "root_path": "", "query_string": b"",
        "scheme": "http", "http_version": "1.1", "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 80),
        "headers": [(b"host", b"127.0.0.1"), (b"x-channel", b"1"), (b"authorization", b"Bearer tok"),
                    (b"content-type", content_type.encode()), *headers],
    }
    asyncio.run(asyncio.wait_for(app(scope, receive, send), 30))  # a hang fails
    body = b"".join(m.get("body", b"") for m in sent[1:])
    return sent[0]["status"], json.loads(body or b"{}").get("error")


POST_ROUTES = sorted({
    path.replace("{room}", "lobby")
    for path, methods in fastapi_app().openapi()["paths"].items()
    if "post" in methods
})


def test_the_list_of_routes_is_complete():
    assert len(POST_ROUTES) >= 12 and "/ux-channel/whip/lobby" in POST_ROUTES


@pytest.mark.parametrize("app, path, content_type", [
    *((fastapi_app, path, UPLOAD_TYPE if path.endswith("/upload") else "application/json") for path in POST_ROUTES),
    (fastapi_app, "/ux-channel/action", "application/x-www-form-urlencoded"),
    (fastapi_app, "/ux-channel/action", "multipart/form-data; boundary=x"),
    (starlette_app, "/ux-channel/action", "application/json"),
    (asgi_app, "/", "application/json"),
])
@pytest.mark.parametrize("headers", [(), ((b"content-length", b"5"),)], ids=["no length", "false length"])
def test_an_endless_body_is_a_413_at_the_limit(app, path, content_type, headers):
    if "form" in content_type:
        pytest.importorskip("python_multipart")
    taken = 0

    async def receive():
        nonlocal taken
        assert taken <= 10 * LIMIT, "read without a limit"
        taken += CHUNK
        return {"type": "http.request", "body": b"a" * CHUNK, "more_body": True}

    status, error = post(app(), path, receive, content_type, *headers)
    assert status == 413
    assert error in ("request too large", {"code": "payload_too_large", "message": "request too large"})
    # An upload begins with the length of its JSON, so the first bytes say enough.
    limit = {"hello": MAX_HELLO_BYTES, "upload": 0}.get(path.rpartition("/")[2], LIMIT)
    assert taken == (limit // CHUNK + 1) * CHUNK


@pytest.mark.parametrize("app_class, host", [(FastAPI, "fastapi"), (Starlette, "starlette")])
def test_an_action_can_still_read_the_body_of_its_request(app_class, host):
    app = app_class()
    ch = Channel.boot(app, host=host, config=config())
    seen = []

    async def echo(**_):
        seen.append(await _identity(_request_var).body())
        return Result.success()

    ch.registry.register("echo", echo)
    body = json.dumps({"action": "echo", "args": {}, "cap": ch.registry.mint("echo", {})}).encode()
    response = TestClient(app).post(
        "/ux-channel/action", content=body,
        headers={"content-type": "application/json", "x-channel": "1"},
    )
    assert response.status_code == 200, response.text
    assert seen == [body]


@pytest.mark.parametrize("size, status", [(LIMIT, 400), (LIMIT + 1, 413)])
def test_a_body_that_the_app_has_already_read_is_measured_too(size, status):
    async def signature_check(request: Request):
        await request.body()

    app = FastAPI(dependencies=[Depends(signature_check)])
    Channel.boot(app, config=config())
    response = TestClient(app).post(
        "/ux-channel/action", content=iter([b"a" * size]),
        headers={"content-type": "application/json", "x-channel": "1"},
    )
    assert response.status_code == status


@pytest.mark.parametrize("reader", ["dependency", "middleware"])
@pytest.mark.parametrize("read, kind, answered", [
    ("body", "json", {"dependency", "middleware"}),
    ("body", "form", {"dependency", "middleware"}),
    ("form", "form", {"dependency"}),  # Starlette gives the route an empty body after a middleware
    ("stream", "json", set()),
])
def test_the_app_may_read_the_body_first(reader, read, kind, answered):
    if kind == "form":
        pytest.importorskip("python_multipart")

    async def first(request: Request):
        if read == "stream":
            async for _ in request.stream():
                pass
        else:
            await getattr(request, read)()

    app = FastAPI(dependencies=[Depends(first)] if reader == "dependency" else [])
    if reader == "middleware":
        @app.middleware("http")
        async def middleware(request, call_next):
            await first(request)
            return await call_next(request)

    ch = Channel.boot(app, config=config())
    ch.registry.register("echo", lambda **_: Result.success())
    cap = ch.registry.mint("echo", {})
    if kind == "json":
        content_type, body = "application/json", json.dumps({"action": "echo", "cap": cap}).encode()
    else:
        content_type, body = "application/x-www-form-urlencoded", f"_ux_action=echo&_ux_cap={cap}".encode()
    messages = iter([{"type": "http.request", "body": body, "more_body": False}])

    async def receive():
        return next(messages, None) or await asyncio.Event().wait()  # the client waits for its answer

    status, _ = post(app, "/ux-channel/action", receive, content_type)
    assert status == (200 if reader in answered else 400)


def test_half_a_body_is_not_used():
    """The client went away: what arrived may still parse, and mean something else."""
    offer = b"v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"
    messages = iter([{"type": "http.request", "body": offer, "more_body": True}])

    async def receive():
        return next(messages, {"type": "http.disconnect"})

    status, _ = post(fastapi_app(), "/ux-channel/whip/lobby", receive, "application/sdp")
    assert status >= 400


def test_a_room_socket_refuses_a_message_over_its_limit():
    app = FastAPI()
    Channel.boot(app, config=config(ws_max_message_bytes=LIMIT))
    url = "/ux-channel/rtc/ws?room=lobby&peer=p1"
    with TestClient(app).websocket_connect(url) as ws:
        ws.receive_json()  # hello
        for text, answer in (
            (json.dumps({"op": "ping", "pad": "a" * LIMIT}), "error"),
            ("[]", "error"),
            (json.dumps({"op": "ping"}), "pong"),
        ):
            ws.send_text(text)
            assert ws.receive_json()["type"] == answer
