"""Production starts only when used once-Caps and idempotency keys are shared (#133).

Every test builds two workers that share exactly what the setup shares.
"""

from __future__ import annotations

import fakeredis
import pytest
import redis
from fastapi import FastAPI
from starlette.applications import Starlette

from ux_channel import Channel, ChannelConfig, Intent, Result
from ux_channel.asgi import starlette as starlette_host
from ux_channel.asgi.fastapi import mount_channel
from ux_channel.host.factory import create_channel
from ux_channel.host.idempotency import MemoryIdempotencyStore
from ux_channel.host.nonce import MemoryNonceStore, StateNonceStore
from ux_channel.host.registry import ActionRegistry
from ux_channel.host.stores import FileStateStore, MemoryStateStore
from ux_channel.redis_extra import RedisIdempotencyStore, RedisNonceStore

SECRET = "prod-secret-key-32chars-minimum!!!!!"
URL = "redis://cache.test:6379/0"


@pytest.fixture(autouse=True)
def _one_redis(monkeypatch):
    server = fakeredis.FakeServer()

    def from_url(_url, *, decode_responses=False, **_kw):
        return fakeredis.FakeRedis(server=server, decode_responses=decode_responses)

    monkeypatch.setattr(redis.Redis, "from_url", from_url)
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("UXCOMPOSE_STATE_STORE", raising=False)


def _boot(cfg, **kw):
    return Channel.boot(config=cfg, **kw).registry


def _create(cfg, **kw):
    return create_channel(config=cfg, **kw)[0]


def _from_config(cfg, **kw):
    reg = ActionRegistry.from_config(cfg, **kw)
    mount_channel(FastAPI(), reg, config=cfg)
    return reg


def _assign_later(cfg):
    reg = ActionRegistry.from_config(ChannelConfig.development(SECRET, cek=cfg.cek))
    reg.nonce_store, reg.idempotency_store = RedisNonceStore(URL), RedisIdempotencyStore(URL)
    return Channel(reg, config=cfg).registry


def _nonce():
    return {"nonce_store": RedisNonceStore(URL)}


def _idem():
    return {"idempotency_store": RedisIdempotencyStore(URL)}


SHARED = {
    "boot with_redis": lambda cfg: _boot(cfg.with_redis(URL)),
    "boot redis_url=": lambda cfg: _boot(cfg, redis_url=URL),
    "create_channel with_redis": lambda cfg: _create(cfg.with_redis(URL)),
    "create_channel redis_url=": lambda cfg: _create(cfg, redis_url=URL),
    "create_channel without config": lambda cfg: create_channel(
        SECRET, environment="production", redis_url=URL, cek=cfg.cek
    )[0],
    "boot both stores": lambda cfg: _boot(cfg, **_nonce(), **_idem()),
    "boot both stores, auto_redis=False": lambda cfg: _boot(
        cfg.with_redis(URL), auto_redis=False, **_nonce(), **_idem()
    ),
    "boot URL and nonce_store": lambda cfg: _boot(cfg.with_redis(URL), **_nonce()),
    "boot URL and idempotency_store": lambda cfg: _boot(cfg.with_redis(URL), **_idem()),
    "boot URL and memory state": lambda cfg: _boot(cfg.with_redis(URL), state=MemoryStateStore()),
    "from_config both stores": lambda cfg: _from_config(cfg, **_nonce(), **_idem()),
    "stores assigned later": lambda cfg: _assign_later(cfg),
}

both = "nonce_store, idempotency_store"
REFUSED = {
    "boot nothing": (both, _boot),
    "boot URL, auto_redis=False": (both, lambda cfg: _boot(cfg.with_redis(URL), auto_redis=False)),
    "boot only nonce_store": ("idempotency_store", lambda cfg: _boot(cfg, **_nonce())),
    "boot only idempotency_store": ("nonce_store", lambda cfg: _boot(cfg, **_idem())),
    "boot memory nonce_store": (both, lambda cfg: _boot(cfg, nonce_store=MemoryNonceStore())),
    "boot URL and memory nonce_store": (
        "nonce_store",
        lambda cfg: _boot(cfg.with_redis(URL), nonce_store=MemoryNonceStore()),
    ),
    "boot URL and memory idempotency_store": (
        "idempotency_store",
        lambda cfg: _boot(cfg.with_redis(URL), idempotency_store=MemoryIdempotencyStore()),
    ),
    "create_channel nothing": (both, _create),
    "create_channel without config": (
        both,
        lambda cfg: create_channel(SECRET, environment="production", cek=cfg.cek),
    ),
    "from_config": (both, _from_config),
    "from_config with a URL": (both, lambda cfg: _from_config(cfg.with_redis(URL))),
}


@pytest.fixture(params=["require", "off"])
def cfg(request):
    return ChannelConfig.production(SECRET, cek=request.param)


