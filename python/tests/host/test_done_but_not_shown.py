"""An action that has run and succeeded does not answer with a failure when its page cannot be painted."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig
from ux_channel.host.idempotency import MemoryIdempotencyStore
from ux_channel.host.registry import NOT_SHOWN
from ux_channel.protocol.errors import ActionError
from ux_channel.protocol.ops import morph, navigate, push_url, reload, seq, signal_set, toast
from ux_channel.protocol.types import Result

LIMIT = 2_000
BIG = morph("#rows", "x" * (LIMIT + 1))
ASKS_FOR_HTML = {"accept": "text/html", "origin": "http://testserver"}


@pytest.fixture
def site():
    app = FastAPI()
    ch = Channel.boot(
        app,
        config=ChannelConfig.development(secret="done-but-not-shown-secret-32-chars", max_html_bytes=LIMIT),
    )
    ch.registry.idempotency_store = MemoryIdempotencyStore()
    return ch, TestClient(app, follow_redirects=False)


def too_large(ch):
    return {}, lambda: Result.success(BIG)


def nothing_painted(ch):
    return {"refresh": ["no.such.region"], "notice": "Paid"}, lambda: None


def painting_raises(ch, error=RuntimeError("secret detail")):
    ch.region("total")(lambda ctx: "<b>1</b>")

    def fails(*args, **kwargs):
        raise error

    ch.patch = fails
    return {"refresh": ["total"]}, lambda: None


def painting_times_out(ch):
    return painting_raises(ch, TimeoutError("secret detail"))


def painting_refuses(ch):
    return painting_raises(ch, ActionError("conflict", "secret detail"))


def not_encodable(ch):
    return {}, object


def not_ops(ch):
    return {}, lambda: Result(ops=["secret detail"])


def without_end(ch):
    loop = []
    loop.append(loop)
    return {}, lambda: Result.success(signal_set("a", loop), note=loop)


def no_text(ch):
    return {}, lambda: Result.success(toast("\ud800"))


def too_deep(ch):
    op = toast("x")
    for _ in range(1200):
        op = {"op": "seq", "ops": [op]}
    return {}, lambda: Result.success(op)


CASES = {
    too_large: "payload_too_large",
    nothing_painted: "render_error",
    painting_raises: "render_error",
    painting_times_out: "render_error",
    painting_refuses: "render_error",
    not_encodable: "encode_error",
    not_ops: "encode_error",
    without_end: "encode_error",
    no_text: "encode_error",
    too_deep: "payload_too_large",
}


def pay(ch, answer, runs, how="def", **options):
    on = ch.on("pay", **options) if options else ch.registry.action("pay")  # ``ch.on`` accepts any value
    if how == "async def":

        @on
        async def work():
            runs.append(1)
            return answer()

    else:

        @on
        def work():
            runs.append(1)
            return answer()


def call(ch, how="def", **intent):
    intent = {"action": "pay", "args": {}, "cap": ch.mint("pay"), **intent}
    if how == "sync":
        return ch.registry.dispatch(intent)
    return asyncio.run(ch.registry.async_dispatch(intent))


@pytest.mark.parametrize("how", ["sync", "def", "async def"])
@pytest.mark.parametrize("case", CASES, ids=lambda case: case.__name__)
def test_the_answer_says_done_and_a_repeat_gets_the_same(site, case, how, caplog):
    ch, _ = site
    options, answer = case(ch)
    runs = []
    pay(ch, answer, runs, how, **options)
    cap = ch.mint("pay")
    first, again = (call(ch, how, cap=cap, idempotency_key="k") for _ in range(2))
    assert first.ok and first.error is None and first.meta["not_shown"] == CASES[case]
    assert (first.ops[0]["op"], first.ops[0]["message"]) == ("toast", NOT_SHOWN)
    assert "secret detail" not in str(first.to_dict()) and "html" not in str(first.ops)
    assert (again.ok, again.ops, again.meta["not_shown"]) == (True, first.ops, CASES[case])
    assert runs == [1]
    assert any(record.levelname == "ERROR" and "action=pay" in record.getMessage() for record in caplog.records)


def test_the_log_has_the_size_and_the_limit(site, caplog):
    ch, _ = site
    pay(ch, lambda: Result.success(BIG), [])
    call(ch)
    assert f"action=pay err=morph html exceeds max_html_bytes ({LIMIT + 1} > {LIMIT})" in caplog.text


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.__name__)
def test_a_once_cap_stays_used_up(site, case):
    ch, _ = site
    options, answer = case(ch)
    runs = []
    pay(ch, answer, runs, **options)
    cap = ch.mint("pay", once=True)
    assert call(ch, cap=cap).ok
    assert call(ch, cap=cap).error.code == "unauthorized"
    assert runs == [1]


@pytest.mark.parametrize("leaves", [reload(), navigate("/receipt"), push_url("/receipt")], ids=lambda op: op["op"])
@pytest.mark.parametrize("crowd", [[BIG], [BIG, *[toast("x")] * 80]], ids=["too large", "and too many"])
def test_what_leaves_the_page_is_still_sent(site, leaves, crowd):
    ch, _ = site
    pay(ch, lambda: Result.success(*crowd, seq(BIG, leaves), leaves), [])
    sent = call(ch).ops
    assert sent[0]["message"] == NOT_SHOWN and sent[-1]["op"] == leaves["op"]
    assert [op["op"] for op in next(op for op in sent if op["op"] == "seq")["ops"]] == [leaves["op"]]


def test_only_the_paints_are_left_out(site):
    ch, _ = site
    pay(ch, lambda: Result.success(BIG, toast("Paid"), signal_set("cart.count", 0)), [])
    assert [op["op"] for op in call(ch).ops] == ["toast", "toast", "signal.set"]


def test_a_go_after_a_refresh_that_failed_is_followed(site):
    ch, _ = site
    pay(ch, lambda: ch.done(refresh=["no.such.region"], go="/receipt"), [])
    result = call(ch)
    assert result.ok and result.ops[-1]["href"] == "/receipt"
    assert result.meta["refresh_errors"] == ["no.such.region"]


def test_a_meta_that_is_too_large_is_left_out_too(site):
    ch, _ = site
    pay(ch, lambda: Result.success(note="x" * 2_000_000), [])
    result = call(ch)
    assert result.ok and result.meta["action"] == "pay" and "note" not in result.meta


@pytest.mark.parametrize(
    "answer, code",
    [
        (lambda: Result.failure("validation", "no", BIG), "payload_too_large"),
        (lambda: {"ok": False, "error": "no"}, "encode_error"),
        (lambda: 1 / 0, "internal"),
    ],
)
def test_a_failure_stays_one(site, answer, code):
    ch, _ = site
    pay(ch, answer, [])
    result = call(ch)
    assert (result.ok, result.error.code) == (False, code) and "not_shown" not in result.meta


@pytest.mark.parametrize("how", ["sync", "def", "async def"])
@pytest.mark.parametrize("refresh", [[], ["total"]], ids=["", "refresh"])
def test_a_refusal_that_is_returned_is_one(site, how, refresh):
    ch, _ = site
    painting_raises(ch)
    runs = []
    pay(ch, lambda: ActionError("conflict", "sold out"), runs, how, audit=True, refresh=refresh)
    cap = ch.mint("pay")
    results = [call(ch, how, cap=cap, idempotency_key="k") for _ in range(2)]
    assert [(r.ok, r.error.code, "not_shown" in r.meta) for r in results] == [(False, "conflict", False)] * 2
    assert runs == [1, 1] and {e.detail["status"] for e in ch.audit_log.list()} == {"failed"}


@pytest.mark.parametrize("how", ["sync", "def", "async def"])
def test_a_failure_of_the_action_is_one_whatever_its_code(site, how):
    ch, _ = site
    runs = []
    pay(ch, lambda: Result.failure("render_error", "no"), runs, how)
    results = [call(ch, how, idempotency_key="k") for _ in range(2)]
    assert [(r.ok, r.error.code, "not_shown" in r.meta) for r in results] == [(False, "render_error", False)] * 2
    assert runs == [1, 1]


def test_a_large_answer_of_a_before_hook_is_refused_as_the_action_never_ran(site):
    ch, _ = site
    runs = []
    pay(ch, lambda: None, runs)
    ch.before(lambda intent, args: Result.success(BIG))
    assert call(ch).error.code == "payload_too_large" and runs == []


def test_a_form_without_a_script_goes_back_to_its_page(site):
    ch, client = site
    runs = []
    pay(ch, lambda: Result.success(BIG), runs)
    form = {"_ux_action": "pay", "_ux_args": "{}", "_ux_cap": ch.mint("pay")}
    answer = client.post(
        "/ux-channel/action", data=form, headers={**ASKS_FOR_HTML, "referer": "http://testserver/shop"}
    )
    assert (answer.status_code, answer.headers["location"], runs) == (303, "/shop", [1])


def test_a_caller_that_wants_a_fragment_gets_the_notice(site):
    ch, client = site
    pay(ch, lambda: Result.success(BIG), [])
    intent = {"v": "1", "action": "pay", "args": {}, "cap": ch.mint("pay")}
    answer = client.post("/ux-channel/action", json=intent, headers=ASKS_FOR_HTML)
    assert answer.status_code == 200 and NOT_SHOWN in answer.text


def test_a_refresh_outside_an_action_still_says_that_it_failed(site):
    """``ch.live`` and ``Region`` push nothing to the other visitors then."""
    ch, _ = site
    assert ch.refresh("no.such.region").error.code == "render_error"
