"""auth=True must see dispatch(principal=); async hooks run on async_dispatch."""

from __future__ import annotations

import asyncio

import pytest

from ux_channel import Channel, Intent, Principal, Result
from ux_channel.host.registry import AsyncDispatchRequired

SECRET = "dev-secret-key-32chars-minimum!!!!"


def test_auth_true_accepts_dispatch_principal():
    ch = Channel.boot(secret=SECRET)

    @ch.on(name="Sec.x", auth=True)
    async def sec():
        return ch.done(notice="ok")

    # Async handlers and hooks need async_dispatch; sync dispatch refuses them (6e56a68).
    r = asyncio.run(
        ch.registry.async_dispatch(Intent(action="Sec.x", args={}, cap=ch.mint("Sec.x", {})))
    )
    assert not r.ok and r.error and r.error.code == "unauthorized"

    r = asyncio.run(
        ch.registry.async_dispatch(
            Intent(action="Sec.x", args={}, cap=ch.mint("Sec.x", {})),
            principal=Principal.of("user-1"),
        )
    )
    assert r.ok


def test_async_before_hook_on_async_dispatch():
    ch = Channel.boot(secret=SECRET)

    @ch.before
    async def deny(intent, args):
        if intent.action == "H.block":
            return Result.failure("forbidden", "blocked")
        return None

    @ch.on(name="H.block")
    def block():
        return ch.done(notice="nope")

    r = asyncio.run(
        ch.registry.async_dispatch(Intent(action="H.block", args={}, cap=ch.mint("H.block", {})))
    )
    assert not r.ok
    assert r.error and r.error.code == "forbidden"


@pytest.mark.xfail(
    strict=True,
    raises=AsyncDispatchRequired,
    reason="async_dispatch finalizes through sync _finalize; "
    "https://github.com/bitplorer/ux-channel/issues/91",
)
def test_async_after_hook_on_async_dispatch():
    ch = Channel.boot(secret=SECRET)
    seen = []

    @ch.after
    async def mark(intent, result):
        seen.append(intent.action)
        return result

    @ch.on(name="H.ok")
    def ok():
        return ch.done(notice="y")

    r = asyncio.run(
        ch.registry.async_dispatch(Intent(action="H.ok", args={}, cap=ch.mint("H.ok", {})))
    )
    assert r.ok
    assert seen == ["H.ok"]
