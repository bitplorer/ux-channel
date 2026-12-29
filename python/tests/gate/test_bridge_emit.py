"""What a visitor does in a widget runs an action (#401). In a real browser, like test_dialog.py."""

from __future__ import annotations

import pytest

from gate.test_dialog import run_cases

pytestmark = pytest.mark.browser

WANT = {
    "one change, one call": [
        [['reorder {"list":7}'], [{"order": ["b", "a"]}], ["c1"]],
        ["b,a", ["mount", "update b,a"]],
        1,
    ],
    "types": [{"text": "x", "number": 1.5, "yes": True, "list": [1, 2]}],
    "a quick series": [
        ["b,a,c"],
        ["c,b,a", ["mount"]],
        ["b,a,c", "c,b,a"],
        ["c,b,a", []],
        ["b,a,c", "c,b,a"],
        ["c,b,a", ["update c,b,a"]],
        ["c1", "c2"],
    ],
    "back to the first value": [["b,a"], ["b,a", ["mount"]]],
    "bridge.update as the answer": [["a,c", ["mount"]], ["a,c", ["update a,c"]], ["b,a", "a,c"]],
    "refused": [["a,b", ["mount", "update a,b"]], ["a,b", ["update a,b"]], ["a,b", ["update a,b"]], 3],
    "accepted without a paint": ["b,a", ["mount"]],
    "paints that do not know the last value": [["b,a", ["mount"]], ["c,a", []], ["b,a", "a,c", "c,a"]],
    "an answer that never ends": [["reorder {}", "note {}"], ["reorder {}", "note {}", "go {}"]],
    "a click after two changes": [["reorder {}"], ["reorder {}"] * 2, ["reorder {}", "reorder {}", "go {}"]],
    "once around it": [["b,a", "a,b"], "c"],
    "a call of the server": ["b,a", 0],
    "the control has gone": [["b,a"], ["b,a", ["mount", "update b,a"]], 1],
    "the control stands for something else": [["b,a"], ["y,z", ["mount", "update y,z"]]],
    "no control, a disabled one": [0, "b,a"],
    "the host goes during the call": [["b,a"], [["mount", "destroy"], []]],
    "while it loads": [0, ["w"]],
    "text typed next to it": [True, ["order"]],
    "the answer opens a dialog": [["d"], "before"],
    "two widgets, one action": ["b,a", "d,c"],
}


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_bridge_emit_cases.mjs")


@pytest.mark.parametrize("morph", ["plain", "idiomorph"])
@pytest.mark.parametrize("case", WANT)
def test_event(seen, case, morph):
    assert seen[f"{case} {morph}"] == WANT[case]
