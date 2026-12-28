- **Security:** the log of `@ch.on(..., audit=True)` holds actions that failed or were cancelled too. Each record has a
  `status`: `ok`, `failed` or `cancelled`. Before, an action that raised left no record, and a returned `Result.failure`
  looked like a success. An `emit` of your own gets `status=` as one more keyword; who counts records as successes must
  look at it.
