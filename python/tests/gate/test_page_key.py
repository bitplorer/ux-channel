"""A key such as Ctrl+K clicks the button that names it, wherever the focus is.

In a real browser, see test_dialog.py for what it needs.
"""

from __future__ import annotations

import pytest

from gate.test_dialog import run_cases

pytestmark = pytest.mark.browser

# Ours, or the browser's? Then the calls and the warnings.
WANT = {
    "opens a dialog, and back to the text": ["q", "text", ["open {}", "close {}"], "ab"],
    "opens a list": "one",
    "other keys": [[False] * 6, [], 0],
    "a key of another script": [[True], ["open {}"], 0],
    "a slash with shift": [[True], ["open {}"], 0],
    "on a Mac": [[False, True], ["open {}"]],
    "an editor has it": [],
    "a text that is composed": [[False], []],
    "held": [[True, True], ["open {}"], 0],
    "twice before the answer": [[True, True], ["open {}"], 0],
    "disabled": [[True], [], 0],
    "aria-disabled": [[True], [], 0],
    "hidden": [[False], [], 0],
    "two buttons": [[True, True], ["first {}", "second {}"], 1],
    "copying stays": [[False, False], [], 1],
    "a link, or no attribute": [[False], [], 0],
    "behind a dialog": [[False], []],
    "in a dialog": [[True], ["inside {}"]],
}


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_page_key_cases.mjs")


@pytest.mark.parametrize("morph", ["plain", "idiomorph"])
@pytest.mark.parametrize("case", WANT)
def test_page_key(seen, case, morph):
    assert seen[f"{case} {morph}"] == WANT[case]
