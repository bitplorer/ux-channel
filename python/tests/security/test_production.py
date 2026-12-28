"""Production readiness: config, rate limit, timeout, security helpers."""

import asyncio
import secrets

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import ActionRegistry, Result, toast
from ux_channel.host.config import ChannelConfig
from ux_channel.security.ratelimit import MemoryRateLimiter
from ux_channel.security.security import content_length_ok, origin_allowed
from ux_channel.protocol.types import Intent


def test_production_rejects_weak_secret():
    with pytest.raises(ValueError):
        ChannelConfig.production("short")


def test_production_config_ok():
    sec = secrets.token_urlsafe(48)
    cfg = ChannelConfig.production(sec)
    assert cfg.expose_internal_errors is False
    assert cfg.require_cap is True


def test_from_config_installs_hooks():
    sec = secrets.token_urlsafe(48)
    cfg = ChannelConfig.production(
        sec, rate_limit_per_minute=1000, rate_limit_burst=100, allow_memory_stores=True
    )
    reg = ActionRegistry.from_config(cfg)

    @reg.action("ping")
    def ping():
        return Result.success(toast("ok"))

    cap = reg.mint("ping", {})
    r = reg.dispatch(Intent(action="ping", args={}, cap=cap))
    assert r.ok


def test_rate_limiter():
    lim = MemoryRateLimiter(rate_per_minute=60, burst=2)
    assert lim.allow("a")
    assert lim.allow("a")
    assert not lim.allow("a")


@pytest.mark.asyncio
async def test_action_timeout():
    reg = ActionRegistry(
        secret="test-secret-key-32chars-minimum!!",
        require_cap=False,
        action_timeout_s=0.05,
    )

    @reg.action("slow")
    async def slow():
        await asyncio.sleep(1.0)
        return Result.success(toast("nope"))

    r = await reg.async_dispatch(Intent(action="slow"))
    assert not r.ok
    assert r.error.code == "timeout"


def test_origin_allowed():
    assert origin_allowed(None, allowed_origins=(), enforce_same_origin=True)
    assert origin_allowed(
        "http://localhost:8080",
        allowed_origins=(),
        enforce_same_origin=True,
        request_host="localhost:8080",
    )
    assert not origin_allowed(
        "http://evil.com",
        allowed_origins=(),
        enforce_same_origin=True,
        request_host="localhost:8080",
    )
    assert origin_allowed(
        "https://app.example.com",
        allowed_origins=("https://app.example.com",),
        enforce_same_origin=False,
    )


@pytest.mark.parametrize(
    ("origin", "host", "same"),
    [
        ("http://[::1]:8000", "[::1]:8000", True),
        ("http://[::1]", "[::1]", True),
        ("http://[::1]:8000", "[::2]:8000", False),
        ("http://127.0.0.1:8000", "[::1]:8000", False),
        ("https://App.Example", "app.example:443", True),
        ("https://app.example", "APP.EXAMPLE", True),
        # A browser sends the dot in both headers, and takes the two names for two hosts.
        ("https://app.example.", "app.example.", True),
        ("https://app.example.", "app.example", False),
        # Broken values name no host, not even the same one.
        ("http://[::1", "[::1", False),
        ("http://[::1]x", "[::1]x", False),
        ("http://::1", "::1", False),
        ("http://app.example:x", "app.example:x", False),
        ("http://a@app.example", "app.example", False),
        ("http://app.example/x", "app.example", False),
        ("http://app.example", "app.example/x", False),
        ("http://app.example", "app.example x", False),
        ("app.example", "app.example", False),
        ("http://", ":80", False),
    ],
)
def test_origin_and_host_are_read_the_same_way(origin, host, same):
    rule = {"allowed_origins": (), "enforce_same_origin": True, "request_host": host}
    assert origin_allowed(origin, **rule) is same


def test_content_length():
    assert content_length_ok("100", 1000)
    assert not content_length_ok("99999", 1000)


@pytest.mark.asyncio
async def test_dispatch_from_async_raises():
    reg = ActionRegistry(secret="test-secret-key-32chars-minimum!!", require_cap=False)

    @reg.action("t")
    def t():
        return Result.success()

    with pytest.raises(RuntimeError, match="async_dispatch"):
        reg.dispatch(Intent(action="t"))


def test_fastapi_production_mount():
    sec = secrets.token_urlsafe(48)
    cfg = ChannelConfig.production(
        sec,
        allow_memory_stores=True,
        health_list_actions=False,
        rate_limit_per_minute=600,
        rate_limit_burst=100,
        enforce_same_origin=False,
        require_channel_header=True,
    )
    app = FastAPI()
    reg = ActionRegistry.from_config(cfg)

    @reg.action("ping")
    def ping():
        return Result.success(toast("p"))

    from ux_channel.asgi.fastapi import mount_channel

    mount_channel(app, reg, config=cfg)
    client = TestClient(app)
    h = client.get("/ux-channel/health")
    assert h.status_code == 200
    assert "actions" not in h.json()
    rdy = client.get("/ux-channel/ready")
    assert rdy.status_code == 200
    cap = reg.mint("ping", {})
    res = client.post(
        "/ux-channel/action",
        json={"v": "1", "action": "ping", "args": {}, "cap": cap},
        headers={"Accept": "application/uid+json", "X-Channel": "1"},
    )
    assert res.status_code == 200
