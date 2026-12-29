"""Shared fixtures for the uxchannel suite.

Collection order is controlled by ``tool.pytest.ini_options.testpaths``
(ontological packages, core → stress).
"""
from __future__ import annotations

import sys
from typing import Any, Callable

import pytest

# Ensure helpers importable as tests.helpers.*
_pytest_plugins_disabled: list[str] = []


@pytest.fixture(autouse=True)
def _drop_past_apps():
    """Empty FastAPI's caches of mounted endpoints between tests.

    They keep every past app in memory, and each garbage collection took longer
    than the one before, up to a second per test.
    """
    from fastapi.dependencies import models as fastapi_models

    def _wipe() -> None:
        for cached in vars(fastapi_models).values():
            if hasattr(cached, "cache_clear"):
                cached.cache_clear()

    _wipe()
    yield
    _wipe()


@pytest.fixture(autouse=True)
def _own_security_events():
    """Give each test a security event bus of its own.

    The bus is one ring of 500 events for the whole process. Once other tests have
    filled it, a new event pushes an old one out, and counting them goes wrong.
    """
    from ux_channel.security.security_events import SecurityEventBus, get_security_bus, set_security_bus

    before = get_security_bus()
    set_security_bus(SecurityEventBus())
    yield
    set_security_bus(before)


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
