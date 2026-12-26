"""Minimal channel factories used by multiple suites."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

from fastapi import FastAPI

from ux_channel import Channel, ChannelConfig


def dev_config(**overrides: Any) -> ChannelConfig:
    base = dict(
        secret="test-secret-key-32-chars-minimum!!",
        allow_memory_stores=True,
        rate_limit_per_minute=0,
        enforce_same_origin=False,
    )
    base.update(overrides)
    return ChannelConfig.development(**base)


def boot_channel(app: FastAPI | None = None, **cfg_kw: Any) -> tuple[FastAPI, Channel]:
    app = app or FastAPI()
    ch = Channel.boot(app, config=dev_config(**cfg_kw))
    return app, ch


VISITOR = "visitor-1"


@contextmanager
def as_visitor(subject: str = VISITOR) -> Iterator[None]:
    """Session reads and writes as ``subject``, outside a dispatch.

    Inside a dispatch the registry binds the dispatched Cap's own subject.
    """
    from ux_channel.host.context import ClientOps, VerifiedContext, _client_ops, _verified

    ops = _client_ops.get() or ClientOps()
    ops_token = _client_ops.set(ops)
    token = _verified.set((ops, VerifiedContext.from_claims({"action": "test", "subject": subject})))
    try:
        yield
    finally:
        _verified.reset(token)
        _client_ops.reset(ops_token)


@contextmanager
def in_dispatch() -> Iterator[None]:
    """Bind the ``st.client`` queue the registry binds around an action.

    Outside it, ``st.client.set`` drops its op (there is no Result to carry it).
    """
    from ux_channel.host.context import ClientOps, _client_ops

    token = _client_ops.set(ClientOps())
    try:
        yield
    finally:
        _client_ops.reset(token)


def visitor_caller(ch: Channel, subject: str = VISITOR) -> None:
    """Every request to ``ch`` is from ``subject``: Caps minted ``sub=subject`` run."""
    from ux_channel import Principal

    ch.registry.auth_resolver = lambda request: Principal(id=subject)
