# Public API freeze — ux-channel 0.1

Application authors and peer implementers may rely on this surface.
Everything else is internal or power and may change without a major bump.

## Application imports (frozen)

```python
from ux_channel import (
    Channel,
    ChannelConfig,
    Region,
    CapService,
    CapError,
    Intent,
    Result,
    ErrorObject,
    Uploads,
    state,
    agents,
    attach_audit,
    morph,
    toast,
    navigate,
    signal_set,
)
# same objects:
from ux_channel.api import Channel, Region, CapService, state
```

| API | Role |
|-----|------|
| `Channel(app)` | Attach channel to app |
| `@ch.region` / `@ch.on` | Region paint + action (`def` or `async def`) |
| `@ch.on(uploads=Uploads("files", max_bytes=...))` | An action that takes files; without it they are refused |
| `ch.control(...)` | Control attrs (+ cap mint) |
| `ch.session` / `ch.shared` | A value per visitor / one for every visitor |
| `ch.done` / `ch.fail` | Result verbs |
| `registry.dispatch` / `async_dispatch` | Sync / async Intent → Result (same law) |
| `ch.runtime` | Placement data (not HTML ownership) |
| `ch.mint` | Cap mint (Rust-parity name) |
| `ch.media` / `ch.bridge` | Optional planes |
| `ch.diagnose()` / `ch.doctor()` | Health |
| `Channel.describe()` / `Channel.help()` | Progressive docs |
| `state(ch)` | Session / client / db guards |
| `agents(ch)` | Agent façade |
| `attach_audit(ch)` | Intent log / forensics |

**You own HTML.** Channel owns control, trust, regions, ops, placement **data**.

## Wire + caps (frozen, dual-language)

```python
from ux_channel.protocol import CapService, CapError, Intent, Result, morph, toast
from ux_channel.wire import encode, decode, dumps, loads, configure_wire, encode_cxb, decode_cxb
```

| API | Role |
|-----|------|
| `CapService.mint` / `verify` / `hash_args` | Capability (sorted JSON hash) |
| Op builders | `morph`, `toast`, `navigate`, `signal_set`, … |
| Wire codecs | JSON floor; CXB upgrade |

Rust peer: same cap algorithm + CXB decode vs `conformance/`.

## Host construction (frozen)

- `Channel(app, config=...)`
- `ChannelConfig.development` / `.production` / `.from_env`
- Env prefix **`UX_CHANNEL_`**
- Stores: `from ux_channel.host.stores import MemoryStateStore` (power)

## Power packages (stable entry, evolving interior)

| Package | Entry |
|---------|--------|
| `host` | `Channel`, `Region`, `RegionBook`; for a framework see below |
| `protocol` | caps + IR |
| `render` | morph / HTML helpers |
| `security` | `intent_headers`, `attenuate`, `rate_limiter`, `client_ip_from_scope` |
| `asgi` | `mount_channel`; for an add-on `add_route`, `add_socket`, `off_loop`, `trace_authorized` |
| `realtime` | WebRTC / media |
| `bridge` / `bridges` | widgets; `BridgePlane()` for a package with bridges |
| `devtools` | audit / CLI |
| `foundations` | Quantity |
| `workplace` / `agent_runtime` / `mcp` | product planes |

## For a framework on top (frozen)

What ux-compose and ux-behavior need beyond the application imports. What each one does is held by
`python/tests/host/test_names_for_a_framework.py`.

| Name | What it promises |
|------|------------------|
| `ux_channel.host.reading_as(subject)` | In this block session values are read as this visitor; outside an action, writing one raises. The name is not checked: the caller must know who the visitor is. In an action the subject of its Cap wins. `shared` values belong to the app and are read and written as anywhere |
| `ux_channel.host.no_visitor()` | In this block session values give their defaults and `current_verified()` is `None`. `ctx.principal` of a running action stays, so HTML for many visitors goes through `ch.live.publish` |
| `ux_channel.host.current_verified()` | The `VerifiedContext` of the action that runs now; `None` outside of one, and in one that was called without a Cap |
| `ux_channel.ActionPolicy` | `registry.register(name, fn, policy=ActionPolicy(once=True))`, `ch.policies.set(name, policy)` |
| `ux_channel.security.client_ip_from_scope(scope, trusted_proxy=False)` | The `client=` for a dispatch of your own |
| `ux_channel.protocol.refresh(*targets)` | The op `refresh`: in the answer to an action, the page fetches its own address once and paints the elements that the CSS selectors name |
| `ux_channel.protocol.targets.having(attr, value)` | The target of an op as a CSS selector, `[attr="value"]`. `value` may be any text: a backslash, a quote and the line breaks `\n`, `\f` and `\r` are escaped, so it stays one value and finds that element only. `attr` is written as it is: never take it from a visitor |
| `registry.actions_running()` | How many calls of this registry run in this process, also those whose request has ended. A call that an action makes counts too |
| `registry.uses_cap_host()` | True if the Cap Host mints and checks the Caps, False for `CapService` |

The ops themselves are wire format ([SPEC](SPEC/intent-result-ops.md)): a framework may write
`{"op": "dispatch", "name": ...}` as a dict.

## Explicitly not frozen on root

- Demo HTML helpers (`render.kit`)
- Redis backends (`redis_extra`)
- Internal registry / factory details
- Dashboard plugins, profiling internals

## Change policy

1. Renames on this list → major or explicit deprecation.
2. Layout: [python/STABILITY.md](python/STABILITY.md).
3. Model: [MENTAL_MODEL.md](MENTAL_MODEL.md).
4. Gate: `python/tests/gate/` + `make verify`.


## Star-import vs attribute import

* ``from ux_channel import *`` only pulls ``__all__`` (application + stable core).
* ``from ux_channel import MemoryStateStore`` still works (power re-export bound on root).
* Prefer power packages for new code: ``host.stores``, ``host.ssr_state``, etc.

## Power is not on root

Stores, SSR state, planes, ChannelTest, inspect helpers, etc. import from packages::

    from ux_channel.host.stores import MemoryStateStore
    from ux_channel.host.testing import ChannelTest
    from ux_channel.host.ssr_state import ssr_state
