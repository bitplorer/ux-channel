"""What an add-on gets from the Channel besides its routes: the proxy, a budget, a thread, the operator check."""

from __future__ import annotations

import asyncio
import threading

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisDown
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

from ux_channel import Channel, ChannelConfig
from ux_channel.asgi import add_route, add_socket, mount_enhance_routes, off_loop, trace_authorized
from ux_channel.asgi import starlette as starlette_host
from ux_channel.asgi.fastapi import mount_channel
from ux_channel.host.registry import ActionRegistry
from ux_channel.security import rate_limiter

SECRET = "dev-secret-key-32chars-minimum!!!!"
ANN = "203.0.113.7"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("UXCOMPOSE_STATE_STORE", raising=False)


async def _who(request, body, address):
    return JSONResponse(address)


@pytest.mark.filterwarnings("ignore:trusted_proxy")
@pytest.mark.parametrize("trusted_proxy, counted", [(True, ANN), (False, "testclient")])
@pytest.mark.parametrize("make, mount", [(FastAPI, mount_channel), (Starlette, starlette_host.mount_channel)])
def test_a_route_counts_the_address_as_the_mount_was_told(make, mount, trusted_proxy, counted):
    app, registry, seen = make(), ActionRegistry(SECRET), []

    async def room(socket, address):
        seen.append(address)

    given = {"per_minute": 100, "without": {"access": "a test"}}
    add_route(app, registry, "/who", _who, method="GET", **given)  # before the mount too
    add_socket(app, registry, "/who/ws", room, **given)
    mount(app, registry, trusted_proxy=trusted_proxy)
    with TestClient(app, headers={"X-Forwarded-For": ANN}) as http:
        assert http.get("/ux-channel/who").json() == counted
        with http.websocket_connect("/ux-channel/who/ws") as ws:
            assert ws.receive()["type"] == "websocket.close"
    assert seen == [counted]


@pytest.mark.filterwarnings("ignore:trusted_proxy")
def test_two_apps_of_one_registry_keep_their_own_proxy():
    registry, apps = ActionRegistry(SECRET), {}
    for trusted in (True, False):
        apps[trusted] = app = FastAPI()
        mount_channel(app, registry, trusted_proxy=trusted)
        add_route(app, registry, "/who", _who, method="GET", per_minute=9, without={"access": "a test"})
    got = {t: TestClient(a).get("/ux-channel/who", headers={"X-Forwarded-For": ANN}).json() for t, a in apps.items()}
    assert got == {True: ANN, False: "testclient"}


@pytest.mark.filterwarnings("ignore:trusted_proxy")
def test_a_value_given_to_the_route_wins():
    app, registry = FastAPI(), ActionRegistry(SECRET)
    mount_channel(app, registry, trusted_proxy=True)
    add_route(app, registry, "/who", _who, method="GET", per_minute=9, without={"access": "a test"}, trusted_proxy=False)
    assert TestClient(app).get("/ux-channel/who", headers={"X-Forwarded-For": ANN}).json() == "testclient"


@pytest.mark.filterwarnings("ignore:trusted_proxy")
def test_the_hello_route_counts_as_the_mount_was_told(monkeypatch):
    seen = []
    monkeypatch.setattr("ux_channel.enhance.asgi_wire.handle_hello", lambda *a, address, **k: seen.append(address) or {})
    app = FastAPI()
    ch = Channel.boot(app, config=ChannelConfig.development(SECRET, address_limit_per_minute=600), trusted_proxy=True)
    mount_enhance_routes(app, ch.registry)
    headers = {"X-Forwarded-For": ANN, "X-Channel": "1"}
    assert TestClient(app).post("/ux-channel/hello", json={}, headers=headers).status_code == 200
    assert seen == [ANN]

def _boot(**config):
    return Channel.boot(FastAPI(), config=ChannelConfig.development(SECRET, **config)).registry


def test_a_budget_is_shared_by_the_workers_and_kept_apart_by_name_and_path(monkeypatch):
    used = {}

    class Counter:  # fakeredis has no Lua here
        def eval(self, script, n, key, per_minute, burst, cost):
            used[key] = used.get(key, 0) + cost
            return 0 if used[key] <= burst else 1_000_000

    monkeypatch.setattr("ux_channel.redis_extra._client", lambda url: Counter())
    one, two = (_boot(redis_url="redis://cache", redis_prefix="shop") for _ in range(2))
    elsewhere = _boot(redis_url="redis://cache", redis_prefix="shop", path="/other")
    budgets = [
        rate_limiter(registry, name, rate_per_minute=1, burst=2)
        for registry, name in ((one, "calls"), (two, "calls"), (one, "chat"), (elsewhere, "calls"))
    ]
    assert [b.allow("ann") for b in budgets] == [True] * 4
    assert [b.allow("ann") for b in budgets] == [False, False, True, True]
    assert len(used) == 3 and all(key.startswith("shop:") for key in used)


def test_without_a_redis_it_counts_in_this_process():
    budget = rate_limiter(_boot(), "calls", rate_per_minute=1, burst=2)
    assert [budget.allow("ann") for _ in range(3)] == [True, True, False]
    assert budget.allow("bob")


def test_a_redis_that_is_down_is_an_error_and_not_a_yes(monkeypatch):
    server = fakeredis.FakeServer()
    monkeypatch.setattr("ux_channel.redis_extra._client", lambda url: fakeredis.FakeRedis(server=server))
    budget = rate_limiter(_boot(redis_url="redis://cache"), "calls", rate_per_minute=1, burst=2)
    server.connected = False
    with pytest.raises(RedisDown):
        budget.allow("ann")


def test_before_the_mount_nobody_knows_where_to_count():
    with pytest.raises(RuntimeError, match="mount it first"):
        rate_limiter(ActionRegistry(SECRET), "calls", rate_per_minute=1, burst=2)


def test_a_name_cannot_reach_into_another_budget():
    with pytest.raises(ValueError, match="has no ':'"):
        rate_limiter(_boot(), "calls:ann", rate_per_minute=1, burst=2)


def test_only_a_store_that_may_wait_gets_a_thread():
    memory = rate_limiter(_boot(), "calls", rate_per_minute=1, burst=2)

    async def moved(*stores):
        return await off_loop(stores, threading.get_ident, lane="connect") != threading.get_ident()

    assert not asyncio.run(moved(memory))
    assert asyncio.run(moved(memory, object()))  # a store of the add-on may wait


def test_what_the_call_raises_comes_through():
    def refuse(why):
        raise PermissionError(why)

    with pytest.raises(PermissionError, match="revoked"):
        asyncio.run(off_loop([object()], refuse, "revoked", lane="connect"))


@pytest.mark.parametrize(
    "config, sent, allowed",
    [
        ({"trace_token": "tok"}, "Bearer tok", True),
        ({"trace_token": "tok"}, "Bearer other", False),
        ({"trace_token": "tok"}, "", False),
        ({}, "", True),
        ({"environment": "production"}, "", False),
        (None, "", False),
    ],
)
def test_who_may_see_an_operator_page(config, sent, allowed):
    if config is not None:
        config = ChannelConfig(**{"secret": SECRET, "environment": "development", **config})
    headers = [(b"host", b"app.test"), (b"authorization", sent.encode())]
    request = Request({"type": "http", "method": "GET", "path": "/", "query_string": b"", "headers": headers})
    assert trace_authorized(request, config) is allowed
