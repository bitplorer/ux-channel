<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# Bridge contract: how Python maps to npm JS

## Short answer

**There is no automatic mapping of Python functions to JS functions.**

| Side | What it knows |
|------|----------------|
| Python | Emits a **JSON op**: `{ "op": "bridge.call", "id", "package", "method", "args" }` |
| JS `ux-bridge.js` | Finds instance by `id`, runs **string** `method` on the adapter/handle |
| npm package | Your **adapter** implements `mount/update/call/destroy` and knows the real library |

Stability is a **named contract** (package key + method strings + wire version), not reflection.

```text
  Python action                         Browser
  ─────────────                         ───────
  ch.bridge.call(                       uxBridge.apply(op)
    "chart-1",                            → instances["chart-1"]
    "resetZoom",                          → adapter.call(handle, "resetZoom", args)
    package="chart.js",                       or handle.resetZoom(...args)
  )
       │
       │  Result.success / Result.ops  (JSON over HTTP/SSE/WS)
       ▼
  { op: "bridge.call", id: "chart-1",
    package: "chart.js", method: "resetZoom", args: [] }
```

---

## Lifecycle (who does what)

```text
1. npm adapter registered in the browser (once)
     uxBridge.register("chart.js", { mount, fills?, update?, call?, destroy? })

2. Python places host data (not a live object)
     spec = ch.bridge.mount_spec("chart-1", package="chart.js", props={...})
     # your UI renders <div data-channel-bridge-id data-channel-bridge-package …>

3. Mount (idempotent-ish on client: destroy previous id then mount)
     ch.bridge.mount_ops("chart-1", "chart.js", props=...)

4. Later calls (by string)
     ch.bridge.call("chart-1", "resetZoom", package="chart.js")

5. Destroy
     ch.bridge.destroy_ops("chart-1")
```

Python **never** holds a Chart.js instance. It only holds **ids + JSON**.

---

## Who enforces stability?

| Concern | Enforcer | How |
|---------|----------|-----|
| Method allowlist | **Python** `BridgeManifest` | `ch.bridge.register("chart.js", methods=("resetZoom",))` then `call(..., package="chart.js")` raises if method unknown |
| Adapter present | **JS** runtime | Missing adapter → console warn, no throw (page stays up). The host waits: `register` mounts it, however late, with the newest props of the page, `bridge.mount` and `bridge.update`. A `bridge.call` before that does nothing and is not kept: send state as props |
| Hosts that your own script adds | **You** | Call `uxBridge.scan(document)` after it. Hosts in the page or in the HTML of a Result are found without it |
| Method exists on instance | **JS** runtime | `adapter.call` or `handle[method]`; else warn |
| Wire shape | **Protocol version** `v: "1"` + op names | Additive ops only without major bump |
| Idempotent **actions** | **Python** `@ch.on(idempotent=True)` + idempotency keys | Protects *server* re-POST; does **not** auto-dedupe client `bridge.call` |
| Idempotent **mount** | **JS** | Remount destroys previous instance for same `id` |
| One **mount** at a time per `id` | **JS** | It lasts until `adapter.mount` and `handle.ready` (if any) resolve. Other ops for the `id` wait, and nothing else on the page does: the next op of the Result runs at once. A host removed meanwhile is destroyed then; after a failure the next scan retries |
| A **paint** around a mounted widget (`morph`, `swap`, a push; with or without Idiomorph) | **JS** | The adapter says whose the inside of the host is. With **`fills: true`** it is the library's: a host that comes back with the same `id`, package and tag stays the same element, with what the library built, its focus and scroll. HTML that the server paints inside it is not used. The server's attributes arrive, and a class or style that the library set stays; where both set the same style property, a changed `style` of the server wins. Changed props go once to `update(handle, props, true)`, equal ones not at all; without an `update` the widget is ended and mounted again. **Without the word** the inside is the server's: the widget is ended before the paint and mounted again after it, also with equal props. In both cases the next mount waits for an async `destroy` |
| `bridge.update` | **JS** | Also writes the merged props to the host, where any script can read them (no secrets in props). The next paint is compared with them. Paint the new props on the server too, or a later paint takes the widget back to the old ones |
| npm API drift | **You** (adapter + tests) | Pin `chart.js@x` in app; adapter is the anti-corruption layer |

### What is NOT enforced today

* Automatic sync of TypeScript types ↔ Python  
* Exactly-once `bridge.call` if the client double-applies ops (use action idempotency + careful UI)  
* Server-side knowledge that JS actually ran the method (ops are commands, not RPC with return values on the default path)

---

## Idempotency: two different ideas

1. **Channel actions** (`@ch.on(idempotent=True)`)  
   Same Intent + Idempotency-Key → same Result (server).  
   Use this so “Reset chart” button double-clicks don’t double-charge side effects **on the server**.

