// Cases for test_arrow_keys.py. `t` is from js_browser.mjs.
// No item has an id, as in the components: a paint must find it again without one.
const act = (name, args = {}) => `data-channel-action="${name}" data-channel-args='${JSON.stringify(args)}'`;
const region = (inner, more = "") => `<div data-channel-id="r" id="r" ${more}>${inner}</div>`;
const item = (role, name, more = "") => `<button type="button" role="${role}" ${act("pick", { key: name })} ${more}>${name}</button>`;
const items = (role, ...names) => names.map((name) => item(role, name)).join("");
const opener = (open, more = "") => `<button type="button" id="o" ${act("toggle")} aria-haspopup="menu" aria-expanded="${open}" aria-controls="p" ${more}>Menu</button>`;
const menuItems = items("menuitem", "Copy", "Cut", "Delete");
// Two ways to close: `hidden` as in Dropdown, or not in the page as in Select.
const menu = (open, inner = menuItems) => region(`<button id="before">b</button>${opener(open)}<div id="p" role="menu" data-channel-popover="o" data-channel-keys ${open ? "" : "hidden"}>${inner}</div><button id="after">a</button>`);
const select = (open, inner) => region(`<input id="text"><button type="button" id="o" ${act("toggle")} aria-haspopup="listbox" aria-expanded="${open}" ${open ? `aria-controls="p"` : ""}>Pick</button>
  ${open ? `<div id="p" role="listbox" data-channel-popover="o" data-channel-keys>${inner}</div>` : ""}`);
const options = item("option", "Asia") + `<div role="group">${item("option", "Europe", `aria-selected="true"`)}</div>` + item("option", "Africa");
const tabs = (more = "", inner = item("tab", "One") + item("tab", "Two", `aria-selected="true"`) + item("tab", "Three")) =>
  region(`<button id="before">b</button><div role="tablist" data-channel-keys ${more}>${inner}</div><button id="after">a</button>`);
const bar = (open) => region(`<div role="menubar" data-channel-keys>${["file", "edit"].map((name) => `<div role="none">
  <button type="button" role="menuitem" id="${name}" ${act(name)} aria-haspopup="menu" aria-controls="${name}-menu" aria-expanded="${open === name}">${name}</button>
  <div role="menu" id="${name}-menu" data-channel-popover="${name}" data-channel-keys ${open === name ? "" : "hidden"}>${items("menuitem", name + " 1", name + " 2")}</div></div>`).join("")}</div>`);
const hits = items("option", "Oak", "Olive");
const search = (list, more = `type="search"`) => `<form role="search"><input id="q" name="q" value="ab" aria-controls="hits" ${act("search")} data-channel-on="input delay:300" ${more}>
  <button type="submit" hidden ${act("take")}>Take</button></form>${list && `<div id="hits" role="listbox" data-channel-keys>${list}</div>`}`;
const combo = (open) => region(`<button type="button" id="o" ${act("toggle")} aria-expanded="${open}" ${open ? `aria-controls="p"` : ""}>Pick</button>${open ? `<div id="p" data-channel-popover="o">${search(hits)}</div>` : ""}`);
const paint = (html) => ({ op: "morph", target: "#r", html });

const at = (t) => t.ev("document.activeElement.id || (document.activeElement === document.body ? 'BODY' : document.activeElement.textContent)");
const stops = (t) => t.ev("[...document.querySelectorAll('[data-channel-keys] [tabindex=\"0\"]')].filter((e) => e.getClientRects().length).map((e) => e.id || e.textContent)");
const focus = (t, text) => t.ev(`[...document.querySelectorAll('[role] button, button[role]')].find((b) => b.textContent === '${text}').focus()`);
async function walk(t, ...keys) {
  const seen = [];
  for (const key of keys) { await t.key(key); seen.push(await at(t)); }
  return seen;
}
// The visitor looks at the menu before the next key: the 280 ms in which an Enter is a second one are over at once.
async function openMenu(t, html) {
  await t.ev("{ const real = setTimeout; window.setTimeout = (f, ms, ...more) => real(f, ms === 280 ? 0 : ms, ...more); o.focus(); }");
  await t.key("Enter"); await t.answer([paint(html)]);
}

