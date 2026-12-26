"""The action limit counts per visitor and action, on every route, in memory and in Redis."""

from __future__ import annotations

import asyncio
import random
from types import SimpleNamespace

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.applications import Starlette

from ux_channel import ActionRegistry, Channel, ChannelConfig
from ux_channel.agent_runtime.policy import AgentPolicy
from ux_channel.agent_runtime.runner import AgentRunner
from ux_channel.agent_runtime.session import AgentSession
from ux_channel.agent_runtime.tools import agent_tool
from ux_channel.asgi.core import handle_action_asgi
from ux_channel.asgi.fastapi import mount_channel
from ux_channel.asgi.starlette import mount_channel_starlette
from ux_channel.devtools.agents_api import agents
from ux_channel.host.context import Principal
from ux_channel.host.nonce import MemoryNonceStore
from ux_channel.redis_extra import RedisRateLimiter
from ux_channel.security.ratelimit import MemoryRateLimiter, client_ip_from_scope, visitor_key
from ux_channel.transport.batch import dispatch_batch
from ux_channel.transport.concurrency import dispatch_parallel

SECRET = "0123456789abcdef" * 3
ANN, BOB = "192.0.2.1", "192.0.2.2"


@pytest.fixture
def clock(monkeypatch):
    """The clock of the memory limiter and of Redis; it moves only when a test moves it."""
    clock = SimpleNamespace(now=1_700_000_000.0)
    monkeypatch.setattr("time.time", lambda: clock.now)
    monkeypatch.setattr("ux_channel.security.ratelimit.time", SimpleNamespace(monotonic=lambda: clock.now))
    return clock


@pytest.fixture
def redis(monkeypatch):
    server = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr("ux_channel.redis_extra._client", lambda url: server)
    return server


@pytest.fixture(params=["memory", "redis"])
def store(request, clock):
    """Boot arguments for each store."""
    if request.param == "memory":
        return {}
    request.getfixturevalue("redis")
    return {"redis_url": "redis://cache"}


def _config(**kw):
    kw = {"require_cap": False, "rate_limit_per_minute": 6, "rate_limit_burst": 2, **kw}
    return ChannelConfig.development(SECRET, **kw)


def _actions(registry):
    registry.register("save", lambda: None)
    registry.register("load", lambda: None)


def _boot(app=None, config=None, **boot):
    app = app or FastAPI()
    ch = Channel.boot(app, config=config or _config(), **boot)
    _actions(ch.registry)
    return ch, app


def _by_action(app, address, action="save", **headers):
    client = TestClient(app, client=(address, 1))
    response = client.post(
        "/ux-channel/action", json={"action": action}, headers={"x-channel": "1", **headers}
    )
    return response.json()


def _by_batch(app, address, action="save", **headers):
    client = TestClient(app, client=(address, 1))
    response = client.post(
        "/ux-channel/batch", json={"batch": [{"action": action}]}, headers={"x-channel": "1", **headers}
    )
    return response.json()["batch"][0]


def _by_ws(app, address, action="save", **headers):
    client = TestClient(app, client=(address, 1))
    headers = {"origin": "http://testserver", **headers}
    with client.websocket_connect("/ux-channel/ws", headers=headers) as ws:
        ws.receive_json()
        ws.send_json({"type": "intent", "action": action})
        return ws.receive_json()


ROUTES = {"action": _by_action, "batch": _by_batch, "ws": _by_ws}


@pytest.fixture(params=ROUTES)
def call(request):
    return ROUTES[request.param]


# --- who shares a budget ---


def test_a_busy_visitor_does_not_use_up_the_limit_of_another(call, store):
    """ux-behavior has one action name for the whole app, so all visitors shared one budget."""
    _, app = _boot(**store)
    assert [call(app, ANN)["ok"] for _ in range(3)] == [True, True, False]
    assert call(app, BOB)["ok"]


