"""The browser's own check of a form runs before a call, whichever way the form is sent.

In a real browser, see test_dialog.py for what it needs.
"""

from __future__ import annotations

import pytest

from gate.test_dialog import run_cases

pytestmark = pytest.mark.browser

# Calls that went out, where the focus is, and what is still busy.
STOPPED = [0, "who", 0]
SENT = [1, "go", 1]
WANT = {
    "click": STOPPED,
    "enter": STOPPED,
    "click, action on the form": STOPPED,
    "enter, action on the form": STOPPED,
    "novalidate": SENT,
    "formnovalidate": SENT,
    "type=button": SENT,
    "outside the form": SENT,
    "fields with the names of the check": STOPPED,
    "filled after it": 1,
    "after a refusal of the server": [1, 2],
    "emptied while a call runs": [1, "who"],
    "double click, the answer empties the form": [1, 0],
}


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_form_check_cases.mjs")


@pytest.mark.parametrize("case", WANT)
def test_form_check(seen, case):
    assert seen[case] == WANT[case]
