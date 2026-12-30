"""A refused choice in a radio group, a checkbox or a select does not stay on the page.

In a real browser, see test_dialog.py for what it needs.
"""

from __future__ import annotations

import pytest

from gate.test_dialog import run_cases

pytestmark = pytest.mark.browser

LOST = "The connection was lost, and this may be done all the same. Check before you try again."
WANT = {
    "radio: refused, and once more": ["a", "b", ['size {"to":"b"}', 'size {"to":"b"}']],
    "radio: none was chosen": "",
    "radio: back to the last accepted one": "b",
    "radio: a paint counts more than an accepted one": "a",
    "radio: a newer choice wins": ["c", "c"],
    "radio: the newer one refused first": ["a", "b"],
    "radio: another group stays": "a,d",
    "checkbox": True,
    "checkbox: what the answer paints stays": False,
    "select": "y",
    "select: refused after one that was replaced": ["z", True, "x", "y"],
    "select: replaced, refused and painted": ["y", False],
    "a form: only the wrong field goes back": [True, "x"],
    "select: refused after a time limit": "z",
    "select: painted by itself": "y",
    "radio: set by set_attr": "a",
    "radio: answered in the other order": "c",
    "radio: an old answer after a refused one": "c",
    "outcome not known": ["z", "x", "z", "x"],
    "not started": "y",
    "connection lost": ["z", LOST],
    "an answer that is no Result": ["y", "z"],
    "a form that sends on change": ["n", False, "x"],
    "a form that is submitted keeps its choices": True,
}


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_choice_cases.mjs")


@pytest.mark.parametrize("morph", ["plain", "idiomorph"])
@pytest.mark.parametrize("case", WANT)
def test_refused_choice(seen, case, morph):
    assert seen[f"{case} {morph}"] == WANT[case]
