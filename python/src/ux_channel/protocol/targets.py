"""How the target of an op is written, and how the ids in HTML are read."""

from __future__ import annotations

import re
from html import unescape
from typing import Any, Iterator

_START_TAG = re.compile(r"""<[a-zA-Z](?:[^<>"']++|"[^"]*"|'[^']*')*+>""")
_ATTRIBUTE = re.compile(r"""(?<=[\s"'])([^\s"'<>/=]+)=("[^"]*"|'[^']*')""")


def having(attr: str, value: Any) -> str:
    """The selector for an attribute with this value, whatever characters it has."""
    quoted = str(value).translate({92: r"\\", 34: r'\"', 10: r"\a ", 12: r"\c ", 13: r"\d "})
    return f'[{attr}="{quoted}"]'


def attributes_in(html: str) -> Iterator[dict[str, str]]:
    """The quoted attributes of each element, in order."""
    for tag in _START_TAG.finditer(html):
        yield {name: unescape(value[1:-1]) for name, value in _ATTRIBUTE.findall(tag[0])}
