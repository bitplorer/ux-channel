"""Public API surface — no deprecated exports."""

from __future__ import annotations

import ux_channel


FORBIDDEN = {
    "Think",
    "Component",
    "ComponentSet",
    "toast_message",
}


def test_package_has_no_deprecated_exports():
    for name in ("Think", "Component", "ComponentSet"):
        assert name not in ux_channel.__all__, name
        assert not hasattr(ux_channel, name), name


def test_think_module_removed():
    import importlib.util

    assert importlib.util.find_spec("ux_channel.think") is None


def test_stable_core_exports_present():
    for name in (
        "Channel",
        "ActionRegistry",
        "Result",
        "Intent",
        "Region",
        "ChannelConfig",
        "ControlAttrs",
        "http_status_for",
    ):
        assert name in ux_channel.__all__, name
