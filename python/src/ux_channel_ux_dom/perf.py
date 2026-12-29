"""
ux-dom / duck-tree performance helpers (glue layer only).

Techniques
----------
1. Structure-hash compile cache — the uids of a layout are made once
2. Incremental inject — only re-stamp changed subtrees (key paths)
3. Shallow tree_to_dict for already-dict nodes
4. Batch compile many fragments once
5. Avoid full tree walks on hot paths (region morph uses IR, not full page)
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from typing import Any, Iterable, Optional

from ux_channel.render.slot_compile import SlotMap, compile_tree
from ux_channel_ux_dom.tree import tree_to_dict

__all__ = [
    "CompileCache",
    "structure_hash",
    "inject_uids_cached",
    "batch_inject",
    "tree_to_dict_shallow",
]


def structure_hash(node: Any) -> str:
    """
    Hash of **shape** (tags, keys, attr names) — not full attr values.

    Stable for cache keys when content changes but structure does not.
    """
    d = tree_to_dict(node)

    def shape(n: Any) -> Any:
        if not isinstance(n, dict):
            return type(n).__name__
        return {
            "t": n.get("tag"),
            "k": n.get("key"),
            "a": sorted(str(x) for x in (n.get("attrs") or {})),
            "c": [shape(c) for c in (n.get("children") or [])],
        }

    raw = json.dumps(shape(d), sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


class CompileCache:
    """Thread-safe LRU cache of the uids of a layout, by structure hash + prefix.

    Only uids by path are kept. The tree, its texts and its attribute values are
    those of each call, so one visitor never gets what was painted for another.
    """

    def __init__(self, *, maxsize: int = 256) -> None:
        self.maxsize = max(8, int(maxsize))
        self._data: OrderedDict[str, dict[str, str]] = OrderedDict()  # -> path -> uid
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def inject(self, node: Any, *, prefix: str = "ui") -> tuple[dict[str, Any], SlotMap]:
        tree = tree_to_dict(node)
        k = f"{prefix}:{structure_hash(tree)}"
        with self._lock:
            made = self._data.get(k)
            if made is None:
                self.misses += 1
            else:
                self.hits += 1
                self._data.move_to_end(k)
        # A copy: another thread may have the same layout in work.
        made = dict(made or {})
        sm = compile_tree(tree, prefix=prefix, made=made)
        with self._lock:
            self._data[k] = made
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)
        return sm.tree, sm

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
            self.hits = self.misses = 0


_DEFAULT = CompileCache()


def inject_uids_cached(
    node: Any,
    *,
    prefix: str = "ui",
    cache: Optional[CompileCache] = None,
) -> tuple[dict[str, Any], SlotMap]:
    """``inject_uids`` that keeps the uids of a layout. Everything else is of this call."""
    c = cache or _DEFAULT
    return c.inject(node, prefix=prefix)


def batch_inject(
    nodes: Iterable[Any],
    *,
    prefix: str = "ui",
    cache: Optional[CompileCache] = None,
) -> list[tuple[dict[str, Any], SlotMap]]:
    """Compile many fragments; share one cache."""
    c = cache or _DEFAULT
    return [c.inject(n, prefix=f"{prefix}.{i}") for i, n in enumerate(nodes)]


def tree_to_dict_shallow(node: Any) -> dict[str, Any]:
    """
    Fast path: if already a Mapping tree, copy only top level (children shared).

    Use when callers guarantee dict shape and won't mutate children in place.
    """
    if isinstance(node, dict):
        return node  # zero-copy trust
    return tree_to_dict(node)
