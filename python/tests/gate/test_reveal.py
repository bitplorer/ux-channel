"""A button with `data-channel-reveal` shows a typed password in the browser alone.

In a real browser, see test_dialog.py for what it needs.
"""

from __future__ import annotations

import pytest

from gate.test_dialog import run_cases

pytestmark = pytest.mark.browser

SHOWN = ["text", "typed", "true"]
HIDDEN = ["password", "typed", "false"]
WANT = {
    "show and hide": [SHOWN, HIDDEN, []],
    "no spelling service": False,
    "never a request": ["text", []],
    "a paint hides it": [HIDDEN, SHOWN],
    "hidden when the form goes": ["password", HIDDEN],
    "hidden when the button sends": [HIDDEN, 1],
    "hidden when its dialog closes": [SHOWN, ["d"], HIDDEN],
    "hidden when its panel closes": [1, HIDDEN],
    "only a password": ["text", "false"],
    "only in its component": "password",
}


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_reveal_cases.mjs")


@pytest.mark.parametrize("morph", ["plain", "idiomorph"])
@pytest.mark.parametrize("case", WANT)
def test_reveal(seen, case, morph):
    assert seen[f"{case} {morph}"] == WANT[case]