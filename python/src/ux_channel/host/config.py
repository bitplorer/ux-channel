"""
ChannelConfig — environment-shaped security and limits (**ux-channel** 0.1).

Brand: PyPI ``ux-channel`` · import ``ux_channel`` · CLI ``uxchannel``.

First principles
----------------
Dev defaults that "just work" are hostile in production. This is the single
place that turns environment into policy:

- secret / previous_secrets (classic CapService rotation; ``cek=off`` only)
- require_cap, require_channel_header (``X-Channel``)
- rate limits, timeouts, max body sizes
- push/ws tokens, allowed origins
- redis backends, observe flags (``off`` | ``dev`` | ``otel``)

Factories (prefer these over raw ``ChannelConfig(...)``)::

    ChannelConfig.development(secret="...")
    ChannelConfig.production(secret="...", allowed_origins=(...))
    ChannelConfig.from_env()   # UX_CHANNEL_* environment variables

Validation warns on unsafe combinations (memory stores + multi-worker, etc.).

See: ``python/docs/production/PRODUCTION.md``, ``python/docs/start/COURSE.md``.
"""
from __future__ import annotations

import logging
import os
import secrets
import warnings
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Callable, Optional

from ux_channel.security.limits import (
    DEFAULT_MAX_HTML_BYTES,
    DEFAULT_MAX_OPS,
    DEFAULT_MAX_RESULT_BYTES,
)

if TYPE_CHECKING:
    from ux_channel.host.context import Principal


