"""Every way to start a Channel puts every store on its one Redis (#246)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.testclient import TestClient

import ux_channel
from ux_channel import Channel, ChannelConfig, Principal
from ux_channel.asgi import starlette as starlette_host
from ux_channel.asgi.fastapi import mount_channel
from ux_channel.devtools.doctor import _SHARED_BY_REDIS
from ux_channel.devtools.ticket_revoke import StateRevocationStore
from ux_channel.host.factory import create_channel
from ux_channel.host.registry import ActionRegistry
from ux_channel.host.stores import FileStateStore, MemoryStateStore
from ux_channel.realtime.webrtc import get_rtc_store
from ux_channel.redis_extra import RedisIdempotencyStore, RedisNonceStore
from ux_channel.transport import push
from ux_channel.transport.outbox import attach_outbox

SECRET = "dev-secret-key-32chars-minimum!!!!"
URL = "redis://:hunter2pw@127.0.0.1:6390/3"  # never connected: redis clients are lazy
OTHER = "redis://:swordfish@127.0.0.1:6391/0"

# What a started Channel uses, by the name of its Redis class.
STORES = {
    "RedisNonceStore": lambda reg: reg.nonce_store,
    "RedisIdempotencyStore": lambda reg: reg.idempotency_store,
    "RedisRevocationStore": lambda reg: reg.revocations.store,
    "RedisRateLimiter": lambda reg: reg.action_limiter,
    "RedisRtcStore": get_rtc_store,
    "RedisIntentOutbox": lambda reg: attach_outbox(Channel.from_registry(reg, config=reg.config)),
}
FASTAPI_ONLY = {  # the Starlette host has no live routes
    "RedisPushBackend": lambda reg: reg.push_bus.backend,
    "RedisMcpSessionStore": lambda reg: reg.mcp_sessions,
    "RedisRateLimiter": lambda reg: reg.rtc_limiter,
}
BOOT_ONLY = {"RedisStateStore"}
APP_ATTACHES_WITH_A_URL = {"RedisIntentLog", "RedisIntentSyncBus"}


def _bare(cfg):
    app, reg = FastAPI(), ActionRegistry(SECRET)
    mount_channel(app, reg, config=cfg)
    return reg


def _from_config(cfg):
    reg = ActionRegistry.from_config(cfg)
    mount_channel(FastAPI(), reg, config=cfg)
    return reg


def _starlette(cfg):
    reg = ActionRegistry.from_config(cfg)
    starlette_host.mount_channel(Starlette(), reg, config=cfg)
    return reg


def _starlette_bare(cfg):
    reg = ActionRegistry(SECRET)
    starlette_host.mount_channel(Starlette(), reg, config=cfg)
    return reg


# create_channel without a config takes another branch; it has no MCP routes.
STARTS = {
    "boot": lambda cfg, **kw: Channel(FastAPI(), config=cfg, **kw).registry,
    "create_channel": lambda cfg, **kw: create_channel(config=cfg, app=FastAPI(), **kw)[0],
    "create_channel, no config": lambda cfg, **kw: create_channel(SECRET, app=FastAPI(), **kw)[0],
    "from_config + mount": _from_config,
    "mount only": _bare,
    "Starlette": _starlette,
    "Starlette, mount only": _starlette_bare,
}
CASES = [
    (start, source)
    for start in STARTS
    for source in ("argument", "config", "REDIS_URL")
    if source != "argument" or start in ("boot", "create_channel", "create_channel, no config")
    if source != "config" or start != "create_channel, no config"
]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("UXCOMPOSE_STATE_STORE", raising=False)


def _config(start, **kw):
    return ChannelConfig.development(SECRET, mount_agent_mcp=not start.startswith("Starlette"), **kw)


def _url_parts(store):
    if hasattr(store, "_url"):
        return store._url
    client = getattr(store, "r", None) or store._redis
    return "redis://:{password}@{host}:{port}/{db}".format(**client.connection_pool.connection_kwargs)


@pytest.mark.parametrize("start, source", CASES)
def test_every_store_is_on_the_one_redis(start, source, monkeypatch):
    kw = {"redis_url": URL} if source == "argument" else {}
    if source == "REDIS_URL":
        monkeypatch.setenv("REDIS_URL", URL)
        monkeypatch.setenv("UX_CHANNEL_REDIS_PREFIX", "shop")
    given = {"redis_url": URL, "redis_prefix": "shop"} if source == "config" else {}
    reg = STARTS[start](_config(start, **given), **kw)

    want = list(STORES.items())
    if not start.startswith("Starlette"):
        want += FASTAPI_ONLY.items()
    if start == "create_channel, no config":  # no action limit and no MCP routes without a config
        want = [(n, get) for n, get in want if get(reg) is not None]
        assert len(want) == len(STORES) + len(FASTAPI_ONLY) - 2
    used = [(name, get(reg)) for name, get in want]
    assert [type(store).__name__ for _, store in used] == [name for name, _ in used]
    stores = [store for _, store in used]
    if reg.ws_limiter is not None:
        stores.append(reg.ws_limiter)
    assert {_url_parts(store) for store in stores} == {URL}
    app = "uidch" if source == "argument" else "shop"
    assert {store.prefix.split(":")[0] for store in stores} == {app}


@pytest.mark.parametrize("shared_state", [False, True])
def test_what_own_stores_without_a_url_leave_in_each_worker(shared_state, tmp_path, caplog):
    """The multi-worker line in SECURITY_AUDIT.md lists these."""
    state = FileStateStore(tmp_path / "s.sqlite") if shared_state else None
    own = {"nonce_store": RedisNonceStore(URL), "idempotency_store": RedisIdempotencyStore(URL)}
    cfg = ChannelConfig.production(
        SECRET, mount_agent_mcp=True, agent_token="t" * 32, agent_principal=Principal(id="agent")
    )
    app = FastAPI()
    ch = Channel(app, config=cfg, state=state, **own)
    try:
        per_worker = {
            name for name, get in [*STORES.items(), *FASTAPI_ONLY.items(), ("state", lambda _: ch.state)]
            if type(get(ch.registry)).__name__.startswith("Memory")
        }
        always = {
            "RedisRateLimiter", "RedisPushBackend", "RedisRtcStore",
            "RedisIntentOutbox", "RedisMcpSessionStore",
        }
        assert per_worker == always | (set() if shared_state else {"state", "RedisRevocationStore"})
        attach_outbox(ch)
        report = ch.doctor()
        (row,) = [r for r in report["checks"] if r["name"] == "one_process"]
        assert report["ok"] and not row["ok"] and row["detail"] in report["hints"]
        named = row["detail"].split(": ", 1)[1].split(". ")[0].split(", ")
        assert set(named) == _SHARED_BY_REDIS.keys() - ({"state", "revoked tickets"} if shared_state else set())
        assert row["detail"] not in caplog.text
        with TestClient(app):
            pass
        assert (row["detail"] in caplog.text) is not shared_state
    finally:
        if state:
            state.close()


def test_the_doctor_has_no_such_hint_with_a_redis(monkeypatch):
    monkeypatch.setattr("ux_channel.host.channel._ping_redis", lambda url: None)
    ch = Channel(FastAPI(), config=ChannelConfig.production(SECRET, redis_url=URL))
    get_rtc_store(ch.registry), attach_outbox(ch)
    assert [r["ok"] for r in ch.doctor()["checks"] if r["name"] == "one_process"] == [True]


def _kept_here(ch):
    """What the doctor lists as kept in this process, out of state and revoked tickets."""
    (row,) = [r for r in ch.doctor()["checks"] if r["name"] == "one_process"]
    named = [] if row["ok"] else row["detail"].split(": ", 1)[1].split(". ")[0].split(", ")
    return {"state", "revoked tickets"} & set(named)


@pytest.fixture
def production(monkeypatch):
    monkeypatch.setattr("ux_channel.host.channel._ping_redis", lambda url: None)
    return ChannelConfig.production(SECRET, redis_url=URL)


def test_the_doctor_sees_a_memory_store_behind_a_class_of_the_app(production):
    class Carts(MemoryStateStore):
        pass

    ch = Channel(FastAPI(), config=production, state=Carts())
    assert _kept_here(ch) == {"state"}
    ch.registry.revocations.store = StateRevocationStore(ch.state)
    assert _kept_here(ch) == {"state", "revoked tickets"}


def test_the_doctor_judges_each_channel_by_its_own_state(production):
    first = Channel(FastAPI(), config=production)
    second = Channel.from_registry(first.registry, state=MemoryStateStore())
    assert _kept_here(first) == set()
    assert _kept_here(second) == {"state"}
    third = Channel.from_registry(Channel(config=production, state=MemoryStateStore()).registry, state=first.state)
    assert _kept_here(third) == set()


def test_no_redis_class_is_missing_in_the_table():
    """A new one goes into connect_stores, or into the list of those an app attaches itself."""
    source = Path(ux_channel.__file__).parent.rglob("*.py")
    classes = {n for f in source for n in re.findall(r"^class (Redis\w+)", f.read_text("utf-8"), re.M)}
    known = STORES.keys() | FASTAPI_ONLY.keys() | BOOT_ONLY | APP_ATTACHES_WITH_A_URL
    assert classes - {"RedisUnavailable"} == known
    # The doctor names each but the two that a production start already demands.
    demanded = {"RedisNonceStore", "RedisIdempotencyStore"}
    rooms = 1  # RedisRateLimiter stands twice in the tables above
    assert len(_SHARED_BY_REDIS) == len((STORES.keys() | FASTAPI_ONLY.keys() | BOOT_ONLY) - demanded) + rooms


@pytest.mark.parametrize("again", [
    lambda reg, cfg: mount_channel(FastAPI(), reg, config=cfg),
    lambda reg, cfg: starlette_host.mount_channel(Starlette(), reg, config=cfg),
    lambda reg, cfg: Channel.from_registry(reg, config=cfg),
], ids=["FastAPI", "Starlette", "Channel"])
def test_a_second_url_for_one_registry_is_an_error_without_the_urls(again, monkeypatch):
    other = ChannelConfig.development(SECRET, redis_url=OTHER)
    refused = "^redis_url: this registry already has a config that says otherwise"

    reg = ActionRegistry.from_config(ChannelConfig.development(SECRET, redis_url=URL))
    with pytest.raises(ValueError, match=refused) as err:
        again(reg, other)
    assert "hunter2pw" not in str(err.value) and "swordfish" not in str(err.value)
    again(reg, ChannelConfig.development(SECRET, redis_url=URL))
    again(reg, ChannelConfig.development(SECRET))  # names none: no contradiction

    with pytest.raises(ValueError, match=refused):
        again(ActionRegistry.from_config(ChannelConfig.development(SECRET)), other)

    monkeypatch.setenv("REDIS_URL", URL)
    with pytest.raises(ValueError, match=refused):
        again(ActionRegistry.from_config(ChannelConfig.development(SECRET)), other)


def test_what_the_app_gives_is_kept(monkeypatch):
    monkeypatch.setenv("REDIS_URL", URL)
    mine, limiter, bus = RedisNonceStore(OTHER), object(), push.PushBus(object())
    reg = ActionRegistry(SECRET, nonce_store=mine)
    reg.push_bus = bus
    reg.action_limiter = limiter
    mount_channel(FastAPI(), reg)
    assert (reg.nonce_store, reg.action_limiter, reg.push_bus) == (mine, limiter, bus)
    assert _url_parts(reg.idempotency_store) == URL


@pytest.mark.parametrize("own", [False, True], ids=["ours", "of the app"])
def test_a_config_that_comes_after_the_bus_is_refused(own):
    reg = ActionRegistry(SECRET)
    if own:
        reg.push_bus = push.PushBus()
    bus = push.registry_push_bus(reg)
    with pytest.raises(ValueError, match="already used without a config"):
        mount_channel(FastAPI(), reg, config=ChannelConfig.development(SECRET, morph_html_policy="strict"))
    mount_channel(FastAPI(), reg)
    assert reg.push_bus is bus


def test_a_bus_built_before_the_mount_is_on_the_redis_of_the_environment(monkeypatch):
    monkeypatch.setenv("REDIS_URL", URL)
    assert type(push.registry_push_bus(ActionRegistry(SECRET)).backend).__name__ == "RedisPushBackend"


def test_a_bare_mount_applies_its_push_policy_on_redis_too():
    cfg = ChannelConfig.development(SECRET, redis_url=URL, morph_html_policy="strict")
    reg = _from_config(cfg)
    assert type(reg.push_bus.backend).__name__ == "RedisPushBackend"
    assert reg.push_bus.outbound_policy() == "strict"