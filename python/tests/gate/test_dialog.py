"""An open dialog of the server is a modal one in the browser: Escape, focus, order, toasts.

Real keys and clicks in a real browser: jsdom has no showModal(). CHROME_PATH names the
browser. UX_KEEP_VALUE_REQUIRE_BROWSER=1 (the browser job in CI) fails when there is none.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
CLIENT = HERE.parents[1] / "src" / "ux_channel" / "static" / "ux-channel.js"
IDIOMORPH = HERE / "js_keep_value" / "node_modules" / "idiomorph" / "dist" / "idiomorph.js"

ASK = 'close {}'
TOGGLE = "toggle {}"
WANT = {
    "popover: escape": [[[], "t", [TOGGLE]], [], [], "t", "false"],
    "popover: escape right after it opened": [[[], [TOGGLE, TOGGLE]], []],
    "popover: always in the page": [[], "none", [TOGGLE]],
    "popover: failed": [["p"], "true"],
    "popover: a link outside": [[], [TOGGLE], "link", "#there"],
    "popover: two actions": [[TOGGLE], [TOGGLE, "other {}"], [], "same"],
    "popover: inside": [["p"], []],
    "popover: the opener, slow server": [[TOGGLE], [], "false"],
    "popover: opened": [["p"], "true", "t", [TOGGLE]],
    "popover: text selected out of it": [["p"], []],
    "popover: one in another": [[["p"], ["closeq {}"]], []],
    "popover: in a dialog": [[[], ["d"], [TOGGLE]], []],
    "popover: a tooltip": [["p"], [], [TOGGLE]],
    "popover: a control that is not its opener": [["p2"], []],
    "blur: one call for one leaving": [[1, "f"], 2],
    "blur: a push is no leaving": [[], "f"],
    "blur: a push that takes typed text": 1,
    "blur: saved text does not go out again": [1, "xyz"],
    "blur: a failed save goes out again": {"plain": 2, "idiomorph": 1},  # there the field is not replaced
    "blur: a field in a dialog": [["d"], "live", []],
    "without the script": True,
    "painted open with the page": [["d"], "x"],
    "tab stays inside": ["note", "ok", "x"],
    "escape": [[["d"], "x", []], [[], "open", [ASK]], [[], "open", [ASK]]],
    "escape on a page painted open": [[], [ASK]],
    "typing goes on after escape": "other",
    "failed": [[], ["d"], "typed", True],
    "refused": ["d"],
    "the server keeps it open": ["d"],
    "button, escape and backdrop together": [[ASK], [[], "open", [ASK]]],
    "backdrop": [[], "open", [ASK]],
    "no closedby: only escape": [[["d"], "d", []], [[], "open", [ASK]]],
    "backdrop without closedBy": [["d"], [[], "open", [ASK]]],
    "server closes": [[], "open", ["save {}"]],
    "server takes only the attribute": [[], "other", ["save {}"]],
    "two, one escape each": [
        [["d", "d2"], "x2", ["save {}"]],
        [["d"], "ok", ["save {}", "close2 {}"]],
        [[], "open", ["save {}", "close2 {}", ASK]],
    ],
    "a push paints the lower one": [
        [["d", "d2"], "x2", ["save {}"]],
        [["d"], "ok", ["save {}", "close2 {}"]],
    ],
    "a push while it closes": [[], [[], "open", [ASK]]],
    "a push keeps text and focus of an open one": [["d"], "note"],
    "another answer while it closes": [[], []],
    "a control outside is not clicked": [[], "open", []],
    "no control to tell the server": [[[], "open", []], ["d"]],
    "the same action runs in another component": [ASK, ASK],
    "opened by a form": [[], "go"],
    "toast in the dialog": ["hello", "BODY"],
}


@pytest.fixture(scope="module")
def seen() -> dict:
    browser = os.environ.get("CHROME_PATH") or shutil.which("google-chrome-stable") or shutil.which("google-chrome")
    idiomorph = Path(os.environ.get("IDIOMORPH_PATH") or IDIOMORPH)
    node = shutil.which("node")
    if not (browser and node and idiomorph.is_file()):
        assert os.environ.get("UX_KEEP_VALUE_REQUIRE_BROWSER") != "1", "a browser, node and idiomorph are needed"
        pytest.skip("no browser, node or idiomorph")
    proc = subprocess.run(
        [node, str(HERE / "js_browser.mjs"), browser, str(CLIENT), str(idiomorph), str(HERE / "js_dialog_cases.mjs")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.parametrize("morph", ["plain", "idiomorph"])
@pytest.mark.parametrize("case", WANT)
def test_dialog(seen, case, morph):
    want = WANT[case]
    assert seen[f"{case} {morph}"] == (want[morph] if isinstance(want, dict) else want)