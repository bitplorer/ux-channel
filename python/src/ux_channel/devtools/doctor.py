"""Production go/no-go — same checklist as python/docs/security/SECURITY_AUDIT.md deploy list.

Channel.doctor() historically always returned ok=True. This module is the
contract: CLI ``uxchannel doctor --fail`` and tests assert these rows.

Does not grow root ``__all__``.
"""

from __future__ import annotations

import logging
import threading
import weakref
from typing import Any, Mapping

__all__ = ["production_go_nogo", "merge_go_nogo", "check_start", "CHECKLIST"]

# Mirrors python/docs/security/SECURITY_AUDIT.md → Production deploy checklist.
CHECKLIST = (
    "secret_length",
    "require_cap",
    "require_channel_header",
    "memory_stores",
    "redis_or_opt_in",
    "morph_html_policy",
    "agent_token",
    "push_open",
    "trace_payloads",
    "cek_extra",
    "one_process",
)

# What a Redis URL would share between workers, the worst to miss first.
_SHARED_BY_REDIS = {
    # The one over a state store is as shared as that state.
    "revoked tickets": lambda reg, ch: getattr(reg.revocations.store, "state", reg.revocations.store),
    "state": lambda reg, ch: getattr(ch, "state", None),
    "rate limits": lambda reg, ch: reg.action_limiter,
    "room rate limits": lambda reg, ch: reg.rtc_limiter,
    "pushes": lambda reg, ch: getattr(getattr(reg, "push_bus", None), "backend", None),
    "WebRTC rooms": lambda reg, ch: reg.rtc_store,
    "MCP sessions": lambda reg, ch: reg.mcp_sessions,
    "outbox": lambda reg, ch: getattr(ch, "_intent_outbox", None),
}


def _kept(registry: Any, channel: Any) -> list[str]:
    """What this Channel keeps in each worker: in our memory stores, in an app's subclass of one, or in an add-on."""
    own = [
        name for name, store in _SHARED_BY_REDIS.items()
        if any(c.__name__.startswith("Memory") for c in type(store(registry, channel)).__mro__)
    ]
    return own + [name for name, (_, shared) in registry.kept.items() if not shared]


def _one_process(kept: list[str]) -> str:
    text = f"kept in this process only: {', '.join(kept)}. A restart forgets them and other workers do not see them"
    own = [name for name in kept if name in _SHARED_BY_REDIS]
    if "revoked tickets" in own:
        text += ", so a ticket or subject revoked on one worker still works on the others"
    if own:
        text += ". With more than one worker, set REDIS_URL"
    if "revoked tickets" in own:
        text += "; a shared state= covers state and revoked tickets"
    if add_ons := [name for name in kept if name not in own]:
        text += f". For {', '.join(add_ons)}, see the add-on that keeps it"
    return text


_started: weakref.WeakSet[Any] = weakref.WeakSet()
_starting = threading.Lock()


def _push_rules(config: Any) -> dict[str, Any]:
    """What decides who may subscribe to a topic; without a config everyone may."""
    return {} if config is None else {
        "push_allow_public": config.push_allow_public,
        "push_open": config.push_open,
        "push_public_prefixes": config.push_public_prefixes,
        "push_require_auth": config.push_require_auth,
        "push_token": config.push_token,
        "tenant_topic_prefix": config.tenant_topic_prefix,
    }


def _shared_prefix(registry: Any) -> str:
    """A warning if a Channel that started before in this process has the same Redis and prefix, else ""."""
    from redis.connection import parse_url

    def place(reg: Any) -> tuple[Any, ...]:
        at = parse_url(reg.redis_url)
        host = at.get("host", "localhost")
        host = "localhost" if host in ("127.0.0.1", "::1") else host
        return reg.redis_prefix, host, at.get("port", 6379), at.get("path"), at.get("db", 0)

    # Without the database number: Redis sends pub/sub messages across all of them.
    mine = place(registry)
    others = [reg for reg in _started if reg.redis_url and place(reg)[:-1] == mine[:-1]]
    if not others:
        return ""
    shared = "pushes and live WebRTC signals"
    if mine in map(place, others):
        shared = "state, rooms, pushes and all else they keep there"
    text = (
        f"another Channel in this process uses the same Redis and redis_prefix {registry.redis_prefix!r}: "
        f"they share {shared}, as two workers of one app do. Two apps need two prefixes"
    )
    ours, theirs = _push_rules(registry.config), [_push_rules(reg.config) for reg in others]
    if differ := sorted({name for rules in theirs for name in ours | rules if ours.get(name) != rules.get(name)}):
        text += f". They differ in {', '.join(differ)}: the most open rule decides who can read the shared topics"
    return text


