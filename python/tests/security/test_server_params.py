"""Only the server fills a ``Principal`` or context parameter of an action (#171)."""

from __future__ import annotations

import functools
import json
from typing import Annotated, Any, Callable, Final, Generic, Literal, NewType, Optional, TypeVar, Union

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from ux_channel import Channel, ChannelConfig, Region, agents
from ux_channel.agent_runtime.tools import tools_from_registry
from ux_channel.devtools.pydantic_actions import pydantic_action
from ux_channel.host.context import ActionContext, Principal
from ux_channel.host.regions import RegionContext

Caller = Principal
New = NewType("New", Principal)
type Alias = Annotated[Principal, "the caller"] | None
type Unclear = "Principal"
type Gone = NotImported  # noqa: F821
type Maybe[X] = X | None
type Tree = dict[str, Tree] | list[Tree] | str
type Forest = dict[str, Forest] | type[ActionContext]
P = TypeVar("P", bound=Principal)
X = TypeVar("X")


class Team(Principal, Generic[X]):
    pass
CLIENT = {"id": "from the client"}
HEAD = {"x-ux-channel": "1"}


class Form(BaseModel):
    n: int = 0
    who: Any = None
    ctx: Any = None


def boot(require_cap=False):
    app = FastAPI()

    def resolve(request, *_a, **_k):
        name = getattr(request, "headers", {}).get("x-user")
        return Principal(id=name) if name else None

    config = ChannelConfig.development(
        secret="server-params-secret-32-bytes!!!!", allow_memory_stores=True, require_cap=require_cap
    )
    ch = Channel.boot(app, config=config, auth_resolver=resolve)
    return ch, TestClient(app)


def post(ch, http, action, fields, user=None):
    """Over HTTP with a Cap. The Cap seals ``args``; what the client adds is in ``form``."""
    cap = ch.mint(action, {}, sub=user)
    return http.post(
        "/ux-channel/action",
        json={"action": action, "args": {}, "form": fields, "cap": cap},
        headers={**HEAD, **({"x-user": user} if user else {})},
    )


# How an app can register an action. Each appends the ``who`` it got to ``seen``.


def _on(ch, seen, ann, name="act"):
    def act(n: int = 0, who=None):
        seen.append(who)

    act.__annotations__["who"] = ann
    ch.on(name)(act)


def _on_async(ch, seen, ann, name="act"):
    async def act(n: int = 0, who=None):
        seen.append(who)

    act.__annotations__["who"] = ann
    ch.on(name)(act)


def _on_with_kwargs(ch, seen, ann, name="act"):
    def act(n: int = 0, who=None, **rest):
        assert "who" not in rest and "ctx" not in rest
        seen.append(who)

    act.__annotations__["who"] = ann
    ch.on(name)(act)


def _registry(ch, seen, ann, name="act"):
    def act(n: int = 0, who=None):
        seen.append(who)

    act.__annotations__["who"] = ann
    ch.registry.action(name)(act)


def _region(ch, seen, ann, name="act"):
    class Box(Region):
        def render(self, ctx):
            return "<i></i>"

        def act(self, n: int = 0, who=None):
            seen.append(who)

        act.__annotations__["who"] = ann
        act = Region.action(name=name)(act)

    ch.use(Box, uid=name)


def _pydantic(ch, seen, ann, name="act"):
    async def act(n=0, who=None, ctx=None):
        seen.append(who)

    act.__annotations__["who"] = ann
    pydantic_action(ch.registry, name, Form)(act)


WAYS = {f.__name__.strip("_"): f for f in (_on, _on_async, _on_with_kwargs, _registry, _region, _pydantic)}
PRINCIPALS = {
    "type": Principal,
    "string": "Principal",
    "alias": "Caller",
    "Optional": Optional[Principal],
    "string Optional": "Optional[Principal]",
    "union": "Principal | None",
    "union with str": Union[str, Principal],
    "Annotated": Annotated[Optional[Principal], "the caller"],
    "string Annotated": "Annotated[Principal, 'the caller']",
    "nested string": Optional["Principal"],
    "NewType": New,
    "type alias": "Alias",
}


