"""Pydantic-validated actions (optional; requires pydantic v2)."""

from __future__ import annotations

import inspect
from typing import Any, Callable, Type

from ux_channel.protocol.errors import ActionError
from ux_channel.host.context import action_signature, server_params
from ux_channel.host.registry import ActionRegistry


def pydantic_action(
    registry: ActionRegistry,
    name: str,
    model: Type[Any],
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """
    Register an action that validates Intent args/form into a Pydantic model.

    Usage::

        class PlaceIn(BaseModel):
            item_id: str
            qty: int = 1

        @pydantic_action(reg, \"Orders.place\", PlaceIn)
        async def place(data: PlaceIn, ctx: ActionContext):
            ...
    """

    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        sig = action_signature(fn)
        server = server_params(sig)

        def prepare(kwargs: dict[str, Any]) -> dict[str, Any]:
            # The model sees client data only.
            given = {k: kwargs.pop(k) for k in ("principal", *server) if k in kwargs}
            try:
                data = model.model_validate(kwargs)
            except Exception as exc:
                # pydantic ValidationError
                fields: dict[str, list[str]] = {}
                err = getattr(exc, "errors", None)
                if callable(err):
                    for e in err():
                        loc = ".".join(str(x) for x in e.get("loc", ()))
                        fields.setdefault(loc or "_", []).append(e.get("msg", "invalid"))
                raise ActionError("validation", "Invalid input", fields=fields or None) from exc
            # call original with data= and optional ctx=
            call: dict[str, Any] = {}
            if "data" in sig.parameters:
                call["data"] = data
            else:
                # expand fields
                call.update(data.model_dump())
            for k in server:
                call.pop(k, None)
                if k in given:
                    call[k] = given[k]
            return call

        async def wrapper(**call: Any) -> Any:
            if inspect.iscoroutinefunction(fn):
                return await fn(**call)
            return fn(**call)

        # The registry calls it before it spends a once-Cap.
        wrapper._prepare_args = prepare  # type: ignore[attr-defined]
        # preserve name for registry
        wrapper.__name__ = fn.__name__
        wrapper.__annotations__ = {"return": Any}
        # The registry fills what is the server's; the rest goes to the model.
        wrapper.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
            [sig.parameters[k].replace(kind=inspect.Parameter.KEYWORD_ONLY) for k in server]
            + [inspect.Parameter("kwargs", inspect.Parameter.VAR_KEYWORD)]
        )
        # Keeps an @agent_tool mark readable.
        wrapper.__wrapped__ = fn  # type: ignore[attr-defined]
        registry.register(name, wrapper)
        return fn

    return decorator
