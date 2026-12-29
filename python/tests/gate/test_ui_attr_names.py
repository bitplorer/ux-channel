"""Every function that writes attributes takes the names and values that ux-dom takes, and no other."""

from __future__ import annotations

from html.parser import HTMLParser

import pytest

from gate.test_set_attr_booleans import _patched
from ux_channel import Channel
from ux_channel.bridges import GenericBridge, LeafletBridge
from ux_channel.host.channel import UiBuilder
from ux_channel.render import kit, morph_ir
from ux_channel.render.html import ControlAttrs, action_attrs, button, form_open
from ux_channel.render.html_safe import attr_keyword, attr_name, attr_value

NAMES = {
    "class_": "class",
    "cls": "class",
    "className": "class",
    "class_name": "class",
    "for_": "for",
    "html_for": "for",
    "htmlFor": "for",
    "_type": "type",
    "aria_expanded": "aria-expanded",
    "data_open_state": "data-open-state",
    "data_a__b": "data-a:b",
    "data_a_dot_b": "data-a.b",
    "data-a--b": "data-a--b",
    "data-polka-dot-count": "data-polka-dot-count",
    "hx_get": "hx-get",
    "http_equiv": "http-equiv",
    "xlink_href": "xlink:href",
    "aria-label": "aria-label",
    "viewBox": "viewBox",
    "hidden": "hidden",
    "_": "_",
}
HX_ON = {
    "hx_on_click": "hx-on:click",
    "hx_on__after_request": "hx-on::after-request",
    "hx_on_button__press": "hx-on:button:press",
    "hx_on_shown_dot_bs_dot_modal": "hx-on:shown.bs.modal",
    "data_hx_on_click": "data-hx-on-click",
    "data_hx_on_htmx__after_request": "data-hx-on-htmx:after-request",
    "data_hx_on__after_request": "data-hx-on::after-request",
    "hx_on_htmx__after_request": "hx-on:htmx:after-request",
    "hx_on_htmx_after_request": "hx-on:htmx-after-request",
    "hx-on--after-request": "hx-on--after-request",
    "hx-on::after-request": "hx-on::after-request",
}


@pytest.mark.parametrize("given, name", NAMES.items())
def test_the_name(given, name):
    [op] = UiBuilder().set_attr("Menu:button", **{given: "x"})._ops
    assert op["attrs"] == {name: "x"}


@pytest.mark.parametrize("given, name", (NAMES | HX_ON).items())
def test_ux_dom_gives_the_same(given, name):
    tags = pytest.importorskip("ux_dom.dom.src.ext").Tags
    assert tags.clean_attribute(given) == name


@pytest.mark.parametrize("name", ["href_", "_href", "xlink_href"])
def test_the_value_is_checked_under_the_real_name(name):
    [op] = UiBuilder().set_attr("Menu:link", **{name: "javascript:x"})._ops
    assert op["op"] == "noop"


@pytest.fixture(scope="module")
def ch():
    channel = Channel.boot(secret="attr-names-secret-32-characters-x")
    channel.action("Go")(lambda: None)
    return channel


def _written(html):
    """The attributes of the first tag; the browser keeps the first of two with one name."""
    page = HTMLParser()
    page.found = []
    page.handle_starttag = lambda tag, attrs: page.found.append(attrs)
    page.feed(html)
    names = [name for name, _ in page.found[0]]
    assert len(names) == len(set(names))
    return dict(page.found[0])


WRITERS = {
    "ch.wrap": lambda ch, a: _written(ch.wrap("Box:root", "", **a)),
    "ch.control": lambda ch, a: ch.control("Go", extra=a).as_dict(),
    "action_attrs": lambda ch, a: _written(f"<i {action_attrs('Go', extra=a)}>"),
    "button": lambda ch, a: _written(button("Go", "Go", **a)),
    "form_open": lambda ch, a: _written(form_open("Go", **a)),
    "demo_button": lambda ch, a: _written(kit.demo_button(ch, "Go", "Go", **a)),
    "demo_link": lambda ch, a: _written(kit.demo_link(ch, "Go", "Go", **a)),
    "demo_form": lambda ch, a: _written(kit.demo_form(ch, "Go", **a)),
    "demo_submit": lambda ch, a: _written(kit.demo_submit(**a)),
    "attr_string": lambda ch, a: _written(f"<i {kit.attr_string(a)}>"),
    "mount_html": lambda ch, a: _written(kit.mount_html({"attrs": a})),
    "elem": lambda ch, a: _written(morph_ir.lower_html(morph_ir.elem("i", **a))),
    "region": lambda ch, a: _written(morph_ir.lower_html(morph_ir.region("Box:root", **a))),
    "ch.body_attrs": lambda ch, a: ch.body_attrs(extra=a),
    "ui.set_attr": lambda ch, a: UiBuilder().set_attr("Box:root", **a)._ops[0]["attrs"],
}
KEYWORDS = {
    "as_ux_dom": lambda ch, a: ControlAttrs(action="Go", extra=a).as_ux_dom(),
    "GenericBridge": lambda ch, a: GenericBridge(ch, package="w")("w1").mount_attrs(**a),
    "LeafletBridge": lambda ch, a: LeafletBridge(ch)("map").mount_attrs(**a),
}
every_writer = pytest.mark.parametrize("write", [*WRITERS.values(), *KEYWORDS.values()], ids=[*WRITERS, *KEYWORDS])


@pytest.mark.parametrize("write", WRITERS.values(), ids=WRITERS)
def test_every_writer_gives_the_html_name(ch, write):
    given = {"class_": "a", "for_": "b", "data_x": "c", "aria_label": "d", "x-on:click": "e", "_": "f"}
    wanted = {"class": "a", "for": "b", "data-x": "c", "aria-label": "d", "x-on:click": "e", "_": "f"}
    written = write(ch, given)
    assert wanted.items() <= written.items()
    assert not {"class_", "for_", "data_x", "aria_label"} & set(written)


