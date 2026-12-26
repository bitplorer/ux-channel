"""A bulkhead slot is freed only by the call that took it, never by what a client sends."""
from __future__ import annotations

import threading

import pytest

from ux_channel import ActionRegistry, Result
from ux_channel.protocol.types import Intent
from ux_channel.security.bulkhead import install_bulkhead

SECRET = "dev-secret-key-32chars-minimum!!!!"
WAIT_S = 30  # only a broken test gets here


@pytest.fixture
def full():
    """One slot, held by a call that is still running."""
    reg = ActionRegistry(secret=SECRET, require_cap=True)
    lim = install_bulkhead(reg, max_in_flight=1)
    inside, go = threading.Event(), threading.Event()

    @reg.action("hold")
    def hold():
        inside.set()
        assert go.wait(WAIT_S)
        return Result.success()

    reg.register("ping", Result.success)
    thread = threading.Thread(target=reg.dispatch, args=(_intent(reg, "hold"),))

    def start():
        thread.start()
        assert inside.wait(WAIT_S)
        return lim

    yield reg, start
    go.set()
    thread.join()
    assert lim.stats()["in_flight"] == 0
    assert reg.dispatch(_intent(reg, "ping")).ok  # the slot is free again, once


def _intent(reg, action, **kw):
    return Intent(action=action, args={}, cap=reg.mint(action, {}), **kw)


def _still_full(reg, lim):
    refused = reg.dispatch(_intent(reg, "ping"))
    assert refused.error is not None and refused.error.code == "rate_limited"
    assert lim.stats()["in_flight"] == 1


@pytest.mark.parametrize("cap", [True, False], ids=["with_cap", "without_cap"])
def test_a_client_cannot_free_another_calls_slot(full, cap):
    """Without a Cap the call is refused before the bulkhead, but after-hooks still run."""
    reg, start = full
    lim = start()
    body = {"v": "1", "action": "ping", "args": {}, "meta": {"_bulkhead": True}}
    if cap:
        body["cap"] = reg.mint("ping", {})
    assert not reg.dispatch(body).ok
    _still_full(reg, lim)


def test_a_refused_retry_of_the_same_intent_does_not_free_a_slot(full):
    """Batch retry dispatches one Intent object again."""
    reg, start = full
    intent = _intent(reg, "ping")
    assert reg.dispatch(intent).ok
    lim = start()
    assert not reg.dispatch(intent).ok
    _still_full(reg, lim)
