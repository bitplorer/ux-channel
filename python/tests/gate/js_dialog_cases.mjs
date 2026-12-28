// Cases for test_dialog.py. `t` is from js_browser.mjs.
const opener = `<button id="open" data-channel-action="ask" data-channel-args='{"n":1}'>open</button>`;
const other = `<input id="other" name="note">`;
const dialog = (inner = "", more = `closedby="any"`) =>
  `<dialog open id="d" data-channel-modal="x" ${more}><button id="x" data-channel-action="close">x</button>
   <input id="note" name="note"><button id="ok" data-channel-action="save">ok</button>${inner}</dialog>`;
const second = `<dialog open id="d2" data-channel-modal="x2"><button id="x2" data-channel-action="close2">x</button></dialog>`;
const region = (inner = "") => `<div data-channel-id="r">${opener}${other}${inner}</div>`;
const paint = (inner) => ({ op: "morph", target: '[data-channel-id="r"]', html: region(inner) });

async function opened(t, inner = dialog()) {
  await t.click("open");
  await t.answer([paint(inner)]);
}
const state = async (t) => [await t.open(), await t.focus(), (await t.sent()).slice(1)];

// A field that calls the server on blur, and a paint that replaces it while it has the focus.
const leaving = `<div data-channel-id="r"><input id="f" name="note" data-channel-action="save" data-channel-on="blur"><button id="b">b</button></div>`;
const again = (html) => ({ op: "morph", target: '[data-channel-id="r"]', html });
const type = (t, text) => t.ev(`document.execCommand("insertText", false, "${text}")`);

