"""An @agent_tool mark holds however the action is registered, and for calls too (#116)."""

from __future__ import annotations

import asyncio
import functools
import importlib.util
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from ux_channel import Channel, ChannelConfig, Principal, Region, state
from ux_channel.agent_runtime import AgentPolicy, AgentRunner, AgentSession, agent_tool
from ux_channel.agent_runtime.tools import tool_meta
from ux_channel.devtools.pydantic_actions import pydantic_action

PAY = {"dangerous": True, "tags": ("vertical:pos",)}
HEAD = {"authorization": "Bearer agent-token"}
NAME = "pay"


def _outside(ch, ran, asynchronous):
    agent_tool("Pay", **PAY)(ch.on(NAME)(_handler(ran, asynchronous)))


def _inside(ch, ran, asynchronous):
    ch.on(NAME)(agent_tool("Pay", **PAY)(_handler(ran, asynchronous)))


def _signed_in(ch, ran, asynchronous):
    ch.on(NAME, auth=True, audit=True)(agent_tool("Pay", **PAY)(_handler(ran, asynchronous)))


def _state(ch, ran, asynchronous):
    state(ch).action(name=NAME)(agent_tool("Pay", **PAY)(_handler(ran, asynchronous)))


def _registry(ch, ran, asynchronous):
    ch.registry.action(NAME)(agent_tool("Pay", **PAY)(_handler(ran, asynchronous)))


def _own_decorator(ch, ran, asynchronous):
    fn = agent_tool("Pay", **PAY)(_handler(ran, asynchronous))

    @functools.wraps(fn)
    def traced(*args, **kwargs):
        return fn(*args, **kwargs)

    if asynchronous:
        pytest.skip("covered by the sync case")
    ch.on(NAME)(traced)


def _partial(register):
    def through(ch, ran, asynchronous):
        fn = agent_tool("Pay", **PAY)(_handler(ran, asynchronous))
        register(ch)(functools.partial(functools.partial(fn)))

    return through


def _safe_wrapper(ch, ran, asynchronous):
    fn = agent_tool("Pay", **PAY)(_handler(ran, asynchronous))

    @agent_tool("Pay, traced")
    @functools.wraps(fn)
    def traced():
        return fn()

    if asynchronous:
        pytest.skip("covered by the sync case")
    ch.on(NAME)(traced)


def _two_names(ch, ran, asynchronous):
    fn = _handler(ran, asynchronous)
    ch.on(NAME)(agent_tool("Pay", **PAY)(fn))
    ch.on("other")(agent_tool("Other")(fn))


class _Nothing(BaseModel):
    pass


def _pydantic_inside(ch, ran, asynchronous):
    pydantic_action(ch.registry, NAME, _Nothing)(
        agent_tool("Pay", **PAY)(_handler(ran, asynchronous))
    )


def _pydantic_outside(ch, ran, asynchronous):
    agent_tool("Pay", **PAY)(
        pydantic_action(ch.registry, NAME, _Nothing)(_handler(ran, asynchronous))
    )


def _region(order):
    def register(ch, ran, asynchronous):
        method = _method(ran, asynchronous)
        for deco in order:
            method = deco(method)

        class Till(Region):
            uid = "till"
            pay = method

            def render(self, ctx):
                return "<b>till</b>"

        Till(ch).mount()

    return register


def _handler(ran, asynchronous):
    def pay():
        ran.append(NAME)

    async def pay_async():
        ran.append(NAME)

    return pay_async if asynchronous else pay


def _method(ran, asynchronous):
    if asynchronous:
        pytest.skip("a Region method is called synchronously")

    def pay(self):
        ran.append(NAME)

    return pay


_mark, _act = agent_tool("Pay", **PAY), Region.action(name=NAME)
REGISTER = {
    "ch.on over the mark": _inside,
    "the mark over ch.on": _outside,
    "ch.on(auth=True)": _signed_in,
    "state action": _state,
    "registry.action": _registry,
    "own decorator": _own_decorator,
    "ch.on over partials": _partial(lambda ch: ch.on(NAME)),
    "registry.register of partials": _partial(lambda ch: ch.registry.action(NAME)),
    "a safe mark on a wrapper": _safe_wrapper,
    "a safe mark for a second name": _two_names,
    "pydantic_action over the mark": _pydantic_inside,
    "the mark over pydantic_action": _pydantic_outside,
    "Region.action over the mark": _region([_mark, _act]),
    "the mark over Region.action": _region([_act, _mark]),
}


