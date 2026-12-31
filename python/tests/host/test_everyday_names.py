"""The short forms of the everyday calls."""

import pytest

from ux_channel import Channel, ChannelConfig, state
from ux_channel.host.ssr_state import NoSessionSubject
from ux_channel.host.testing import ChannelTest


@pytest.fixture
def ch():
    return Channel(config=ChannelConfig.development(secret="dev-secret-key-32chars-minimum!!!!"))


def test_a_control_spreads_as_keywords(ch):
    @ch.on
    def add(sku: str = ""):
        pass

    attrs = ch.control(add, trust_sku="a", extra={"hidden": True})
    assert dict(**attrs) == attrs.as_dict()


@pytest.mark.parametrize("webrtc", [False, True])
def test_body_attrs_are_a_dict_and_their_html(ch, webrtc):
    attrs = ch.webrtc.body_attrs() if webrtc else ch.body_attrs(push_topic='a"><b')
    assert isinstance(attrs, dict) and attrs == dict(attrs)
    html = f"<body {attrs}>"
    assert html.count("<") == html.count(">") == 1
    assert "{" not in html.split("data-channel-webrtc-ice=")[0]
    if not webrtc:
        assert 'data-channel-push-topic="a&quot;&gt;&lt;b"' in html


def test_body_attrs_show_the_same_in_every_template_form(ch):
    attrs = ch.body_attrs()
    assert str(attrs) == f"{attrs}" == attrs.__html__()


def test_session_is_one_value_per_visitor(ch):
    step = ch.session("step", 1)

    @ch.on
    def next_step():
        step.add(1)

    one, two = ChannelTest(ch, sub="one"), ChannelTest(ch, sub="two")
    one.click("next_step").assert_ok()
    one.click("next_step").assert_ok()
    two.click("next_step").assert_ok()
    seen = []

    @ch.on
    def look():
        seen.append((step(), state(ch).session("step", 1)()))

    one.click("look").assert_ok()
    two.click("look").assert_ok()
    assert seen == [(3, 3), (2, 2)]
    with pytest.raises(NoSessionSubject):
        step.set(9)


def test_session_keeps_the_settings_of_state(ch):
    st = state(ch, allow=["ui.theme"], strict=False)
    before = st.client.describe()
    ch.session("n", 0)
    assert state(ch, allow=["ui.theme"], strict=False) is st
    assert ch.st is st and st.client.describe() == before


@pytest.mark.parametrize("old", [{"toast": "x"}, {"toast_level": "error"}, {"login": True}, {"after": ["a"]}])
def test_on_has_one_name_for_each_option(ch, old):
    with pytest.raises(TypeError, match=next(iter(old))):
        ch.on("save", **old)
