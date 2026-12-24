"""An ActionPolicy holds where the action runs: for every Cap, on every transport (#104)."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig, Intent, Principal, agents
from ux_channel.agent_runtime import AgentPolicy, AgentRunner, AgentSession
from ux_channel.devtools.audit import attach_audit
from ux_channel.devtools.enterprise import ActionPolicy, AuditLog, attach_enterprise
from ux_channel.host.region_component import Region
from ux_channel.host.ssr_state import ssr_state
from ux_channel.security.attenuate import attenuate
from ux_channel.transport.batch import dispatch_batch
from ux_channel.workplace import workplace
from ux_channel_ux_dom.tree import attenuate_control

SECRET = "action-policy-dispatch-secret-32bytes!!"
ARGS = {"sku": "X"}
WRITER = Principal.of("ann", scopes=("orders:write",))
READER = Principal.of("ann", scopes=("orders:read", "orders:write:own", "add_line"))
WRITE = ActionPolicy(scopes=("orders:write",))


class Orders(Region):
    uid = "orders"

    def render(self, ctx):
        return "<ul></ul>"

    @Region.action
    def add(self, sku: str):
        self.ch.ran.append(sku)


def make(cek="require", **config):
    app = FastAPI()
    cfg = ChannelConfig.development(
        secret=SECRET,
        allow_memory_stores=True,
        cek=cek,
        **{"require_cap": True, "require_channel_header": False, **config},
    )
    ch = Channel.boot(app, config=cfg)
    ch.app, ch.ran = app, []

    def add_line(sku: str = ""):
        ch.ran.append(sku)
        return ch.done()

    ch.registry.register("add_line", add_line)
    ch.registry.register("kv.write", lambda key: add_line(key))
    ch.orders = Orders(ch).mount()
    return ch


@pytest.fixture(params=["require", "off"])
def ch(request):
    return make(request.param)


def run(ch, cap, principal=None, action="add_line", args=ARGS):
    return ch.registry.dispatch(Intent(action=action, args=args, cap=cap), principal=principal)


def refused(result, code):
    return not result.ok and result.error.code == code


def _cap(attrs):
    return attrs.as_dict()["data-channel-cap"]


def _child(ch, once=False):
    parent = ch.registry._caps.mint("add_line", ARGS, once=once)
    return attenuate_control(ch, "add_line", parent_cap=parent, trust_sku="X")["data_channel_cap"]


def _root(ch):
    return attenuate(ch.registry._caps, "add_line", ARGS)


def _tool_cap(ch):
    (tool,) = agents(ch).tools_for(include=["add_line"])
    return tool["cap"]


# Each door: how the Cap is made, the action and the args it seals.
DOORS = {
    "ch.mint": (lambda ch: ch.mint("add_line", ARGS), "add_line", ARGS),
    "ch.control": (lambda ch: _cap(ch.control("add_line", trust=ARGS)), "add_line", ARGS),
    "registry.mint": (lambda ch: ch.registry.mint("add_line", ARGS), "add_line", ARGS),
    "mint_loose": (lambda ch: ch.registry.mint_loose("add_line"), "add_line", {}),
    "Cap service": (lambda ch: ch.registry._caps.mint("add_line", ARGS), "add_line", ARGS),
    "state.bind": (lambda ch: ssr_state(ch).bind("add_line", trust=ARGS)["data_channel_cap"], "add_line", ARGS),
    "region.control": (lambda ch: _cap(ch.orders.control("add", trust=ARGS)), "orders.add", ARGS),
    "continuation": (
        lambda ch: ch.enhance.mint_continuation(event="e", action="add_line", args=ARGS).cap,
        "add_line",
        ARGS,
    ),
    "attenuate root": (_root, "add_line", ARGS),
    "attenuate child": (_child, "add_line", ARGS),
    "tools_for": (_tool_cap, "add_line", {}),
    # A room Cap signs the scope as extra["claim_scopes"]. It is no grant: the caller must hold it.
    "Workplace.control": (
        lambda ch: _cap(
            workplace(ch, ticket={"room": "pos", "peer_id": "ann", "scopes": ["*"]})
            .control("add_line", trust=ARGS, scopes=["add_line", "orders:write"])
        ),
        "add_line",
        ARGS,
    ),
}


# --- scopes: every Cap


@pytest.mark.parametrize("policy_first", [True, False], ids=["policy-first", "cap-first"])
@pytest.mark.parametrize("door", DOORS)
def test_scope_is_checked_for_every_cap(ch, door, policy_first):
    mint, action, args = DOORS[door]
    caps = [] if policy_first else [mint(ch), mint(ch), mint(ch)]
    ch.policies.set(action, WRITE)
    caps = caps or [mint(ch), mint(ch), mint(ch)]
    assert refused(run(ch, caps[0], None, action, args), "unauthorized")
    assert refused(run(ch, caps[1], READER, action, args), "forbidden")
    assert ch.ran == []
    assert run(ch, caps[2], WRITER, action, args).ok
    assert len(ch.ran) == 1


def test_scope_is_not_a_resource_selector(ch):
    """A kv key with the scope's name grants nothing, and the Cap carries no policy scope."""
    ch.policies.set("kv.write", WRITE)
    args = {"key": "orders:write"}
    cap = ch.mint("kv.write", args)
    assert not ch.registry._caps.verify(cap, "kv.write", args).get("scopes")
    assert refused(run(ch, cap, READER, "kv.write", args), "forbidden")
    assert run(ch, ch.mint("kv.write", args), WRITER, "kv.write", args).ok