def test_the_production_settings_count_per_visitor(clock):
    app = FastAPI()
    ch = Channel.boot(app, config=ChannelConfig.production(SECRET, allow_memory_stores=True))
    _actions(ch.registry)

    def post(address):
        body = {"action": "save", "cap": ch.registry.mint("save", {})}
        headers = {"x-channel": "1"}
        return TestClient(app, client=(address, 1)).post("/ux-channel/action", json=body, headers=headers)

    assert [post(ANN).status_code for _ in range(61)] == [200] * 60 + [429]
    assert post(BOB).status_code == 200


def test_the_routes_of_a_visitor_share_the_budget(store):
    _, app = _boot(**store)
    assert [route(app, ANN)["ok"] for route in ROUTES.values()] == [True, True, False]


def test_each_action_has_its_own_budget(clock):
    _, app = _boot()
    assert [_by_action(app, ANN)["ok"] for _ in range(3)] == [True, True, False]
    assert _by_action(app, ANN, "load")["ok"]


def test_nothing_the_client_sends_gives_it_a_new_budget(call, clock):
    _, app = _boot()
    seen = [call(app, ANN, **{"x-forwarded-for": f"198.51.100.{i}"})["ok"] for i in range(3)]
    assert seen == [True, True, False]


def test_behind_a_trusted_proxy_the_forwarded_address_counts(call, clock):
    with pytest.warns(UserWarning, match="X-Forwarded-For"):
        _, app = _boot(trusted_proxy=True)
    proxy = "10.0.0.1"
    assert [call(app, proxy, **{"x-forwarded-for": ANN})["ok"] for _ in range(3)] == [True, True, False]
    assert call(app, proxy, **{"x-forwarded-for": BOB})["ok"]


def test_a_signed_in_visitor_counts_by_id_at_every_address(clock):
    ch, app = _boot(
        auth_resolver=lambda r: Principal(id=r.headers["x-user"]) if "x-user" in r.headers else None
    )
    cy = {"x-user": "cy"}
    assert [_by_action(app, address, **cy)["ok"] for address in (ANN, BOB, ANN)] == [True, True, False]
    assert _by_action(app, ANN, **{"x-user": "di"})["ok"]  # one office, one address
    assert _by_action(app, ANN)["ok"]  # signed out: the address, which has used nothing yet
    assert not any("cy" in key for key in ch.registry.action_limiter._buckets)


def test_a_guest_with_an_id_counts_by_address(clock):
    """A client that drops its cookie gets a new id with every call."""
    ids = iter("abcd")
    _, app = _boot(auth_resolver=lambda r: Principal(id=next(ids), guest=True))
    assert [_by_action(app, ANN)["ok"] for _ in range(3)] == [True, True, False]
    assert _by_action(app, BOB)["ok"]


@pytest.mark.parametrize("given", [{"principal": None}, {"request": None}, {"client": None}])
def test_a_client_nobody_knows_is_limited_too(clock, given):
    """A route of the app that passes on what it has, and has nothing for a guest."""
    ch, _ = _boot()
    assert [ch.registry.dispatch({"action": "save"}, **given).ok for _ in range(3)] == [True, True, False]
    assert ch.registry.dispatch({"action": "save"}).ok  # the app's own call


def test_a_call_for_the_visitor_inside_an_action_counts_for_his_address(clock):
    ch, app = _boot()

    async def outer(ctx):
        return await ch.registry.async_dispatch({"action": "save"}, principal=ctx.principal)

    ch.registry.register("outer", outer)
    assert [_by_action(app, ANN)["ok"] for _ in range(2)] == [True, True]
    assert _by_action(app, ANN, "outer")["error"]["code"] == "rate_limited"
    assert _by_action(app, BOB, "outer")["ok"]


