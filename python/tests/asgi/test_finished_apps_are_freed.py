"""The autouse fixture in conftest.py lets go of the apps of finished tests.

It once did not: past apps piled up, every garbage collection walked all of
them, and the end of the suite ran several times slower than its start.
"""

from __future__ import annotations

import gc
import weakref

import pytest
from fastapi import FastAPI

from ux_channel import Channel, ChannelConfig

_past: list[weakref.ref] = []


@pytest.mark.parametrize("nth", [1, 2])  # the second run looks for the app of the first
def test_the_app_of_a_finished_test_is_freed(nth):
    gc.collect()
    assert [app for app in _past if app() is not None] == []
    app = FastAPI()
    Channel.boot(app, config=ChannelConfig.development("dev-secret-key-32chars-minimum!!!!"))
    _past.append(weakref.ref(app))