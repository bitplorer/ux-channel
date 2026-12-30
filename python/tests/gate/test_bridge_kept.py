"""A mounted widget survives a paint around it, with and without Idiomorph (#401). In a real browser, like test_dialog.py."""

from __future__ import annotations

import pytest

from gate.test_dialog import run_cases

pytestmark = pytest.mark.browser

USED = [True, "typed", True, 1, 300, True]  # same element, text, focus, caret, scroll, the library's class
KEPT = [[[], USED], [['update a {"n":5} all'], USED], [1, 1, 1]]
WANT = {
    "kept: morph": KEPT,
    "kept: outer": KEPT,
    "kept: inner": KEPT,
    # There the element leaves the page for a moment, so its field says blur.
    "kept: in a browser without moveBefore": [[["blur a"], USED], [["blur a", 'update a {"n":5} all'], USED], [1, 1, 1]],
    "kept: the caret in an editor, moveBefore true": [True, True, 2, 4],
    "kept: the caret in an editor, moveBefore false": [True, True, 2, 4],
    "kept: the host is the target": [['update a {"n":2} all'], USED],
    "two change places": [['update b {"n":2} all'], [True, True, ["in b", "in a"], 2]],
    "no update: rebuilt": [[[], USED], ["blur a", "destroy a", 'mount a {"n":2}'], [2, "", 1]],
    "one goes, one comes": [["destroy a", 'mount c {"n":1}'], [2, ["b", "c"]]],
    "the same id in an earlier region": [[[], USED], ["blur a", "destroy a", 'mount a {"n":9}'], [1, "first"]],
    "a name that only the parser takes": ["x", "new", ["!no"], True, 2, 2, 2],
    "all go": [["destroy a"], [0, [], 2]],
    "another adapter or tag": [["destroy a", "destroy b", 'mount a {"n":1}', 'mount b {"n":1}'], [2, "article", "fixed"]],
    "an adapter whose script arrives late": [[], ['mount a {"n":2,"m":1}'], ["a"]],
    "a paint while a mount of another package waits": [['update a {"n":2} all'], ["destroy a", 'mount a {"x":1}']],
    "an adapter that nobody has": [["destroy a"], 0],
    "painted while it loads": [['mount a {"n":1}'], ['update a {"n":2} all'], 1],
    "gone while it loads": [['mount a {"n":1}', "destroy a"], [0, []]],
    "the inside is the server's": [
        [["destroy s", 'mount s {"n":1}'], USED], ["destroy s", 'update a {"n":2} all', 'mount s {"n":2}', "update s"], USED, ["3", 1, 2],
    ],
    "the inside is the server's, painted while it loads": [
        ['mount s {"slow":1}', "destroy s", 'mount s {"slow":1}'], ["two", 1, 1],
    ],
    "spotlight and confetti": ["two", 1, 1, False],
    "a preset keeps what the visitor did": "21",
    "a destroy that empties the host around a kept widget": [[], USED, [2, ["a", "b", "s"], 2]],
    "radios of two widgets": ["m", "m"],
    "a style with a variable": ["9px", "20px"],
    "a library that writes into its props": [
        [["mount"], ['update {"list":[{"n":2}]}'], []],
        [{"list": [{"n": 2}], "x": 1}] * 2,
    ],
    "the library and the server change class and style": ["100px", "blue", "", ["lib", "three"]],
    "an update right after a paint while it loads": [['mount s {"slow":1}', "destroy s", "mount s {}", "update s"], 1],
    "a field of the page with the same name goes": True,
    "the region keeps its scroll": 1500,
    "destroy that takes time": [
        ['mount a {"n":1}', 'mount b {"n":1}', "destroy a", "destroy b"], ["ended a", "ended b", 'mount a {"n":3}'], [1, ["a"]],
    ],
    "attributes": [["lib", "three", "two"], "blue", "", "20px", "", "1", "", "0", 1, 1],
    "bridge.update, then a paint": [
        [['update a {"n":2}', 'update b {"n":2}'], {"n": 2, "m": 1}], [], ['update a {"n":1,"m":1} all'],
    ],
    "an optimistic paint that is taken back": [[], USED],
    "the check of the HTML": [[[], [0, False, "new", 0]], [], [0, 1]],
}


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_bridge_kept_cases.mjs")


@pytest.mark.parametrize("morph", ["plain", "idiomorph"])
@pytest.mark.parametrize("case", WANT)
def test_widget(seen, case, morph):
    assert seen[f"{case} {morph}"] == WANT[case]
