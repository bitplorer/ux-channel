"""What the client's HTML check refuses, in each way to paint, with and without Idiomorph (#405). In a real browser."""

from __future__ import annotations

import pytest

from gate.test_dialog import run_cases

pytestmark = pytest.mark.browser

OLD = '<p id="old">old</p>'
CLEAN = '<p>new <a>link</a><img src="x"><img src="y"></p>'
NAMES = "p onclick, a href, img onerror"
SOME = ["[ux-channel] blocked unsafe attributes in html", "#box", NAMES]
ALL = ["[ux-channel] blocked unsafe html, nothing painted", "#box"]


@pytest.fixture(scope="module")
def seen() -> dict:
    return run_cases("js_refused_html_cases.mjs")


@pytest.mark.parametrize("morph", ["plain", "idiomorph"])
@pytest.mark.parametrize("way", ["morph", "outer", "inner", "beside"])
def test_refused_html(seen, way, morph):
    old = OLD if way == "beside" else ""  # what a paint that worked leaves of the old content
    failed = [("morph" if way == "morph" else "swap") + ": unsafe html refused"]
    want = {
        "attributes": [old + CLEAN, 0, [SOME], [], "ran"],
        "all of it": [OLD, 0, [[*ALL, "noscript"]], failed, "ran"],
        "the check cannot run": [OLD, 0, [[*ALL, "the check cannot run"]], failed, "ran"],
        "a noscript after the cleaning": [OLD, 0, [[*ALL, NAMES + ", noscript"]], failed, "ran"],
        "a handler after the cleaning": [OLD, 0, [[*ALL, NAMES]], failed, "ran"],
        "nothing refused": [old + "<p>new</p>", 0, [], [], "ran"],
        "empty": [old, 0, [], [], "ran"],
    }
    assert {case: seen[f"{case}: {way} {morph}"] for case in want} == want


@pytest.mark.parametrize("morph", ["plain", "idiomorph"])
def test_an_optimistic_paint_that_is_refused_changes_nothing(seen, morph):
    assert seen[f"an optimistic paint {morph}"] == [OLD, OLD]
