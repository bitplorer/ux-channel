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
  ...Object.fromEntries(["attributes", "childNodes", "hasAttribute", "nextSibling", "parentNode", "tagName"].flatMap((name) => ["", "r"].map((id) => [`a form with a field named ${name}${id && ", the target"}`,
    { html: id ? form("a", name, 1, id) : region("<p>top</p>" + form("a", name, 1)), async run(t) {
      await t.push(id ? { op: "morph", target: "#r", html: form("b", name, 2) } : paint("<p>top</p>" + form("b", name, 2) + "<p>end</p>"));
      return t.ev(`[document.body.innerText.trim().split(/\\s+/).join(" "), document.forms.length, document.forms[0].className, document.forms[0].elements[0].value]`);
    } }]))),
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