@pytest.mark.parametrize("last", [True, False])
def test_each_mount_keeps_its_own_trust_in_a_proxy(clock, last):
    registry = ActionRegistry(SECRET, require_cap=False)
    _actions(registry)
    apps = {}
    for trusted in (not last, last):
        apps[trusted] = FastAPI()
        mount_channel(apps[trusted], registry, config=_config(), trusted_proxy=trusted)
    for route in (_by_action, _by_batch):
        action = "save" if route is _by_action else "load"
        for i in range(2):
            assert route(apps[False], ANN, action, **{"x-forwarded-for": f"198.51.100.{i}"})["ok"]
        assert not route(apps[False], ANN, action, **{"x-forwarded-for": BOB})["ok"]
        assert route(apps[True], ANN, action, **{"x-forwarded-for": BOB})["ok"]


def test_an_agent_counts_as_its_principal(clock):
    ch, _ = _boot()
    ch.registry.register("tool", lambda: None)
    policy = AgentPolicy(allow_actions=frozenset({"tool"}))
    runners = [
        AgentRunner(ch.registry, AgentSession(agent_id="bot", policy=policy, principal=Principal(id=name)))
        for name in ("one", "one", "one", "two")
    ]
    results = [asyncio.run(r.call_tool_async({"name": "tool"})) for r in runners]
    assert [r.ok for r in results] == [True, True, False, True]
    assert results[2].error.code == "rate_limited"


def test_the_apps_own_calls_have_no_limit(store):
    ch, app = _boot(auth_resolver=lambda r: Principal(id="cy"), **store)
    inner = []

    async def save_five_times():
        inner.extend([(await ch.registry.async_dispatch({"action": "save"})).ok for _ in range(5)])

    ch.registry.register("outer", save_five_times)

    @ch.after
    async def hook(intent, result):
        if intent.action == "load":
            await save_five_times()

    assert _by_action(app, ANN, "outer")["ok"] and _by_action(app, ANN, "load")["ok"]
    asyncio.run(save_five_times())  # a job
    ch.registry.hooks.after.clear()  # an async hook needs async_dispatch
    assert all(r.ok for r in dispatch_parallel(ch.registry, [{"action": "save"}] * 5))
    assert dispatch_batch(ch.registry, [{"action": "save"}] * 5)["ok"]
    assert all(agents(ch).dispatch("save").ok for _ in range(5))
    assert inner == [True] * 15
    assert [_by_action(app, ANN)["ok"] for _ in range(3)] == [True, True, False]


def _by_mcp(app, address, action="save"):
    response = TestClient(app).post(
        "/ux-channel/mcp/tools/call", json={"name": action}, headers={"authorization": "Bearer " + SECRET}
    )
    return {"ok": not response.json()["isError"]}


@pytest.mark.parametrize("route, host", [
    (_by_action, "fastapi"), (_by_batch, "fastapi"), (_by_ws, "fastapi"), (_by_mcp, "fastapi"),
    (_by_action, "starlette"), (_by_action, "asgi"),
])
def test_no_route_passes_for_a_call_of_the_app(route, host, clock):
    """Also without an address, as behind a unix socket: those visitors share one budget."""
    app = Starlette() if host == "starlette" else FastAPI()
    agent = {"agent_token": SECRET, "agent_principal": Principal(id="bot"), "mount_agent_mcp": host == "fastapi"}
    ch = Channel.boot(app, host=host if host != "asgi" else "fastapi", config=_config(**agent))
    ch.registry.register("save", agent_tool(description="Save")(lambda: None))
    app.state.uid_agent_policy = AgentPolicy(allow_actions=frozenset({"save"}))

    async def without_address(scope, receive, send):
        if "client" in scope:
            scope["client"] = None
        if host == "asgi":
            await handle_action_asgi(scope, receive, send, ch.registry, config=ch.config)
        else:
            await app(scope, receive, send)

    assert [route(without_address, ANN)["ok"] for _ in range(3)] == [True, True, False]


# --- the limit itself ---


