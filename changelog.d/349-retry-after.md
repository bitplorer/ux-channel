- `Retry-After` is rounded up, so a client that waits exactly that long is not too early. A `retry_after` that is
  not a finite number counts as none: a 429 then says 5 seconds.
