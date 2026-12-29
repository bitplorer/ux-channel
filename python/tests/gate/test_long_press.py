"""The click that ends a long press or a swipe is ignored, however late it comes, and no other click.

In a real browser, see test_dialog.py for what it needs.
"""

from __future__ import annotations

import pytest

from gate.test_dialog import run_cases

pytestmark = pytest.mark.browser

HELD = ["open {}"]
CLICKED = ["open {}", "close {}"]
WANT = {
    "finger": [HELD, CLICKED],
    "finger, a click without pointerId": [HELD, CLICKED],
    "mouse": [HELD, CLICKED],
    "pen": [HELD, CLICKED],
    "cancelled": CLICKED,
    "moved away": CLICKED,
    "second finger": [HELD, CLICKED],
    "another click while the finger is down": ["open {}", "other {}"],
    "a key right after": CLICKED,
    "swipe": [["next {}"], ["next {}", "other {}"]],
}


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_long_press_cases.mjs")


@pytest.mark.parametrize("morph", ["plain", "idiomorph"])
@pytest.mark.parametrize("case", WANT)
def test_long_press(seen, case, morph):
    assert seen[f"{case} {morph}"] == WANT[case]