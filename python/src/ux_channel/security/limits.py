"""Result size / safety limits."""

from __future__ import annotations

def _serde():
    from ux_channel.protocol import serde as _m
    return _m



from typing import Any, Optional

from ux_channel.protocol.types import Result, map_ops

# Defaults: generous but prevent accidental multi‑MB HTML payloads
DEFAULT_MAX_HTML_BYTES = 512_000
DEFAULT_MAX_OPS = 64
DEFAULT_MAX_RESULT_BYTES = 1_000_000


class LimitExceeded(ValueError):
    pass


def log_text(value: Any, most: int = 128) -> str:
    """A text that a caller wrote, for a log line: short, and without control characters."""
    return ascii(str(value))[1:-1][:most]


def enforce_result_limits(
    result: Result,
    *,
    max_html_bytes: int = DEFAULT_MAX_HTML_BYTES,
    max_ops: int = DEFAULT_MAX_OPS,
    max_result_bytes: int = DEFAULT_MAX_RESULT_BYTES,
) -> Result:
    """
    Validate Result size. Raises LimitExceeded if over budget.
    Does not mutate ops content except refusing oversized HTML.
    An op inside another one counts as one at the top level does.
    """
    count = 0

    def check(op: Any) -> Any:
        nonlocal count
        count += 1
        if count > max_ops:
            raise LimitExceeded(f"too many ops: more than {max_ops}")
        name = op.get("op")
        html = op.get("html")
        if isinstance(html, str):
            n = len(html.encode("utf-8"))
            if n > max_html_bytes:
                raise LimitExceeded(
                    f"{name} html exceeds max_html_bytes ({n} > {max_html_bytes})"
                )
        # bridge props rough size
        props = op.get("props")
        if props is not None:

            try:
                pn = len(_serde().dumps(props, default=str).encode("utf-8"))
            except (TypeError, ValueError):
                pn = 0
            if pn > max_html_bytes:
                raise LimitExceeded(f"{name} props exceed size limit ({pn})")
        return op

    map_ops(result.ops, check)

    raw = result.to_dict()

    encoded = _serde().dumps(raw, default=str).encode("utf-8")
    if len(encoded) > max_result_bytes:
        raise LimitExceeded(
            f"result JSON exceeds max_result_bytes ({len(encoded)} > {max_result_bytes})"
        )
    return result


def clamp_meta(meta: Optional[dict[str, Any]], *, max_keys: int = 32) -> dict[str, Any]:
    if not meta:
        return {}
    if len(meta) <= max_keys:
        return dict(meta)
    # keep stable subset
    keys = sorted(meta.keys())[:max_keys]
    return {k: meta[k] for k in keys}
