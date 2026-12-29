// Cases for test_bridge_emit.py. `t` is from js_browser.mjs. The widget is the test's own: it loads no library.
import fs from "node:fs";

const bridge = fs.readFileSync(new URL("../../src/ux_channel/static/ux-bridge.js", import.meta.url), "utf8");

// A list that the visitor sorts. As many libraries do, it reports a value that code sets, too.
const SETUP = `
  window.log = []; window.forms = []; window.caps = []; window.emits = [];
  const post = window.fetch;
  window.fetch = (url, init) => { const b = JSON.parse(init.body); forms.push(b.form); caps.push(b.cap); return post(url, init); };
  uxBridge.register("list", { fills: true,
    mount(el, props, emit) {
      const set = (order) => { el.textContent = order.join(); el.order = order; emit("change", { order }); };
      emits.push(emit); log.push("mount"); set(props.order);
      return { set, hang: () => new Promise(() => {}), update(p) { log.push("update " + p.order); set(p.order); }, destroy() { log.push("destroy"); emit("change", { order: ["late"] }); } };
    } });
  uxBridge.register("later", { fills: true, mount(el, props, emit) { emit("change", { order: ["loading"] });
    return { ready: new Promise((go) => { window.ready = go; }), update() {} }; } });
  window.shows = () => document.querySelector("#box [data-channel-bridge-id=w]").textContent;
  window.sort = (...order) => uxBridge.instances.w.handle.set(order);
  uxBridge.scan(document);`;

const input = ({ id = "w--change", args = "{}", cap = "c1", more = "" } = {}) =>
  `<input type="hidden" id="${id}" data-channel-action="reorder" data-channel-args='${args}' data-channel-cap="${cap}"${more}>`;
const host = (order, pkg = "list") =>
  `<div data-channel-bridge-id="w" data-channel-bridge-package="${pkg}" data-channel-bridge-props='${JSON.stringify({ order })}'></div>`;
const box = (inner) => `<section id="box" data-channel-id="box">${inner}</section>`;
const page = (order, control) => box(host(order) + input(control));
const morph = (order, control) => ({ op: "morph", target: "#box", html: page(order, control) });
const REFUSED = { ok: false, error: { code: "validation", message: "no" } };

async function start(t) {
  await t.ev(bridge + ";0");
  await t.ev(SETUP + ";0");
  await t.painted();
}
const sort = async (t, ...order) => { await t.ev(`sort(${order.map((x) => JSON.stringify(x)).join()}); 0`); await t.painted(); };
const sent = (t) => t.ev("forms.map((f) => f.order.join())");
const seen = (t) => t.ev("[shows(), log.splice(0)]");
const answer = async (t, ops, result) => { await t.answer(ops, result); await t.painted(); };

