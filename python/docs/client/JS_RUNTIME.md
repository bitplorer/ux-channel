<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# JS runtime load order & multi-script behaviour

## Scripts (stock)

| Script | Global | Role |
|--------|--------|------|
| `ux-channel.js` | `uxChannel` | Intent POST, morph, CSRF header, Signal→Intent (`data-channel-on`) |
| `ux-bridge.js` | `uxBridge` | Island registry (`register` / `apply` / `scan`) |
| `adapters/builtins.js` | (registers `builtin/*`) | first-party islands: confetti, particles, aurora, countup, spotlight |
| `adapters/widgets.js` | (registers vendor names) | leaflet, codemirror, quill, lottie-web, … |
| `ux-inspector.js` | `uidInspector` | Dev dock (optional) |
| `ux-webrtc.js` | `UxWebRTC` | RTC join helpers |
| `ux-sfu-livekit.js` | `UidMedia` | Optional SFU |

Recommended order (as in `demo_scripts` + adapters)::

```text
ux-channel.js → ux-bridge.js → ux-inspector? → ux-webrtc?
              → adapters/builtins.js → adapters/widgets.js
```

## Intended multi-load behaviour

| Situation | Intended | Notes |
|-----------|----------|-------|
| All scripts once, correct order | Mount islands, single click handler | Happy path |
| Second `ux-channel.js` | **No-op** (warn) | Avoids double Intent posts |
| Second `ux-bridge.js` | **No-op** (warn) | Preserves adapters + instances |
| Re-include `builtins` / `widgets` | Re-register packages | Safe overwrite by name |
| Pack **before** `ux-bridge` | Warn + return; page stays up | Load bridge first, then the pack again |
| Multiple bridge hosts | Independent `instances[id]` | Different `data-channel-bridge-id` |
| Morph / swap around a mounted host | Same id, package and tag: the widget stays | [What stays](../bridges/BRIDGE_CONTRACT.md); a browser without `moveBefore` takes the element out for a moment, so its field says `blur` and an iframe in it loads again |
| Remove host | `reaperBridges()` destroys orphans | Does **not** wipe unrelated DOM |
| Static siblings next to morph targets | Untouched | Only `data-channel-id` / bridge hosts change |

## HTML from your own script

`uxChannel.guardedHtml(html, element)` returns the HTML as the client would insert it, without the attributes that it refuses. It returns `null` if it refuses all of it: test for that, and leave the page as it is, because `innerHTML = null` empties the element. The console says what was refused. Pass the element whose `innerHTML` you set, because the same HTML gives other elements in a `div`, a `tbody` and an `svg`. Without an element it is checked as the content of a `template`.

`uxChannel.applyResult({ ok: true, ops: [...] }, { keepTyped: true })` paints HTML that no action asked for, such as a page that your script has loaded again. A field in a `morph` that the visitor has changed keeps its state, of whatever kind it is. A field that was not touched shows what the server painted. A file input and a hidden one are not kept. The client does the same by itself after a lost connection. Without the option the HTML of the server wins.

- **A changed field is not kept when its form may show another record now**, for example with another painted value in a field beside it, or with a hidden input that a widget has changed. The page then says that the last change was not kept.
- **A changed field that is gone is dropped.** The console names it, never its value.
- **Typed text stays in the page:** it goes into no attribute, storage, URL or request.

## Side effects that are **not** bugs

* Inspector wraps `postIntent` / bridge apply for the dock.
* WebRTC `bootAuto` only runs if `data-channel-webrtc-auto` is on `<body>`.
* widgets.js may pull CDN CSS/JS **on first mount** of that package (leaflet, quill, …) — network errors there do not break the channel. Each file is an exact version with its hash, and the browser refuses any other content.
* Confetti/particles append canvases **inside** their host only.
* Spotlight overlay is a pack-private `.ux-spotlight` child — not a `data-channel-*` attribute.

## Side effects that **were** bugs (fixed in 0.1)

1. **Double `<script ux-channel>`** bound click twice → 2× actions.
   Guard: `__UX_CHANNEL_RUNTIME_LOADED__`.
2. **Double `ux-bridge`** wiped the adapter registry.
   Guard: skip re-init if `uxBridge.register` exists.
3. **Defer order race**: channel `scan()` ran before packs registered → empty instances.
   Fix: `register` mounts the hosts that wait for its package, however late its script comes. An adapter does not call `scan`.
4. **Raw `as_dict()` in HTML** broke `data-channel-args` → 401.
   Use `str(control)` / escaped attrs.



## Signal → Intent

Human signals become the same sealed Intent path as a click. There is **no**
client dual-bind store and **no** per-gesture attribute family.

### Interaction triad

| Attr | Role | Default |
|------|------|---------|
| `data-channel-action` | **WHAT** Intent (required on controls) | — |
| `data-channel-on` | **WHEN** (space-separated grammar) | `click`; inherits leaf signals from ancestors |
| `data-channel-target` | **WHERE** client morph hint | optional; inherits; server `morph` ops win |

