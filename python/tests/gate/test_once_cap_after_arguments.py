"""A once-Cap is spent last, right before the action: a refused call can be corrected and sent again."""

from __future__ import annotations

import asyncio
import functools
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, model_validator

from ux_channel import Channel, ChannelConfig, Region
from ux_channel.devtools.enterprise import ActionPolicy
from ux_channel.devtools.pydantic_actions import pydantic_action
from ux_channel.host.context import Principal
from ux_channel.protocol.types import Intent, Result

ANN = Principal.of("ann")
HEADERS = {"x-ux-channel": "1"}
WAIT_S = 30  # only decides when a hang fails


class Order(BaseModel):
    n: int


class Shop(Region):
    uid = "shop"

    def render(self, ctx):
        return "<i></i>"

    @Region.action
    def buy(self, n: int):
        self.ch.ran.append(n)


def _on(ch, **options):
    @ch.on("buy", **options)
    def buy(n: int):
        ch.ran.append(n)

    return "buy"


def _async(ch):
    @ch.registry.action("buy")
    async def buy(n: int):
        ch.ran.append(n)

    return "buy"


def _pydantic(ch):
    pydantic_action(ch.registry, "buy", Order)(lambda data: ch.ran.append(data.n))
    return "buy"


def _region(ch):
    Shop(ch).mount()
    return "shop.buy"


WAYS = {"on": _on, "async": _async, "pydantic": _pydantic, "region": _region}


def _post(ch, action, fields, **more):
    body = {"action": action, "form": fields, **more}
    return ch.http.post("/ux-channel/action", json=body, headers=HEADERS).json()


def _form(ch, action, fields, cap):
    pytest.importorskip("python_multipart")
    data = {"_ux_action": action, "_ux_cap": cap, **fields}
    return ch.http.post("/ux-channel/action", data=data, headers=HEADERS).json()


def _batch(ch, action, fields, **more):
    body = {"intents": [{"action": action, "form": fields, **more}]}
    return ch.http.post("/ux-channel/batch", json=body, headers=HEADERS).json()["batch"][0]


def _ws(ch, action, fields, **more):
    with ch.http.websocket_connect("/ux-channel/ws?topics=public.x") as ws:
        ws.send_json({"type": "intent", "action": action, "form": fields, **more})
        while (message := ws.receive_json())["type"] != "result":
            pass
        return message


def _sync(ch, action, fields, principal=None, **more):
    return ch.registry.dispatch(Intent(action=action, form=fields, **more), principal=principal).to_dict()


# MCP and agents get their Caps from the runner, never a once-Cap.
DOORS = {"post": _post, "form": _form, "batch": _batch, "ws": _ws, "sync": _sync}


@pytest.fixture(params=["require", "off"])
def ch(request):
    app = FastAPI()
    config = ChannelConfig.development(
        secret="once-cap-after-arguments-32-bytes",
        allow_memory_stores=True,
        cek=request.param,
        require_cap=True,
        ws_require_origin=False,
        push_require_auth=False,
        rate_limit_per_minute=0,
    )
    ch = Channel.boot(app, config=config)
    ch.http, ch.ran = TestClient(app), []
    return ch


def code(result):
    return (result.get("error") or {}).get("code")


@pytest.mark.parametrize("door", DOORS)
@pytest.mark.parametrize("way", WAYS)
def test_a_corrected_call_runs_with_the_same_once_cap(ch, way, door):
    if door == "sync" and way in ("async", "pydantic"):
        pytest.skip("sync dispatch refuses an async action")
    action, send = WAYS[way](ch), DOORS[door]
    cap = ch.mint(action, once=True)
    assert code(send(ch, action, {"n": "five"}, cap=cap)) == "validation"
    assert code(send(ch, action, {}, cap=cap)) in ("bad_request", "validation")
    assert ch.ran == []
    assert send(ch, action, {"n": "5"}, cap=cap)["ok"]
    # A form is told that the first one went through.
    assert code(send(ch, action, {"n": "6"}, cap=cap)) == ("conflict" if door == "form" else "unauthorized")
    assert ch.ran == [5]


class Tidy(BaseModel):
    qty: int

    @model_validator(mode="before")
    @classmethod
    def strip(cls, data):
        data["qty"] = data["qty"].strip("#")
        return data


class Basket(BaseModel):
    item: Tidy


