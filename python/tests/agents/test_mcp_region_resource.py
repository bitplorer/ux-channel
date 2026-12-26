"""``uid://region/<uid>`` over HTTP: a region is painted for the agent itself (#224)."""

from __future__ import annotations

import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig, Principal, state
from ux_channel.agent_runtime import agent_tool
from ux_channel.components.primitive import region_button
from ux_channel.host.ssr_state import reading_as
from ux_channel.mcp.adapter import McpToolAdapter
from ux_channel.protocol.errors import ActionError
from ux_channel.render.kit import demo_button, demo_form

SECRET = "mcp-region-resource-secret-32-bytes!"
TOKEN = {"authorization": "Bearer agent-token"}
BOT = Principal(
    id="till-bot", scopes=("orders:read", "pos"), claims={"roles": ["cashier"], "tenant_id": "t1"}
)
ANN = Principal(id="ann", claims={"tenant_id": "t9", "room_id": "r1"})
OPEN = ("orders", "note", "room", "maybe", "staff", "closed", "broken", "gone", "write", "buttons")


@pytest.fixture
def ch():
    app = FastAPI()
    config = ChannelConfig.development(
        secret=SECRET,
        allow_memory_stores=True,
        mount_agent_mcp=True,
        rate_limit_per_minute=0,
        agent_token="agent-token",
        agent_principal=BOT,
        agent_rooms=("desk",),
        mcp_resource_regions=OPEN,
    )
    ch = Channel.boot(app, config=config)
    ch.client = TestClient(app, raise_server_exceptions=False)
    note = state(ch).session("note", "no note")

    @ch.region("orders")
    def orders(ctx):
        return f"{ctx.subject} of {ctx.key('tenant_id')} as {ctx.principal.scopes}"

    @ch.region("note")
    def note_view(ctx):
        return note()

    @ch.region("room")
    def room(ctx):
        return "room " + ctx.scope["room_id"]

    @ch.region("maybe")
    def maybe(ctx):
        return "room " + ctx.key("room_id", "none")

    @ch.region("staff")
    def staff(ctx):
        if not ctx.principal.has_role("manager"):
            raise ActionError("forbidden", "managers only")
        return "secret"

    @ch.region("closed")
    def closed(ctx):
        raise ActionError("validation", "the till is closed")

    @ch.region("broken")
    def broken(ctx):
        raise ch.fault

    @ch.registry.action("refund")
    @agent_tool("refund", dangerous=True)
    def refund():
        ch.refunds += 1
        return ch.done()

    @ch.region("buttons")
    def buttons(ctx):
        rows = [ch.control(refund), ch.control(refund, sub="ann"), ch.control(refund, sub=ctx.subject)]
        extra = demo_button(ch, "x", refund) + demo_form(ch, refund) + region_button(ch.registry, "x", "refund")
        return "".join(f"<button {row}>x</button>" for row in rows) + extra

    @ch.region("write")
    def write(ctx):
        note.set("painted")
        return "written"

    @ch.region("hidden")
    def hidden(ctx):
        return "not for agents"

    @ch.on("save")
    def save(ctx, text: str):
        note.set(text)
        return ch.done()

    return ch


def read(ch, uid, head=TOKEN):
    r = ch.client.get(
        "/ux-channel/mcp/resources/read", headers=head, params={"uri": f"uid://region/{uid}"}
    )
    return r.status_code, r.json().get("text", r.json().get("error")) if r.status_code != 500 else ""


def session(ch, **body):
    r = ch.client.post("/ux-channel/mcp/session", headers=TOKEN, json=body)
    assert r.status_code == 200, r.text
    return {"authorization": "Bearer " + r.json()["ticket"]}


def save(ch, who, text):
    cap = ch.mint("save", {"text": text}, sub=who.id)
    out = ch.registry.dispatch(
        {"v": "1", "action": "save", "args": {"text": text}, "cap": cap}, principal=who
    )
    assert out.ok, out


def test_without_a_token_nothing_is_painted(ch):
    assert read(ch, "orders", {}) == (401, "unauthorized")
    assert read(ch, "orders", {"authorization": "Bearer other"}) == (401, "unauthorized")


def test_the_token_sees_the_region_as_the_agent(ch):
    assert ch.html("orders", principal=ANN, scope={"tenant_id": "t9"}, wrap=False) == "ann of t9 as ()"
    assert read(ch, "orders") == (200, "till-bot of t1 as ('orders:read', 'pos')")


def test_a_session_paints_with_its_own_fewer_scopes(ch):
    head = session(ch, scopes=["pos"])
    assert read(ch, "orders", head) == (200, "till-bot of t1 as ('pos',)")


