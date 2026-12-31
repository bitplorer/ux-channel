"""Channel must not swallow production wire/concurrency failures."""

from __future__ import annotations

import logging

import pytest

from ux_channel import Channel
from ux_channel.host.config import ChannelConfig


SECRET = "gate-factory-configure-32chars!!!"


def test_production_invalid_wire_engine_raises(monkeypatch):
    from ux_channel import wire as wire_mod
    from ux_channel.transport import concurrency as conc

    monkeypatch.setattr(conc, "configure_concurrency", lambda **kwargs: None)
    monkeypatch.setattr(
        wire_mod, "configure_wire", lambda **kwargs: (_ for _ in ()).throw(ValueError("bad engine"))
    )

    cfg = ChannelConfig.production(
        SECRET,
        allow_memory_stores=True,
        wire_engine="stdlib",
        cek="off",
    )
    with pytest.raises(ValueError, match="bad engine"):
        Channel(config=cfg)


def test_development_invalid_wire_engine_logs(monkeypatch, caplog):
    from ux_channel import wire as wire_mod
    from ux_channel.transport import concurrency as conc

    monkeypatch.setattr(conc, "configure_concurrency", lambda **kwargs: None)
    monkeypatch.setattr(
        wire_mod, "configure_wire", lambda **kwargs: (_ for _ in ()).throw(ValueError("bad engine"))
    )

    cfg = ChannelConfig.development(
        SECRET,
        allow_memory_stores=True,
        wire_engine="stdlib",
        cek="off",
    )
    with caplog.at_level(logging.ERROR, logger="ux_channel.host.factory"):
        Channel(config=cfg)
    assert any("concurrency/wire configure failed" in r.message for r in caplog.records)
