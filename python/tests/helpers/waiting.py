"""Wait for something that another thread does."""

from __future__ import annotations

import time

# Only a failure takes this long. On a busy machine the first request and the
# first push of a process take seconds.
LIMIT_S = 30


def wait_until(arrived, what: str) -> None:
    """Return as soon as ``arrived()`` is true; fail with *what* after ``LIMIT_S``."""
    end = time.monotonic() + LIMIT_S
    while not arrived():
        assert time.monotonic() < end, f"{what} within {LIMIT_S} s"
        time.sleep(0.01)
