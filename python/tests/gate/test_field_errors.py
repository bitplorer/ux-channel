"""The errors of a refused form show at the form that sent it, and one time.

In a real browser, see test_dialog.py for what it needs.
"""

from __future__ import annotations

import pytest

from gate.test_dialog import run_cases

pytestmark = pytest.mark.browser

TOAST = ["Check the form"]
WANT = {
    "the form that sent it": [["login-email"], TOAST],
    "painted with its error": [[], "login-pw", ["typed", "pw"]],
    "painted without its error": TOAST,
    "the form is gone": [[], TOAST],
    "no form": [[], TOAST],
    "a push": [["news-email"], TOAST],
}


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_field_error_cases.mjs")


@pytest.mark.parametrize("morph", ["plain", "idiomorph"])
@pytest.mark.parametrize("case", WANT)
def test_field_errors(seen, case, morph):
    assert seen[f"{case} {morph}"] == WANT[case]