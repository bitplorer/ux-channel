- **Every check of the ops reads them in one place.** The href check, the HTML policy, the limits and the negotiation, for
  actions, pushes and streams, now see the same ops, and see an op's name as it is sent. `ops` must be a list or a tuple,
  also inside a `timer.set` or a `seq`, and an op a mapping or an object with `to_dict()`. Anything else is refused: a push
  and a stream raise `TypeError`, an action answers with `internal` and the log says `bad_ops`. An action may still
  return a generator as its `ops`. Before, some of these were sent unchecked or came out empty.
