"""The op ``refresh``: the page fetches itself once and paints the named elements from it.

The real client in jsdom. The test answers every request by hand, so each order of answers is forced.
"""

from __future__ import annotations

import pytest

from gate.test_lost_push_connection_client import ch, run  # noqa: F401  (fixtures)
from ux_channel.enhance.negotiation import negotiate_ops
from ux_channel.ops.catalog import Op
from ux_channel.ops.translate import from_classic, to_classic
from ux_channel.protocol import refresh

_SETUP = """
  const parts = (n) => `<div id="cart">cart ${n}<input name="note"><form id="f"><input name="text" value="">
    <button data-channel-action="add" data-channel-cap="f-${n}">f</button></form></div><p id="total">total ${n}</p>`;
  const now = (n) => page(n, tickets.ann1).replace("</body>", parts(n) + "</body>");
  win.document.body.insertAdjacentHTML("beforeend", parts(1));
  const text = (sel) => $(sel).firstChild.textContent, both = () => [text("#cart"), text("#total")];
  const ask = (...targets) => ({ op: "refresh", targets });
  const answer = (post, ...ops) => post.reply(200, { ok: true, v: "1", ops });
  // Long enough after the last answer to be no double click.
  const press = async (sel = "body > button") => { timers().filter((x) => x.ms === 280).forEach((x) => x.fn()); $(sel).click(); await settle(); };
"""


@pytest.fixture
def steps(run):  # noqa: F811
    return lambda js: run(_SETUP + js)


def test_an_answer_paints_other_parts_of_the_page_from_one_request(steps):
    out = steps("""
      const asked = [];
      const real = win.fetch; win.fetch = (url, init) => { asked.push([url, init.mode, init.method || "GET"]); return real(url, init); };
      await press(); await answer(posts[0], ask("#cart"), ask("#total", "#cart"));
      const before = both();
      await gets[0].html(now(2));
      return { before, after: both(), other: $("[data-channel-id=mine]").textContent, gets: gets.length, asked: asked[1], told };
    """)
    assert out == {
        "before": ["cart 1", "total 1"],
        "after": ["cart 2", "total 2"],
        "other": "1",  # not named
        "gets": 1,
        "asked": ["https://app.test/shop?q=1", "same-origin", "GET"],
        "told": [],
    }


def test_no_address_of_the_answer_is_used(steps):
    out = steps("""
      const urls = []; const real = win.fetch; win.fetch = (url, init) => { urls.push(url); return real(url, init); };
      await press(); await answer(posts[0], { ...ask("#cart"), href: "https://evil.test/", url: "/other" });
      return urls;
    """)
    assert out == ["/ux-channel/action", "https://app.test/shop?q=1"]


def test_what_is_asked_during_a_request_comes_from_one_more(steps):
    out = steps("""
      await press(); await answer(posts[0], ask("#cart"));
      for (const i of [1, 2, 3]) { await press(); await answer(posts[i], ask("#total")); }
      const during = gets.length;
      await gets[0].html(now(2)); const first = both();
      await gets[1].html(now(3));
      return [during, first, both(), gets.length];
    """)
    assert out == [1, ["cart 2", "total 1"], ["cart 2", "total 3"], 2]


def test_a_page_that_was_asked_for_before_the_action_is_not_used(steps):
    out = steps("""
      await lines[0].lost(); await back();  // the page for the lost connection is on its way
      await press(); await answer(posts[0], ask("#total"));
      const during = gets.length;
      await gets[0].html(now(2)); const old = both();
      await gets[1].html(now(3));
      return [during, old, both()];
    """)
    assert out == [1, ["cart 1", "total 1"], ["cart 1", "total 3"]]


def test_an_action_under_way_that_ends_first_is_not_painted_over(steps):
    out = steps("""
      await press(); await press("#f button");
      await answer(posts[0], ask("#cart", "#total"));
      await answer(posts[1], { op: "morph", target: "#total", html: '<p id="total">total 9</p>' });
      await gets[0].html(now(2)); const first = both();
      await gets[1].html(now(10));
      return [first, both(), gets.length];
    """)
    assert out == [["cart 2", "total 9"], ["cart 2", "total 10"], 2]


@pytest.mark.parametrize("gone", ['{ op: "remove", target: "#f" }', '{ op: "swap", target: "#f", html: "", swap: "delete" }'])
def test_what_another_answer_takes_away_does_not_come_back(steps, gone):
    out = steps(f"""
      const without = (n) => now(n).replace(/<form id="f">[^]*<\\/form>/, "");
      await press(); await press("#f button");
      await answer(posts[0], ask("#cart")); await answer(posts[1], {gone});
      await gets[0].html(now(2)); const first = [text("#cart"), !!$("#f")];
      await gets[1].html(without(3));
      return [first, text("#cart"), !!$("#f"), gets.length, told];
    """)
    assert out == [["cart 1", False], "cart 3", False, 2, []]


def test_an_action_under_way_that_ends_later_paints_last(steps):
    out = steps("""
      await press(); await press("#f button");
      await answer(posts[0], ask("#cart", "#total"));
      await gets[0].html(now(2)); const first = both();
      await answer(posts[1], { op: "morph", target: "#total", html: '<p id="total">total 9</p>' });
      return [first, both(), gets.length, told];
    """)
    assert out == [["cart 2", "total 2"], ["cart 2", "total 9"], 1, []]


