// Cases for test_two_controls.py. `t` is from js_browser.mjs. Nothing has an id unless the case is about ids.
const act = (name, args = {}) => `data-channel-action="${name}" data-channel-args='${JSON.stringify(args)}'`;
// The 280 ms after an answer end when a case says so: none depends on how fast it runs.
const slow = "<script>{ const real = setTimeout; window.pauses = []; window.setTimeout = (f, ms, ...more) => ms === 280 ? pauses.push(f) : real(f, ms, ...more); }</script>";
const region = (inner) => `${slow}<div data-channel-id="r" id="r">${inner}</div>`;
const paint = (html) => ({ op: "morph", target: "#r", html: html.replace(slow, "") });
const options = region(["One", "Two"].map((key) => `<button type="button" ${act("toggle", { key })}>${key}</button>`).join(""));
const rows = (keys, id = "") => region(keys.map((i) => `<div><button type="button" ${id && `id="${id}${i}"`} ${act("del", { i })}>Delete</button></div>`).join(""));
const forms = (...keys) => region(keys.map((i) => `<form><input type="hidden" name="nr" value="${i}"><button type="button" ${act("save")}>Save</button></form>`).join(""));
const submits = (...keys) => region(keys.map((i) => `<form ${act("save", { i })}><input name="item"><button>Save</button></form>`).join(""));
const group = (...keys) => region(`<div role="toolbar" data-channel-keys>${keys.map((i) => `<button type="button" ${act("del", { i })}>${i}</button>`).join("")}</div>`);
const many = region(`<form>${"<input name=item>".repeat(400)}</form>`);
const add = region(`<form><input name="item" id="item"><button type="button" ${act("add")}>Add</button></form>`);

const said = (t) => t.ev("document.getElementById('ux-channel-toasts') ? document.getElementById('ux-channel-toasts').textContent : ''");
async function press(t, nth) {
  const [x, y] = await t.ev(`(() => { const b = document.querySelectorAll("#r button")[${nth}].getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2]; })()`);
  await t.at(x, y);
  return [x, y];
}
// The visitor goes to the button by Tab.
async function enter(t, nth) {
  await t.ev(`document.querySelectorAll("#r button")[${nth}].focus()`);
  await t.key("Tab"); await t.key("Tab", { modifiers: 8 });
  await t.key("Enter");
}
// The first press, its answer, and the second press at the same place, whatever is there now.
async function twice(t, html) {
  const at = await press(t, 0);
  await t.answer([paint(html)]);
  await t.at(...at);
  return [await t.sent(), await said(t)];
}
// As a script does it, and some assistive technology: no pointer and no key comes before the click.
const click = (t, nth) => t.ev(`document.querySelectorAll("#r button")[${nth}].click()`);
const half = (t, type, key) => t.input("Key", { type, key, code: key, windowsVirtualKeyCode: { Enter: 13, Shift: 16, " ": 32 }[key], ...(type === "keyDown" && key !== "Shift" && { text: key === " " ? key : "\r" }) });
// Another key comes up while space is down for the second press.
const overlap = (first, other) => ({ html: group(1, 2, 3), async run(t) {
  await t.ev(`document.querySelectorAll("#r button")[0].focus()`);
  await half(t, "keyDown", other);
  if (first !== other) await t.key(first);
  await t.answer([paint(group(2, 3))]);
  await half(t, "keyDown", " "); await half(t, "keyUp", other); await t.painted();
  await half(t, "keyUp", " "); await t.painted();
  return [await t.sent(), await said(t)];
} });
// A press of the mouse, of a finger or of space, in two halves.
const middle = (t, nth) => t.ev(`(() => { const b = document.querySelectorAll("#r button")[${nth}].getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2]; })()`);
const holds = {
  mouse: async (t, nth) => {
    const [x, y] = await middle(t, nth), go = (type) => t.input("Mouse", { type, x, y, button: "left", clickCount: 1 });
    await go("mousePressed");
    return () => go("mouseReleased");
  },
  touch: async (t, nth) => {
    const [x, y] = await middle(t, nth);
    await t.input("Touch", { type: "touchStart", touchPoints: [{ x, y }] });
    return () => t.input("Touch", { type: "touchEnd", touchPoints: [] });
  },
  space: async (t) => { await half(t, "keyDown", " "); return () => half(t, "keyUp", " "); },
};
const over = (t) => t.ev("pauses.forEach((end) => end())");
// The first press and its answer. Then the second press on button `nth`, with the end of the 280 ms at `end`.
const held = (kind, end, nth, before, after) => ({ html: before, async run(t) {
  await t.ev(`document.querySelectorAll("#r button")[0].focus()`);
  await (await holds[kind](t, 0))(); await t.painted();
  let up = end === "in the call" && await holds[kind](t, nth);
  await t.answer([paint(after)]);
  if (end === "before") await over(t);
  up = up || await holds[kind](t, nth);
  if (end !== "before") await over(t);
  await up(); await t.painted();
  return [await t.sent(), await said(t)];
} });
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

