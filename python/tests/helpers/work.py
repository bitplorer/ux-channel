"""Count work instead of time: the same on a busy machine."""

from __future__ import annotations

import sys
from typing import Any, Callable


def steps(fn: Callable[[], Any]) -> int:
    """Python bytecodes ``fn`` executes in this thread; runs it twice.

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
