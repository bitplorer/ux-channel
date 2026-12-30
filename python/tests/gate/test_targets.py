"""An op finds an element by its id, whatever characters the id has.

In a real browser, see test_dialog.py for what it needs.
"""

from __future__ import annotations

import pytest

from gate.test_dialog import run_cases

pytestmark = pytest.mark.browser

WANT = {
    "focus": [[], []],
    "set_attr": [[], []],
    "morph": [[], []],
    "CSS still works": "12",
    "focus: nothing there": ["[ux-channel] focus target not found: #no.one"],
    "an error of a field": ["truebad"] * 7,
    "a bridge": [],
    "the drivers of a peer": [[], []],
    "the picture of a participant": ["VIDEO"],
    "a region": [7] * 7,
}


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_targets_cases.mjs")


@pytest.mark.parametrize("morph", ["plain", "idiomorph"])
@pytest.mark.parametrize("case", WANT)
def test_targets(seen, case, morph):
    assert seen[f"{case} {morph}"] == WANT[case]