@pytest.mark.parametrize("require_cap", [False, True])
@pytest.mark.parametrize("way", WAYS.values(), ids=WAYS)
def test_a_principal_parameter_is_the_caller_or_nobody(way, require_cap):
    (ch, http), wrong = boot(require_cap), []
    for i, (label, ann) in enumerate(PRINCIPALS.items()):
        seen = []
        way(ch, seen, ann, f"act{i}")
        for user in (None, "ann"):
            for fields in ({}, {"who": CLIENT}, {"n": 1, "who": "ann", "ctx": {"principal": CLIENT}}):
                response = post(ch, http, f"act{i}", fields, user)
                want = Principal(id=user) if user else None
                if response.status_code != 200 or seen != [want]:
                    wrong.append((label, user, fields, response.text[:200], list(seen)))
                seen.clear()
    assert not wrong


@pytest.mark.parametrize("way", WAYS.values(), ids=WAYS)
def test_a_context_parameter_comes_from_the_server(way):
    ch, http = boot()
    for i, ann in enumerate([ActionContext, "ActionContext", "Optional[ActionContext]"]):
        seen = []
        way(ch, seen, ann, f"act{i}")
        assert post(ch, http, f"act{i}", {"who": {"principal": CLIENT}}, "ann").status_code == 200
        (ctx,) = seen
        assert isinstance(ctx, ActionContext) and ctx.principal.id == "ann"


@pytest.mark.parametrize("ann", [RegionContext, "RegionContext"], ids=str)
@pytest.mark.parametrize("way", ["on", "on_async", "region"])
def test_a_region_context_parameter_comes_from_the_server(way, ann):
    (ch, http), seen = boot(), []
    WAYS[way](ch, seen, ann)
    assert post(ch, http, "act", {"n": 3, "who": CLIENT}, "ann").status_code == 200
    (ctx,) = seen
    assert isinstance(ctx, RegionContext) and ctx.principal.id == "ann"
    assert dict(ctx.args) == {"n": 3}


def test_a_region_action_gets_ctx_and_principal_by_name():
    (ch, http), seen = boot(), []

    class Box(Region):
        def render(self, ctx):
            return "<i></i>"

        @Region.action(name="act")
        def act(self, ctx, principal=None):
            seen.append((ctx.principal, principal))

    ch.use(Box)
    forged = {"ctx": {"principal": CLIENT}, "principal": CLIENT}
    for user in (None, "ann"):
        assert post(ch, http, "act", forged, user).status_code == 200
        caller = Principal(id=user) if user else None
        assert seen.pop() == (caller, caller)


def test_a_pydantic_action_never_gets_ctx_from_the_client():
    (ch, http), seen = boot(), []

    async def act(n=0, who=None, ctx=None):
        seen.append(ctx)

    pydantic_action(ch.registry, "named", Form)(act)
    assert post(ch, http, "named", {"ctx": {"principal": CLIENT}}, "ann").status_code == 200
    assert seen[0].principal.id == "ann"


@pytest.mark.parametrize("door", ["form", "batch", "websocket", "mcp"])
@pytest.mark.parametrize("way", ["on", "registry", "region"])
def test_the_other_doors_do_not_let_the_client_fill_it(door, way):
    (ch, http), seen = boot(), []
    WAYS[way](ch, seen, "Principal")
    if door == "form":
        body = {"action": "act", "form": {"who": CLIENT}}
        assert http.post("/ux-channel/action", json=body, headers=HEAD).status_code == 200
    elif door == "batch":
        body = {"intents": [{"action": "act", "args": {"who": CLIENT}}]}
        assert http.post("/ux-channel/batch", json=body, headers=HEAD).status_code == 200
    elif door == "websocket":
        with http.websocket_connect("/ux-channel/ws?topics=public.x") as ws:
            ws.send_text(json.dumps({"type": "intent", "action": "act", "args": {"who": CLIENT}}))
            for _ in range(5):
                if seen or json.loads(ws.receive_text()).get("type") == "result":
                    break
    else:
        agents(ch).dispatch("act", {"who": CLIENT})
    assert seen == [None]


@pytest.mark.parametrize("way", WAYS.values(), ids=WAYS)
def test_an_agent_is_not_offered_the_parameter(way):
    ch, _ = boot()
    way(ch, [], "Principal")
    (tool,) = [t for t in tools_from_registry(ch.registry) if t["name"] == "act"]
    assert "who" not in tool["inputSchema"]["properties"]
    listed = json.dumps(agents(ch).mcp_tools(), default=str)
    assert '"act"' in listed and '"who"' not in listed


