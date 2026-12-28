- An action with `once=True` that refuses values (error code `validation`) no longer leaves the visitor with a used
  Cap. The answer has a new one in `meta.once_cap` and the client puts it on the control, without a repaint. Refuse
  values before you change anything: the corrected call runs the action again.
