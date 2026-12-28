- **Security:** the session recorder (`attach_enhance(ch, record=True)`) no longer keeps Caps and other secrets, and
  with `trace_capture_payloads=False` it keeps only names. The trace no longer keeps a Cap that is inside a text.
