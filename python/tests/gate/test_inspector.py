"""The inspector shows what a trace frame holds as text.

In a real browser, see test_dialog.py for what it needs.
"""

from __future__ import annotations

import pytest

from gate.test_dialog import run_cases

pytestmark = pytest.mark.browser

MARKUP = '"><img src=x onerror="window.ran = 1"><i class=added>'
WANT = {
    "markup is text": {
        "ran": 0,
        "added": 0,
        "streams": [[MARKUP, f"FAIL 1 {MARKUP}{MARKUP[:18]}"]],
        "frames": [[MARKUP, f"{MARKUP} {MARKUP} {MARKUP}ms"]],
    },
    "local and server frames": [
        ["1", "server one", "one"],
        ["1", "server after a restart", "after a restart"],
        ["c1", "local two", "two"],
        ["c2", "local three", "three"],
    ],
    "a request": [
        [["__proto__", "… 1 ?__proto__"], ["r1", "OK 2 Cart.addr1"]],
        [["1", "intent.in intent Cart.add"], ["2", "result.out result ok=True 3ms"], ["3", "custom other"]],
        [2, "r1", "result ok=True"],
    ],
}


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_inspector_cases.mjs")


@pytest.mark.parametrize("morph", ["plain", "idiomorph"])
@pytest.mark.parametrize("case", WANT)
def test_inspector(seen, case, morph):
    assert seen[f"{case} {morph}"] == WANT[case]
