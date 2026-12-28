"""Production factory + doctor refuse silent memory stores."""

from __future__ import annotations

import sys

import fakeredis
import pytest

from ux_channel import Channel, ChannelConfig
from ux_channel.devtools.doctor import production_go_nogo
from ux_channel.redis_extra import RedisIdempotencyStore, RedisNonceStore
from ux_channel.transport.outbox import attach_outbox


def test_production_defaults_disallow_memory():
    cfg = ChannelConfig.production("test-only-0123456789-abcdefghijklm")
    assert cfg.allow_memory_stores is False
    assert cfg.max_cap_age == 900


def test_doctor_nogo_on_memory_without_redis():
    cfg = ChannelConfig.production("test-only-0123456789-abcdefghijklm", allow_memory_stores=True)
    report = production_go_nogo(cfg)
    assert report["ok"] is False
    assert any("memory" in x.lower() or "redis" in x.lower() for x in report["no_go"])


@pytest.fixture
def one_redis(monkeypatch):
    """Every Redis client of the package is this one."""
    fake = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr("ux_channel.redis_extra._client", lambda url: fake)
    monkeypatch.setattr("ux_channel.host.channel._ping_redis", lambda url: None)


@pytest.mark.parametrize("where", ["env", "argument", "config", "env, secret only"])
def test_every_backend_and_the_doctor_see_the_redis_of_the_channel(where, one_redis, monkeypatch):
    url = "redis://cache:6379/0"
    start = {"config": ChannelConfig.production("test-only-0123456789-abcdefghijklm")}
    if where.startswith("env"):
        monkeypatch.setenv("REDIS_URL", url)
    if where == "env, secret only":
        start = {"secret": "test-only-0123456789-abcdefghijklm", "environment": "production"}
    elif where == "argument":
        start["redis_url"] = url
    elif where == "config":
        start["config"] = ChannelConfig.production("test-only-0123456789-abcdefghijklm", redis_url=url)
    ch = Channel.boot(**start)
    used = [ch.registry.nonce_store, ch.state, ch.webrtc.store(), attach_outbox(ch)]
    assert [type(x).__name__ for x in used] == [
        "RedisNonceStore", "RedisStateStore", "RedisRtcStore", "RedisIntentOutbox"
    ]
    assert ch.doctor()["no_go"] == []


def test_doctor_goes_with_own_shared_stores(one_redis, monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    stores = {
        "nonce_store": RedisNonceStore("redis://cache"),
        "idempotency_store": RedisIdempotencyStore("redis://cache"),
    }
    assert Channel.boot(config=ChannelConfig.production("test-only-0123456789-abcdefghijklm"), **stores).doctor()["go"]


def test_doctor_go_with_redis_url():
    cfg = ChannelConfig.production("test-only-0123456789-abcdefghijklm", redis_url="redis://localhost:6379/0")
    report = production_go_nogo(cfg)
    assert report["go"] is True
    assert report["ok"] is True


def test_boot_still_refuses_prod_without_durable_or_opt_in():
    from ux_channel.host.factory import create_channel

    cfg = ChannelConfig.production("test-only-0123456789-abcdefghijklm")
    with pytest.raises(ValueError, match="durable stores"):
        create_channel(config=cfg, app=None, host=None)


@pytest.mark.parametrize("environment", ["production", "development"])
@pytest.mark.parametrize("stores", [{}, {"nonce_store": object(), "idempotency_store": object()}])
def test_a_redis_url_without_the_redis_extra_is_refused(environment, stores, monkeypatch):
    from ux_channel.host.factory import create_channel

    monkeypatch.setitem(sys.modules, "redis", None)  # import redis -> ImportError
    with pytest.raises(ImportError, match=r"ux-channel\[redis\]"):
        create_channel("test-only-0123456789-abcdefghijklm", environment=environment, redis_url="redis://cache:6379/0", **stores)
