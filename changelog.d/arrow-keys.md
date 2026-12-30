- **The arrow keys work in a menu, a menubar, tabs, a list and a toolbar.** `<div role="menu" data-channel-keys>`: arrows,
  Home, End and a first letter move the focus, a menu that the visitor opened gets it, and the control that opened
  the menu gets it back. Down on the control of a closed menu opens it. Moving between items sends no request. The focus stays on its item when the server paints.
  See [Arrow keys](python/docs/client/JS_RUNTIME.md#arrow-keys).
- **Fixed:** a dialog that an item of a menu opened gives the focus back to the control of that menu.
- The `strict` HTML policy also takes the `name` or `id` from an element that is called `focus` or `click`, as for the
  other names that would stand in for a member of a form.
