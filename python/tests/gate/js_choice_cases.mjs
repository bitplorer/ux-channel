// Cases for test_refused_choice.py. `t` is from js_browser.mjs.
const act = (name, args = {}) => `data-channel-action="${name}" data-channel-args='${JSON.stringify(args)}'`;
const live = (name, args) => act(name, args) + ' data-channel-on="change"';
const region = (inner) => `<div data-channel-id="r" id="r">${inner}</div>`;
const radios = (on) => region(["a", "b", "c"].map((v) => `<input type="radio" name="size" id="${v}" value="${v}" ${live("size", { to: v })} ${v === on ? "checked" : ""}>`).join(""));
const box = (on) => region(`<input type="checkbox" id="box" name="news" ${live("news")} ${on ? "checked" : ""}>`);
const list = region(`<select id="list" name="land" ${live("land")}><option value="x">X</option><option value="y" selected>Y</option><option value="z">Z</option></select>`);
const filter = region(`<form id="f" ${live("filter")}><input id="word" name="word" value="old"><input type="checkbox" id="box" name="new"><select id="list" name="land"><option>x</option><option>y</option></select></form>`);
const no = (code, more) => ({ ok: false, error: { code, message: "no", ...more } });
const chosen = (t) => t.ev("[...document.querySelectorAll('input[type=radio]')].filter((e) => e.checked).map((e) => e.id).join()");
const choose = (t, value) => t.ev(`list.value = "${value}"; list.dispatchEvent(new Event("change", { bubbles: true })); 1`);
const count = (t, n) => t.until(`calls.length >= ${n}`);
// The answer of call number n.
async function answer(t, n, ops, result) {
  await count(t, n);
  await t.ev(`calls[${n - 1}].answer(${JSON.stringify(ops)}, ${JSON.stringify(result || {})})`);
  await t.painted();
}

