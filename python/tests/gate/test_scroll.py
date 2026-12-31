"""A paint leaves the page and its scrolled boxes where the visitor had them.

In a real browser, see test_dialog.py for what it needs.
"""

from __future__ import annotations

import pytest

from gate.test_dialog import run_cases

pytestmark = pytest.mark.browser

# Left and top. A box without an id is the same one only if Idiomorph has kept the element.
WANT = {
    "a box with an id": [115, 60],
    "a box with an id, moved": [115, 60],
    "a box with an id, smooth": [115, 60],
    "a box that got shorter": [115, 0],
    "another box": [0, 0],
    "a box without an id": {"plain": [0, 0], "idiomorph": [115, 60]},
    "the target": [115, 60],
    "the page": [300, 200],
}


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_scroll_cases.mjs")


@pytest.mark.parametrize("morph", ["plain", "idiomorph"])
@pytest.mark.parametrize("case", WANT)
def test_scroll(seen, case, morph):
    want = WANT[case]
    assert seen[f"{case} {morph}"] == (want[morph] if isinstance(want, dict) else want)