// Without Idiomorph the field is a new one after the paint.
const painted = (...keys) => ({ html: region(search(hits)), async run(t) {
  await t.ev("q.focus(); q.setSelectionRange(2, 2)");
  await t.key("ArrowDown");
  await t.push(paint(region(search(hits))));
  for (const key of keys) await t.key(key);
  return t.ev("q.value");
} });
// Nobody can write in the field, so the list is as one without it.
const closed = (more) => ({ html: combo(false), async run(t) {
  await openMenu(t, combo(true).replace(`type="search"`, more));
  return [await at(t), await walk(t, "End", "ArrowUp", "ArrowUp")];
} });

// Escape, then `press` before its answer. How many calls then, where the focus is, and whether the menu shows.
const again = (press, answer = (t) => t.answer([paint(menu(false))]), close = (t) => t.key("Escape")) => ({ html: menu(false), async run(t) {
  await openMenu(t, menu(true));
  await close(t);
  await press(t);
  const waiting = (await t.sent()).length;
  await answer(t);
  if (await t.ev("calls.some((c) => c.open)")) await t.answer([paint(menu(true))]);
  return [waiting, (await t.sent()).length, await at(t), await t.ev("p.getClientRects().length > 0")];
} });

export const cases = {
  "again: click": again((t) => t.click("o")),
  "again: enter": again((t) => t.key("Enter")),
  "again: down": again((t) => t.key("ArrowDown")),
  "again: up": again((t) => t.key("ArrowUp")),
  "again: up, then enter": again(async (t) => { await t.key("ArrowUp"); await t.key("Enter"); }),
  "again: several": again(async (t) => { await t.click("o"); await t.click("o"); await t.key("Enter"); }),
  "again: closed by a click outside": again((t) => t.click("o"), undefined, (t) => t.at(700, 500)),
  "again: the button closed it": again((t) => t.click("o"), undefined, (t) => t.click("o")),
  "again: escape takes it back": again(async (t) => { await t.click("o"); await t.key("Escape"); }),
  "again: went on by key": again(async (t) => { await t.click("o"); await t.key("Tab"); }),
  "again: went on by click": again(async (t) => { await t.click("o"); await t.click("before"); }),
  "again: refused": again((t) => t.click("o"), (t) => t.answer([], { ok: false, error: { code: "forbidden", message: "no" } })),
  "again: no answer": again((t) => t.click("o"), async (t) => { await t.ev("calls[1].fail()"); await t.painted(); }),
  "again: disabled now": again((t) => t.click("o"), (t) => t.answer([paint(menu(false).replace(`id="o"`, `id="o" disabled`))])),
  "again: another button now": again((t) => t.click("o"), (t) => t.answer([paint(menu(false).replace(`id="o"`, `id="o2"`))])),
  "menu": { html: menu(false), async run(t) {
    await openMenu(t, menu(true));
    return [await at(t), await walk(t, "ArrowDown", "ArrowDown", "ArrowDown", "ArrowUp", "Home", "End", "ArrowLeft", "c", "c", "x"), await t.sent()];
  } },
  "menu: Enter chooses once": { html: menu(false), async run(t) {
    await openMenu(t, menu(true));
    await t.key("ArrowDown");
    await t.key("Enter", { autoRepeat: true }); // the key that opened it, still down
    const held = await t.sent();
    await t.key("Enter");
    await t.answer([paint(menu(false))]);
    return [held, await at(t), await t.sent()];
  } },
  "menu: escape": { html: menu(false), async run(t) {
    await openMenu(t, menu(true));
    await t.key("Escape");
    await t.answer([paint(menu(false))]);
    return [await at(t), await t.sent()];
  } },
  "menu: tab": { html: menu(false), async run(t) {
    await openMenu(t, menu(true));
    await t.key("ArrowDown");
    await t.key("Tab");
    return [await at(t), await t.ev("p.getClientRects().length"), await t.sent()];
  } },
  "menu: shift and tab": { html: menu(false), async run(t) {
    await openMenu(t, menu(true));
    await t.key("Tab", { modifiers: 8 });
    return [await at(t), await t.ev("p.getClientRects().length"), await t.sent()];
  } },
  "menu: down opens it": { html: menu(false), async run(t) {
    await t.ev("o.focus()");
    await t.key("ArrowDown");
    await t.key("ArrowDown", { autoRepeat: true });
    await t.key("ArrowDown");
    await t.answer([paint(menu(true))]);
    return [await at(t), await t.sent()];
  } },
  "menu: up opens it at the end": { html: menu(false), async run(t) {
    await t.ev("o.focus()");
    await t.key("ArrowUp");
    await t.key("ArrowUp", { autoRepeat: true });
    await t.answer([paint(menu(true))]);
    return [await at(t), await t.sent()];
  } },
  "menu: a click after a refused up": { html: menu(false), async run(t) {
    await t.ev("o.focus()");
    await t.key("ArrowUp");
    await t.answer([], { ok: false, error: { code: "forbidden", message: "no" } });
    await t.ev("new Promise((r) => setTimeout(r, 300))"); // SIGNAL_COOLDOWN_MS: before, a click is dropped
    await t.click("o");
    await t.answer([paint(menu(true))]);
    return at(t);
  } },
  "menu: down on a button that does not say it is closed": { html: menu(false).replace(`aria-expanded="false"`, ""), async run(t) { await t.ev("o.focus()"); return [await walk(t, "ArrowDown"), await t.sent()]; } },
  "menu: down on another button": { html: menu(false).replace(`<button id="before">`, `<button id="before" ${act("other")}>`), async run(t) { await t.ev("before.focus()"); return [await walk(t, "ArrowDown"), await t.sent()]; } },
  "list: up opens it at the choice": { html: select(false), async run(t) {
    await t.ev("o.focus()");
    await t.key("ArrowUp");
    await t.answer([paint(select(true, options))]);
    return [await at(t), await t.sent()];
  } },
  "menu: opened with the mouse": { html: menu(false), async run(t) {
    await t.click("o");
    await t.answer([paint(menu(true))]);
    return at(t);
  } },
  "menu: opened by a push": { html: menu(false), async run(t) {
    await t.ev("before.focus()");
    await t.push(paint(menu(true)));
    return at(t);
  } },
  "menu: another element names the panel": { html: `<button id="other" aria-controls="p" aria-expanded="true">x</button>` + menu(false), async run(t) {
    await openMenu(t, menu(true));
    const first = await at(t);
    await t.key("Tab");
    return [first, await at(t)];
  } },
  "menu: a pushed panel with the id of a closed one": { html: region(opener(false)) + `<div id="s"></div>`, async run(t) {
    const pushed = (inner) => ({ op: "morph", target: "#s", html: `<div id="s"><div id="p" role="menu" data-channel-popover="${inner ? "in" : "o"}" data-channel-keys>${inner}${menuItems}</div></div>` });
    await t.ev("o.focus()");
    await t.push(pushed(""));
    const named = await at(t);
    await t.push({ op: "morph", target: "#s", html: `<div id="s"></div>` });
    await t.push(pushed(`<button id="in" role="menuitem" ${act("x")}>In</button>`));
    return [named, await at(t)];
  } },
  "menu: a form is no item": { html: menu(false), async run(t) {
    await openMenu(t, menu(true, `<form role="menuitem"><input name="focus"></form>` + menuItems));
    return at(t);
  } },
  "menu: painted open with the page": { html: menu(true), async run(t) { return [await at(t), await stops(t)]; } },
  "menu: its item opens a dialog": { html: menu(false), async run(t) {
    const ask = (open) => region(menu(false) + (open ? `<dialog open id="d" data-channel-modal="x"><button id="x" ${act("close")}>x</button></dialog>` : ""));
    await openMenu(t, menu(true));
    await t.key("Enter");
    await t.answer([paint(ask(true))]);
    const inside = await at(t);
    await t.key("Escape");
    return [inside, await at(t)];
  } },
  "menu: aria-disabled can be read, disabled not": { html: menu(false), async run(t) {
    await openMenu(t, menu(true, item("menuitem", "Copy") + item("menuitem", "Cut", `aria-disabled="true"`) + item("menuitem", "Paste", "disabled") + item("menuitem", "Delete")));
    await t.key("ArrowDown");
    await t.key("Enter");
    return [await at(t), await walk(t, "ArrowDown"), await t.sent()];
  } },
  "menu: items that are no buttons": { html: menu(false), async run(t) {
    await openMenu(t, menu(true, `<div role="menuitem" ${act("one")}>One</div><a role="menuitem" href="#two">Two</a><div role="menuitem" ${act("no")} aria-disabled="true">No</div>`));
    await t.key("Enter");
    await t.key(" ");
    await t.answer();
    await t.key("ArrowDown");
    await t.key(" ");
    await t.key("ArrowDown");
    await t.key("Enter");
    return [await t.sent(), await t.ev("location.hash")];
  } },
  "menu: a push while it is open": { html: menu(false), async run(t) {
    await openMenu(t, menu(true));
    await t.key("ArrowDown");
    await t.push(paint(menu(true, items("menuitem", "New", "Copy", "Cut", "Delete"))));
    const moved = [await at(t), await stops(t)];
    await t.push(paint(menu(true, items("menuitem", "New", "Copy", "Delete"))));
    return [moved, await at(t)];
  } },
  "menu: a push after the visitor left": { html: menu(false), async run(t) {
    await openMenu(t, menu(true));
    await t.ev("document.activeElement.blur()");
    await t.push(paint(menu(true)));
    return at(t);
  } },
  "menu: the focus op wins": { html: menu(false), async run(t) {
    await openMenu(t, menu(true));
    await t.key("Enter");
    await t.answer([paint(menu(false)), { op: "focus", target: "#after" }]);
    return at(t);
  } },
  "list": { html: select(false), async run(t) {
    await openMenu(t, select(true, options));
    return [await at(t), await stops(t), await walk(t, "ArrowDown", "ArrowDown", "Home", "ArrowUp", "End", "a", "a", "e"), await t.sent()];
  } },
  "list: the choice closes it": { html: select(false), async run(t) {
    await openMenu(t, select(true, options));
    await t.key("End");
    await t.key(" ");
    await t.answer([paint(select(false))]);
    return [await at(t), await t.sent()];
  } },
  "list: several, beside a button in the panel": { html: select(false), async run(t) {
    const many = (on) => region(`${opener(true)}<div id="p" data-channel-popover="o"><button id="all">All</button><div role="listbox" aria-multiselectable="true" data-channel-keys>
      ${["A", "B", "C"].map((n) => item("option", n, `aria-selected="${on === n}"`)).join("")}</div><button id="done">Done</button></div>`);
    await openMenu(t, many("B"));
    const first = await at(t);
    await t.key("ArrowDown");
    await t.key(" ");
    await t.answer([paint(many("C"))]);
    const kept = await at(t);
    await t.key("Tab");
    return [first, kept, await at(t), await t.ev("p.getClientRects().length"), await t.sent()];
  } },
  "tabs": { html: tabs(), async run(t) {
    await t.ev("before.focus()");
    const home = await stops(t);
    return [home, await walk(t, "Tab", "ArrowRight", "ArrowRight", "ArrowLeft", "Home", "End", "ArrowDown", "o", "Tab"), await stops(t), await t.sent()];
  } },
  "tabs: right to left": { html: tabs(`dir="rtl"`), async run(t) { await focus(t, "Two"); return walk(t, "ArrowLeft", "ArrowRight", "ArrowRight"); } },
  "tabs: one above the other": { html: tabs(`aria-orientation="vertical"`), async run(t) { await focus(t, "Two"); return walk(t, "ArrowDown", "ArrowUp", "ArrowUp", "ArrowRight"); } },
  "tabs: the choice": { html: tabs(), async run(t) {
    await focus(t, "Two");
    await t.key("ArrowRight");
    await t.key("Enter");
    await t.answer([paint(tabs("", item("tab", "One") + item("tab", "Two") + item("tab", "Three", `aria-selected="true"`)))]);
    return [await at(t), await stops(t), await t.sent()];
  } },
  "tabs: other keys stay with the browser": { html: tabs(), async run(t) {
    await focus(t, "Two");
    await t.ev("window.taken = []; window.addEventListener('keydown', (ev) => taken.push(ev.defaultPrevented)) || 1");
    for (const [key, modifiers] of [["ArrowRight", 1], ["ArrowRight", 2], ["ArrowRight", 4], ["End", 8], ["ArrowDown", 0]]) await t.key(key, { modifiers });
    return [await at(t), await t.ev("taken")];
  } },
  "menubar": { html: bar(""), async run(t) {
    const flat = [await stops(t)];
    await t.ev("file.focus()");
    flat.push(await walk(t, "ArrowRight", "ArrowRight", "e", "Home"), await t.sent());
    await t.key("ArrowDown");
    await t.answer([paint(bar("file"))]);
    const inside = [await at(t), await walk(t, "ArrowDown", "ArrowDown")];
    await t.key("ArrowRight");
    const beside = [await at(t), await t.ev("document.getElementById('file-menu').getClientRects().length"), await t.sent()];
    await t.answer([paint(bar(""))]);
    return [flat, inside, beside, await at(t), await stops(t)];
  } },
  "menubar: down into the open menu": { html: bar("edit"), async run(t) { await t.ev("edit.focus()"); return [await walk(t, "ArrowDown"), (await t.ev("edit.focus()"), await walk(t, "ArrowUp")), await t.sent()]; } },
  "toolbar": { html: region(`<button id="before">b</button><div role="toolbar" data-channel-keys><div role="group"><button disabled>Off</button><button ${act("bold")}>B</button></div><div role="separator"></div>
      <a href="#x">Link</a><input id="size" value="12"><button>Last</button></div><button id="after">a</button>`), async run(t) {
    await t.ev("before.focus()");
    const walked = await walk(t, "Tab", "ArrowRight", "ArrowRight", "ArrowRight", "ArrowLeft", "Home", "l", "End");
    await t.ev("size.focus(); size.setSelectionRange(0, 0)");
    await t.key("ArrowRight");
    return [walked, await at(t), await t.ev("size.selectionStart"), await t.sent()];
  } },
  "field: down and up": { html: region(search(hits)), async run(t) {
    await t.ev("q.focus()");
    return [await walk(t, "ArrowUp", "ArrowDown", "ArrowDown", "ArrowDown", "ArrowUp", "ArrowUp"), await t.sent()];
  } },
  "field: down goes to the choice": { html: region(search(item("option", "Oak") + item("option", "Olive", `aria-selected="true"`))), async run(t) {
    await t.ev("q.focus()");
    return walk(t, "ArrowDown");
  } },
  "field: who types on is in the text again": { html: region(search(hits)), async run(t) {
    await t.ev("q.focus(); q.setSelectionRange(2, 2)");
    const seen = await walk(t, "ArrowDown", "c", "ArrowDown");
    await t.key("Backspace", { windowsVirtualKeyCode: 8 });
    return [seen, await at(t), await t.ev("q.value")];
  } },
  "field: who types on, first letter": { html: region(search(hits)), async run(t) {
    await t.ev("q.focus(); q.setSelectionRange(2, 2)");
    await walk(t, "ArrowDown", "c");
    return t.ev("q.value");
  } },
  "field: keys that are not ours": { html: region(search(hits)), async run(t) {
    const seen = [];
    const down = `new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true, cancelable: true`;
    for (const [name, change, key] of [["ime", "", `${down}, isComposing: true })`], ["ctrl", "", `${down}, ctrlKey: true })`], ["shift", "", `${down}, shiftKey: true })`],
      ["number", "q.type = 'number'", `${down} })`], ["datalist", "q.type = 'search'; q.setAttribute('list', 'x')", `${down} })`], ["ours", "q.removeAttribute('list')", `${down} })`]]) {
      await t.ev(`${change}; q.focus(); q.dispatchEvent(${key})`);
      seen.push([name, await at(t)]);
    }
    return seen;
  } },
  "field: a textarea keeps its arrows": { html: region(search(hits).replace("<input", "<textarea").replace(`type="search">`, `></textarea>`)), async run(t) {
    await t.ev("q.focus()");
    return walk(t, "ArrowDown");
  } },
  "field: its list goes away": { html: region(search(hits)), async run(t) {
    await t.ev("q.focus()");
    const inside = await walk(t, "ArrowDown");
    await t.push(paint(region(search(""))));
    return [inside, await at(t)];
  } },
  "field: other hits come": { html: region(search(items("option", "Oak", "Olive"))), async run(t) {
    await t.ev("q.focus()");
    const seen = await walk(t, "ArrowDown");
    await t.push(paint(region(search(items("option", "Olive", "Oak")))));
    seen.push(await at(t));
    await t.push(paint(region(search(items("option", "Pine", "Elm")))));
    return [seen, await at(t)];
  } },
  // Outside of the component: a comment, for example.
  "field: another field names the list": { html: `<input id="c" aria-controls="hits">` + combo(false), async run(t) {
    await openMenu(t, combo(true));
    const seen = [await at(t), await walk(t, "ArrowDown", "c")];
    await t.ev("c.focus()");
    return [seen, await walk(t, "ArrowDown")];
  } },
  "field: another list has the id": { html: `<div role="listbox" id="hits" data-channel-keys>${items("option", "Mine")}</div>` + region(search(hits)), async run(t) {
    await t.ev("q.focus()");
    return walk(t, "ArrowDown");
  } },
  "field: two fields of the component name the list": { html: region(`<input id="c" aria-controls="hits">` + search(hits)), async run(t) {
    await t.ev("q.focus()");
    return walk(t, "ArrowDown");
  } },
  "field: a password": { html: region(search(hits, `type="password"`)), async run(t) {
    await t.ev("q.focus()");
    return walk(t, "ArrowDown");
  } },
  "field: painted before a letter": painted("c"),
  "field: painted before up": painted("ArrowUp", "c"),
  "field: painted when its hit goes away": { html: region(search(hits)), async run(t) {
    await t.ev("q.focus(); q.setSelectionRange(2, 2)");
    await t.key("ArrowDown");
    await t.push(paint(region(search(items("option", "Pine")))));
    await t.key("c");
    return t.ev("q.value");
  } },
  "field: readonly": closed("readonly"),
  "field: disabled": closed("disabled"),
  // As a suggestion list closes: the field names the panel too, and the close button is in it.
  "field: escape closes its list": { html: region(search("")), async run(t) {
    const open = search("").replace(`"hits"`, `"hits panel"`) + `<div id="panel" data-channel-popover="x"><div id="hits" role="listbox" data-channel-keys>${hits}</div><button type="button" id="x" ${act("close")}>x</button></div>`;
    await t.ev("q.focus()");
    await t.push(paint(region(open)));
    const seen = [await at(t), await walk(t, "ArrowDown")];
    await t.key("Escape");
    return [...seen, await at(t), await t.sent()];
  } },
  "field: in a panel": { html: combo(false), async run(t) {
    await openMenu(t, combo(true));
    const seen = [await at(t), await walk(t, "ArrowDown")];
    await t.key("Enter");
    await t.answer([paint(combo(false))]);
    return [seen, await at(t), await t.sent()];
  } },
  "field: its list opens while somebody types": { html: region(search("").replace("<form", `<form id="f"`)), async run(t) {
    await t.ev("q.focus()");
    await t.push(paint(region(search(hits).replace("aria-controls", `aria-expanded="true" aria-controls`).replace("data-channel-keys", `data-channel-keys data-channel-popover="q"`))));
    return at(t);
  } },
  // The server takes the first hit, for the text that is in the field when Enter comes.
  "field: Enter sends the text first": { html: region(search(hits)), async run(t) {
    await t.ev("q.focus(); q.setSelectionRange(2, 2)");
    await t.key("c"); await t.key("Enter");
    const first = await t.sent();
    await t.answer([paint(region(search(hits).replace(`"ab"`, `"abc"`)))]);
    return [first, await t.sent(), await t.ev("calls.map((c) => c.form.q)")];
  } },
  "without the attribute": { html: tabs().replace("data-channel-keys", ""), async run(t) {
    await focus(t, "Two");
    return [await walk(t, "ArrowRight", "Tab"), await t.ev("document.querySelectorAll('[tabindex]').length")];
  } },
  "without the script": { html: tabs(), script: false, async run(t) { await t.ev("before.focus()"); return walk(t, "Tab", "Tab", "Tab", "Tab"); } },
};
