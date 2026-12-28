"""An op inside another op has the limits of one at the top level (#328)."""

from __future__ import annotations

from collections import UserDict
from types import MappingProxyType

import pytest

from ux_channel import Result
from ux_channel.enhance.negotiation import SurfaceSet, negotiate_ops
from ux_channel.security.limits import LimitExceeded, enforce_result_limits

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
    enforce_result_limits(Result(ops=[inside(_Op(TOAST), "no op")]))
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
    assert negotiate_ops([_timer("no op")], None)[0] == [_timer()]
