"""CapService façade → cek-runtime Host (cut #4 / #5).

off     — this module is not imported (explicit escape).
adapt   — Host on registry._cek_caps; Channel CapService stays authority.
require — registry._caps is this façade. One Cap machine (default).

The Cap machine is **cek-runtime Host** (ADR 0008 / 0010 / 0011). Mint / verify
/ once-consume owner is the documented port Host (``cek_host.Host``) — one
machine on ``registry._caps``. On require the Host records once-use in the
Channel ``nonce_store`` when workers share it, else in its own memory.
``CEK_BIN`` / rust_wrap is kernel reachability only
(host-json is a fresh Host per call). ``cek_surface`` is compose only.

Channel ops stay classic IR 0.1. Declared-catalog pairs only go through cek.project.
EffectGraph is L7 pre-project after Cap (see ``after_cek_cut2``).
"""

from __future__ import annotations

import dataclasses
import json
import logging
import math
import re
from typing import Any, Mapping, Optional, Sequence

from ux_channel.cek.config import parse_cek, require_cek_installed
from ux_channel.cek.encode import (
    flow_id_to_trace,
    hello_to_manifest,
    hello_to_profile,
    intent_trace,
)
from ux_channel.cek.runtime_host import (
    KERNEL_SSOT,
    KERNEL_SSOT_ADR,
    StateStoreOnceBackend,
    bind_runtime_host,
    port_host,
    previous_secrets_nonempty,
    refuse_previous_secrets_on_require,
)
from ux_channel.host.nonce import is_shared
from ux_channel.protocol.capability import (
    CapError,
    CapExpired,
    cap_end,
    checked_extra,
    remove_signed,
)
from ux_channel.protocol.types import ErrorObject, Result

log = logging.getLogger("ux_channel.cek.host_adapter")

ORACLE_ARGS = {"sku": "abc-123", "qty": 2}
ORACLE_HASH = "96e4f83e3793b646323a67f314b51044"
MIN_CEK = (0, 2, 0)


def _refusal(exc: Exception) -> CapError:
    """*exc* for the caller: a refusal keeps its text, that of any other error goes to the log."""
    from cek_host import CapError as HostCapError

    if isinstance(exc, (CapError, HostCapError)):
        return CapError(str(exc))
    log.error("a Cap could not be checked", exc_info=exc)
    return CapError("capability could not be checked")


def _cek_version_tuple() -> tuple[int, int, int]:
    import cek_host

    raw = getattr(cek_host, "__version__", "0.0.0")
    parts = []
    for bit in str(raw).split(".")[:3]:
        try:
            parts.append(int(bit))
        except ValueError:
            parts.append(0)
    while len(parts) < 3:
        parts.append(0)
    return parts[0], parts[1], parts[2]


def require_cek_min() -> None:
    ver = _cek_version_tuple()
    if ver < MIN_CEK:
        raise RuntimeError(
            f"ux-channel needs cek-host>=0.2.0 (got {ver[0]}.{ver[1]}.{ver[2]}). "
            "pip install -U 'cek-host>=0.2.0' 'cek-surface>=0.2.0' "
            "(required deps; extra [cek] is an empty install alias)"
        )


class _NonceStoreOnce:
    """A ``NonceStore`` as the Host's once record.

    A nonce store cannot be asked without using the key up, so ``get`` never
    says "used": the refusal comes when the Cap is consumed.
    """

    _wraps = "_store"

    def __init__(self, store: Any) -> None:
        self._store = store

    def get(self, key: str) -> None:
        return None

    def set_if_absent(self, key: str, value: Any, *, ttl_s: float) -> bool:
        return self._store.use_once(key, ttl_s=ttl_s)


