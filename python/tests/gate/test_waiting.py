"""The shared wait of the stream tests fails loudly."""

from __future__ import annotations

import pytest

from helpers import waiting


def test_a_wait_that_ends_names_what_did_not_arrive(monkeypatch) -> None:
    monkeypatch.setattr(waiting, "LIMIT_S", 0)
    with pytest.raises(AssertionError, match="no push arrived within 0 s"):
        waiting.wait_until(lambda: False, "no push arrived")
