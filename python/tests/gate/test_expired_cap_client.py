"""A page left open longer than its Caps goes on without a reload (#275).

The real client in jsdom. The test answers every request by hand.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from gate.test_review_r8_client_safe_href import _jsdom_api

_CLIENT = Path(__file__).resolve().parents[2] / "src" / "ux_channel" / "static" / "ux-channel.js"

_RUNNER = r"""
const { JSDOM } = require(process.argv[1]);
const src = require("fs").readFileSync(process.argv[2], "utf8");
// The page as the server paints it: `n` tells one load's Caps from the next one's.
const control = (n, id, action, more) =>
  `<button id="${id}" data-channel-action="${action}" data-channel-cap="${id}-${n}" ${more || ""}>x</button>`;
const page = (n, extra) => `<!doctype html><body>
  <div data-channel-id="doc">
    ${control(n, "pay", "pay", `data-channel-args='{"a":1,"b":2}' data-channel-idempotency="key-${n}"`)}
    ${control(n, "row1", "del", `data-channel-args='{"i":1}'`)}
    ${control(n, "row2", "del", `data-channel-args='{"i":2}'`)}
    ${control(n, "add", "add")}
    <input id="text" name="text" data-channel-action="save" data-channel-on="input" data-channel-cap="text-${n}">
  </div>
  <form id="order" data-channel-action="order" data-channel-cap="order-${n}"><input id="qty" name="qty"></form>
  ${extra || ""}
</body>`;
const win = new JSDOM(page(1, process.argv[4]), { url: "https://app.test/shop?q=1", runScripts: "dangerously" }).window;
const settle = () => new Promise((r) => setImmediate(r));

let timers = [], posts = [], gets = [], toasts = [];
win.setTimeout = (fn, ms) => { timers.push({ fn, ms }); return timers[timers.length - 1]; };
win.clearTimeout = (t) => { timers = timers.filter((x) => x !== t); };
win.fetch = (url, init) => new Promise((resolve, reject) => {
  const reply = (status, type, body) => {
    resolve({ ok: status >= 200 && status < 300, status, headers: { get: (h) => (/content-type/i.test(h) ? type : null) },
      json: async () => body, text: async () => body });
    return settle().then(settle).then(settle);
  };
  const fail = () => { reject(new Error("down")); return settle().then(settle).then(settle); };
  if (!init.method) { gets.push({ url, init, fail, html: (body) => reply(200, "text/html", body), redirect: () => reply(0, "", "") }); return; }
  const body = JSON.parse(init.body);
  const result = (r) => reply(r.ok ? 200 : 401, "application/json", { v: "1", ops: [], ...r });
  posts.push({ body, fail, result, reply,
    ok: (ops) => result({ ok: true, ops: ops || [] }),
    error: (code) => result({ ok: false, error: { code, message: code } }),
    expired: (once) => result({ ok: false, error: { code: "cap_expired", message: "cap expired", details: once === null ? undefined : { once: !!once } } }) });
});
win.eval(src);
win.uxChannel.on("channel:error", (d) => toasts.push(d.entry.code + ": " + d.entry.message));

const el = (id) => win.document.getElementById(id);
const cap = (id) => el(id).getAttribute("data-channel-cap");
const sent = () => posts.map((p) => p.body.cap);
const click = async (id) => {
  timers.filter((t) => t.ms === 280).forEach((t) => t.fn()); // the pause after a click
  el(id).click(); await settle();
};
const type = async (text) => {
  el("text").focus(); el("text").value = text;
  el("text").dispatchEvent(new win.Event("input", { bubbles: true }));
  timers.filter((t) => t.ms === 300).forEach((t) => { win.clearTimeout(t); t.fn(); }); await settle();
};
const submit = async () => {
  el("order").dispatchEvent(new win.Event("submit", { bubbles: true, cancelable: true })); await settle();
};

