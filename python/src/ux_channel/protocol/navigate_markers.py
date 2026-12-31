"""Handler return markers for full navigation (no renderer dependency)."""

from __future__ import annotations

from ux_channel.protocol.types import no_function


class Navigate:
    """Special return: full navigation."""

    def __init__(self, href: str, *, replace: bool = False):
        self.href = no_function(href, "an address")
        self.replace = replace


class Go(Navigate):
    """Alias for Navigate (shorter DX)."""
