"""
MCP-shaped adapter (Model Context Protocol tool surface).

Does not require the official MCP SDK. Speaks common tool shapes:

  - tools/list  → { tools: [...] }
  - tools/call  → { content, isError, structuredContent, _meta.effects }
  - resources/* → uid:// situation · region · claim · verticals

Also exposes a simple JSON-RPC 2.0 handler for embedding.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Mapping, Optional, Sequence

from ux_channel.agent_runtime.runner import AgentRunner, ToolCall
from ux_channel.agent_runtime.session import AgentSession
from ux_channel.host.off_loop import off_loop
from ux_channel.mcp.effects import effects_from_result
from ux_channel.mcp.annotations import enrich_tools
from ux_channel.mcp.subscribe import publish_effects_invalidation, subscribe_info
from ux_channel.protocol.errors import ActionError
from ux_channel.protocol.types import Result, typed
from ux_channel.transport.push import registry_push_bus

logger = logging.getLogger("ux_channel.mcp")


def tool_call(body: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments for ``call_tool`` in a request; ``ValueError`` if one has the wrong type."""
    name = typed(body, str, "name", "action")
    if not name:
        raise ValueError("name required")
    return {
        "name": name,
        "arguments": typed(body, Mapping, "arguments", "args", default={}),
        "confirmation": typed(body, str, "confirmation"),
        "dry_run": typed(body, bool, "dry_run"),
        "call_id": body.get("id") or body.get("call_id"),
    }


class CallRateExceeded(PermissionError):
    """The calls of this minute are used up; the next minute has new ones."""


def count_call(session: AgentSession) -> None:
    """Count one call in the agent's budget; ``PermissionError`` when that is used up."""
    refused = session.take_call()
    if refused:
        kind = CallRateExceeded if refused == "agent_budget_rate" else PermissionError
        raise kind(f"{refused}: agent budget exceeded")


class _NotInScope(KeyError):
    """A region asked ``ctx.scope[...]`` for a key the agent does not have."""


class _AgentScope(dict):
    def __missing__(self, key: str) -> Any:
        raise _NotInScope(key)


