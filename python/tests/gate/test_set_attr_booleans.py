"""``set_attr`` with True and False: being there is what counts, except where the text has a meaning (#311)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

import ux_channel
from gate.test_review_r8_client_safe_href import _jsdom_api
from ux_channel.protocol import set_attr
from ux_channel.security.security import filter_outbound_ops

STATIC = Path(ux_channel.__file__).parent / "static"

RUNNER = r"""
const [api, client, page, ops] = process.argv.slice(1);
const { JSDOM } = require(api);
const win = new JSDOM(page, { url: "https://app.test/", runScripts: "dangerously" }).window;
win.eval(require("fs").readFileSync(client, "utf8"));
win.uxChannel.applyResult({ v: "1", ok: true, ops: JSON.parse(ops) }).then(() => {
  const el = win.document.querySelector("#a");
  const attrs = Object.fromEntries(Array.from(el.attributes, (a) => [a.name, a.value]));
  process.stdout.write(JSON.stringify({ attrs, disabled: el.disabled }));
  process.exit(0);
});
"""

SWITCHES = ["disabled", "hidden", "autofocus", "popover", "href"]
TEXTS = ["aria-expanded", "data-open", "contenteditable", "draggable", "spellcheck"]
WORDS = {
    **dict.fromkeys(["autocapitalize", "autocomplete", "autocorrect"], ("on", "off")),
    **dict.fromkeys(
        ["focusable", "hx-boost", "hx-history", "hx-push-url", "hx-replace-url", "hx-validate"], ("true", "false")
    ),
    "translate": ("yes", "no"),
}


def _patched(script, page, attrs):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    ops = filter_outbound_ops([set_attr("#a", attrs)])
    proc = subprocess.run(
        [node, "-e", RUNNER, str(_jsdom_api()), str(STATIC / script), page, json.dumps(ops)],
        capture_output=True, text=True, encoding="utf-8", check=False, timeout=60,
    )  # fmt: skip
    assert proc.returncode == 0 and proc.stdout, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.parametrize("script", ["ux-channel.js", "ux-channel.min.js"])
@pytest.mark.parametrize(
    ("value", "switch", "text"),
    [(False, None, "false"), (True, "", "true"), (None, None, None), ("false", "false", "false")],
)
def test_a_patched_attribute(script, value, switch, text):
    page = f"<button id='a' {' '.join(f'{name}=x' for name in SWITCHES + TEXTS)}>x</button>"
    seen = _patched(script, page, dict.fromkeys(SWITCHES + TEXTS, value))
    want = {"id": "a", **dict.fromkeys(SWITCHES, switch), **dict.fromkeys(TEXTS, text)}
    assert seen["attrs"] == {name: v for name, v in want.items() if v is not None}
    assert seen["disabled"] is (switch is not None)


@pytest.mark.parametrize("script", ["ux-channel.js", "ux-channel.min.js"])
@pytest.mark.parametrize("value", [True, False])
def test_an_attribute_with_its_own_words(script, value):
    seen = _patched(script, "<p id='a'></p>", dict.fromkeys(WORDS, value))
    assert seen["attrs"] == {"id": "a", **{name: words[not value] for name, words in WORDS.items()}}