@pytest.mark.parametrize("setup", SHARED.values(), ids=SHARED)
def test_a_second_worker_refuses_the_used_cap_and_replays_the_key(cfg, setup):
    runs = []
    first, second = setup(cfg), setup(cfg)
    for reg in (first, second):
        reg.register("pay", lambda: runs.append(1) or Result.success())

    once = first.mint("pay", {}, once=True)
    assert first.dispatch(Intent(action="pay", args={}, cap=once)).ok
    assert second.dispatch(Intent(action="pay", args={}, cap=once)).error.code == "unauthorized"
    assert len(runs) == 1

    keyed = Intent(action="pay", args={}, cap=first.mint("pay", {}), idempotency_key="k")
    assert first.dispatch(keyed).ok and second.dispatch(keyed).ok
    assert len(runs) == 2


@pytest.mark.parametrize("missing, setup", REFUSED.values(), ids=REFUSED)
def test_production_refuses_to_start_without_both(cfg, missing, setup):
    with pytest.raises(ValueError, match=rf"durable stores.* missing: {missing}\. ") as err:
        setup(cfg)
    for name in ("REDIS_URL", "auto_redis=False", "allow_memory_stores=True"):
        assert name in str(err.value)


@pytest.mark.parametrize("mount, app", [
    (mount_channel, FastAPI), (starlette_host.mount_channel, Starlette),
])
def test_mounting_a_registry_without_a_config_is_checked_too(cfg, mount, app):
    with pytest.raises(ValueError, match=f"missing: {both}"):
        mount(app(), ActionRegistry(SECRET), config=cfg)
    mount(app(), ActionRegistry(SECRET, **_nonce(), **_idem()), config=cfg)


@pytest.mark.parametrize("built_with", [None, ChannelConfig.development(SECRET)])
def test_a_channel_checks_a_registry_built_for_something_else(cfg, built_with):
    """``Channel`` gives a registry without stores memory ones, so it has to ask first."""
    with pytest.raises(ValueError, match=f"missing: {both}"):
        Channel(ActionRegistry(SECRET, config=built_with), config=cfg)
    Channel(ActionRegistry(SECRET, config=built_with, **_nonce(), **_idem()), config=cfg)


def test_the_message_names_the_store_that_a_shared_state_can_give(tmp_path):
    cfg = ChannelConfig.production(SECRET)
    state = FileStateStore(tmp_path / "s.sqlite")
    try:
        with pytest.raises(ValueError, match=r"nonce_store=StateNonceStore\(state\)"):
            _boot(cfg, state=state, **_idem())
        _boot(cfg, state=state, nonce_store=StateNonceStore(state), **_idem())
    finally:
        state.close()


@pytest.mark.parametrize("setup", [
    lambda cfg: _boot(cfg, app=FastAPI()),
    lambda cfg: _create(cfg, app=FastAPI()),
    _from_config,
    lambda cfg: mount_channel(FastAPI(), ActionRegistry(SECRET), config=cfg),
    lambda cfg: mount_channel(
        FastAPI(), Channel(ActionRegistry(SECRET), config=cfg).registry, config=cfg
    ),
    lambda cfg: mount_channel(
        FastAPI(), Channel(ActionRegistry.from_config(cfg)).registry, config=cfg
    ),
], ids=["boot", "create_channel", "from_config", "mount only", "Channel", "Channel without config"])
def test_one_worker_may_opt_in_to_memory_and_the_log_says_so_once(cfg, setup, caplog):
    setup(ChannelConfig.production(SECRET, cek=cfg.cek, allow_memory_stores=True))
    (record,) = [r for r in caplog.records if "allow_memory_stores" in r.getMessage()]
    for words in ("nonce_store and idempotency_store", "once-Cap or confirmation again", "second worker or a restart"):
        assert words in record.getMessage()


def test_a_shared_nonce_store_wins_over_a_file_on_one_machine(tmp_path):
    files = [FileStateStore(tmp_path / f"{n}.sqlite") for n in "ab"]
    try:
        cfg = ChannelConfig.production(SECRET)
        first, second = (_boot(cfg, state=f, **_nonce(), **_idem()) for f in files)
        for reg in (first, second):
            reg.register("pay", Result.success)
        cap = first.mint("pay", {}, once=True)
        assert first.dispatch(Intent(action="pay", args={}, cap=cap)).ok
        assert not second.dispatch(Intent(action="pay", args={}, cap=cap)).ok
    finally:
        for f in files:
            f.close()


def test_an_unreachable_nonce_store_refuses_the_cap():
    class Down:
        def use_once(self, key, *, ttl_s):
            raise ConnectionError("down")

    reg = _create(ChannelConfig.production(SECRET), nonce_store=Down(), **_idem())
    reg.register("pay", Result.success)
    cap = reg.mint("pay", {}, once=True)
    assert reg.dispatch(Intent(action="pay", args={}, cap=cap)).error.code == "unauthorized"