- **Fixed:** when the server refuses the `change` of a radio button, a checkbox or a select, or its action fails, the
  field goes back to what the server has. Before, the page kept the new choice, and choosing it again sent nothing.
  After a time limit or a lost connection the choice stays, because it may have been saved.
  See [Live fields](python/docs/client/JS_RUNTIME.md#live-fields).
- After a lost connection the notice says that the action may be done all the same, and no longer shows the text of the browser.
