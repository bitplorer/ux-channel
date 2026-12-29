"""An action gets the types it asks for, however it is registered and whichever door is used (#248)."""

from __future__ import annotations

import asyncio
import json
import math
import sys
from decimal import Decimal
from enum import Enum, IntEnum
from typing import Annotated, Any, Literal, NewType, Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig, Region
from ux_channel.agent_runtime.peer import dispatch_peer
from ux_channel.agent_runtime.policy import AgentPolicy
from ux_channel.agent_runtime.runner import AgentRunner, AgentSession
from ux_channel.agent_runtime.tools import tools_from_registry
from ux_channel.devtools.agents_api import _tool_params_from_handler
from ux_channel.host.actions_file import action as file_action, _register_module
from ux_channel.host.arguments import fit
from ux_channel.host.ssr_state import ssr_state
from ux_channel.mcp.adapter import McpToolAdapter
from ux_channel.protocol.types import Intent


class Size(Enum):
    S = "s"
    L = "l"


class Level(IntEnum):
    LOW = 1
    HIGH = 2


GOOD = {"n": "5", "flag": "false", "size": "l", "maybe": ""}
GIVEN = (5, False, Size.L, None)
UNFIT = [("n", "five"), ("n", "--5"), ("n", "\u00b2"), ("n", "9" * 5000), ("flag", "maybe"), ("size", "xl"), ("maybe", "x")]
SEEN: list[Any] = []


def act(n: int, flag: bool = True, size: Size = Size.S, maybe: Optional[int] = 0):
    SEEN.append((n, flag, size, maybe))


async def act_async(n: int, flag: bool = True, size: Size = Size.S, maybe: int | None = 0):
    SEEN.append((n, flag, size, maybe))


def plain_types(n, flag, size, maybe):
    """As in a module without ``from __future__ import annotations``."""
    SEEN.append((n, flag, size, maybe))


plain_types.__annotations__ = {"n": int, "flag": bool, "size": Size, "maybe": int | None}


def _region(ch):
    class Box(Region):
        def render(self, ctx):
            return "<i></i>"

        @Region.action(name="act")
        def act(self, n: int, flag: bool = True, size: Size = Size.S, maybe: int | None = 0):
            SEEN.append((n, flag, size, maybe))

    ch.use(Box)


def _file(ch):
    module = type(sys)("shop_actions")
    module.act = file_action("act")(lambda n, flag, size, maybe: SEEN.append((n, flag, size, maybe)))
    module.act.__annotations__ = plain_types.__annotations__
    _register_module(ch.registry, module, "")


WAYS = {
    "on": lambda ch: ch.on("act")(act),
    "on_async": lambda ch: ch.on("act")(act_async),
    "on_plain_types": lambda ch: ch.on("act")(plain_types),
    "channel_action": lambda ch: ch.action("act")(act),
    "channel_register": lambda ch: ch.register("act", act),
    "registry_action": lambda ch: ch.registry.action("act")(act),
    "registry_async": lambda ch: ch.registry.action("act")(act_async),
    "registry_plain_types": lambda ch: ch.registry.action("act")(plain_types),
    "command": lambda ch: ch.regions.command("act")(act),
    "state": lambda ch: ssr_state(ch).action(act, name="act"),
    "region": _region,
    "file": _file,
}


def _post(ch, http, fields):
    response = http.post("/ux-channel/action", json={"action": "act", "args": fields}, headers={"x-ux-channel": "1"})
    assert response.status_code == (200 if response.json()["ok"] else 422)
    return response.json()


def _form(ch, http, fields):
    pytest.importorskip("python_multipart")
    response = http.post("/ux-channel/action", data={"_ux_action": "act", **fields}, headers={"x-ux-channel": "1"})
    assert response.status_code == (200 if response.json()["ok"] else 422)
    return response.json()


def _batch(ch, http, fields):
    body = {"intents": [{"action": "act", "args": fields}]}
    return http.post("/ux-channel/batch", json=body, headers={"x-ux-channel": "1"}).json()["batch"][0]


def _ws(ch, http, fields):
    with http.websocket_connect("/ux-channel/ws?topics=public.x") as ws:
        ws.send_json({"type": "intent", "action": "act", "args": fields})
        while (message := ws.receive_json())["type"] != "result":
            pass
        return message


def _mcp(ch, http, fields):
    session = AgentSession(agent_id="bot", policy=AgentPolicy.production(allow=["act"]))
    adapter = McpToolAdapter(AgentRunner(ch.registry, session), only_marked=False)
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "act", "arguments": fields}}
    return asyncio.run(adapter.handle_jsonrpc(call))["result"]["structuredContent"]


def _agent(ch, http, fields):
    return asyncio.run(dispatch_peer(ch, "act", fields, async_=True)).to_dict()


def _sync(ch, http, fields):
    return ch.registry.dispatch(Intent(action="act", args=fields)).to_dict()


DOORS = {"post": _post, "form": _form, "batch": _batch, "ws": _ws, "mcp": _mcp, "agent": _agent, "sync": _sync}


def boot(way):
    app = FastAPI()
    config = ChannelConfig.development(
        secret="action-arguments-secret-32-bytes",
        allow_memory_stores=True,
        require_cap=False,
        ws_require_origin=False,
        push_require_auth=False,
        rate_limit_per_minute=0,
    )
    ch = Channel.boot(app, config=config)
    WAYS[way](ch)
    SEEN.clear()
    return ch, TestClient(app)


