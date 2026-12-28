<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# Regions — uxchannel 0.1

A **region** is a morphable DOM slot identified by `data-channel-id`.

What it returns is raw HTML: escape every value that a client can choose, with `esc` from
`ux_channel.render`. An action's text arguments are such values, also when its Cap leaves them out.

## Function style

```python
@ch.region
def cart_badge(ctx):
    n = ch.draft.get("n", 0)
    return f'<span data-channel-id="cart_badge">Cart ({n})</span>'

@ch.on(refresh=[cart_badge])
def add(product_id: str = "sku"):
    ch.draft.change("n", lambda n: (n or 0) + 1, default=0)
    return ch.done(notice=f"Added {product_id}")
```

## Class style

```python
class CartBadge(Region):
    def render(self, ctx):
        n = self.ch.draft.get("n", 0)
        return f'<span data-channel-id="{self.uid}">Cart ({n})</span>'

    @Region.action
    def add(self, product_id: str = "sku"):
        with self.ch.draft.edit("n", default=0) as s:
            s.value += 1

badge = ch.use(CartBadge)
# actions: cart.badge.add  (uid.method)
# paint: badge() or badge.html(**scope) or ch.html(badge)
```

## Refresh behavior

- `ch.done(refresh=[…])` / decorator `refresh=` re-runs loaders and emits morph ops.
- `render` runs in a thread, after a sync and after an async action, and has no running event
  loop. It must be a plain `def`. Two threads can paint one region at the same time,
  so keep nothing of a visitor on `self` there.
- `render` must not call an action that pushes its own region: each push would ask for the next.
- What you call yourself in an `async def` action, such as `ch.done(refresh=[…])` or
  `ch.live.publish(…)`, paints right there, on the event loop. Return `None` or a text and use
  the decorator's `refresh=`, or `await asyncio.to_thread(ch.refresh, "cart")`, if `render` waits
  for a store or a database.
- Pushes of `broadcast=` for one topic go out in the order of their state, per worker: the last
  one shows the newest.
- A bare `ch.done()` uses the decorator's `refresh=` only in the handler itself. In
  another task or thread (`gather`, `create_task`, `to_thread`) it refreshes nothing:
  wait for the work, then `return ch.done()` in the handler.
- Once a dispatch has ended, nothing copied from it carries identity: no Cap, principal,
  request or session. A task that outlives its action names the caller itself:
  `async_dispatch(intent, principal=...)`. Without it, the call has no principal.
- A worker that serves several callers must start with an empty context. Otherwise it acts
  as the caller that started it, with that caller's `st.session`, until that call ends:

  ```python
  asyncio.create_task(work(), context=contextvars.Context())
  # in work(), for each job:
  ch.done(refresh=[cart_badge], principal=job.principal, scope=job.scope)
  ```

- **Unknown** region uids are skipped (warning).
- **Paint exceptions** on one region are skipped so other regions still update.

## Scope

```python
ch.html(badge, order_id="ord-1")
badge(order_id="ord-1")  # __call__ → html(**scope)
```

`ctx.scope` inside `render` holds those keys (plus principal-derived ids when present).

In an `@ch.on` action and the regions it refreshes, `ctx.scope` holds only the principal's id,
`roles` and `*_id` claims (`tenant_id`, …). The action's Intent args are untrusted client data in
`ctx.args` (deeply read-only); they never enter `ctx.scope`. To refresh a region for an arg, pass it
explicitly: `ch.done(refresh=[cart], scope={"cart_id": cart_id})`.

## Not regions

npm chart hosts use **bridges** (`mount_html`, `bridge_*` ops). See [PLUGINS.md](../bridges/PLUGINS.md).