@pytest.mark.parametrize("ann, says", [("NotImported", "act.*who.*NotImported"), ("Unclear", "alias to 'Principal'"), ("Gone", "who.*NotImported")])
@pytest.mark.parametrize("way", WAYS.values(), ids=WAYS)
def test_an_annotation_that_cannot_be_resolved_fails_at_registration(way, ann, says):
    ch, _ = boot()
    with pytest.raises(TypeError, match=says):
        way(ch, [], ann)
    assert "act" not in ch.registry.names()


@pytest.mark.parametrize("way", ["on", "on_auth", "region"])
def test_a_guest_gives_none_only_when_that_is_the_default(way):
    """Without a default the action needs a caller, and a guest is refused."""
    (ch, http), seen = boot(), []

    class Box(Region):
        def render(self, ctx):
            return "<i></i>"

        @Region.action(name="act")
        def act(self, who: Principal):
            seen.append(who)

    def act(who: Principal):
        seen.append(who)

    ch.use(Box) if way == "region" else ch.on("act", auth=way == "on_auth")(act)
    assert post(ch, http, "act", {"who": CLIENT}).status_code in (400, 401)
    assert seen == []
    assert post(ch, http, "act", {"who": CLIENT}, "ann").status_code == 200
    assert seen == [Principal(id="ann")]


# Not a list of all: whatever the form, a server type in it is not left to the client.
@pytest.mark.parametrize("way", WAYS.values(), ids=WAYS)
@pytest.mark.parametrize(
    "ann",
    ["Maybe[Principal]", "P", "Team[int] | None", Final[Principal], "Callable[[int, list[RegionContext]], None]", "Forest"],
    ids=str,
)
def test_a_server_type_in_an_unknown_form_fails_at_registration(way, ann):
    ch, _ = boot()
    with pytest.raises(TypeError, match="'who' is refused: it has .* only the server fills"):
        way(ch, [], ann)
    assert "act" not in ch.registry.names()


def test_other_annotations_stay_the_clients():
    ch, http = boot()
    fine = ["Maybe[int]", "X", "Tree", "Literal['Principal']", "Annotated[str, 'Principal', Principal]", "Callable[..., int]"]
    for i, ann in enumerate(fine):
        seen = []
        _registry(ch, seen, ann, f"act{i}")
        assert post(ch, http, f"act{i}", {"who": "Principal"}).status_code == 200, ann
        assert seen == ["Principal"]


def test_a_signature_is_read_at_registration_and_belongs_to_its_handler(monkeypatch):
    (ch, http), seen = boot(), []
    _registry(ch, seen, "Optional[Principal]")
    with monkeypatch.context() as patch:
        patch.setattr("ux_channel.host.context.get_type_hints", None)
        assert post(ch, http, "act", {"who": CLIENT}, "ann").status_code == 200

    def other(n=0, boss: Principal | None = None, who=None):
        seen.append((boss, who))

    # As when a dispatch has read one of the two while the action is replaced.
    ch.registry._actions["act"] = other
    assert post(ch, http, "act", {"who": "me", "boss": CLIENT}, "ann").status_code == 200
    assert seen == [Principal(id="ann"), (Principal(id="ann"), "me")]


@pytest.mark.parametrize("way", ["on", "registry", "region"])
def test_a_field_without_a_parameter_is_named_in_the_debug_log(way, caplog):
    ch, http = boot()
    WAYS[way](ch, [], int)
    with caplog.at_level("DEBUG", logger="ux_channel.host.registry"):
        assert post(ch, http, "act", {"n": 1, "m\n": 5}).status_code == 200
    assert "no parameter for ['m\\n']" in caplog.text


def test_a_partial_of_a_decorated_function_is_seen_through():
    (ch, http), seen = boot(), []

    def act(prefix, who: Principal | None = None):
        seen.append(who)

    ch.on("act")(functools.partial(functools.wraps(act)(lambda *a, **k: act(*a, **k)), "x"))
    assert post(ch, http, "act", {"who": CLIENT}, "ann").status_code == 200
    assert seen == [Principal(id="ann")]


def test_ctx_and_principal_need_no_annotation_that_resolves():
    """They are the server's by name, so a type imported only for type checkers is fine."""
    (ch, http), seen = boot(), []

    @ch.on("act")
    def act(ctx: OnlyForTypeCheckers, principal: OnlyForTypeCheckers = None):  # noqa: F821
        seen.append(ctx.principal)

    assert post(ch, http, "act", {}, "ann").status_code == 200
    assert seen == [Principal(id="ann")]
