"""Shared fixtures for the uxchannel suite.

Collection order is controlled by ``tool.pytest.ini_options.testpaths``
(ontological packages, core → stress).
"""
from __future__ import annotations

import gc
import sys
from typing import Any, Callable

import pytest

# Ensure helpers importable as tests.helpers.*
_pytest_plugins_disabled: list[str] = []


@pytest.fixture(autouse=True)
def _isolate_push_bus():
    """Drop process push-bus state between tests.

    FastAPI caches each mounted endpoint, so a ``Channel.boot`` app stays
    reachable after the test that created it. Owner tracking would then see
    every past boot as live and ``get_push_bus()`` would raise. Two channels
    booted inside one test are still live together and still raise.
    """
    from ux_channel.transport import push as push_mod

    def _wipe() -> None:
        push_mod._bus = None
        push_mod._owners.clear()
        gc.collect()

    _wipe()
    yield
    _wipe()


@pytest.fixture
def secret() -> str:
    return "test-secret-key-32-chars-minimum!!"


@pytest.fixture
def steps() -> Callable[[Callable[[], Any]], int]:
    return _steps


def _steps(fn: Callable[[], Any]) -> int:
    """Python bytecodes ``fn`` executes in this thread; runs it twice.

    Counts work instead of time: the same on a busy machine.

    A loop inside one C call (``x in a_list``) is a single step, unless it
    compares objects whose ``__eq__`` is written in Python.
    """
    n = 0

    def trace(frame, event, arg):
        nonlocal n
        frame.f_trace_opcodes = True
        frame.f_trace_lines = False
        if event == "opcode":
            n += 1
        return trace

    before = sys.gettrace()
    sys.settrace(trace)
    try:
        fn()
        n = 0  # the first traced run of a function misses some (Python 3.14)
        fn()
    finally:
        sys.settrace(before)
    return n
