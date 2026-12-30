"""Which files an action takes, and how many uploads run at once. ``asgi/upload.py`` reads the bytes."""

from __future__ import annotations

import contextlib
import re
import threading
from collections import Counter
from dataclasses import KW_ONLY, dataclass
from typing import Any, Iterable, Mapping, Optional

from ux_channel.protocol.errors import ActionError
from ux_channel.protocol.types import Result

# Control characters, half surrogate pairs, and what turns the direction of a text around: a name
# with one of those can look as if it had another ending.
_NOT_IN_A_NAME = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff]")


def is_file(value: Any) -> bool:
    """An ``UploadFile`` of Starlette, which the host layer does not import."""
    return hasattr(value, "filename")


def files_in(fields: Optional[Mapping[str, Any]]) -> list[Any]:
    """The files of a form. A name that occurs more than once has a list."""
    values = (fields or {}).values()
    return [v for value in values for v in (value if isinstance(value, list) else [value]) if is_file(v)]


def close_files(files: Iterable[Any]) -> None:
    """Close the files, which deletes them."""
    for file in files:
        with contextlib.suppress(OSError):  # on a full disk: what is left to write is not needed
            file.file.close()


def shown_name(name: Optional[str]) -> str:
    """The name of a visitor's file, to show it: no folder, one line, at most 255 characters."""
    last = re.split(r"[\\/]", _NOT_IN_A_NAME.sub("", name or ""))[-1].strip()[-255:]
    return last if last.strip(".") else "file"


@dataclass(frozen=True)
class Uploads:
    """The files that an action takes: ``@ch.on("Doc.add", uploads=Uploads("files", max_bytes=20_000_000))``.

    The parameter ``field`` of the handler always gets a list of Starlette's ``UploadFile``, empty
    without a file. ``max_bytes`` is for each file. ``types`` are the endings of the names, such as
    ``(".pdf", ".png")``; without them, any. An ending is what the visitor says, not what is in the file.
    """

    field: str
    _: KW_ONLY
    max_bytes: int
    max_files: int = 1
    types: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.field, str) or not self.field.isidentifier() or self.field.startswith("_"):
            raise ValueError(f"Uploads: {self.field!r} cannot be the name of the handler's parameter")
        for name in ("max_bytes", "max_files"):
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(f"Uploads: {name} must be a whole number of at least 1")
        if isinstance(self.types, str) or not all(re.fullmatch(r"\.[^\s\\/]+", t) for t in self.types):
            raise ValueError('Uploads: types is a tuple of endings, such as (".pdf", ".png")')
        object.__setattr__(self, "types", tuple(t.lower() for t in self.types))

    def check(self, files: Iterable[tuple[Optional[str], int]]) -> list[str]:
        """The names to show for files of these names and sizes; ``ActionError`` if one is refused."""
        files = [(shown_name(name), size) for name, size in files]
        wrong = [f"at most {self.max_files} file{'s' * (self.max_files > 1)}"] if len(files) > self.max_files else []
        for name, size in files[: self.max_files]:
            if size > self.max_bytes:
                wrong.append(f"{name}: larger than {self.max_bytes / 1e6:g} MB")
            if self.types and not name.lower().endswith(self.types):
                wrong.append(f"{name}: only {', '.join(self.types)}")
        if wrong:
            raise ActionError("validation", "Invalid input", fields={self.field: wrong})
        return [name for name, _ in files]


class UploadPlaces:
    """The uploads that run now, in this process. One has its place until its files are closed."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: Counter[str] = Counter()

    def take(self, visitor: str, *, most: int, per_visitor: int) -> Optional[Result]:
        """None: the upload has a place, to be given back with ``leave``. Else its answer."""
        with self._lock:
            if self._running[visitor] >= per_visitor:
                text = "Another upload of yours is still running. Wait until it ends."
                return Result.failure("rate_limited", text, retryable=True)
            if self._running.total() >= most:
                text = "Too many uploads are running. Try again in a moment."
                return Result.failure("unavailable", text, retryable=True)
            self._running[visitor] += 1
        return None

    def leave(self, visitor: str) -> None:
        with self._lock:
            self._running[visitor] -= 1
            self._running += Counter()  # drops the visitors without one
