"""ASGI adapters — FastAPI / Starlette host mounting (L3).

Design
    Transport door for HTTP: mount a Channel onto an ASGI app without putting
    framework types into host core.

Architecture
    L3 adapter — stable *contracts* (mount + action path), swappable framework
    helpers. Does not define IR or caps.

Implementation
    ``fastapi.mount_channel`` is the preferred entry; Starlette helpers optional.
    Preferred::

        from ux_channel.asgi import mount_channel
        from ux_channel.asgi.enhance_routes import mount_enhance_routes
"""
from __future__ import annotations

# A literal, so that type checkers and the code map can read it. A name is missing when its
# framework is not installed.
__all__ = [
    "add_route",
    "add_socket",
    "mount_channel",
    "mount_enhance_routes",
    "off_loop",
    "project_result_for_request",
    "trace_authorized",
]

try:
    from ux_channel.asgi.fastapi import mount_channel
except Exception:  # pragma: no cover
    pass

try:
    from ux_channel.asgi.routes import add_route, add_socket
    from ux_channel.asgi.starlette import trace_authorized
    from ux_channel.host.off_loop import off_loop
except Exception:  # pragma: no cover
    pass

try:
    from ux_channel.asgi.enhance_routes import mount_enhance_routes, project_result_for_request
except Exception:  # pragma: no cover
    pass