def test_a_model_that_changes_its_input_does_not_change_what_the_cap_is_compared_with(ch):
    pydantic_action(ch.registry, "fill", Basket)(lambda data: ch.ran.append(data.item.qty))
    cap = ch.mint("fill", args={"item": {"qty": "#5"}}, once=True)
    assert _post(ch, "fill", {}, args={"item": {"qty": "#5"}}, cap=cap)["ok"]
    assert ch.ran == [5]


class Upload(BaseModel):
    file: Any


def test_an_uploaded_file_reaches_the_model_as_it_is(ch):
    pydantic_action(ch.registry, "upload", Upload)(lambda data: ch.ran.append(data.file))
    with tempfile.SpooledTemporaryFile() as file:
        intent = Intent(action="upload", form={"file": file}, cap=ch.mint("upload"))
        assert asyncio.run(ch.registry.async_dispatch(intent)).ok
        assert ch.ran == [file]


def _plain(inner):
    async def call(**kwargs):
        return await inner(**kwargs)

    return call


def _adds(inner):
    @functools.wraps(inner)
    async def call(**kwargs):
        return await inner(**{"n": 7, **kwargs})

    return call


@pytest.mark.parametrize("wrap", [functools.partial, _plain, _adds])
def test_a_wrapped_pydantic_action_still_checks_its_model(ch, wrap):
    _pydantic(ch)
    ch.registry.register("wrapped", wrap(ch.registry.get("buy")))
    assert code(_post(ch, "wrapped", {"n": "five"}, cap=ch.mint("wrapped"))) == "validation"
    assert ch.ran == []
    assert _post(ch, "wrapped", {} if wrap is _adds else {"n": "7"}, cap=ch.mint("wrapped"))["ok"]
    assert ch.ran == [7]


def test_a_refused_call_frees_its_idempotency_key(ch):
    _on(ch)
    call = {"cap": ch.mint("buy", once=True), "idempotency_key": "k"}
    assert code(_post(ch, "buy", {"n": "five"}, **call)) == "validation"
    assert _post(ch, "buy", {"n": "5"}, **call)["ok"]
    assert _post(ch, "buy", {"n": "5"}, **call)["ok"], "a retry gets the stored Result"
    assert code(_post(ch, "buy", {"n": "five"}, **call)) == "conflict", "the key is taken for good"
    assert ch.ran == [5]


def test_many_equal_calls_at_once_run_the_action_once(ch):
    _on(ch)
    cap = ch.mint("buy", once=True)
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda n: _sync(ch, "buy", {"n": n}, cap=cap), ["5", "five"] * 16))
    assert sum(r["ok"] for r in results) == 1
    assert ch.ran == [5]


@contextmanager
def _busy(ch):
    """Another call is inside ``buy``, so the action's lock is taken until the block ends."""
    inside, leave = threading.Event(), threading.Event()

    @ch.registry.action("buy")
    def buy(n: int):
        if n == 0:
            inside.set()
            assert leave.wait(WAIT_S)
        ch.ran.append(n)

    with ThreadPoolExecutor(1) as pool:
        other = pool.submit(_sync, ch, "buy", {"n": 0}, cap=ch.mint("buy"))
        try:
            assert inside.wait(WAIT_S)
            yield leave
        finally:
            leave.set()
        assert other.result(WAIT_S)["ok"]


@pytest.fixture
def at_the_lock(ch, monkeypatch):
    """Released once for each call that reaches the action's lock."""
    reached, join_turn = threading.Semaphore(0), ch.registry._join_turn

    def reach(*call):
        reached.release()
        return join_turn(*call)

    monkeypatch.setattr(ch.registry, "_join_turn", reach)
    return reached


@pytest.mark.parametrize("send", [_sync, _post], ids=["sync", "async"])
def test_a_call_that_never_got_the_lock_keeps_its_cap_and_key(ch, send):
    call = {"cap": ch.mint("buy", once=True), "idempotency_key": "k"}
    ch.registry.sync_lock_timeout_s = 0
    with _busy(ch):
        error = send(ch, "buy", {"n": 5}, **call)["error"]
        assert (error["code"], error["retryable"]) == ("timeout", True)
    assert send(ch, "buy", {"n": 5}, **call)["ok"]
    assert code(send(ch, "buy", {"n": 5}, cap=call["cap"])) == "unauthorized"
    assert ch.ran == [0, 5]


