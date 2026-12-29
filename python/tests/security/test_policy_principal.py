"""A policy rule gets who is calling: the principal of an action, the verified ``sub`` for a topic."""

from __future__ import annotations

import asyncio

import pytest

from ux_channel import ActionRegistry
from ux_channel.devtools.ticket_revoke import TicketRevocationList
from ux_channel.host.config import ChannelConfig
from ux_channel.host.context import Principal
from ux_channel.protocol.types import Result
from ux_channel.security.policy import PolicyEngine, get_policy, set_policy
from ux_channel.security.push_security import authorize_push_subscribe, sign_push_ticket
from ux_channel.security.ws_security import authorize_ws_connect, authorize_ws_subscribe

ANN = Principal.of("ann")
SECRET = "policy-principal-secret-32-chars-min"


@pytest.fixture
def rules():
    before, engine = get_policy(), PolicyEngine()
    set_policy(engine)
    yield engine
    set_policy(before)


def config(**settings):
    settings = {"secret": SECRET, **settings}
    return ChannelConfig.development(allow_memory_stores=True, require_cap=False, cek="off", **settings)


@pytest.fixture
def reg():
    registry = ActionRegistry.from_config(config())

    @registry.action("ping")
    def ping():
        return Result.success()

    return registry


def dispatch(reg, how, **options):
    if how == "async":
        return asyncio.run(reg.async_dispatch({"action": "ping"}, **options))
    return reg.dispatch({"action": "ping"}, **options)


@pytest.mark.parametrize("how", ["sync", "async"])
def test_an_action_rule_gets_the_resolved_principal(reg, rules, how):
    seen = []
    rules.allow_action(lambda intent, principal: seen.append(principal) or True)
    reg.auth_resolver = lambda request: ANN
    assert dispatch(reg, how).ok
    assert dispatch(reg, how, principal=Principal.of("bob")).ok
    reg.auth_resolver = None
    assert dispatch(reg, how).ok
    assert [p and p.id for p in seen] == ["ann", "bob", None]


@pytest.mark.parametrize("how", ["sync", "async"])
def test_an_action_rule_decides_by_the_principal(reg, rules, how):
    rules.allow_action(lambda intent, principal: principal is not None and principal.id == "ann")
    assert dispatch(reg, how, principal=ANN).ok
    assert dispatch(reg, how, principal=Principal.of("bob")).error.code == "forbidden"
    assert dispatch(reg, how).error.code == "forbidden"


def allowed(check, cfg, topic, ticket):
    options = {"ticket": ticket, "revocations": TicketRevocationList()}
    if check is authorize_ws_connect:
        return check(cfg, initial_topics=[topic], **options)[0]
    return check(cfg, topic, **options)[0]


@pytest.mark.parametrize("check", [authorize_push_subscribe, authorize_ws_connect, authorize_ws_subscribe])
def test_a_topic_rule_gets_the_sub_of_the_verified_ticket(rules, check):
    seen = []
    rules.allow_topic(lambda topic, sub: seen.append(sub) or topic == f"cart.{sub}")
    cfg = config(push_require_auth=True)
    other = config(secret=SECRET[::-1])
    assert allowed(check, cfg, "cart.ann", sign_push_ticket(cfg, "cart.ann", sub="ann"))
    assert not allowed(check, cfg, "cart.ann", sign_push_ticket(cfg, "cart.ann", sub="bob"))
    # Not verified for this topic: the rule gets nobody.
    assert not allowed(check, cfg, "cart.ann", sign_push_ticket(cfg, "cart.ann"))
    assert not allowed(check, cfg, "cart.ann", sign_push_ticket(cfg, "cart.bob", sub="ann"))
    assert not allowed(check, cfg, "cart.ann", sign_push_ticket(other, "cart.ann", sub="ann"))
    assert seen == ["ann", "bob", None, None, None]


def test_a_topic_rule_does_not_replace_the_ticket(rules):
    rules.allow_topic(lambda topic, sub: True)
    cfg = config(push_require_auth=True)
    ticket = sign_push_ticket(cfg, "cart.bob", sub="ann")
    assert not allowed(authorize_push_subscribe, cfg, "cart.ann", ticket)
