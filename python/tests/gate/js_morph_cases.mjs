// Cases for test_morph.py. `t` is from js_browser.mjs.
const region = (inner) => `<div data-channel-id="r" id="r">${inner}</div>`;
const paint = (inner) => ({ op: "morph", target: "#r", html: region(inner) });
const push = (t, inner, opts = {}) => t.ev(`uxChannel.applyResult({ ok: true, ops: ${JSON.stringify([paint(inner)])} }, ${JSON.stringify(opts)}).then(() => 1)`);
const act = (name, args) => `data-channel-action="${name}" data-channel-args='${JSON.stringify(args)}'`;
const warnings = (t) => t.ev(`window.warned = []; console.warn = (...parts) => warned.push(parts[0]); document.body.setAttribute("data-channel-dev", ""); 0`);

// Rows with a text field, a record each.
const row = (more) => (n) => `<li ${more(n)}><input name="note"><button type="button" ${act("del", { id: n })}>x</button></li>`;
const withId = row((n) => `id="row-${n}"`), without = row(() => "");
const list = (make, ...ns) => `<ul>${ns.map(make).join("")}</ul>`;
const texts = (t) => t.ev(`Object.fromEntries([...document.querySelectorAll("li")].map((li) => [JSON.parse(li.children[1].dataset.channelArgs).id, li.children[0].value]))`);
const focused = (t) => t.ev(`{ const li = document.activeElement.closest("li"); li && JSON.parse(li.children[1].dataset.channelArgs).id; }`);
// The visitor types in the second row after the call that takes the first one away.
const typed = (make) => ({ html: region(list(make, 1, 2, 3)), async run(t) {
  await t.ev(`document.querySelectorAll("li button")[0].click(); 0`);
  await t.ev(`document.querySelectorAll("li input")[1].focus(); document.execCommand("insertText", false, "two"); 0`);
  await t.answer([paint(list(make, 2, 3))]);
  return [await texts(t), await focused(t)];
} });

const details = (open, text = "") => `<details ${open ? "open" : ""}><summary id="s">s</summary>${text}</details>`;
const opened = (t) => t.ev(`document.querySelector("details, dialog").open`);
// Painted, then the visitor clicks or not, then each paint.
const opens = (first, click, ...paints) => ({ html: region(details(first)), async run(t) {
  if (click) await t.click("s");
  const seen = [await opened(t)];
  for (const open of paints) { await push(t, details(open, "new")); seen.push(await opened(t)); }
  return seen;
} });
const form = (kind, name, n, id = "") => `<form class="${kind}" ${id && `id="${id}"`}><input name="${name}" value="${n}"><b>${n}</b></form>`;
const upload = (arg, hidden, title = "") => `<form ${act("up", arg ? { id: arg } : {})}><input type="hidden" name="record" value="${hidden}"><input name="title" value="${title}"><input type="file" name="doc"><button>x</button></form>`;
const PRESSED = {
  button: (n) => `<button type="button" ${act("go", { id: n })}>go</button>`,
  checkbox: (n) => `<input type="checkbox" name="done" data-channel-on="change delay:0" ${act("go", { id: n })}>`,
  label: (n) => `<label><b>row</b><input type="checkbox" name="done" data-channel-on="change delay:0" ${act("go", { id: n })}></label>`,
  input: (n) => `<input type="button" value="go" ${act("go", { id: n })}>`,
  "button outside": (n, i) => `<form id="f${i}" ${act("go", { id: n })} style="margin: 0"></form><button form="f${i}">go</button>`,
  hidden: (n) => `<form ${act("go")}><input type="hidden" name="record" value="${n}"><button>go</button></form>`,
  "page form": (n) => `<form method="post"><input type="hidden" name="record" value="${n}"><button>go</button></form>`,
  submit: (n) => `<form ${act("go", { id: n })}><button>go</button></form>`,
};
const noteRows = (ids, ...ns) => ns.map((n) => `<p ${ids ? `id="row-${n}"` : ""}><input name="note" data-channel-on="input" ${act("note", { id: n })}></p>`).join("");
const kindForm = (n) => `<form><input type="hidden" name="record" value="${n}"><select name="kind" data-channel-on="change delay:0" ${act("kind")}><option>a<option>b<option>c</select></form>`;
const noteRegion = (...rows) => region(noteRows(...rows)).replace("<div", `<div data-channel-target="#r"`);
const capped = (cap) => `<input id="note" name="note" data-channel-on="input" data-channel-cap="${cap}" ${act("note")}>`;
const PICKERS = {
  file: (n) => `<input type="file" name="doc" data-channel-on="change delay:0" ${act("up", { id: n })}>`,
  select: (n) => `<select name="kind" data-channel-on="change delay:0" ${act("kind", { id: n })}><option>a<option>b</select>`,
  "file in a form": (n) => `<form ${act("up")}><input type="hidden" name="record" value="${n}"><input type="file" name="doc"></form>`,
};
const pickers = (kind, ids, ...ns) => `<ul>${ns.map((n) => `<li ${ids ? `id="row-${n}"` : ""}>${PICKERS[kind](n)}</li>`).join("")}</ul>`;
const pressList = (kind, ids, ...ns) => `<ul style="margin: 0">${ns.map((n, i) => `<li ${ids ? `id="row-${n}"` : ""} style="height: 40px">${PRESSED[kind](n, ids ? n : i)}</li>`).join("")}</ul>`;
const wide = `<div style="width: 900px; height: 900px">x</div>`;
const box = (attr, inner = wide) => `<div ${attr} style="overflow: auto; width: 200px; height: 200px; scroll-behavior: smooth">${inner}</div>`;
const page = (inner) => `<div style="width: 3000px; height: 3000px">${inner}</div>`;
const at = `(() => { const b = document.querySelector("[style*=overflow]"); return [b.scrollLeft, b.scrollTop]; })()`;
const scrolled = (before, after) => ({ html: page(region(before)), async run(t) {
  await t.ev(`document.querySelector("[style*=overflow]").scrollTo({ left: 115, top: 60, behavior: "instant" }); 0`);
  await push(t, after);
  return t.ev(at);
} });
// The names of the warnings about rows.
const warned = (first, then) => ({ html: region(first), async run(t) {
  await warnings(t);
  await push(t, then); await push(t, then);
  return t.ev(`warned.filter((text) => /rows without an id|list without ids/.test(text)).length`);
} });

