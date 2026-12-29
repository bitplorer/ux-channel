import json
from html.parser import HTMLParser

import pytest

from ux_channel import Channel
from ux_channel.render.html import action_attrs, attr_escape, button, form_open, json_attr

EVIL = """'"></p><img src=x onerror="run()">&quot;"""


def test_json_attr_escapes_quotes():
    s = json_attr({"n": 1, "s": 'a"b'})
    assert "quot" in s or "&" in s
    s2 = json_attr({"x": "<script>"})
    assert "script" in s2
    assert "<script>" not in s2 or "lt" in s2


def test_action_attrs():
    a = action_attrs("Counter.inc", trust={"n": 1}, cap="tok", target="#c")
    assert "data-channel-action" in a and "Counter.inc" in a
    assert "data-channel-cap" in a
    assert "data-channel-target" in a


def test_button():
    b = button("+", "Counter.inc", trust={"n": 0}, cap="c")
    assert b.startswith("<button")
    assert "Counter.inc" in b
    escaped = attr_escape("<x>")
    assert "x" in escaped
    assert "<x>" != escaped or escaped.startswith("&")


class _Tags(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags, self.text = [], ""
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.text += data


@pytest.mark.parametrize("html", [
    button(EVIL, EVIL, trust={"s": EVIL}, cap=EVIL, target=EVIL, type=EVIL, class_name=EVIL, title=EVIL),
    form_open(EVIL, cap=EVIL, target=EVIL, method=EVIL, class_name=EVIL, uid_id=EVIL, title=EVIL),
    Channel.boot(secret="html-helpers-secret-32-characters").wrap(EVIL, "", title=EVIL),
], ids=["button", "form_open", "wrap"])
def test_no_value_leaves_its_attribute(html):
    page = _Tags(html)
    [(tag, attrs)] = page.tags
    args = attrs.pop("data-channel-args", None)
    assert args is None or json.loads(args) == {"s": EVIL}
    assert len(attrs) >= 2 and set(attrs.values()) == {EVIL}
    assert page.text == (EVIL if tag == "button" else "")