class CekHostCapService:
    """CapService-shaped façade over cek-runtime Host.

    One mint / verify / once-consume owner: the documented port Host
    (hex+HMAC), not itsdangerous and not a sibling ``RustHostKernel``.
    ``kernel_ssot`` is always ``cek-runtime``. It records once-use in the
    Channel ``nonce_store`` when workers share that. Classic ``CapService`` +
    ``nonce_store`` remain for ``cek=off``. ``previous_secrets`` is not a
    Host API — non-empty on this façade is a hard refuse (cut #5D).
    """

    def __init__(
        self,
        secret: str,
        *,
        max_age: int = 3600,
        previous_secrets: Optional[Sequence[str]] = None,
        nonce_store: Any = None,
    ) -> None:
        refuse_previous_secrets_on_require(previous_secrets, mode="require")
        bind = bind_runtime_host(
            secret,
            max_age=int(max_age or 3600),
            previous_secrets=None,
        )
        self._host = bind.host
        self.runtime_kernel = bind.runtime_kernel
        self.backend = bind.backend
        self.kernel_ssot = bind.kernel_ssot
        self.kernel_ssot_adr = bind.kernel_ssot_adr
        self.bin_path = bind.bin_path
        self.max_age = int(max_age or 3600)
        # Kept for CapService-shaped inspect; Host owns once (cut #5A).
        # previous_secrets is never stored as if Host verified them (cut #5D).
        self.nonce_store = nonce_store
        self.previous_secrets: tuple[str, ...] = ()
        self.name = "cek-runtime.Host"
        self._once: StateStoreOnceBackend | None = None  # set by use_once_store

    @property
    def host(self) -> Any:
        return self._host

    def use_once_store(self, store: Any) -> None:
        """Record once-use in a shared StateStore instead of process memory.

        Rebuilds the port Host with that backend (cek_host takes ``once`` at
        construction only). Call at boot, before any Cap is minted or used.
        """
        once = StateStoreOnceBackend(store, ttl_s=self.max_age)
        self._host = port_host(self._host.secret, max_age=self.max_age, once=once)
        self._once = once

    def use_nonce_store(self, store: Any) -> None:
        """Record once-use in ``store`` if workers share it, else keep the current record."""
        if is_shared(store):
            self.use_once_store(_NonceStoreOnce(store))

    def hash_args(self, args: Mapping[str, Any] | None = None) -> str:
        # Seal canon is the Host's. Channel's hash_args stays on cek=off only.
        from cek_host import args_hash

        return args_hash(dict(args or {}))

    def mint(
        self,
        action: str,
        args: Mapping[str, Any] | None = None,
        *,
        extra: Mapping[str, Any] | None = None,
        sub: str | None = None,
        scopes: Sequence[str] | None = None,
        jti: str | None = None,
        once: bool = False,
        not_after: float | None = None,
    ) -> str:
        sealed = dict(args or {})
        try:
            cek_scopes = None if scopes is None else [str(s) for s in scopes]
            if cek_scopes == []:
                raise CapError("scopes are empty; leave them out for a Cap without scopes")
            # The hash is no secret: a caller's scope must not pass for the signed extra.
            carrier = f"{self.hash_args(sealed)}:"
            if any(s.strip().lower().startswith(carrier) for s in cek_scopes or ()):
                raise CapError("a scope cannot start with the hash of the Cap's args")
            if extra:
                # cek-host signs a fixed set of claims, so extra travels as one more
                # scope. cek matches a scope against a resource kind or a name taken
                # from the args; this one starts with the hash of those args, and no
                # arg can contain the hash of itself. "*" keeps a Cap without scopes
                # unrestricted; verify gives back the scopes the caller asked for.
                # Narrow with security.attenuate: cek_host's own attenuate drops extra.
                carried = {"extra": checked_extra(extra), "scopes": cek_scopes}
                cek_scopes = [
                    *(cek_scopes or ["*"]),
                    carrier + json.dumps(carried),
                ]
            return self._host.mint(
                action,
                once=bool(once),
                args=sealed,
                seal_args=True,
                scopes=cek_scopes,
                subject=sub,
                jti=jti,
                not_after=cap_end(not_after, self._host.caps.now_fn() + self.max_age),
            )
        except Exception as exc:
            raise CapError(str(exc)) from exc

    # Hex of the claims as JSON with sorted keys, so ``{"action":`` is first; then the HMAC.
    _CAP = re.compile(r"(?<![0-9a-f])([0-9a-f]++)\.(?=[0-9a-f]{64})")

    def remove_caps(self, text: str) -> str:
        """``text`` without the Caps signed with this key, expired ones too."""
        from cek_host import CapError as HostCapError

        def ours(token: str) -> bool:
            try:
                self._host.caps.decode(token)
            except HostCapError:
                return False
            return True

        return remove_signed(text, self._CAP, ("7b22616374696f6e223a",), 64, ours)

    def verify(
        self,
        token: str,
        action: str,
        args: Mapping[str, Any] | None = None,
        *,
        max_age: int | None = None,
        expected_sub: str | None = None,
        required_scopes: Sequence[str] | None = None,
        consume_once: bool = True,
        check_once: bool = True,
        nonce_store: Any = None,
    ) -> dict[str, Any]:
        """``check_once=False`` also accepts a spent once-Cap: never authorize on it."""
        if not token:
            raise CapError("missing capability")
        if not token.isascii():  # the Host fails on it: anyone could fill the log
            raise CapError("malformed cap")
        from cek_host import OnceUsed, StoreDown

        once = self._once
        late: CapExpired | None = None
        try:
            claims = self._host.caps.verify(
                token,
                action,
                dict(args or {}),
                consume_once=consume_once and once is None,
                check_once=check_once,
                subject=expected_sub,
            )
            cap_end(claims.get("not_after"), math.inf)  # the Host lets NaN never expire
            if consume_once and once is not None and claims.get("once"):
                # The shared record lives as long as this Cap does, whatever
                # not_after it was minted with.
                once.commit(str(claims.get("jti") or ""), not_after=claims.get("not_after"))
        except OnceUsed as exc:
            raise CapError("once cap already used") from exc
        except StoreDown as exc:
            raise CapError("once store down") from exc
        except Exception as exc:
            try:
                claims = self._claims_if_late(token, action, args, expected_sub)
            except OnceUsed:
                raise CapError("once cap already used") from exc
            except StoreDown:
                raise CapError("once store down") from exc
            except Exception as why:  # the Host looks at the lifetime first: this is the reason besides it
                raise _refusal(why) from exc
            if claims is None:
                raise _refusal(exc) from exc
            late = CapExpired(str(_refusal(exc)), claims)
        claims.setdefault("sub", claims.get("subject"))  # CapService's claim name
        prefix = f"{claims.get('args_hash')}:"
        carriers = [s for s in map(str, claims.get("scopes") or ()) if s.startswith(prefix)]
        if carriers:
            try:
                (carrier,) = carriers
                carried = json.loads(carrier.removeprefix(prefix))
                claims["extra"], claims["scopes"] = carried["extra"], carried["scopes"]
            except (ValueError, TypeError, KeyError) as exc:
                raise CapError("malformed capability extra") from exc
        if required_scopes:
            have = set(claims.get("scopes") or [])
            if "*" not in have and not have.issuperset(required_scopes):
                raise CapError("capability missing required scopes")
        if late is not None:
            raise late
        # Host already consumed once (its OnceBackend: memory, or the shared
        # store after use_once_store). Do not consume it a second time.
        return claims

    def _claims_if_late(
        self, token: str, action: str, args: Mapping[str, Any] | None, subject: str | None
    ) -> dict[str, Any] | None:
        """The claims of a refused Cap when its lifetime is over, else None. Raises any other reason."""
        caps = self._host.caps
        claims = dataclasses.replace(caps, now_fn=lambda: -math.inf).verify(
            token, action, dict(args or {}), consume_once=False, subject=subject
        )
        try:
            end = cap_end(claims["not_after"], math.inf)  # raises for a wrong type
            return claims if caps.now_fn() >= end else None
        except Exception:
            return None

    async def async_verify(
        self,
        token: str,
        action: str,
        args: Mapping[str, Any] | None = None,
        **kw: Any,
    ) -> dict[str, Any]:
        """Same law as verify. Does not occupy the event loop."""
        import asyncio

        return await asyncio.to_thread(self.verify, token, action, args, **kw)