def test_the_wait_is_the_one_of_the_limiter_and_a_refused_call_costs_nothing(store, clock):
    _, app = _boot(**store)
    for _ in range(2):
        _by_action(app, ANN)
    client = TestClient(app, client=(ANN, 1))
    for _ in range(3):
        refused = client.post("/ux-channel/action", json={"action": "save"})
        assert (refused.status_code, refused.headers["retry-after"]) == (429, "10")
    clock.now += 10
    assert _by_action(app, ANN)["ok"]
    assert not _by_action(app, ANN)["ok"]


@pytest.mark.parametrize("own", [{}, {"nonce_store": MemoryNonceStore()}], ids=["", "own once store"])
def test_workers_share_the_budget_in_redis_and_another_channel_does_not(redis, clock, own):
    def worker(path="/ux-channel"):
        ch, _ = _boot(config=_config(path=path), redis_url="redis://cache", **own)
        return ch.registry.dispatch({"action": "save"}, client=ANN).ok

    assert [worker(), worker(), worker()] == [True, True, False]
    assert worker("/other")
    assert all(redis.ttl(key) > 0 for key in redis.keys("uidch:rl:*"))


def test_zero_turns_each_limit_off(call, store):
    ch, app = _boot(config=_config(rate_limit_per_minute=0, address_limit_per_minute=0), **store)
    assert ch.registry.action_limiter is None
    assert all(call(app, ANN)["ok"] for _ in range(20))


@pytest.mark.parametrize("limit", [{"rate_limit_burst": 0}, {"rate_limit_per_minute": -1}])
def test_a_limit_nothing_can_pass_fails_the_boot(limit):
    with pytest.raises(ValueError):
        _boot(config=_config(**limit))


@pytest.mark.parametrize("app, mount", [
    (FastAPI, mount_channel), (Starlette, mount_channel_starlette),
])
def test_a_bare_mount_has_the_limits_of_its_config(app, mount, clock):
    app, registry = app(), ActionRegistry(SECRET, require_cap=False)
    _actions(registry)
    mount(app, registry, config=_config(address_limit_per_minute=1, address_limit_burst=4))
    assert [_by_action(app, ANN)["ok"] for _ in range(3)] == [True, True, False]
    assert _by_action(app, ANN, "load")["ok"]
    assert _by_action(app, ANN, "load")["error"]["code"] == "rate_limited"  # the address
    assert _by_action(app, BOB, "load")["ok"]


def test_memory_and_redis_decide_the_same(clock, redis):
    rng = random.Random(252)
    for rate, burst in ((300, 60), (7, 1), (90, 2.5)):
        limits = {"rate_per_minute": rate, "burst": burst}
        memory, shared = MemoryRateLimiter(**limits), RedisRateLimiter(redis, prefix=f"{rate}:", **limits)
        refused = 0
        for _ in range(2000):
            # Random steps: at an exact tie the two may differ by a rounding error.
            clock.now += rng.choice((0, 0, rng.random() / 50, rng.random() * 90 / rate))
            key, cost = rng.choice("ab"), rng.choice((1, 1, 1, burst))
            waits = memory.wait(key, cost=cost), shared.wait(key, cost=cost)
            assert waits[0] == pytest.approx(waits[1], abs=1e-4)
            refused += waits[0] > 0
        assert 200 < refused < 1900


# --- the address ---


@pytest.mark.parametrize("address, counts_as", [
    ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64"),
    ("2001:DB8:1:2::9", "2001:db8:1:2::/64"),
    ("2001:db8:1:3::9", "2001:db8:1:3::/64"),
    ("::ffff:192.0.2.1", "192.0.2.1"),
    ("fe80::1%eth0", "fe80::/64"),
    ("192.0.2.1", "192.0.2.1"),
    ("testclient", "testclient"),
])
def test_an_ipv6_visitor_is_its_network(address, counts_as):
    assert client_ip_from_scope({"client": (address, 1)}) == counts_as


def test_a_principal_is_never_mistaken_for_an_address():
    assert visitor_key(Principal(id="ip:192.0.2.1"), ANN) != visitor_key(None, ANN)
    assert visitor_key(None, None) == visitor_key(None, "unknown")