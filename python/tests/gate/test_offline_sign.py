"""The browser says that the network is gone: the page shows it with CSS alone.

In a real browser, see test_dialog.py for what it needs. With a lost live connection:
test_lost_push_connection_client.py.
"""

from __future__ import annotations

import pytest

from gate.test_dialog import run_cases

pytestmark = pytest.mark.browser


def test_a_banner_shows_while_the_network_is_gone():
    want = ["hidden", "visible", "hidden", [False, True], []]
    assert run_cases("js_offline_cases.mjs") == {
        "the network goes and comes plain": want,
        "the network goes and comes idiomorph": want,
    }