def boot(allow, **config):
    app = FastAPI()
    config = ChannelConfig.development(
        secret="agent-tool-mark-secret-key-32bytes!!",
        allow_memory_stores=True,
        mount_agent_mcp=True,
        agent_token="agent-token",
        agent_principal=Principal(id="bot"),
        rate_limit_per_minute=0,
        **config,
    )
    ch = Channel.boot(app, config=config)
    ch.client = TestClient(app)
    ch.agent_policy = app.state.uid_agent_policy = AgentPolicy.production(allow=allow)
    return ch


def listed(ch):
    tools = ch.client.get("/ux-channel/mcp/tools", headers=HEAD).json()["tools"]
    return {t["name"]: t["annotations"]["destructiveHint"] for t in tools}


def _http(ch, name, **kw):
    r = ch.client.post("/ux-channel/mcp/tools/call", headers=HEAD, json={"name": name, **kw})
    return r.json()["structuredContent"]


def _rpc(ch, name, **kw):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, **kw}}
    r = ch.client.post("/ux-channel/mcp/rpc", headers=HEAD, json=body)
    return r.json()["result"]["structuredContent"]


def _runner(ch, name, **kw):
    return AgentRunner(ch.registry, AgentSession("bot", ch.agent_policy)).call_tool(
        {"name": name, **kw}
    ).to_dict()


def _runner_async(ch, name, **kw):
    runner = AgentRunner(ch.registry, AgentSession("bot", ch.agent_policy))
    return asyncio.run(runner.call_tool_async({"name": name, **kw})).to_dict()


CALLS = [_http, _rpc, _runner, _runner_async]


@pytest.mark.parametrize("asynchronous", [False, True], ids=["def", "async def"])
@pytest.mark.parametrize("register", REGISTER.values(), ids=list(REGISTER))
@pytest.mark.parametrize("call", CALLS)
def test_a_dangerous_tool_asks_first(call, register, asynchronous):
    ch, ran = boot([NAME]), []
    register(ch, ran, asynchronous)
    out = call(ch, NAME)
    assert (out["ok"], out["error"]["code"], ran) == (False, "confirmation_required", [])
    assert listed(ch) == {NAME: True}


@pytest.mark.parametrize("register", REGISTER.values(), ids=list(REGISTER))
def test_a_confirmed_call_runs(register):
    ch, ran = boot([NAME]), []
    register(ch, ran, False)
    runner = AgentRunner(ch.registry, AgentSession("bot", ch.agent_policy))
    token = runner.call_tool({"name": NAME}).meta["confirm_token"]
    out = asyncio.run(runner.call_tool_async({"name": NAME, "confirmation": token}))
    assert out.ok, out.error
    assert ran == [NAME]


# --- the list and the call use one rule


def shop(**config):
    """One action of each kind; the policy allows all but ``denied``."""
    ch = boot(["pos", "lab", "plain", "hidden"], **config)
    ch.ran = []

    def handler(name):
        def fn():
            ch.ran.append(name)

        return fn

    def forgets_the_mark(fn):
        return lambda: fn()

    for name in ("pos", "lab", "denied"):
        ch.registry.register(name, agent_tool(name, tags=(f"vertical:{name}",))(handler(name)))
    ch.registry.register("plain", handler("plain"))
    ch.registry.register("hidden", forgets_the_mark(agent_tool("hidden")(handler("hidden"))))
    return ch


@pytest.mark.parametrize("call", [_http, _rpc])
@pytest.mark.parametrize(
    "verticals, offered", [((), {"pos", "lab"}), (("pos",), {"pos"}), (("none",), set())]
)
def test_only_a_listed_tool_can_be_called(call, verticals, offered):
    ch = shop(mcp_verticals=verticals)
    assert set(listed(ch)) == offered
    for name in ("pos", "lab", "plain", "hidden", "denied"):
        out = call(ch, name)
        assert out["ok"] is (name in offered)
        if name not in offered:
            assert out["error"]["code"] == "forbidden"
    assert set(ch.ran) == offered


