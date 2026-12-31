"""The arrow keys move the focus in a menu, a list, tabs or a toolbar with `data-channel-keys`.

In a real browser, see test_dialog.py for what it needs. The keys are those of the ARIA
Authoring Practices. Moving between items never sends a request.
"""

from __future__ import annotations

import pytest

from gate.test_dialog import run_cases

pytestmark = pytest.mark.browser

TOGGLE = "toggle {}"


def pick(name: str) -> str:
    return f'pick {{"key":"{name}"}}'


WANT = {
    "again: click": [2, 3, "Copy", True],
    "again: enter": [2, 3, "Copy", True],
    "again: down": [2, 3, "Copy", True],
    "again: up": [2, 3, "Delete", True],
    "again: up, then enter": [2, 3, "Copy", True],
    "again: several": [2, 3, "Copy", True],
    "again: closed by a click outside": [2, 3, "Copy", True],
    "again: the button closed it": [2, 2, "o", False],
    "again: escape takes it back": [2, 2, "o", False],
    "again: went on by key": [2, 2, "after", False],
    "again: went on by click": [2, 2, "before", False],
    "again: refused": [2, 2, "o", True],
    "again: no answer": [2, 2, "o", True],
    "again: disabled now": [2, 2, "BODY", False],
    "again: another button now": [2, 2, "BODY", False],
    "menu": ["Copy", ["Cut", "Delete", "Copy", "Delete", "Copy", "Delete", "Delete", "Copy", "Cut", "Cut"], [TOGGLE]],
    "menu: Enter chooses once": [[TOGGLE], "o", [TOGGLE, pick("Cut")]],
    "menu: escape": ["o", [TOGGLE, TOGGLE]],
    "menu: tab": ["after", 0, [TOGGLE, TOGGLE]],
    "menu: shift and tab": ["before", 0, [TOGGLE, TOGGLE]],
    "menu: down opens it": ["Copy", [TOGGLE]],
    "menu: up opens it at the end": ["Delete", [TOGGLE]],
    "menu: down on another button": [["before"], []],
    "menu: a click after a refused up": "Copy",
    "menu: down on a button that does not say it is closed": [["o"], []],
    "list: up opens it at the choice": ["Europe", [TOGGLE]],
    "menu: opened with the mouse": "Copy",
    "menu: opened by a push": "before",
    "menu: another element names the panel": ["Copy", "after"],
    "menu: a pushed panel with the id of a closed one": ["o", "o"],
    "menu: a form is no item": "Copy",
    "menu: painted open with the page": ["BODY", ["Copy"]],
    "menu: its item opens a dialog": ["x", "o"],
    "menu: aria-disabled can be read, disabled not": ["Cut", ["Delete"], [TOGGLE]],
    "menu: items that are no buttons": [[TOGGLE, "one {}"], "#two"],
    "menu: a push while it is open": [["Cut", ["Cut"]], "Delete"],
    "menu: a push after the visitor left": "BODY",
    "menu: the focus op wins": "after",
    "list": ["Europe", ["Europe"], ["Africa", "Africa", "Asia", "Asia", "Africa", "Asia", "Africa", "Europe"], [TOGGLE]],
    "list: the choice closes it": ["o", [TOGGLE, pick("Africa")]],
    "list: several, beside a button in the panel": ["B", "C", "done", 1, [TOGGLE, pick("C")]],
    "tabs": [["Two"], ["Two", "Three", "One", "Three", "One", "Three", "Three", "Three", "after"], ["Two"], []],
    "tabs: right to left": ["Three", "Two", "One"],
    "tabs: one above the other": ["Three", "Two", "One", "One"],
    "tabs: the choice": ["Three", ["Three"], [pick("Three")]],
    "tabs: other keys stay with the browser": ["Two", [False] * 5],
    "menubar": [
        [["file"], ["edit", "file", "edit", "file"], []],
        ["file 1", ["file 2", "file 1"]],
        ["edit", 0, ["file {}", "file {}"]],
        "edit",
        ["edit"],
    ],
    "menubar: down into the open menu": [["edit 1"], ["edit 2"], []],
    "toolbar": [["B", "Link", "Last", "Last", "Link", "B", "B", "Last"], "size", 1, []],
    "field: down and up": [["q", "Oak", "Olive", "Olive", "Oak", "q"], []],
    "field: down goes to the choice": ["Olive"],
    "field: who types on is in the text again": [["Oak", "q", "Oak"], "q", "ab"],
    "field: who types on, first letter": "abc",
    "field: keys that are not ours": [["ime", "q"], ["ctrl", "q"], ["shift", "q"], ["number", "q"], ["datalist", "q"], ["ours", "Oak"]],
    "field: a textarea keeps its arrows": ["q"],
    "field: its list goes away": [["Oak"], "q"],
    "field: other hits come": [["Oak", "Oak"], "q"],
    "field: another field names the list": [["q", ["Oak", "q"]], ["c"]],
    "field: another list has the id": ["Oak"],
    "field: two fields of the component name the list": ["q"],
    "field: a password": ["q"],
    "field: painted before a letter": "abc",
    "field: painted before up": "abc",
    "field: painted when its hit goes away": "abc",
    "field: readonly": ["Oak", ["Olive", "Oak", "Oak"]],
    "field: disabled": ["Oak", ["Olive", "Oak", "Oak"]],
    "field: escape closes its list": ["q", ["Oak"], "q", ["close {}"]],
    "field: in a panel": [["q", ["Oak"]], "o", [TOGGLE, pick("Oak")]],
    "field: its list opens while somebody types": "q",
    "field: Enter sends the text first": [["search {}"], ["search {}", "take {}"], ["abc", "abc"]],
    "without the attribute": [["Two", "Three"], 0],
    "without the script": ["One", "Two", "Three", "after"],
}


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_arrow_cases.mjs")


@pytest.mark.parametrize("morph", ["plain", "idiomorph"])
@pytest.mark.parametrize("case", WANT)
def test_arrow_keys(seen, case, morph):
    assert seen[f"{case} {morph}"] == WANT[case]