def test_every_scope_is_needed_and_star_has_all(ch):
    ch.policies.set("add_line", ActionPolicy(scopes=("orders:write", "pay")))
    assert refused(run(ch, ch.mint("add_line", ARGS), WRITER), "forbidden")
    both = Principal.of("ann", scopes=("pay", "orders:write"))
    assert run(ch, ch.mint("add_line", ARGS), both).ok
    assert run(ch, ch.mint("add_line", ARGS), Principal.of("root", scopes=("*",))).ok


# --- scopes: every dispatch path


def _over_http(ch, cap):
    body = {"v": "1", "action": "add_line", "args": ARGS, "cap": cap}
    return TestClient(ch.app).post("/ux-channel/action", json=body).json()


def _over_http_batch(ch, cap):
    body = {"intents": [{"v": "1", "action": "add_line", "args": ARGS, "cap": cap}]}
    return TestClient(ch.app).post("/ux-channel/batch", json=body).json()["batch"][0]


def _over_ws(ch, cap):
    with TestClient(ch.app).websocket_connect("/ux-channel/ws") as ws:
        ws.send_json({"type": "intent", "v": "1", "action": "add_line", "args": ARGS, "cap": cap})
        while (msg := ws.receive_json())["type"] != "result":
            pass
    return msg.get("result", msg)


def _sync(ch, cap):
    return run(ch, cap).to_dict()


def _async(ch, cap):
    intent = Intent(action="add_line", args=ARGS, cap=cap)
    return asyncio.run(ch.registry.async_dispatch(intent)).to_dict()


def _batch(ch, cap):
    (item,) = dispatch_batch(ch.registry, [{"action": "add_line", "args": ARGS, "cap": cap}])["batch"]
    return item


@pytest.mark.parametrize("send", [_sync, _async, _batch, _over_http, _over_http_batch, _over_ws])
def test_scope_is_checked_on_every_transport(ch, send):
    who = [READER]
    ch.registry.auth_resolver = lambda _request: who[0]
    ch.policies.set("add_line", WRITE)
    out = send(ch, ch.control("add_line", trust=ARGS).as_dict()["data-channel-cap"])
    assert out["ok"] is False and out["error"]["code"] == "forbidden", out
    assert ch.ran == []
    who[0] = WRITER
    assert send(ch, ch.control("add_line", trust=ARGS).as_dict()["data-channel-cap"])["ok"]
    assert ch.ran == ["X"]


def _runner(ch, principal):
    policy = AgentPolicy.development("add_line", "slow")
    return AgentRunner(ch.registry, AgentSession("bot", policy, principal=principal))


