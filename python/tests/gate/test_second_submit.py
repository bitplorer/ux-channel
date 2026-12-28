"""A second submit during the first one is sent, and typed text is not lost (#346).

The real client in jsdom. The test answers every request by hand.
"""

from __future__ import annotations

import pytest

from gate.test_live_field_order import _run

# Every answer paints the form empty, with a new Cap.
_STEPS = """
    const doc = t.win.document, log = [];
    t.win.console.warn = (...line) => log.push(line.join(" "));
    const paint = (n) => PAGE.replaceAll("CAP", "cap-" + n);
    doc.body.innerHTML = paint(1);
    const field = () => doc.querySelector("[name=item]");
    const write = (text) => t.type(field(), text);
    const send = async (text) => { if (text) write(text); doc.querySelector("button").click(); await t.settle(); };
    const answer = async (i, n) => { t.calls[i].answer({ ops: [{ op: "morph", target: "[data-channel-id=todo]", html: paint(n) }] });
      await t.settle(); await t.settle(); };
    const out = () => t.calls.map((c) => [JSON.parse(c.text.slice(4)).item, c.cap]);
"""
_BUTTON = """<div data-channel-id="todo"><form><input name="item">
  <button data-channel-action="add" data-channel-cap="CAP">Add</button></form></div>"""
_FORM = """<div data-channel-id="todo"><form data-channel-action="add" data-channel-cap="CAP">
  <input name="item"><button>Add</button></form></div>"""


def run(steps: str, page: str = _BUTTON):
    return _run(_STEPS.replace("PAGE", f"`{page}`") + steps)


both = pytest.mark.parametrize("page", [_BUTTON, _FORM], ids=["button", "form"])


@both
def test_other_values_are_sent_in_order_each_with_the_fresh_cap(page):
    sent, fields = run("""
        const fields = [];
        await send("one"); await send("two"); await send("three");
        for (const n of [0, 1, 2]) { await answer(n, n + 2); fields.push(field().value); }
        await t.wait(2000);
        return [out(), fields];
    """, page)
    assert sent == [["one", "cap-1"], ["two", "cap-2"], ["three", "cap-3"]]
    assert fields == ["three", "three", ""]


@both
def test_the_same_values_are_a_double_click(page):
    assert run("""
        await send("one"); await send(); await send("two"); await send();
        await answer(0, 2); await answer(1, 3); await send(); await t.wait(2000);
        return out();
    """, page) == [["one", "cap-1"], ["two", "cap-2"]]


def test_text_typed_during_the_request_stays_and_can_be_sent_at_once():
    value, caret, sent = run("""
        await send("one"); write("two"); field().setSelectionRange(1, 1);
        await answer(0, 2);
        const seen = [field().value, field().selectionStart];
        await send();
        return [...seen, out()];
    """)
    assert (value, caret) == ("two", 1)
    assert sent == [["one", "cap-1"], ["two", "cap-2"]]


@pytest.mark.parametrize("end", ["fail()", 'answer({ ok: false, error: { code: "conflict", message: "no" } })'])
def test_the_text_stays_when_a_request_fails(end):
    first, second, sent = run(f"""
        const seen = [];
        await send("one"); await send("two");
        for (const i of [0, 1]) {{ t.calls[i].{end}; await t.settle(); await t.settle(); seen.push(field().value); }}
        return [...seen, out().map((call) => call[0])];
    """)
    assert (first, second, sent) == ("two", "two", ["one", "two"])


def test_a_second_click_right_after_the_answer():
    """The answer emptied the field: sent again it would be an empty entry."""
    double, changed = run("""
        await send("one"); await answer(0, 2); await send();
        const double = out().map((call) => call[0]);
        await send("two");
        return [double, out().map((call) => call[0])];
    """)
    assert (double, changed) == (["one"], ["one", "two"])


def test_too_many_submits_say_so_and_keep_the_text():
    sent, value, toast, log = run("""
        for (const text of "1234567") await send(text);
        for (const n of [0, 1, 2, 3, 4, 5]) await answer(n, n + 2);
        return [out().map((call) => call[0]), field().value, doc.getElementById("ux-channel-toasts").textContent, log];
    """)
    assert (sent, value) == (list("123456"), "7")
    assert toast.startswith("Not sent yet") and len(log) == 1


