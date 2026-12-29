"""ux-peer-dom-drivers.js puts HTML into the page only through the check of ux-channel.js.

In a real browser, see test_dialog.py for what it needs.
"""

from __future__ import annotations

import pytest

from gate.test_dialog import run_cases

pytestmark = pytest.mark.browser

# The text of the region, the handlers in the page, and if one ran.
CHECKED, REFUSED = ["new", 0, 0], ["old", 0, 0]
WANT = {
    "shadow": CHECKED, "morph": CHECKED, "swap": CHECKED,
    "shadow refused": REFUSED, "morph refused": REFUSED, "shadow alone": REFUSED, "morph alone": REFUSED,
}


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_peer_drivers_cases.mjs")


@pytest.mark.parametrize("morph", ["plain", "idiomorph"])
@pytest.mark.parametrize("case", WANT)
def test_driver(seen, case, morph):
    assert seen[f"{case} {morph}"] == WANT[case]
