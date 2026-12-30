"""How the target of an op is written, and how the ids in HTML are read."""

from __future__ import annotations

from html.parser import HTMLParser
from typing import Any, Iterator


def having(attr: str, value: Any) -> str:
    """The selector for an attribute with this value, whatever characters it has."""
    quoted = str(value).translate({92: r"\\", 34: r'\"', 10: r"\a ", 12: r"\c ", 13: r"\d "})
    return f'[{attr}="{quoted}"]'


class _StartTags(HTMLParser):
    def reset(self) -> None:
        super().reset()
        self.seen: list[dict[str, str | None]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.seen.append(dict(reversed(attrs)))  # of two with the same name the first counts


def attributes_in(html: str) -> Iterator[dict[str, str | None]]:
    """The attributes of each element, in order. Reads only as far as the caller goes on."""
    parser, start, size = _StartTags(), 0, 4096
    while start < len(html):
        parser.feed(html[start:start + size])
        yield from parser.seen
        parser.seen.clear()
        start, size = start + size, size * 2  # a tag may be long: a part that did not end is read again
    parser.close()
    yield from parser.seen
