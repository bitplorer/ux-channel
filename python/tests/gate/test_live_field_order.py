"""Text typed into a live field reaches the server once, and before the action that follows it (#254).

The real client in jsdom. The runner moves the clock and answers the calls by hand.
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
const win = new JSDOM(`<!doctype html><body>
  <div data-channel-id="doc">
    <input id="title" name="title" data-channel-action="save" data-channel-on="input">
    <input id="both" name="both" data-channel-action="both" data-channel-on="input change blur">
    <input id="once" name="once" data-channel-action="once" data-channel-on="input blur once">
    <input id="leave" name="leave" data-channel-action="leave" data-channel-on="input blur">
    <button id="publish" data-channel-action="publish">publish</button>
    <div data-channel-on="swipe.horizontal"><button id="next" data-channel-action="next" data-channel-on="click swipe.left">next</button></div>
  </div>
  <div data-channel-id="other"><button id="other" data-channel-action="other">other</button></div>
  <div data-channel-id="list">
    <button class="del" data-channel-action="del" data-channel-args='{"i":1}'>x</button>
    <button class="del" data-channel-action="del" data-channel-args='{"i":2}'>x</button>
  </div>
  <form id="form" data-channel-action="send">
    <input id="mail" name="mail" data-channel-action="check" data-channel-on="blur delay:500">
    <input id="draft" name="draft" data-channel-action="draft" data-channel-on="input">
  </form>
  <form id="live" data-channel-action="search" data-channel-on="input"><input id="word" name="word"></form>
  <form id="plain"><input id="note" name="note" data-channel-action="note" data-channel-on="input"></form>
  <input class="row" name="a" data-channel-action="row" data-channel-on="input">
  <input class="row" name="b" data-channel-action="row" data-channel-on="input">
  <input class="left" name="a" data-channel-action="left" data-channel-on="blur">
  <input class="left" name="b" data-channel-action="left" data-channel-on="blur">
  <select id="pick" name="pick" data-channel-action="pick" data-channel-on="change"><option>x</option></select>
</body>`, { url: "https://app.test/", runScripts: "dangerously" }).window;

let now = 0, timers = [], calls = [];
win.setTimeout = (fn, ms) => { timers.push({ fn, at: now + (ms || 0) }); return timers[timers.length - 1]; };
win.clearTimeout = (t) => { timers = timers.filter((x) => x !== t); };
win.fetch = (url, init) => new Promise((resolve, reject) => {
  const body = JSON.parse(init.body);
  calls.push({ text: body.action + " " + JSON.stringify(body.form || body.args), at: now, cap: body.cap, keepalive: init.keepalive, fail: () => reject(new Error("down")), answer: (result) => resolve({
    ok: true, status: 200, headers: { get: () => "application/json" }, json: async () => ({ v: "1", ok: true, ops: win.OPS || [], ...result }),
  }) });
});
win.eval(src);

const settle = () => new Promise((r) => setImmediate(r));
async function wait(ms) {
  const end = now + ms;
  for (;;) {
    const due = timers.filter((t) => t.at <= end).sort((a, b) => a.at - b.at)[0];
    if (!due) break;
    timers = timers.filter((t) => t !== due);
    now = Math.max(now, due.at); due.fn(); await settle();
  }
  now = end; await settle();
}
const el = (id) => win.document.getElementById(id);
const fire = (node, ev) => node.dispatchEvent(ev);
const signal = (node, name) => fire(node, new win.Event(name, { bubbles: true }));
function type(node, text) { node.focus(); node.value = text; signal(node, "input"); }
const key = (node, name, more) => fire(node, new win.KeyboardEvent("keydown", { key: name, bubbles: true, ...more }));
const submit = (id) => fire(el(id), new win.Event("submit", { bubbles: true, cancelable: true }));
const sent = () => calls.map((c) => c.text);
async function answerAll() { for (const c of calls) c.answer(); await settle(); await settle(); }

(async () => {
  await wait(100);
  const out = await (new Function("t", "return (async () => {" + process.argv[3] + "})()"))(
    { win, el, type, key, submit, signal, wait, settle, sent, answerAll, calls, now: () => now, require });
  process.stdout.write(JSON.stringify(out));
  process.exit(0);
})().catch((err) => { console.error(err && err.stack || err); process.exit(1); });
"""


