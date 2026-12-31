"""A paint changes the elements that are there and keeps what the visitor did to them.

In a real browser, see test_dialog.py for what it needs.
"""

from __future__ import annotations

import pytest

from gate.test_dialog import CLIENT, HERE, run_cases

pytestmark = pytest.mark.browser

WANT = {
    "rows: with an id": [{"2": "two", "3": ""}, 2],
    # Which row it was cannot be told: the text goes, and the next letter goes nowhere.
    "rows: without an id": [{"2": "", "3": ""}, None],
    "rows: a checked box": False,
    "warns: rows without an id": 1,
    "warns: not with one": 0,
    "warns: a long list without ids": 1,
    "warns: not for a long list with ids": 0,
    "warns: not for the fields of a form": 0,
    "details: opened by the visitor": [True, True, True],
    "details: closed by the visitor": [False, False, False],
    "details: the server changes it": [True, True, False],
    "details: the server opens it": [False, True, True],
    "details: painted later": True,
    "dialog: closed by the visitor": False,
    "the live region stays": [True, "Saved"],
    "another id is another element": False,
    "the target keeps its id": ["c", "r"],
    "another tag": ["section", "c", 1],
    "a form with a field named id": ["2", 1, "2"],
    # Idiomorph reads these of the form and would get the field.
    **{
        f"a form with a field named {name}{target}": ["2" if target else "top 2 end", 1, "b", "2"]
        for name in ("attributes", "childNodes", "hasAttribute", "nextSibling", "parentNode", "tagName")
        for target in ("", ", the target")
    },
    "a sent form is emptied": ["", False],
    "a script does not run": [True, "2"],
    "a frame loads with its new limits": ["sandbox", "src", "sandbox", "src"],
    "scroll: a box": [115, 60],
    "scroll: a box, moved": [115, 60],
    "scroll: a box that got shorter": [115, 0],
    "scroll: another box": [0, 0],
    "scroll: the target": [115, 60],
    "scroll: the page": [300, 200],
}


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_morph_cases.mjs")


@pytest.mark.parametrize("case", WANT)
def test_morph(seen, case):
    assert seen[case] == WANT[case]


def test_idiomorph_in_the_client_is_the_published_file():
    """npm checks the package against the hash in package-lock.json."""
    published = HERE / "js_keep_value" / "node_modules" / "idiomorph" / "dist" / "idiomorph.min.js"
    lines = [line.strip() for line in CLIENT.read_text(encoding="utf-8").splitlines()]
    assert published.read_text(encoding="utf-8").strip() in lines