@pytest.mark.parametrize("sync", [True, False])
def test_scope_is_checked_for_agents(ch, sync):
    ch.policies.set("add_line", WRITE)

    def results(principal):
        call = {"name": "add_line", "arguments": ARGS}
        ag, runner = agents(ch), _runner(ch, principal)
        if sync:
            return [ag.dispatch("add_line", ARGS, principal=principal), runner.call_tool(call)]

        async def both():
            first = await ag.async_dispatch("add_line", ARGS, principal=principal)
            return [first, await runner.call_tool_async(call)]

        return asyncio.run(both())

    assert all(refused(r, "forbidden") for r in results(READER)) and ch.ran == []
    assert all(r.ok for r in results(WRITER)) and ch.ran == ["X", "X"]


def test_a_running_agent_does_not_lend_its_principal(ch):
    """The runner used to swap the shared auth_resolver while its call ran."""

    async def main():
        started, release = asyncio.Event(), asyncio.Event()

        async def slow():
            started.set()
            await release.wait()

        ch.registry.register("slow", slow)
        ch.registry.auth_resolver = lambda _request: READER
        ch.policies.set("add_line", WRITE)
        cap = ch.mint("add_line", ARGS)
        call = asyncio.create_task(_runner(ch, WRITER).call_tool_async({"name": "slow"}))
        await started.wait()
        other = await ch.registry.async_dispatch(Intent(action="add_line", args=ARGS, cap=cap))
        release.set()
        assert (await call).ok
        return other

    assert refused(asyncio.run(main()), "forbidden") and ch.ran == []


# --- once


@pytest.mark.parametrize("door", [d for d in DOORS if not d.startswith(("attenuate", "Cap "))])
def test_policy_once_makes_every_minted_cap_single_use(ch, door):
    mint, action, args = DOORS[door]
    ch.policies.set(action, ActionPolicy(once=True))
    cap = mint(ch)
    first, second = run(ch, cap, WRITER, action, args), run(ch, cap, WRITER, action, args)
    assert first.ok and refused(second, "unauthorized")
    assert len(ch.ran) == 1


def test_policy_once_refuses_a_reusable_cap(ch):
    caps = [ch.mint("add_line", ARGS), _root(ch), _child(ch)]
    ch.policies.set("add_line", ActionPolicy(once=True))
    assert all(refused(run(ch, cap), "unauthorized") for cap in [*caps, _child(ch)])
    assert ch.ran == []
    assert run(ch, ch.mint("add_line", ARGS, once=False)).ok
    assert run(ch, _child(ch, once=True)).ok


@pytest.mark.parametrize("cek", ["require", "off"])
def test_policy_once_needs_a_cap_on_an_open_registry(cek):
    ch = make(cek, require_cap=False)
    assert run(ch, None).ok
    ch.policies.set("add_line", ActionPolicy(once=True))
    assert refused(run(ch, None), "unauthorized") and ch.ran == ["X"]


# --- roles and audit


def test_policy_roles_are_checked_without_ch_on(ch):
    ch.policies.set("add_line", ActionPolicy(roles=("admin", "finance")))
    cap = ch.mint("add_line", ARGS)
    assert refused(run(ch, cap), "unauthorized")
    assert refused(run(ch, cap, Principal.of("bob", roles=["buyer"])), "forbidden")
    assert ch.ran == []
    assert run(ch, cap, Principal.of("bob", roles=["finance"])).ok


def test_policy_audit_records_each_run(ch):
    async def pay():
        return ch.done()

    ch.registry.register("pay", pay)
    ch.registry.register("broken", lambda: 1 / 0)
    for action in ("add_line", "pay", "broken"):
        ch.policies.set(action, ActionPolicy(audit=True))
    assert run(ch, ch.mint("add_line", ARGS), WRITER).ok
    for action in ("pay", "broken"):
        intent = Intent(action=action, args={}, cap=ch.mint(action))
        asyncio.run(ch.registry.async_dispatch(intent, principal=WRITER))
    assert refused(run(ch, "forged", WRITER), "unauthorized")
    assert [(e.action, e.actor) for e in ch.audit_log.list()] == [("add_line", "ann"), ("pay", "ann")]