@pytest.mark.parametrize("write", KEYWORDS.values(), ids=KEYWORDS)
def test_keywords_for_ux_dom_give_the_html_name_there(ch, write):
    """These return keywords, and ux-dom gives them back their HTML name."""
    written = write(ch, {"class_": "a", "data-x": "c", "aria_label": "d", "accept-charset": "e"})
    assert {"class": "a", "data_x": "c", "aria_label": "d", "accept-charset": "e"}.items() <= written.items()


@every_writer
@pytest.mark.parametrize("name", ["", "a b", "a\tb", "a\x00b", "a>b", "a<b", "a=b", "a/b", "a'b", 'a"b'])
def test_what_cannot_be_a_name_is_refused(ch, write, name):
    with pytest.raises(ValueError, match="cannot be the name"):
        write(ch, {name: "x"})


@every_writer
@pytest.mark.parametrize("other", ["className", "CLASS"])
def test_two_values_for_one_attribute_are_refused(ch, write, other):
    with pytest.raises(ValueError, match="(?i)'class' is given twice"):
        write(ch, {"class_": "a", other: "b"})


@pytest.mark.parametrize("write", [
    lambda ch, a: ch.control("Go", extra=a),
    lambda ch, a: button("Go", "Go", cap="c", **a),
    lambda ch, a: kit.demo_link(ch, "Go", "Go", **a),
], ids=["ch.control", "button", "demo_link"])
def test_the_cap_of_a_control_cannot_be_given_again(ch, write):
    with pytest.raises(ValueError, match="given twice"):
        write(ch, {"data_channel_cap": "other"})


def test_a_control_has_the_same_names_as_text_and_as_dict(ch):
    control = ch.control("Go", extra={"_class_name_": "a"})
    assert _written(f"<i {control}>") == control.as_dict()


# What is given, and the text in the page; None is an attribute that is not there.
VALUES = {
    "hidden": (False, None),
    "disabled": (True, ""),
    "title": (None, None),
    "lang": ("", ""),
    "tabindex": (0, "0"),
    "translate": (False, "no"),
    "autocomplete": (True, "on"),
    "draggable": (False, "false"),
    "hx_push_url": (True, "true"),
    "aria_expanded": (False, "false"),
    "aria_label": (None, None),
    "data_open": (True, "true"),
    "data_list": (["a"], None),
    "data_map": ({"a": 1}, None),
    "data_word": ("False", "False"),
}
GIVEN = {name: value for name, (value, _) in VALUES.items()}
WANTED = {attr_name(name): text for name, (_, text) in VALUES.items()}
KEPT = {name: text for name, text in WANTED.items() if text is not None}


@pytest.mark.parametrize("write", [w for name, w in WRITERS.items() if name != "ui.set_attr"],
                         ids=[name for name in WRITERS if name != "ui.set_attr"])
def test_every_writer_gives_the_value_its_meaning(ch, write):
    texts = {name: "" if text in (True, None) else text for name, text in write(ch, GIVEN).items()}
    assert {name: text for name, text in texts.items() if name in WANTED} == KEPT


@pytest.mark.parametrize("write", KEYWORDS.values(), ids=KEYWORDS)
def test_ux_dom_gives_these_keywords_the_same_meaning(ch, write):
    given = write(ch, GIVEN)
    assert {name for name in given if attr_name(name) in WANTED} == {attr_keyword(name) for name in KEPT}
    written = _written(str(pytest.importorskip("ux_dom.dom").button("Go", **given)))
    assert {name: written.get(name) for name in WANTED} == {**WANTED, "disabled": "disabled"}


def test_the_browser_gives_set_attr_the_same_meaning():
    """``ui.set_attr`` sends True, False and None as they are."""
    [op] = UiBuilder().set_attr("Box:root", **GIVEN)._ops
    page = f"<button id='a' {' '.join(f'{name}=x' for name in WANTED if not isinstance(GIVEN.get(name.replace('-', '_')), (list, dict)))}>"
    assert _patched("ux-channel.js", page, op["attrs"])["attrs"] == {"id": "a", **KEPT}


def test_the_words_are_those_of_ux_dom():
    words = pytest.importorskip("ux_dom.dom.src.utils.dom_util")
    for name in [*words._TRUE_FALSE_WORDS, "aria-x", "data-x", "ARIA-X", "hidden", "title"]:
        wanted = words.true_false_words(name) or (True, None)
        assert (attr_value(name, True), attr_value(name, False)) == wanted, name


@pytest.mark.parametrize("given, name", HX_ON.items())
def test_hx_on_names_the_event_that_htmx_hears(ch, given, name):
    """Tried in Chrome with htmx 2.0.4: one colon before ``after-request`` is an event nothing sends."""
    assert name in _written(button("Go", "Go", **{given: "run()"}))
    ux_dom = pytest.importorskip("ux_dom.dom")
    assert name in _written(str(ux_dom.button("Go", **ch.control("Go", extra={given: "run()"}).as_ux_dom())))


@pytest.mark.parametrize("given", [
    *(name for name in NAMES if name.startswith(("data", "aria"))),
    "data-x-bind-a", "data-v-bind", "data-transition-enter", "data_transition_leave_to", "data-intersect-enter",
])
def test_a_name_is_the_same_as_text_and_through_ux_dom(ch, given):
    name, control = attr_name(given), ch.control("Go", extra={given: "1"})
    assert name in _written(f"<i {control}>")
    ux_dom = pytest.importorskip("ux_dom.dom")
    assert name in _written(str(ux_dom.button("Go", **control.as_ux_dom())))
