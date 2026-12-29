"""The page's settings come from the real body, whatever elements a paint brings.

In a real browser, see test_dialog.py for what it needs.
"""

from __future__ import annotations

import json
from importlib.resources import files

import pytest

from gate.test_dialog import run_cases
from ux_channel.render.morph_policy import strip_dangerous_html

NAMES = json.loads((files("ux_channel") / "render" / "drop_names.json").read_text(encoding="utf-8"))
WANT = {
    "action": ["/ux-channel/action"],
    "socket": ["wss://app.test/own/ws"],
    "webrtc": [],
    "inspector": 0,
    "media": 0,
}
both = pytest.mark.parametrize("morph", ["plain", "idiomorph"])


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_page_settings_cases.mjs")


@pytest.mark.browser
@both
@pytest.mark.parametrize("kind", ["form", "image", "image id"])
@pytest.mark.parametrize("case", WANT)
def test_a_painted_element_brings_no_settings(seen, case, kind, morph):
    assert seen[f"{case}: {kind} {morph}"] == WANT[case]


@pytest.mark.browser
@both
@pytest.mark.parametrize("name", ["tagName", "disabled", "elements", "id"])
def test_a_form_works_with_a_field_of_any_name(seen, name, morph):
    assert seen[f"field: {name} {morph}"] == ["", 1]


@pytest.mark.browser
@both
def test_an_element_is_no_setting_of_the_page(seen, morph):
    assert seen[f"window names {morph}"] == []


@pytest.mark.browser
@both
def test_an_element_does_not_stand_in_for_a_loaded_script(seen, morph):
    assert seen[f"loaded flags {morph}"] == [True, "object", True, False]
    assert seen[f"library names {morph}"] == [True, 0]


@pytest.mark.browser
@both
def test_a_form_with_a_field_remove_can_be_removed(seen, morph):
    assert seen[f"field remove {morph}"] == 0


@pytest.mark.browser
def test_the_lists_hold_every_name_that_our_scripts_read(seen):
    document, form = seen["names plain"]
    assert set(document) <= set(NAMES["document_names"])
    # A field may have these two names: our scripts do not rely on them for a form.
    assert set(form) - {"tagName", "className"} <= set(NAMES["form_names"])


@pytest.mark.parametrize("tag", ["form", "img"])
@pytest.mark.parametrize("attr", ["name", "id"])
def test_strict_drops_a_name_that_hides_a_member_of_document(tag, attr):
    for name in NAMES["document_names"]:
        assert name not in strip_dangerous_html(f'<{tag} {attr}="{name}" class="x">')


@pytest.mark.parametrize("attr", ["name", "id"])
def test_strict_drops_a_name_that_hides_a_member_of_a_form(attr):
    for name in NAMES["form_names"]:
        assert name not in strip_dangerous_html(f'<input {attr}="{name}">')


@pytest.mark.parametrize("html", [
    '<form name="login" id="login"></form>', '<input name="hidden">', '<div id="body"></div>',
    '<input name="tagName">', '<input name="title">', '<img name="photo" id="photo" src="/a.png">',
])
def test_strict_keeps_every_other_name(html):
    assert strip_dangerous_html(html) == html
