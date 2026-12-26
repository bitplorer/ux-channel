"""A ``TypeError`` inside an action is the app's bug; only arguments that do not fit are the client's (#229)."""

from __future__ import annotations

import asyncio
import functools

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from ux_channel import Channel, ChannelConfig, Region
from ux_channel.devtools.pydantic_actions import pydantic_action
from ux_channel.host.context import Principal
from ux_channel.host.regions import RegionContext
from ux_channel.protocol.types import Intent

HEAD = {"x-ux-channel": "1"}
SECRET_TEXT = "db row 4711"


class Form(BaseModel):
    n: int = 0


def boot(**config):
    app = FastAPI()
    config = {"require_cap": False, "expose_internal_errors": False, **config}
    ch = Channel.boot(
        app,
        config=ChannelConfig.development(
            secret="handler-errors-secret-32-bytes!!", allow_memory_stores=True, **config
        ),
    )
    return ch, TestClient(app)


def post(http, fields, action="act", **more):
    return http.post("/ux-channel/action", json={"action": action, "args": fields, **more}, headers=HEAD)


def call(ch, mode, fields, **more):
    intent = Intent(action="act", args=fields, **more)
    if mode == "sync":
        return ch.registry.dispatch(intent)
    return asyncio.run(ch.registry.async_dispatch(intent))


def _on(ch, fail):
    @ch.on("act")
    def act(n: int = 0):
        fail()


def _on_async(ch, fail):
    @ch.on("act")
    async def act(n: int = 0):
        fail()


def _on_with_kwargs(ch, fail):
    @ch.on("act")
    def act(**rest):
        fail()


def _registry(ch, fail):
    @ch.registry.action("act")
    def act(n: int = 0):
        fail()


def _region(ch, fail):
    class Box(Region):
        def render(self, ctx):
            return "<i></i>"

        @Region.action(name="act")
        def act(self, n: int = 0):
            fail()

    ch.use(Box)


def _pydantic(ch, fail):
    async def act(data: Form):
        fail()

    pydantic_action(ch.registry, "act", Form)(act)


WAYS = {f.__name__.strip("_"): f for f in (_on, _on_async, _on_with_kwargs, _registry, _region, _pydantic)}


def type_error():
    raise TypeError(SECRET_TEXT)


@pytest.mark.parametrize("door", ["action", "batch"])
@pytest.mark.parametrize("way", WAYS.values(), ids=WAYS)
def test_a_type_error_of_the_action_is_a_logged_500(way, door, caplog):
    ch, http = boot()
    way(ch, type_error)
    if door == "action":
        response = post(http, {"n": 1})
        assert response.status_code == 500
        result = response.json()
    else:
        body = {"intents": [{"action": "act", "args": {"n": 1}}]}
        response = http.post("/ux-channel/batch", json=body, headers=HEAD)
        (result,) = response.json()["batch"]
    assert result["error"]["code"] == "internal"
    assert SECRET_TEXT not in response.text
    (record,) = [r for r in caplog.records if r.getMessage() == "action_internal action=act"]
    assert str(record.exc_info[1]) == SECRET_TEXT


@pytest.mark.parametrize("timeout", [0, 30])
def test_sync_dispatch_gives_the_same(timeout, caplog):
    ch, _ = boot(action_timeout_s=timeout)
    _on(ch, type_error)
    result = call(ch, "sync", {"n": 1})
    assert (result.error.code, result.error.message) == ("internal", "internal error")
    assert "action_internal action=act" in caplog.text


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("error", [ValueError, TypeError])
def test_it_spends_the_cap_and_frees_the_key_like_any_failed_action(error, mode):
    ch, _ = boot(require_cap=True)
    runs = []

    def fail():
        runs.append(1)
        if len(runs) == 1:
            raise error("bug")

    _on(ch, fail)
    cap = ch.mint("act", {"n": 1}, once=True)
    assert call(ch, mode, {"n": 1}, cap=cap, idempotency_key="k").error.code == "internal"
    assert call(ch, mode, {"n": 1}, cap=cap, idempotency_key="k").error.code == "unauthorized"
    assert len(runs) == 1
    again = ch.mint("act", {"n": 1}, once=True)
    assert call(ch, mode, {"n": 1}, cap=again, idempotency_key="k").ok
    assert len(runs) == 2


