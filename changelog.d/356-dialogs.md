- **An open dialog of the server is a modal one in the browser.** `<dialog open data-channel-modal="id-of-the-close-control">`:
  Escape closes the top one and tells the server once, Tab stays inside, and the focus goes back to the control that opened
  it. If the server cannot be told, the dialog is open again with its text. Toasts show above it.
  See [Dialogs](python/docs/client/JS_RUNTIME.md#dialogs).
- `components.Modal` paints such a `<dialog>`. `close_on_backdrop` now works; `Confirm` does not close on the backdrop, and
  two of them no longer share one close action. `open(notice=…)` shows its notice.
- `components.Confirm` can ask: its question raised an error before.
