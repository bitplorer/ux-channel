"""widgets.js shows a value of the app as text; only ``{"html": ...}`` is markup.

In a real browser, see test_dialog.py for what it needs.
"""

from __future__ import annotations

import pytest

from gate.test_dialog import run_cases

pytestmark = pytest.mark.browser

MARKUP = '<img class=added src=x onerror="window.ran = 1">A & B'
# What the page shows, the elements that came from a value, and if a handler ran.
TEXT, BOLD = [[MARKUP], 0, 0], [["bold"], 1, 0]
QUILL = [[f"read by Quill: {MARKUP}"], 0, 0]
WANT = {
    "sortable label": TEXT,
    "sortable label object": [["[object Object]"], 0, 0],
    "sortable id": TEXT,
    "sortable update": TEXT,
    "sortable html": BOLD,
    "swiper text": TEXT,
    "swiper update": TEXT,
    "swiper html": BOLD,
    "leaflet text": [[MARKUP, MARKUP], 0, 0],
    "leaflet html": [["bold", "bold"], 2, 0],
    "quill html": QUILL,
    "quill update": QUILL,
}


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_widgets_cases.mjs")


@pytest.mark.parametrize("morph", ["plain", "idiomorph"])
@pytest.mark.parametrize("case", WANT)
def test_widget(seen, case, morph):
    assert seen[f"{case} {morph}"] == WANT[case]
