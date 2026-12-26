"""
Map Channel actions → agent/MCP tool definitions (JSON Schema-ish).

Modular: does not depend on MCP transport; MCP adapter imports this.
"""

from __future__ import annotations

import functools
import inspect
from dataclasses import dataclass, replace
from typing import Any, Callable, Optional

from ux_channel.host.action_catalog import action_catalog
from ux_channel.host.context import action_signature, server_params
from ux_channel.host.registry import ActionRegistry


@dataclass
class ToolMeta:
    """Optional decorator metadata for agent-facing actions."""

    description: str = ""
    read_only: bool = False
    dangerous: bool = False
    tags: tuple[str, ...] = ()
    # JSON Schema fragment for args (optional override)
    input_schema: Optional[dict[str, Any]] = None


def agent_tool(
    description: str = "",
    *,
    read_only: bool = False,
    dangerous: bool = False,
    tags: tuple[str, ...] = (),
    input_schema: Optional[dict[str, Any]] = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """
    Mark an action as agent/MCP-visible with richer metadata.

    ``dangerous`` sticks: another mark on the function, or on a wrapper around
    it, can add it but not take it away.

    Usage::

        @reg.action(\"Search.query\")
        @agent_tool(\"Search docs\", read_only=True, tags=(\"search\",))
        async def query(q: str):
            ...
    """

    def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
        inner = tool_meta(fn)
        fn.__ux_tool__ = ToolMeta(  # type: ignore[attr-defined]
            description=description or (inspect.getdoc(fn) or fn.__name__),
            read_only=read_only,
            dangerous=dangerous or bool(inner and inner.dangerous),
            tags=tags,
            input_schema=input_schema,
        )
        return fn

    return deco


def tool_meta(fn: Any) -> Optional[ToolMeta]:
    """The ``@agent_tool`` mark of a handler, also inside a decorator or a partial.

    The outermost mark counts, but one ``dangerous`` mark anywhere inside is enough.
    """
    marks: list[ToolMeta] = []
    seen: dict[int, Any] = {}  # a wrong update_wrapper call can make a circle
    todo = [fn]
    while todo:
        fn = todo.pop()
        if fn is None or id(fn) in seen:
            continue
        seen[id(fn)] = fn
        mark = getattr(fn, "__ux_tool__", None)
        if mark is not None:
            marks.append(mark)
        if isinstance(fn, functools.partial):
            todo.append(fn.func)  # what runs; __wrapped__ can name another function
        todo.append(getattr(fn, "__wrapped__", None))
    if not marks:
        return None
    return replace(marks[0], dangerous=any(m.dangerous for m in marks))


def _schema_from_signature(fn: Callable[..., Any]) -> dict[str, Any]:
    props: dict[str, Any] = {}
    required: list[str] = []
    sig = action_signature(fn)
    server = server_params(sig)
    hints = getattr(fn, "__annotations__", {})
    for name, param in sig.parameters.items():
        if name in server:
            continue
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        ann = hints.get(name, param.annotation)
        typ = "string"
        if ann is int or ann == "int":
            typ = "integer"
        elif ann is float or ann == "float":
            typ = "number"
        elif ann is bool or ann == "bool":
            typ = "boolean"
        elif ann is dict or ann == "dict":
            typ = "object"
        elif ann is list or ann == "list":
            typ = "array"
        props[name] = {"type": typ, "description": name}
        if param.default is inspect.Parameter.empty:
            required.append(name)
    schema: dict[str, Any] = {"type": "object", "properties": props}
    if required:
        schema["required"] = required
    return schema


def tools_from_registry(
    registry: ActionRegistry,
    *,
    include: Optional[set[str]] = None,
    only_marked: bool = False,
) -> list[dict[str, Any]]:
    """
    Build MCP-compatible tool list entries.

    Each tool:
      { name, description, inputSchema, annotations: { readOnlyHint, ... } }
    """
    tools: list[dict[str, Any]] = []
    for entry in action_catalog(registry):
        name = entry["name"]
        if include is not None and name not in include:
            continue
        fn = registry.get(name)
        if fn is None:
            continue
        meta = tool_meta(fn)
        if only_marked and meta is None:
            continue
        desc = (meta.description if meta else None) or entry.get("doc") or name
        schema = (meta.input_schema if meta and meta.input_schema else None) or _schema_from_signature(fn)
        tools.append(
            {
                "name": name,
                "description": desc,
                "inputSchema": schema,
                "annotations": {
                    "readOnlyHint": bool(meta.read_only) if meta else False,
                    "destructiveHint": bool(meta.dangerous) if meta else False,
                    "openWorldHint": False,
                    "uid": {
                        "async": entry["async"],
                        "tags": list(meta.tags) if meta else [],
                    },
                },
            }
        )
    return tools