def test_leaving_the_page_sends_the_submits_that_wait():
    assert run("""
        await send("one"); await send("two"); await send("three");
        t.win.dispatchEvent(new t.win.Event("pagehide")); await t.settle();
        return t.calls.map((c) => [JSON.parse(c.text.slice(4)).item, !!c.keepalive]);
    """) == [["one", False], ["two", True], ["three", True]]


_ROW = """<form><input name="item"><input type="checkbox" name="done"><select name="size"><option>S<option>M</select>
  <button data-channel-action="add" data-channel-cap="CAP" data-channel-args='{"i":N}'>Add</button></form>"""


@pytest.mark.parametrize("op", ['{ op: "morph", target: "#rows"', '{ op: "swap", swap: "innerHTML", target: "#rows"'])
def test_every_kind_of_field_goes_back_to_its_own_row(op):
    """The answer puts a new row on top. No field has an id."""
    rows = run(f"""
        const row = (i) => `{_ROW}`.replace("N", i), form = () => doc.querySelectorAll("form")[1];
        const item = (f) => f.querySelector("[name=item]"); // elements.item is a method
        const wrap = (html) => `{op}`.includes("swap") ? html : `<div id="rows">${{html}}</div>`;
        doc.body.innerHTML = `<div data-channel-id="todo"><div id="rows">${{row(1)}}${{row(2)}}</div></div>`;
        await send("one");
        const change = (node) => {{ t.signal(node, "input"); t.signal(node, "change"); }};
        t.type(item(form()), "mine");
        form().elements.done.checked = true; change(form().elements.done);
        form().elements.size.value = "M"; change(form().elements.size);
        t.calls[0].answer({{ ops: [{op}, html: wrap(row(3) + row(1) + row(2)) }}] }});
        await t.settle(); await t.settle();
        return [...doc.querySelectorAll("form")].map((f) => [item(f).value, f.elements.done.checked, f.elements.size.value]);
    """)
    assert rows == [["", False, "S"], ["", False, "S"], ["mine", True, "M"]]


def test_a_field_that_is_not_certain_is_left_alone_and_named():
    values, log = run("""
        doc.body.innerHTML = PAGE + ""; const twin = PAGE.replace("</form>", "</form><form><input name=item></form>");
        await send("one"); write("two");
        t.calls[0].answer({ ops: [{ op: "morph", target: "[data-channel-id=todo]", html: twin.replace("add", "other") }] });
        await t.settle(); await t.settle();
        return [[...doc.querySelectorAll("input")].map((el) => el.value), log];
    """.replace("PAGE", f"`{_BUTTON}`"))
    assert values == ["", ""] and len(log) == 1 and "item" in log[0]


@pytest.mark.parametrize(
    "form, controls, stopped, sent, warned",
    [
        ("", '<button type="button" data-channel-action="add">Add</button>', True, 1, 0),
        ("", '<button type="button" data-channel-action="add">A</button><a data-channel-action="b">B</a>', True, 0, 1),
        ("", '<input data-channel-action="live" data-channel-on="input">', True, 0, 0),
        ("", '<button type="button">x</button>', False, 0, 0),
        ('action="/find"', '<button type="button" data-channel-action="add">Add</button>', False, 0, 0),
        ('method="post"', '<button type="button" data-channel-action="add">Add</button>', False, 0, 0),
    ],
)
def test_enter_in_a_form_without_a_submit_button(form, controls, stopped, sent, warned):
    assert run(f"""
        doc.body.innerHTML = `<form {form}><input name="item">{controls}</form>`;
        write("one");
        const ev = new t.win.Event("submit", {{ bubbles: true, cancelable: true }});
        doc.querySelector("form").dispatchEvent(ev); await t.settle();
        return [ev.defaultPrevented, t.calls.length, log.length];
    """) == [stopped, sent, warned]