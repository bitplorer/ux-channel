"""widgets.js shows a value of the app as text; only ``{"html": ...}`` is markup, and no prop runs code.

In a real browser, see test_dialog.py for what it needs.
"""

from __future__ import annotations

import pytest

from gate.test_dialog import run_cases

pytestmark = pytest.mark.browser

MARKUP = '<img class=added src=x onerror="window.ran = 1">A & B'
# What the page shows, the elements that came from a value, and if a handler ran.
TEXT, BOLD = [[MARKUP], 0, 0], [["bold"], 1, 0]
QUILL = [['read by Quill: <img class="added" src="x">A &amp; B'], 0, 0]
NO_HANDLER = [["A & B"], 1, 0]
PARTS = [["b"], 0, "https://app.test/"]
LAYERS = [
    {"ks": {"o": {"k": 1}, "r": {"k": 1}, "p": {"s": True, "x": {"k": 5}, "y": {"k": 6}}}},
    {"i": {"x": [0.8], "y": [1]}},
]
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
    "sortable handler": NO_HANDLER,
    "swiper handler": NO_HANDLER,
    "leaflet handler": [["A & B", "A & B"], 2, 0],
    "sortable parts": PARTS,
    "swiper parts": PARTS,
    "leaflet parts": PARTS,
    "mermaid": [["level strict"], 0, 0],
    "mermaid update": [["level strict"], 0, 0],
    "lottie data": [[0, ""], [{"fName": "a"}], LAYERS, []],
    "lottie file": [
        [0, "https://app.test/files/a.json"], [{"fName": "a"}], LAYERS,
        [{"id": "i", "u": "", "p": "https://app.test/files/images/b.png", "e": 1}],
    ],
}


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_widgets_cases.mjs")


@pytest.mark.parametrize("morph", ["plain", "idiomorph"])
@pytest.mark.parametrize("case", WANT)
def test_widget(seen, case, morph):
    assert seen[f"{case} {morph}"] == WANT[case]