def test_a_note_of_a_visitor_stays_with_that_visitor(ch):
    save(ch, ANN, "ann's note")
    with reading_as(ANN.id):
        assert ch.html("note", wrap=False) == "ann's note"
    assert read(ch, "note") == (200, "no note")
    save(ch, BOT, "the bot's note")
    assert read(ch, "note") == (200, "the bot's note")


def test_a_region_of_a_room_is_refused_by_name(ch):
    assert ch.html("room", scope={"room_id": "r1"}, wrap=False) == "room r1"
    code, why = read(ch, "room")
    assert code == 403 and "room_id" in why and "room" in why
    # A region that says what to show without a room is painted.
    assert read(ch, "maybe") == (200, "room none")


@pytest.mark.parametrize(
    "uid, code, why",
    [
        ("staff", 403, "managers only"),
        ("write", 403, "no verified visitor"),
        ("closed", 400, "the till is closed"),
        ("gone", 400, "unknown region"),
        ("hidden", 403, "not allowlisted"),
    ],
)
def test_a_refusal_says_why(ch, uid, code, why):
    got = read(ch, uid)
    assert got[0] == code and why in got[1]


@pytest.mark.parametrize("fault", [KeyError, ValueError, PermissionError, RuntimeError])
def test_a_fault_in_a_region_is_a_500_that_tells_nothing(ch, fault, caplog):
    ch.fault = fault("card 4242")
    params = {"uri": "uid://region/broken"}
    get = ch.client.get("/ux-channel/mcp/resources/read", headers=TOKEN, params=params)
    rpc = ch.client.post(
        "/ux-channel/mcp/rpc",
        headers=TOKEN,
        json={"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": params},
    )
    assert (get.status_code, rpc.status_code) == (500, 500)
    assert "4242" not in get.text + rpc.text
    assert "region_render_failed uid=broken" in caplog.text and "4242" in caplog.text


def test_an_agent_inside_a_visitors_action_does_not_see_that_visitor(ch):
    seen = []

    @ch.on("ask_bot")
    def ask_bot(ctx):
        adapter = McpToolAdapter(_runner(ch, BOT), channel=ch, resource_regions=("note",))
        seen.append(adapter.read_resource("uid://region/note")["text"])
        seen.append(ch.html("note", wrap=False))
        return ch.done()

    save(ch, ANN, "ann's note")
    cap = ch.mint("ask_bot", {}, sub=ANN.id)
    out = ch.registry.dispatch({"v": "1", "action": "ask_bot", "args": {}, "cap": cap}, principal=ANN)
    assert out.ok, out
    assert seen == ["no note", "ann's note"]


def test_a_region_gives_the_agent_no_cap(ch):
    """Its own policy and the confirmation stay the only way to run an action."""
    ch.refunds = 0
    code, html = read(ch, "buttons")
    assert code == 200 and html.count('data-channel-action="refund"') == 6
    assert "cap" not in html
    # The page of a visitor keeps its Caps, also after an agent has read the region.
    page = ch.html("buttons", principal=ANN)
    caps = re.findall(r'data-channel-cap="([^"]+)"', page)
    assert len(caps) == 6
    ch.registry.auth_resolver = lambda _request: BOT  # an app whose login knows the agent
    sent = {"action": "refund", "args": {}}
    r = ch.client.post("/ux-channel/action", headers={**TOKEN, "X-Channel": "1"}, json=sent)
    assert (r.status_code, r.json()["error"]["code"], ch.refunds) == (401, "unauthorized", 0)
    ch.registry.auth_resolver = lambda _request: ANN
    sent["cap"] = caps[1]
    r = ch.client.post("/ux-channel/action", headers={"X-Channel": "1"}, json=sent)
    assert (r.status_code, ch.refunds) == (200, 1)


def test_no_region_is_open_until_the_config_names_it(ch):
    adapter = McpToolAdapter(_runner(ch, BOT), channel=ch)
    with pytest.raises(PermissionError, match="not allowlisted"):
        adapter.read_resource("uid://region/hidden")


def test_without_a_channel_there_are_no_regions(ch):
    adapter = McpToolAdapter(_runner(ch, BOT), resource_regions=("orders",))
    with pytest.raises(ValueError, match="unknown region"):
        adapter.read_resource("uid://region/orders")


def test_the_same_refusal_over_json_rpc(ch):
    body = {"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": "uid://region/room"}}
    r = ch.client.post("/ux-channel/mcp/rpc", headers=TOKEN, json=body)
    assert r.json()["error"]["code"] == -32001 and "room_id" in r.json()["error"]["message"]


def _runner(ch, principal):
    from ux_channel.agent_runtime import AgentPolicy
    from ux_channel.agent_runtime.runner import AgentRunner
    from ux_channel.agent_runtime.session import AgentSession

    return AgentRunner(
        ch.registry, AgentSession(agent_id="bot", policy=AgentPolicy.development(), principal=principal)
    )