// The first press is on #o. Its answer brings something else and puts the focus there, as a menu that opens does.
const opener = `<button type="button" id="o" ${act("toggle")} aria-haspopup="listbox" aria-expanded="false" aria-controls="p">Pick</button>`;
const picks = ["One", "Two"].map((key) => `<button type="button" role="option" ${act("pick", { key })}>${key}</button>`).join("");
const choice = (open) => region(`${opener.replace("false", open)}<div id="p" role="listbox" data-channel-popover="o" data-channel-keys ${open ? "" : "hidden"}>${picks}</div>`);
const other = `<button type="button" id="y" ${act("allow")}>Allow all</button>`;
const beside = (inner) => region(opener + inner);
const opens = [paint(choice(true))];
const goes = (inner, target = "#x") => [paint(beside(inner)), { op: "focus", target }];
const first = async (t, key = "Enter") => { await t.ev("o.focus()"); await t.key(key); };
const seen = async (t) => [await t.sent(), await said(t)];
const enters = (ops, second = ["Enter"], key = "Enter", result = {}) => ({ html: choice(false) + other, async run(t) {
  await first(t, key);
  await t.answer(ops, result);
  for (const next of second) await t.key(next);
  return seen(t);
} });
// Escape closes the list with the control that also opens it. Its answer is there, and then the visitor goes on.
const escaped = (...next) => ({ html: choice(true), async run(t) {
  await t.ev(`document.querySelector("[role=option]").focus()`);
  await t.key("Escape");
  await t.answer([paint(choice(false))]);
  for (const key of next) await (key === "answer" ? t.answer() : key === "mouse" ? press(t, 0) : t.key(key));
  return [...await seen(t), await t.focus()];
} });
const link = `<a id="x" href="#there">There</a>`;
const box = `<input type="checkbox" id="x" name="all" ${act("all")} data-channel-on="change">`;

