"""Refused values bring a new once-Cap, so the corrected call runs (#367)."""

from __future__ import annotations

import asyncio
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig, Principal, Result
from ux_channel.protocol.errors import ActionError
from ux_channel.protocol.types import Intent

ANN, BOB = Principal(id="ann"), Principal(id="bob")


@pytest.fixture
def app():
    return FastAPI()


@pytest.fixture(params=["off", "require"])
def ch(request, app):
    if request.param == "require":
        pytest.importorskip("cek_host")
    return Channel.boot(app, config=ChannelConfig.development("s" * 40, cek=request.param))


@pytest.fixture(params=["sync", "async"])
def order(request, ch):
    """The action ``order``, which takes a ``qty`` in digits. Returns the ones it ran with."""
    ran = []

    def body(qty):
        ran.append(qty)
        if qty == "boom":
            raise RuntimeError("boom")
        if qty == "returned":
            return Result.failure("validation", "Check the fields", fields={"qty": ["a number"]})
        if not qty.isdigit():
            raise ActionError("validation", "Check the fields", fields={"qty": ["a number"]})
        return Result.success()

    if request.param == "sync":

        @ch.on("order", once=True)
        def order(item: str = "", qty: str = ""):
            return body(qty)
    else:

        @ch.on("order", once=True)
        async def order(item: str = "", qty: str = ""):
            return body(qty)

    return ran


def _send(ch, cap, qty, who=ANN):
    intent = Intent(action="order", args={"item": "7"}, form={"qty": qty}, cap=cap)
    return asyncio.run(ch.registry.async_dispatch(intent, principal=who))


def _mint(ch, **claims):
    return ch.mint("order", {"item": "7"}, sub="ann", **claims)


def _claims(ch, cap):
    return ch.registry._caps.verify(cap, "order", {"item": "7"}, expected_sub="ann", consume_once=False)


@pytest.mark.parametrize("refused", ["x", "returned"])
def test_the_corrected_call_runs_once(ch, order, refused):
    old = _mint(ch)
    new = _send(ch, old, refused).meta["once_cap"]
    assert _send(ch, old, "3").error.code == "unauthorized"  # stays used
    assert _send(ch, new, "3").ok
    assert _send(ch, new, "3").error.code == "unauthorized"
    assert order == [refused, "3"]


def test_it_is_for_the_same_call_of_the_same_visitor(ch, order):
    old = _mint(ch, scopes=["*"], extra={"cart": 5})
    was = _claims(ch, old)
    new = _send(ch, old, "x").meta["once_cap"]
    now = _claims(ch, new)
    assert now["jti"] != was["jti"]
    assert [now.get(k) for k in ("sub", "scopes", "extra", "once")] == ["ann", ["*"], {"cart": 5}, True]
    for who in (BOB, None):  # somebody else signed in, or she signed out
        refused = _send(ch, new, "x", who=who)
        assert refused.error.code == "unauthorized" and "once_cap" not in refused.meta
    other = Intent(action="order", args={"item": "8"}, form={"qty": "3"}, cap=new)
    assert not asyncio.run(ch.registry.async_dispatch(other, principal=ANN)).ok
    assert order == ["x"]


def test_what_the_action_does_to_its_args_is_not_in_it(ch):
    @ch.on("buy", once=True)
    def buy(cart: dict, coupon: str = ""):
        cart["coupon"] = coupon
        raise ActionError("validation", "no")

    def send(cart, cap):
        return ch.registry.dispatch(Intent(action="buy", args={"cart": cart}, form={"coupon": "FREE"}, cap=cap))

    new = send({"id": 1}, ch.mint("buy", {"cart": {"id": 1}})).meta["once_cap"]
    assert send({"id": 1, "coupon": "FREE"}, new).error.code == "unauthorized"
    assert send({"id": 1}, new).error.code == "validation"


def test_refusals_in_a_row_do_not_make_it_last_longer(ch, order):
    cap = _mint(ch, not_after=time.time() + 60)
    end = _claims(ch, cap)["not_after"]
    for _ in range(3):
        cap = _send(ch, cap, "x").meta["once_cap"]
        assert _claims(ch, cap)["not_after"] == end


def test_no_other_answer_brings_one(ch, order):
    for qty in ("3", "boom"):
        cap = _mint(ch)
        assert "once_cap" not in _send(ch, cap, qty).meta
        assert "once_cap" not in _send(ch, cap, "x").meta  # used
    assert "once_cap" not in _send(ch, _mint(ch, not_after=time.time() - 1), "x").meta
    assert order == ["3", "boom"]


def test_arguments_that_do_not_fit_leave_the_cap_as_it_is(ch):
    @ch.on("count", once=True)
    def count(n: int):
        return Result.success()

    cap = ch.mint("count", {})
    refused = ch.registry.dispatch(Intent(action="count", form={"n": "x"}, cap=cap))
    assert refused.error.code == "validation" and "once_cap" not in refused.meta
    assert ch.registry.dispatch(Intent(action="count", form={"n": "3"}, cap=cap)).ok


def test_a_cap_that_works_more_than_once_is_not_replaced(ch):
    @ch.on("save")
    def save():
        raise ActionError("validation", "no")

    assert "once_cap" not in ch.registry.dispatch(Intent(action="save", cap=ch.mint("save"))).meta


def test_the_one_of_a_call_inside_the_action_is_not_passed_on(ch, order):
    @ch.on("outer")
    async def outer():
        inner = Intent(action="order", args={"item": "7"}, form={"qty": "x"}, cap=ch.mint("order", {"item": "7"}))
        result = await ch.registry.async_dispatch(inner)
        assert result.meta["once_cap"]
        return result

    result = asyncio.run(ch.registry.async_dispatch(Intent(action="outer", cap=ch.mint("outer"))))
    assert result.error.code == "validation" and "once_cap" not in result.meta


def test_no_hook_sees_it(ch, order):
    seen = []
    ch.after(lambda intent, result: seen.append(dict(result.meta)))
    assert _send(ch, _mint(ch), "x").meta["once_cap"]
    assert seen and "once_cap" not in seen[0]


@pytest.mark.parametrize("door", ["action", "batch"])
def test_it_reaches_the_page(app, ch, order, door):
    intent = {"v": "1", "action": "order", "args": {"item": "7"}, "form": {"qty": "x"}}
    intent["cap"] = ch.mint("order", {"item": "7"})
    body = intent if door == "action" else {"intents": [intent]}
    with TestClient(app) as client:
        answer = client.post(f"/ux-channel/{door}", json=body, headers={"X-Channel": "1"}).json()
    result = answer if door == "action" else answer["batch"][0]
    assert result["error"]["code"] == "validation" and result["meta"]["once_cap"]