export const cases = {
  "rows: with an id": typed(withId),
  "rows: without an id": typed(without),
  "rows: a checked box": { html: region("<ul><li><input type=checkbox name=a><li><input type=checkbox name=b></ul>"), async run(t) {
    await t.ev(`document.querySelectorAll("li input")[0].checked = true; 0`);
    await push(t, "<ul><li><input type=checkbox name=b></ul>");
    return t.ev(`document.querySelector("li input").checked`);
  } },
  "warns: rows without an id": warned(list(without, 1, 2), list(without, 1)  + list(without, 2, 3)),
  "warns: not with one": warned(list(withId, 1, 2), list(withId, 2, 3)),
  "warns: a long list without ids": warned("", `<ul>${"<li>x</li>".repeat(200)}</ul>`),
  "warns: not for a long list with ids": warned("", `<ul>${Array.from({ length: 200 }, (_, n) => `<li id="n${n}">x</li>`).join("")}</ul>`),
  "warns: not for the fields of a form": warned("", `<form><p><input name="a"></p><p><input name="b"></p><p><input type="radio" name="c" value="1"></p><p><input type="radio" name="c" value="2"></p></form>`),
  "details: opened by the visitor": opens(false, true, false, false),
  "details: closed by the visitor": opens(true, true, true, true),
  "details: the server changes it": opens(false, true, true, false),
  "details: the server opens it": opens(false, false, true, true),
  "details: painted later": { html: region(""), async run(t) {
    await push(t, details(false)); await t.click("s"); await push(t, details(false, "new"));
    return opened(t);
  } },
  "dialog: closed by the visitor": { html: region(`<dialog open><form method="dialog"><button id="s">x</button></form></dialog>`), async run(t) {
    await t.click("s"); await push(t, `<dialog open><form method="dialog"><button id="s">y</button></form></dialog>`);
    return opened(t);
  } },
  "the live region stays": { html: region(`<p aria-live="polite"></p>`), async run(t) {
    await t.ev(`window.live = document.querySelector("[aria-live]"); 0`);
    await push(t, `<p aria-live="polite">Saved</p>`);
    return t.ev(`[live.isConnected, live.textContent]`);
  } },
  "another id is another element": { html: region(`<p id="one">1</p>`), async run(t) {
    await t.ev(`window.was = one; 0`); await push(t, `<p id="two">2</p>`);
    return t.ev(`was.isConnected`);
  } },
  "the target keeps its id": { html: region("a"), async run(t) {
    await t.push({ op: "morph", target: "#r", html: "<div>b</div>" }, { op: "morph", target: "#r", html: "<div>c</div>" });
    return t.ev(`[r.textContent, r.dataset.channelId]`);
  } },
  "another tag": { html: region("a"), async run(t) {
    await t.push({ op: "morph", target: "#r", html: "<section>b</section>" }, { op: "morph", target: "#r", html: "<section>c</section>" });
    return t.ev(`[r.localName, r.textContent, document.querySelectorAll("#r").length]`);
  } },
  "a form with a field named id": { html: region(`<form><input name="id" value="1"><b>1</b></form>`), async run(t) {
    await push(t, `<form><input name="id" value="2"><b>2</b></form>`);
    return t.ev(`[document.querySelector("form").textContent, document.querySelectorAll("form").length, document.querySelector("form input").value]`);
  } },
  // Members of the form that Idiomorph reads. Once inside the target, once as the target.
  ...Object.fromEntries(["attributes", "childNodes", "hasAttribute", "nextSibling", "parentNode", "previousSibling", "matches", "tagName"].flatMap((name) => ["", "r"].map((id) => [`a form with a field named ${name}${id && ", the target"}`,
    { html: id ? form("a", name, 1, id) : region("<p>top</p>" + form("a", name, 1)), async run(t) {
      await t.push(id ? { op: "morph", target: "#r", html: form("b", name, 2) } : paint("<p>top</p>" + form("b", name, 2) + "<p>end</p>"));
      return t.ev(`[document.body.innerText.trim().split(/\\s+/).join(" "), document.forms.length, document.forms[0].className, document.forms[0].elements[0].value]`);
    } }]))),
  // A file, then a paint: the same form, or one of another record.
  ...Object.fromEntries([["the same record", 1], ["another record", 2]].flatMap(([what, n]) => [["args", (n) => upload(n, "")], ["a hidden field", (n) => upload("", n)], ["a text", (n) => upload("", "", n)]].map(([by, make]) =>
    [`a chosen file, ${what} by ${by}`, { html: region(make(1)), async run(t) {
      await t.ev(`{ const all = new DataTransfer(); all.items.add(new File(["x"], "x.txt")); document.querySelector("[type=file]").files = all.files; } 0`);
      await push(t, make(n));
      return t.ev(`document.querySelector("[type=file]").files.length`);
    } }]))),
  // Down on the control of row 2, a push takes row 1 away, up.
  ...Object.fromEntries(["button", "checkbox", "label", "submit", "hidden", "page form", "input", "button outside"].flatMap((kind) => [["with an id", true], ["without", false]].map(([what, ids]) =>
    [`a press while the page changes, ${kind}, ${what}`, { html: region(pressList(kind, ids, 1, 2, 3)), async run(t) {
      await t.ev(`document.addEventListener("submit", (e) => { if (!e.defaultPrevented) calls.push({ text: "page " + e.target.elements.record.value }); e.preventDefault(); }); 0`);
      const [x, y] = await t.ev(`(() => { const b = document.querySelectorAll("${kind === "label" ? "b" : "button, [type=checkbox], [type=button]"}")[1].getBoundingClientRect(); return [b.x + 5, b.y + 5]; })()`);
      await t.input("Mouse", { type: "mousePressed", x, y, button: "left", clickCount: 1 });
      await push(t, `<p style="height: 0; margin: 0"></p>` + pressList(kind, ids, 2, 3).replace("<ul", `<ul style="padding-top: ${ids ? 40 : 0}px; margin: 0"`));
      const at = await t.ev(`(() => { const el = document.elementFromPoint(${x}, ${y}); return el.closest("li") ? 1 : 0; })()`);
      await t.input("Mouse", { type: "mouseReleased", x, y, button: "left", clickCount: 1 });
      await t.painted();
      return [at, await t.sent(), await t.ev(`document.querySelectorAll(":checked").length`)];
    } }]))),
  // Typed, and a push before the delay is over.
  ...Object.fromEntries([["its row went", [1, 3]], ["its row stays", [1, 2]], ["another row went", [2]], ["the last row went", [1]]].flatMap(([what, n]) => [["with an id", true], ["without", false]].map(([row, ids]) =>
    [`a typed text waits, ${what}, ${row}`, { html: noteRegion(ids, 1, 2), async run(t) {
      await t.ev(`{ const f = document.querySelectorAll("input")[1]; f.focus(); f.value = "abc"; f.dispatchEvent(new Event("input", { bubbles: true })); } 0`);
      await t.push({ op: "morph", target: "#r", html: noteRegion(ids, ...n) });
      await t.until("calls.length || uxChannel.lastErrors(9).some((e) => /not sent/.test(e.message))");
      return t.ev("[...calls.map((c) => `${c.text} ${JSON.stringify(c.form)} ${c.target}`), ...uxChannel.lastErrors(9).map((e) => e.message)]");
    } }]))),
  // Typed while a call runs. Its answer brings the Cap for the next one.
  "a typed text waits for the new Cap": { html: region(capped("C1")), async run(t) {
    await t.ev(`window.typed = (text) => { note.value = text; note.dispatchEvent(new Event("input", { bubbles: true })); }; typed("a")`);
    await t.until("calls.length");
    await t.ev(`typed("ab")`);
    await t.answer([paint(region(capped("C2")))]);
    await t.until("calls.length > 1");
    return t.ev("calls.map((c) => [c.cap, c.form.note])");
  } },
  // The picker is open, a push takes row 1 away, the visitor chooses.
  ...Object.fromEntries(["file", "select", "file in a form"].flatMap((kind) => [["with an id", true], ["without", false]].map(([what, ids]) =>
    [`a picker is open, ${kind}, ${what}`, { html: region(pickers(kind, ids, 1, 2, 3)), async run(t) {
      await t.ev(`window.fields = () => [...document.querySelectorAll("li select, li [type=file]")]; window.f = fields()[1]; f.addEventListener("click", (e) => e.preventDefault()); f.click(); 0`);
      await push(t, pickers(kind, ids, 2, 3));
      await t.ev(`if (f.type === "file") { const all = new DataTransfer(); all.items.add(new File(["x"], "x.txt")); f.files = all.files; } else f.value = "b"; f.dispatchEvent(new Event("change", { bubbles: true })); 0`);
      await t.painted();
      return t.ev(`[calls.map((c) => c.text), fields().map((f) => f.type === "file" ? f.files.length : f.value)]`);
    } }]))),
  // The visitor has begun something at `at`: chosen a file, opened a list, or pressed. Then the paint.
  ...Object.fromEntries(Object.entries({
    "a file with an id in the form of another record": [(n) => `<form id="edit-${n}"><input type="hidden" name="record" value="${n}"><input type="file" id="doc" name="doc"><button ${act("up")}>x</button></form>`, "file"],
    "a file with an id, args at the button": [(n) => `<form id="edit-${n}"><input type="file" id="doc" name="doc"><button ${act("up", { id: n })}>x</button></form>`, "file"],
    "a file of another name": [(n) => `<form>${n === 1 ? `<input type="file" name="passport">` : ""}<input type="file" name="photo"></form>`, "file"],
    "a file, the painted part is in the form": [(n) => `<input type="hidden" name="record" value="${n}"><input type="file" name="doc"><button ${act("up")}>x</button>`, "file", "form"],
    "a select with an id in the form of another record": [(n) => `<form id="edit-${n}"><input type="hidden" name="record" value="${n}"><select id="kind" name="kind" data-channel-on="change delay:0" ${act("kind")}><option>a<option>b</select></form>`, "select"],
    "a press on a button with an id in the form of another record": [(n) => `<form id="edit-${n}"><input type="hidden" name="record" value="${n}"><button id="del" ${act("del")}>x</button></form>`, "button"],
    "a press on a box of another name": [(n) => `<form>${n === 1 ? `<input type="checkbox" name="news">` : ""}<input type="checkbox" name="terms"></form>`, "[type=checkbox]"],
    "a press on a box of another value": [(n) => `<input type="checkbox" name="pick" value="${n}" data-channel-on="change delay:0" ${act("toggle")}>`, "[type=checkbox]"],
    "a press on a button of another value": [(n) => `<form method="post"><button name="record" value="${n}">x</button></form>`, "button"],
    "a press, the form has another address": [(n) => `<form method="post" action="/items/${n}/delete"><button>x</button></form>`, "button"],
    "a press, the button has another address": [(n) => `<form method="post"><button formaction="/items/${n}/delete">x</button></form>`, "button"],
    "a press on a link with another address": [(n) => `<a href="#/items/${n}/delete">x</a>`, "a"],
    "a press, the choices are for another record": [(n) => `<form method="post"><input type="radio" name="address" value="${n}"><input type="radio" name="address" value="${n + 1}"><button>x</button></form>`, "button"],
    "a file, the record is outside of the form": [(n) => `<form id="edit"><input type="file" name="doc"></form><input type="hidden" form="edit" name="record" value="${n}">`, "file"],
    "a file, the target gets another tag": [(n) => `<input type="hidden" name="record" value="${n}"><input type="file" id="doc" name="doc">`, "file", "form", "section"],
    "a press on the label of a box outside": [(n) => `<label for="box">x</label><form><input type="hidden" name="record" value="${n}"><input type="checkbox" id="box" name="terms"></form>`, "label"],
  }).map(([name, [make, at, tag = "div", next = "div"]]) => [`begun: ${name}`, {
    html: `<${tag}><div data-channel-id="r" id="r">${make(1)}</div></${tag}>`, async run(t) {
      await t.ev(`window.f = r.querySelector("${at}"); document.addEventListener("submit", (e) => { if (!e.defaultPrevented) calls.push({ text: "page" }); e.preventDefault(); }); 0`);
      const press = !/^(file|select)$/.test(at), [x, y] = press ? await t.ev(`(() => { const b = f.getBoundingClientRect(); return [b.x + 4, b.y + 4]; })()`) : [];
      if (press) await t.input("Mouse", { type: "mousePressed", x, y, button: "left", clickCount: 1 });
      if (at === "file") await t.ev(`{ f = r.querySelector("[type=file]"); const all = new DataTransfer(); all.items.add(new File(["x"], "x.txt")); f.files = all.files; } 0`);
      await t.push({ op: "morph", target: "#r", html: `<${next} data-channel-id="r" id="r">${make(2)}</${next}>` });
      if (at === "select") await t.ev(`f.value = "b"; f.dispatchEvent(new Event("change", { bubbles: true })); 0`);
      if (press) await t.input("Mouse", { type: "mouseReleased", x, y, button: "left", clickCount: 1 });
      await t.painted();
      return t.ev(`[calls.map((c) => c.text), [...r.querySelectorAll("input, select")].filter((el) => el.checked || el.files?.length || el.value === "b").length, location.hash]`);
    } }])),
  // Its form has args and is the same one: the field stays, with a new value.
  "a field of the same record gets another value": { html: region(upload(1, "", "one")), async run(t) {
    await t.ev(`window.f = document.querySelector("[name=title]"); 0`);
    await push(t, upload(1, "", "two"));
    return t.ev(`[f.isConnected, f.value]`);
  } },
  // A push while a select has the focus, then the arrow keys.
  ...Object.fromEntries([["of the same record", 1], ["of another record", 2]].map(([what, n]) =>
    [`the arrow keys after a paint, ${what}`, { html: region(kindForm(1)), async run(t) {
      await t.ev(`document.querySelector("select").focus(); 0`);
      await push(t, kindForm(n));
      await t.ev(`document.querySelector("select").focus(); 0`);
      const seen = [];
      for (let i = 0; i < 2; i++) { await t.key("ArrowDown"); seen.push(await t.ev(`document.querySelector("select").value`)); }
      return [...seen, await t.sent()];
    } }])),
  "a held space bar while the page changes": { html: region(list(without, 1, 2, 3)), async run(t) {
    await t.ev(`document.querySelectorAll("li button")[1].focus(); 0`);
    await t.input("Key", { type: "keyDown", key: " ", code: "Space", windowsVirtualKeyCode: 32, text: " " });
    await push(t, list(without, 1, 3));
    await t.input("Key", { type: "keyUp", key: " ", code: "Space", windowsVirtualKeyCode: 32 });
    await t.painted();
    return t.sent();
  } },
  // Names that the parser takes and setAttribute or a selector does not.
  "odd names": { html: region(`<p =x="1" a"b="1">1</p><i id='q"q'>1</i>`), async run(t) {
    await push(t, `<p =x="2" @click="2" a"b="2">2</p><section><i id='q"q'>2</i><u id='n\\'>2</u></section><b"d><i id='q"q2'></i></b"d>`);
    await push(t, `<p =x="3">3</p><b id='q"q'>3</b><section><u id='n\\'>3</u></section>`);
    return t.ev(`[r.textContent, r.children[0].getAttributeNames().join(), r.children[0].getAttribute("=x"), r.children[1].id, r.querySelector("u").id, r.innerHTML.includes("data-ux-"), uxChannel.lastErrors(9).length]`);
  } },
  "an id cannot name another element": { html: region(`<div><i id='x"],[id="one'>x</i></div><p id="one">1</p>`), async run(t) {
    await push(t, `<section><i id='x"],[id="one'>x</i></section><p id="one">1</p>`);
    return t.ev(`[one.parentNode === r, one.textContent, r.querySelector("section i").textContent]`);
  } },
  "a new svg with an id that was elsewhere": { html: region(`<svg><path id="a"></path></svg>`), async run(t) {
    await t.ev(`window.path = a; 0`);
    await push(t, `<svg class="b"><path id="a" d="M0 0"></path></svg>`);
    const same = await t.ev(`path === a`);
    await push(t, `<p></p><section><svg><g><path id="a"></path></g></svg></section>`);
    return [same, await t.ev(`[r.querySelector("svg") instanceof SVGElement, r.querySelector("g") instanceof SVGElement, a instanceof SVGElement, r.innerHTML.includes("data-ux-")]`)];
  } },
  "a sent form is emptied": { html: region(`<form data-channel-action="add"><input name="text"><input type="checkbox" name="c"><button id="s">x</button></form>`), async run(t) {
    await t.ev(`document.querySelector("form input").focus(); document.execCommand("insertText", false, "milk"); document.querySelector("[name=c]").click(); 0`);
    await t.click("s");
    await t.answer([paint(`<form data-channel-action="add"><input name="text"><input type="checkbox" name="c"><button id="s">x</button></form>`)]);
    return t.ev(`[document.querySelector("form input").value, document.querySelector("[name=c]").checked]`);
  } },
  "a script does not run": { html: region(`<script id="a" type="text/plain">window.ran = 1</script><script id="b"></script><script id="c" type="application/json">1</script>`), async run(t) {
    await push(t, `<script id="a">window.ran = 1</script><script id="b">window.ran = 2</script><script id="c" type="application/json">2</script>`);
    return t.ev(`[window.ran === undefined, c.textContent]`);
  } },
  "a frame loads with its new limits": { html: region(`<iframe src="about:blank"></iframe>`), async run(t) {
    await t.ev(`window.seen = []; new MutationObserver((all) => all.forEach((m) => seen.push(m.attributeName))).observe(document.querySelector("iframe"), { attributes: true }); 0`);
    await push(t, `<iframe src="about:blank#2" sandbox></iframe>`);
    await push(t, `<iframe src="about:blank#2" sandbox></iframe>`);
    await push(t, `<iframe src="about:blank#2" sandbox="allow-scripts"></iframe>`);
    return t.ev("seen");
  } },
  "scroll: a box": scrolled(box(""), box("")),
  "scroll: a box, moved": scrolled(box(`id="b"`), "<p>first</p>" + box(`id="b"`)),
  "scroll: a box that got shorter": scrolled(box(""), box("", `<div style="width: 900px">x</div>`)),
  "scroll: another box": scrolled(box(`id="b"`), box(`id="c"`)),
  "scroll: the target": { html: page(box(`id="r"`)), async run(t) {
    await t.ev(`r.scrollTo({ left: 115, top: 60, behavior: "instant" }); 0`);
    await t.push({ op: "morph", target: "#r", html: box("") });
    return t.ev(at);
  } },
  "scroll: the page": { html: page(region(`<button id="far" style="margin: 2000px">x</button>`)), async run(t) {
    await t.ev(`far.focus(); scrollTo(300, 200)`);
    await push(t, `<button id="far" style="margin: 2000px">y</button>`);
    return t.ev("[scrollX, scrollY]");
  } },
};