def weak_secret(secret: str) -> bool:
    """True when ``secret`` can be guessed: short, few different characters, or a repeated pattern."""
    if len(secret) < 32 or len(set(secret)) < 8:
        return True
    # A pattern written again and again is worth one copy of it, which must be 32 long itself.
    return any(secret[n:] == secret[:-n] for n in range(1, min(len(secret) // 2, 31) + 1))


# Lives, sizes and rates without a meaning for 0. Of the other limits, 0 turns off
# rate_limit_per_minute, address_limit_per_minute, action_timeout_s and session_ttl_s.
_AT_LEAST_1 = (
    "max_cap_age", "push_ticket_max_age", "webrtc_ticket_max_age", "mcp_session_ttl_s",
    "push_topic_max_len", "trace_retain", "webrtc_max_peers", "webrtc_peer_ttl_s",
    "webrtc_signal_ttl_s", "webrtc_rate_per_minute", "webrtc_rate_burst",
    "ws_max_subscriptions", "ws_max_message_bytes", "ws_connect_per_minute", "ws_messages_per_minute",
    "max_uploads", "max_uploads_per_visitor", "upload_min_bytes_per_s",
)


def _observe(value: object) -> str:
    return str(value or "off").strip().lower()


def _flag(raw: str) -> bool:
    value = raw.strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"must be 1 or 0, not {raw!r}")


def _names(raw: str) -> tuple[str, ...]:
    return tuple(name.strip() for name in raw.split(",") if name.strip())


def _hosts(raw: str) -> tuple[str, ...]:
    return _names(raw.lower())


# What from_env() reads: field -> (variable without the prefix, how to read it).
_VARIABLES: dict[str, tuple[str, Callable[[str], object]]] = {
    "require_cap": ("REQUIRE_CAP", _flag),
    "max_cap_age": ("MAX_CAP_AGE", int),
    "max_html_bytes": ("MAX_HTML_BYTES", int),
    "max_ops": ("MAX_OPS", int),
    "max_result_bytes": ("MAX_RESULT_BYTES", int),
    "max_request_bytes": ("MAX_REQUEST_BYTES", int),
    "max_uploads": ("MAX_UPLOADS", int),
    "max_uploads_per_visitor": ("MAX_UPLOADS_PER_VISITOR", int),
    "upload_min_bytes_per_s": ("UPLOAD_MIN_BYTES_PER_S", int),
    "action_timeout_s": ("ACTION_TIMEOUT_S", float),
    "path": ("PATH", str),
    "allowed_origins": ("ALLOWED_ORIGINS", _names),
    "rate_limit_per_minute": ("RATE_LIMIT_PER_MINUTE", int),
    "rate_limit_burst": ("RATE_LIMIT_BURST", int),
    "address_limit_per_minute": ("ADDRESS_LIMIT_PER_MINUTE", int),
    "address_limit_burst": ("ADDRESS_LIMIT_BURST", int),
    "health_list_actions": ("HEALTH_LIST_ACTIONS", _flag),
    "trace_enabled": ("TRACE", _flag),
    "trace_http": ("TRACE_HTTP", _flag),
    "trace_capture_payloads": ("TRACE_PAYLOADS", _flag),
    "trace_token": ("TRACE_TOKEN", str),
    "trace_sample_rate": ("TRACE_SAMPLE", float),
    "agent_token": ("AGENT_TOKEN", str),
    "agent_rooms": ("AGENT_ROOMS", _names),
    "mount_agent_mcp": ("MOUNT_AGENT_MCP", _flag),
    "mcp_verticals": ("MCP_VERTICALS", _names),
    "mcp_session_ttl_s": ("MCP_SESSION_TTL_S", int),
    "session_ttl_s": ("SESSION_TTL_S", int),
    "mcp_resource_regions": ("MCP_RESOURCE_REGIONS", _names),
    "agent_confirmation_secret": ("AGENT_CONFIRM", str),
    "require_channel_header": ("REQUIRE_CHANNEL_HEADER", _flag),
    "previous_secrets": ("PREVIOUS_SECRETS", _names),
    "min_client_version": ("MIN_CLIENT_VERSION", str),
    "push_token": ("PUSH_TOKEN", str),
    "push_require_auth": ("PUSH_REQUIRE_AUTH", _flag),
    "push_public_prefixes": ("PUSH_PUBLIC_PREFIXES", _names),
    "push_allow_public": ("PUSH_ALLOW_PUBLIC", _flag),
    "push_ticket_max_age": ("PUSH_TICKET_MAX_AGE", int),
    "push_topic_max_len": ("PUSH_TOPIC_MAX_LEN", int),
    "push_open": ("PUSH_OPEN", _flag),
    "ws_enabled": ("WS_ENABLED", _flag),
    "ws_allow_actions": ("WS_ALLOW_ACTIONS", _flag),
    "ws_require_origin": ("WS_REQUIRE_ORIGIN", _flag),
    "ws_max_subscriptions": ("WS_MAX_SUBSCRIPTIONS", int),
    "ws_max_message_bytes": ("WS_MAX_MESSAGE_BYTES", int),
    "ws_connect_per_minute": ("WS_CONNECT_PER_MINUTE", int),
    "ws_messages_per_minute": ("WS_MESSAGES_PER_MINUTE", int),
    "navigate_allowed_hosts": ("NAVIGATE_ALLOWED_HOSTS", _hosts),
    "tenant_topic_prefix": ("TENANT_TOPIC_PREFIX", str),
    "allow_memory_stores": ("ALLOW_MEMORY_STORES", _flag),
    "redis_url": ("REDIS_URL", str),
    "redis_prefix": ("REDIS_PREFIX", str),
    "state_file": ("STATE_FILE", str),
    "observe": ("OBSERVE", str),
    "cek": ("CEK", str),
    "morph_html_policy": ("MORPH_HTML_POLICY", str),
}


def mount_path(path: Optional[str], config: object) -> str:
    """Where to mount: ``path``, else the config's.

    ``ValueError`` when they differ, or without a ``/`` in front.
    """

    def clean(value: str) -> str:
        value = str(value).rstrip("/") or "/ux-channel"
        if not value.startswith("/"):
            raise ValueError("path must start with /")
        return value

    configured = getattr(config, "path", None)
    if path is None or not configured:
        return clean(path or configured or "")
    if clean(path) != clean(configured):
        raise ValueError("path: config= says otherwise; set it on the ChannelConfig")
    return clean(path)


def check_environment(name: str) -> None:
    """``ValueError`` for an unknown name: a misspelt "prod" must not run as development."""
    if name not in ("development", "production"):
        raise ValueError(f'environment must be "development" or "production", not {name!r}')


def environment_name(given: str | None = None, prefix: str = "UX_CHANNEL_") -> str | None:
    """``given``, else what ``UX_CHANNEL_ENV`` says, else ``None``: nobody chose one."""
    name = given if given is not None else (os.environ.get(f"{prefix}ENV") or "").lower() or None
    if name is not None:
        check_environment(name)
    return name


def environment_or_development(given: str | None = None) -> str:
    """``environment_name``, else ``development`` with a line in the log."""
    if name := environment_name(given):
        return name
    logging.getLogger("ux_channel.boot").warning(
        "environment is development: set UX_CHANNEL_ENV=production on a public server"
    )
    return "development"


@dataclass(frozen=True)
class ChannelConfig:
    """
    Immutable production settings for registry + HTTP host.

    Create via ``production()``, ``development()``, or ``from_env()``.
    """

    secret: str
    require_cap: bool = True
    max_cap_age: int = 3600
    max_html_bytes: int = DEFAULT_MAX_HTML_BYTES
    max_ops: int = DEFAULT_MAX_OPS
    max_result_bytes: int = DEFAULT_MAX_RESULT_BYTES
    # Max raw request body (JSON Intent) accepted by hosts
    max_request_bytes: int = 256_000
    # Uploads at once, per worker, and of one visitor (principal, else address). A slower one
    # than the lowest speed is stopped, so nobody holds a place with a few bytes.
    max_uploads: int = 8
    max_uploads_per_visitor: int = 2
    upload_min_bytes_per_s: int = 32_000
    # Seconds until an async action is stopped; 0 = never. A sync one runs to its end.
    action_timeout_s: float = 30.0
    # Parallel dispatch, one policy for the whole process: the last config that says something
    # wins. None = UX_CHANNEL_PARALLEL, _MAX_WORKERS, _PARALLEL_MIN_ITEMS, _BATCH_PARALLEL and
    # _BATCH_PARALLEL_LIMIT, else on, auto, 2, off and 8
    parallel_enabled: bool | None = None
    max_parallel_workers: int | None = None
    parallel_min_items: int | None = None
    batch_parallel: bool | None = None  # concurrent items inside batch
    batch_parallel_limit: int | None = None
    max_in_flight: int | None = None  # bulkhead; None = UX_CHANNEL_MAX_IN_FLIGHT, else off
    # Wire JSON codec, for the whole process too: auto|orjson|ujson|stdlib.
    # None = UX_CHANNEL_WIRE_ENGINE, else auto (best available)
    wire_engine: str | None = None
    # HTTP
    path: str = "/ux-channel"  # public HTTP mount (never dunder-private)
    allowed_origins: tuple[str, ...] = ()
    # If True and allowed_origins empty, reject cross-site form POSTs with Origin
    enforce_same_origin: bool = True
    # Calls of one visitor (principal, else address) to one action; 0 = off.
    # A text field that sends while its visitor types makes at most 200 a minute.
    rate_limit_per_minute: int = 300
    rate_limit_burst: int = 60
    # Calls of one address to all actions, per worker; 0 = off. High: an office
    # or a mobile network can be one address.
    address_limit_per_minute: int = 3000
    address_limit_burst: int = 600
    # Health
    health_list_actions: bool = False  # hide action names on public /health
    # Logging
    log_actions: bool = True
    # Attach intent log + forensics on boot (mutating actions leave a trail)
    audit: bool = False
    # Opt-in file-based regions package (e.g. "app.regions")
    regions: str | tuple[str, ...] | None = None
    regions_strict: bool = True
    # Live inspect (UX/AX/DX); None → on in development, off in production
    inspect_enabled: bool | None = None
    # Fail when two regions claim the same action wire name
    strict_action_names: bool = True
    log_slow_ms: float = 200.0
    # Environment label
    environment: str = "production"
    # Wireshark-like action/bridge tracing (dev/staging; off in production())
    trace_enabled: bool = False
    trace_retain: int = 500
    trace_capture_payloads: bool = True
    # Expose /ux-channel/trace HTTP API (never enable on public internet with payloads)
    trace_http: bool = False
    bind_cap_to_principal: bool = False
    require_principal: bool = False
    # Asked for by /trace*, /metrics, /rtc/metrics, /version and /dx (Bearer or ?token=); only development does without
    trace_token: Optional[str] = None
    trace_sample_rate: float = 1.0
    # Agent / MCP HTTP surface
    agent_token: Optional[str] = None
    # Who the agent_token holder is: id, scopes and claims (roles, tenant_id).
    # Required with agent_token. A request can narrow it, never change or widen it.
    agent_principal: Optional["Principal"] = None
    # Rooms that holder may read and watch (empty = none)
    agent_rooms: tuple[str, ...] = ()
    mount_agent_mcp: bool = False
    agent_confirmation_secret: Optional[str] = None
    # MCP vertical pack ids (empty = no pack filter)
    mcp_verticals: tuple[str, ...] = ()
    # Claim-bound MCP session TTL (seconds)
    mcp_session_ttl_s: int = 900
    # Idle life of a per-visitor session value (seconds; each write restarts
    # it). Bounds the store against visitors who never return. 0 = forever.
    session_ttl_s: int = 7 * 24 * 3600
    # Region uids an agent may read as MCP resources, painted for itself (empty = none)
    mcp_resource_regions: tuple[str, ...] = ()
    # CSRF: require X-Channel on JSON POSTs (production default True)
    require_channel_header: bool = True
    # Cap rotation: older secrets still verify on classic CapService (cek=off).
    # cek=require refuses a non-empty list — Host has no HMAC previous_secrets API.
    previous_secrets: tuple[str, ...] = ()
    # Optional: require X-Channel-Client-Version >= this (ux-channel.js version)
    min_client_version: Optional[str] = None
    # Optional shared secret for GET /ux-channel/push/{topic} (Bearer or ?token=)
    push_token: Optional[str] = None
    # Fail-closed SSE: require ticket, push_token, or public topic (prod default True)
    push_require_auth: bool = True
    # Allow topics under these prefixes without credentials (default public.)
    push_public_prefixes: tuple[str, ...] = ("public.",)
    # When False, public prefixes still need token/ticket
    push_allow_public: bool = True
    # Short-lived subscribe tickets (HMAC via channel secret)
    push_ticket_max_age: int = 300
    push_topic_max_len: int = 128
    # Break-glass: allow all topics without auth (never in production validate)
    push_open: bool = False
    # WebRTC P2P signaling (/ux-channel/rtc) — data plane is browser↔browser
    webrtc_enabled: bool = True
    webrtc_max_peers: int = 8
    webrtc_peer_ttl_s: int = 30
    webrtc_signal_ttl_s: int = 60
    webrtc_require_ticket: bool = True
    webrtc_ticket_max_age: int = 300
    webrtc_ice_servers: tuple = ()  # optional override list of {urls, username?, credential?}
    webrtc_use_redis: bool | None = None  # None → True when redis_url set
    # Signaling flood control (per peer id, process-local; Redis multi-worker later)
    webrtc_rate_per_minute: int = 180  # poll+signal combined budget
    webrtc_rate_burst: int = 40
    webrtc_min_peer_len: int = 1  # 1=reject empty only; raise in prod if desired
    # WHIP/WHEP demo endpoints (not a full SFU)
    whip_enabled: bool = False
    # External SFU: none | livekit
    sfu_provider: str = "none"
    sfu_url: str = ""
    sfu_api_key: str = ""
    sfu_api_secret: str = ""
    sfu_room_prefix: str = ""
    # None → follow webrtc_require_ticket; True/False override for /sfu/token
    sfu_require_ticket: bool | None = None
    # WebSocket (/ux-channel/ws)
    ws_enabled: bool = True
    ws_allow_actions: bool = True  # Intent dispatch over WS (still requires caps)
    ws_require_origin: bool = False  # if True, reject missing Origin
    ws_max_subscriptions: int = 16
    ws_max_message_bytes: int = 256_000
    # Wave 1: WS rate limits (per IP key / minute)
    ws_connect_per_minute: int = 60
    ws_messages_per_minute: int = 600
    # Wave 1: optional absolute navigate host allowlist (empty = no host filter)
    navigate_allowed_hosts: tuple[str, ...] = ()
    # Wave 5: optional tenant topic prefix enforced on private topics
    tenant_topic_prefix: str = ""
    allow_memory_stores: bool = False
    # None = REDIS_URL. "" = no Redis
    redis_url: Optional[str] = None
    # Names the app in Redis: a second app on the same Redis needs another one. Changing it
    # starts with an empty Redis: used once-Caps and revoked tickets work again
    # None = UX_CHANNEL_REDIS_PREFIX, else "uidch"
    redis_prefix: Optional[str] = None
    # The file that keeps ch.state, for several workers of one machine. With REDIS_URL set, all the
    # rest is still on Redis. None = UX_CHANNEL_STATE_FILE. "" = no file
    state_file: Optional[str] = None
    # off | dev | otel. The trace flags that are not given follow from it, see
    # production() and development().
    observe: str = "off"
    # CEK decide (ADR 0010). require = Cap machine is cek-runtime Host (default).
    # adapt = extra live, Channel CapService stays authority.
    # off = classic CapService (explicit escape; imports nothing).
    cek: str = "require"
    # HTML in morph, swap and toast: strict drops script, iframe, base and so on, off keeps
    # them. Strict also refuses to navigate to a host not in navigate_allowed_hosts.
    morph_html_policy: str = "strict"

    def __post_init__(self) -> None:
        check_environment(self.environment)
        from ux_channel.cek.config import parse_cek

        # One spelling per value, so equal settings compare equal. None is the default.
        object.__setattr__(self, "cek", parse_cek(self.cek))
        object.__setattr__(self, "observe", _observe(self.observe))
        if self.morph_html_policy is None:
            object.__setattr__(self, "morph_html_policy", "strict")

    def validate(self) -> "ChannelConfig":
        """Raise ValueError if config is unsafe for declared environment."""
        if self.observe not in ("off", "dev", "otel"):
            raise ValueError("observe must be off|dev|otel")
        if self.observe == "otel" and not self.trace_enabled:
            raise ValueError('observe="otel" exports what tracing records: it needs trace_enabled=True')
        if self.morph_html_policy not in ("off", "strict"):  # blank too, also from the environment
            raise ValueError('morph_html_policy must be "off" or "strict"')
        if self.redis_url and self.state_file:
            raise ValueError(
                "redis_url (REDIS_URL) and state_file (UX_CHANNEL_STATE_FILE) both say where ch.state is kept: set one"
            )
        if self.agent_token and not getattr(self.agent_principal, "id", None):
            raise ValueError(
                "agent_token needs agent_principal=Principal(id, scopes=...): who its holder "
                "is (UX_CHANNEL_AGENT_ID, UX_CHANNEL_AGENT_SCOPES)"
            )
        if isinstance(self.agent_rooms, str):
            raise ValueError('agent_rooms must be a tuple of names, such as ("pos",)')
        if self.environment == "production":
            if weak_secret(self.secret):
                raise ValueError(
                    "The secret can be guessed. Production needs 32 or more random characters: "
                    'python -c "import secrets; print(secrets.token_urlsafe(48))"'
                )
            if any(s and weak_secret(str(s)) for s in self.previous_secrets or ()):
                raise ValueError(
                    "previous_secrets has a secret that can be guessed. Production does not keep one "
                    "valid: take it out. Sign-ins and open pages made with it then end"
                )
            if self.observe == "dev":
                raise ValueError(
                    'observe="dev" does nothing in production: set trace_enabled=True '
                    "(and trace_http=True for the /trace routes)"
                )
            if not self.require_cap:
                warnings.warn(
                    "require_cap=False in production is dangerous",
                    stacklevel=2,
                )
            if self.trace_enabled and self.trace_capture_payloads:
                warnings.warn(
                    "trace_capture_payloads=True in production may record PII",
                    stacklevel=2,
                )
            if self.mount_agent_mcp and not self.agent_token:
                raise ValueError(
                    "mount_agent_mcp=True in production requires agent_token "
                    "(UX_CHANNEL_AGENT_TOKEN)"
                )
            if not self.require_channel_header:
                warnings.warn(
                    "require_channel_header=False weakens CSRF protection",
                    stacklevel=2,
                )
            if self.allow_memory_stores:
                warnings.warn(
                    "allow_memory_stores=True: once-caps/idempotency are process-local "
                    "and unsafe across multiple workers",
                    stacklevel=2,
                )
            if self.push_open:
                raise ValueError(
                    "push_open=True is not allowed in production "
                    "(refuses fail-open SSE subscribe)"
                )
            if (
                self.push_require_auth
                and not self.push_token
                and not self.push_allow_public
            ):
                warnings.warn(
                    "push_require_auth without push_token and public prefixes disabled: "
                    "only signed push tickets will authorize SSE",
                    stacklevel=2,
                )
            if self.webrtc_enabled and not self.webrtc_require_ticket:
                warnings.warn(
                    "webrtc_require_ticket=False in production: rooms are joinable "
                    "by anyone who knows the room id — prefer sign_ticket()",
                    stacklevel=2,
                )
            if self.session_ttl_s == 0:
                warnings.warn(
                    "session_ttl_s=0 keeps every visitor's session values forever; "
                    "the state store grows with anonymous traffic",
                    stacklevel=2,
                )
        elif len(self.secret) < 8:
            raise ValueError("secret too short even for development")
        if self.max_request_bytes < 1024:
            raise ValueError("max_request_bytes too small")
        if self.action_timeout_s < 0:
            raise ValueError("action_timeout_s must be >= 0")
        mount_path(None, self)
        low = [name for name in _AT_LEAST_1 if not vars(self)[name] >= 1]  # NaN too
        if low:
            raise ValueError(f"{', '.join(low)}: must be at least 1; leave it out for the default")
        low = [n for n in ("max_ops", "max_html_bytes", "max_result_bytes") if not vars(self)[n] >= 0]
        if low:
            raise ValueError(f"{', '.join(low)}: must be at least 0")
        if not 0 <= self.trace_sample_rate <= 1:
            raise ValueError("trace_sample_rate must be from 0 to 1")
        if self.wire_engine not in (None, "auto", "orjson", "ujson", "stdlib"):
            raise ValueError("wire_engine must be auto|orjson|ujson|stdlib")
        if (self.sfu_provider or "none").lower() not in ("none", "mesh", "livekit"):
            raise ValueError("sfu_provider must be none|mesh|livekit")
        from ux_channel.security.ratelimit import action_limiter, address_limiter

        action_limiter(self)  # ValueError for a limit that no call can pass
        address_limiter(self)
        if self.session_ttl_s < 0:
            raise ValueError("session_ttl_s must be >= 0 (0 keeps session values forever)")
        if self.cek == "require" and any(
            str(s).strip() for s in (self.previous_secrets or ()) if s is not None
        ):
            from ux_channel.cek.runtime_host import PREVIOUS_SECRETS_REQUIRE_MSG

            raise ValueError(PREVIOUS_SECRETS_REQUIRE_MSG)
        return self

    @classmethod
    def production(cls, secret: str, **kwargs) -> "ChannelConfig":
        """Fail-closed production defaults.

        WebRTC P0: private rooms require tickets unless caller overrides
        ``webrtc_require_ticket=False``.

        Audit trail on by default (intent log + forensics).
        WebSocket Origin required (browsers always send it; service clients
        may set ``ws_require_origin=False``).

        When ``allowed_origins`` is set and ``navigate_allowed_hosts`` is not,
        hostnames are derived so absolute navigate/push_url cannot open-redirect
        off-site (relative paths remain allowed).

        ``observe="otel"`` turns on ``trace_enabled``, which the export needs,
        without the payloads, unless they are given.
        """
        kwargs.setdefault("audit", True)
        kwargs.setdefault("webrtc_require_ticket", True)
        kwargs.setdefault("ws_require_origin", True)
        # Derive navigate host allowlist from browser origins when not explicit.
        if (
            "navigate_allowed_hosts" not in kwargs
            and kwargs.get("allowed_origins")
            and not kwargs.get("navigate_allowed_hosts")
        ):
            from urllib.parse import urlparse

            hosts: list[str] = []
            for origin in kwargs.get("allowed_origins") or ():
                try:
                    h = (urlparse(str(origin)).hostname or "").lower()
                except Exception:
                    h = ""
                if h and h not in hosts:
                    hosts.append(h)
            if hosts:
                kwargs["navigate_allowed_hosts"] = tuple(hosts)
        if _observe(kwargs.get("observe")) == "otel":
            kwargs.setdefault("trace_enabled", True)
            kwargs.setdefault("trace_capture_payloads", False)
        # observe defaults off; allow_memory_stores must be explicit
        # Stolen-cap residual: shorter default TTL (15 min) unless caller set one.
        kwargs.setdefault("max_cap_age", 900)
        return cls(secret=secret, environment="production", **kwargs).validate()

    @classmethod
    def development(cls, secret: str = "", **kwargs) -> "ChannelConfig":
        """Local DX defaults; generates a secret if omitted.

        ``observe`` other than ``off`` turns on ``trace_enabled`` and
        ``trace_http``, unless they are given.
        """
        sec = secret or ("dev-" + secrets.token_urlsafe(24))
        traced = _observe(kwargs.get("observe", "dev")) != "off"
        kw = {
            "health_list_actions": True,
            "rate_limit_per_minute": 120_000,  # high for local/demo stress
            "rate_limit_burst": 50_000,
            "address_limit_per_minute": 0,
            "environment": "development",
            "trace_enabled": traced,
            "trace_http": traced,
            "trace_capture_payloads": True,
            "require_channel_header": False,
            "allow_memory_stores": True,
            "observe": "dev",
            "push_require_auth": False,
            "webrtc_require_ticket": False,
            **kwargs,
        }
        return cls(secret=sec, **kw).validate()

    @classmethod
    def from_env(cls, prefix: str | None = None) -> "ChannelConfig":
        """
        Load from environment variables.

        Default prefix is ``UX_CHANNEL_`` (brand). Pass ``prefix=`` only for
        unusual multi-tenant env layouts.

        Required in production: ``UX_CHANNEL_SECRET`` (≥32 chars)
        Optional: ``UX_CHANNEL_ENV`` = production|development

        A variable that is not set, or empty, leaves the default of
        ``production()`` or ``development()``. ``ValueError`` names a variable
        whose value cannot be read.
        """
        if prefix is None:
            prefix = "UX_CHANNEL_"
        if not prefix.endswith("_"):
            prefix = prefix + "_"
        return cls._from_env(environment_name(prefix=prefix) or "production", prefix)

    @classmethod
    def _from_env(
        cls, env: str, prefix: str = "UX_CHANNEL_", secret: str | None = None, state: object = None
    ) -> "ChannelConfig":
        """``from_env`` for the environment that the caller settled; ``secret`` and ``state`` win over the variables."""
        secret = secret or os.environ.get(f"{prefix}SECRET", "")
        if not secret and env == "production":
            raise ValueError(f"{prefix}SECRET environment variable is required")

        if os.environ.get(f"{prefix}EXPOSE_ERRORS"):
            raise ValueError(f"{prefix}EXPOSE_ERRORS was removed: the text of an exception is in the log. Unset it")

        given: dict[str, object] = {}
        for name, (variable, parse) in _VARIABLES.items():
            if name == "state_file" and state is not None:
                continue
            raw = os.environ.get(f"{prefix}{variable}")
            # An empty security policy is an error, not the default.
            if raw or (raw is not None and name in ("cek", "morph_html_policy")):
                try:
                    given[name] = parse(raw)
                except ValueError as exc:
                    raise ValueError(f"{prefix}{variable}: {exc}") from None
        if url := os.environ.get("REDIS_URL"):
            given["redis_url"] = url
        scopes = _names(os.environ.get(f"{prefix}AGENT_SCOPES", ""))
        if agent_id := os.environ.get(f"{prefix}AGENT_ID", "").strip():
            from ux_channel.host.context import Principal

            given["agent_principal"] = Principal(id=agent_id, scopes=scopes)
        elif scopes:
            raise ValueError(f"{prefix}AGENT_SCOPES: needs {prefix}AGENT_ID")
        make = cls.development if env == "development" else cls.production
        return make(secret, **given)  # type: ignore[arg-type]

    def with_secret(self, secret: str) -> "ChannelConfig":
        return replace(self, secret=secret).validate()

    def with_redis(self, redis_url: str | None = None) -> "ChannelConfig":
        """
        Attach Redis URL and force durable stores (allow_memory_stores=False).

        ``Channel`` reads ``config.redis_url``.
        """
        import os

        url = redis_url or self.redis_url or os.environ.get("REDIS_URL")
        if not url:
            raise ValueError(
                "with_redis() needs redis_url= or REDIS_URL env "
                "(or config.redis_url already set)"
            )
        return replace(self, allow_memory_stores=False, redis_url=url).validate()

    def with_navigate_hosts(self, *hosts: str) -> "ChannelConfig":
        """Allow only these hosts for absolute http(s) navigate/push_url."""
        cleaned = tuple(h.strip().lower() for h in hosts if h and h.strip())
        return replace(self, navigate_allowed_hosts=cleaned).validate()
