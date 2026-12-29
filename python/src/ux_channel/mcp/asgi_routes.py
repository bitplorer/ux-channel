"""
HTTP routes for agent/MCP tool access (modular mount).

Mounted at ``{path}/mcp`` when ``mount_agent_mcp=True``.

Security:
  * Bootstrap: ``Authorization: Bearer <agent_token>``
  * Session:   ``Authorization: Bearer <mcp_session_ticket>``
"""

from __future__ import annotations

import hmac
import math
import secrets
from dataclasses import replace
from typing import Any, Mapping, Optional, Sequence

from itsdangerous import URLSafeTimedSerializer

from ux_channel.agent_runtime.tool_audit import LoggingAuditSink, MemoryAuditSink, MultiAuditSink
from ux_channel.agent_runtime.policy import AgentPolicy
from ux_channel.agent_runtime.runner import AgentRunner
from ux_channel.agent_runtime.session import AgentSession, CallBudget
from ux_channel.devtools.ticket_revoke import MCP_TICKET_SALT, signed_ticket, ticket_revoked
from ux_channel.host.context import Principal
from ux_channel.mcp.adapter import McpToolAdapter
from ux_channel.mcp.sessions import McpSession
from ux_channel.host.registry import ActionRegistry


def build_agent_session(
    *,
    agent_id: str,
    policy: AgentPolicy,
    session_id: Optional[str] = None,
) -> AgentSession:
    """Construct an AgentSession (optional fixed session_id for claim-bound MCP)."""
    s = AgentSession(agent_id=agent_id, policy=policy)
    if session_id:
        s.session_id = session_id
    return s


def create_mcp_adapter(
    registry: ActionRegistry,
    *,
    policy: AgentPolicy,
    principal: Principal,
    budget: CallBudget,
    audit: Any = None,
    confirmation_secret: Optional[str] = None,
    only_marked: bool = True,
    verticals: Sequence[str] = (),
    resource_regions: Sequence[str] = (),
    rooms: Sequence[str] = (),
    room: str = "",
    channel: Any = None,
    session_id: Optional[str] = None,
) -> McpToolAdapter:
    """
    Wire AgentRunner + McpToolAdapter for one HTTP request / session.

    ``principal`` is who the agent acts as; it must come from server config.
    ``budget`` counts its calls across requests.
    ``rooms`` are the rooms it may read, ``room`` the one its session is in.
    Confirmation secret falls back to channel/registry secret for signed tokens.
    """
    session = AgentSession(
        agent_id=principal.id, policy=policy, principal=principal, budget=budget
    )
    if session_id:
        session.session_id = session_id
    secret = confirmation_secret
    if not secret and getattr(registry, "config", None) is not None:
        secret = getattr(registry.config, "agent_confirmation_secret", None) or getattr(
            registry.config, "secret", None
        )
    runner = AgentRunner(
        registry,
        session,
        audit=audit or MultiAuditSink(LoggingAuditSink(), MemoryAuditSink()),
        confirmation_secret=secret,
    )
    return McpToolAdapter(
        runner,
        only_marked=only_marked,
        verticals=verticals,
        resource_regions=resource_regions,
        rooms=rooms,
        room=room,
        scopes=principal.scopes,
        sub=principal.id,
        channel=channel,
        session_id=session_id or "",
    )


def _names(body: Mapping[str, Any], key: str) -> Optional[tuple[str, ...]]:
    """A list of names, or one comma-separated string; None when left out."""
    value = body.get(key)
    if isinstance(value, str):
        value = [s.strip() for s in value.split(",") if s.strip()]
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{key} must be a list of names")
    return tuple(value)