def test_audited_action_still_works_with_attach_audit(ch):
    """attach_audit rebinds ch.audit; the action used to fail after it had run."""
    ch.on("Pay.go", audit=True)(lambda: ch.done())
    attach_audit(ch)
    assert run(ch, ch.mint("Pay.go"), WRITER, "Pay.go", {}).ok
    assert [e.actor for e in ch.audit_log.list(action="Pay.go")] == ["ann"]


def test_a_swapped_audit_log_gets_the_events(ch):
    class Siem:
        got = []

        def emit(self, action, **detail):
            self.got.append(action)

    ch.audit_log = Siem()
    ch.policies.set("add_line", ActionPolicy(audit=True))
    assert run(ch, ch.mint("add_line", ARGS)).ok
    assert Siem.got == ["add_line"]


@pytest.mark.parametrize("retain", [0, 2])
def test_audit_log_keeps_at_most_retain_events(retain):
    log = AuditLog(retain=retain)
    for n in range(5):
        log.emit(f"a{n}")
    assert [e.action for e in log.list()] == ["a0", "a1", "a2", "a3", "a4"][5 - retain :]


# --- @ch.on and policies.set add up, and nothing drops them


def test_set_policy_adds_to_the_one_from_ch_on(ch):
    ch.on("Pay.go", once=True, roles=["admin"])(lambda: ch.done())
    ch.policies.set("Pay.go", WRITE)
    attach_enterprise(ch)

    def pay(principal, cap=None):
        return run(ch, cap or ch.mint("Pay.go"), principal, "Pay.go", {})

    admin = Principal(id="a", scopes=("orders:write",), claims={"roles": ["admin"]})
    assert refused(pay(Principal(id="a", claims={"roles": ["admin"]})), "forbidden")
    assert refused(pay(WRITER), "forbidden")
    assert refused(pay(admin, ch.registry._caps.mint("Pay.go", {})), "unauthorized")
    assert pay(admin).ok


def test_policy_survives_remount_and_replace(ch):
    ch.policies.set("orders.add", WRITE)
    Orders(ch).mount()
    ch.registry.replace("orders.add", lambda sku: ch.ran.append(sku))
    cap = ch.mint("orders.add", ARGS)
    assert refused(run(ch, cap, READER, "orders.add"), "forbidden") and ch.ran == []


# --- a policy that cannot be checked is refused


@pytest.mark.parametrize("field", ["roles", "scopes"])
@pytest.mark.parametrize("value", ["admin", [""], [" "], [1], [None], None])
def test_malformed_names_are_refused(ch, field, value):
    with pytest.raises(TypeError):
        ActionPolicy(**{field: value})


def test_a_role_string_is_refused_at_registration(ch):
    """roles="admin" used to become the roles a, d, m, i, n."""
    with pytest.raises(TypeError, match="roles"):
        ch.on("Pay.go", roles="admin")(lambda: ch.done())

    class Bad(Orders):
        uid = "bad"
        add = Region.action(roles="admin")(lambda self: None)

    with pytest.raises(TypeError, match="roles"):
        Bad(ch).mount()
    assert ch.registry.get("Pay.go") is ch.registry.get("bad.add") is None


def test_unknown_action_and_wrong_type_are_refused(ch):
    with pytest.raises(ValueError, match="add_lin"):
        ch.policies.set("add_lin", WRITE)
    for policy in ({"scopes": ["x"]}, None):
        with pytest.raises(TypeError, match="ActionPolicy"):
            ch.policies.set("add_line", policy)
    with pytest.raises(TypeError, match="ActionPolicy"):
        ch.registry.register("other", lambda: None, policy={"scopes": ["x"]})
    assert ch.registry.get("other") is None


def test_scopes_given_as_one_string_are_one_scope():
    """A substring or a letter of the string is not a scope."""
    for who in (Principal(id="a", scopes="orders:*"), Principal.of("a", scopes="orders:*")):
        assert who.scopes == ("orders:*",)
        assert not who.has_scope("orders") and not who.has_scope("anything")
    assert not Principal(id="a", claims={"roles": "administrator"}).has_role("admin")
