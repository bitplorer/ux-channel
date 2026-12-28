"""An op inside another op has the limits of one at the top level (#328)."""

from __future__ import annotations

import asyncio
import json
from collections import UserDict
from types import MappingProxyType

import pytest

from ux_channel import ActionRegistry, Intent, Result
from ux_channel.enhance.negotiation import SurfaceSet, negotiate_ops
from ux_channel.security.limits import LimitExceeded, enforce_result_limits
from ux_channel.security.security import filter_outbound_ops
from ux_channel.transport.push import PushBus
from ux_channel.transport.stream import ResultStream, format_sse

TOAST = {"op": "toast", "message": "x"}


def _timer(*ops):
    return {"op": "timer.set", "id": "t", "ms": 5, "ops": list(ops)}


INSIDE = {
    "timer": _timer,
    "timer in a timer": lambda *ops: _timer(_timer(*ops)),
    "seq": lambda *ops: {"op": "seq", "ops": list(ops)},
    "a tuple": lambda *ops: {"op": "seq", "ops": ops},
}


@pytest.fixture(params=INSIDE)
def inside(request):
    return INSIDE[request.param]


def _count(op):
    return 1 + sum(map(_count, op.get("ops", ())))


def test_every_op_counts(inside):
    op = inside(TOAST, TOAST, TOAST)
    enforce_result_limits(Result(ops=[op]), max_ops=_count(op))
    with pytest.raises(LimitExceeded, match="too many ops"):
        enforce_result_limits(Result(ops=[op]), max_ops=_count(op) - 1)


@pytest.mark.parametrize("big", [
    {"op": "morph", "target": "#a", "html": "x" * 101},
    {"op": "bridge.mount", "id": "b", "props": {"a": "x" * 101}},
], ids=["html", "props"])
def test_every_op_is_measured(inside, big):
    with pytest.raises(LimitExceeded, match=big["op"]):
        enforce_result_limits(Result(ops=[inside(TOAST, big)]), max_html_bytes=100)


class _Op:
    def __init__(self, op):
        self.to_dict = lambda: op


def test_an_op_object_is_measured_too(inside):
    enforce_result_limits(Result(ops=[inside(_Op(TOAST))]))
    with pytest.raises(LimitExceeded, match="morph"):
        enforce_result_limits(
            Result(ops=[inside(_Op({"op": "morph", "target": "#a", "html": "x" * 101}))]), max_html_bytes=100
        )


@pytest.mark.parametrize("kind", [MappingProxyType, UserDict])
@pytest.mark.parametrize("place", ["top", *INSIDE])
@pytest.mark.parametrize("big", [{"html": "x" * 101}, {"props": {"a": "x" * 101}}], ids=["html", "props"])
def test_an_op_that_is_another_mapping_is_an_op(kind, place, big):
    wrap = INSIDE.get(place, lambda op: op)
    with pytest.raises(LimitExceeded, match="morph"):
        enforce_result_limits(Result(ops=[wrap(kind({"op": "morph", **big}))]), max_html_bytes=100)
    assert negotiate_ops([wrap(kind(TOAST))], None) == negotiate_ops([wrap(TOAST)], None)


def test_ops_that_hold_each_other_without_end_are_refused():
    timer = _timer()
    timer["ops"].append(timer)
    with pytest.raises(LimitExceeded, match="too many ops"):
        enforce_result_limits(Result(ops=[timer]))


def test_a_client_gets_no_op_that_it_did_not_name():
    ops = [_timer(TOAST, {"op": "remove", "target": "#a"}, _timer({"op": "remove", "target": "#b"}, TOAST))]
    sent, warnings = negotiate_ops(ops, SurfaceSet(surfaces={"timer.set", "dom.toast"}))
    assert sent == [_timer(TOAST, _timer(TOAST))]
    assert warnings == ["peer lacks surface dom.remove for op remove"] * 2
    kept, _ = negotiate_ops(ops, SurfaceSet(surfaces=set()), drop_unknown=False)
    assert kept == ops


LINK = {"op": "navigate", "href": "javascript:x"}
HTML = {"op": "morph", "target": "#a", "html": "<b onclick=x>b</b>"}


def _action(result):
    reg = ActionRegistry(secret="s" * 40)
    reg.register("go", lambda: result)
    return reg, Intent(action="go", cap=reg.mint("go", {}))


def _dispatched(result):
    reg, intent = _action(result)
    return reg.dispatch(intent).to_dict()


def _async_dispatched(result):
    reg, intent = _action(result)
    return asyncio.run(reg.async_dispatch(intent)).to_dict()


def _pushed(body):
    bus, queue = PushBus(), asyncio.Queue()
    bus.subscribe("public.x", queue)
    bus.publish("public.x", body)
    return queue.get_nowait()


# Every way that ops leave the server, given a Result whose ops are set last.
WAYS = {
    "action": _dispatched,
    "async action": _async_dispatched,
    "push of a Result": _pushed,
    "push of a dict": lambda result: _pushed(result.to_dict()),
    "stream": lambda result: ResultStream().chunk(result),
    "sse": lambda result: format_sse({"events": [result.to_dict()]}).decode(),
}
KINDS = {
    "list": list,
    "tuple": tuple,
    "generator": lambda ops: (op for op in ops),
    "map": lambda ops: map(dict, ops),
    "dict": lambda ops: {i: op for i, op in enumerate(ops)},
    "text": lambda ops: str(ops),
}


@pytest.mark.parametrize("nested", [False, True], ids=["top", "in a timer"])
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("way", WAYS)
def test_ops_are_filtered_or_refused_on_every_way_out(way, kind, nested, caplog):
    ops = KINDS[kind]([LINK, HTML, TOAST])
    result = Result()
    result.ops = [{"op": "timer.set", "id": "t", "ms": 5, "ops": ops}] if nested else ops
    copied = "action" in way and not nested and kind in ("generator", "map")  # into a list, before the checks
    if kind in ("list", "tuple") or copied:
        sent = json.dumps(WAYS[way](result))
        assert "toast" in sent and "javascript" not in sent and "onclick" not in sent
        assert LINK["href"] == "javascript:x" and "onclick" in HTML["html"]  # the caller's own stay
    elif "action" in way:
        sent = json.dumps(WAYS[way](result))
        assert "internal" in sent and "toast" not in sent
        assert "bad_ops action=go" in caplog.text
    else:
        with pytest.raises(TypeError, match="ops must be a list or a tuple"):
            WAYS[way](result)


@pytest.mark.parametrize("op", ["no op", None, 5, object(), _Op("no op")])
def test_what_is_no_op_is_refused(op):
    for ops in ([op], [_timer(op)]):
        with pytest.raises(TypeError, match="an op must be a mapping"):
            filter_outbound_ops(ops)


def test_a_result_takes_no_generator():
    with pytest.raises(TypeError, match="got generator"):
        Result(ops=(op for op in [TOAST]))
    assert Result(ops=(TOAST,)).ops == [TOAST]