class McpToolAdapter:
    """
    Bind an AgentRunner to MCP tool list/call semantics.

    Optional vertical filter and resource context for claim-bound sessions.
    """

    def __init__(
        self,
        runner: AgentRunner,
        *,
        only_marked: bool = True,
        verticals: Sequence[str] = (),
        resource_regions: Sequence[str] = (),
        rooms: Sequence[str] = (),
        room: str = "",
        scopes: Sequence[str] = (),
        sub: str = "",
        channel: Any = None,
        session_id: str = "",
    ):
        self.runner = runner
        self.only_marked = only_marked
        self.verticals = tuple(verticals or ())
        self.resource_regions = tuple(resource_regions or ())
        self.room = room or ""
        self.rooms = tuple(rooms)  # may be read; room is the session's own
        self.scopes = tuple(scopes or ())
        self.sub = sub or ""
        self.channel = channel
        self.session_id = session_id  # empty: the caller has no session to watch

    def list_tools(self) -> dict[str, Any]:
        tools = self.runner.list_tools(
            only_marked=self.only_marked, verticals=self.verticals
        )
        tools = enrich_tools(tools, verticals=self.verticals)
        return {"tools": tools}

    async def call_tool(
        self,
        name: str,
        arguments: Optional[Mapping[str, Any]] = None,
        *,
        confirmation: Optional[str] = None,
        dry_run: Optional[bool] = None,
        call_id: Optional[str] = None,
    ) -> dict[str, Any]:
        result = await self.runner.call_tool_async(
            ToolCall(
                name=name,
                arguments=dict(arguments or {}),
                confirmation=confirmation,
                dry_run=dry_run,
                call_id=call_id,
            ),
            only_marked=self.only_marked,
            verticals=self.verticals,
        )
        return self._format_result(result)

    def call_tool_sync(
        self, name: str, arguments: Optional[Mapping[str, Any]] = None, **kw
    ) -> dict[str, Any]:
        result = self.runner.call_tool(
            ToolCall(name=name, arguments=dict(arguments or {}), **kw),
            only_marked=self.only_marked,
            verticals=self.verticals,
        )
        return self._format_result(result)

    def list_resources(self) -> dict[str, Any]:
        from ux_channel.mcp.resources import list_resources

        return {
            "resources": list_resources(
                rooms=self.rooms,
                region_uids=self.resource_regions,
                verticals=self.verticals,
                has_claim=bool(self.room or self.scopes),
            )
        }

    async def read_resource_async(self, uri: str) -> dict[str, Any]:
        # Always in a thread: it paints, and the app's code may wait there.
        return await off_loop([self], self.read_resource, uri, lane="paint")

    def read_resource(self, uri: str) -> dict[str, Any]:
        """Counts as a call in the agent's budget; ``PermissionError`` when that is used up."""
        from ux_channel.mcp.resources import read_resource

        count_call(self.runner.session)
        ch = self.channel
        situation_fn = None
        if ch is not None:
            try:
                from ux_channel import agents

                ag = agents(ch)

                def situation_fn(facts):  # type: ignore[misc]
                    return ag.situation(facts=facts)

            except Exception:
                situation_fn = None

        answer = read_resource(
            uri,
            rooms=self.rooms,
            room=self.room,
            scopes=self.scopes,
            sub=self.sub,
            verticals=self.verticals,
            region_uids=self.resource_regions,
            situation_fn=situation_fn,
            region_html_fn=self._region_html,
        )
        return self._without_caps(answer)

    def _without_caps(self, answer: Any) -> Any:
        """``answer`` as plain JSON without Caps: with one the agent could run an
        action past its own policy and confirmation."""
        text = json.dumps(answer, default=str)
        return json.loads(self.runner.registry._caps.remove_caps(text))

    def _region_html(self, uid: str) -> str:
        """Paint ``uid`` for the agent, with the scope a tool call of it has."""
        from ux_channel.host.regions import _principal_scope
        from ux_channel.host.ssr_state import no_visitor, reading_as

        principal = self.runner.session.principal
        book = getattr(self.channel, "regions", None)
        if book is None or uid not in book:
            raise ValueError(f"unknown region: {uid}")
        ctx = book.context(principal=principal)
        ctx.scope = _AgentScope(_principal_scope(principal))
        try:
            with no_visitor(), reading_as(principal.id):
                return book.get(uid).html(ctx)
        except _NotInScope as exc:
            raise PermissionError(
                f"region {uid} needs {exc.args[0]!r}, which this agent does not have"
            ) from exc
        except ActionError as exc:
            refused = exc.code in ("unauthorized", "forbidden")
            why = self._without_caps(exc.message)
            raise (PermissionError if refused else ValueError)(why) from exc
        except Exception as exc:  # its text can hold data; the routes show a ValueError's
            logger.exception("region_render_failed uid=%s", uid)
            raise RuntimeError(f"region {uid} could not be painted") from exc

    def _format_result(self, result: Result) -> dict[str, Any]:
        result = Result.from_dict(self._without_caps(result.to_dict()))
        summary = "ok" if result.ok else f"error: {result.error.code if result.error else 'unknown'}"
        if result.error:
            summary = f"{result.error.code}: {result.error.message}"
        elif result.meta.get("dry_run"):
            summary = f"dry_run would_call={result.meta.get('would_call')}"
        else:
            ops = ",".join(o.get("op", "?") for o in result.ops[:8])
            summary = f"ok ops=[{ops}]"

        effects = effects_from_result(result)
        # confirmation_required is a protocol branch, not transport failure
        is_error = not result.ok and not (
            result.error and result.error.code == "confirmation_required"
        )

        body: dict[str, Any] = {
            "content": [{"type": "text", "text": summary}],
            "isError": is_error,
            "structuredContent": result.to_dict(),
            "_meta": {
                "v": "1",
                "session_id": self.runner.session.session_id,
                "agent_id": self.runner.session.agent_id,
                "effects": effects,
                "verticals": list(self.verticals),
                "room": self.room or None,
            },
        }
        # P8: notify resource subscribers. The tool has run, so a failure here is not its error.
        try:
            if effects.get("regions") or self.room:
                publish_effects_invalidation(
                    registry_push_bus(self.runner.registry),
                    room=self.room,
                    session_id=self.runner.session.session_id,
                    effects=effects,
                )
        except Exception:
            logger.exception("resource subscribers were not told what the tool changed")
        return body

    async def handle_jsonrpc(self, message: Mapping[str, Any]) -> dict[str, Any]:
        """Minimal JSON-RPC 2.0 for tools + resources + initialize."""
        mid = message.get("id")
        method = message.get("method")
        params = message.get("params")
        if params is None:
            params = {}

        def ok(result: Any) -> dict[str, Any]:
            return {"jsonrpc": "2.0", "id": mid, "result": result}

        def err(code: int, msg: str) -> dict[str, Any]:
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "error": {"code": code, "message": msg},
            }

        if not isinstance(params, Mapping):
            return err(-32602, "params must be an object")
        if method in ("tools/list", "list_tools"):
            return ok(self.list_tools())
        if method in ("tools/call", "call_tool"):
            try:
                call = tool_call(params)
            except ValueError as exc:
                return err(-32602, str(exc))
            return ok(await self.call_tool(**call))
        if method in ("resources/list", "list_resources"):
            return ok(self.list_resources())
        if method in ("resources/read", "read_resource"):
            uri = params.get("uri") or params.get("url")
            if not uri:
                return err(-32602, "uri required")
            try:
                return ok(await self.read_resource_async(str(uri)))
            except PermissionError as exc:
                return err(-32001, str(exc))
            except ValueError as exc:
                return err(-32602, str(exc))
        if method in ("resources/subscribe", "subscribe_resources"):
            uris = params.get("uris", params.get("uri"))
            if uris is None:
                uris = []
            elif isinstance(uris, str):
                uris = [uris]
            if not isinstance(uris, list) or not all(isinstance(uri, str) for uri in uris):
                return err(-32602, "uris must be a list of strings")
            return ok(
                subscribe_info(
                    rooms=self.rooms,
                    session_id=self.session_id,
                    uris=uris,
                )
            )
        if method in ("initialize", "ping"):
            from ux_channel.mcp.verticals import list_verticals

            return ok(
                {
                    "protocolVersion": "2024-11-05",
                    "serverInfo": {
                        "name": "ux-channel",
                        "version": __import__(
                            "ux_channel._version", fromlist=["__version__"]
                        ).__version__,
                    },
                    "capabilities": {
                        "tools": {},
                        "resources": {},
                        "ux_channel": {
                            "effects": "1",
                            "verticals": [p.id for p in list_verticals()],
                            "sessions": True,
                            "confirmation": "token-v1",
                            "subscribe": "sse-v1",
                        },
                    },
                }
            )
        return err(-32601, f"method not found: {method}")
