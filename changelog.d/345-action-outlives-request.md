- A request that is cancelled while its action runs ends at once, and the action is finished in a task of its own.
  A middleware whose time limit raises out of `call_next` no longer keeps a CPU core busy until the action or a
  store ends. A shutdown waits up to 3 seconds for such actions and logs how many still run.
- What an app ties to the request, such as a database session from a FastAPI dependency, can be closed while a sync
  action of a cancelled request still uses it: open it in the action.
- A ContextVar that a handler sets no longer reaches the code that called `async_dispatch`.