2. **Bridge ops**  
   Client applies ops in order.  
   - `bridge.mount` for same `id` → dispose old, mount new (stable handle replacement).  
   - `bridge.call` is **not** automatically idempotent; calling `resetZoom` twice runs twice (usually fine).  
   - If a call is dangerous, gate it in the **Python action** (auth + idempotency), not in the adapter.

---

## Recommended stability pattern

```python
# startup — single source of method names (Python side)
CHART = "chart.js"
ch.bridge.register(CHART, methods=("resetZoom", "update", "destroy"))

# action
@ch.on(idempotent=True)
def reset_chart():
    return ch.done(*ch.bridge.call("main-chart", "resetZoom", package=CHART))
```

```js
// adapter — single source of method names (JS side)
uxBridge.register("chart.js", {
  fills: true, // mount fills the host itself, so a paint around it keeps what is in it
  mount(el, props) { return new Chart(el, props); },
  update(chart, props) { /* ... */ },
  call(chart, method, args) {
    if (method === "resetZoom" && chart.resetZoom) return chart.resetZoom(...args);
    if (typeof chart[method] === "function") return chart[method].apply(chart, args || []);
    throw new Error("unknown method " + method);
  },
  destroy(chart) { chart.destroy();
  },
});
```

**`fills: true` or not?** Write it if your `mount` builds the whole inside of the host, as most
libraries do: a paint then leaves the widget alone. Leave it out if you only add to what the server
painted, such as an overlay on a card: the bridge cannot tell your elements from the server's, so it
ends the widget before each paint around it and mounts it again on the new content.

- `destroy` leaves the host element itself in the page: the paint may be for that element.
- A kept widget keeps what the visitor typed, also when a paint is for another signed-in user. If that
  must not stay, give the host another `id` for each user, or load the page anew after a sign-in.

### Events: what the visitor does in the widget

The third argument of `mount` runs an action, as a button does:

```js
mount(el, props, emit) {
  return new Sortable(el, { onEnd() { emit("change", { order: ids(el) }); } });
}
```

The control for it is a hidden input next to the host, never inside it, with the attributes of a button:

```python
ch.bridge.register("sortablejs", methods=("update",), events=("change",))
attrs = ch.bridge.event_attrs("tasks", "change", bind(self.reorder), package="sortablejs")
# <div data-channel-bridge-id="tasks" ...></div> <input {attrs}>

@action
def reorder(self, order: list[str]):
    if sorted(order) != sorted(self.ids):  # it comes from the browser
        raise ValueError("Unknown task")
```

- **The values are user input.** They arrive as unsigned arguments with the names that the adapter gives
  them. The Cap covers the action and its signed arguments, which no value can replace. The same checks
  and limits apply as for a form, so a list has at most 500 entries. Send texts, numbers, bools and lists of them.
- **The last value wins.** One call at a time for each event. What comes meanwhile replaces what waits.
  Until the last answer is here, paints and `bridge.update` do not change the widget.
- **After the last answer the server is right.** If it paints, it brings its props to the widget, also if it
  refused. A push that came before it does not, and its props
  count as seen: the widget follows again when they change the next time. A refusal without a paint takes the widget back to the props on its host. An accepted answer
  without a paint leaves it as it is.
- **No echo.** `emit` does nothing during `mount`, `update` and `call`, until the promise that they return
  ends, and nothing after `destroy`. If your library reports a change later than that, set the value silently.
- Emit at the end: when the item is dropped, not for each pixel.
- `data-channel-on` does not apply to an event.
- An event without a control does nothing. Text next to the widget is not sent and stays as typed.

**Keep method strings identical** in:
1. `ch.bridge.register(..., methods=(...))`  
2. adapter `call` switch / allowlist  
3. any TypeScript types you maintain in the app  

Optional later: generate both from one `contract.json` in `packages/@ux-channel/adapter-chartjs`.

---

## A package with bridges

It needs no Channel to register its adapter and to build the attributes:

```python
from ux_channel.bridge import BridgePlane

bridge = BridgePlane()
bridge.register("my-lib", events=("change",))
bridge.mount_spec("tasks", package="my-lib", props={...}).attrs
bridge.event_attrs("tasks", "change", control, package="my-lib")
```

## Mental model

```text
Python  ──commands (JSON ops)──►  ux-bridge  ──►  npm adapter  ──►  library
         not function handles      string names     your code        Chart.js etc.
```

Channels (HTTP/SSE/WS) carry **Result.success / Result.ops**. They do not open a bidirectional Python↔JS method channel with shared identity. That is intentional: simple, cacheable, SSR-friendly, and boring under load.

---

## Related

* [NPM.md](NPM.md) — where packages live  
* [BRIDGE_STRATEGY.md](BRIDGE_STRATEGY.md) — widgets vs media  
* [PLACEMENT.md](../start/PLACEMENT.md) — data not HTML  