@pytest.mark.parametrize("send", [_sync, _post], ids=["sync", "async"])
def test_a_second_call_with_a_cap_that_waits_for_the_lock_is_refused_at_once(ch, at_the_lock, send):
    """Only one of them can run, so the others need not wait."""
    cap = ch.mint("buy", once=True)
    with ThreadPoolExecutor(1) as pool, _busy(ch) as leave:
        assert at_the_lock.acquire(timeout=WAIT_S)  # the other call
        first = pool.submit(_sync, ch, "buy", {"n": 5}, cap=cap)
        assert at_the_lock.acquire(timeout=WAIT_S)
        for _ in range(3):
            error = send(ch, "buy", {"n": 5}, cap=cap)["error"]
            assert (error["code"], error["retryable"]) == ("unavailable", True)
        assert not at_the_lock.acquire(blocking=False), "it went to the lock"
        leave.set()
        assert first.result(WAIT_S)["ok"]
    assert code(send(ch, "buy", {"n": 5}, cap=cap)) == "unauthorized"
    assert ch.ran == [0, 5] and not ch.registry._waiting


def test_two_calls_with_one_cap_at_once_run_once(ch):
    _on(ch)
    cap, start = ch.mint("buy", once=True), threading.Barrier(2)

    def call(_):
        start.wait(WAIT_S)
        return code(_sync(ch, "buy", {"n": 5}, cap=cap))

    with ThreadPoolExecutor(2) as pool:
        codes = list(pool.map(call, range(2)))
    assert codes.count(None) == 1 and set(codes) <= {None, "unauthorized", "unavailable"}
    assert ch.ran == [5]


def test_a_call_cancelled_while_it_waits_for_the_lock_has_not_started_and_keeps_its_cap(ch, at_the_lock):
    cap = ch.mint("buy", once=True)

    async def cancelled(leave):
        call = asyncio.create_task(ch.registry.async_dispatch(Intent(action="buy", form={"n": 5}, cap=cap)))
        assert await asyncio.to_thread(at_the_lock.acquire, timeout=WAIT_S)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        leave.set()

    with _busy(ch) as leave:
        assert at_the_lock.acquire(timeout=WAIT_S)  # the other call
        asyncio.run(cancelled(leave))
    assert ch.ran == [0] and not ch.registry._waiting
    assert _sync(ch, "buy", {"n": 5}, cap=cap)["ok"]


def test_sync_dispatch_of_an_async_action_does_not_spend_the_cap(ch):
    _async(ch)
    cap = ch.mint("buy", once=True)
    with pytest.raises(TypeError, match="async"):
        _sync(ch, "buy", {"n": "5"}, cap=cap)
    assert _post(ch, "buy", {"n": "5"}, cap=cap)["ok"]


@pytest.mark.parametrize("ok", [False, True])
def test_a_before_hook_spends_the_cap_only_when_it_answers_for_the_action(ch, ok):
    _on(ch)
    answers = [Result.success() if ok else Result.failure("validation", "closed")]
    ch.before(lambda intent, args: answers.pop() if answers else None)
    cap = ch.mint("buy", once=True)
    assert _post(ch, "buy", {"n": "5"}, cap=cap)["ok"] is ok
    assert _post(ch, "buy", {"n": "5"}, cap=cap)["ok"] is not ok


def test_the_rate_limit_counts_mistakes(ch):
    _on(ch)
    seen = []
    ch.before(lambda intent, args: seen.append(1) if len(seen) < 2 else Result.failure("rate_limited", "slow down"))
    cap = ch.mint("buy", once=True)
    sent = [code(_post(ch, "buy", {"n": "five"}, cap=cap)) for _ in range(3)]
    assert sent == ["validation", "validation", "rate_limited"]


def _needs_login(ch):
    _on(ch, auth=True)


def _needs_role(ch):
    _on(ch, roles=["buyer"])


def _needs_scope(ch):
    _on(ch)
    ch.policies.set("buy", ActionPolicy(scopes=("shop:buy",)))


def _needs_principal(ch):
    @ch.on("buy")
    def buy(n: int, principal: Principal):
        ch.ran.append(n)


@pytest.mark.parametrize("right", [_needs_login, _needs_role, _needs_scope, _needs_principal])
def test_who_may_not_call_learns_nothing_about_the_arguments(ch, right):
    right(ch)
    cap = ch.mint("buy", once=True)
    for fields in ({"n": "five"}, {}, {"n": "5"}):
        error = _sync(ch, "buy", fields, cap=cap)["error"]
        assert (error["code"], error["message"]) == ("unauthorized", "Please sign in")
        assert not error.get("fields")
    if right in (_needs_login, _needs_principal):
        assert _sync(ch, "buy", {"n": "5"}, principal=ANN, cap=cap)["ok"], "the refusals spent nothing"
