"""One Redis URL for every backend; a failed Redis state attach never hides in prod."""
from __future__ import annotations

import pytest

import ux_channel.redis_extra as redis_extra
from ux_channel import Channel
from ux_channel.host.config import ChannelConfig
from ux_channel.host.stores import FileStateStore, MemoryStateStore
from ux_channel.redis_extra import RedisNonceStore, RedisStateStore

SECRET = "dev-secret-key-32chars-minimum!!!!"
URL = "redis://127.0.0.1:6390/3"  # never connected: redis clients are lazy


def _port(store) -> int:
    return store.r.connection_pool.connection_kwargs["port"]


def test_env_redis_url_reaches_state_like_nonce(tmp_path, monkeypatch):
    monkeypatch.setenv("REDIS_URL", URL)
    monkeypatch.setenv("UXCOMPOSE_STATE_STORE", str(tmp_path / "x.sqlite"))
    cfg = ChannelConfig.development(secret=SECRET)
    assert cfg.redis_url is None
    ch = Channel.boot(config=cfg)
    assert isinstance(ch.registry.nonce_store, RedisNonceStore)
    assert isinstance(ch.state, RedisStateStore)
    assert _port(ch.state) == _port(ch.registry.nonce_store) == 6390


def test_file_store_used_without_any_redis_url(tmp_path, monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setenv("UXCOMPOSE_STATE_STORE", str(tmp_path / "x.sqlite"))
    ch = Channel.boot(config=ChannelConfig.development(secret=SECRET))
    assert isinstance(ch.state, FileStateStore)
    ch.state.close()


def test_auto_redis_false_ignores_env(monkeypatch):
    monkeypatch.setenv("REDIS_URL", URL)
    monkeypatch.delenv("UXCOMPOSE_STATE_STORE", raising=False)
    ch = Channel.boot(config=ChannelConfig.development(secret=SECRET), auto_redis=False)
    assert isinstance(ch.state, MemoryStateStore)


class _Broken:
    def __init__(self, *a, **k):
        raise ConnectionError("redis attach broke")


def test_production_failed_redis_state_attach_raises(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setattr(redis_extra, "RedisStateStore", _Broken)
    cfg = ChannelConfig.production(SECRET).with_redis(URL)
    with pytest.raises(RuntimeError, match="RedisStateStore attach failed"):
        Channel.boot(config=cfg)


def test_development_failed_redis_state_attach_warns(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("UXCOMPOSE_STATE_STORE", raising=False)
    monkeypatch.setattr(redis_extra, "RedisStateStore", _Broken)
    with pytest.warns(RuntimeWarning, match="MemoryStateStore"):
        ch = Channel.boot(config=ChannelConfig.development(secret=SECRET), redis_url=URL)
    assert isinstance(ch.state, MemoryStateStore)


@pytest.mark.parametrize(
    "boot",
    [
        lambda client: Channel.boot(secret=SECRET, redis_url=client),
        lambda client: Channel.boot(config=ChannelConfig.development(SECRET, redis_url=client)),
        lambda client: Channel.boot(config=ChannelConfig.development(SECRET).with_redis(client)),
    ],
    ids=["argument", "config", "with_redis"],
)
def test_a_client_instead_of_a_url_is_refused(boot):
    client = redis_extra._client("redis://:hunter2pw@cache:6379/0")
    with pytest.raises(TypeError, match=r"takes a URL, not a Redis\..*nonce_store=") as err:
        boot(client)
    assert "hunter2pw" not in str(err.value)


def test_mcp_session_store_uses_the_same_env_url(monkeypatch):
    from fastapi import FastAPI

    from ux_channel.mcp import sessions

    monkeypatch.setenv("REDIS_URL", URL)
    monkeypatch.delenv("UXCOMPOSE_STATE_STORE", raising=False)
    cfg = ChannelConfig.development(secret=SECRET, mount_agent_mcp=True)
    ch = Channel.boot(FastAPI(), config=cfg)
    assert isinstance(ch.registry.mcp_sessions, sessions.RedisMcpSessionStore)
    assert isinstance(ch.state, RedisStateStore)


def test_production_unreachable_redis_refuses_boot_without_password(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    cfg = ChannelConfig.production(SECRET).with_redis("redis://:hunter2pw@127.0.0.1:1/0")
    with pytest.raises(RuntimeError, match="RedisStateStore attach failed") as err:
        Channel.boot(config=cfg)
    assert "hunter2pw" not in str(err.value)


class _BrokenWithSecret:
    def __init__(self, *a, **k):
        raise ValueError("redis://:hunter2pw@cache:6379/0 is bad")


def test_production_refusal_message_has_no_url(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setattr(redis_extra, "RedisStateStore", _BrokenWithSecret)
    cfg = ChannelConfig.production(SECRET).with_redis(URL)
    with pytest.raises(RuntimeError) as err:
        Channel.boot(config=cfg)
    assert "hunter2pw" not in str(err.value)


def test_auto_redis_false_with_config_url_keeps_state_and_nonce_together(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("UXCOMPOSE_STATE_STORE", raising=False)
    cfg = ChannelConfig.development(secret=SECRET, redis_url=URL)
    ch = Channel.boot(config=cfg, auto_redis=False)
    assert not isinstance(ch.registry.nonce_store, RedisNonceStore)
    assert isinstance(ch.state, MemoryStateStore)


def test_auto_redis_false_env_redis_url_keeps_file_store(tmp_path, monkeypatch):
    monkeypatch.setenv("REDIS_URL", URL)
    monkeypatch.setenv("UXCOMPOSE_STATE_STORE", str(tmp_path / "x.sqlite"))
    ch = Channel.boot(config=ChannelConfig.development(secret=SECRET), auto_redis=False)
    assert isinstance(ch.state, FileStateStore)
    ch.state.close()


def test_development_failed_redis_state_falls_back_to_file(tmp_path, monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setenv("UXCOMPOSE_STATE_STORE", str(tmp_path / "x.sqlite"))
    monkeypatch.setattr(redis_extra, "RedisStateStore", _Broken)
    with pytest.warns(RuntimeWarning):
        ch = Channel.boot(config=ChannelConfig.development(secret=SECRET), redis_url=URL)
    assert isinstance(ch.state, FileStateStore)
    ch.state.close()


def test_auto_redis_false_keeps_mcp_sessions_off_redis(monkeypatch):
    from fastapi import FastAPI

    from ux_channel.mcp import sessions

    monkeypatch.setenv("REDIS_URL", URL)
    monkeypatch.delenv("UXCOMPOSE_STATE_STORE", raising=False)
    cfg = ChannelConfig.development(secret=SECRET, mount_agent_mcp=True)
    ch = Channel.boot(FastAPI(), config=cfg, auto_redis=False)
    assert isinstance(ch.registry.mcp_sessions, sessions.MemoryMcpSessionStore)
    assert isinstance(ch.state, MemoryStateStore)
