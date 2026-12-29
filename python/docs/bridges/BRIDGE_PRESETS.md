<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# Bridge presets — factory default + contract-driven props

## Application

```python
charts = ChartBridge(ch)
rev = charts("revenue", values=[12, 19], kind="bar")
return rev.commit(values=[4, 9, 14])
```

Generated presets use the **same** shape; kwargs come from **`contract.json` → `mount_props`**.

## Where do parameters come from?

```text
npm package real API
        ↓  (catalog or hand-edited)
contract.json  mount_props.properties
        ↓  codegen
preset.py  MOUNT_PROP_KEYS + docs + widgets('id', type=…, options=…)
```

We **do not invent** `css=` (or any field) unless it appears in `mount_props`.

| Package | Example mount_props (real fields) |
|---------|-------------------------------------|
| chart.js | `type`, `data` / `labels` / `datasets`, `options`, `title` |
| leaflet | `center`, `zoom`, `layers`, `options` |
| codemirror | `value`, `language`, `theme`, `extensions` |

Chart.js has **no** top-level `css` prop. Styling it supports goes under **`options`** (plugins, layout, …). That is why codegen exposes `options`, not a fake `css=`.

## Host element styling (ux-dom)

Classes / CSS variables on the **wrapper** are ux-dom’s job:

```python
spec = rev.mount_spec()
# host: Div(className="h-80", style="…", **spec.attrs_py)
```

Optional low-level Placement helpers on `ch.bridge.mount_spec(..., class_name=, style=)` exist for demos — they are **not** package props.

## Extend props for a package

Edit `bridges/<name>/contract.json`:

```json
"mount_props": {
  "type": "object",
  "properties": {
    "options": { "type": "object", "description": "Chart.js options" },
    "plugins": { "type": "array", "description": "if your adapter maps it" }
  }
}
```

Re-run or regenerate preset so `MOUNT_PROP_KEYS` / docs update.

## Commands

```bash
uxchannel bridge catalog
uxchannel bridge preset chartjs --out bridges
uxchannel create-app myapp --bridge chartjs
uxchannel bridge preset my-lib --npm my-lib   # not in the catalog: --npm is required
```

The generated `package.json` names an npm dependency only when the scaffolder knows it: the catalog entry's npm name, or the one you pass with `--npm`. A name outside the catalog without `--npm` fails with `bridge.npm_unknown`. No adapter JS is written for a package an ux-channel script already registers, because a generic adapter loaded after it would replace the real one: `builtins.js` (`builtin/*`), `sparkline.js` (`sparkline`) and `widgets.js` (leaflet, codemirror, tom-select, flatpickr, sortablejs, swiper, mermaid, quill, lottie-web). The preset README names the script to load. To write your own adapter for one of those libraries, generate it under another name: `uxchannel bridge preset my-map --npm leaflet`. For a shipped adapter, options it would ignore are refused: `--import-name`, `--global-name` and an `--npm` that names another library fail with `bridge.shipped_options` (`--npm leaflet@1.9.4` on `leaflet` is fine). The builtin presets (confetti, particles, aurora, countup, spotlight) have no npm dependency, so any `--npm` on them fails with `bridge.builtin_npm`.

`--npm` takes `name[/subpath][@version]`, scoped or not: `@acme/widget`, `chart.js/auto`, `my-lib@^1.2.0`. The version is one version, range or tag; without one, a catalog preset gets the major version its adapter works with (`codemirror` `^5.65.16`, `chart.js` `^4.6.4`). Anything else fails with `bridge.unsafe_name`. The `chartjs` adapter draws on a canvas it creates; `labels`, `datasets` and `title` are shortcuts into the Chart.js `data` and `options`. Any preset name in the `builtin/` namespace (any case) is reserved for `builtins.js` and fails with `bridge.builtin_reserved`, whatever flags are passed.

Names, methods, `--import-name` and `--global-name` are written into JS and Python source, so one with a quote, whitespace, `*` or other code characters fails with `bridge.unsafe_name`. `create-app --bridge` checks every name before it writes any file.


## Methods: names + parameters from contract

| Contract field | Codegen |
|----------------|---------|
| `methods.setView.args` | `def set_view(self, center, zoom=None)` |
| method name camelCase | Python snake_case |
| `w.set_view(...)` | `ch.done` Result + `bridge.call` |
| `w.set_view_ops(...)` | ops list only |