def open_session(body: Any, *, config: Any, sessions: Any, revocations: Any) -> McpSession:
    """Mint a session for the holder of ``config.agent_token``.

    The body may ask for less than the config grants. Asking for more raises
    PermissionError; a value that cannot be read raises ValueError. Left out:
    all configured scopes and verticals, no room, ``mcp_session_ttl_s``.
    """
    if not isinstance(body, dict):
        raise ValueError("body must be a JSON object")
    unknown = set(body) - {"sub", "scopes", "room", "verticals", "ttl_s"}
    if unknown:  # a misspelled "scopes" would get every scope
        raise ValueError(f"unknown field: {', '.join(sorted(unknown))}")
    me = config.agent_principal
    if body.get("sub") not in (None, me.id):
        raise PermissionError("sub is not the identity of this token")
    scopes = _names(body, "scopes")
    # By name: "*" does not cover "admin" here, because a scope also counts as a role.
    if scopes is None:
        scopes = me.scopes
    elif not set(scopes) <= set(me.scopes):
        raise PermissionError("scopes exceed the ones of this token")
    room = body.get("room") or ""
    if room and room not in config.agent_rooms:
        raise PermissionError("room is not open to this token")
    # An empty tuple means "no pack filter", so it is never what a request gets
    # when the config has packs.
    verticals = _names(body, "verticals") or config.mcp_verticals
    if config.mcp_verticals and not set(verticals) <= set(config.mcp_verticals):
        raise PermissionError("verticals exceed the ones of this token")
    # A session must not outlive the revoke of its ticket.
    longest = min(config.mcp_session_ttl_s, revocations.min_ttl_s)
    ttl = body.get("ttl_s", longest)
    if type(ttl) not in (int, float) or not 0 < ttl < math.inf:
        raise ValueError("ttl_s must be a positive number of seconds")
    signer = URLSafeTimedSerializer(str(config.secret), salt=MCP_TICKET_SALT)
    try:
        return sessions.create(
            ticket=signer.dumps({"sub": me.id, "jti": secrets.token_urlsafe(16)}),
            agent_id=me.id,
            sub=me.id,
            room=room,
            scopes=scopes,
            verticals=verticals,
            ttl_s=min(ttl, longest),
        )
    except (PermissionError, ValueError) as exc:  # the store's own: the route shows the text of these
        raise RuntimeError("the MCP session could not be stored") from exc


def _narrow(sess: McpSession, config: Any) -> Optional[McpSession]:
    """``sess`` within what the config grants now, which may be less than at mint."""
    packs = config.mcp_verticals
    verticals = tuple(v for v in sess.verticals or packs if not packs or v in packs)
    if sess.sub != config.agent_principal.id or (packs and not verticals):
        return None
    return replace(
        sess,
        scopes=sess.scopes & set(config.agent_principal.scopes),
        room=sess.room if sess.room in config.agent_rooms else "",
        verticals=verticals,
    )


def _same(given: str, token: str) -> bool:
    return hmac.compare_digest(given.encode("utf-8"), token.encode("utf-8"))


def resolve_mcp_auth(
    request: Any,
    *,
    config: Any,
    sessions: Any,
    revocations: Any = None,
) -> tuple[bool, Optional[McpSession], str]:
    """
    Returns (ok, session_or_none, mode). ``sessions`` is the Channel's own
    store (``ch.registry.mcp_sessions``). A session whose ticket is on the
    Channel's ``revocations`` (``ch.registry.revocations``) is refused.

    The returned session is cut down to what ``config`` grants now. Without
    ``agent_token`` and ``agent_principal`` nobody gets in.

    mode: "token" | "session" | "none"
    """
    if not getattr(config, "agent_token", None) or config.agent_principal is None:
        return False, None, "none"
    auth = (request.headers.get("authorization") or "").strip()
    bearer = ""
    if auth.lower().startswith("bearer "):
        bearer = auth.split(" ", 1)[1].strip()
    header_tok = request.headers.get("x-channel-agent-token") or ""
    ticket_hdr = request.headers.get("x-channel-mcp-ticket") or ""

    # session ticket first
    cand = ticket_hdr or bearer
    if cand:
        sess = sessions.get_by_ticket(cand)
        # Signed: a ticket that does not name its subject would outlive revoke_subject.
        if (
            sess is not None
            and signed_ticket(config, sess.ticket)
            and not ticket_revoked(revocations, sess.ticket)
        ):
            sess = _narrow(sess, config)
            return sess is not None, sess, "session" if sess else "none"

    # bootstrap agent token
    if _same(bearer, config.agent_token) or _same(header_tok, config.agent_token):
        return True, None, "token"
    return False, None, "none"
