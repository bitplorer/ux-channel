"""Calls to a store that may wait, off the event loop: a slow one must not hold the worker."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import os
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterable


def _new_pool() -> None:
    global _pool, _refused_pool, _lanes
    # Of their own: slow handlers fill the loop's default threads. A call past the 32nd waits
    # for a thread; ``max_in_flight``, when it is set, bounds how many can wait.
    _pool = ThreadPoolExecutor(max_workers=32, thread_name_prefix="ux-store")
    # For what the hooks write about a refused call: a flood of them holds up only itself.
    _refused_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ux-refused")
    # Strangers reach the routes, so not the threads of the actions. Open streams check their
    # ticket at every item: a push to many readers must not hold up who connects. Nor must an
    # agent that reads many regions, so painting them has its own too.
    _lanes = {
        name: ThreadPoolExecutor(max_workers=size, thread_name_prefix=f"ux-{name}")
        for name, size in {"connect": 32, "stream": 32, "paint": 8}.items()
    }


_new_pool()
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_new_pool)  # a fork copies the pool, not its threads


def may_wait(store: Any) -> bool:
    """False only for no store and for ours in memory: SQLite waits for a lock, Redis for the network.

    A store in memory says so with ``_in_memory``; what wraps a store names its attribute in ``_wraps``.
    """
    # From the class itself: a subclass is the app's own store.
    while inner := vars(type(store)).get("_wraps"):
        store = getattr(store, inner)
    return store is not None and not vars(type(store)).get("_in_memory")


async def join_through_cancel(work: "asyncio.Future[Any]") -> Any:
    """Wait until ``work`` finishes, after this task was cancelled.

    A further cancel is not passed on to ``work``, so it runs to
    completion. The caller re-raises ``CancelledError``.
    """
    while not work.done():
        try:
            await asyncio.wait({work})
        except asyncio.CancelledError:
            pass  # keep the cancel count for timeout()/TaskGroup; caller re-raises
    return work.result()


async def off_loop(
    stores: Iterable[Any],
    fn: Callable[..., Any],
    *args: Any,
    refused: bool = False,
    lane: str = "",
    to_end: bool = False,
) -> Any:
    """``fn(*args)``, in a thread if one of the ``stores`` it calls may wait.

    When the caller is cancelled, the call still runs to its end before the cancel goes on:
    what it took from a store is known then, and can be given back.

    A route gives its ``lane``: "connect" for a request, "stream" for what is open already,
    "paint" for a region that an agent reads.
    It only asks and has nothing to give back, so its cancel does not wait for the call,
    unless it goes ``to_end``.
    """
    if not any(map(may_wait, stores)):
        return fn(*args)
    ctx = contextvars.copy_context()
    work = asyncio.get_running_loop().run_in_executor(
        _refused_pool if refused else _lanes[lane] if lane else _pool, ctx.run, fn, *args
    )
    if lane and not to_end:  # Starlette repeats the cancel of a stream at every turn of the loop until it ends
        return await work
    try:
        await asyncio.wait({work})  # a cancel of this task does not reach the work
    except asyncio.CancelledError:
        with contextlib.suppress(Exception):
            await join_through_cancel(work)
        raise
    return work.result()


class Later:
    """What is left of an async action: ``fn(value)``, its refresh. Call it in a thread.

    It sees the context of the handler. ``value`` can itself be such a rest, which goes first.
    """

    def __init__(self, fn: Callable[[Any], Any], value: Any) -> None:
        self._context = contextvars.copy_context()
        self._fn, self._value = fn, value

    def __call__(self) -> Any:
        value = self._value() if isinstance(self._value, Later) else self._value
        return self._context.run(self._fn, value)