(async () => {
  await settle();
  const out = await (new Function("t", "with (t) { return (async () => {" + process.argv[3] + "})() }"))(
    { win, el, cap, sent, click, type, submit, settle, page, posts, gets, toasts });
  process.stdout.write(JSON.stringify(out));
  process.exit(0);
})().catch((err) => { console.error(err && err.stack || err); process.exit(1); });
"""

RELOAD = "cap_expired: This page was open for too long. Reload it to go on."


def _run(steps: str, extra: str = ""):
    api = _jsdom_api()
    proc = subprocess.run(
        [shutil.which("node"), "-e", _RUNNER, str(api), str(_CLIENT), steps, extra],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=60,  # a loop in the client
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return json.loads(proc.stdout)


def test_the_click_works_and_the_page_stays_as_it_is():
    out = _run("""
      el("qty").value = "7"; el("qty").focus(); el("qty").setSelectionRange(1, 1);
      const node = el("pay");
      await click("pay"); await posts[0].expired();
      await gets[0].html(page(2)); await posts[1].ok();
      const { url, init } = gets[0];
      return { sent: sent(), keys: posts.map((p) => p.body.idempotency_key), gets: gets.length, toasts,
        get: [url, init.cache, init.mode, init.redirect, init.credentials],
        same: node === el("pay"), text: el("qty").value, focus: win.document.activeElement.id,
        busy: node.hasAttribute("aria-busy") };
    """)
    assert out == {
        "sent": ["pay-1", "pay-2"],
        "keys": ["key-1", "key-1"],  # the first call did not run
        "gets": 1,
        "toasts": [],
        "get": ["https://app.test/shop?q=1", "no-store", "same-origin", "manual", "same-origin"],
        "same": True,
        "text": "7",
        "focus": "qty",
        "busy": False,
    }


def test_the_next_click_of_any_control_costs_nothing():
    out = _run("""
      await click("add"); await posts[0].expired(); await gets[0].html(page(2)); await posts[1].ok();
      await click("add"); await posts[2].ok();
      await click("row2");
      return { sent: sent(), gets: gets.length, order: cap("order"), text: cap("text") };
    """)
    assert out == {
        "sent": ["add-1", "add-2", "add-2", "row2-2"],
        "gets": 1,
        "order": "order-2",
        "text": "text-2",
    }


def test_calls_that_expire_together_share_one_request():
    out = _run("""
      await click("add"); await click("row1"); await submit();
      await posts[0].expired(); await posts[1].expired();
      await gets[0].html(page(2)); await posts[2].expired(true);
      return { sent: sent(), gets: gets.length };
    """)
    assert out["gets"] == 1
    assert sorted(out["sent"][3:]) == ["add-2", "order-2", "row1-2"]


def test_a_call_is_renewed_once_only():
    out = _run("""
      await click("add"); await posts[0].expired(); await gets[0].html(page(2)); await posts[1].expired();
      return { sent: sent(), gets: gets.length, toasts, busy: el("add").hasAttribute("aria-busy") };
    """)
    assert out == {"sent": ["add-1", "add-2"], "gets": 1, "toasts": [RELOAD], "busy": False}


@pytest.mark.parametrize(
    "answer",
    [
        "gets[0].redirect()",
        "gets[0].fail()",
        "gets[0].html('<form action=/login><input name=user></form>')",
        "gets[0].html(page(2).replace('data-channel-action=\"add\"', ''))",
    ],
    ids=["login ended", "offline", "login page", "control is gone"],
)
def test_without_a_new_cap_the_visitor_is_told_to_reload(answer):
    out = _run(f"""
      await click("add"); await posts[0].expired(); await {answer};
      const first = {{ sent: sent(), toasts: toasts.slice() }};
      await click("add"); await posts[1].expired(true); await gets[1].html(page(3)); // it never ran
      return {{ ...first, later: sent().slice(1) }};
    """)
    assert out == {"sent": ["add-1"], "toasts": [RELOAD], "later": ["add-1", "add-3"]}


def test_a_page_that_forbids_html_from_strings_tells_the_visitor_to_reload():
    """Trusted Types without a default policy: a morph fails there as well."""
    out = _run("""
      win.DOMParser.prototype.parseFromString = () => { throw new win.TypeError("requires TrustedHTML"); };
      await click("add"); await posts[0].expired(); await gets[0].html(page(2));
      return { sent: sent(), toasts, busy: el("add").hasAttribute("aria-busy") };
    """)
    assert out == {"sent": ["add-1"], "toasts": [RELOAD], "busy": False}


def test_every_cap_goes_to_one_control_only():
    twin = '<button id="{0}" data-channel-action="buy" data-channel-cap="{0}-{1}">x</button>'
    fresh = twin.format("b1", 2) + twin.format("b2", 2)
    out = _run(
        f"""
      await click("b2"); await posts[0].expired(true); await gets[0].html(page(2, `{fresh}`));
      return {{ sent: sent(), caps: ["b1", "b2", "b3"].map(cap) }};
    """,
        "".join(twin.format(name, 1) for name in ("b1", "b2", "b3")),
    )
    assert out == {"sent": ["b2-1", "b2-2"], "caps": ["b1-2", "b2-2", "b3-1"]}


@pytest.mark.parametrize(
    ("control", "once", "renewed"),
    [("add", True, False), ("add", None, False), ("pay", False, False), ("add", False, True)],
    ids=["once", "not said", "with a key", "reusable"],
)
def test_a_call_whose_answer_got_lost_does_not_run_twice(control, once, renewed):
    out = _run(f"""
      await click("{control}"); await posts[0].fail();
      await click("row1"); await posts[1].expired(); await gets[0].html(page(2));
      const kept = cap("{control}");
      await click("{control}"); await posts[3].expired({json.dumps(once)});
      if (gets[1]) await gets[1].html(page(3));
      return {{ kept, last: posts[posts.length - 1].body.cap, reload: toasts.filter((m) => m.startsWith("cap_exp")) }};
    """)
    assert out["kept"] == f"{control}-1"
    assert out["last"] == f"{control}-{3 if renewed else 1}"
    assert out["reload"] == ([] if renewed else [RELOAD])


def test_a_form_that_was_refused_and_corrected_is_sent():
    out = _run("""
      el("qty").value = "x"; await submit(); await posts[0].error("validation");
      el("qty").value = "3"; await submit(); await posts[1].expired(true); await gets[0].html(page(2));
      return { cap: posts[2].body.cap, form: posts[2].body.form, value: el("qty").value };
    """)
    assert out == {"cap": "order-2", "form": {"qty": "3"}, "value": "3"}


_REFUSED = """const refused = (post, next) => post.result({ ok: false, error: { code: "validation", message: "no" }, meta: { once_cap: next } });"""


def test_refused_values_bring_a_new_once_cap_and_the_text_stays():
    out = _run(_REFUSED + """
      el("qty").value = "x"; await submit(); await refused(posts[0], "new-1");
      const kept = [cap("order"), el("qty").value, cap("add")];
      el("qty").value = "y"; await submit(); await refused(posts[1], "new-2");
      el("qty").value = "3"; await submit(); await posts[2].ok();
      return { kept, sent: sent(), pages: gets.length };
    """)
    assert out == {"kept": ["new-1", "x", "add-1"], "sent": ["order-1", "new-1", "new-2"], "pages": 0}


def test_a_double_submit_goes_out_once_and_a_corrected_one_with_the_new_cap():
    out = _run(_REFUSED + """
      el("qty").value = "x"; await submit(); await submit(); // the same click
      el("qty").value = "3"; await submit(); // typed fast: waits for the answer
      const running = posts.length;
      await refused(posts[0], "new-1"); await settle(); await settle();
      return { running, sent: sent(), forms: posts.map((p) => p.body.form.qty) };
    """)
    assert out == {"running": 1, "sent": ["order-1", "new-1"], "forms": ["x", "3"]}

def test_a_new_once_cap_that_ended_is_renewed_from_the_page():
    out = _run(_REFUSED + """
      el("qty").value = "x"; await submit(); await refused(posts[0], "new-1");
      el("qty").value = "3"; await submit(); await posts[1].expired(true); await gets[0].html(page(2));
      return sent();
    """)
    assert out == ["order-1", "new-1", "order-2"]

def test_live_text_is_renewed_before_the_action_that_follows_it():
    out = _run("""
      await type("a"); await click("add");
      await posts[0].expired(); const waiting = posts.length;
      await gets[0].html(page(2)); await posts[1].ok();
      await settle();
      return { waiting, calls: posts.map((p) => p.body.action), forms: posts[1].body.form, value: el("text").value };
    """)
    assert out == {
        "waiting": 1,
        "calls": ["save", "save", "add"],
        "forms": {"text": "a"},
        "value": "a",
    }


def test_a_call_that_waits_takes_the_cap_another_one_brought():
    out = _run("""
      await type("a"); await click("add"); // waits for the text, with the Cap of the click
      await posts[0].expired(); await gets[0].html(page(2)); await posts[1].ok(); await settle();
      return { sent: sent(), gets: gets.length };
    """)
    assert out == {"sent": ["text-1", "text-2", "add-2"], "gets": 1}


def test_calls_that_wait_in_the_queue_take_the_newest_cap():
    out = _run("""
      for (const id of ["add", "row1", "row2", "pay"]) await click(id);
      await submit(); // three run, two wait
      for (let i = 0; i < 3; i++) await posts[i].expired();
      await gets[0].html(page(2));
      for (let i = 3; i < posts.length; i++) await posts[i].ok();
      return { sent: sent().slice(3).sort(), gets: gets.length, toasts };
    """)
    assert out == {
        "sent": ["add-2", "order-2", "pay-2", "row1-2", "row2-2"],
        "gets": 1,
        "toasts": [],
    }


def test_a_waiting_call_follows_more_than_one_renewal():
    out = _run("""
      win.uxChannel.configure({}); win.document.body.setAttribute("data-channel-concurrency", "1");
      await click("row1"); await click("row2"); await submit(); // one runs, two wait
      await posts[0].expired(); await gets[0].html(page(2)); await posts[1].ok();
      await posts[2].expired(); await gets[1].html(page(3)); await posts[3].ok();
      await posts[4].ok();
      return { sent: sent(), gets: gets.length, toasts };
    """)
    assert out == {
        "sent": ["row1-1", "row1-2", "row2-2", "row2-3", "order-3"],
        "gets": 2,
        "toasts": [],
    }


def test_a_cached_page_with_the_same_caps_tells_the_visitor_to_reload():
    out = _run("""
      await click("add"); await posts[0].expired(); await gets[0].html(page(1));
      await click("row1");
      return { sent: sent(), toasts };
    """)
    assert out == {"sent": ["add-1", "row1-1"], "toasts": [RELOAD]}


def test_a_cached_page_with_caps_from_before_tells_the_visitor_to_reload():
    out = _run("""
      await click("add"); await posts[0].expired(); await gets[0].html(page(2)); await posts[1].ok();
      await click("row1"); await posts[2].expired(); await gets[1].html(page(1)); await posts[3].expired();
      await click("row2");
      return { sent: sent(), toasts };
    """)
    assert out == {
        "sent": ["add-1", "add-2", "row1-2", "row1-1", "row2-1"],
        "toasts": [RELOAD],
    }


def test_newer_live_text_replaces_the_renewal():
    out = _run("""
      await type("a"); await posts[0].expired(); await type("ab");
      await gets[0].html(page(2));
      return { texts: posts.map((p) => p.body.form.text), toasts };
    """)
    assert out == {"texts": ["a", "ab"], "toasts": []}


def test_nothing_of_the_fetched_page_runs_or_enters_the_document():
    out = _run("""
      const before = win.document.body.children.length;
      await click("add"); await posts[0].expired();
      await gets[0].html(page(2, '<script>window.ran = 1</script><img src=x onerror="window.ran = 1"><p id=new>'));
      return { ran: win.ran || 0, same: before === win.document.body.children.length, added: !!el("new"), sent: sent() };
    """)
    assert out == {"ran": 0, "same": True, "added": False, "sent": ["add-1", "add-2"]}


def test_a_confirmation_is_asked_once():
    out = _run("""
      let asked = 0; el("add").addEventListener("click", () => { asked++; });
      await click("add"); await posts[0].expired(); await gets[0].html(page(2)); await posts[1].ok();
      return asked;
    """)
    assert out == 1


def test_a_streamed_answer_is_renewed_too():
    out = _run("""
      win.uxChannel.runAction("add", {}, "add-1", null, { stream: true }); await settle();
      const body = { v: "1", ok: false, ops: [], error: { code: "cap_expired", message: "x", details: { once: false } } };
      await posts[0].reply(200, "text/event-stream", "data: " + JSON.stringify(body) + "\\n\\n");
      await gets[0].html(page(2));
      return sent();
    """)
    assert out == ["add-1", "add-2"]