def _run(steps: str):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    proc = subprocess.run(
        [node, "-e", _RUNNER, str(_jsdom_api()), str(_CLIENT), steps],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


SAVE = 'save {"title":"abc"}'


def test_input_waits_300_ms_and_change_180():
    assert _run("""
        const from = t.now();
        t.type(t.el("title"), "abc"); await t.wait(1000);
        t.signal(t.el("pick"), "change"); await t.wait(1000);
        return t.calls.map((c) => c.at - from);
    """) == [300, 1180]


def test_a_click_in_the_component_follows_the_text_and_its_answer():
    before, after, end = _run("""
        t.type(t.el("title"), "abc"); await t.wait(50);
        t.el("publish").click(); await t.settle();
        const before = t.sent();
        await t.answerAll();
        const after = t.sent();
        await t.answerAll(); await t.wait(2000);
        return [before, after, t.sent()];
    """)
    assert before == [SAVE]
    assert after == end == [SAVE, "publish {}"]


def test_a_click_waits_for_a_save_that_already_runs():
    before, after = _run("""
        t.type(t.el("title"), "abc"); await t.wait(300);
        t.el("publish").click(); await t.settle();
        const before = t.sent();
        await t.answerAll();
        return [before, t.sent()];
    """)
    assert (before, after) == ([SAVE], [SAVE, "publish {}"])


def test_another_component_is_not_held_up():
    assert _run("""
        t.type(t.el("title"), "abc"); await t.wait(300);
        t.el("other").click(); await t.settle();
        return t.sent();
    """) == [SAVE, "other {}"]


def test_a_submit_follows_the_draft():
    before, end = _run("""
        t.type(t.el("draft"), "abc"); await t.wait(50);
        t.key(t.el("draft"), "Enter"); t.submit("form"); await t.settle();
        const before = t.sent();
        await t.answerAll(); await t.wait(2000);
        return [before, t.sent()];
    """)
    assert before == ['draft {"mail":"","draft":"abc"}']
    assert end == ['draft {"mail":"","draft":"abc"}', 'send {"mail":"","draft":"abc"}']


def test_a_submit_while_two_fields_wait_sends_both_first():
    sent, busy = _run("""
        t.el("mail").focus(); t.el("mail").value = "m"; t.el("mail").blur();
        t.type(t.el("draft"), "abc"); await t.wait(50);
        t.submit("form"); await t.settle();
        for (const _ of "123") await t.answerAll(); // the blur call follows the draft
        await t.wait(2000);
        return [t.sent().map((s) => s.split(" ")[0]), t.el("form").getAttribute("aria-busy")];
    """)
    assert sorted(sent) == ["check", "draft", "send"]
    assert busy is None


def test_a_live_form_is_submitted_once():
    assert _run("""
        t.type(t.el("word"), "abc"); await t.wait(50);
        t.key(t.el("word"), "Enter"); t.submit("live"); await t.wait(2000);
        return t.sent();
    """) == ['search {"word":"abc"}']


def test_enter_without_a_form_sends_at_once_and_once():
    composing, now, later = _run("""
        t.type(t.el("title"), "abc");
        t.key(t.el("title"), "Enter", { isComposing: true }); await t.settle();
        const composing = t.sent();
        t.key(t.el("title"), "Enter"); await t.settle();
        const now = t.sent();
        await t.wait(2000);
        return [composing, now, t.sent()];
    """)
    assert composing == []
    assert now == later == [SAVE]


def test_leaving_the_field_sends_at_once_and_once():
    now, later = _run("""
        t.type(t.el("title"), "abc"); t.el("title").blur(); await t.settle();
        const now = t.sent();
        await t.wait(2000);
        return [now, t.sent()];
    """)
    assert now == later == [SAVE]


def test_a_click_that_leaves_the_field_follows_its_blur_call():
    before, after = _run("""
        t.type(t.el("leave"), "abc"); t.el("leave").blur(); t.el("publish").click(); await t.settle();
        const before = t.sent();
        await t.answerAll();
        return [before, t.sent()];
    """)
    assert before == ['leave {"leave":"abc"}']
    assert after == before + ["publish {}"]


def test_a_blur_call_survives_leaving_the_page():
    assert _run("""
        t.type(t.el("leave"), "abc"); t.el("leave").blur(); await t.settle();
        return [t.sent(), t.calls[0].keepalive];
    """) == [['leave {"leave":"abc"}'], True]


BLUR = """
        const field = t.win.document.querySelector(".left");
        const leave = (text) => { field.focus(); field.value = text; field.blur(); return t.settle(); };
"""


def test_text_left_while_the_field_saves_goes_out_after_the_answer():
    during, after, end = _run(BLUR + """
        await leave("1"); await leave("2"); await leave("3");
        const during = t.sent();
        field.value = "1"; // the first answer sets the field back
        await t.answerAll();
        const after = t.sent();
        await t.answerAll(); await t.wait(2000);
        return [during, after, t.sent()];
    """)
    assert during == ['left {"a":"1"}']
    assert after == end == ['left {"a":"1"}', 'left {"a":"3"}']


def test_text_the_running_call_already_has_is_not_sent_again():
    assert _run(BLUR + """
        await leave("1"); await leave("2"); await leave("1");
        await t.answerAll(); await t.wait(2000);
        return t.sent();
    """) == ['left {"a":"1"}']


def test_the_waiting_text_goes_out_after_an_error_too():
    assert _run(BLUR + """
        await leave("1"); await leave("2");
        t.calls[0].fail(); await t.settle(); await t.settle();
        return t.sent();
    """) == ['left {"a":"1"}', 'left {"a":"2"}']


def test_text_left_while_the_answer_is_applied_goes_out_at_once():
    assert _run(BLUR + """
        t.win.uxBridge = { apply: () => new Promise(() => {}), scan() {} };
        t.win.OPS = [{ op: "bridge.mount", id: "x", package: "slow" }];
        await leave("1"); await t.answerAll(); await leave("2");
        return t.sent();
    """) == ['left {"a":"1"}', 'left {"a":"2"}']


LEAVE = """
        const field = t.el("leave");
        const leave = (text) => { field.focus(); field.value = text; field.blur(); return t.settle(); };
"""


def test_an_action_waits_for_the_waiting_text():
    one, two, three = _run(LEAVE + """
        await leave("1"); await leave("2"); t.el("publish").click(); await t.settle();
        const seen = [t.sent()];
        for (const _ of "12") { await t.answerAll(); seen.push(t.sent()); }
        return seen;
    """)
    first, second = 'leave {"leave":"1"}', 'leave {"leave":"2"}'
    assert (one, two, three) == ([first], [first, second], [first, second, "publish {}"])


def test_leaving_the_page_sends_the_waiting_text_at_once():
    """Also when three calls run already, as many as run at once."""
    sent, keepalive = _run(BLUR + """
        t.el("other").click(); t.el("publish").click();
        await leave("1"); await leave("2");
        t.win.dispatchEvent(new t.win.Event("pagehide")); await t.settle();
        return [t.sent(), t.calls[t.calls.length - 1].keepalive];
    """)
    assert sent == ["other {}", "publish {}", 'left {"a":"1"}', 'left {"a":"2"}']
    assert keepalive is True


@pytest.mark.parametrize("answered", ["", "await t.answerAll();"])
def test_text_changed_back_after_a_later_call_is_sent(answered):
    """The running call has this text, but the input call after it does not."""
    assert _run(LEAVE + f"""
        await leave("1"); t.type(field, "2"); await t.wait(300);
        t.type(field, "1"); await t.wait(50); {answered} field.blur(); await t.settle();
        for (const _ of "123") await t.answerAll();
        return t.sent();
    """) == [f'leave {{"leave":"{text}"}}' for text in "121"]


def test_leaving_the_page_starts_the_calls_that_wait_for_another_answer():
    other, own = _run(LEAVE + """
        const out = [], gone = () => t.win.dispatchEvent(new t.win.Event("pagehide"));
        for (const f of t.win.document.querySelectorAll(".left")) { f.focus(); f.value = "x"; f.blur(); await t.settle(); }
        gone(); await t.settle(); out.push(t.sent());
        for (const _ of "12") await t.answerAll(); t.calls.length = 0;
        t.type(field, "a"); await t.wait(300); t.type(field, "ab"); field.blur(); await t.settle();
        gone(); await t.settle(); await t.answerAll(); await t.answerAll(); out.push(t.sent());
        return out;
    """)
    assert other == ['left {"a":"x"}', 'left {"b":"x"}']
    assert own == ['leave {"leave":"a"}', 'leave {"leave":"ab"}']


def test_a_call_that_still_waits_does_not_follow_newer_text():
    assert _run(LEAVE + """
        t.type(t.el("title"), "abc"); await t.wait(300);
        await leave("1"); t.type(field, "2"); await t.wait(300);
        for (const _ of "123") await t.answerAll();
        return t.sent();
    """) == [SAVE, 'leave {"leave":"2"}']


def test_the_waiting_text_goes_out_although_the_answer_disables_the_field():
    assert _run(BLUR + """
        await leave("1"); await leave("2"); field.disabled = true; await t.answerAll();
        return t.sent();
    """) == ['left {"a":"1"}', 'left {"a":"2"}']


def test_text_typed_later_replaces_the_waiting_text():
    assert _run(LEAVE + """
        await leave("1"); await leave("2");
        t.type(field, "3"); await t.wait(300);
        await t.answerAll(); await t.answerAll(); await t.wait(2000);
        return t.sent();
    """) == ['leave {"leave":"1"}', 'leave {"leave":"3"}']


def test_two_fields_that_both_have_waiting_text_do_not_block_each_other():
    assert _run("""
        const fields = [...t.win.document.querySelectorAll(".left")];
        for (const text of "12") for (const f of fields) { f.focus(); f.value = text; f.blur(); await t.settle(); }
        for (const _ of "1234") await t.answerAll();
        return t.sent().sort();
    """) == ['left {"a":"1"}', 'left {"a":"2"}', 'left {"b":"2"}']  # b's first call was not out yet


def test_two_blur_fields_that_wait_for_each_other_both_send():
    assert _run("""
        t.el("mail").focus(); t.el("mail").value = "m"; t.el("mail").blur();
        t.type(t.el("leave"), "abc"); t.el("leave").blur(); await t.settle();
        await t.answerAll(); await t.answerAll(); await t.wait(2000);
        return t.sent().map((s) => s.split(" ")[0]).sort();
    """) == ["check", "leave"]


def test_two_blur_fields_without_an_id_both_send():
    assert _run("""
        for (const field of t.win.document.querySelectorAll(".left")) {
          field.focus(); field.value = "x"; field.blur(); await t.settle(); await t.answerAll();
        }
        return t.sent();
    """) == ['left {"a":"x"}', 'left {"b":"x"}']


def test_a_field_with_input_change_and_blur_sends_its_text_once():
    assert _run("""
        t.type(t.el("both"), "abc"); await t.wait(50);
        t.signal(t.el("both"), "change"); t.el("both").blur(); await t.wait(2000);
        return t.sent();
    """) == ['both {"both":"abc"}']


def test_text_is_not_lost_when_the_blur_call_cannot_go_out():
    """An earlier blur call still runs, or `once` is used up: the waiting input sends the text."""
    running, once = _run("""
        const both = t.el("both"), once = t.el("once");
        t.type(both, "1"); both.blur(); await t.settle();
        t.type(both, "2"); both.blur(); await t.settle(); await t.answerAll(); await t.wait(2000);
        const running = t.sent(); t.calls.length = 0;
        t.type(once, "1"); await t.wait(300); await t.answerAll(); once.blur(); await t.settle(); await t.answerAll(); await t.wait(1000);
        t.type(once, "2"); once.blur(); await t.settle(); await t.answerAll(); await t.wait(2000);
        return [running, t.sent()];
    """)
    assert running == ['both {"both":"1"}', 'both {"both":"2"}']
    assert once[-1] == 'once {"once":"2"}'


def test_a_click_and_a_swipe_that_wait_for_the_text_both_go_out():
    assert _run("""
        const next = t.el("next"), at = (name, x) => next.dispatchEvent(new t.win.MouseEvent(name, { bubbles: true, clientX: x }));
        t.type(t.el("title"), "abc"); next.click(); await t.settle();
        at("pointerdown", 200); at("pointerup", 50); await t.settle();
        for (const _ of "12") await t.answerAll();
        return t.sent();
    """) == [SAVE, "next {}", "next {}"]


def test_a_second_click_while_the_first_runs_is_dropped():
    assert _run("""
        t.el("publish").click(); await t.wait(1000);
        t.el("publish").click(); await t.settle();
        await t.answerAll(); await t.wait(2000);
        return t.sent();
    """) == ["publish {}"]


def test_a_second_click_does_not_hit_the_row_that_moved_up():
    double, later = _run("""
        const first = () => t.win.document.querySelector(".del");
        const press = () => { // click() alone has no pointer: it counts for its own control
          for (const name of ["pointerdown", "click"]) first().dispatchEvent(new t.win.MouseEvent(name, { bubbles: true, cancelable: true, detail: 1 }));
          return t.settle();
        };
        await press(); await t.answerAll();
        first().remove(); await t.wait(60); await press();
        const double = t.sent();
        await t.wait(300); await press();
        return [double, t.sent()];
    """)
    assert double == ['del {"i":1}']
    assert later == ['del {"i":1}', 'del {"i":2}']


def test_a_click_does_not_wait_for_an_answer_that_never_finishes_applying():
    assert _run("""
        t.win.uxBridge = { apply: () => new Promise(() => {}), scan() {} };
        t.win.OPS = [{ op: "bridge.mount", id: "x", package: "slow" }];
        t.type(t.el("title"), "abc"); await t.wait(300); await t.answerAll();
        t.el("publish").click(); await t.settle();
        return t.sent();
    """) == [SAVE, "publish {}"]


def test_running_keepalive_calls_stay_under_the_browser_limit():
    first, later = _run("""
        const big = "x".repeat(25000);
        for (const id of ["title", "note", "both"]) t.type(t.el(id), big);
        await t.wait(300);
        const first = t.calls.map((c) => c.keepalive);
        await t.answerAll(); t.calls.length = 0;
        t.type(t.el("title"), big); await t.wait(300);
        return [first, t.calls[t.calls.length - 1].keepalive];
    """)
    assert first == [True, True, False]
    assert later is True


@pytest.mark.parametrize("leave", ['t.win.dispatchEvent(new t.win.Event("pagehide"))', 't.submit("plain")'])
def test_leaving_the_page_sends_the_text_with_keepalive(leave):
    small, large = _run(f"""
        t.type(t.el("note"), "abc"); {leave}; await t.settle();
        const small = [t.sent(), t.calls[0].keepalive];
        await t.answerAll();
        t.type(t.el("note"), "\\u0905".repeat(21000)); {leave}; await t.settle();
        return [small, t.calls[1].keepalive];
    """)
    assert small == [['note {"note":"abc"}'], True]
    assert large is False  # 63 KB in UTF-8: over the browser's limit the call would fail


def test_two_fields_without_an_id_both_send():
    assert _run("""
        const [a, b] = t.win.document.querySelectorAll(".row");
        a.value = "1"; t.signal(a, "input"); await t.wait(50);
        b.value = "2"; t.signal(b, "input"); await t.wait(2000);
        return t.sent();
    """) == ['row {"a":"1"}', 'row {"b":"2"}']