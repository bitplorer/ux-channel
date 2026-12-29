"""A bag's JSON stays inside its script element, and both media modes take the same room names."""
import json
from types import SimpleNamespace

import html5lib
import pytest
from fastapi import FastAPI

from ux_channel import Channel, ChannelConfig
from ux_channel.realtime.sfu import handle_sfu_token
from ux_channel.render.html import json_script
from ux_channel.render.kit import placement_head
from ux_channel.render.placement import Placement

VALUE = "</script><b>&amp; <!--<script> \u2028\u2029 \\u003c 'नमस्ते'"


def make_channel():
    cfg = ChannelConfig.development(
        secret="only-for-tests-0123456789-abcdefghijklmnop",
        sfu_provider="livekit", sfu_url="wss://sfu.example.test", sfu_api_key="key", sfu_api_secret="secret",
    )
    return Channel.boot(FastAPI(), config=cfg)


def head_of(markup):
    page = html5lib.parse(f"<!doctype html><head>{markup}</head><body></body>", namespaceHTMLElements=False)
    assert list(page.find("body")) == [] and not (page.find("body").text or "").strip()
    return list(page.find("head"))


def test_the_json_of_a_media_bag_stays_in_its_element():
    bag = make_channel().media.plugin("lobby", sub=VALUE, mode="sfu")
    head = head_of(bag.scripts_html)
    assert [e.tag for e in head] == ["script"] * (len(bag.scripts) + 1)
    assert json.loads(head[-1].text) == bag.client
    assert bag.client["identity"] == VALUE


def test_the_json_of_a_placement_stays_in_its_element():
    head = head_of(placement_head(Placement(client={VALUE: [VALUE]})))
    assert [e.tag for e in head] == ["script"]
    assert json.loads(head[0].text) == {VALUE: [VALUE]}


def test_client_json_is_safe_in_a_script_in_every_bag():
    ch = make_channel()
    for bag in (
        ch.media.plugin("lobby", sub=VALUE, mode="sfu"),
        ch.webrtc.session("lobby", note=VALUE).plugin(),
        Placement(client={"note": VALUE}),
    ):
        assert not set("<>&\u2028\u2029") & set(bag.client_json)
        assert json.loads(bag.client_json) == bag.client


def test_json_script_keeps_the_value():
    for value in (VALUE, {"a": [1, None, True, 1.5]}, "", []):
        assert json.loads(json_script(value)) == value


@pytest.mark.parametrize("room", ["lobby", "", "org-1.room_2", "कमल", "a b", " lobby", "a/b", "a..b", "a:b", "x" * 65, VALUE])
def test_both_modes_take_the_same_room_names(room):
    ch = make_channel()

    def takes(mode):
        try:
            return ch.media.plugin(room, sub="ann", mode=mode).client["room"]
        except ValueError:
            return None

    assert takes("sfu") == takes("mesh")
    status, body = handle_sfu_token(SimpleNamespace(**{**vars(ch.config), "webrtc_require_ticket": False, "webrtc_require_origin": False}), {"room": room})
    assert (status == 400) == (takes("mesh") is None), body
