"""AgentPolicy call budgets hold for MCP over HTTP, and for calls in parallel (#117)."""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig, Principal
from ux_channel.agent_runtime import AgentPolicy, AgentRunner, AgentSession, agent_tool
from ux_channel.agent_runtime.session import CallCounter

TOKEN = {"authorization": "Bearer agent-token"}
REDIS = "redis://cache:6379/0"
SESSION, RATE = "agent_budget_session", "agent_budget_rate"


@pytest.fixture(autouse=True)
def redis_server(monkeypatch):
    server = fakeredis.FakeServer()
    monkeypatch.setattr(
        "ux_channel.redis_extra._client",
        lambda url: fakeredis.FakeRedis(server=server, decode_responses=True),
    )
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("UXCOMPOSE_STATE_STORE", raising=False)


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    fake = SimpleNamespace(monotonic=lambda: now[0], time=time.time)
    monkeypatch.setattr("ux_channel.agent_runtime.session.time", fake)
    return now


def boot(url=None, *, per_session=50, per_minute=30, **config):
    app = FastAPI()
    config = ChannelConfig.development(
        secret="agent-budget-secret-key-32-bytes-long",
        redis_url=url,
        allow_memory_stores=True,
        mount_agent_mcp=True,
        agent_token="agent-token",
        agent_principal=Principal(id="bot"),
        rate_limit_per_minute=0,
        **config,
    )
    ch = Channel.boot(app, config=config)
    ch.client, ch.ran = TestClient(app), []
    for name in ("read", "pay"):
        ch.registry.register(
            name, agent_tool(name, dangerous=name == "pay")(lambda: ch.ran.append("ran"))
        )
    app.state.uid_agent_policy = AgentPolicy.production(
        allow=["read", "pay"], max_calls_per_session=per_session, max_calls_per_minute=per_minute
    )
    return ch


def session(ch):
    r = ch.client.post("/ux-channel/mcp/session", headers=TOKEN)
    return {"authorization": "Bearer " + r.json()["ticket"]}


def call(ch, head, name="read", **kw):
    r = ch.client.post("/ux-channel/mcp/tools/call", headers=head, json={"name": name, **kw})
    out = r.json()["structuredContent"]
    return "ok" if out["ok"] else out["error"]["code"]


@pytest.mark.parametrize("bare", [False, True], ids=["session", "bare token"])
@pytest.mark.parametrize("url", [None, REDIS], ids=["memory", "redis"])
@pytest.mark.parametrize("budget, code", [("per_session", SESSION), ("per_minute", RATE)])
def test_requests_share_one_budget(url, bare, budget, code):
    ch = boot(url, **{budget: 2})
    head = TOKEN if bare else session(ch)
    assert [call(ch, head) for _ in range(4)] == ["ok", "ok", code, code]
    assert len(ch.ran) == 2


def read(ch, head, door):
    uri = "uid://region/desk"
    if door == "get":
        r = ch.client.get("/ux-channel/mcp/resources/read", headers=head, params={"uri": uri})
        return "ok" if r.status_code == 200 else (r.status_code, r.headers.get("retry-after"), r.json()["error"])
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": uri}}
    out = ch.client.post("/ux-channel/mcp/rpc", headers=head, json=rpc).json()
    return "ok" if "result" in out else (out["error"]["code"], None, out["error"]["message"])


@pytest.mark.parametrize("door", ["get", "rpc"])
@pytest.mark.parametrize("url", [None, REDIS], ids=["memory", "redis"])
@pytest.mark.parametrize(
    "budget, code, status", [("per_session", SESSION, (403, None)), ("per_minute", RATE, (429, "60"))]
)
def test_reads_and_calls_share_one_budget_and_a_refused_read_paints_nothing(url, budget, code, status, door):
    ch = boot(url, mcp_resource_regions=("desk",), **{budget: 2})
    painted = []

    @ch.region("desk")
    def desk(ctx):
        painted.append(threading.current_thread().name)
        return "desk"

    head = session(ch)
    over = (*(status if door == "get" else (-32001, None)), f"{code}: agent budget exceeded")
    assert [call(ch, head), read(ch, head, door), read(ch, head, door)] == ["ok", "ok", over]
    assert call(ch, head) == code
    # In threads of its own: neither actions nor visitors who connect wait for a slow one.
    assert len(painted) == 1 and painted[0].startswith("ux-paint")


def test_each_session_has_its_own_budget():
    ch = boot(per_session=3)
    one, two = session(ch), session(ch)
    for head in (one, two):
        assert [call(ch, head) for _ in range(4)] == ["ok", "ok", "ok", SESSION]
    # Opening the two took the other two.
    assert [call(ch, TOKEN), call(ch, TOKEN)] == ["ok", SESSION]


