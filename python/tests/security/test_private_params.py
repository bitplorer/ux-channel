"""A parameter that starts with an underscore belongs to the app, not to the client (#234)."""

from __future__ import annotations

import functools
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

from ux_channel import Channel, ChannelConfig, Principal, Region, agents
from ux_channel.agent_runtime.tools import tools_from_registry
from ux_channel.devtools.pydantic_actions import pydantic_action
from ux_channel.host.action_catalog import action_catalog


class Form(BaseModel):
    model_config = ConfigDict(extra="allow")
    n: int = 0


def boot():
    app = FastAPI()
    config = ChannelConfig.development(
        secret="private-params-secret-32-bytes!!", allow_memory_stores=True, require_cap=False
    )
    return Channel.boot(app, config=config), TestClient(app)


# How an app can register an action. Each appends what it got to ``seen``.


def _on(ch, seen):
    @ch.on("act")
    def act(ctx, n: int = 0, _own="server"):
        seen.append((n, _own))


def _on_async(ch, seen):
    @ch.on("act")
    async def act(n: int = 0, *, _own="server"):
        seen.append((n, _own))


def _on_with_kwargs(ch, seen):
    @ch.on("act")
    def act(n: int = 0, _own="server", **rest):
        assert "_own" not in rest
        seen.append((n, _own))


def _registry(ch, seen):
    @ch.registry.action("act")
    def act(n: int = 0, _own="server", **_rest):
        assert "_own" not in _rest
        seen.append((n, _own))


def _partial(ch, seen):
    def act(n: int = 0, _own=None):
        seen.append((n, _own))

    ch.registry.action("act")(functools.partial(act, _own="server"))


def _region(ch, seen):
    class Box(Region):
        def render(self, ctx):
            return "<i></i>"

        @Region.action(name="act")
        def act(self, ctx, n: int = 0, _own="server"):
            seen.append((n, _own))

    ch.use(Box)


def _pydantic(ch, seen):
    async def act(n=0, _own="server", **_):
        seen.append((n, _own))

    pydantic_action(ch.registry, "act", Form)(act)


WAYS = {f.__name__.strip("_"): f for f in (_on, _on_async, _on_with_kwargs, _registry, _partial, _region, _pydantic)}


@pytest.mark.parametrize("place", ["args", "form", "batch"])
@pytest.mark.parametrize("way", WAYS.values(), ids=WAYS)
def test_it_keeps_its_default(way, place):
    (ch, http), seen = boot(), []
    way(ch, seen)
    fields = {"n": 1, "_own": "client"}
    intent = {"action": "act", "form" if place == "form" else "args": fields}
    route, body = ("batch", {"intents": [intent]}) if place == "batch" else ("action", intent)
    assert http.post(f"/ux-channel/{route}", json=body, headers={"x-ux-channel": "1"}).status_code == 200
    assert seen == [(1, "server")]


@pytest.mark.parametrize("way", WAYS.values(), ids=WAYS)
def test_nobody_is_offered_it(way):
    ch, _ = boot()
    way(ch, [])
    for listed in (tools_from_registry(ch.registry), agents(ch).mcp_tools(), action_catalog(ch.registry)):
        text = json.dumps(listed, default=str)
        assert '"act"' in text and "_own" not in text


@pytest.mark.parametrize("way", ["on", "registry", "region", "pydantic"])
def test_without_a_default_registration_refuses_it(way):
    ch, _ = boot()

    async def act(n: int = 0, *, _own):
        raise AssertionError("ran")

    with pytest.raises(TypeError, match="nothing fills '_own'"):
        if way == "region":

            class Box(Region):
                def render(self, ctx):
                    return "<i></i>"

                @Region.action(name="act")
                def act(self, _own):
                    raise AssertionError("ran")

            ch.use(Box)
        elif way == "pydantic":
            pydantic_action(ch.registry, "act", Form)(act)
        else:
            (ch.on if way == "on" else ch.registry.action)("act")(act)
    assert "act" not in ch.registry.names()


def test_a_server_type_is_still_filled():
    ch, _ = boot()
    seen = []

    @ch.on("act")
    def act(_who: Principal, *_args, **_rest):
        seen.append((_who, _args, _rest))

    ch.registry.dispatch({"action": "act", "args": {"_who": "client", "x": 1}}, principal=Principal(id="ann"))
    assert seen == [(Principal(id="ann"), (), {"x": 1})]