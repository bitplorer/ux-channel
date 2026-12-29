- **Breaking:** `ch.wrap`, `button`, `form_open`, the helpers in `render/kit.py`, `morph_ir`, `mount_attrs` of the bridge
  presets, and `extra` of `ch.control` and `ch.body_attrs` read a value as `ch.ui.set_attr` does (#407).
  `hidden=False` and `title=None` leave the attribute out; they wrote `hidden="False"`, which hides the box, and
  `title="None"`. `disabled=True` is there without a text. Where a word for "off" has a meaning, it is written:
  `aria_expanded=False` gives `"false"`, `autocomplete=False` gives `"off"`, `translate=False` gives `"no"`. A list or a
  dict is left out: write its text yourself, for example with `json.dumps`.
- **Breaking:** `ch.wrap` escapes a `mark_safe` text in an attribute like any other, and `ch.body_attrs(extra=...)`
  refuses an invalid name and an attribute that is there already (#407).
- `hx_on_click` is written `hx-on:click`, and `hx_on__after_request` is `hx-on::after-request`, as in ux-dom.
  `hx_on_htmx__after_request` is `hx-on:htmx:after-request`; it was a name that htmx never runs (#407).
