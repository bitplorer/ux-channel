"""A new channel bus inherits that channel's policy and allowed hosts.

A bus that has its own policy is left alone.
"""

from __future__ import annotations

from ux_channel.host.config import ChannelConfig
from ux_channel.transport.push import PushBus, registry_push_bus

_SECRET = "q77b-secret-32chars-minimum!!!"


class _Registry:
    redis_url = push_bus = None

    def __init__(self, policy: str) -> None:
        self.config = ChannelConfig.development(
            secret=_SECRET,
            morph_html_policy=policy,
            navigate_allowed_hosts=("cdn.test",),
            observe="off",
            allow_memory_stores=True,
        )


def _registry(policy: str) -> _Registry:
    return _Registry(policy)


def test_new_push_bus_inherits_the_channel_policy() -> None:
    bus = registry_push_bus(_registry("strict"))
    assert bus.outbound_policy() == "strict"
    assert bus.navigate_allowed_hosts == ("cdn.test",)


def test_a_bus_with_its_own_policy_keeps_it() -> None:
    registry = _registry("strict")
    mine = registry.push_bus = PushBus()
    mine.morph_html_policy = "off"
    mine.navigate_allowed_hosts = ("keep.test",)
    bus = registry_push_bus(registry)
    assert bus is mine
    assert bus.outbound_policy() == "off"
    assert bus.navigate_allowed_hosts == ("keep.test",)