def after_cek_cut2(intent: Any, result: Any) -> Any:
    """Encoding + L7 EffectGraph gate. Registered on adapt|require.

    * CEK ``trace`` ← wire alias ``flow_id`` (correlation only; no wire break)
    * hello → Profile / Manifest on result.meta (handshake; not Cap)
    * ``_graph`` without a present Cap is refused (EffectGraph is L7 after Cap)
    * ``_graph`` with a present Cap is projected to classic-floor ops
    """
    if not isinstance(result, Result):
        return result
    cap = getattr(intent, "cap", None)
    if result.meta and "_graph" in result.meta:
        if not cap:
            result.meta.pop("_graph", None)
            result.ops = []
            result.ok = False
            result.error = ErrorObject(
                code="forbidden",
                message="EffectGraph is L7 pre-project after Cap only",
            )
            return result
        from ux_channel.cek.effects import project_graph

        g = result.meta.pop("_graph")
        result.ops = project_graph(g)

    meta_in = getattr(intent, "meta", None) or {}
    args = getattr(intent, "args", None) or {}
    if not isinstance(meta_in, Mapping):
        meta_in = {}
    if not isinstance(args, Mapping):
        args = {}

    fid = args.get("flow_id") or meta_in.get("flow_id")
    if fid:
        result.meta.setdefault("flow_id", str(fid))
        tr = flow_id_to_trace(fid)
        if tr:
            result.meta.setdefault("trace", tr)
    else:
        tr = intent_trace(meta=meta_in, args=args)
        if tr:
            result.meta.setdefault("trace", tr)

    hello = meta_in.get("hello") if isinstance(meta_in, Mapping) else None
    if isinstance(hello, dict):
        result.meta.setdefault("profile", hello_to_profile(hello))
        result.meta.setdefault("manifest", hello_to_manifest(hello))
    return result


