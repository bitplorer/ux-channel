"""``ch.csrf_guard``: the cross-site check of ``/action``, on a route of the app."""
from __future__ import annotations

import pytest
from fastapi import APIRouter, Depends, FastAPI
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from ux_channel import ActionRegistry, Channel, ChannelConfig
from ux_channel.security.security_events import get_security_bus

SECRET = "s" * 40
OURS, FOREIGN, FRIEND = "http://testserver", "https://evil.example", "https://good.example"
ran: list[str] = []


def _fastapi_route(ch):
    app = FastAPI()

    @app.post("/save", dependencies=[Depends(ch.csrf_guard)])
    def save():
        ran.append("save")
        return {"ok": True}

    return app


def _fastapi_router(ch):
    app, router = FastAPI(), APIRouter(dependencies=[Depends(ch.csrf_guard)])

    @router.post("/save")
    async def save():
        ran.append("save")
        return {"ok": True}

    app.include_router(router)
    return app


def _starlette(ch):
    async def save(request):
        ch.csrf_guard(request)
        ran.append("save")
        return JSONResponse({"ok": True})

    return Starlette(routes=[Route("/save", save, methods=["POST"])])


@pytest.fixture(params=[_fastapi_route, _fastapi_router, _starlette])
def post(request):
    def send(config, headers, **body):
        ran.clear()
        ch = Channel(ActionRegistry(SECRET), config=config)
        answer = TestClient(request.param(ch)).post("/save", headers=headers, **body)
        assert ran == (["save"] if answer.status_code == 200 else [])
        return answer.status_code, answer.text

    return send


def _dev(**settings):
    return ChannelConfig.development(SECRET, **settings)


@pytest.mark.parametrize("config", [None, _dev(), _dev(require_channel_header=False)])
@pytest.mark.parametrize("body", [{"json": {}}, {"data": {"a": "1"}}, {"files": {"a": b"1"}}, {}])
def test_every_request_needs_the_header_also_a_form(post, config, body):
    status, text = post(config, {"origin": OURS}, **body)
    assert status == 403 and "missing X-Channel header" in text
    assert post(config, {"x-channel": "0"}, **body)[0] == 403
    assert post(config, {"origin": OURS, "x-channel": "1"}, **body)[0] == 200


@pytest.mark.parametrize("origin", [FOREIGN, "null"])
def test_a_foreign_origin_is_refused_with_the_header_too(post, origin):
    status, text = post(_dev(), {"origin": origin, "x-channel": "1"})
    assert status == 403 and "origin not allowed" in text
    assert get_security_bus().recent(1, kind="http_origin_deny")


def test_the_origins_are_those_of_the_config(post):
    config = _dev(allowed_origins=(FRIEND,))
    assert post(config, {"origin": FRIEND, "x-channel": "1"})[0] == 200
    assert post(config, {"origin": OURS, "x-channel": "1"})[0] == 403
    assert post(_dev(enforce_same_origin=False), {"origin": FOREIGN, "x-channel": "1"})[0] == 200


def test_a_client_that_is_no_browser_needs_only_the_header(post):
    assert post(_dev(), {"x-channel": "1"})[0] == 200


def test_it_is_one_object_so_a_test_can_override_it():
    ch = Channel(ActionRegistry(SECRET), config=_dev())
    app = _fastapi_route(ch)
    app.dependency_overrides[ch.csrf_guard] = lambda: None
    assert TestClient(app).post("/save").status_code == 200


def test_a_form_to_action_still_needs_no_header():
    app = FastAPI()
    ch = Channel.boot(app, config=_dev(require_channel_header=True, require_cap=False))
    ch.registry.register("Ping", lambda: None)
    http = TestClient(app)
    assert http.post("/ux-channel/action", data={"_ux_action": "Ping"}).status_code == 200
    assert http.post("/ux-channel/action", json={"action": "Ping"}).status_code == 403
    assert http.post("/ux-channel/batch", json={"intents": []}).status_code == 403
    # The type comes before the header, as before.
    assert http.post("/ux-channel/action", content=b"x", headers={"content-type": "image/png"}).status_code == 400
