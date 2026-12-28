"""`cap_expired` is the answer only when the lifetime is all that is wrong with a Cap (#275)."""

from __future__ import annotations

import asyncio
import time

import pytest

from ux_channel import Channel, ChannelConfig, Principal
from ux_channel.asgi.core import status_for
from ux_channel.protocol.capability import CapError, CapExpired, CapService
from ux_channel.protocol.errors import ActionError

SECRET = "kkkk-only-0123456789-abcdefghijklm"


@pytest.fixture(params=["require", "off"])
def desk(request):
    ch = Channel.boot(
        config=ChannelConfig.production(SECRET, allow_memory_stores=True, cek=request.param)
    )
    ch.ran = []

    @ch.registry.action("pay")
    def pay(n: int = 0):
        ch.ran.append(n)
        return []

    @ch.registry.action("other")
    def other(n: int = 0):
        ch.ran.append(n)
        return []

    return ch


def _expired(ch, **claims):
    return ch.mint("pay", {"n": 1}, not_after=time.time() - 1, **claims)


def _send(ch, cap, action="pay", n=1, principal=None, **more):
    return ch.registry.dispatch(
        {"action": action, "args": {"n": n}, "cap": cap, **more}, principal=principal
    )


@pytest.mark.parametrize("once", [False, True])
def test_a_cap_that_is_only_too_old(desk, once):
    r = _send(desk, _expired(desk, once=once))
    assert (r.error.code, r.error.details) == ("cap_expired", {"once": once})
    assert status_for(r) == 401 and r.meta["error_kind"] == "auth"
    assert desk.ran == []


def test_an_expired_cap_of_the_right_subject(desk):
    ann = Principal.of("ann")
    assert _send(desk, _expired(desk, sub="ann"), principal=ann).error.code == "cap_expired"


@pytest.mark.parametrize(
    "refused",
    [
        lambda ch: _send(ch, _expired(ch)[:-10] + "0" * 10),
        lambda ch: _send(ch, _expired(Channel.boot(
            config=ChannelConfig.production("zzzz-only-0123456789-abcdefghijklm", allow_memory_stores=True, cek=ch.config.cek)
        ))),
        lambda ch: _send(ch, _expired(ch), n=2),
        lambda ch: _send(ch, _expired(ch), action="other"),
        lambda ch: _send(ch, _expired(ch, sub="ann")),
        lambda ch: _send(ch, _expired(ch, sub="ann"), principal=Principal.of("bob")),
    ],
    ids=["signature", "other key", "other args", "other action", "no visitor", "other visitor"],
)
def test_any_other_fault_is_answered_as_before(desk, refused):
    r = refused(desk)
    assert (r.error.code, r.error.details) == ("unauthorized", None)
    assert desk.ran == []


@pytest.mark.parametrize("bind", [False, True])
@pytest.mark.parametrize("cek", ["require", "off"])
@pytest.mark.parametrize("minted,sent_by", [("ann", "bob"), ("ann", None)])
@pytest.mark.parametrize("old", [False, True])
def test_a_page_from_before_the_sign_in_says_so(cek, bind, minted, sent_by, old, caplog):
    """The visitor signed in or out in another tab, maybe long ago. The reason stays in the log."""
    config = ChannelConfig.production(SECRET, allow_memory_stores=True, cek=cek, bind_cap_to_principal=bind)
    ch = Channel.boot(config=config)
    ch.registry.action("pay")(lambda n=0: pytest.fail("ran"))
    cap = ch.mint("pay", {"n": 1}, sub=minted, **({"not_after": time.time() - 5} if old else {}))
    with caplog.at_level("INFO"):
        r = _send(ch, cap, principal=sent_by and Principal.of(sent_by))
    assert r.error.code == "unauthorized"
    assert r.error.message == "Your sign-in changed since this page was loaded. Load the page again."
    assert "subject" in caplog.text


def test_a_used_once_cap_is_used_not_expired():
    ch = Channel.boot(config=ChannelConfig.production(SECRET, allow_memory_stores=True))
    ch.registry.action("pay")(lambda n=0: [])
    cap = ch.mint("pay", {"n": 1}, once=True)
    assert _send(ch, cap).ok
    ch.registry._caps.host.caps.now_fn = lambda: time.time() + 1000
    assert _send(ch, cap).error.code == "unauthorized"
    assert _send(ch, cap, idempotency_key="k").error.code == "unauthorized"


def test_a_cap_that_ends_while_the_call_waits():
    ch = Channel.boot(config=ChannelConfig.production(SECRET, allow_memory_stores=True))
    ran = []
    ch.registry.action("pay")(lambda n=0: ran.append(n))

    @ch.before
    def slow(intent, args):
        ch.registry._caps.host.caps.now_fn = lambda: time.time() + 1000

    r = _send(ch, ch.mint("pay", {"n": 1}, once=True))
    assert r.error.code == "cap_expired" and ran == []


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("how", ["return", "raise", "after", "after a failure", "before"])
def test_the_expired_cap_of_another_call_is_not_the_callers(desk, how, mode):
    """`cap_expired` makes the page repeat the call, so an action that ran never answers it."""

    inner = _send(desk, _expired(desk))
    assert inner.error.code == "cap_expired"

    @desk.registry.action("outer")
    def outer():
        desk.ran.append("outer")
        if how == "raise":
            raise ActionError(inner.error.code, inner.error.message)
        if how == "after a failure":
            raise ActionError("conflict", "no")
        return inner if how == "return" else []

    if how == "before":
        desk.before(lambda i, a: inner)
    if how.startswith("after"):
        desk.after(lambda i, r: inner)
    intent = {"action": "outer", "args": {}, "cap": desk.mint("outer", {})}
    run = desk.registry
    r = run.dispatch(intent) if mode == "sync" else asyncio.run(run.async_dispatch(intent))
    assert (r.error.code, r.error.details) == ("unauthorized", None)
    assert desk.ran == ([] if how == "before" else ["outer"])


def test_classic_cap_past_its_max_age():
    caps = CapService(SECRET)
    cap = caps.mint("pay", {"n": 1})
    with pytest.raises(CapExpired) as late:
        caps.verify(cap, "pay", {"n": 1}, max_age=-1)
    assert late.value.claims["action"] == "pay"
    with pytest.raises(CapError, match="args mismatch"):
        caps.verify(cap, "pay", {"n": 2}, max_age=-1)