def _adapter_already_applied(registry: Any, mode: str) -> bool:
    """True when this registry already has the adapter for ``mode``."""
    if getattr(registry, "_cek_adapter_mode", None) != mode:
        return False
    if mode == "require":
        return type(getattr(registry, "_caps", None)).__name__ == "CekHostCapService"
    if mode == "adapt":
        extra = getattr(registry, "_cek_caps", None)
        return extra is not None and extra is not getattr(registry, "_caps", None)
    return False


def _ensure_after_cek_cut2(registry: Any) -> None:
    hooks = getattr(registry, "hooks", None)
    after_list = getattr(hooks, "after", None) if hooks is not None else None
    if after_list is not None and any(fn is after_cek_cut2 for fn in after_list):
        return
    after = getattr(registry, "after", None)
    if callable(after):
        after(after_cek_cut2)


def apply_host_adapter(registry: Any, config: Any) -> str:
    """Swap ``registry._caps`` when cek is adapt|require.

    Idempotent.
    """
    mode = parse_cek(getattr(config, "cek", "off") if config is not None else "off")
    if mode == "off":
        return mode
    if _adapter_already_applied(registry, mode):
        _ensure_after_cek_cut2(registry)
        return mode
    require_cek_installed(mode)
    require_cek_min()
    secret = getattr(config, "secret", None) or getattr(registry, "_secret", None)
    if not secret:
        caps = getattr(registry, "_caps", None)
        secret = getattr(caps, "secret", None) or getattr(caps, "_secret", None)
    if not secret:
        raise RuntimeError("cek adapter needs a secret on ChannelConfig / registry")
    prev = tuple(getattr(config, "previous_secrets", ()) or ())
    if mode == "require":
        refuse_previous_secrets_on_require(prev, mode="require")
    elif previous_secrets_nonempty(prev):
        log.error(
            "cek=adapt: previous_secrets apply to Channel CapService only; "
            "Host wrap does not verify rotation (cek-runtime Host has no "
            "HMAC previous_secrets API)"
        )
    adapted = CekHostCapService(
        str(secret),
        max_age=int(getattr(config, "max_cap_age", 3600) or 3600),
        previous_secrets=(),
    )
    if mode == "require":
        adapted.use_nonce_store(getattr(registry, "nonce_store", None))
        registry._caps = adapted
        log.info(
            "cek=require: CapService → %s Host (mint owner=port Host, %s, ADR %s)",
            KERNEL_SSOT,
            adapted.backend,
            KERNEL_SSOT_ADR,
        )
    else:
        registry._cek_caps = adapted
        log.info(
            "cek=adapt: cek-runtime Host wrap live (%s); Channel CapService remains authority",
            adapted.backend,
        )
    _ensure_after_cek_cut2(registry)
    registry._cek_adapter_mode = mode
    return mode
