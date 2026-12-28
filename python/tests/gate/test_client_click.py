"""A click on a control the server rendered sends one Intent that the server runs.

The page comes from the real host and is loaded in jsdom with the shipped client, so
the attribute names, the headers and the Intent are checked on both sides.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import ux_channel
from gate.test_review_r8_client_safe_href import _jsdom_api
from ux_channel import Channel, ChannelConfig
from ux_channel.render.kit import attr_string

STATIC = Path(ux_channel.__file__).parent / "static"

RUNNER = r"""
const [api, client, page] = process.argv.slice(1);
const { JSDOM } = require(api);
const errors = [];
const sent = [];
let answer;
const win = new JSDOM(page, { url: "https://app.test/", runScripts: "dangerously" }).window;
win.addEventListener("error", (ev) => errors.push(String(ev.message)));
win.console.error = (...args) => errors.push(args.map(String).join(" "));
win.fetch = (url, init) => {
  sent.push({ url, method: init.method, headers: init.headers, body: init.body });
  return new Promise((resolve) => { answer = resolve; });
};
win.eval(require("fs").readFileSync(client, "utf8"));
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
async function until(ok) {
  for (let i = 0; i < 500 && !ok(); i++) await wait(10);
}
(async () => {
  await until(() => win.document.readyState === "complete");
  const button = win.document.getElementById("bump");
  for (let i = 0; i < 20; i++) button.click();
  await until(() => sent.length);
  button.click();
  await wait(50);
  const busy = button.getAttribute("aria-busy");
  const result = { v: "1", ok: true, ops: [{ op: "morph", target: "#counter", html: '<b id="counter">1</b>' }] };
  answer({
    ok: true, status: 200, json: async () => result,
    headers: { get: (name) => (name.toLowerCase() === "content-type" ? "application/json" : null) },
  });
  await until(() => !button.hasAttribute("aria-busy"));
  process.stdout.write(JSON.stringify({
    sent, errors, busy, counter: win.document.getElementById("counter").textContent,
  }));
  process.exit(0);
})();
"""


FORMS = r"""
const [api, client, page] = process.argv.slice(1);
const { JSDOM } = require(api);
const sent = [];
const win = new JSDOM(page, { url: "https://app.test/", runScripts: "dangerously" }).window;
win.fetch = (url, init) => { sent.push(JSON.parse(init.body).form); return new Promise(() => {}); };
win.eval(require("fs").readFileSync(client, "utf8"));
(async () => {
  while (win.document.readyState !== "complete") await new Promise((resolve) => setTimeout(resolve, 10));
  for (const button of win.document.querySelectorAll("button")) button.click();
  for (let i = 0; i < 500 && sent.length < 2; i++) await new Promise((resolve) => setTimeout(resolve, 10));
  process.stdout.write(JSON.stringify(sent));
  process.exit(0);
})();
"""


@pytest.mark.parametrize("script", ["ux-channel.js", "ux-channel.min.js"])
def test_the_hidden_fields_of_a_plain_form_are_no_values(script):
    """They are for the browser's own post; an action must not get the Cap as an argument."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    fields = "<input type=hidden name=_ux_cap value=c><input name=note value=hi><button>go</button>"
    attrs = "data-channel-cap=c data-channel-action"
    page = f"<!doctype html><form {attrs}=a>{fields}</form><form>{fields.replace('<button', f'<button {attrs}=b')}</form>"
    proc = subprocess.run(
        [node, "-e", FORMS, str(_jsdom_api()), str(STATIC / script), page],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert json.loads(proc.stdout) == [{"note": "hi"}] * 2


@pytest.mark.parametrize("script", ["ux-channel.js", "ux-channel.min.js"])
def test_fast_clicks_send_one_intent_that_the_server_runs(script):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    app = FastAPI()
    ch = Channel.boot(app, config=ChannelConfig.development("s" * 40, require_channel_header=True))
    ran = []

    @ch.on
    def bump(sku: str = ""):
        ran.append(sku)
        return ch.done()

    page = (
        f"<!doctype html><body {attr_string(ch.body_attrs())}><b id='counter'>0</b>"
        f"<button id='bump' {ch.control(bump, trust_sku='X')}>Bump</button></body>"
    )
    proc = subprocess.run(
        [node, "-e", RUNNER, str(_jsdom_api()), str(STATIC / script), page],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    seen = json.loads(proc.stdout)
    assert (seen["errors"], seen["busy"], seen["counter"]) == ([], "true", "1")

    (request,) = seen["sent"]
    assert request["headers"]["X-Channel"] == "1"
    assert request["headers"]["X-Channel-Client-Version"]
    response = TestClient(app).request(
        request["method"], request["url"], content=request["body"], headers=request["headers"]
    )
    assert response.status_code == 200, response.text
    assert ran == ["X"]