export const cases = {
  "radio: refused, and once more": { html: radios("a"), async run(t) {
    await t.click("b");
    await answer(t, 1, [], no("forbidden"));
    const back = await chosen(t);
    await t.click("b");
    await answer(t, 2, []);
    return [back, await chosen(t), await t.sent()];
  } },
  "radio: none was chosen": { html: radios(""), async run(t) { await t.click("b"); await answer(t, 1, [], no("validation")); return chosen(t); } },
  "radio: back to the last accepted one": { html: radios("a"), async run(t) {
    await t.click("b");
    await answer(t, 1, []);
    await t.click("c");
    await answer(t, 2, [], no("forbidden"));
    return chosen(t);
  } },
  "radio: a paint counts more than an accepted one": { html: radios("a"), async run(t) {
    await t.click("b");
    await answer(t, 1, []);
    await t.push({ op: "morph", target: "#r", html: radios("a") });
    await t.click("c");
    await answer(t, 2, [], no("forbidden"));
    return chosen(t);
  } },
  "radio: a newer choice wins": { html: radios("a"), async run(t) {
    await t.click("b");
    await count(t, 1);
    await t.click("c");
    await answer(t, 1, [], no("forbidden"));
    const now = await chosen(t);
    await answer(t, 2, []);
    return [now, await chosen(t)];
  } },
  "radio: the newer one refused first": { html: radios("a"), async run(t) {
    await t.click("b");
    await count(t, 1);
    await t.click("c");
    await answer(t, 2, [], no("forbidden"));
    const now = await chosen(t);
    await answer(t, 1, []);
    return [now, await chosen(t)];
  } },
  "radio: another group stays": { html: radios("a") + `<form><input type="radio" name="size" id="d"><input type="radio" name="size" id="e" checked></form>`, async run(t) {
    await t.click("d");
    await t.click("b");
    await answer(t, 1, [], no("forbidden"));
    return chosen(t);
  } },
  "checkbox": { html: box(true), async run(t) {
    await t.click("box");
    await answer(t, 1, [], no("internal"));
    return t.ev("box.checked");
  } },
  "checkbox: what the answer paints stays": { html: box(true), async run(t) {
    await t.click("box");
    await answer(t, 1, [{ op: "morph", target: "#r", html: box(false) }], no("validation"));
    return t.ev("box.checked");
  } },
  "select": { html: list, async run(t) {
    await choose(t, "z");
    await answer(t, 1, [], no("forbidden"));
    return t.ev("list.value");
  } },
  "select: refused after one that was replaced": { html: list, async run(t) {
    await choose(t, "x");
    await answer(t, 1, []);
    await choose(t, "y");
    await count(t, 2);
    await choose(t, "z"); // nobody reads the answer of y any more
    await count(t, 3);
    await answer(t, 3, [], no("forbidden"));
    const seen = [await t.ev("list.value"), await t.ev("document.getElementById('ux-channel-toasts').textContent.includes('Check before you go on')")];
    await choose(t, "x"); // still unknown
    await answer(t, 4, [], no("forbidden"));
    seen.push(await t.ev("list.value"));
    await choose(t, "y");
    await answer(t, 5, []);
    await choose(t, "z");
    await answer(t, 6, [], no("forbidden"));
    return [...seen, await t.ev("list.value")];
  } },
  "select: replaced, refused and painted": { html: list, async run(t) {
    await choose(t, "x");
    await count(t, 1);
    await choose(t, "z");
    await answer(t, 2, [{ op: "morph", target: "#r", html: list }], no("forbidden"));
    return [await t.ev("list.value"), await t.ev("!!document.getElementById('ux-channel-toasts') && document.getElementById('ux-channel-toasts').textContent.includes('Check before you go on')")];
  } },
  "a form: only the wrong field goes back": { html: filter, async run(t) {
    await t.click("box");
    await choose(t, "y");
    await answer(t, 1, [], no("validation", { fields: { word: ["missing"], land: ["not there"] } }));
    return t.ev("[box.checked, list.value]");
  } },
  "select: refused after a time limit": { html: list, async run(t) {
    await choose(t, "x");
    await answer(t, 1, [], no("timeout"));
    await choose(t, "z");
    await answer(t, 2, [], no("forbidden"));
    return t.ev("list.value");
  } },
  "select: painted by itself": { html: list, async run(t) {
    await choose(t, "x");
    await answer(t, 1, []);
    await t.push({ op: "morph", target: "#list", html: list.replace(/^<div[^>]*>|<\/div>$/g, "") });
    await choose(t, "z");
    await answer(t, 2, [], no("forbidden"));
    return t.ev("list.value");
  } },
  "radio: set by set_attr": { html: radios(""), async run(t) {
    await t.click("b");
    await answer(t, 1, []);
    await t.push({ op: "set_attr", target: "#a", attrs: { checked: true } });
    await t.click("c");
    await answer(t, 2, [], no("forbidden"));
    return chosen(t);
  } },
  "radio: answered in the other order": { html: radios("a"), async run(t) {
    await t.click("b");
    await count(t, 1);
    await t.click("c");
    await answer(t, 2, []);
    await answer(t, 1, []);
    await t.click("a");
    await answer(t, 3, [], no("forbidden"));
    return chosen(t);
  } },
  "radio: an old answer after a refused one": { html: radios("a"), async run(t) {
    await t.click("b");
    await count(t, 1);
    await t.click("c");
    await answer(t, 2, []);
    await t.click("a");
    await answer(t, 3, [], no("forbidden"));
    await answer(t, 1, []); // older than c
    await t.click("a");
    await answer(t, 4, [], no("forbidden"));
    return chosen(t);
  } },
  "outcome not known": { html: list, async run(t) {
    const seen = [];
    let n = 0;
    for (const code of ["timeout", "unavailable", "render_error", "cancelled"]) {
      await choose(t, n % 2 ? "x" : "z");
      await answer(t, ++n, [], no(code));
      seen.push(await t.ev("list.value"));
    }
    return seen;
  } },
  "not started": { html: list, async run(t) {
    await choose(t, "z");
    await answer(t, 1, [], no("unavailable", { retryable: true }));
    return t.ev("list.value");
  } },
  "connection lost": { html: list, async run(t) {
    await choose(t, "z");
    await count(t, 1);
    await t.ev("calls[0].fail()");
    await t.painted();
    return [await t.ev("list.value"), await t.ev("document.getElementById('ux-channel-toasts').textContent")];
  } },
  "an answer that is no Result": { html: list, async run(t) {
    await t.ev(`window.plain = (status) => { window.fetch = async () => ({ ok: false, status, headers: { get: () => "text/html" }, text: async () => "x" }); }; 1`);
    const seen = [];
    for (const status of [403, 500]) {
      await t.ev(`plain(${status})`);
      await choose(t, "z");
      await t.until("document.getElementById('ux-channel-toasts') && document.getElementById('ux-channel-toasts').textContent.includes('(" + status + ")')");
      await t.painted();
      seen.push(await t.ev("list.value"));
    }
    return seen;
  } },
  "a form that sends on change": { html: filter, async run(t) {
    await t.ev("word.focus(); word.select(); 1");
    await t.input("Key", { type: "keyDown", key: "n", code: "n", text: "n" });
    await t.click("box");
    await answer(t, 2, [], no("forbidden")); // the text went out first, by itself
    return t.ev("[word.value, box.checked, list.value]");
  } },
  "a form that is submitted keeps its choices": { html: region(`<form id="f" ${act("save")}><input type="checkbox" id="box" name="news"><button id="go">Save</button></form>`), async run(t) {
    await t.click("box");
    await t.click("go");
    await answer(t, 1, [], no("validation"));
    return t.ev("box.checked");
  } },
};
