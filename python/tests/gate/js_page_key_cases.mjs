// Cases for test_page_key.py. `t` is from js_browser.mjs.
const act = (name) => `data-channel-action="${name}" data-channel-args="{}"`;
const button = (id, name, more = "", keys = "Control+K Meta+K") => `<button type="button" id="${id}" ${act(name)} data-channel-shortcut aria-keyshortcuts="${keys}" ${more}>${name}</button>`;
const region = (inner) => `<div data-channel-id="r" id="r">${inner}</div>`;
const text = `<textarea id="text">ab</textarea>`;
const paint = (html) => ({ op: "morph", target: "#r", html });
const page = (inner = button("o", "open")) => region(inner + text);
const CTRL = { modifiers: 2 };
// Who has the key: the page (true) or the browser (false).
const watch = (t) => t.ev(`window.ours = []; window.warned = 0; console.warn = () => { warned++; }; window.addEventListener("keydown", (ev) => { if (ev.key !== "Control") ours.push(ev.defaultPrevented); }); text.focus()`);
const seen = async (t) => [await t.ev("ours"), await t.sent()];
const pressed = (html, ...keys) => ({ html, async run(t) {
  await watch(t);
  for (const [key, more = CTRL] of keys) await t.key(key, more);
  return [...await seen(t), await t.ev("warned")];
} });
const dialog = `<dialog open id="d" data-channel-modal="x"><input id="q" autofocus><button id="x" ${act("close")}>x</button></dialog>`;
// `then`: what the visitor does before the answer. Only the box is painted, so that the text is the
// same element without Idiomorph too.
const opensList = (then) => {
  const box = (open, list = "") => `<div id="box">${button("o", "open", `aria-expanded="${open}" aria-controls="p"`)}${list}</div>`;
  const list = `<div id="p" role="listbox" data-channel-keys data-channel-popover="o"><button role="option" id="one" ${act("pick")}>One</button></div>`;
  return { html: page(box(false)) + `<input id="next">`, async run(t) {
    await watch(t);
    await t.key("k", CTRL);
    await then(t);
    await t.answer([{ op: "morph", target: "#box", html: box(true, list) }]);
    return [await t.focus(), await t.ev("!!window.p && p.getClientRects().length > 0")];
  } };
};

export const cases = {
  "opens a dialog, and back to the text": { html: page(), async run(t) {
    await watch(t);
    await t.key("k", CTRL);
    await t.answer([paint(page(button("o", "open") + dialog))]);
    const inside = await t.focus();
    await t.key("Escape");
    return [inside, await t.focus(), await t.sent(), await t.ev("text.value")];
  } },
  "opens a list": opensList(async () => {}),
  "opens a list, held": opensList((t) => t.key("k", { ...CTRL, autoRepeat: true })),
  "opens a list, but typed on": opensList((t) => t.key("x")),
  "opens a list, but went on": opensList((t) => t.key("Tab")),
  "other keys": pressed(page(), ["k", {}], ["j"], ["K", { modifiers: 2 | 8 }], ["k", { modifiers: 1 | 2 }], ["k", { modifiers: 4 }], ["k", { modifiers: 2 | 4 }]),
  "a key of another script": pressed(page(), ["\u043b", { ...CTRL, code: "KeyK" }]),
  "a digit on a French keyboard": pressed(page(button("o", "open", "", "Control+1")), ["&", { ...CTRL, code: "Digit1" }]),
  "a slash on a digit": pressed(page(button("o", "open", "", "Control+/")), ["/", { modifiers: 2 | 8, code: "Digit7" }]),
  "a slash with shift": pressed(page(button("o", "open", "", "Control+/")), ["/", { modifiers: 2 | 8 }]),
  "on a Mac": { html: `<script>Object.defineProperty(navigator, "platform", { value: "MacIntel" });</script>` + page(), async run(t) {
    await watch(t);
    await t.key("k", CTRL); await t.key("k", { modifiers: 4 });
    return seen(t);
  } },
  "an editor has it": { html: page(), async run(t) {
    await watch(t);
    await t.ev(`text.addEventListener("keydown", (ev) => { if (ev.key === "k") ev.preventDefault(); })`);
    await t.key("k", CTRL);
    return t.sent();
  } },
  "a text that is composed": { html: page(), async run(t) {
    await watch(t);
    await t.ev(`text.dispatchEvent(new KeyboardEvent("keydown", { key: "k", code: "KeyK", ctrlKey: true, isComposing: true, bubbles: true, cancelable: true }))`);
    return seen(t);
  } },
  "held": pressed(page(), ["k"], ["k", { ...CTRL, autoRepeat: true }]),
  "twice before the answer": pressed(page(), ["k"], ["k"]),
  "disabled": pressed(page(button("o", "open", "disabled")), ["k"]),
  "aria-disabled": pressed(page(button("o", "open", `aria-disabled="true"`)), ["k"]),
  "hidden": pressed(page(button("o", "open", "hidden")), ["k"]),
  "invisible": pressed(page(button("o", "open", `style="visibility:hidden"`)), ["k"]),
  "inert": pressed(page(`<div inert>${button("o", "open")}</div>`), ["k"]),
  "in closed details": pressed(page(`<details><summary>More</summary>${button("o", "open")}</details>`), ["k"]),
  "in open details": pressed(page(`<details open><summary>More</summary>${button("o", "open")}</details>`), ["k"]),
  "one of two is hidden": pressed(page(button("a", "narrow", "hidden") + button("b", "wide")), ["k"]),
  "two buttons": pressed(page(button("a", "off", "disabled") + button("b", "first") + button("c", "second")), ["k"], ["k"]),
  "copying stays": pressed(page(button("o", "open", "", "Control+C")), ["c"], ["c"]),
  "a link, or no attribute": pressed(page(`<a href="#x" ${act("go")} data-channel-shortcut aria-keyshortcuts="Control+K">x</a><button ${act("no")} aria-keyshortcuts="Control+K">x</button>`), ["k"]),
  "behind a dialog": { html: page(button("o", "open") + dialog), async run(t) {
    await watch(t);
    await t.key("k", CTRL);
    return seen(t);
  } },
  "behind a dialog of the app": { html: page() + `<dialog id="own"><input id="q"></dialog>`, async run(t) {
    await watch(t);
    await t.ev("own.showModal()");
    await t.key("k", CTRL);
    return seen(t);
  } },
  "in a dialog": { html: page(button("o", "open") + dialog.replace("<input", button("i", "inside") + "<input")), async run(t) {
    await watch(t);
    await t.key("k", CTRL);
    return seen(t);
  } },
};
