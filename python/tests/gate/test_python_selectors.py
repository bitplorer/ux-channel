"""The selectors that Python builds find the element with the id, and no other.

In a real browser, see test_dialog.py for what it needs.
"""

from __future__ import annotations

import json
from html.parser import HTMLParser

import pytest

from gate.test_dialog import run_cases
from ux_channel.bridge.bridge_api import mount_ops
from ux_channel.devtools.agents_api import Agents
from ux_channel.host.channel import Channel, UiBuilder, sel
from ux_channel.mcp.effects import region_uid_from_target
from ux_channel.protocol.encode import encode_result
from ux_channel.protocol.types import Result
from ux_channel.render.html_safe import esc
from ux_channel.render.morph_ir import MorphNode
from ux_channel.render.projections import morph_from_ir

IDS = ["Row:1", "a.b", "it's", "a b", "a&b", 'say "hi"', "back\\slash", "end\\", 'x"],p,[y="', "x,p", "two\nlines", "two\rlines", "two\flines"]
ATTRS = ("data-channel-id", "data-channel-bridge-id", "id")


def html(attr: str, uid: str) -> str:
    value = esc(uid).replace("\r", "&#13;")  # a browser reads a bare one as \n
    return f'<i {attr}="{value}">x</i>'


def returned(attr: str, uid: str) -> str:
    return encode_result(html(attr, uid)).ops[0]["target"]


BUILDS = {
    "sel": ("data-channel-id", sel),
    "region": ("data-channel-id", lambda uid: UiBuilder().region(uid, "x")._ops[0]["target"]),
    "bridge": ("data-channel-bridge-id", lambda uid: mount_ops(uid, "x")[0]["target"]),
    "tree": ("data-channel-id", lambda uid: morph_from_ir(MorphNode("region", tag="i", uid=uid))[0]["target"]),
    "returned HTML": ("data-channel-id", lambda uid: returned("data-channel-id", uid)),
    "returned HTML with an id": ("id", lambda uid: returned("id", uid)),
}


@pytest.mark.browser
def test_a_selector_finds_its_own_element_only(monkeypatch):
    page = "<p>other</p>" + "".join(html(attr, uid) for attr in ATTRS for uid in IDS)
    asked = [[name, attr, uid, build(uid)] for name, (attr, build) in BUILDS.items() for uid in IDS]
    monkeypatch.setenv("SELECTOR_CASES", json.dumps({"html": page, "asked": asked}))
    seen = run_cases("js_python_selectors_cases.mjs")
    assert seen == {"wrong plain": [], "wrong idiomorph": []}


def test_an_agent_is_told_the_id_itself():
    assert [region_uid_from_target(sel(uid)) for uid in IDS] == IDS
    told = Agents(None).effects(Result(ok=True, ops=[{"op": "morph", "target": sel(uid)} for uid in IDS]))
    assert list(told.changed) == IDS
    assert region_uid_from_target("[data-channel-id='a']") == region_uid_from_target("[data-channel-id=a]") == "a"


@pytest.mark.parametrize("uid", IDS)
def test_a_region_that_is_there_is_not_wrapped_again(uid):
    ch = Channel.boot(secret="s" * 32)
    own, bare = html("data-channel-id", uid), "<i>data-channel-id=&quot;x&quot;</i>"
    assert ch.patch({uid: own}).ops[0]["html"] == own
    assert ch.patch({uid: bare}).ops[0]["html"] == ch.wrap(uid, bare)


def test_a_plain_id_keeps_its_short_selector():
    assert returned("id", "cart-1") == "#cart-1"
    assert sel("Cart:root") == '[data-channel-id="Cart:root"]'


@pytest.mark.parametrize("text", [
    '<p id="" class="c"><b id="own">x</b></p>',
    '<p data-id="other" id="own">x</p>',
    '<p id="own" id="other">x</p>',
    '<p id = "own" class="a">x</p><p id="other">x</p>',
    """<p id="own" title = "is id='other'">x</p>""",
    '<!-- <p id="other"> --><p id="own">x</p>',
    """<p data-x=it's id="own">x</p><p id="other">x</p>""",
    """<p title="is id='other'" id="own">x</p>""",
    '<!doctype html><title>is id="other"</title><p id="own">x</p>',
    '<p id="own">x</p><p data-x-data-channel-id="other">x</p>',
])
def test_only_the_id_of_an_element_is_the_target_of_returned_html(text):
    assert encode_result(text).ops[0]["target"] == "#own"


@pytest.mark.parametrize(("start", "target", "parts"), [
    ('<p id="own">', "#own", 1),
    ('<p id="a"><p data-channel-id="own">', '[data-channel-id="own"]', 1),
    ('<p id="a"><P DATA-CHANNEL-ID="own">', '[data-channel-id="own"]', 1),
    ('<p id="own">data-channel-id', "#own", 5),  # an element further down could have it
])
def test_returned_html_is_read_only_as_far_as_needed(monkeypatch, start, target, parts):
    read, feed = [], HTMLParser.feed
    monkeypatch.setattr(HTMLParser, "feed", lambda parser, text: read.append(text) or feed(parser, text))
    assert encode_result(start + "<b>x</b>" * 10_000).ops[0]["target"] == target
    assert len(read) == parts


def test_the_id_of_a_tree_is_never_a_selector():
    assert morph_from_ir(MorphNode("region", tag="i", uid="[x]"))[0]["target"] == '[data-channel-id="[x]"]'
    assert morph_from_ir(MorphNode("region", tag="i", uid="a"), target="[x]")[0]["target"] == "[x]"
