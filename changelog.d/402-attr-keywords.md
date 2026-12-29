- **Breaking:** every function that writes attributes names them as `ch.ui.set_attr` and ux-dom do (#402):
  `ch.wrap("Box:root", html, class_="box")` gives `class`, no longer `class_`. The same for `for_`, `data_x` and
  `aria_label`, and for `ch.control(extra=...)`, `ControlAttrs`, `action_attrs`, `button`, `form_open`, the helpers
  in `render/kit.py`, `morph_ir.elem` and `region`, and `mount_attrs` of the bridge presets.
- **Breaking:** these functions raise `ValueError` for a name that HTML cannot have (with a space, a quote, `<`, `>`,
  `=` or `/`) and for an attribute given twice, such as `class_name=` with `class_=`, or `data-channel-cap` in the
  `extra` of a control that has its Cap (#402).
