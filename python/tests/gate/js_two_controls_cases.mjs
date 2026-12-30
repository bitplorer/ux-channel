// Cases for test_two_controls.py. `t` is from js_browser.mjs. Nothing has an id unless the case is about ids.
const act = (name, args = {}) => `data-channel-action="${name}" data-channel-args='${JSON.stringify(args)}'`;
// The 280 ms after an answer do not end here: no case depends on how fast it runs.
const slow = "<script>{ const real = setTimeout; window.setTimeout = (f, ms, ...more) => real(f, ms === 280 ? 1e8 : ms, ...more); }</script>";
const region = (inner) => `${slow}<div data-channel-id="r" id="r">${inner}</div>`;
const paint = (html) => ({ op: "morph", target: "#r", html: html.replace(slow, "") });
const options = region(["One", "Two"].map((key) => `<button type="button" ${act("toggle", { key })}>${key}</button>`).join(""));
const rows = (keys, id = "") => region(keys.map((i) => `<div><button type="button" ${id && `id="${id}${i}"`} ${act("del", { i })}>Delete</button></div>`).join(""));
const forms = (...keys) => region(keys.map((i) => `<form><input type="hidden" name="nr" value="${i}"><button type="button" ${act("save")}>Save</button></form>`).join(""));
const submits = (...keys) => region(keys.map((i) => `<form ${act("save", { i })}><input name="item"><button>Save</button></form>`).join(""));
const add = region(`<form><input name="item" id="item"><button type="button" ${act("add")}>Add</button></form>`);

const said = (t) => t.ev("document.getElementById('ux-channel-toasts') ? document.getElementById('ux-channel-toasts').textContent : ''");
async function press(t, nth) {
  const [x, y] = await t.ev(`(() => { const b = document.querySelectorAll("#r button")[${nth}].getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2]; })()`);
  await t.at(x, y);
  return [x, y];
}
async function enter(t, nth) { await t.ev(`document.querySelectorAll("#r button")[${nth}].focus()`); await t.key("Enter"); }
// The first press, its answer, and the second press at the same place, whatever is there now.
async function twice(t, html) {
  const at = await press(t, 0);
  await t.answer([paint(html)]);
  await t.at(...at);
  return [await t.sent(), await said(t)];
}
const pair = (how, before, after) => ({ html: before, async run(t) {
  await how(t, 0);
  await t.answer(after ? [paint(after)] : []);
  await how(t, 1);
  return [await t.sent(), await said(t)];
} });

const row = (i, value = "") => `<form><input name="item" value="${value}"><button type="button" ${act("save", { i })}>Save</button></form>`;
const list = (...keys) => region(keys.map((i) => row(i, "v" + i)).join(""));
const bare = (...values) => region(values.map((v) => `<form><input name="item" value="${v}"></form>`).join(""));
const radios = region(["a", "b", "c"].map((v) => `<input type="radio" name="size" value="${v}">`).join(""));
const search = (value) => region(`<input name='q"]' value="${value}">`);
const at = (t) => t.ev("[[...document.querySelectorAll('input')].indexOf(document.activeElement), document.activeElement.value, document.activeElement.selectionStart]");
const stays = (before, selector, after, select = true) => ({ html: before, async run(t) {
  await t.ev(`{ const el = document.querySelectorAll(${JSON.stringify(selector[0])})[${selector[1]}]; el.focus(); ${select ? "el.setSelectionRange(1, 1);" : ""} }`);
  await t.push(paint(after));
  return at(t);
} });

export const cases = {
  "two options": pair(press, options, options),
  "two options, nothing painted": pair(press, options),
  "two options with the keyboard": pair(enter, options, options),
  "two options at once": { html: options, async run(t) {
    await press(t, 0); await press(t, 1); await press(t, 0);
    return [await t.sent(), await said(t)];
  } },
  "one option twice": { html: options, run: (t) => twice(t, options) },
  "one option twice with the keyboard": { html: options, async run(t) {
    await enter(t, 0); await t.answer([paint(options)]); await enter(t, 0);
    return [await t.sent(), await said(t)];
  } },
  "the next row came under the pointer": { html: rows([1, 2]), run: (t) => twice(t, rows([2])) },
  "the next row came under the pointer, with ids": { html: rows([1, 2], "row"), run: (t) => twice(t, rows([2], "row")) },
  "the next form came under the pointer": { html: submits(1, 2), run: (t) => twice(t, submits(2)) },
  "two rows without args": pair(press, forms(1, 2), forms(1, 2)),
  "two rows without args with the keyboard": pair(enter, forms(1, 2), forms(1, 2)),
  "the answer emptied the field": { html: add, async run(t) {
    await t.click("item"); await t.key("a");
    return twice(t, add);
  } },

  "focus: the field of its row": stays(list(1, 2, 3), ["input", 1], list(1, 2, 3)),
  "focus: a row came on top": stays(list(1, 2), ["input", 1], list(3, 1, 2)),
  "focus: its row is gone": { html: list(1, 2, 3), async run(t) {
    await t.ev("document.querySelectorAll('input')[2].focus()");
    await t.push(paint(list(1, 2)));
    return at(t);
  } },
  "focus: rows that look the same": stays(bare("xx", "xx", "xx"), ["input", 1], bare("xx", "xx", "xx")),
  "focus: a radio button": stays(radios, ["input", 1], radios, false),
  "focus: the only field of its name": stays(search("old"), ["input", 0], search("new")),
};