export const cases = {
  "two options": pair(press, options, options),
  "two options, nothing painted": pair(press, options),
  "two options with the keyboard": pair(enter, options, options),
  "two options without a press": pair(click, options, options),
  "two options, the second without a press": { html: options, async run(t) {
    await enter(t, 0); await t.answer([paint(options)]); await click(t, 1);
    return [await t.sent(), await said(t)];
  } },
  "one option twice without a press": { html: options, async run(t) {
    await click(t, 0); await t.answer([paint(options)]); await click(t, 0);
    return [await t.sent(), await said(t)];
  } },
  "the next row without a press": { html: rows([1, 2]), async run(t) {
    await click(t, 0); await t.answer([paint(rows([2]))]); await click(t, 0);
    return [await t.sent(), await said(t)];
  } },
  "two options at once": { html: options, async run(t) {
    await press(t, 0); await press(t, 1); await press(t, 0);
    return [await t.sent(), await said(t)];
  } },
  "one option twice": { html: options, run: (t) => twice(t, options) },
  "one option twice with the keyboard": { html: options, async run(t) {
    await enter(t, 0); await t.answer([paint(options)]);
    await t.ev(`document.querySelectorAll("#r button")[0].focus()`); await t.key("Enter");
    return [await t.sent(), await said(t)];
  } },
  "one option tapped twice": { html: options, async run(t) {
    await (await holds.touch(t, 0))(); await t.painted(); await t.answer([paint(options)]);
    await (await holds.touch(t, 0))(); await t.painted();
    return [await t.sent(), await said(t)];
  } },
  "one option twice, Tab in between": { html: options, async run(t) {
    await enter(t, 0); await t.answer([paint(options)]); await enter(t, 0);
    return [await t.sent(), await said(t)];
  } },
  "one page key twice": { html: region(`<button type="button" ${act("toggle", { key: "One" })} data-channel-shortcut aria-keyshortcuts="Control+K">One</button>`), async run(t) {
    const both = async () => { await t.key("Control"); await t.key("k", { modifiers: 2 }); };
    await both(); await t.answer(); await both();
    return [await t.sent(), await said(t)];
  } },
  "one option twice, Shift is held": { html: options, async run(t) {
    const shift = (more) => t.input("Key", { type: "keyDown", key: "Shift", code: "ShiftLeft", windowsVirtualKeyCode: 16, ...more });
    await shift(); await press(t, 0); await t.answer([paint(options)]);
    await shift({ autoRepeat: true }); await press(t, 0); await half(t, "keyUp", "Shift");
    return [await t.sent(), await said(t)];
  } },
  "Enter in a field, then the button": { html: submits(1), async run(t) {
    await t.ev(`document.querySelector("#r input").focus()`);
    await t.key("Enter"); await t.answer([paint(submits(1))]); await press(t, 0);
    return [await t.sent(), await said(t)];
  } },
  "after Escape: up": escaped("ArrowUp"),
  "after Escape: Shift, then up": escaped("Shift", "ArrowUp"),
  "after Escape: Enter": escaped("Enter"),
  "after Escape: a click": escaped("mouse"),
  "after Escape: up twice": escaped("ArrowUp", "answer", "ArrowUp"),
  "after Escape: a double click": escaped("mouse", "answer", "mouse"),
  "the next row came under the pointer": { html: rows([1, 2]), run: (t) => twice(t, rows([2])) },
  "the next row came under the pointer, with ids": { html: rows([1, 2], "row"), run: (t) => twice(t, rows([2], "row")) },
  "the next form came under the pointer": { html: submits(1, 2), run: (t) => twice(t, submits(2)) },
  // Without Idiomorph the button and the focus are gone, and there is nothing to say.
  "the next row came under the focus": { html: rows([1, 2]), async run(t) {
    await enter(t, 0); await t.answer([paint(rows([2]))]); await t.key("Enter");
    return [await t.sent(), !!(await said(t)) || await t.ev("document.activeElement === document.body")];
  } },
  "the next item got the focus": { html: group(1, 2, 3), async run(t) {
    await enter(t, 0); await t.answer([paint(group(2, 3))]); await t.key("Enter");
    const seen = [await t.sent(), await said(t)];
    await t.key("ArrowRight"); await t.key("Enter");
    return [...seen, await t.sent()];
  } },
  "the next item got the focus, with space": { html: group(1, 2, 3), async run(t) {
    await t.ev(`document.querySelectorAll("#r button")[0].focus()`);
    await t.key(" "); await t.answer([paint(group(2, 3))]); await t.key(" ");
    return [await t.sent(), await said(t)];
  } },
  "the next item got the focus, Enter comes up late": overlap("Enter", "Enter"),
  "the next item got the focus, Shift comes up late": overlap(" ", "Shift"),
  "held over the end: mouse": held("mouse", "during", 0, rows([1, 2]), rows([2])),
  "held over the end: touch": held("touch", "during", 0, rows([1, 2]), rows([2])),
  "held over the end: space": held("space", "during", 0, group(1, 2, 3), group(2, 3)),
  // Without Idiomorph the pressed button is gone, and no click comes.
  "held from before the answer: space": { html: group(1, 2, 3), run: async (t) => (await held("space", "in the call", 0, "", group(2, 3)).run(t))[0] },
  "held over the end, on another option: mouse": held("mouse", "during", 1, options, options),
  "held over the end, on another option: touch": held("touch", "during", 1, options, options),
  "pressed after the end: mouse": held("mouse", "before", 0, rows([1, 2]), rows([2])),
  "pressed after the end: touch": held("touch", "before", 0, rows([1, 2]), rows([2])),
  "pressed after the end: space": held("space", "before", 0, group(1, 2, 3), group(2, 3)),
  "a long press": { html: options, async run(t) {
    const up = await holds.mouse(t, 0);
    await t.ev("new Promise((done) => setTimeout(done, 700))");
    await up(); await t.painted();
    return [await t.sent(), await said(t)];
  } },
  "a held Enter": { html: rows([1, 2, 3]), async run(t) {
    await enter(t, 0); await t.key("Enter", { autoRepeat: true }); await t.answer([paint(rows([2, 3]))]);
    await t.key("Enter", { autoRepeat: true });
    await t.ev("pauses.forEach((end) => end())");
    await t.key("Enter", { autoRepeat: true });
    return t.sent();
  } },
  "a held Enter in a field": { html: add, async run(t) {
    await t.ev("item.focus()"); await t.key("a"); await t.key("Enter"); await t.answer([paint(add)]);
    await t.ev("pauses.forEach((end) => end())");
    await t.key("Enter", { autoRepeat: true });
    return t.sent();
  } },
  "a held Enter outside of its form": { html: region(`<form id="f" ${act("save")}></form><input name="item" form="f" id="item"><button form="f" id="go">Save</button>`), async run(t) {
    const seen = [];
    for (const id of ["item", "go"]) {
      await t.ev(`${id}.focus()`); await t.key("Enter"); await t.answer([]);
      await t.ev("pauses.forEach((end) => end())");
      await t.key("Enter", { autoRepeat: true });
      seen.push((await t.sent()).length);
      await t.ev("calls.forEach((c) => c.open && c.answer())"); await t.painted();
      await t.ev("pauses.forEach((end) => end())");
    }
    return seen;
  } },
  "into a list: Enter": enters(opens),
  "into a list: space": enters(opens, [" "], " "),
  "into a list: Enter, then space": enters(opens, [" "]),
  "into a list: three times": enters(opens, ["Enter", "Enter"]),
  "into a list: an arrow key first": enters(opens, ["ArrowDown", "Enter"]),
  "into a list: opened with an arrow key": enters(opens, ["Enter"], "ArrowDown"),
  "into a list: opened with the mouse": { html: choice(false), async run(t) {
    await press(t, 0); await t.answer(opens); await t.key("Enter");
    return seen(t);
  } },
  "into a list: then a click without a press": { html: choice(false), async run(t) {
    await first(t); await t.answer(opens); await click(t, 1);
    return seen(t);
  } },
  "into a list: then the mouse": { html: choice(false), async run(t) {
    await first(t); await t.answer(opens); await press(t, 1);
    return seen(t);
  } },
  "into a list: after the end": { html: choice(false), async run(t) {
    await first(t); await t.answer(opens); await over(t); await t.key("Enter");
    return seen(t);
  } },
  "a focus op: another action": enters(goes(`<button type="button" id="x" ${act("allow")}>Allow all</button>`)),
  "a focus op: Tab first": enters(goes(`<button type="button" id="x" ${act("allow")}>Allow all</button><button type="button" ${act("deny")}>Deny</button>`), ["Tab", "Enter"]),
  "a focus op: with a refusal": enters([{ op: "focus", target: "#y" }], ["Enter"], "Enter", { ok: false, error: { code: "forbidden", message: "" } }),
  "a focus op: the next form": enters(goes(`<form ${act("next")}><input name="item" id="x"><button>Next</button></form>`)),
  "a focus op: a changed form": { html: choice(false), async run(t) {
    await first(t); await t.answer(goes(`<form ${act("next")}><input name="item" id="x"><button>Next</button></form>`));
    await t.ev("x.value = 'spoken'; x.dispatchEvent(new Event('input', { bubbles: true }))"); // no key
    await t.key("Enter");
    return seen(t);
  } },
  "a focus op: a link": { html: choice(false), async run(t) {
    await first(t); await t.answer(goes(link)); await t.key("Enter");
    const now = await t.ev("location.hash");
    await over(t); await t.key("Enter");
    return [now, await t.ev("location.hash"), ...await seen(t)];
  } },
  "a focus op: a checkbox": { html: choice(false), async run(t) {
    await first(t, " "); await t.answer(goes(box)); await t.key(" ");
    return [await t.ev("x.checked"), ...await seen(t)];
  } },
  "a focus op: a checkbox, after a click": { html: choice(false), async run(t) {
    await press(t, 0); await t.answer(goes(box)); await t.key(" ");
    await t.until("calls.length === 2");
    return [await t.ev("x.checked"), ...await seen(t)];
  } },
  // The first part of the answer moves the focus, the second part never ends.
  "a slow answer": { html: choice(false), async run(t) {
    await t.ev("uxChannel.registerOp('slow', () => new Promise(() => {}))");
    await first(t); await t.answer([...goes(other, "#y"), { op: "slow" }]); await t.key("Enter");
    const early = await t.sent();
    await over(t); await t.key("Enter");
    return [early, ...await seen(t)];
  } },
  "the same button with another action": enters([paint(choice(false).replace('"toggle"', '"stop"'))]),
  "a checkbox opens it": { html: region(box) + other, async run(t) {
    await t.ev("x.focus()"); await t.key(" ");
    await t.answer([{ op: "focus", target: "#y" }]); await t.key(" ");
    return seen(t);
  } },
  "a checkbox opens a button with its action": { html: region(box) + `<button type="button" id="y" ${act("all", { sure: 1 })}>Sure</button>`, async run(t) {
    await t.ev("x.focus()"); await t.key(" ");
    await t.answer([{ op: "focus", target: "#y" }]); await t.key(" ");
    return seen(t);
  } },
  "a checkbox twice": { html: region(box), async run(t) {
    await t.ev("x.focus()"); await t.key(" ");
    await t.answer([paint(region(box.replace("{}", '{"on":1}').replace("<input", "<input checked")))]); await t.key(" ");
    await t.until("calls.length === 2");
    return [await t.ev("x.checked"), ...await seen(t)];
  } },
  "a script clicks while Enter is down": { html: choice(false) + link, async run(t) {
    await t.ev("o.focus()"); await half(t, "keyDown", "Enter");
    await t.answer(opens);
    await t.ev("x.click()"); await click(t, 1); await half(t, "keyUp", "Enter");
    return [await t.ev("location.hash"), ...await seen(t)];
  } },
  "a focus op: a form without an action": { html: choice(false), async run(t) {
    await t.ev("window.taken = []; window.addEventListener('submit', (ev) => { taken.push(ev.defaultPrevented); ev.preventDefault(); })");
    await first(t); await t.answer(goes(`<form><input name="item" id="x"></form>`)); await t.key("Enter");
    await over(t); await t.key("Enter");
    return [await t.ev("taken"), ...await seen(t)];
  } },
  "the event of a widget that got the focus": { html: choice(false), async run(t) {
    await first(t);
    await t.answer(goes(`<div id="w"><button type="button" id="x">w</button></div><button type="button" hidden id="w--change" ${act("move")}></button>`));
    await t.ev(`window.ended = 0; x.addEventListener("click", () => uxChannel.sendEvent("w", "change", { values: {}, over: () => ended++ }))`);
    await t.key("Enter"); await t.answer();
    return [await t.sent(), await t.ev("ended")];
  } },
  "a text that is left while Enter is down": { html: region(`<form><input name="note" id="i" ${act("note")} data-channel-on="blur"><button ${act("save")}>Save</button></form>`) + other, async run(t) {
    await t.ev("i.focus()"); await t.key("a"); await half(t, "keyDown", "Enter");
    await t.answer(); await t.ev("y.focus()"); await half(t, "keyUp", "Enter"); await t.painted();
    return seen(t);
  } },
  // The second save waits for the first one. When it goes out the visitor is on another control.
  "a call that waited": { html: region(`<form ${act("save")}><input name="item" id="i"><button>Save</button></form><button type="button" id="z" ${act("other")}>z</button>`), async run(t) {
    await t.ev("i.focus()"); await t.key("a"); await t.key("Enter"); await t.key("b"); await t.key("Enter");
    await t.key("Tab"); await t.key("Tab");
    await t.answer(); await t.answer();
    await t.key("Enter");
    return seen(t);
  } },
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
  "focus: the only field, of another record": { html: region(`<section>${row(1, "v1")}</section>`), async run(t) {
    await t.ev("document.querySelector('input').focus()");
    await t.push(paint(region(`<article>${row(2, "v2")}</article>`)));
    return at(t);
  } },
  "focus: many fields of one name": { html: many, async run(t) {
    await t.ev("document.querySelectorAll('input')[7].focus()");
    await t.ev("window.reads = 0; { const real = Element.prototype.getAttribute; Element.prototype.getAttribute = function (n) { reads++; return real.call(this, n); }; } 1");
    await t.push(paint(many));
    return [(await at(t))[0], await t.ev("reads < 60000 || reads")];
  } },
  "focus: the only field of its name": stays(search("old"), ["input", 0], search("new")),
};
