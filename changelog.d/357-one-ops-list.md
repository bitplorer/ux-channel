- **Every check of the ops reads them in one place.** The href check, the HTML policy, the limits and the negotiation, for
  actions, pushes and streams, now see the same ops. `ops` must be a list or a tuple, also inside a `timer.set` or a `seq`,
  and an op a mapping or an object with `to_dict()`. Anything else, such as a generator, is refused: `Result(...)`, a push
  and a stream raise `TypeError`, an action answers with `internal` and the log says `bad_ops`. Before, some of these
  were sent unchecked or came out empty.
