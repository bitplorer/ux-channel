- The ops inside a `timer.set`, `seq` or `invoke` count for `max_ops` and `max_html_bytes`, and a client gets none that
  it did not name in its hello (#328). Before, only the ops at the top level were counted and checked.
