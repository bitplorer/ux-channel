"""``ch.ui.set_attr`` takes the attribute names that ux-dom takes."""

from __future__ import annotations

import pytest

from ux_channel.host.channel import UiBuilder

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
    "hx_get": "hx-get",
    "http_equiv": "http-equiv",
    "xlink_href": "xlink:href",
    "aria-label": "aria-label",
    "viewBox": "viewBox",
    "hidden": "hidden",
}


@pytest.mark.parametrize("given, name", NAMES.items())
def test_the_name(given, name):
    [op] = UiBuilder().set_attr("Menu:button", **{given: "x"})._ops
    assert op["attrs"] == {name: "x"}


@pytest.mark.parametrize("given", NAMES)
def test_ux_dom_gives_the_same(given):
    tags = pytest.importorskip("ux_dom.dom.src.ext").Tags
    assert tags.clean_attribute(given) == NAMES[given]


@pytest.mark.parametrize("name", ["href_", "_href", "xlink_href"])
def test_the_value_is_checked_under_the_real_name(name):
    [op] = UiBuilder().set_attr("Menu:link", **{name: "javascript:x"})._ops
    assert op["op"] == "noop"
