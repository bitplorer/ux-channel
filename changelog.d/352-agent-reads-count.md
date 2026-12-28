- `resources/read` counts as a call in the budget of an agent (`max_calls_per_session`, `max_calls_per_minute`). Over
  the budget it is refused and nothing is painted. If your agents read a lot, set the numbers higher.
- Regions that agents read are painted in threads of their own, so slow ones do not hold up the actions of visitors.
- `POST /mcp/session` over the budget: `429` with `Retry-After` for `max_calls_per_minute`, and now `403` for
  `max_calls_per_session`.
