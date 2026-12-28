"""A second submit during the first one is sent, and typed text is not lost (#346).

The real client in jsdom. The test answers every request by hand.
"""

from __future__ import annotations

import pytest

from gate.test_live_field_order import _run
from gate.test_review_r8_client_safe_href import _jsdom_api

# Every answer paints the form empty, with a new Cap.
_STEPS = """
    const doc = t.win.document, log = [];
    const toasts = () => [...doc.querySelectorAll("#ux-channel-toasts > div")].map((el) => el.textContent.split(".")[0]);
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


def run(steps: str, page: str = _BUTTON, idiomorph: bool = False):
    path = str(_jsdom_api().parents[2] / "idiomorph" / "dist" / "idiomorph.js")
    lib = f't.win.eval(t.require("fs").readFileSync({path!r}, "utf8"));' if idiomorph else ""
    return _run(lib + _STEPS.replace("PAGE", f"`{page}`") + steps)


both = pytest.mark.parametrize("page", [_BUTTON, _FORM], ids=["button", "form"])
libs = pytest.mark.parametrize("idiomorph", [False, True], ids=["plain", "idiomorph"])


@libs
@both
def test_other_values_are_sent_in_order_each_with_the_fresh_cap(page, idiomorph):
    sent, fields = run("""
        const fields = [];
        await send("one"); await send("two"); await send("three");
        for (const n of [0, 1, 2]) { await answer(n, n + 2); fields.push(field().value); }
        await t.wait(2000);
        return [out(), fields];
    """, page, idiomorph)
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


def _record(n: int, args: str = "", fields: str = "", form: bool = False) -> str:
    """Record ``n``, whose text is ``v<n>``. Its Cap is ``cap-<n>``."""
    control = f"data-channel-action='add' data-channel-cap='cap-{n}' data-channel-args='{args}'"
    return (
        f"<form {control if form else ''}>{fields or f'<input name=item value=v{n}>'}"
        f"<button {'' if form else control}>Save</button></form>"
    )


_ONE, _TWO, _THREE = (_record(n, f'{{"i":{n}}}') for n in (1, 2, 3))
_HIDDEN = [_record(n, fields=f"<input name=item><input type=hidden name=nr value={n}>") for n in (1, 2)]
_TAB = '<button type=button data-channel-action=tab data-channel-args={"nr":7}>Tab</button></form>'
_TABS = [_record(n).replace("</form>", _TAB) for n in (1, 2)]
_DELETE = "<button type=button data-channel-action=del data-channel-args={'i':%d}>x</button></form>"
_EMPTY = [_record(n, fields="<input name=item>").replace("</form>", _DELETE.replace("'", '"') % n) for n in (1, 2)]
_LISTED = [html.replace("data-channel-args=''", """data-channel-args='{"list":5}'""") for html in _EMPTY]
_STEP = [_record(1), _record(2, fields="<input name=mail>")]


@libs
@pytest.mark.parametrize(
    "before, after, sent, values",
    [
        (_ONE + _TWO + _THREE, _TWO + _THREE, [], ["v2", "v3"]),
        (_ONE + _TWO, _TWO, [], ["v2"]),
        (_ONE, _TWO, [], ["v2"]),
        (_record(1, '{"i":1}', form=True), _record(2, '{"i":2}', form=True), [], ["v2"]),
        (_record(1), _record(2), [], ["v2"]),
        (*_HIDDEN, [], [""]),
        (*_TABS, [], ["v2"]),
        (*_EMPTY, [], [""]),
        (*_LISTED, [], [""]),
        (*_STEP, [], None),
        (_ONE + _TWO, _TWO + _ONE, [["again", "cap-1"]], ["v2", "again"]),
    ],
    ids=["row gone", "one row left", "next record", "form", "no args", "hidden number", "other args", "args of the button beside it", "both have args", "next step", "new order"],
)
def test_text_never_reaches_another_record(before, after, sent, values, idiomorph):
    """Saved, saved again with other text, and the first answer paints ``after``."""
    waiting, typed = [
        run(f"""
            const wrap = (html) => `<div data-channel-id="todo">${{html}}</div>`;
            doc.body.innerHTML = wrap(`{before}`);
            await send("one"); write("again"); {again}
            t.calls[0].answer({{ ops: [{{ op: "morph", target: "[data-channel-id=todo]", html: wrap(`{after}`) }}] }});
            await t.settle(); await t.settle();
            return [out().slice(1), [...doc.querySelectorAll("[name=item]")].map((el) => el.value), toasts()];
        """, idiomorph=idiomorph)
        for again in ("await send();", "")
    ]
    values = values or []
    lost = ["Your last change was not kept"] if values and not sent else []
    assert waiting == [sent, values, lost + ([] if sent else ["Not sent"])]
    assert typed == [[], values, lost]


@libs
def test_a_chosen_option_that_is_gone_leaves_what_the_server_painted(idiomorph):
    assert run("""
        const page = (options) => PAGE.replace('<input name="item">', `<input name="item"><select>${options}</select>`)
          .replace("<select", "<select name=size");
        doc.body.innerHTML = page("<option>S<option>M");
        await send("one");
        const size = doc.querySelector("select"); size.value = "M"; t.signal(size, "change");
        t.calls[0].answer({ ops: [{ op: "morph", target: "[data-channel-id=todo]", html: page("<option>S<option selected>L") }] });
        await t.settle(); await t.settle();
        return doc.querySelector("select").value;
    """.replace("PAGE", f"`{_BUTTON}`"), idiomorph=idiomorph) == "L"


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