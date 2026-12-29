- **Security, breaking:** `GET /version` asks for the `trace_token`, as `/metrics` does. `GET /ready` stays open and answers only
  `ok` and `status`, with 200 or 503; the version and which protections are on come with the token (#400).
