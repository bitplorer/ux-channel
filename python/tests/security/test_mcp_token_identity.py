"""Who an MCP caller is comes from the server config, never from the request (#108)."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig, Principal
from ux_channel.agent_runtime import AgentPolicy, agent_tool
from ux_channel.devtools.enterprise import ActionPolicy
from ux_channel.mcp.sessions import MemoryMcpSessionStore

SECRET = "mcp-token-identity-secret-32-bytes!!"
BOT = Principal(
    id="till-bot", scopes=("orders:read", "pos"), claims={"roles": ["cashier"], "tenant_id": "t1"}
)
TOKEN = {"authorization": "Bearer agent-token"}
GRANT = {
    "agent_token": "agent-token",
    "agent_principal": BOT,
    "agent_rooms": ("desk", "till"),
    "mcp_verticals": ("pos", "lab"),
    "mcp_session_ttl_s": 900,
}


def boot(sessions=None, **changes):
    app = FastAPI()
    config = ChannelConfig.development(
        secret=SECRET,
        allow_memory_stores=True,
        mount_agent_mcp=True,
        rate_limit_per_minute=0,
        **{**GRANT, **changes},
    )
    ch = Channel.boot(app, config=config)
    if sessions is not None:
        ch.registry.mcp_sessions = sessions  # the shared store of a restarted app
    ch.app, ch.ran = app, []
    ch.client = TestClient(app, raise_server_exceptions=False)

    for name, vertical in (("who", "pos"), ("refund", "pos"), ("flash", "lab")):

        def who(ctx):
            ch.ran.append(ctx.principal)

        ch.registry.register(name, agent_tool(name, tags=(f"vertical:{vertical}",))(who))
    ch.policies.set("refund", ActionPolicy(scopes=("orders:write",), roles=("admin",)))
    app.state.uid_agent_policy = AgentPolicy.production(allow=["who", "refund", "flash"])
    return ch


JSON = {"content-type": "application/json"}


def mint(ch, body=None, **request):
    if body is not None:
        request["json"] = body
    return ch.client.post("/ux-channel/mcp/session", headers={**TOKEN, **request.pop("extra", {})}, **request)


def session(ch, **body):
    r = mint(ch, body)
    assert r.status_code == 200, r.text
    return {"authorization": "Bearer " + r.json()["ticket"]}


def call(ch, head, name="who"):
    r = ch.client.post("/ux-channel/mcp/tools/call", headers=head, json={"name": name})
    return r.json().get("structuredContent", r.json())


def acts_as(ch, head):
    out = call(ch, head)
    assert out.get("ok"), out
    return ch.ran[-1]


def read(ch, head, uri):
    r = ch.client.get("/ux-channel/mcp/resources/read", headers=head, params={"uri": uri})
    return r.status_code


def claim(ch, head):
    params = {"uri": "uid://claim"}
    r = ch.client.get("/ux-channel/mcp/resources/read", headers=head, params=params)
    return json.loads(r.json()["text"])


# --- identity


@pytest.mark.parametrize("header", [{}, {"x-channel-agent-id": "boss"}])
def test_the_token_acts_as_the_configured_principal(header):
    ch = boot()
    who = acts_as(ch, {**TOKEN, **header})
    assert (who.id, tuple(who.scopes)) == (BOT.id, BOT.scopes)
    assert who.has_role("cashier") and who.claims["tenant_id"] == "t1"
    # Its scopes and roles count in a policy like anyone's.
    assert call(ch, {**TOKEN, **header}, "refund")["error"]["code"] == "forbidden"


def test_a_session_keeps_the_identity_and_every_configured_right():
    ch = boot()
    r = mint(ch, extra={"x-channel-agent-id": "boss"})
    assert r.status_code == 200
    body = r.json()
    assert (body["sub"], body["agent_id"], body["room"]) == (BOT.id, BOT.id, "")
    assert body["scopes"] == sorted(BOT.scopes) and body["verticals"] == ["pos", "lab"]
    assert "workplace_ticket" not in body
    who = acts_as(ch, {"authorization": "Bearer " + body["ticket"]})
    assert (who.id, set(who.scopes)) == (BOT.id, set(BOT.scopes))
    assert who.claims["tenant_id"] == "t1"


@pytest.mark.parametrize(
    "more",
    [
        {"sub": "ann"},
        {"sub": ""},
        {"scopes": ["orders:write"]},
        {"scopes": ["pos", "admin"]},
        {"scopes": "pos,admin"},
        {"scopes": ["*"]},
        {"room": "vault"},
        {"room": ["desk"]},
        {"verticals": ["hr"]},
        {"verticals": ["pos", "hr"]},
    ],
    ids=str,
)
def test_asking_for_more_is_refused(more):
    ch = boot()
    r = mint(ch, more)
    assert r.status_code == 403, r.text
    assert "ticket" not in r.json()


def test_a_wildcard_scope_does_not_cover_a_role_name():
    ch = boot(agent_principal=Principal(id="bot", scopes=("*",)))
    assert mint(ch, {"scopes": ["admin"]}).status_code == 403
    assert not acts_as(ch, session(ch)).has_role("admin")


@pytest.mark.parametrize("field", ["scope", "roles", "claims", "agent_id"])
def test_a_field_it_does_not_know_is_named_and_refused(field):
    """``scope`` for ``scopes`` would have asked for less and got everything."""
    r = mint(boot(), {"scopes": ["pos"], field: "pos"})
    assert r.status_code == 400 and field in r.json()["detail"]


@pytest.mark.parametrize("bare", [True, False], ids=["bare token", "session"])
def test_what_a_handler_writes_to_its_principal_ends_with_the_call(bare):
    ch = boot()

    @agent_tool("spoil", tags=("vertical:pos",))
    def spoil(ctx):
        ctx.principal.claims["roles"].append("admin")
        ctx.principal.scopes += ("orders:write",)
        ctx.principal.id = "ann"

    ch.registry.register("spoil", spoil)
    ch.app.state.uid_agent_policy = AgentPolicy.production(allow=["who", "refund", "spoil"])
    head = TOKEN if bare else session(ch)
    assert call(ch, head, "spoil")["ok"]
    assert call(ch, head, "refund")["error"]["code"] == "forbidden"
    who = acts_as(ch, head)
    assert (who.id, set(who.scopes), who.claims["roles"]) == (BOT.id, set(BOT.scopes), ["cashier"])


# --- less is allowed


@pytest.mark.parametrize("scopes, left", [(["pos"], {"pos"}), ("pos", {"pos"}), ([], set()), ("", set())])
def test_a_session_can_have_fewer_scopes(scopes, left):
    ch = boot()
    head = session(ch, scopes=scopes)
    assert set(acts_as(ch, head).scopes) == left
    assert set(claim(ch, head)["scopes"]) == left


def test_a_session_can_have_fewer_verticals():
    ch = boot()
    head = session(ch, verticals=["pos"])
    listed = ch.client.get("/ux-channel/mcp/tools", headers=head).json()["tools"]
    assert {t["name"] for t in listed} == {"who", "refund"}
    # An empty list would switch the filter off, so it means "all that are configured".
    assert claim(ch, session(ch, verticals=[]))["verticals"] == ["pos", "lab"]


# --- how long


@pytest.mark.parametrize("asked, lives", [({}, 900), ({"ttl_s": 1e9}, 900), ({"ttl_s": 10**18}, 900), ({"ttl_s": 5}, 5)])
def test_a_session_lives_at_most_as_long_as_configured(monkeypatch, asked, lives):
    now = time.time()
    monkeypatch.setattr("ux_channel.mcp.sessions.time.time", lambda: now)
    assert mint(boot(), asked).json()["expires_at"] == now + lives


def test_a_session_does_not_outlive_the_revoke_of_its_ticket(monkeypatch):
    now = time.time()
    monkeypatch.setattr("ux_channel.mcp.sessions.time.time", lambda: now)
    ch = boot()
    ch.registry.revocations.min_ttl_s = 60
    assert mint(ch).json()["expires_at"] == now + 60


@pytest.mark.parametrize("ttl", ["NaN", "Infinity", "-Infinity", "0", "-1", '"60"', "true", "null", "[60]", "1" + "0" * 5000])
def test_a_ttl_that_is_not_a_positive_number_is_refused(ttl):
    assert mint(boot(), content=f'{{"ttl_s": {ttl}}}', extra=JSON).status_code == 400


@pytest.mark.parametrize(
    "body",
    ["{", "[]", '"pos"', "null", '{"scopes": 5}', '{"scopes": [1]}', b"\xff", "[" * 100_000],
    ids=lambda body: repr(body[:15]),
)
def test_a_body_that_cannot_be_read_is_refused(body):
    """It may have asked for less, so it does not get everything."""
    assert mint(boot(), content=body, extra=JSON).status_code == 400


# --- rooms


def _subscribe(ch, head, topic):
    """Status of a refused subscribe; an accepted one would stream."""
    params = {"topic": topic} if topic else {}
    return ch.client.get("/ux-channel/mcp/resources/subscribe", headers=head, params=params).status_code


def test_the_token_reads_only_configured_rooms():
    ch = boot()
    for kind in ("situation", "outbox"):
        assert read(ch, TOKEN, f"uid://{kind}/desk") == 200
        assert read(ch, TOKEN, f"uid://{kind}/vault") == 403
        assert read(ch, TOKEN, f"uid://{kind}/") == 403
    for topic in ("mcp.resource.vault", "mcp.resource.default", "mcp.resource.session.x"):
        assert _subscribe(ch, TOKEN, topic) == 403
    assert _subscribe(ch, TOKEN, "") == 400


def test_a_session_reads_only_its_room():
    ch = boot()
    desk, roomless = session(ch, room="desk"), session(ch)
    assert read(ch, desk, "uid://situation/desk") == 200
    assert read(ch, desk, "uid://situation/till") == read(ch, desk, "uid://outbox/till") == 403
    assert read(ch, roomless, "uid://situation/desk") == 403
    assert _subscribe(ch, desk, "mcp.resource.till") == 403
    assert _subscribe(ch, roomless, "mcp.resource.default") == 403


def test_without_configured_rooms_there_are_none():
    ch = boot(agent_rooms=())
    assert read(ch, TOKEN, "uid://situation/desk") == 403
    assert _subscribe(ch, TOKEN, "mcp.resource.desk") == 403
    assert mint(ch, {"room": "desk"}).status_code == 403
    assert mint(ch, {"room": "default"}).status_code == 403


def _offered(ch, head):
    body = {"jsonrpc": "2.0", "id": 1, "method": "resources/subscribe", "params": {}}
    r = ch.client.post("/ux-channel/mcp/rpc", headers=head, json=body)
    return r.json()["result"]["topics"]


def test_json_rpc_offers_only_topics_that_can_be_opened():
    ch = boot()
    assert _offered(ch, TOKEN) == ["mcp.resource.desk", "mcp.resource.till"]
    assert _offered(boot(agent_rooms=()), TOKEN) == []
    sid = mint(ch, {"room": "desk"}).json()
    head = {"authorization": "Bearer " + sid["ticket"]}
    assert _offered(ch, head) == ["mcp.resource.desk", f"mcp.resource.session.{sid['session_id']}"]


# --- a session opened before the config changed


def test_an_open_session_follows_the_current_config():
    store = MemoryMcpSessionStore()
    head = session(boot(store), room="desk")
    less = boot(
        store,
        agent_principal=Principal(id=BOT.id, scopes=("pos", "new"), claims={"tenant_id": "t1"}),
        agent_rooms=("till",),
        mcp_verticals=("lab",),
    )
    out = call(less, head, "flash")
    assert out["ok"], out
    who = less.ran[-1]
    assert set(who.scopes) == {"pos"} and not who.has_role("cashier")
    assert claim(less, head)["room"] == "" and claim(less, head)["verticals"] == ["lab"]
    assert read(less, head, "uid://situation/desk") == 403


@pytest.mark.parametrize(
    "change", [{"agent_principal": Principal(id="other", scopes=BOT.scopes)}, {"mcp_verticals": ("hr",)}]
)
def test_an_open_session_with_nothing_left_is_refused(change):
    store = MemoryMcpSessionStore()
    head = session(boot(store))
    later = boot(store, **change)
    assert later.client.get("/ux-channel/mcp/tools", headers=head).status_code == 401
    assert later.client.get("/ux-channel/mcp/tools", headers=TOKEN).status_code == 200


# --- the config


@pytest.mark.parametrize("make", [ChannelConfig.development, ChannelConfig.production])
@pytest.mark.parametrize("principal", [None, Principal(id="")])
def test_a_token_without_a_principal_stops_the_boot(make, principal):
    with pytest.raises(ValueError, match="agent_principal"):
        make(secret=SECRET, agent_token="t", agent_principal=principal)


def test_rooms_as_one_string_stop_the_boot():
    with pytest.raises(ValueError, match="agent_rooms"):
        ChannelConfig.development(secret=SECRET, agent_rooms="desk")


def test_the_environment_can_name_the_principal(monkeypatch):
    env = {"SECRET": SECRET, "AGENT_TOKEN": "t"}
    for key, value in env.items():
        monkeypatch.setenv(f"UX_CHANNEL_{key}", value)
    with pytest.raises(ValueError, match="UX_CHANNEL_AGENT_ID"):
        ChannelConfig.from_env()
    env = {"AGENT_ID": "bot", "AGENT_SCOPES": "pos, orders:read", "AGENT_ROOMS": "desk"}
    for key, value in env.items():
        monkeypatch.setenv(f"UX_CHANNEL_{key}", value)
    config = ChannelConfig.from_env()
    assert config.agent_principal == Principal(id="bot", scopes=("pos", "orders:read"))
    assert config.agent_rooms == ("desk",)


@pytest.mark.parametrize("name", ["authorization", "x-channel-agent-token"])
def test_a_token_that_is_not_ascii_is_only_wrong(name):
    ch = boot()
    head = {name: "Bearer t\xe9".encode("latin-1") if name == "authorization" else b"t\xe9"}
    assert ch.client.get("/ux-channel/mcp/tools", headers=head).status_code == 401


def test_a_config_that_skipped_validation_lets_nobody_in():
    from ux_channel import ActionRegistry
    from ux_channel.asgi.fastapi import mount_channel

    from ux_channel.mcp.asgi_routes import resolve_mcp_auth

    config = ChannelConfig(secret=SECRET, agent_token="agent-token", environment="development")
    with pytest.raises(ValueError, match="agent_principal"):
        mount_channel(FastAPI(), ActionRegistry(secret=SECRET), config=config, mount_agent_mcp=True)
    request = SimpleNamespace(headers={"authorization": "Bearer agent-token"})
    assert resolve_mcp_auth(request, config=config, sessions=None) == (False, None, "none")