@pytest.mark.parametrize("door", DOORS)
@pytest.mark.parametrize("way", WAYS)
def test_the_action_gets_the_types_it_asks_for(way, door):
    if door == "sync" and "async" in way:
        pytest.skip("sync dispatch refuses an async action")
    ch, http = boot(way)
    result = DOORS[door](ch, http, GOOD)
    assert result["ok"], result
    assert SEEN == [GIVEN]
    for name, value in UNFIT:
        result = DOORS[door](ch, http, {**GOOD, name: value})
        assert result["error"]["code"] == "validation"
        assert list(result["error"]["fields"]) == [name]
        assert value not in str(result)
    assert SEEN == [GIVEN], "an action ran with a value that does not fit"


def test_every_field_that_does_not_fit_is_named():
    ch, http = boot("on")
    fields = _post(ch, http, {"n": "x", "flag": "x", "size": "x", "maybe": "x"})["error"]["fields"]
    assert fields == {
        "n": ["must be a whole number"],
        "flag": ["must be true or false"],
        "size": ["must be one of: s, l"],
        "maybe": ["must be a whole number"],
    }


type Count = int
Sku = NewType("Sku", str)


@pytest.mark.parametrize(
    ("value", "ann", "given"),
    [
        ("-5", int, -5),
        (5.0, int, 5),
        ("5", Count, 5),
        ("5", Annotated[int, "how many"], 5),
        ("1.5", float, 1.5),
        (2, float, 2.0),
        ("on", bool, True),
        ("", bool, False),
        (0, bool, False),
        ("2", Level, Level.HIGH),
        (2, Level, Level.HIGH),
        (Size.S, Size, Size.S),
        ("2", Literal[1, 2], 2),
        ("5", int | str, "5"),
        ("", str | None, ""),
        (None, Optional[Size], None),
        ("yes", int | bool, True),
        (7, str, "7"),
        ("a", Sku, "a"),
        (["1", 2], list[int], [1, 2]),
        ("1", list[int], [1]),
        ({"a": "1"}, dict, {"a": "1"}),
        (["0", "1"], bool, True),
        (["0"], bool, False),
        ("", bool | None, None),
        ("", list[str] | None, None),
        ("", Any | None, ""),
        ("", Literal["", "a"] | None, ""),
        ("2026-01-31", bytes, "2026-01-31"),
        ("5", Any, "5"),
    ],
)
def test_what_fits(value, ann, given):
    result = fit(value, ann)
    assert (result, type(result)) == (given, type(given))


@pytest.mark.parametrize(
    ("value", "ann"),
    [
        (5.5, int),
        (True, int),
        ("1_000", int),
        ("", int),
        (None, int),
        ("nan", float),
        ("1e999", float),
        (10**400, float),
        (2, bool),
        ([], bool),
        (["1", "x"], bool),
        (True, Level),
        ([], Size),
        ("3", Literal[1, 2]),
        ("x", int | None),
        ({}, str),
        (None, str),
        (5, list[int]),
        (["x"], list[int]),
        ([], dict[str, int]),
    ],
)
def test_what_does_not_fit(value, ann):
    with pytest.raises(ValueError, match="^must be "):
        fit(value, ann)


def test_a_default_of_none_makes_a_parameter_optional():
    ch, _ = boot("on")
    got = []

    @ch.on("find")
    def find(n: int = None, q: str = None, raw=None):  # type: ignore[assignment]
        got.append((n, q, raw))

    for value in (None, ""):
        assert ch.registry.dispatch(Intent(action="find", args={"n": value, "q": value, "raw": value})).ok
    assert got == [(None, None, None), (None, "", "")]


class Price(Enum):
    LOW = Decimal("1.50")


class Limit(Enum):
    UNKNOWN = math.nan
    NONE = math.inf
    HALF = 0.5


def test_the_tool_list_is_json():
    ch, _ = boot("on")

    @ch.on("buy")
    def buy(price: Price, limit: Limit, sizes: list[Size], kind: Literal[b"x", 1, None] = 1): ...

    tools = {tool["name"]: tool for tool in json.loads(json.dumps(tools_from_registry(ch.registry), allow_nan=False))}
    props = tools["buy"]["inputSchema"]["properties"]
    assert props["price"]["enum"] == ["1.50"]
    assert props["sizes"]["items"] == {"enum": ["s", "l"]}
    assert props["kind"]["enum"] == ["b'x'", 1, None]
    assert fit("1.50", Price) is Price.LOW
    assert props["limit"]["enum"] == ["nan", "inf", 0.5]
    assert [fit(sent, Limit) for sent in props["limit"]["enum"]] == list(Limit)


@pytest.mark.parametrize("way", ["on", "on_plain_types", "registry_action"])
def test_agents_are_told_the_same_types(way):
    ch, _ = boot(way)
    (tool,) = tools_from_registry(ch.registry)
    listed = {name: {k: v for k, v in p.items() if k != "description"} for name, p in tool["inputSchema"]["properties"].items()}
    assert listed == _tool_params_from_handler(ch.registry.get("act"))["properties"]
    assert listed == {
        "n": {"type": "integer"},
        "flag": {"type": "boolean"},
        "size": {"enum": ["s", "l"]},
        "maybe": {"type": "integer"},
    }
