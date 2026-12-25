"""Production factory + doctor refuse silent memory stores."""

from __future__ import annotations

import logging
import sys

import fakeredis
import pytest

from ux_channel import Channel, ChannelConfig
from ux_channel.devtools.doctor import production_go_nogo
from ux_channel.realtime.webrtc import get_rtc_store, reset_rtc_store
from ux_channel.redis_extra import RedisIdempotencyStore, RedisNonceStore
from ux_channel.transport.outbox import attach_outbox


def test_production_defaults_disallow_memory():
    cfg = ChannelConfig.production("s" * 32)
    assert cfg.allow_memory_stores is False
    assert cfg.max_cap_age == 900


def test_doctor_nogo_on_memory_without_redis():
    cfg = ChannelConfig.production("s" * 32, allow_memory_stores=True)
    report = production_go_nogo(cfg)
    assert report["ok"] is False
    assert any("memory" in x.lower() or "redis" in x.lower() for x in report["no_go"])


@pytest.fixture
def one_redis(monkeypatch):
    """Every Redis client of the package is this one."""
    fake = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr("ux_channel.redis_extra._client", lambda url: fake)
    monkeypatch.setattr("ux_channel.host.channel._ping_redis", lambda url: None)
    reset_rtc_store()
    yield
    reset_rtc_store()


@pytest.mark.parametrize("where", ["env", "argument", "config", "env, secret only"])
def test_every_backend_and_the_doctor_see_the_redis_of_the_channel(where, one_redis, monkeypatch):
    url = "redis://cache:6379/0"
    start = {"config": ChannelConfig.production("s" * 32)}
    if where.startswith("env"):
        monkeypatch.setenv("REDIS_URL", url)
    if where == "env, secret only":
        start = {"secret": "s" * 32, "environment": "production"}
    elif where == "argument":
        start["redis_url"] = url
    elif where == "config":
        start["config"] = ChannelConfig.production("s" * 32, redis_url=url)
    ch = Channel.boot(**start)
    used = [ch.registry.nonce_store, ch.state, get_rtc_store(ch.config), attach_outbox(ch)]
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
    assert Channel.boot(config=ChannelConfig.production("s" * 32), **stores).doctor()["go"]


def test_doctor_nogo_when_redis_is_set_and_not_used(monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://cache:6379/0")
    cfg = ChannelConfig.production("s" * 32, allow_memory_stores=True)
    assert not Channel.boot(config=cfg, auto_redis=False).doctor()["go"]


def test_doctor_go_with_redis_url():
    cfg = ChannelConfig.production("s" * 32, redis_url="redis://localhost:6379/0")
    report = production_go_nogo(cfg)
    assert report["go"] is True
    assert report["ok"] is True


def test_boot_still_refuses_prod_without_durable_or_opt_in():
    from ux_channel.host.factory import create_channel

    cfg = ChannelConfig.production("s" * 32)
    with pytest.raises(ValueError, match="durable stores"):
        create_channel(config=cfg, app=None, host=None)


def test_production_redis_url_without_redis_extra_refuses(monkeypatch):
    from ux_channel.host.factory import create_channel

    monkeypatch.setitem(sys.modules, "redis", None)  # import redis -> ImportError
    cfg = ChannelConfig.production("s" * 32, redis_url="redis://localhost:6379/0")
    with pytest.raises(RuntimeError, match=r"ux-channel\[redis\]"):
        create_channel(config=cfg, app=None, host=None)
    with pytest.raises(ImportError, match=r"ux-channel\[redis\]"):  # own stores: revokes
        create_channel(
            config=cfg, app=None, host=None, nonce_store=object(), idempotency_store=object()
        )


def test_dev_redis_url_without_redis_extra_warns(monkeypatch, caplog):
    from ux_channel.host.factory import create_channel

    monkeypatch.setitem(sys.modules, "redis", None)
    with caplog.at_level(logging.WARNING, logger="ux_channel.host.factory"):
        create_channel("s" * 32, redis_url="redis://localhost:6379/0", app=None, host=None)
    assert any(
        r.levelno == logging.WARNING and "redis extra is missing" in r.getMessage()
        for r in caplog.records
    )
    assert "ticket revokes stay per-process" in caplog.text
