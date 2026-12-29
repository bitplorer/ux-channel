"""An agent, a page and a visitor get only what was granted to them."""

from __future__ import annotations

import asyncio

import pytest

from ux_channel import Channel
from ux_channel.agent_runtime import AgentPolicy, AgentRunner, AgentSession, ToolCall, agent_tool
from ux_channel.host.context import Principal
from ux_channel.security.tree_cap import TreeCapError, TreeEnvelope, validate_control
from ux_channel_ux_dom import compile_capability_tree, nest_page


@pytest.fixture
def ch():
    return Channel.boot(secret="only-what-was-granted-key-32-bytes!!")


@pytest.mark.parametrize(
    ("principal", "ok"),
    [
        (None, False),
        (Principal(id="ann", scopes=("other",)), False),
        (Principal(id="ann", scopes=("shop",)), True),
    ],
)
def test_required_scopes_hold_without_a_principal(ch, principal, ok):
    ran = []

    @ch.registry.action("read")
    @agent_tool("Read", read_only=True)
    def read():
        ran.append(1)
        return ch.done()

    policy = AgentPolicy.production(allow=["read"], required_scopes=("shop",))
    session = AgentSession(agent_id="bot", policy=policy)
    session.principal = principal
    out = asyncio.run(AgentRunner(ch.registry, session).call_tool_async(ToolCall(name="read", arguments={})))
    assert bool(ran) is ok
    if not ok:
        assert out.error.code == "forbidden"


def test_a_development_policy_allows_everything_only_when_told():
    computed: list[str] = []
    assert not AgentPolicy.development(*computed).allows("pay")
    assert AgentPolicy.development(allow_all=True).allows("pay")
    named = AgentPolicy.development("read")
    assert named.allows("read") and not named.allows("pay")


@pytest.mark.parametrize("principal", [None, Principal(id=""), object()])
def test_a_flash_for_an_unknown_visitor_is_not_kept(ch, principal):
    kept = []

    class Store:
        def set(self, key, value):
            kept.append(key)

    ctx = ch.regions.context(principal=principal)
    ctx.state = Store()
    ctx.flash("Saved")
    assert kept == []

    ctx = ch.regions.context(principal=Principal(id="ann"))
    ctx.state = Store()
    ctx.flash("Saved")
    assert kept == ["flash:ann/app.flash"]


def test_an_envelope_allows_the_granted_scope_and_what_is_under_it():
    env = TreeEnvelope(scopes=frozenset({"pay.execute"}))
    validate_control(env, action="pay.execute")
    validate_control(env, action="pay.execute.now")
    for wider in ("pay", "pay.refund", "pay.executed"):
        with pytest.raises(TreeCapError):
            validate_control(env, action=wider)


def test_a_declared_scope_can_only_restrict_a_control():
    def page(action, scope):
        return {"tag": "button", "control": {"action": action, "scope": scope}}

    compile_capability_tree(page("pay", "pay.execute"), scopes=["pay"])
    for action, scope in [("pay", "admin"), ("admin", "pay")]:
        with pytest.raises(TreeCapError):
            compile_capability_tree(page(action, scope), scopes=["pay"])
        with pytest.raises(TreeCapError):
            validate_control(nest_page(scopes=["pay"]), action=action, scope=scope)


def test_an_envelope_keeps_its_own_trust_values():
    trust = {"order_id": "9"}
    page = nest_page(scopes=["pay"], trust=trust)
    trust["order_id"] = "10"
    validate_control(page, action="pay", trust={"order_id": "9"})