Seal surface (not majors): `data-channel-args`, `data-channel-cap`,
`data-channel-idempotency`.

`ch.control` also writes `data-channel-uploads` when the action takes files, see
[Files in a form](#files-in-a-form).

### `data-channel-on` grammar

```
entry     := signal | modifier
signal    := click | change | input | blur | longpress
           | swipe.left | swipe.right | swipe.up | swipe.down
           | swipe.horizontal | swipe.vertical   (synthesizers)
modifier  := delay:ms | threshold:px | throttle:ms | once
opt-out   := none | off
```

Modifiers bind to the **preceding** signal:

```html
<button data-channel-action="save">Save</button>
<!-- default on = click -->

<input name="q"
       data-channel-action="search.query"
       data-channel-on="input delay:200">

<div data-channel-on="swipe.horizontal threshold:48">
  <button data-channel-action="carousel.next"
          data-channel-on="click swipe.left">Next</button>
</div>
```

Defaults when a modifier is omitted: `input` → `delay:300`; `change` → `delay:180`;
`longpress` → `delay:520`; swipe synthesizer → `threshold:48`.

A long press runs while the finger is still down. The click that the same press or a swipe
sends at its end does nothing, however late it comes. Every other click and key counts.

### Value path

1. Typing lives in the DOM.
2. On signal, closest form → `Intent.form`. A named control (input/textarea/select)
   writes its live value into `Intent.form` too — never into `Intent.args`.
   Cap hashes `data-channel-args` only.
3. Server state is authority; **morph** writes canonical HTML.

Implements: `static/ux-channel.js`

### Live fields

`input` / `change` on the same control are latest-wins: a later signal
aborts the in-flight fetch (the `AbortController` already on
`postIntent`). The replaced Result does not morph and does not toast.
A `blur` that
comes while the call of the field runs waits for its answer, also for an error, and then
sends the newest text, unless that call already had it.
A paint that replaces the field is no `blur`. Only if the field holds text that no request
has taken yet, the text goes out before the field is gone.
`delay:` is still the debounce before the first fire.

Text that still waits for its `delay:` goes out at once, and only once, when the
visitor presses Enter, leaves the field, submits a form, uses another control, or
leaves the page. An action waits for the answers of the live fields in its
component (nearest `data-channel-id`, else the page), so the server gets the text
first. The calls of live fields use `keepalive` and survive leaving the page, up
to 60 KB for all that run at once; what is over that can be lost there.

Give live fields an `id`. Without one the client tells them apart by region,
`name`, action and args, so two rows that differ only in a hidden field share one
wait and only the last text is sent.



**A refused choice goes back.** If the server refuses the `change` or `input` call of a checkbox, a
select or a radio button, or its action fails, the field shows again what the server last painted or
accepted; for a radio button the whole group does. So the visitor can choose it once more. These stay
as they are:

- text, and the choices of a form that a button submits;
- in a form that itself sends on `change`, after a `validation` error: the fields that `error.fields` does not name;
- a field that the visitor has changed again since;
- a choice of which nobody knows whether it was saved: after a time limit, a lost connection or a 5xx
  that is not from ux-channel. The notice then says to check first. The same goes for a refused choice
  after such a one, or after one that a quicker second choice replaced.

### Two submits of one control

A click, swipe, longpress or form submit that comes while an earlier one of the same
control still runs:

- **with the same form values** is a double click and is dropped;
- **with other values** is kept as it was at that moment. It goes out after the answer,
  in order, with the Cap that the answer painted. Up to five wait. A sixth is not sent,
  and its text stays in the field.

For 280 ms after the answer (`SIGNAL_COOLDOWN_MS`) a second click is dropped too, unless
the visitor changed a field of the form after the request left, or the answer was a
refusal and the form has other values now. A second click is one on the same control: the
same `id`, or without one the same action and args in the same region. Another option or
another row is another control and is sent, however fast it comes. And no other key came in
between; the pointer, Enter and space count as one here, and Ctrl, Shift, Alt and Meta do not count.
Escape that closes a menu and an arrow key that opens it again are two presses, both on the control of
that menu.

An answer can put another row under the pointer. If the pointer is still in the box of the first
control, a second click of these 280 ms with the same action belongs to that control. It is
dropped, with or without an `id`, and the visitor reads that only the first click counted.

An answer can also give the focus to something else: the first item of the menu that it opened,
a button of a dialog, the target of a `focus` op. A second Enter or space of these 280 ms then
does nothing there, whatever the action is, and the visitor reads the same. Here the time starts
when the answer arrives, and again when all of it is applied. A button that keeps its `id` and gets
another action, such as play and then pause, is another control too. So is what a checkbox with
`data-channel-on="change"` opens, but the same checkbox pressed twice is two choices.

The rule holds for a link, a checkbox, a button without an action and Enter in a form without
one: the default of the event is prevented. A `click` listener of your own on such an element
still runs, so look at `event.defaultPrevented` if you add one to the document. The key counts
again as soon as the visitor presses any other key or the pointer, or changes a field of the
form. The first press must have been a key: after a mouse click that opens a menu, the first
Enter chooses. A `click()` of a script is no key press, also while a key is down. Only a click
or a submit is dropped, never the event of a widget or the text of a field that is left.

A press counts from where and when it goes down. Mouse, finger or space held past the end of
the 280 ms is still a press of these 280 ms. One that went down before the answer belongs to the
first control too.

A click without a pointer or a key before it always counts for its own control. That is a
`click()` of a script, and how some assistive technology activates a control. So if the next
row takes the place of a deleted one, a double activation of this kind deletes both: let the
visitor confirm what cannot be taken back.

A held Enter is one press: its repeats press no control and submit no form that has one.

**An answer does not overwrite a field that the visitor changed after its request left.**
This needs no mark and holds for text, checkbox, radio and select, on `morph` and `swap`.
A push, from another visitor or your own `broadcast=`, still paints the field. Use
`data-ux-keep-value` there.

**A text never moves to another record.** A waiting submit is sent, and a changed field is
kept, only if the page still shows the same thing:

- the control, or the controls of the form, have the same action and the same args;
- if one of them has no args, the form has the same fields, and the server painted in each what it had
  painted before or what the request sent.

Otherwise the server's page wins, and the visitor reads that the entry was not sent or the
change not kept (`channel:error` with the code `stale`). So put the id of the record into
the args of its control. Two records without args, whose forms show the same values,
cannot be told apart. If the args hold a revision number, a second quick save is not sent.

**The browser checks a form first,** such as `required` and `type="email"`, as it does without
the script: nothing is sent, and the browser shows what is wrong at the first wrong field. This
is the same for a click, for Enter, for an action on the form and for one on its submit button.
`novalidate` on the form or `formnovalidate` on the button turns it off. A `type="button"` is not
checked, so use it for "Cancel" or "Add a row". A `<button>` without a `type` is a submit button.
A wrong field in a closed part of the page, such as a hidden tab, stops the call too, and the
browser can show nothing. Chrome writes the name of the field to the console. Give the button of
such a form `formnovalidate` and let the action check, or put only the open part on the page.
The server still decides: a call can come without this check.

**Enter in a form without a submit button:** if the form has no `action`, its method is
`get` and it holds a control with `data-channel-action`, the browser does not load the
page with the values in its address. With one control to click, Enter runs that one, also
when it deletes something: give such a form a `type="submit"` button for the main action.
With several nothing runs and the console says so: put `data-channel-action` on the form,
or give the main button `type="submit"`.

### Dialogs

```html
<dialog open id="ask" data-channel-modal="ask-no" aria-labelledby="ask-title">
  <h2 id="ask-title">Delete the board?</h2>
  <button id="ask-no" data-channel-action="ask.cancel" …>Keep it</button>
  <button data-channel-action="ask.confirm" …>Delete</button>
</dialog>
```

The server paints `open`. The client then shows the element with `showModal()`, and the
browser does the rest: Escape closes it, the page behind is inert, Tab stays inside,
`autofocus` works, and of two dialogs Escape closes the top one. Without the script it is
a plain dialog in the page that can be read.

- **`data-channel-modal` is the id of a control inside the dialog that closes it.** When the visitor
  closes it with Escape, the backdrop or a `<form method="dialog">`, the client clicks that
  control once, so that the server knows. Name the harmless one, never the one that deletes.
- **It is closed at once.** If the call fails or is refused, the dialog is open again with
  the text that was in it. An action that the visitor starts meanwhile waits for that answer, so the
  dialog can be opened again right away.
- **Give the dialog an `id`.** A paint that replaces it then keeps it modal, in its place
  above or below the others.
- **The backdrop closes it only with `closedby="any"`,** also in browsers that do not know
  the attribute. Leave it out for a question that needs an answer.
- **Focus goes back to the control that opened it.** If a paint replaced that control, it is
  found by its `id`, or by its action and args.
- **Toasts** are inside the top dialog while one is open: a screen reader does not read what
  is outside.
- **Style** the backdrop with `dialog::backdrop`. An animation of the way out needs
  `transition-behavior: allow-discrete` in your CSS, inside
  `@media (prefers-reduced-motion: no-preference)`. The client waits for none.

### Popovers

```html
<button id="menu-open" data-channel-action="menu.toggle" aria-controls="menu" aria-expanded="true" …>Menu</button>
<div id="menu" data-channel-popover="menu-open" style="position:absolute">…</div>
```

For a menu, a select or a card beside its opener. The server paints the open panel, and it
stays where your CSS has it. Escape closes the top one, a click outside each one that it is
outside of. The client then clicks the named control once and hides the panel at once. If the
call fails, the panel is there again.

- **`data-channel-popover` is the id of the control that closes it.** It is inside the panel, or
  it is the opener: then it has `aria-controls` with the panel's `id`, and `aria-expanded="true"`
  while the panel is open. Any other control is ignored with a warning, because HTML from a
  visitor could name one.
- **A click outside still does its own thing.** If it runs an action, that one waits for the
  answer of the closing call.
- **The opener opens it again right away.** A press on it before the answer of the closing call is made
  after that answer, once. Another key or a press elsewhere takes it back.
- **Focus** goes back to the opener after Escape. After a click outside it stays there.
- **An open dialog under it stays open** at the first Escape.
- **`role="tooltip"`** closes with Escape only.
- **Without the script** the opener or a visible button in the panel must close it.
- **The panel is not in the top layer.** A parent with `overflow: hidden` cuts it off, and a
  dialog that scrolls does too.

### Arrow keys

```html
<div role="tablist" data-channel-keys>
  <button role="tab" aria-selected="true" …>One</button>
  <button role="tab" …>Two</button>
</div>
```

`data-channel-keys` on a menu, a menubar, tabs, a list or a toolbar moves the focus between its
items. It has no value: the `role` says which items and which keys, as in the
[ARIA Authoring Practices](https://www.w3.org/WAI/ARIA/apg/patterns/). A menu inside a menubar or
a toolbar needs the attribute itself.

| `role` | Items | Arrows | At the end | A letter |
|---|---|---|---|---|
| `menu` | `menuitem`, `menuitemcheckbox`, `menuitemradio` | up, down | goes round | next item that starts with it |
| `menubar` | the same | left, right | goes round | the same |
| `listbox` | `option` | up, down | stops | the same |
| `tablist` | `tab` | left, right | goes round | – |
| `toolbar` | buttons, links, checkboxes | left, right | stops | – |

Home and End go to the first and the last item. `aria-orientation` turns the arrows, and with
`dir="rtl"` left and right change places.

- **Moving between items sends no request.** Only a click, Enter or Space on an item runs its action.
- **Down on the control of a closed menu or list opens it**, as Enter does, and up opens it at its last
  item. This is for a button, or an item of a menubar, with an action, `aria-haspopup="menu"` (or `listbox`)
  and `aria-expanded="false"`. It needs no `data-channel-keys` itself. A key that is held sends one request.
- **An opened menu or list gets the focus** if it is in a [popover](#popovers) and the visitor
  opened it with the control that has `aria-controls` and `aria-expanded="true"` for it: on the
  selected item, or the first.
  When it closes, the focus goes back to that control. A push moves it only while the
  focus is on that control.
- **Tab leaves**, and closes a menu or list that is itself the popover, as a click outside does. So
  do left and right in a menu of a menubar, which go on to the next menu without opening it. In a
  larger panel Tab goes to the rest of it, and the panel stays open.
- **Tab stops once per group**: at the selected item, or the first. The client sets `tabindex`
  for this after each paint. Do not write it yourself, or nobody gets to the other items without
  the script. A text field in a toolbar keeps its arrows and is a stop of its own.
- **After a paint** the focus is on the same item: the one with the same `id`, or else with the
  same action and args. If that is gone, it is on the item now in its place,
  or in the [text field](#a-text-field-with-its-list) of the list.
- **`aria-disabled="true"`**: the focus goes there, so that it is read out, but nothing chooses
  it. An item with `disabled` is left out.
- **Not part of this:** a menu inside a menu, `role="combobox"`, a tree and a date grid. For radio buttons take `<input type="radio">`, which has its keys from the browser.

#### A text field with its list

```html
<form role="search">
  <input type="search" name="q" autocomplete="off" aria-controls="hits"
         data-channel-action="shop.search" data-channel-on="input delay:300">
  <button type="submit" hidden data-channel-action="shop.take">Take the first</button>
</form>
<div role="listbox" id="hits" data-channel-keys> … </div>
```

- **Down goes from the text into the list** that the field names with `aria-controls`: to the selected
  option, or the first. That sends no request of its own; a search that still waits for its delay goes
  out, as whenever the field is left. A Tab goes there too.
- **Up on the first option goes back to the text.** So does a letter or Backspace, and it changes the
  text there. Space chooses, as in every list.
- If the option with the focus is gone after a paint, the focus goes to the field: the other hits are
  new to the visitor. So give each option an `id`, or its action and args. In a [popover](#popovers) that opens,
  the field gets the focus, not the list. A list that opens while somebody types leaves the focus in the text.
- **Enter in the field is a submit of its form.** Let the first submit button take the first hit, and
  find that hit on the server, for the text that comes with it. The page may still show the hits of
  an older text. A search that waits for its delay goes out first.
- **The field and the list are in the same component**, and only one field of it names the list.
- This is for one-line text fields. A password, a number, a date, a `<textarea>`, a field with `list=` and
  one that is `readonly` or `disabled` keep their arrows, and so does a text that is being composed.
- **Do not write `role="combobox"`.** It promises that the focus stays in the field. Without it
  `aria-expanded` is not allowed on the field.

A list that closes stands in a [popover](#popovers), with a button in it that closes it. The field
names both. Then Escape and a click outside close it, and Escape goes back to the text:

```html
<input type="search" … aria-controls="hits panel">
<div id="panel" data-channel-popover="panel-close">
  <div role="listbox" id="hits" data-channel-keys> … </div>
  <button type="button" id="panel-close" data-channel-action="shop.close">Close</button>
</div>
```

### Files in a form

```python
form(
    input_(type="file", name="files", multiple=True, accept=".pdf,.png"),
    p(data_channel_error="files", role="alert", hidden=True),
    progress(data_channel_upload_progress=True, aria_label="Upload", hidden=True),
    button("Cancel", type="button", data_channel_upload_cancel=True, hidden=True),
    button("Send", type="submit", **ch.control(add)),
)
```

The action has to say which files it takes, with `uploads=` (["Files"](../asgi/FASTAPI.md#files)).
`ch.control` then writes these rules on the control, and the client sends the files of the field with that
name, together with the form. The progress bar and the button are optional.

- **Checked before anything is sent:** the number, the sizes and the endings, with the texts of the server at the
  field. This only saves the visitor the wait. The server checks them again.
- **`data-channel-upload-progress`** on a `<progress>` of the form is shown while the upload runs, from 0 to 1.
- **`data-channel-upload-cancel`** on a `<button type="button">` of the form is shown until the last byte is sent.
  Then nothing is saved, and the chosen files stay. After the last byte the action may run already, so the
  button is gone. A click in the very moment of the last byte can come too late: the action then runs, and the
  page does not show its answer.
- After a success the file field is empty, so the next submit does not send the files again. After a refusal they stay.
- An upload ends when no byte moves for `data-channel-timeout` (30 seconds), however long it takes in all. If the
  connection is lost before the last byte, the visitor reads that nothing was saved. Nothing is sent again by
  itself, except after an expired Cap.
- **Leaving the page ends the upload.** Nothing is saved then either. While bytes are on their way the browser asks
  the visitor first, with a text of its own. Phones often do not ask, so do not rely on it.
- A file field with an action of its own and `data-channel-on="change"` sends as soon as a file is chosen.
  It is empty after every end, so that the same file can be chosen again. Without a form, give each such field a
  component of its own (`data-channel-id`): the progress bar and the button belong to all uploads of one.
- For an action without `uploads=`, or a control without `data-channel-uploads`, no file is sent.

### Show a typed password

```html
<input type="password" id="login-password" name="password" data-ux-keep-value="1">
<button type="button" data-channel-reveal="login-password" aria-pressed="false">Show password</button>
```

The button switches the input between hidden and shown, in the browser alone: no call goes
out, also when the button has a `data-channel-action`. The value of `data-channel-reveal` is
the `id` of a password input in the same component; nothing else can be switched. The client
sets `aria-pressed`, so keep the text of the button the same. The next paint, a submit of
the form and the closing of its dialog or panel hide the password again. Give the input no action of its own: leaving a field for
the button is a `change`, which would send the form.

### Copy a text

```html
<button type="button" data-channel-copy="https://shop.example/p/42">Copy link</button>
```

The button copies the value of `data-channel-copy`, in the browser alone: no call goes out,
also when it has a `data-channel-action`. Put the text itself there, not an `id`: then no other
HTML on the page can change what is copied. It works for a click or a key of the visitor, not
for `click()` of a script, and there is no op for it. The `type="button"` is needed: Enter in a
field clicks any other button of the form, and has to send the form.

The visitor sees "Copied.", and a screen reader reads it out. If the browser refuses, or the
page has no HTTPS, they see that it was not copied, and `channel:error` has the code
`copy_failed`. Show the text on the page too, so that they can select it.

### A key for a button

```html
<button data-channel-action="open_search" data-channel-shortcut
        aria-keyshortcuts="Control+K Meta+K" …>Search</button>
```

With `data-channel-shortcut` the keys in `aria-keyshortcuts` click this button, wherever the focus
is, also in a text field. It is a click like any other: the same action, the same rights.
`aria-keyshortcuts` alone only tells a screen reader about a key.

- **Write both keys.** `Meta` (Cmd) counts on a Mac, `Control` everywhere else.
- **Possible keys** are one letter, digit or `/`, with no other modifier. With a keyboard of another script,
  and for digits, the place of the key counts. Shift is ignored for `/`, because some keyboards need it.
- **A, C, V, X, Y and Z stay with the browser**, because they edit text. The console warns.
  Browsers keep some keys for themselves, such as Ctrl+N, Ctrl+T and Ctrl+W: these never reach the page.
- **The focus** goes into the dialog or [popover](#popovers) that opens, and goes back to where the
  visitor was when it closes. If they typed or went on before a popover opened, it stays there.
- **While a modal dialog is open** only buttons in it count, also if a script of yours opened it. For
  others, and for a button that is not visible or `inert`, the key stays with the browser.
  With two modal dialogs open, only a button that is inside both counts.
- **If the button is disabled or still waits for its answer**, nothing is sent, but the browser does not get
  the key either.
- **If two visible buttons have the same key**, none is clicked, and the console names both. So HTML of a
  visitor can at worst switch the key off, never aim it. One button for narrow screens and one for wide ones work,
  if one of them is hidden.
- A key that is held sends one request. A script that calls `preventDefault()` before keeps the key.

### The target of an op

`target` is a CSS selector. Only `#` and an id without spaces is more: it takes the id as it is, so
`#user.a@b.c`, `#row:7` and `#1x` find the elements with these ids. If there is no such
element, CSS reads it: `#cart.open` is then the element `cart` with the class `open`. An op whose
target is not there changes nothing; `morph` and `focus` say so in the console.

An element whose id is exactly that wins, wherever it stands on the page. So HTML written by
visitors must not carry ids, nor `data-channel-id`.

### Paint a part of the page again

The op `refresh` names elements that an action has made old, without their HTML. It is for a part of the page that is no
region. A region paints from the server with `ch.done(...)` or `ch.refresh(...)`, in the answer itself.

```python
from ux_channel import Result, toast
from ux_channel.protocol import refresh

@ch.on
def add(sku: str = "tee"):
    save(sku)
    return Result.success(refresh("#cart", "#total"), toast("Added"))
```

- The page fetches the address it is at, with the visitor's own cookies, and morphs the named elements to what that page
  has. The op carries no address, and a redirect is not used.
- If the visitor has signed in as somebody else meanwhile, such as in another tab, the whole page loads anew. The client
  can tell that only by the push ticket. Without one on the page it can mix parts of both sign-ins, all of them this
  browser's own. So answer a sign-in and a sign-out with `navigate`.
- So the route of the page must show the new state. What the address does not say, such as an open tab, is painted as on
  a fresh load.
- All that wait share one request. What is asked for during it comes from one more, as that page may be older. So does
  everything if a script changes the address during it.
- A part that another answer or a push has painted meanwhile is newer. It is taken from the next page, at most three in all.
- Typed text and the focus stay as with [every paint](#what-a-paint-keeps). The form that was sent is empty again.
- It works only in the answer to an action that succeeded, also one of `uxChannel.runAction(...)`. In a push or a timer it does nothing: each open page would
  load itself, and could go on for ever.
- If the page cannot be fetched, or has no such element any more, the visitor reads "This page may show old data. Reload it to go on." and
  `channel:error` has the code `refresh_failed`.

### Expired Caps

A Cap ends after `max_cap_age`, 15 minutes in production. A page that is open for
longer goes on without a reload:

1. The server refuses the call with `cap_expired`. The action has not run.
2. The client loads the current address again (`GET`, no cache, same origin). Your app
   checks visitor, login and roles as on a first load.
3. It takes only the Caps and the push ticket from that HTML, the Caps for every control
   with the same action and args. Typed text, focus and scroll stay, and no script of
   the fetched page runs.
4. It sends the call once more, with the same idempotency key.

The visitor is told to reload when there is no new Cap: the page redirects (the login
ended), it cannot be loaded, it has no such control, or the second call is refused as
expired too. `channel:error` then has the code `cap_expired`.

- **The page must be safe to `GET` again**, as for a reload. A server or proxy must not
  cache its HTML: the Caps in it would be the old ones, and the visitor is told to reload.
- **A control gets a new Cap when the page, loaded again for this visitor, paints it.** A
  button in an opened dialog does if the page keeps "open" in the visitor's session state.
  A control that is only in an action's answer gets none.
- **A once-Cap or a control with an idempotency key** is not renewed when an earlier
  call with the same Cap may have run, for example because its answer got lost.
- **Trusted Types:** a page that sends `require-trusted-types-for 'script'` needs a
  `default` policy that lets the HTML of your app through, as for every morph. Without
  one the visitor is told to reload.
- **Controls with the same action and args** are matched in document order. Each new
  Cap goes to one of them. If such Caps differ in their signed `extra`, give the
  controls different args, so that each finds its own.
- Actions that you send over `/ws` yourself are not repeated. They get `cap_expired`.

### Lost live connections

The push ticket of a page ends after 5 minutes, and a stream or WebSocket is not refused
before it connects again. So after a lost connection the client first loads the current
address again, in the same way as for an expired Cap (one load for both, and for all
connections of the page):

1. It takes the new ticket and the new Caps, and paints the live regions: those that were
   bound with `ch.live.bind(topic, …)` before `ch.body_attrs(push_topic=…)` ran, and those
   that a push has changed on this page. So the page shows what it missed. Typed text stays, as
   after an answer, and a region that something else painted meanwhile is left alone.
2. It connects with the new ticket. A push between these two steps is missed, as on a first load.

- **While the server is down** it tries again after up to 4, 8, 16 and then 30 seconds, at a
  random moment in that time, so that not all pages come back in the same second.
- **A hidden tab** waits until it is seen.
- **It ends** when the page redirects or is refused, has no ticket any more, or has one for
  another `sub`, and when the connection is refused 6 times in a row although the page loads.
  A message in the page then asks the visitor to reload. It stays, and `channel:error` has the
  code `push_ended`. Sign tickets with `sub=`: without it a page cannot notice another sign-in.
- **A ticket that you pass to `subscribePush` or `subscribeWs` yourself** is not renewed. Leave
  it out to use the one of the page.
- A region that only a push would show for the first time, and that is not bound, stays old.
- An answer that comes over `/ws` counts as a push here: its regions are painted as the page has them.

### A sign that the server cannot be reached

While the client knows that the server is away, `<html>` has `data-channel-offline`:

```css
.offline-banner { visibility: hidden; }
[data-channel-offline] .offline-banner { visibility: visible; }
```

`channel:connection` tells a script the same, with `{ online: false }` and `{ online: true }`, once
per change: `uxChannel.on("channel:connection", (d) => …)`. To have it read out, write the text into
an element with `role="status"` then.

- **On a page with a push topic or a WebSocket** the sign comes when the connection is lost and the page
  cannot be loaded either, or the server answers that load with an error of its own. A connection that
  only drops shows nothing. The sign goes when the connection is open again, after the page took what it missed.
- **When the browser says that the network is gone**, it comes at once, on every page. When the network is
  back, a page with a lost connection tries at once and the sign goes when that opens. On other pages it goes then.
- **Nothing asks the server just for this.** So a page without a live connection does not notice that only the
  server is away. An action that fails there shows its own message, and no sign.
- If the live updates end for good, the sign goes and the message above stays.
- With the server on the same machine the sign can show although the server answers: the network is
  gone, but not needed.

## Client persist vs morph restore-focus

These are two different facilities. Do not merge them. Closed-core doors:
[client-runtime.md](../../../docs/reference/client-runtime.md).

### Persist — optional flag on `signal.set`

Python mints. JS only applies. There is no second client store.

```python
st = state(ch, allow=["ui.theme"])          # allowlist for persist
st.client("ui.theme", "dark", persist=True) # mints signal.set + persist
```

| Step | What happens |
|------|----------------|
| Mint | `{op: "signal.set", path, value, persist: true}` after allowlist + `path_is_risky` + no `Quantity` |
| Apply | write `uxChannel.signals` path tree; if persist, write `localStorage["channel:sig:"+path]` |
| Live observe | `channel:signal` fires on apply only |
| Reload | `hydrateSignalsFromStorage` copies `channel:sig:*` back into the bag. Silent — no event, no DOM paint |

The bag survives reload. The HTML document does not come from the bag.
Paint after GET is server HTML (session/db) or product JS that *reads*
`uxChannel.signals`. Channel does not GET client values.

`ch.session("n", 0)` is the counter. That is server state + morph, one value
per visitor (the action's Cap subject). It does not use localStorage.

### Morph restore-focus — always on, not persist

On `morph` / outer `swap`, JS snapshots `document.activeElement` and
selection, then restores after the patch so a live field keeps the caret.
The field is found by its `id`. Without one it is the only field with that name and kind in
the same component and form, if its controls have the same action and args, or, of several,
the one at the same place among those whose form still shows the same thing (see "A text never moves to another record"). If that
cannot be told, no field gets the focus, and the one that had it loses it.
No body attribute. No `configure` knob. Not written to localStorage.

### What a paint keeps

A `morph`, and a `swap` with `outerHTML`, changes the elements that are there: they get the attributes and
the text that the server painted, new ones are added, and those that it left out go. `ux-channel.js` has
[Idiomorph](https://github.com/bigskysoftware/idiomorph) inside for that. An element is the same one if it has
the same `id`, or, without an `id`, the same tag in the same place.

- **Give each row of a list the `id` of its record**, not of its position. Without one a row that is taken
  away can leave its state, such as an open `<details>`, at the next one. In development the console warns
  once per target, and for 200 rows or more also if they hold no field: the time to paint them grows with the square
  of their number. 1,000 rows took about 100 ms with ids and 250 ms without. Limit the length
  of a list that visitors write themselves.
- **A form, field, button or link that is another one, or stands for another record, is a new element**, so a chosen
  file, an open picker, a press that has begun and typed text do not get to that record. The signs are another form, name, type,
  address or button value, another action or other args, and, in a form whose controls
  have no args, another painted value of a field (hidden ones too, not CSRF tokens) that the visitor did not send. Two records that are the
  same in all that cannot be told apart: put the key of the record in the args, or in a hidden field.
  A button or link whose args, address or value change keeps the focus only with an `id`.
- **Scroll stays**, down and sideways, of the page and of every box in it. Media goes on playing and a CSS transition runs on.
  Not in a button whose args change with each press, such as a toggle: it is a new element each time (see above), so it
  shows its new look at once. `move` of ux-motion goes by the `id`, so it still glides.
- **`<details>` stays as the visitor left it** until the server's own `open` changes. So does a `<dialog>` without `data-channel-modal`.
- **A field shows what the server painted**, except for what the visitor changed after the request had left. That
  is why a form is empty again after it was sent.
- **`aria-live`** works on an element that is always painted, empty at first, and stays the same one: only its text changes.
- **An entry animation does not run again** for an element that stays, and a script that waits for a new element
  sees none. For something new give it another `id`.
- **What a script added is gone**: classes, styles and attributes that the server does not paint.
- **A form with a field named `id`**, or like a member of every element (`attributes`, `parentNode`), is a new form with each
  paint. What was typed after the request left still stays.
- **A script in painted HTML never runs**, and one that is in the page is left as it is. Only JSON in a `<script>` is updated.

### `data-ux-keep-value` — live value, this document only

A `textarea`, or an `input` of type `password`, `text`, `email`, `search`,
`tel`, or `url`, with `data-ux-keep-value` keeps the visitor's live `.value`
across that morph. Those six input types are one class (`sameKeepKind`): Show
may switch `password` to `text` and the value stays. Textarea matches only
textarea. `hidden`, `checkbox`, `radio`, `file`, `select`, and any other
control ignore the mark, log one console warning, and stay as the server
painted them. `.checked` is not copied.

Being there is what counts, not the value: `set_attr` with `False` writes `false`, which
still keeps the text. Pass `None` to take the mark off.

The key is `JSON.stringify` of four strings: the closest ancestor
`data-channel-id` (or `""`), the form identity, the field `name`, and the
kind class. The walk starts at the parent, so an element's own
`data-channel-id` is not its component root, and an empty
`data-channel-id` is not a root. Form identity is `id:` plus `el.form.id`,
`name:` plus the form's name, `unnamed` when the form has neither, or
`none` when there is no form. Every form, named or unnamed, is scoped by
that component. A form id that moves from component a to component b does
not keep the value. An unnamed form with no component root restores nothing
and logs one console warning, the same as a field with no form and no such
ancestor. One warning is logged per ignored field per morph. A marked
field with no `name` restores nothing and logs one warning, including
inside a form or a component. A field that has a name, inside a named
form or inside a component, does not log that warning. `id` is
never the key. Both elements must still carry the mark, and the class must
still match. Two elements on the same key (duplicate names, nested
components, clashing `form=` owners) restore nothing for that key. A type
change out of the class restores nothing.

After the fragment is already in the DOM, the client writes `el.value` for
each match inside its own try/catch. A throw while reading or writing one
marked field skips that field and logs one warning that names the error.
The other fields continue. The name is `error.message` when that is a
non-empty string. An empty message uses the constructor name, or `Error`
when that name is empty. Otherwise the name is `String(error)`, or
`unknown error` when that throws. The thrown
value is the second `console.warn` argument. Two fields that throw the
same message each log a warning; the same field logs one, including when a
nested morph runs during this one. If Idiomorph throws, the
error is reported the same way as any other failed morph, and kept values
for the other fields are still restored. The partial morph is left in place.
A throw while restoring kept values, including while listing the marked
fields, only logs that warning. It does not replace a morph error, and it
does not create an op error when the morph succeeded. If the saved
element throws while it is being matched, or a node's key
cannot be decided, that field is not restored and the value is not written
into a different field. A different field's throw does not clear the
others. The throw logs the same warning. It does not set the value attribute,
parse the typed text, or insert a node. Focus restore is the same path as
on main.

The value stays in the visitor's own document. This attribute does not put
it in a signal, a request, or the painted HTML. The server should paint
`value=""` for secrets so a fragment never carries one to another visitor.
An unmarked field, or a field whose next fragment drops the attribute, is
left as the server painted it.

### Security (chrome only)

`localStorage` is origin-visible plaintext. XSS on the page can read and
write `channel:sig:*`. Persist is UI chrome (theme, locale, sidebar). It
is not a vault.

Python already refuses risky segments (`amount`, `token`, `secret`,
`password`, `balance`, …) and the `Quantity` type. An allowlist cannot
override that. Later modules that import channel must not treat
`uxChannel.signals` as a ledger.

Do not invent `data-channel-hydrate-signals` / `data-channel-restore-focus`
/ `uxChannel.store`.



## Live checks

```bash
PYTHONPATH=src python scripts/js_multi_live_chaos_server.py   # :8767
node scripts/js_multi_live_chaos.mjs http://127.0.0.1:8767
```

See also [CSRF_CHANNEL_HEADER.md](CSRF_CHANNEL_HEADER.md) · `BRIDGES.md` if present ·
[client-runtime.md](../../../docs/reference/client-runtime.md).
