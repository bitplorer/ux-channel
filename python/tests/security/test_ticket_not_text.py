"""A ticket with a lone surrogate (JSON allows one) is refused, not a crash."""

from __future__ import annotations

import pytest

from ux_channel import Channel, ChannelConfig
from ux_channel.realtime.webrtc import verify_rtc_ticket
from ux_channel.security.push_security import authorize_push_subscribe
from ux_channel.security.ws_security import authorize_ws_connect
from ux_channel.workplace.ticket import WorkplaceTicketError, verify_workplace_ticket_payload

BAD = "abc\ud800.def.ghi"


@pytest.fixture
def ch():
    return Channel.boot(config=ChannelConfig.production(
        secret="prod-secret-key-at-least-32-chars!!", allow_memory_stores=True,
    ))


@pytest.mark.parametrize("verify", [
    lambda cfg, **kw: verify_rtc_ticket(cfg, BAD, "lobby", **kw),
    lambda cfg, **kw: authorize_push_subscribe(cfg, "cart.1", ticket=BAD, **kw),
    lambda cfg, **kw: authorize_ws_connect(cfg, ticket=BAD, **kw),
], ids=["rtc", "push", "ws"])
def test_a_ticket_that_is_not_text_is_refused(ch, verify):
    assert verify(ch.config, revocations=ch.registry.revocations)[0] is False


def test_a_workplace_ticket_that_is_not_text_is_refused(ch):
    with pytest.raises(WorkplaceTicketError):
        verify_workplace_ticket_payload(ch.config, BAD, revocations=ch.registry.revocations)