# What the client can get wrong: signature -> arguments that do not fit it.


def required(n, m=0):
    raise AssertionError("ran")


async def required_async(n, m=0):
    raise AssertionError("ran")


def required_with_kwargs(n, **rest):
    raise AssertionError("ran")


def star(*args):
    raise AssertionError("ran")


def positional(n=0, /):
    raise AssertionError("ran")


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    "fn, fields, says",
    [
        (required, {}, "n"),
        (required, {"m": 1}, "n"),
        (required_async, {"m": 1}, "n"),
        (required_with_kwargs, {"m": 1}, "n"),
        (star, {"args": [1]}, "args"),
        (positional, {"n": 1}, "n"),
    ],
)
@pytest.mark.parametrize("door", ["on", "registry"])
def test_arguments_that_do_not_fit_are_a_400(door, fn, fields, says, mode, caplog):
    if fn is required_async and mode == "sync":
        pytest.skip("sync dispatch refuses an async action")
    ch, http = boot()
    (ch.on if door == "on" else ch.registry.action)("act")(fn)
    result = call(ch, mode, fields)
    assert result.error.code == "bad_request"
    assert result.error.message.startswith("invalid action arguments: ") and says in result.error.message.split(": ", 1)[1]
    assert post(http, fields).status_code == 400
    assert "action_internal" not in caplog.text


def test_arguments_that_fit_are_bound_as_before():
    (ch, http), seen = boot(), []

    @ch.registry.action("act")
    def act(n: int, m=2, *more, k=3, **rest):
        seen.append((n, m, more, k, rest))

    assert post(http, {"n": 1}).status_code == 200
    assert post(http, {"n": 1, "k": 4, "x": 5}).status_code == 200
    assert seen == [(1, 2, (), 3, {}), (1, 2, (), 4, {"x": 5})]


@pytest.mark.parametrize("way", ["on", "on_auth", "on_async", "registry", "region", "pydantic"])
def test_an_action_that_needs_a_caller_asks_a_guest_to_sign_in(way, caplog):
    ch, http = boot()

    def act(who: Principal):
        raise AssertionError("ran")

    async def act_async(who: Principal, n=0):
        raise AssertionError("ran")

    class Box(Region):
        def render(self, ctx):
            return "<i></i>"

        @Region.action(name="act")
        def act(self, who: Principal):
            raise AssertionError("ran")

    if way == "region":
        ch.use(Box)
    elif way == "pydantic":
        pydantic_action(ch.registry, "act", Form)(act_async)
    elif way == "registry":
        ch.registry.action("act")(act)
    else:
        ch.on("act", auth=way == "on_auth")(act_async if way == "on_async" else act)
    response = post(http, {"who": {"id": "from the client"}})
    assert (response.status_code, response.json()["error"]["message"]) == (401, "Please sign in")
    assert "action_internal" not in caplog.text


def test_a_region_context_without_default_is_filled():
    (ch, http), seen = boot(), []

    @ch.on("act")
    def act(who: RegionContext, n: int = 0):
        seen.append(type(who))

    assert post(http, {"n": 1}).status_code == 200
    assert seen == [RegionContext]


def test_a_decorator_that_calls_with_the_wrong_arguments_is_the_apps_bug():
    ch, http = boot()

    def act(n: int = 0):
        raise AssertionError("ran")

    @functools.wraps(act)
    def wrapper(**kwargs):
        return act(wrong=1, **kwargs)

    ch.registry.action("act")(wrapper)
    assert post(http, {"n": 1}).status_code == 500


@pytest.mark.parametrize("text", ["--5", "\u00b2", "9" * 5000], ids=["two-signs", "superscript", "huge"])
def test_text_that_is_no_int_reaches_the_action_as_text(text):
    ch, http = boot()
    seen = []

    def act(n):
        seen.append(n)

    act.__annotations__ = {"n": int}  # a module without the annotations import
    ch.registry.action("act")(act)
    assert post(http, {"n": text}).status_code == 200
    assert post(http, {"n": "-5"}).status_code == 200
    assert seen == [text, -5]
