"""A signal path stays inside the signals, in the browser and on the server."""

from __future__ import annotations

import pytest

from gate.test_dialog import run_cases
from ux_channel.host.state_planes import ClientPlane
from ux_channel.ops.catalog import Op
from ux_channel.protocol.ops import signal_set

PARTS = ["__proto__", "constructor", "prototype"]


@pytest.mark.parametrize("make", [
    lambda path: signal_set(path, 1),
    lambda path: Op.signal_set(path, 1),
    lambda path: ClientPlane().set(path, 1),
], ids=["signal_set", "Op", "st.client"])
@pytest.mark.parametrize("part", PARTS)
def test_the_server_refuses_such_a_path(make, part):
    for path in (part, f"a.{part}", f"a.{part}.b"):
        with pytest.raises(ValueError, match="path"):
            make(path)
    make("a.constructors.b")


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_signal_path_cases.mjs")


@pytest.mark.browser
@pytest.mark.parametrize("morph", ["plain", "idiomorph"])
@pytest.mark.parametrize("case", ["from the server", "stored"])
def test_the_browser_refuses_such_a_path(seen, case, morph):
    other_objects, signals = seen[f"{case} {morph}"]
    assert (other_objects, signals) == ([False, False], {"a": {"b": 1}})
