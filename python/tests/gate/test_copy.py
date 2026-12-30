"""A button with `data-channel-copy` copies its text, and says so only when that is true.

In a real browser, see test_dialog.py for what it needs.
"""

from __future__ import annotations

import pytest

from gate.test_dialog import run_cases

pytestmark = pytest.mark.browser

DONE = [['a "link"\n<b>'], ["status: Copied."], 0]
NOT_DONE = [[], ["status: Not copied. The browser did not allow it. Select the text and copy it yourself."], 0]
NOTHING = [[], [], 0]
WANT = {
    "a click": DONE,
    "a click on the icon in it": DONE,
    "a key": DONE,
    "no request": DONE,
    "Enter in a field sends the form": [[], ["save {}"]],
    "without a text": NOTHING,
    "what the app hears": ["copy", "copy_failed", "Not copied."],
    "a script clicks": NOTHING,
    "disabled": NOTHING,
    "only a button": NOTHING,
    "refused": NOT_DONE,
    "no clipboard": NOT_DONE,
    "other HTML has the same names": DONE,
    "a push does not copy": NOTHING,
}


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_copy_cases.mjs")


@pytest.mark.parametrize("morph", ["plain", "idiomorph"])
@pytest.mark.parametrize("case", WANT)
def test_copy(seen, case, morph):
    assert seen[f"{case} {morph}"] == WANT[case]
