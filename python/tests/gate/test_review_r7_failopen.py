"""A to_dict failure and a nested SSE envelope fail closed.

The filters used to return the original op when
``to_dict`` raised. Nested ``format_sse`` shapes used to skip the filter
that the top-level ``result`` gets.
"""

from __future__ import annotations

import json
import logging

import pytest

from ux_channel.render.morph_policy import apply_morph_policy
from ux_channel.security.security import filter_outbound_ops
from ux_channel.transport.stream import format_sse

_HTML = '<img src="x" onerror="alert(1)"><b>KEEP-SSE</b>'


class _Boom:
    def to_dict(self) -> dict:
        raise RuntimeError("to_dict")


@pytest.mark.parametrize("filter_ops", [apply_morph_policy, filter_outbound_ops])
def test_to_dict_failure_refuses_and_logs(filter_ops, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.ERROR, logger="ux_channel"):
        ops = filter_ops([_Boom()], policy="off")
    assert ops[0]["op"] == "noop"
    assert "onerror" not in json.dumps(ops).lower()
    assert any(
        r.levelno >= logging.ERROR and "to_dict" in r.getMessage()
        for r in caplog.records
    )


def _shapes() -> list[dict]:
    op = {"op": "swap", "target": "#t", "html": _HTML, "swap": "innerHTML"}
    return [
        {"result": {"result": {"ok": True, "ops": [op]}}},
        {"events": [{"ops": [op]}]},
        {"data": {"ops": [op]}},
    ]


@pytest.mark.parametrize("policy", ("off", "strict"))
@pytest.mark.parametrize("shape", ("nested-result", "events", "data"))
def test_format_sse_filters_nested_ops(policy: str, shape: str) -> None:
    envelope = _shapes()[{"nested-result": 0, "events": 1, "data": 2}[shape]]
    original = json.dumps(envelope)
    text = format_sse(envelope, policy=policy).decode("utf-8")
    assert "onerror" not in text.lower()
    assert "KEEP-SSE" in text
    assert json.dumps(envelope) == original
