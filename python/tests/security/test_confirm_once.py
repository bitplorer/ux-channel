"""An MCP confirmation token allows one call, over HTTP and across workers (#111)."""

from __future__ import annotations

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig, Intent, Principal
from ux_channel.agent_runtime import AgentPolicy, AgentRunner, AgentSession, agent_tool
from ux_channel.host.nonce import MemoryNonceStore, StateNonceStore
from ux_channel.host.stores import FileStateStore
from ux_channel.mcp import confirm
from ux_channel.redis_extra import RedisIdempotencyStore, RedisStateStore

SECRET = "confirm-once-secret-key-32-bytes!!!"
NAME = "pay"


def boot(ran, *, state=None, cek="require"):
    app = FastAPI()
    config = ChannelConfig.development(
        secret=SECRET,
        cek=cek,
        allow_memory_stores=True,
        mount_agent_mcp=True,
        agent_token="agent-token",
        agent_principal=Principal(id="bot", scopes=("pay",)),
        agent_rooms=("till",),
        rate_limit_per_minute=0,
    )
    ch = Channel.boot(app, config=config, state=state)
    app.state.uid_agent_policy = AgentPolicy.production(allow=[NAME], confirm=[NAME])

    @ch.registry.action(NAME)
    @agent_tool("Pay", dangerous=True)
    def pay(amount: int = 1):
        ran.append(amount)

    ch.client = TestClient(app)
    return ch


def mcp_session(ch):
    r = ch.client.post(
        "/ux-channel/mcp/session",
        headers={"authorization": "Bearer agent-token"},
        json={"sub": "bot", "scopes": ["pay"], "room": "till"},
    )
    return {"authorization": "Bearer " + r.json()["ticket"]}


def call(ch, session, token=None, amount=1):
    body = {"name": NAME, "arguments": {"amount": amount}, "confirmation": token}
    r = ch.client.post("/ux-channel/mcp/tools/call", headers=session, json=body)
    assert r.status_code == 200
    return r.json()["structuredContent"]


def asked(out):
    assert out["ok"] is False and out["error"]["code"] == "confirmation_required"
    return out["meta"]["confirm_token"]


def test_one_confirmation_allows_one_call_over_http():
    ran = []
    ch = boot(ran)
    session = mcp_session(ch)
    token = asked(call(ch, session))
    assert call(ch, session, token)["ok"]
    again = asked(call(ch, session, token))
    assert ran == [1]
    # The refusal carries a fresh token, which works once as well.
    assert call(ch, session, again)["ok"]
    asked(call(ch, session, again))
    assert ran == [1, 1]


def test_a_token_for_other_arguments_is_not_used_up():
    ran = []
    ch = boot(ran)
    session = mcp_session(ch)
    token = asked(call(ch, session))
    asked(call(ch, session, token, amount=100))
    assert call(ch, session, token)["ok"]
    assert ran == [1]


@pytest.mark.parametrize("cek", ["require", "off"])
@pytest.mark.parametrize("kind", ["file", "redis"])
def test_workers_that_share_a_store_accept_it_once(tmp_path, kind, cek):
    server = fakeredis.FakeServer()

    def store():
        if kind == "file":
            return FileStateStore(tmp_path / "state.sqlite")
        return RedisStateStore(fakeredis.FakeRedis(server=server, decode_responses=True))

    ran, states = [], [store(), store()]
    one, two = (boot(ran, state=s, cek=cek) for s in states)
    try:
        session = AgentSession("bot", AgentPolicy.production(allow=[NAME]))
        first, second = (AgentRunner(ch.registry, session) for ch in (one, two))
        token = first.call_tool({"name": NAME}).meta["confirm_token"]
        assert first.call_tool({"name": NAME, "confirmation": token}).ok
        assert not second.call_tool({"name": NAME, "confirmation": token}).ok
        assert ran == [1]
        cap = one.mint(NAME, {}, once=True)
        replies = [
            ch.registry.dispatch(Intent(action=NAME, args={}, cap=cap)).ok for ch in (one, two)
        ]
        assert replies == [True, False] and ran == [1, 1]
    finally:
        if kind == "file":
            for s in states:
                s.close()


class _Raises:
    def use_once(self, key, *, ttl_s):
        raise ConnectionError("nonce store is down")


class _Refuses:
    def use_once(self, key, *, ttl_s):
        return False


