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
    def send(config, headers, type=None, **body):
        ran.clear()
        headers = {**headers, "content-type": type} if type else headers
        ch = Channel(ActionRegistry(SECRET), config=config)
        answer = TestClient(request.param(ch)).post("/save", headers=headers, **body)
        assert ran == (["save"] if answer.status_code == 200 else [])
        return answer.status_code, answer.text

    return send


def _dev(**settings):
    return ChannelConfig.development(SECRET, **settings)


@pytest.mark.parametrize("config", [None, _dev(), _dev(require_channel_header=False)])
@pytest.mark.parametrize("body", [
    {"json": {}}, {}, {"content": "a=1", "type": "text/plain"},
    {"content": "a=1", "type": "text/plain; x=multipart/form-data"},
])
def test_every_request_but_a_form_needs_the_header(post, config, body):
    status, text = post(config, {"origin": OURS}, **body)
    assert status == 403 and "missing X-Channel header" in text
    assert post(config, {"x-channel": "0"}, **body)[0] == 403
    assert post(config, {"origin": OURS, "x-channel": "1"}, **body)[0] == 200


FORMS = [{"data": {"a": "1"}}, {"files": {"a": b"1"}}]


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("config, headers, status", [
    (None, {"origin": OURS}, 200),
    (_dev(), {"origin": OURS}, 200),
    (_dev(), {"origin": OURS, "sec-fetch-site": "same-origin"}, 200),
    (_dev(), {"origin": OURS, "sec-fetch-site": "none"}, 200),
    (_dev(), {}, 403),
    (_dev(), {"origin": "null"}, 403),
    (_dev(), {"origin": FOREIGN}, 403),
    (_dev(), {"x-channel": "1"}, 200),
    # Another port of this host, and another name of this site: the Origin rule alone lets the port pass.
    (_dev(), {"origin": OURS + ":81", "sec-fetch-site": "same-site"}, 403),
    (_dev(), {"origin": OURS + ":81", "sec-fetch-site": "same-site", "x-channel": "1"}, 200),
    # Without the comparison a form still needs one.
    (_dev(enforce_same_origin=False), {"origin": FOREIGN}, 403),
    (_dev(enforce_same_origin=False), {"origin": OURS}, 200),
    (_dev(enforce_same_origin=False), {"origin": OURS, "host": ""}, 403),
    (_dev(allowed_origins=(FRIEND,)), {"origin": FRIEND, "sec-fetch-site": "cross-site"}, 200),
    (_dev(allowed_origins=(FRIEND,)), {"origin": OURS}, 403),
    (_dev(allowed_origins=("*",)), {"origin": FOREIGN}, 403),
])
def test_a_form_without_the_header_needs_an_allowed_origin(post, form, config, headers, status):
    assert post(config, headers, **form)[0] == status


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


def test_action_has_the_same_rule_for_forms():
    app = FastAPI()
    ch = Channel.boot(app, config=_dev(require_channel_header=True, require_cap=False))
    ch.registry.register("Ping", lambda: None)
    http = TestClient(app)
    form = {"_ux_action": "Ping"}
    for headers, status in [
        ({"origin": OURS}, 200), ({"x-channel": "1"}, 200), ({}, 403), ({"origin": FOREIGN}, 403),
        ({"origin": OURS + ":81", "sec-fetch-site": "same-site"}, 403),
    ]:
        assert http.post("/ux-channel/action", data=form, headers=headers).status_code == status, headers
    assert http.post("/ux-channel/action", json={"action": "Ping"}).status_code == 403
    assert http.post("/ux-channel/batch", json={"intents": []}).status_code == 403
    # The type comes before the header, as before.
    assert http.post("/ux-channel/action", content=b"x", headers={"content-type": "image/png"}).status_code == 400
