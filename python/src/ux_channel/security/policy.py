"""
Policy hooks — optional allow/deny for actions and topics (Wave 5).

USAGE
-----
::

    from ux_channel.security.policy import PolicyEngine, get_policy, set_policy

    eng = PolicyEngine()
    eng.allow_action(lambda intent, principal: principal is not None)
    eng.allow_topic(lambda topic, sub: topic.startswith("public.") or sub is not None)
    set_policy(eng)

An action rule gets the ``Principal`` of the call, a topic rule the ``sub`` of the push
ticket that was verified for that topic. Without one, both get ``None``.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, List, Optional, Tuple

_log = logging.getLogger(__name__)

ActionRule = Callable[[Any, Any], bool]
TopicRule = Callable[[str, Any], bool]


class PolicyEngine:
    """Rules that can only refuse. Without a known caller a rule gets ``None``, so one that
    names who may not enter must refuse ``None`` as well::

        eng.allow_topic(lambda topic, sub: sub is not None and sub not in banned)
    """

    def __init__(self) -> None:
        self._action_rules: List[ActionRule] = []
        self._topic_rules: List[TopicRule] = []

    def allow_action(self, rule: ActionRule) -> None:
        self._action_rules.append(rule)

    def allow_topic(self, rule: TopicRule) -> None:
        self._topic_rules.append(rule)

    def check_action(self, intent: Any, principal: Any = None) -> Tuple[bool, str]:
        for rule in self._action_rules:
            try:
                if not rule(intent, principal):
                    return False, "policy denied action"
            except Exception:  # noqa: BLE001
                _log.exception("a policy rule failed; denying")
                return False, "policy error"
        return True, "ok"

    def check_topic(self, topic: str, sub: Any = None) -> Tuple[bool, str]:
        for rule in self._topic_rules:
            try:
                if not rule(topic, sub):
                    return False, "policy denied topic"
            except Exception:  # noqa: BLE001
                _log.exception("a policy rule failed; denying")
                return False, "policy error"
        return True, "ok"


_engine: Optional[PolicyEngine] = None
_lock = threading.Lock()


def get_policy() -> Optional[PolicyEngine]:
    return _engine


def set_policy(engine: Optional[PolicyEngine]) -> None:
    global _engine
    with _lock:
        _engine = engine