def test_typed_text_and_focus_stay_and_the_sent_form_is_empty(steps):
    out = steps("""
      const typed = (sel, v) => { $(sel).value = v; $(sel).dispatchEvent(new win.Event("input", { bubbles: true })); };
      typed("#cart > [name=note]", "a note"); typed("#f [name=text]", "milk");
      $("#cart > [name=note]").focus();
      await press("#f button"); await answer(posts[0], ask("#cart"));
      await gets[0].html(now(2));
      const sent = $("#f [name=text]").value;
      typed("#f [name=text]", "eggs"); await press("#f button"); typed("#f [name=text]", "eggs and tea");
      await answer(posts[1], ask("#cart")); await gets[1].html(now(3));
      return [text("#cart"), $("#cart > [name=note]").value, win.document.activeElement.name, sent, $("#f [name=text]").value, told];
    """)
    assert out == ["cart 3", "a note", "note", "", "eggs and tea", []]


def test_a_push_a_timer_and_a_failed_action_ask_for_no_page(steps):
    out = steps("""
      await lines[0].push([ask("#cart")]);
      await press(); await answer(posts[0], { op: "timer.set", id: "t", ms: 1, ops: [ask("#cart")] });
      const t = timers().find((x) => x.ms === 1); t.fn(); await settle();
      await press();
      await posts[1].reply(200, { ok: false, v: "1", ops: [ask("#cart")], error: { code: "conflict", message: "no" } });
      return [gets.length, both()];
    """)
    assert out == [0, ["cart 1", "total 1"]]


def test_the_answer_to_a_script_can_ask_too(steps):
    out = steps("""
      win.uxChannel.runAction("add", {}, "cap"); await settle();
      await answer(posts[0], ask("#cart")); await gets[0].html(now(2));
      return [both(), gets.length];
    """)
    assert out == [["cart 2", "total 1"], 1]


def test_the_page_of_an_address_that_a_script_has_left_is_not_painted(steps):
    out = steps("""
      await press(); await answer(posts[0], ask("#cart"));
      win.history.pushState(null, "", "/other");
      await gets[0].html(now(2)); const first = text("#cart");
      await gets[1].html(now(3));
      return [first, text("#cart"), gets.length, told];
    """)
    assert out == ["cart 1", "cart 3", 2, []]


@pytest.mark.parametrize("ticket", ["tickets.eve", "null"])
def test_after_another_sign_in_the_whole_page_loads(steps, ticket):
    out = steps(f"""
      const says = []; console.error = (e) => says.push(String(e && e.message || e)); // jsdom cannot load a page, and says so
      await press(); await answer(posts[0], ask("#cart"));
      await gets[0].html(page(2, {ticket}).replace("</body>", parts(2) + "</body>"));
      return [text("#cart"), says.filter((s) => /navigation/.test(s)).length, told];
    """)
    assert out == ["cart 1", 1, []]


def test_a_push_that_the_page_itself_causes_does_not_go_round(steps):
    out = steps("""
      await press(); await answer(posts[0], ask("#cart"));
      await lines[0].push([ask("#cart")]);
      await gets[0].html(now(2)); await lines[0].push([ask("#cart")]);
      return [gets.length, text("#cart")];
    """)
    assert out == [1, "cart 2"]


def test_a_part_that_pushes_paint_all_the_time_does_not_go_round(steps):
    out = steps("""
      await press(); await answer(posts[0], ask("#cart", "#total"));
      for (const n of [2, 3, 4]) {
        await lines[0].push([{ op: "morph", target: "#total", html: `<p id="total">live ${n}</p>` }]);
        await gets[n - 2].html(now(n));
      }
      return [both(), gets.length, told];
    """)
    assert out == [["cart 2", "live 4"], 3, ["refresh_failed"]]


@pytest.mark.parametrize("reply", ["fail()", "reply(503, '')", "reply(0, '')", "reply(403, '')"])
def test_the_visitor_hears_that_the_page_may_be_old(steps, reply):
    out = steps(f"""
      await press(); await answer(posts[0], ask("#cart")); await gets[0].{reply};
      const seen = $("#ux-channel-toasts").textContent;
      await press(); await answer(posts[1], ask("#cart")); await gets[1].html(now(2));
      return [told, seen, text("#cart"), gets.length];
    """)
    assert out == [["refresh_failed"], "This page may show old data. Reload it to go on.", "cart 2", 2]


def test_a_target_that_is_not_there_leaves_the_others_alone(steps):
    out = steps("""
      await press(); await answer(posts[0], ask("#gone", "#total")); await gets[0].html(now(2));
      return [both(), gets.length, told];
    """)
    assert out == [["cart 1", "total 2"], 1, []]


def test_the_visitor_hears_that_the_page_has_no_such_part_any_more(steps):
    out = steps("""
      await press(); await answer(posts[0], ask("#cart", "#total", "body"));
      await gets[0].html(page(2, tickets.ann1).replace("</body>", '<p id="total">total 2</p></body>'));
      return [both(), gets.length, told];
    """)
    assert out == [["cart 1", "total 2"], 1, ["refresh_failed"]]


def test_the_op_on_the_server():
    op = refresh("#cart", "#total")
    assert op == {"op": "refresh", "targets": ["#cart", "#total"]}
    assert to_classic([Op.refresh("#cart", "#total")]) == [op] == to_classic(from_classic([op]))
    assert negotiate_ops([op], None) == ([op], [])
    for wrong in ((), ("",), ("#cart", None)):
        with pytest.raises(ValueError):
            refresh(*wrong)