- **Breaking:** `__` and `_dot_` in a `data_*`, `aria_*` or `hx_*` keyword are `:` and `.`, as in ux-dom: `data_a__b` is
  `data-a:b`, and `hx_on_shown_dot_bs_dot_modal` is `hx-on:shown.bs.modal`. A name with dashes stays as it is, also through
  `as_ux_dom()` (#423).