export const cases = {
  "blur: one call for one leaving": { html: leaving, async run(t) {
    await t.click("f");
    await type(t, "abc");
    await t.click("b");
    await t.click("f");
    for (let i = 0; i < 4 && await t.ev("calls.some((c) => c.open)"); i++) await t.answer([again(leaving)]);
    const once = [(await t.sent()).length, await t.focus()];
    await t.click("b");
    return [once, (await t.sent()).length];
  } },
  "blur: a push is no leaving": { html: leaving, async run(t) {
    await t.click("f");
    for (let i = 0; i < 3; i++) await t.push(again(leaving));
    return [await t.sent(), await t.focus()];
  } },
  "blur: a push that takes typed text": { html: leaving, async run(t) {
    await t.click("f");
    await type(t, "abc");
    await t.push(again("<div data-channel-id=r></div>"));
    return (await t.sent()).length;
  } },
  "blur: saved text does not go out again": { html: leaving, async run(t) {
    await t.click("f");
    await type(t, "abc");
    await t.click("b");
    await t.answer([]);
    await t.click("f");
    await t.push(again(leaving.replace("<input", `<input value="xyz"`)));
    return [(await t.sent()).length, await t.ev("f.value")];
  } },
  "blur: a failed save goes out again": { html: leaving, async run(t) {
    await t.click("f");
    await type(t, "abc");
    await t.click("b");
    await t.ev("calls[0].fail()");
    await t.painted();
    await t.click("f");
    await t.push(again(leaving));
    return (await t.sent()).length;
  } },
  "blur: a field in a dialog": { html: region(), async run(t) {
    const live = dialog(`<input id="live" name="live" data-channel-action="check" data-channel-on="blur">`);
    await opened(t, live);
    await t.click("live");
    for (let i = 0; i < 3; i++) await t.push(paint(live));
    return [await t.open(), await t.focus(), (await t.sent()).slice(1)];
  } },
  "without the script": { html: region(dialog()), script: false, run: (t) => t.ev("document.getElementById('ok').getBoundingClientRect().height > 0") },
  "painted open with the page": { html: region(dialog()), run: async (t) => [await t.open(), await t.focus()] },
  "tab stays inside": { html: region(), async run(t) {
    await opened(t);
    const seen = [];
    for (let i = 0; i < 5; i++) { seen.push(await t.focus()); await t.key("Tab"); }
    return seen.filter((id) => id !== "BODY").sort().filter((id, i, all) => all.indexOf(id) === i); // BODY: the browser's own bar
  } },
  "escape": { html: region(), async run(t) {
    await opened(t);
    const before = await state(t);
    await t.key("Escape");
    const pressed = await state(t);
    await t.answer([paint()]);
    return [before, pressed, await state(t)];
  } },
  "escape on a page painted open": { html: region(dialog()), async run(t) {
    await t.key("Escape");
    await t.answer([paint()]);
    return [await t.open(), await t.sent()];
  } },
  "typing goes on after escape": { html: region(), async run(t) {
    await opened(t);
    await t.key("Escape");
    await t.click("other");
    await t.answer([paint()]);
    return t.focus();
  } },
  "failed": { html: region(), async run(t) {
    await opened(t);
    await t.ev("note.value = 'typed'; note.focus()");
    await t.key("Escape");
    const closed = await t.open();
    await t.ev("calls[1].fail()");
    await t.until("d.open");
    await t.painted();
    return [closed, await t.open(), await t.ev("note.value"), await t.ev("d.contains(document.getElementById('ux-channel-toasts')) && document.getElementById('ux-channel-toasts').matches(':popover-open')")];
  } },
  "a page loaded after a lost connection": { html: region(), async run(t) {
    await t.click("other");
    await t.ev(`uxChannel.applyResult({ ok: true, ops: ${JSON.stringify([paint(dialog())])} }, { source: "page", sent: { taken: 0, live: {} } }).then(() => 1)`);
    await t.painted();
    const shown = await t.open();
    await t.key("Escape");
    return [shown, await t.focus()];
  } },
  "refused": { html: region(), async run(t) {
    await opened(t);
    await t.key("Escape");
    await t.answer([], { ok: false, error: { code: "forbidden", message: "no" } });
    return t.open();
  } },
  "the server keeps it open": { html: region(), async run(t) {
    await opened(t);
    await t.key("Escape");
    await t.answer([paint(dialog())]);
    return t.open();
  } },
  "button, escape and backdrop together": { html: region(), async run(t) {
    await opened(t);
    await t.click("x");
    await t.key("Escape");
    await t.at(3, 300);
    const now = (await t.sent()).slice(1);
    await t.answer([paint()]);
    return [now, await state(t)];
  } },
  "backdrop": { html: region(), async run(t) {
    await opened(t);
    await t.at(3, 300);
    return state(t);
  } },
  "no closedby: only escape": { html: region(), async run(t) {
    await opened(t, dialog("", ""));
    await t.at(3, 300);
    const clicked = await state(t);
    await t.key("Escape");
    return [clicked, await state(t)];
  } },
  // Safari before 27.3: no closedBy. The browser's own closing is held back here.
  "backdrop without closedBy": { html: region() + `<script>
    delete HTMLDialogElement.prototype.closedBy;
    document.addEventListener("cancel", (ev) => ev.preventDefault(), true);
  </script>`, async run(t) {
    await opened(t);
    const [x, y] = await t.ev("[note.getBoundingClientRect().x + 5, note.getBoundingClientRect().y + 5]");
    await t.drag(x, y, 3, 300);
    const dragged = await t.open();
    await t.at(3, 300);
    return [dragged, await state(t)];
  } },
  "server closes": { html: region(), async run(t) {
    await opened(t);
    await t.click("ok");
    await t.answer([paint()]);
    return state(t);
  } },
  "server takes only the attribute": { html: region(), async run(t) {
    await opened(t);
    await t.click("ok");
    await t.answer([paint(dialog().replace("open ", ""))]);
    await t.click("other");
    return state(t);
  } },
  "two, one escape each": { html: region(), async run(t) {
    await opened(t);
    await t.click("ok");
    await t.answer([paint(dialog(second))]);
    const both = await state(t);
    await t.key("Escape");
    const one = await state(t);
    await t.answer([paint(dialog())]);
    await t.key("Escape");
    return [both, one, await state(t)];
  } },
  "a push paints the lower one": { html: region() + `<div id="top"></div>`, async run(t) {
    await opened(t);
    await t.click("ok");
    await t.answer([{ op: "swap", target: "#top", html: second, swap: "innerHTML" }]);
    await t.push(paint(dialog("<i>new</i>")));
    const both = await state(t);
    await t.key("Escape");
    return [both, await state(t)];
  } },
  "a push while it closes": { html: region(), async run(t) {
    await opened(t);
    await t.key("Escape");
    await t.push(paint(dialog()));
    const pushed = await t.open();
    await t.answer([paint()]);
    return [pushed, await state(t)];
  } },
  "a push keeps text and focus of an open one": { html: region(), async run(t) {
    await opened(t);
    await t.ev("note.focus()");
    await t.push(paint(dialog("<i>new</i>")));
    return [await t.open(), await t.focus()];
  } },
  "another answer while it closes": { html: region(), async run(t) {
    const shut = dialog().replace("<dialog open", "<dialog");
    await opened(t);
    await t.click("ok");
    await t.key("Escape");
    await t.answer([paint(dialog())]); // of "save"
    const between = await t.open();
    await t.answer([paint(shut)]); // of "close"
    return [between, await t.open()];
  } },
  "a control outside is not clicked": { html: region() + `<button id="wipe" data-channel-action="wipe">wipe</button>`, async run(t) {
    await opened(t, `<dialog open id="d" data-channel-modal="wipe">hi</dialog>`);
    await t.key("Escape");
    return state(t);
  } },
  "no control to tell the server": { html: region(), async run(t) {
    await opened(t, dialog().replace('data-channel-modal="x"', 'data-channel-modal="nothing"'));
    await t.key("Escape");
    const closed = await state(t);
    await t.push(paint(dialog()));
    return [closed, await t.open()];
  } },
  "the same action runs in another component": { html: region() + `<div data-channel-id="r2"><button id="far" data-channel-action="close">x</button></div>`, async run(t) {
    await t.click("open");
    await t.click("far");
    await t.answer([paint(dialog())]);
    await t.key("Escape");
    return (await t.sent()).slice(1);
  } },
  "opened by a form": { html: `<div data-channel-id="r"><form data-channel-action="ask"><button id="go">go</button></form></div>`, async run(t) {
    await t.click("go");
    await t.answer([{ op: "swap", target: '[data-channel-id="r"]', html: dialog(), swap: "beforeend" }]);
    await t.key("Escape");
    return [await t.open(), await t.focus()];
  } },
  "toast in the dialog": { html: region(), async run(t) {
    await opened(t);
    await t.push({ op: "toast", message: "hello" }, paint(dialog("<i>new</i>")));
    const inside = await t.ev("d.querySelector('#ux-channel-toasts').textContent");
    await t.key("Escape");
    return [inside, await t.ev("document.getElementById('ux-channel-toasts').parentNode.tagName")];
  } },
};