def check_start(registry: Any) -> None:
    """When an app starts, else at its first action: refuse regions that no Channel loaded, log what is not as safe as it looks."""
    config = registry.config
    if getattr(config, "regions", None) and registry.channel is None:
        raise ValueError("regions: only a Channel loads them; use Channel(app) or Channel.from_registry(registry)")
    logger = logging.getLogger("ux_channel.boot")
    if getattr(config, "audit", False) and registry.channel is None:
        logger.warning("audit: nothing is recorded; use Channel(app) or Channel.from_registry(registry)")
    kept = _kept(registry, registry.channel)
    if getattr(config, "environment", None) == "production" and "revoked tickets" in kept:
        logger.warning(_one_process(kept))
    with _starting:
        if registry.redis_url and registry not in _started and (text := _shared_prefix(registry)):
            logger.warning(text)
        _started.add(registry)
    registry.start_checked = True


def production_go_nogo(config: Any, channel: Any = None) -> dict[str, Any]:
    """Return ``{ok, go, no_go, checks, hints}`` for a ChannelConfig.

    With a started ``channel`` the Redis rows look at the stores it has, else at the Redis URL that ``Channel(app)`` would use.
    """
    from ux_channel.host.config import weak_secret
    from ux_channel.host.factory import redis_prefix, resolve_redis_url
    from ux_channel.host.nonce import is_shared

    registry = getattr(channel, "registry", None)
    checks: list[dict[str, Any]] = []
    hints: list[str] = []

    def row(name: str, ok: bool, good: str, bad: str = "", *, fatal: bool = True) -> None:
        checks.append({"name": name, "ok": ok, "detail": good if ok else bad, "fatal": fatal})
        if not ok:
            hints.append(bad)

    if config is None:
        return {
            "ok": False,
            "go": False,
            "no_go": ["no ChannelConfig"],
            "checks": [{"name": "config", "ok": False, "detail": "missing config", "fatal": True}],
            "hints": ["Boot with ChannelConfig.production(secret=…) or .development()"],
            "environment": None,
        }

    env = str(getattr(config, "environment", "") or "")
    secret = str(getattr(config, "secret", "") or "")
    require_cap = bool(getattr(config, "require_cap", True))
    require_header = bool(getattr(config, "require_channel_header", True))
    allow_mem = bool(getattr(config, "allow_memory_stores", False))
    morph = str(getattr(config, "morph_html_policy", "off") or "off")
    mount_mcp = bool(getattr(config, "mount_agent_mcp", False))
    agent_token = getattr(config, "agent_token", None)
    push_open = bool(getattr(config, "push_open", False))
    trace_on = bool(getattr(config, "trace_enabled", False))
    trace_payloads = bool(getattr(config, "trace_capture_payloads", False))
    cek = str(getattr(config, "cek", "off") or "off")

    if env == "production":
        row(
            "secret_length",
            not weak_secret(secret),
            "32 characters or more, not a pattern",
            "production secret can be guessed: set UX_CHANNEL_SECRET to 32 or more random characters",
        )
        row(
            "require_cap",
            require_cap,
            "require_cap is on",
            "require_cap=False is not shippable — keep True; use ch.control",
        )
        row(
            "require_channel_header",
            require_header,
            "require_channel_header is on",
            "require_channel_header=False weakens CSRF (X-Channel)",
        )
        url = resolve_redis_url(config) if registry is None else registry.redis_url
        if registry is None:
            durable = bool(url)
        else:
            durable = is_shared(registry.nonce_store) and is_shared(registry.idempotency_store)
        row(
            "memory_stores",
            (not allow_mem) or durable,
            "used once-Caps and idempotency keys are in shared stores"
            if durable else
            "allow_memory_stores is off",
            "production + allow_memory_stores without shared stores is a no-go "
            "(once/rate/state are process-local). Set REDIS_URL or drop the opt-in.",
        )
        row(
            "redis_or_opt_in",
            durable or allow_mem,
            f"every key starts with {redis_prefix(config)}:, and a second app on this Redis needs another redis_prefix"
            if url else
            "own shared stores"
            if durable else
            "allow_memory_stores=True (single-worker only)",
            "production needs REDIS_URL, own shared stores or an explicit allow_memory_stores=True "
            "(single-worker only)",
        )
        row(
            "morph_html_policy",
            morph != "off",
            f"morph_html_policy={morph}",
            "morph_html_policy=off removes on*, srcdoc, and dangerous URLs "
            "but still carries <script> and other markup. It is not a sanitizer. "
            "Escape user HTML or set morph_html_policy='strict'.",
            fatal=False,
        )
        row(
            "agent_token",
            bool(agent_token) or not mount_mcp,
            "agent/MCP needs agent_token" if mount_mcp else "agent/MCP not mounted",
            "mount_agent_mcp=True requires agent_token (fail closed)",
            fatal=mount_mcp,
        )
        row(
            "push_open",
            not push_open,
            "push_open is off",
            "push_open=True is not allowed in production",
        )
        row(
            "trace_payloads",
            not (trace_on and trace_payloads),
            "the trace records no payloads",
            "trace_capture_payloads=True in production may record PII",
            fatal=False,
        )
        if cek in ("adapt", "require"):
            from ux_channel.cek.config import cek_available

            row(
                "cek_extra",
                cek_available(),
                f"cek={cek}, cek-host and cek-surface are installed",
                f"cek={cek} needs cek-host + cek-surface (>=0.2.0); "
                "pip install -U 'cek-host>=0.2.0' 'cek-surface>=0.2.0' "
                "(required deps; extra [cek] is an empty alias)",
            )
        else:
            row("cek_extra", True, "cek=off (explicit escape)", fatal=False)
        if registry is not None:
            kept = _kept(registry, channel)
            row("one_process", not kept, "every store is shared", _one_process(kept), fatal=False)
        else:
            row(
                "one_process",
                bool(url),
                "workers share every store on the one Redis, except those you pass",
                "without REDIS_URL only the stores you pass are shared between workers",
                fatal=False,
            )
    else:
        row("secret_length", len(secret) >= 8, "long enough for development", "dev secret too short", fatal=False)
        row("require_cap", True, "development — require_cap not gated", fatal=False)
        row("require_channel_header", True, "development CSRF relaxed", fatal=False)
        row("memory_stores", True, "development allows memory stores", fatal=False)
        row("redis_or_opt_in", True, "development", fatal=False)
        row("morph_html_policy", True, f"morph_html_policy={morph}", fatal=False)
        row("agent_token", True, "development", fatal=False)
        row("push_open", True, "development", fatal=False)
        row("trace_payloads", True, "development", fatal=False)
        row("cek_extra", True, f"cek={cek}", fatal=False)
        row("one_process", True, "development", fatal=False)
        hints.append("development defaults: fine for local; use production() for deploy")

    fatal_fail = [c for c in checks if (not c["ok"]) and c.get("fatal", True)]
    ok = not fatal_fail
    return {
        "ok": ok,
        "go": ok,
        "no_go": [c["detail"] for c in fatal_fail],
        "checks": checks,
        "hints": hints,
        "environment": env,
        "checklist": list(CHECKLIST),
    }


def merge_go_nogo(
    report: Mapping[str, Any] | None, config: Any, channel: Any = None
) -> dict[str, Any]:
    """Fold go/no-go into an existing Channel.doctor() dict."""
    body = dict(report or {})
    gn = production_go_nogo(config, channel)
    body["go"] = gn["go"]
    body["no_go"] = gn["no_go"]
    body["checks"] = gn["checks"]
    # Instance doctor used to hardcode ok=True. Production no-go flips it.
    if gn["environment"] == "production":
        body["ok"] = bool(gn["ok"])
    else:
        body["ok"] = bool(body.get("ok", True))
    hints = list(body.get("hints") or [])
    for h in gn["hints"]:
        if h not in hints:
            hints.append(h)
    body["hints"] = hints
    next_steps = list(body.get("next") or [])
    for cmd in (
        "uxchannel doctor --fail",
        "uxchannel upgrade-check . --fail",
        "export UX_CHANNEL_STRICT_DX=1",
    ):
        if cmd not in next_steps:
            next_steps.append(cmd)
    body["next"] = next_steps
    return body
