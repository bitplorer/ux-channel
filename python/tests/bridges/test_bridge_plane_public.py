"""What a package with bridges, such as ux-bridges, takes from ux-channel (#400)."""

from types import SimpleNamespace

import ux_channel.bridge


def test_a_package_needs_no_channel():
    assert "BridgePlane" in ux_channel.bridge.__all__
    plane = ux_channel.bridge.BridgePlane()
    plane.register("outside/list", events=("change",))

    host = plane.mount_spec("tasks", package="outside/list", props={"n": 1}).attrs
    control = plane.event_attrs("tasks", "change", {"data-channel-action": "reorder"}, package="outside/list")

    bridge = ux_channel.bridge.attach_bridge(SimpleNamespace())  # it knows the package that the other one registered
    assert host == bridge.mount_spec("tasks", package="outside/list", props={"n": 1}).attrs
    assert control == bridge.event_attrs("tasks", "change", {"data-channel-action": "reorder"}, package="outside/list")
