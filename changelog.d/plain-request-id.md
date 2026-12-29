- **Security:** A `request_id` from the caller is kept only if it is a string of ASCII letters, digits and `-_.:`, up to
  128. Any other, also a number, is replaced by a new one. A longer one was cut before, and a cut token is not
  recognised as one in the trace.
