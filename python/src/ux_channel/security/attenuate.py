"""Cap attenuation — child capabilities may only narrow parent authority.

* Law: scopes/caveats of a child ⊆ parent; never widen.
* Pairs with ``tree_cap`` (document-shaped envelopes) and ``CapService``."""


from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence

from ux_channel.protocol.capability import CapError, CapService

__all__ = ["AttenuationError", "CapEnvelope", "attenuate", "verify_attenuated"]


class AttenuationError(CapError):
    """Child cap would widen parent authority."""


@dataclass(frozen=True)
class CapEnvelope:
    """
    Structured view of a capability after verify.

    ``caveats`` are required scopes the holder must not exceed.
    ``parent_fp`` binds this token to a parent cap fingerprint (optional root).
    """

    token: str
    action: str
    args_hash: str
    caveats: tuple[str, ...] = ()
    parent_fp: Optional[str] = None
    sub: Optional[str] = None
    raw: Mapping[str, Any] = field(default_factory=dict)


def fingerprint_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:24]


# Every claim a child inherits or narrows; "law_generation" is the cek Host's own stamp.
_KNOWN_CLAIMS = frozenset(
    "action args_hash iat sub subject scopes once jti not_after extra law_generation".split()
)


def attenuate(
    caps: CapService,
    action: str,
    args: Optional[Mapping[str, Any]] = None,
    *,
    parent_token: Optional[str] = None,
    caveats: Optional[Sequence[str]] = None,
    sub: Optional[str] = None,
    once: bool = False,
    extra: Optional[Mapping[str, Any]] = None,
) -> str:
    """
    Mint a cap that is **at most as powerful** as ``parent_token``.

    * Root (no parent): caveats become the scope set.
    * Child: the parent's verified claims, narrowed. Same action and args, its
      subject, its expiry and its ``extra``. Caveats must be scopes the parent
      holds (any, if it holds ``*``); omitted, they are inherited. An empty
      list is refused.
    * A child of a once Cap shares its ``jti``: parent and children are one use.
    * ``extra=`` is for roots only. It is opaque, so a new key could grant as well
      as restrict, and nothing here can tell which.
    * ``parent_fp`` sealed into extra so verify can bind the chain.
    """
    cave = [str(s) for s in caveats or () if s]
    if caveats is not None and not cave:
        raise AttenuationError("caveats are empty; leave them out to inherit")
    claims: dict[str, Any] = {"sub": sub, "scopes": cave or None, "once": once, "extra": extra}
    if parent_token is not None:
        if extra:
            raise AttenuationError("extra cannot be set on a child capability")
        parent = caps.verify(
            parent_token, action, args or {}, expected_sub=sub, consume_once=False
        )
        if unknown := parent.keys() - _KNOWN_CLAIMS:
            raise AttenuationError(f"cannot carry parent claims {sorted(unknown)}")
        held = set(parent.get("scopes") or ())
        if "*" not in held and not held.issuperset(cave):
            raise AttenuationError(
                f"caveats {sorted(set(cave) - held)} not allowed by parent"
            )
        claims = {
            "sub": parent.get("sub") if sub is None else sub,
            "scopes": cave or parent.get("scopes"),
            "once": once or parent.get("once"),
            "not_after": parent["not_after"],
            "extra": {
                **(parent.get("extra") or {}),
                "parent_fp": fingerprint_token(parent_token),
            },
        }
        if parent.get("once"):
            claims["jti"] = parent["jti"]
    return caps.mint(action, args, **claims)


def verify_attenuated(
    caps: CapService,
    token: str,
    action: str,
    args: Optional[Mapping[str, Any]] = None,
    *,
    parent_token: Optional[str] = None,
    required_caveats: Optional[Sequence[str]] = None,
    expected_sub: Optional[str] = None,
) -> CapEnvelope:
    """Verify cap and optional parent linkage + required caveats."""
    data = caps.verify(
        token,
        action,
        args,
        expected_sub=expected_sub,
        required_scopes=required_caveats,
        consume_once=False,
    )
    parent_fp = (data.get("extra") or {}).get("parent_fp")
    if parent_token is not None:
        expect = fingerprint_token(parent_token)
        if parent_fp != expect:
            raise AttenuationError("capability parent fingerprint mismatch")
        # ensure parent still valid for same action/args
        caps.verify(
            parent_token, action, args, expected_sub=expected_sub, consume_once=False
        )

    caveats = tuple(data.get("scopes") or ())
    return CapEnvelope(
        token=token,
        action=str(data.get("action")),
        args_hash=str(data.get("args_hash")),
        caveats=caveats,
        parent_fp=parent_fp,
        sub=data.get("sub"),
        raw=data,
    )
