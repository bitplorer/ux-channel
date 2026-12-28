"""The ops inside ``Op.timer_set`` reach the page (#312)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

import ux_channel
from gate.test_review_r8_client_safe_href import _jsdom_api
from ux_channel.ops import Op, from_classic, to_classic
from ux_channel.protocol import ops

CLIENT = Path(ux_channel.__file__).parent / "static" / "ux-channel.js"

RUNNER = r"""
const [api, client, wire] = process.argv.slice(1);
const { JSDOM } = require(api);
const win = new JSDOM("<b id='a'>before</b>", { url: "https://app.test/", runScripts: "dangerously" }).window;
win.eval(require("fs").readFileSync(client, "utf8"));
win.uxChannel.applyResult({ v: "1", ok: true, ops: JSON.parse(wire) }).then(() => {
  // Set after the timers of the ops and just as long, so it runs after them.
  win.setTimeout(() => {
    process.stdout.write(win.document.getElementById("a").textContent);
    process.exit(0);
  }, 0);
});
"""


def _timers(text):
    return [Op.timer_set("t", 0, Op.set_text("#a", text))]


def test_the_browser_runs_the_ops_of_a_timer():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    proc = subprocess.run(
        [node, "-e", RUNNER, str(_jsdom_api()), str(CLIENT), json.dumps(to_classic(_timers("after")))],
        capture_output=True, text=True, encoding="utf-8", check=False, timeout=60,
    )  # fmt: skip
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == "after"


def test_a_timer_has_the_wire_form_of_the_protocol_op():
    wire = to_classic([Op.timer_set("t", 5, Op.timer_set("u", 6, Op.remove("#a")))])
    assert wire == [ops.timer_set("t", 5, ops.timer_set("u", 6, ops.remove("#a")))]
    assert to_classic(from_classic(wire)) == wire