```bash
# enrich args (then re-run preset, or edit contract.json)
uxchannel bridge add-method leaflet setView --arg center:array:required --arg zoom:number
uxchannel bridge preset leaflet --out bridges --force
```

```python
w = LeafletBridge(ch)("map1", center=[28.6, 77.2], zoom=12)
return w.set_view([28.7, 77.1], 14)   # args from contract
```

Generic escape: `w.call("setView", center, zoom)` / `w.commit_call(...)`.

## First-party builtin islands

Self-contained adapters in ``/ux-channel/static/adapters/builtins.js`` (after ``ux-bridge.js``).

| Bridge | Package | Effect |
|--------|---------|--------|
| `ConfettiBridge` | `builtin/confetti` | Celebration bursts / cannon / rain |
| `ParticlesBridge` | `builtin/particles` | Interactive particle field |
| `AuroraBridge` | `builtin/aurora` | Mesh gradient / aurora background |
| `CountUpBridge` | `builtin/countup` | Animated metrics |
| `SpotlightBridge` | `builtin/spotlight` | Pointer glass spotlight |
| `LottieBridge` | `lottie-web` | Lottie JSON (widgets.js CDN fallback) |

```python
from ux_channel.bridges import ConfettiBridge, CountUpBridge, ParticlesBridge, AuroraBridge
from ux_channel.render.kit import builtins_script_tags

confetti = ConfettiBridge(ch)
return confetti("win", theme="neon").burst()

metrics = CountUpBridge(ch)
return metrics("mrr", value=12840, prefix="$").commit(value=14200)
```

Demo host scripts: ``builtins_script_tags()``. Example: ``examples/fx_showcase``.

## Vendor-widget islands

Imperative islands only — **not** a design-system replacement. Host chrome stays in the host.

| Bridge | Package | Adapter | Use |
|--------|---------|---------|-----|
| `LeafletBridge` | leaflet | widgets.js | Maps |
| `CodeMirrorBridge` | codemirror | widgets.js | Code editors |
| `SelectBridge` | tom-select | widgets.js | Searchable select |
| `DatePickerBridge` | flatpickr | widgets.js | Dates |
| `SortableBridge` | sortablejs | widgets.js | Drag-and-drop lists |
| `SwiperBridge` | swiper | widgets.js | Carousels |
| `MermaidBridge` | mermaid | widgets.js | Diagrams |
| `QuillBridge` | quill | widgets.js | Rich text |
| `GenericBridge` | *any* | your adapter | Escape hatch |

```python
from ux_channel.bridges import LeafletBridge, SelectBridge, GenericBridge
from ux_channel.render.kit import bridge_script_tags

maps = LeafletBridge(ch)
hq = maps("hq", center=[28.6, 77.2], zoom=11)
# host: Div(**hq.mount_attrs(class_name="h-80 rounded-xl overflow-hidden"))

widgets = GenericBridge(ch, package="my-lib", methods=("update", "destroy"))
return widgets("x", theme="dark").commit(theme="light")
```

### Text and HTML

A value is shown as text. To pass markup, say so with `html`:

| Widget | Text | Markup |
|--------|------|--------|
| Sortable item | `{"id": "a", "label": "A & B"}` | `{"id": "a", "html": "<b>A</b>"}` |
| Swiper slide | `"A & B"` | `{"html": "<b>A</b>"}` |
| Leaflet popup, `attribution` | `"A & B"` | `{"html": "<b>A</b>"}` |
| Quill | `setText` | `html`, `set_html(...)` |

**`html` must never hold text of a visitor that is not escaped.** A value of a visitor must be a string: check its type, or a dict from their JSON counts as markup. The browser takes out of `html` what `morph_html_policy="strict"` takes out of a morph, whatever the policy of the app is: handlers, dangerous URLs, `script`, `iframe`, `object` and so on. It needs `ux-channel.js` for that and shows nothing without it. Your own adapter does the same with `uxChannel.strictHtml(html, element)`; `null` means that all of it is refused.

Mermaid always runs at its `strict` level. A label can still show simple markup, such as an image.

A Lottie animation is data only: its expressions do not run, and fonts by address (`fPath`) are not loaded. The build that `widgets.js` loads by itself has no expressions and no effects and draws svg only. If the page brings its own lottie-web, take a `lottie_light` build when visitors can write HTML: the full one also plays, when it loads, every element with the class `lottie` or `bodymovin`.

Scripts: ``bridge_script_tags()`` (ux-bridge + builtins + widgets), or ``widgets_script_tags()`` / ``builtins_script_tags()``.
