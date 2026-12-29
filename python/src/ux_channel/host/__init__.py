"""Host package — Channel, regions, actions, state (L2 app runtime).

Design
    Application control plane: boot Channel, register regions/actions, mint
    controls, dispatch Intents, apply Result ops. You own markup; Channel owns
    trust, registry, and region bookkeeping.

Architecture
    L2 host core sits on L1 protocol (caps/IR). Adapters (asgi/wire) hang off
    this package. L4 planes (webrtc / media / bridge) attach on first use
    via Channel.__getattr__ — they must not redefine CapService/Channel.
    Map: ``python/src/ux_channel/LAYERS.md``.

Implementation
    ``channel``, ``regions`` / ``region_component``, ``registry``, ``state_api``,
    ``stores`` (Memory / File sqlite / Redis). Note: ``state`` is not re-exported
    here (collides with stores module path) — use ``state_api`` or package root.

    Preferred::

        from ux_channel.host import Channel, Region, RegionBook, ChannelConfig
        from ux_channel.host.state_api import state
        from ux_channel.host.stores import MemoryStateStore, FileStateStore
"""
from __future__ import annotations

from ux_channel.host.channel import Channel
from ux_channel.host.config import ChannelConfig
from ux_channel.host.context import current_verified
from ux_channel.host.factory import create_channel
from ux_channel.host.region_component import Region
from ux_channel.host.regions import RegionBook, RegionContext, RegionDef
from ux_channel.host.registry import ActionRegistry
from ux_channel.host.ssr_state import no_visitor, reading_as

__all__ = [
    "Channel",
    "ChannelConfig",
    "Region",
    "RegionBook",
    "RegionContext",
    "RegionDef",
    "ActionRegistry",
    "create_channel",
    "current_verified",
    "no_visitor",
    "reading_as",
]


def _install_doctor_go_nogo() -> None:
    """Fold SECURITY_AUDIT go/no-go into Channel.doctor() without editing the façade blob."""
    orig = Channel.doctor

    def doctor(self):  # type: ignore[no-untyped-def]
        report = orig(self)
        from ux_channel.devtools.doctor import merge_go_nogo

        return merge_go_nogo(report, getattr(self, "config", None), self)

    Channel.doctor = doctor  # type: ignore[method-assign]


_install_doctor_go_nogo()
