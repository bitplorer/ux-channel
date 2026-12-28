- **Security:** an after-hook that raises no longer stops the later ones, such as the audit log, and no longer turns
  the answer of an action that ran into a 500, after which the visitor would do it again. The error is logged as
  `after_hook_failed` with the name of the hook, and the caller gets the Result. A hook that raised to keep a Result
  from the caller must now return `Result.failure(...)`.
