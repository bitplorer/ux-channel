"""``validate()`` refuses a value that has no meaning; none is read as "not set"."""

from __future__ import annotations

import ast
import inspect
import re
import time
from pathlib import Path

import pytest

import ux_channel
from ux_channel import ActionRegistry, ChannelConfig
from ux_channel.devtools.trace import get_tracer
from ux_channel.host.config import _AT_LEAST_1
from ux_channel.protocol.capability import CapError

SECRET = "dev-secret-key-32chars-minimum!!!!"


@pytest.mark.parametrize("value", [0, -1])
@pytest.mark.parametrize("name", _AT_LEAST_1)
def test_a_number_without_a_meaning_is_refused(name, value):
    with pytest.raises(ValueError, match=f"^{name}: must be at least 1"):
        ChannelConfig.development(SECRET, **{name: value})
    ChannelConfig.development(SECRET, **{name: 1})


@pytest.mark.parametrize("name, value", [
    ("wire_engine", "bogus"), ("sfu_provider", "bogus"),
    ("trace_sample_rate", -0.1), ("trace_sample_rate", 1.1),
])
def test_an_unknown_value_is_refused(name, value):
    with pytest.raises(ValueError, match=f"^{name} must be"):
        ChannelConfig.development(SECRET, **{name: value})


@pytest.mark.parametrize("sfu", ["", "none", "mesh", "LiveKit"])
def test_every_known_sfu_is_accepted(sfu):
    ChannelConfig.development(SECRET, sfu_provider=sfu)


@pytest.mark.parametrize("cek", ["require", "off"])
def test_the_shortest_life_of_a_cap_is_kept(cek, monkeypatch):
    reg = ActionRegistry.from_config(ChannelConfig.development(SECRET, cek=cek, max_cap_age=1))
    cap = reg.mint("x")
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 3)
    with pytest.raises(CapError):
        reg._caps.verify(cap, "x")


@pytest.mark.parametrize("age", [0, -1])
def test_a_registry_without_a_config_refuses_it_too(age):
    with pytest.raises(ValueError, match="max_cap_age"):
        ActionRegistry(SECRET, max_cap_age=age)


def test_a_sample_rate_of_0_is_not_read_as_all():
    ActionRegistry.from_config(ChannelConfig.development(SECRET, trace_sample_rate=0.0))
    assert get_tracer()._config.sample_rate == 0


def test_no_reader_turns_a_0_that_is_allowed_into_a_default():
    """``config.x or 5`` is only right for a setting whose 0 is refused."""
    swallowed = set()
    for file in Path(ux_channel.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text("utf-8"))):
            if not (isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or)):
                continue
            default = getattr(node.values[-1], "value", None)
            if isinstance(default, int | float) and default:
                for call in ast.walk(node.values[0]):
                    text = ast.unparse(call)
                    found = re.match(r"getattr\([\w.]*(?:config|cfg), '(\w+)'", text) or re.fullmatch(
                        r"[\w.]*(?:config|cfg)\.(\w+)", text
                    )
                    if found:
                        swallowed.add(found[1])
    assert swallowed & set(inspect.signature(ChannelConfig).parameters) - set(_AT_LEAST_1) == {
        "max_request_bytes",  # less than 1024 is refused
        "webrtc_min_peer_len",  # only in what diagnose() shows
    }