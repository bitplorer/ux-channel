"""A function or a class where a text or an address belongs raises, before a visitor can see its text."""

from __future__ import annotations

from functools import cache, partial

import pytest

from ux_channel import ActionError, Channel, ChannelConfig, Intent, navigate, push_url, set_attr, set_text, swap, toast
from ux_channel.host.state_planes import ClientPlane
from ux_channel.protocol import Result

ch = Channel(config=ChannelConfig.development(secret="x" * 40))


@ch.region
def row(ctx):
    return "<i>1</i>"


def page(): ...


class Cart: ...


@ch.region
def uncalled(ctx):
    return page


CALLS = {
    "done, a function": lambda: ch.done(page),
    "done, a class": lambda: ch.done(notice=Cart),
    "done, with a region": lambda: ch.done(page, refresh=[row]),
    "done, go": lambda: ch.done(go=page),
    "notice": lambda: ch.notice(row),
    "redirect": lambda: ch.redirect(page),
    "fail.auth": lambda: ch.fail.auth(page),
    "fail.code": lambda: ch.fail.code(page, "no"),
    "fail.valid, message": lambda: ch.fail.valid({}, message=page),
    "fail.valid, html": lambda: ch.fail.valid({}, region="row", html=page),
    "ActionError": lambda: ActionError("conflict", page),
    "Result.failure": lambda: Result.failure("conflict", page),
    "patch, html": lambda: ch.patch(row, page),
    "patch, many": lambda: ch.patch({"row": page}),
    "html": lambda: ch.html(uncalled),
    "html, no wrapper": lambda: ch.html(uncalled, wrap=False),
    "wrap": lambda: ch.wrap("row", page),
    "a partial": lambda: ch.notice(partial(page)),
    "a cached function": lambda: ch.notice(cache(page)),
    "a method": lambda: ch.notice("row".upper),
    "patch, no region": lambda: ch.patch(page, "<i>2</i>"),
    "done, no region": lambda: ch.done(refresh=[page]),
    "ui.toast": lambda: ch.ui.toast(len),
    "client.flush": lambda: ClientPlane().flush(notice=page),
    "toast": lambda: toast(page),
    "navigate": lambda: navigate(page),
    "push_url": lambda: push_url(page),
    "set_text": lambda: set_text("#a", page),
    "set_attr": lambda: set_attr("#a", {"title": page}),
    "swap": lambda: swap("#a", Cart),
}


@pytest.mark.parametrize("call", CALLS)
def test_a_function_or_a_class_raises_with_its_name(call):
    with pytest.raises(TypeError, match=r"cannot be a (function, got (page|row|len|partial|upper)|class, got Cart)"):
        CALLS[call]()


@pytest.mark.parametrize("given", [row, [row], (row,)], ids=["region", "list", "tuple"])
def test_a_region_as_the_notice_says_where_it_goes(given):
    with pytest.raises(TypeError, match=r"To paint a region: ch\.done\(refresh=\[row\]\)"):
        ch.done(given)


class Tag:
    """Of another library: it can be called, and it has a text of its own."""

    def __call__(self): ...

    def __str__(self):
        return "<b>2</b>"


class Lazy:
    """A text that also has a ``__get__``, and no name."""

    def __get__(self, obj, owner=None):
        return self

    def __str__(self):
        return "later"


def test_what_has_a_text_of_its_own_stays_allowed():
    assert ch.done(3).ops[0]["message"] == 3
    tag = Tag()
    assert toast(tag)["message"] is tag
    assert str(ch.notice(Lazy()).ops[0]["message"]) == "later"
    assert "<b>2</b>" in ch.patch({"row": tag}).ops[0]["html"]


def test_a_region_that_returns_a_function_is_not_painted(caplog):
    result = ch.done(refresh=[uncalled])
    assert "function" not in str(result.ops)
    assert "what a region returns cannot be a function, got page" in caplog.text


def test_every_call_takes_the_region_itself():
    assert ch.wrap(row, "a") == ch.wrap("row", "a")
    assert ch.ui.region(row, "<i>2</i>").ok().ops == ch.ui.region("row", "<i>2</i>").ok().ops
    assert ch.fail.valid({}, region=row, html="<i>2</i>").ops == ch.fail.valid({}, region="row", html="<i>2</i>").ops


def test_patch_takes_the_region_itself_as_refresh_does():
    want = ch.patch("row", "<i>2</i>").ops
    assert ch.patch(row, "<i>2</i>").ops == want
    assert page not in ch.regions
    assert ch.patch({row: "<i>2</i>"}).ops[0]["target"] == want[0]["target"]


def test_what_is_no_region_is_named_by_its_type_only():
    with pytest.raises(TypeError, match="got dict$"):
        ch.done(refresh=[{"mail": "ann@app.test"}])


def test_the_visitor_sees_no_function_and_the_log_names_it(caplog):
    @ch.on
    def add():
        return ch.done(row)

    result = ch.registry.dispatch(Intent(action="add", args={}, cap=ch.mint("add", {})))
    assert (result.ok, result.ops, result.error.message) == (False, [], "internal error")
    assert "ch.done(refresh=[row])" in caplog.text