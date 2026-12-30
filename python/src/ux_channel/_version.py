"""Library semver (PEP 440). Product line: **ux-channel** 0.1 / CLI ``uxchannel``.

Wire protocol field names (``data-channel-*``, Intent/Result ``v`` protocol version)
are separate from this library version — do not confuse the two.
"""

__version__ = "0.1.2"
__version_info__ = tuple(int(x) for x in __version__.split(".")[:3])

# What a message tells people to run; ``{}`` is the extra. Not on PyPI yet.
INSTALL = (
    'pip install "ux-channel[{}] @ '
    'git+https://github.com/bitplorer/ux-channel.git#subdirectory=python"'
)
