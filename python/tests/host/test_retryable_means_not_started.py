"""``retryable`` says that the action has not started. Nobody repeats work that may be done."""

from __future__ import annotations

import asyncio
import threading
from contextvars import ContextVar

import pytest

from gate.test_expired_cap_client import _run
from ux_channel import Channel, ChannelConfig
from ux_channel.protocol.errors import ActionError
from ux_channel.protocol.types import Result
from ux_channel.transport.batch import dispatch_batch_async

STOPPED = "This took too long and was stopped. Part of it may be done, so check before you try again."


@pytest.fixture
def ch():
    config = ChannelConfig.development(secret="retryable-means-not-started-32-chars", action_timeout_s=0.05)
    return Channel.boot(config=config)


def intent(ch):
    return {"action": "pay", "args": {}, "cap": ch.mint("pay")}


def pay_that_is_stopped(ch, runs):
    @ch.on("pay")
    async def pay():
        runs.append(1)
        await asyncio.sleep(5)


def test_an_action_that_was_stopped_says_that_part_may_be_done(ch):
    pay_that_is_stopped(ch, [])
    error = asyncio.run(ch.registry.async_dispatch(intent(ch))).error
    assert (error.code, error.message, error.retryable) == ("timeout", STOPPED, False)


def test_a_sync_action_that_stops_itself_says_the_same(ch):
    @ch.on("pay")
    def pay():
        raise TimeoutError("the bank did not answer")

    error = ch.registry.dispatch(intent(ch)).error
    assert (error.code, error.message, error.retryable) == ("timeout", STOPPED, False)


@pytest.mark.parametrize("limit_s", [0, 5])
def test_what_a_sync_action_sets_ends_with_its_call(ch, limit_s):
    ch.registry.action_timeout_s = limit_s
    basket, seen = ContextVar("basket", default=None), []

    @ch.on("pay")
    def pay():
        seen.append(basket.get())
        basket.set("of the first visitor")

    for _ in range(2):
        assert ch.registry.dispatch(intent(ch)).ok
    assert seen == [None, None]


def test_a_batch_that_repeats_does_not_run_it_twice(ch):
    runs = []
    pay_that_is_stopped(ch, runs)
    repeat = {"retry_retryable": True, "retry_require_idempotent": False, "retry_backoff_ms": 0}
    asyncio.run(dispatch_batch_async(ch.registry, [intent(ch)], **repeat))
    assert runs == [1]


@pytest.mark.parametrize("code", ["timeout", "unavailable", "internal"])
def test_what_an_action_returns_is_retryable_only_if_the_app_says_so(ch, code):
    ch.on("pay")(lambda: Result.failure(code, "no"))
    assert not ch.registry.dispatch(intent(ch)).error.retryable


def test_an_error_that_the_app_marks_keeps_the_mark(ch):
    @ch.on("pay")
    def pay():
        raise ActionError("conflict", "The bank is closed", retryable=True)

    assert ch.registry.dispatch(intent(ch)).error.retryable


@pytest.mark.parametrize("how", ["def", "async def"])
def test_a_once_cap_that_is_used_up_cannot_be_sent_again(ch, how):
    def pay():
        raise ActionError("unavailable", "The bank is closed", retryable=True)

    async def pay_async():
        pay()

    ch.on("pay")(pay if how == "def" else pay_async)
    call = {**intent(ch), "cap": ch.mint("pay", once=True)}
    error = asyncio.run(ch.registry.async_dispatch(call)).error
    assert (error.message, error.retryable) == ("The bank is closed", False)


def test_a_call_that_never_got_its_lock_can_be_sent_again(ch):
    ch.registry.sync_lock_timeout_s = 0
    entered, release, runs = threading.Event(), threading.Event(), []

    @ch.on("pay")
    def pay():
        runs.append(1)
        entered.set()
        assert release.wait(30)

    first = threading.Thread(target=ch.registry.dispatch, args=[intent(ch)])
    first.start()
    try:
        assert entered.wait(30)
        error = ch.registry.dispatch(intent(ch)).error
    finally:
        release.set()
        first.join(30)
    assert (error.code, error.retryable, runs) == ("timeout", True, [1])


def _client(status, kind, body):
    """The calls and the messages after one click, with this answer to each call."""
    return _run(f"""
      win.setTimeout = (fn, ms) => {{ if (ms === 400) fn(); return 0; }};
      await click("add");
      for (let i = 0; i < posts.length; i++) {{ await posts[i].reply({status}, "{kind}", {body}); await settle(); }}
      return {{ calls: posts.length, toasts }};
    """)


@pytest.mark.parametrize("retryable, calls", [("true", 2), ("false", 1), ("undefined", 1)])
@pytest.mark.parametrize("status", [503, 504])
def test_the_browser_repeats_only_what_has_not_started(status, retryable, calls):
    body = f'{{ v: "1", ok: false, ops: [], error: {{ code: "x", message: "no", retryable: {retryable} }} }}'
    assert _client(status, "application/json", body) == {"calls": calls, "toasts": ["x: no"]}


@pytest.mark.parametrize("status", [502, 503, 504])
def test_the_browser_does_not_repeat_after_the_answer_of_a_proxy(status):
    assert _client(status, "text/html", '"<h1>Bad Gateway</h1>"')["calls"] == 1


def test_no_answer_in_time_says_that_it_may_still_finish():
    out = _run("""
      const seen = [];
      win.uxChannel.on("channel:networkError", (d) => seen.push(d.result.error.retryable));
      win.fetch = () => Promise.reject(Object.assign(new Error("aborted"), { name: "AbortError" }));
      await click("add"); await settle(); await settle();
      return { toasts, seen };
    """)
    assert out == {
        "toasts": ["timeout: This is taking longer than expected and may still finish. Check before you try again."],
        "seen": [False],
    }