@pytest.mark.parametrize("bare", [False, True], ids=["session", "bare token"])
def test_workers_share_the_budget_over_redis(bare):
    one, two = boot(REDIS, per_session=2), boot(REDIS, per_session=2)
    head = TOKEN if bare else session(one)
    assert [call(one, head), call(two, head), call(one, head), call(two, head)] == [
        "ok", "ok", SESSION, SESSION
    ]  # fmt: skip


@pytest.mark.parametrize("url", [None, REDIS], ids=["memory", "redis"])
@pytest.mark.parametrize(
    "budget, status, wait, body",
    [
        ("per_session", 403, None, {"error": "forbidden", "detail": f"{SESSION}: agent budget exceeded"}),
        ("per_minute", 429, "60", {"error": f"{RATE}: agent budget exceeded"}),
    ],
)
def test_opening_sessions_uses_the_budget_of_the_token(url, budget, status, wait, body):
    ch = boot(url, **{budget: 2})
    head = session(ch)
    assert call(ch, TOKEN) == "ok"
    r = ch.client.post("/ux-channel/mcp/session", headers=TOKEN)
    assert (r.status_code, r.headers.get("retry-after"), r.json()) == (status, wait, body)
    # The session that is open keeps its own budget.
    assert [call(ch, head), call(ch, head)] == ["ok", "ok"]


def test_the_memory_counter_forgets_what_ended_and_keeps_the_rest(clock):
    counter = CallCounter()
    assert counter.count("long", 1e9) == 1
    for i in range(3000):
        clock[0] += 1
        counter.count(str(i), 60)
    assert len(counter._counts) < 1100
    assert counter.count("long", 1e9) == 2


def test_the_minute_ends_and_the_session_total_stays(clock):
    ch = boot(per_session=3, per_minute=2)
    head = session(ch)
    assert [call(ch, head) for _ in range(3)] == ["ok", "ok", RATE]
    clock[0] += 59
    assert call(ch, head) == RATE
    clock[0] += 1
    # The refused calls did not use up the session.
    assert [call(ch, head), call(ch, head)] == ["ok", SESSION]


def test_the_bare_token_gets_a_new_budget_after_a_session_life(clock):
    ch = boot(per_session=1, mcp_session_ttl_s=300)
    assert [call(ch, TOKEN), call(ch, TOKEN)] == ["ok", SESSION]
    clock[0] += 299
    assert call(ch, TOKEN) == SESSION
    clock[0] += 1
    assert call(ch, TOKEN) == "ok"


def test_the_redis_counts_expire():
    ch = boot(REDIS, mcp_session_ttl_s=300)
    call(ch, TOKEN), call(ch, TOKEN)
    redis = ch.registry.mcp_sessions.r
    lives = sorted(redis.ttl(k) for k in redis.keys("*:n:*"))
    assert len(lives) == 2 and 0 < lives[0] <= 60 < lives[1] <= 300


def test_a_refused_call_and_a_question_do_not_count():
    ch = boot(per_session=1)
    head = session(ch)
    for name, code in (("other", "forbidden"), ("pay", "confirmation_required")):
        assert call(ch, head, name) == code
    assert [call(ch, head), call(ch, head)] == ["ok", SESSION]


def test_a_wrong_confirmation_counts():
    ch = boot(per_session=1)
    head = session(ch)
    assert call(ch, head, "pay", confirmation="guess") == "confirmation_required"
    assert call(ch, head, "pay", confirmation="guess") == SESSION


def test_parallel_calls_cannot_pass_the_budget():
    """The count was taken after the handler, so calls that overlap all got through."""
    ch = boot()

    async def main():
        entered, release = asyncio.Event(), asyncio.Event()

        async def slow():
            ch.ran.append("slow")
            entered.set()
            await release.wait()

        ch.registry.register("slow", slow)
        policy = AgentPolicy.production(allow=["slow"], max_calls_per_session=1)
        runner = AgentRunner(ch.registry, AgentSession("bot", policy))
        first = asyncio.create_task(runner.call_tool_async({"name": "slow"}))
        await entered.wait()
        second = asyncio.create_task(runner.call_tool_async({"name": "slow"}))
        done, _ = await asyncio.wait({second}, timeout=5)
        release.set()
        return await first, await second, bool(done)

    first, second, refused_at_once = asyncio.run(main())
    assert first.ok and refused_at_once and second.error.code == SESSION
    assert ch.ran == ["slow"]