@pytest.mark.parametrize("store", [None, _Raises(), _Refuses()], ids=["none", "raises", "refuses"])
def test_no_working_store_means_no_confirmed_call(store):
    ran = []
    ch = boot(ran)
    ch.registry.nonce_store = store
    session = mcp_session(ch)
    asked(call(ch, session, asked(call(ch, session))))
    assert ran == []


def test_a_failing_nonce_store_refuses(tmp_path):
    ran, state = [], FileStateStore(tmp_path / "state.sqlite")
    ch = boot(ran)
    ch.registry.nonce_store = StateNonceStore(state)
    session = mcp_session(ch)
    token = asked(call(ch, session))
    state.close()
    asked(call(ch, session, token))
    assert ran == []


def test_a_used_token_is_remembered_until_every_worker_sees_it_expired(monkeypatch):
    class Spy(MemoryNonceStore):
        def use_once(self, key, *, ttl_s):
            kept.append(ttl_s)
            return super().use_once(key, ttl_s=ttl_s)

    kept = []
    monkeypatch.setattr(confirm.time, "time", lambda: 1_000.0)
    bound = {"action": NAME, "arguments": {}, "session_id": "s", "agent_id": "a"}
    token, expires = confirm.mint_confirm_token(SECRET, ttl_s=100, **bound)
    assert confirm.verify_confirm_token(SECRET, token, nonce_store=Spy(), **bound) == (True, "ok")
    assert kept == [expires - 1_000.0 + confirm._SKEW_S]


def test_two_runners_of_one_registry_share_used_tokens():
    ran = []
    ch = boot(ran)
    session = AgentSession("bot", AgentPolicy.production(allow=[NAME]))
    first, second = (AgentRunner(ch.registry, session) for _ in range(2))
    token = first.call_tool({"name": NAME}).meta["confirm_token"]
    assert first.call_tool({"name": NAME, "confirmation": token}).ok
    assert second.call_tool({"name": NAME, "confirmation": token}).error.code == "confirmation_required"
    assert ran == [1]


class Logged(MemoryNonceStore):
    """An app's own store that extends the memory one."""


def test_boot_keeps_the_nonce_store_of_the_app(tmp_path):
    """Also one that extends the memory store, which a shared state store replaces."""

    def store_after_boot(nonce_store):
        state = FileStateStore(tmp_path / "state.sqlite")
        config = ChannelConfig.development(secret=SECRET, allow_memory_stores=True)
        return Channel.boot(config=config, state=state, nonce_store=nonce_store).registry.nonce_store

    mine = Logged()
    assert store_after_boot(mine) is mine
    assert isinstance(store_after_boot(MemoryNonceStore()), StateNonceStore)


@pytest.mark.parametrize(
    "store, single_worker, outcome",
    [
        (lambda state: None, False, "refused"),
        (lambda state: MemoryNonceStore(), False, "refused"),
        (lambda state: Logged(), False, "refused"),
        (StateNonceStore, False, "once"),
        (lambda state: None, True, "once"),
        (lambda state: MemoryNonceStore(), True, "once"),
        (lambda state: Logged(), True, "warned"),
    ],
)
def test_production_workers_never_accept_a_token_twice_in_silence(
    tmp_path, caplog, store, single_worker, outcome
):
    ran, redis = [], fakeredis.FakeRedis(decode_responses=True)

    def worker():
        state = FileStateStore(tmp_path / "state.sqlite")
        config = ChannelConfig.production(SECRET, allow_memory_stores=single_worker)
        ch = Channel.boot(
            config=config, state=state, nonce_store=store(state),
            idempotency_store=RedisIdempotencyStore(redis),
        )

        @ch.registry.action(NAME)
        @agent_tool("Pay", dangerous=True)
        def pay():
            ran.append(1)

        return AgentRunner(ch.registry, AgentSession("bot", AgentPolicy.production(allow=[NAME])))

    if outcome == "refused":
        with pytest.raises(ValueError, match="missing: nonce_store"):
            worker()
        return
    one, two = worker(), worker()
    if outcome == "warned":
        assert "this process alone keeps its nonce_store" in caplog.text
        return
    token = one.call_tool({"name": NAME}).meta["confirm_token"]
    assert one.call_tool({"name": NAME, "confirmation": token}).ok
    assert not two.call_tool({"name": NAME, "confirmation": token}).ok
    assert ran == [1]
