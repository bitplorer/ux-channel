"""``applyResult(result, {keepTyped: true})``: HTML that nobody asked for overwrites no typed text (ux-compose #226).

The real client in jsdom, with and without Idiomorph.
"""

from __future__ import annotations

import json

import pytest

from gate.test_second_submit import libs, run

_STEPS = """
    const at = (name) => doc.querySelector(`[name=${name}]`);
    const change = (el) => { t.signal(el, "input"); t.signal(el, "change"); };
    const apply = async (html, opts) => {
      await t.win.uxChannel.applyResult({ ok: true, ops: [{ op: "morph", target: "[data-channel-id=todo]", html }] }, opts);
      await t.settle();
    };
    const state = () => [...doc.querySelectorAll("input, textarea, select")].map((el) =>
      el.type === "checkbox" || el.type === "radio" ? el.checked
      : el.multiple ? [...el.selectedOptions].map((o) => o.value) : el.value);
"""


def _page(size: str = "S", word: str = "", extra: str = "") -> str:
    def options(on: str) -> str:
        return "".join(f"<option{' selected' if o == on else ''}>{o}</option>" for o in "SML")

    return (
        '<div data-channel-id="todo"><form>'
        f'<input name="item" value="{word}"><textarea name="note"></textarea>'
        '<input type="password" name="pw">'
        '<input type="checkbox" name="done" value="secret-choice">'
        '<input type="radio" name="way" value="a" checked><input type="radio" name="way" value="b">'
        f'<select name="size">{options("S")}</select><select name="tags" multiple>{options("")}</select>'
        f'<input type="hidden" name="order" value="1"></form>{extra}'
        f'<select name="untouched">{options(size)}</select></div>'
    )


_CHANGE = """
    for (const name of ["item", "note", "pw"]) t.type(at(name), "typed " + name);
    at("done").checked = true; change(at("done"));
    const way = doc.querySelector("[name=way][value=b]"); way.checked = true; change(way);
    at("size").value = "M"; change(at("size"));
    for (const i of [0, 2]) at("tags").options[i].selected = true;
    change(at("tags"));
    at("order").value = "2,1"; change(at("order"));
"""
_TYPED = ["typed item", "typed note", "typed pw", True, False, True, "M", ["S", "L"], "2,1"]
_PAINTED = ["", "", "", False, True, False, "S", [], "1"]


@libs
@pytest.mark.parametrize("opts, kept", [("{ keepTyped: true }", _TYPED), ("undefined", _PAINTED)])
def test_every_kind_of_changed_field_stays_and_an_untouched_one_is_new(opts, kept, idiomorph):
    seen, twice = run(
        f"""{_STEPS}{_CHANGE}
        await apply({json.dumps(_page(size="L", extra="<p>new</p>"))}, {opts});
        const seen = state();
        await apply({json.dumps(_page(size="M"))}, {opts}); // a second save
        return [seen, state()];
        """,
        _page(),
        idiomorph,
    )
    assert (seen, twice) == ([*kept, "L"], [*kept, "M"])


@libs
def test_a_form_that_may_show_another_record_is_painted_anew_and_says_so(idiomorph):
    value, told = run(
        f"""{_STEPS}
        t.type(at("note"), "typed note");
        await apply({json.dumps(_page(word="other record"))}, {{ keepTyped: true }});
        return [at("note").value, toasts()];
        """,
        _page(),
        idiomorph,
    )
    assert (value, told) == ("", ["Your last change was not kept"])


@libs
def test_a_changed_field_that_is_gone_is_dropped_and_no_value_is_logged_or_stored(idiomorph):
    out = run(
        f"""{_STEPS}{_CHANGE}
        await apply('<div data-channel-id="todo"><p>empty</p></div>', {{ keepTyped: true }});
        return {{ told: toasts(), log, html: doc.documentElement.outerHTML, url: t.win.location.href, calls: t.calls.length,
          stored: [t.win.localStorage.length, t.win.sessionStorage.length, doc.cookie],
          errors: t.win.uxChannel.lastErrors() }};
        """,
        _page(),
        idiomorph,
    )
    assert out["told"] == [] and out["calls"] == 0 and out["stored"] == [0, 0, ""]
    assert sorted(line.split()[-1] for line in out["log"]) == sorted(
        ["item", "note", "pw", "done", "way", "size", "tags", "order"]
    )
    assert not any(value in json.dumps(out) for value in ("typed", "secret-choice", "2,1"))
