"""Two controls that were used quickly are never taken for one, and the focus stays in its field.

In a real browser, see test_dialog.py for what it needs.
"""

from __future__ import annotations

import pytest

from gate.test_dialog import run_cases

pytestmark = pytest.mark.browser

MOVED = "Only your first click counted. The page changed under the second one. Click again if you meant both."
BOTH = ['toggle {"key":"One"}', 'toggle {"key":"Two"}']
WANT = {
    "two options": [BOTH, ""],
    "two options, nothing painted": [BOTH, ""],
    "two options with the keyboard": [BOTH, ""],
    "two options without a press": [BOTH, ""],
    "two options, the second without a press": [BOTH, ""],
    "one option twice without a press": [BOTH[:1], ""],
    "the next row without a press": [['del {"i":1}', 'del {"i":2}'], ""],
    "two options at once": [BOTH, ""],
    "one option twice": [BOTH[:1], ""],
    "one option twice with the keyboard": [BOTH[:1], ""],
    "one option tapped twice": [BOTH[:1], ""],
    "one option twice, Tab in between": [BOTH[:1] * 2, ""],
    "one page key twice": [BOTH[:1], ""],
    "one option twice, Shift is held": [BOTH[:1], ""],
    "Enter in a field, then the button": [['save {"i":1}'], ""],
    "after Escape: up": [["toggle {}"] * 2, "", "o"],
    "after Escape: Shift, then up": [["toggle {}"] * 2, "", "o"],
    "after Escape: Enter": [["toggle {}"] * 2, "", "o"],
    "after Escape: a click": [["toggle {}"] * 2, "", "o"],
    "after Escape: up twice": [["toggle {}"] * 2, "", "o"],
    "after Escape: a double click": [["toggle {}"] * 2, "", "o"],
    "the next row came under the pointer": [['del {"i":1}'], MOVED],
    "the next row came under the pointer, with ids": [['del {"i":1}'], MOVED],
    "the next form came under the pointer": [['save {"i":1}'], MOVED],
    "a held Enter outside of its form": [1, 2],
    "into a list: Enter": [["toggle {}"], MOVED],
    "into a list: space": [["toggle {}"], MOVED],
    "into a list: Enter, then space": [["toggle {}"], MOVED],
    "into a list: three times": [["toggle {}"], MOVED],
    "into a list: an arrow key first": [["toggle {}", 'pick {"key":"Two"}'], ""],
    "into a list: opened with an arrow key": [["toggle {}", 'pick {"key":"One"}'], ""],
    "into a list: opened with the mouse": [["toggle {}", 'pick {"key":"One"}'], ""],
    "into a list: then a click without a press": [["toggle {}", 'pick {"key":"One"}'], ""],
    "into a list: then the mouse": [["toggle {}", 'pick {"key":"One"}'], ""],
    "into a list: after the end": [["toggle {}", 'pick {"key":"One"}'], ""],
    "a focus op: another action": [["toggle {}"], MOVED],
    "a focus op: Tab first": [["toggle {}", "deny {}"], ""],
    "a focus op: with a refusal": [["toggle {}"], "forbidden" + MOVED],
    "a focus op: the next form": [["toggle {}"], MOVED],
    "a focus op: a changed form": [["toggle {}", "next {}"], ""],
    "a focus op: a link": ["", "#there", ["toggle {}"], MOVED],
    "a focus op: a checkbox": [False, ["toggle {}"], MOVED],
    "a focus op: a checkbox, after a click": [True, ["toggle {}", "all {}"], ""],
    "a slow answer": [["toggle {}"], ["toggle {}", "allow {}"], MOVED],
    "the same button with another action": [["toggle {}"], MOVED],
    "a checkbox opens it": [["all {}"], MOVED],
    "a checkbox opens a button with its action": [["all {}"], MOVED],
    "a checkbox twice": [False, ["all {}", 'all {"on":1}'], ""],
    "a script clicks while Enter is down": ["#there", ["toggle {}", 'pick {"key":"One"}'], ""],
    "a focus op: a form without an action": [[True, False], ["toggle {}"], MOVED],
    "the event of a widget that got the focus": [["toggle {}", "move {}"], 1],
    "a text that is left while Enter is down": [["save {}", "note {}"], ""],
    "a call that waited": [["save {}", "save {}", "other {}"], ""],
    "two rows without args": [["save {}"] * 2, ""],
    "the next row came under the focus": [['del {"i":1}'], True],
    "the next item got the focus": [['del {"i":1}'], MOVED, ['del {"i":1}', 'del {"i":3}']],
    "the next item got the focus, with space": [['del {"i":1}'], MOVED],
    "the next item got the focus, Enter comes up late": [['del {"i":1}'], MOVED],
    "the next item got the focus, Shift comes up late": [['del {"i":1}'], MOVED],
    "held over the end: mouse": [['del {"i":1}'], MOVED],
    "held over the end: touch": [['del {"i":1}'], MOVED],
    "held over the end: space": [['del {"i":1}'], MOVED],
    "held from before the answer: space": ['del {"i":1}'],
    "held over the end, on another option: mouse": [['toggle {"key":"One"}', 'toggle {"key":"Two"}'], ""],
    "held over the end, on another option: touch": [['toggle {"key":"One"}', 'toggle {"key":"Two"}'], ""],
    "pressed after the end: mouse": [['del {"i":1}', 'del {"i":2}'], ""],
    "pressed after the end: touch": [['del {"i":1}', 'del {"i":2}'], ""],
    "pressed after the end: space": [['del {"i":1}', 'del {"i":2}'], ""],
    "a long press": [['toggle {"key":"One"}'], ""],
    "a held Enter": ['del {"i":1}'],
    "a held Enter in a field": ["add {}"],
    "two rows without args with the keyboard": [["save {}"] * 2, ""],
    "the answer emptied the field": [["add {}"], ""],
    "focus: the field of its row": [1, "v2", 1],
    "focus: a row came on top": [2, "v2", 1],
    "focus: its row is gone": [-1, None, None],
    "focus: rows that look the same": [1, "xx", 1],
    "focus: a radio button": [1, "b", None],
    "focus: the only field, of another record": [-1, None, None],
    "focus: many fields of one name": [7, True],
    "focus: the only field of its name": [0, "new", 1],
}


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_two_controls_cases.mjs")


@pytest.mark.parametrize("morph", ["plain", "idiomorph"])
@pytest.mark.parametrize("case", WANT)
def test_two_controls(seen, case, morph):
    assert seen[f"{case} {morph}"] == WANT[case]