export const cases = {
  "one change, one call": { html: `<form id="f"><input name="typed" value="x">` + page(["a", "b"], { args: '{"list":7}' }) + "</form>", async run(t) {
    await start(t);
    await sort(t, "b", "a");
    const first = [await t.sent(), await t.ev("forms"), await t.ev("caps")];
    await answer(t, [morph(["b", "a"], { args: '{"list":7}', cap: "c2" })]);
    for (let i = 0; i < 10; i++) await t.push(morph(["b", "a"], { args: '{"list":7}', cap: "c2" }));
    return [first, await seen(t), await t.ev("forms.length")];
  } },
  "types": { html: page(["a"]), async run(t) {
    await start(t);
    await t.ev("emits[0]('change', { text: 'x', number: 1.5, yes: true, list: [1, 2] }); 0");
    return t.ev("forms");
  } },
  "a quick series": { html: page(["a", "b", "c"]), async run(t) {
    await start(t);
    await sort(t, "b", "a", "c");
    await sort(t, "b", "c", "a");
    await sort(t, "c", "b", "a");
    const out = [await sent(t)];
    await t.push(morph(["x"])); // a push of somebody else meanwhile
    out.push(await seen(t));
    await answer(t, [morph(["b", "a", "c"], { cap: "c2" })]);
    out.push(await sent(t), await seen(t));
    await answer(t, [morph(["c", "b", "a"], { cap: "c3" })]);
    return [...out, await sent(t), await seen(t), await t.ev("caps")];
  } },
  "back to the first value": { html: page(["a", "b"]), async run(t) {
    await start(t);
    await sort(t, "b", "a");
    await sort(t, "a", "b");
    await sort(t, "b", "a");
    await answer(t, []);
    return [await sent(t), await seen(t)];
  } },
  "bridge.update as the answer": { html: page(["a", "b"]), async run(t) {
    await start(t);
    await sort(t, "b", "a");
    await sort(t, "a", "c");
    await answer(t, [{ op: "bridge.update", id: "w", props: { order: ["b", "a"] } }]);
    const between = await seen(t);
    await answer(t, [{ op: "bridge.update", id: "w", props: { order: ["a", "c"] } }]);
    return [between, await seen(t), await sent(t)];
  } },
  "refused": { html: page(["a", "b"]), async run(t) {
    await start(t);
    const out = [];
    await sort(t, "b", "a");
    await answer(t, [], REFUSED);
    out.push(await seen(t));
    await sort(t, "b", "a");
    await answer(t, [morph(["a", "b"])], REFUSED);
    out.push(await seen(t));
    await sort(t, "b", "a");
    await t.ev("calls.find((c) => c.open).fail(); 0");
    await t.painted();
    return [...out, await seen(t), await t.ev("forms.length")];
  } },
  "accepted without a paint": { html: page(["a", "b"]), async run(t) {
    await start(t);
    await sort(t, "b", "a");
    await answer(t, []);
    await t.push(morph(["a", "b"]));
    return seen(t);
  } },
  "paints that do not know the last value": { html: page(["a", "b"]), async run(t) {
    await start(t);
    await sort(t, "b", "a");
    await t.push(morph(["a", "b"]));
    await answer(t, []);
    const out = [await seen(t)];
    await sort(t, "a", "c");
    await sort(t, "c", "a");
    await answer(t, [morph(["a", "c"])]);
    await answer(t, []);
    return [...out, await seen(t), await sent(t)];
  } },
  "an answer that never ends": { html: box(`<button id="go" data-channel-action="go">x</button><input id="note" name="note" data-channel-action="note" data-channel-on="blur">` + host(["a", "b"]) + input()), async run(t) {
    await start(t);
    await sort(t, "b", "a");
    await answer(t, [{ op: "bridge.call", id: "w", method: "hang", args: [] }]);
    await t.click("note");
    await t.input("Key", { type: "char", text: "Z" });
    await t.click("go");
    const note = await t.sent();
    await answer(t, []);
    await t.painted();
    return [note, await t.sent()];
  } },
  "a click after two changes": { html: box(`<button id="go" data-channel-action="go">x</button>` + host(["a", "b"]) + input()), async run(t) {
    await start(t);
    await sort(t, "b", "a");
    await sort(t, "c", "a");
    await t.click("go");
    const out = [await t.sent()];
    await answer(t, []);
    out.push(await t.sent());
    await answer(t, []);
    return [...out, await t.sent()];
  } },
  "once around it": { html: `<div data-channel-on="blur once">` + page(["a", "b"]) + "</div>", async run(t) {
    await start(t);
    await sort(t, "b", "a");
    await answer(t, []);
    await sort(t, "a", "b");
    await answer(t, []);
    await t.push(morph(["c"]));
    return [await sent(t), await t.ev("shows()")];
  } },
  "a call of the server": { html: page(["a", "b"]), async run(t) {
    await start(t);
    await t.push({ op: "bridge.call", id: "w", method: "set", args: [["b", "a"]] });
    return [await t.ev("shows()"), await t.ev("forms.length")];
  } },
  "the control has gone": { html: page(["a", "b"]), async run(t) {
    await start(t);
    await sort(t, "b", "a");
    await sort(t, "b", "c");
    await answer(t, [{ op: "morph", target: "#box", html: box(host(["b", "a"])) }]);
    const out = [await sent(t), await seen(t)];
    await sort(t, "c", "a");
    return [...out, await t.ev("forms.length")];
  } },
  "the control stands for something else": { html: page(["a", "b"], { args: '{"list":1}' }), async run(t) {
    await start(t);
    await sort(t, "b", "a");
    await sort(t, "b", "c");
    await answer(t, [morph(["y", "z"], { args: '{"list":2}' })]);
    return [await sent(t), await seen(t)];
  } },
  "no control, a disabled one": { html: page(["a", "b"], { more: " disabled" }), async run(t) {
    await start(t);
    await sort(t, "b", "a");
    await t.ev("emits[0]('click', { index: 1 }); 0");
    return [await t.ev("forms.length"), await t.ev("shows()")];
  } },
  "the host goes during the call": { html: page(["a", "b"]), async run(t) {
    await start(t);
    await sort(t, "b", "a");
    await t.push({ op: "morph", target: "#box", html: box("gone") });
    await t.ev("emits[0]('change', { order: ['late'] }); 0");
    await answer(t, []);
    return [await sent(t), await t.ev("[log, Object.keys(uxBridge.instances)]")];
  } },
  "while it loads": { html: box(host(["a"], "later") + input()), async run(t) {
    await start(t);
    await t.ev("ready(); 0");
    await t.painted();
    return t.ev("[forms.length, Object.keys(uxBridge.instances)]");
  } },
  "text typed next to it": { html: box(`<form><input name="note" id="note" value="old">` + host(["a", "b"]) + input() + "</form>"), async run(t) {
    await start(t);
    await t.ev("note.focus(); 0");
    await t.input("Key", { type: "char", text: "Z" });
    const typed = await t.ev("note.value");
    await sort(t, "b", "a");
    await answer(t, [{ op: "morph", target: "#box", html: box(`<form><input name="note" id="note" value="old">` + host(["b", "a"]) + input() + "</form>") }]);
    return [typed === await t.ev("note.value"), await t.ev("Object.keys(forms[0])")];
  } },
  "the answer opens a dialog": { html: box(`<button id="before">x</button>` + host(["a", "b"]) + input()) + `<div id="place"></div>`, async run(t) {
    await start(t);
    await t.ev("before.focus(); 0");
    await sort(t, "b", "a");
    await answer(t, [{ op: "morph", target: "#place", html: `<div id="place"><dialog open data-channel-modal="shut" id="d"><button id="shut">x</button></dialog></div>` }]);
    const open = await t.open();
    await t.push({ op: "morph", target: "#place", html: `<div id="place"></div>` });
    return [open, await t.focus()];
  } },
  "two widgets, one action": { html: box(host(["a", "b"]) + input() + host(["c", "d"]).replace('id="w"', 'id="v"') + input({ id: "v--change" })), async run(t) {
    await start(t);
    await t.ev("sort('b', 'a'); uxBridge.instances.v.handle.set(['d', 'c']); 0");
    await t.painted();
    await answer(t, []);
    await answer(t, []);
    return sent(t);
  } },
};
