- **Breaking:** `observability_after_hook` takes the registry first: `observability_after_hook(reg, metrics=m)`. All names that are
  not registered count under one label, `unregistered` (#425).
- After-hooks, and with them the intent log, get an action name and a request id of at most 128 characters. The intent log
  keeps the names of up to 50 arguments (#425).
- `InMemoryMetrics` keeps the last 1000 values of a timing, and the presence of a topic that nobody is on is forgotten (#425).