def test_the_runner_takes_the_same_filters():
    ch = shop()
    runner = AgentRunner(ch.registry, AgentSession("bot", ch.agent_policy))
    for filters in ({}, {"only_marked": True}, {"verticals": ("lab",)}):
        offered = {t["name"] for t in runner.list_tools(**filters)}
        ran = {n for n in ch.registry.names() if runner.call_tool({"name": n}, **filters).ok}
        assert ran == offered, filters


def test_the_example_from_the_docs(monkeypatch):
    """examples/mcp_verticals registers with ``@ch.on`` over ``@agent_tool``."""
    # A copy of its own: the module signs room tickets when it loads, and a later test
    # that imports it must not get ones that ran out during the suite.
    path = Path(__file__).parents[2] / "examples" / "mcp_verticals" / "app.py"
    spec = importlib.util.spec_from_file_location("mcp_verticals_copy", path)
    example = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(example)

    assert min(r.claim.expires_at for r in (example.POS, example.LAB)) > time.time() + 3600

    # Its policy also names the dangerous tools; the mark alone must be enough.
    names = ["pos_add_line", "pos_pay", "pos_queue_add", "pos_drain", "lab_read", "lab_flash"]
    monkeypatch.setattr(
        example.app.state, "uid_agent_policy", AgentPolicy.production(allow=names), raising=False
    )
    example.ch.client = TestClient(example.app)
    monkeypatch.setitem(HEAD, "authorization", f"Bearer {example.AGENT_TOKEN}")
    dangerous = {name for name, asks in listed(example.ch).items() if asks}
    assert set(listed(example.ch)) == set(names)
    assert dangerous == {"pos_pay", "pos_drain", "lab_flash"}
    for name in dangerous:
        assert _http(example.ch, name)["error"]["code"] == "confirmation_required"


@pytest.mark.parametrize("register", [lambda ch: ch.on, lambda ch: lambda n: state(ch).action(name=n)])
@pytest.mark.parametrize("first", ["safe", "dangerous"])
def test_a_function_marked_dangerous_asks_under_every_name(register, first):
    """``state(ch).action`` copies the mark into its wrapper, so the safe name kept the old one."""
    ch, fn = boot(["safe", "dangerous"]), _handler([], False)
    for name in sorted(["safe", "dangerous"], key=lambda n: n != first):
        register(ch)(name)(agent_tool(name, dangerous=name == "dangerous")(fn))
    assert listed(ch) == {"safe": True, "dangerous": True}


def test_a_partial_with_the_name_of_a_safe_tool_stays_dangerous():
    """The partial runs ``func``; ``update_wrapper`` points its ``__wrapped__`` elsewhere."""
    pay = agent_tool("Pay", **PAY)(_handler([], False))
    look = agent_tool("Look")(_handler([], False))
    assert tool_meta(functools.update_wrapper(functools.partial(pay), look)).dangerous


def _counted(steps):
    """A walk that never ends fails here instead of hanging."""
    steps.append(1)
    assert len(steps) < 100, "walks in a circle"


class _Partial(functools.partial):
    @property
    def func(self):
        _counted(self.__dict__.setdefault("steps", []))
        return super().func


class _OwnWrapper:
    def __init__(self, fn):
        self.steps, self.__ux_tool__ = [], getattr(fn, "__ux_tool__", None)

    @property
    def __wrapped__(self):
        _counted(self.steps)
        return self


def _swapped(fn):
    return functools.update_wrapper(fn, _Partial(fn))


@pytest.mark.parametrize("broken", [_swapped, _OwnWrapper])
def test_a_wrapper_chain_that_goes_in_a_circle_ends(broken):
    assert tool_meta(broken(_handler([], False))) is None
    assert tool_meta(broken(agent_tool("Pay", **PAY)(_handler([], False)))).dangerous
