// Cases for test_bridge_kept.py. `t` is from js_browser.mjs. The adapters are the test's own: they load no library.
import fs from "node:fs";

const read = (name) => fs.readFileSync(new URL("../../src/ux_channel/static/" + name, import.meta.url), "utf8");
const bridge = read("ux-bridge.js"), builtins = read("adapters/builtins.js"), widgets = read("adapters/widgets.js");

const ADAPTERS = `
  window.log = []; window.live = 0; window.ran = 0; window.loads = [];
  function widget(updates, slow, late) {
    return { fills: true, mount(el, props) {
      const id = el.dataset.channelBridgeId, tick = () => {};
      log.push("mount " + id + " " + JSON.stringify(props));
      // As a library does: it empties the host, marks it and builds its own content.
      el.innerHTML = '<input name="q"><div class="long" style="height:40px;overflow:auto"><p style="height:900px">long</p></div>';
      el.classList.add("lib");
      el.style.minHeight = "20px";
      el.querySelector("input").addEventListener("blur", () => log.push("blur " + id));
      window.addEventListener("resize", tick);
      live++;
      const handle = { destroy() {
        log.push("destroy " + id); window.removeEventListener("resize", tick); live--;
        if (late) return new Promise((ended) => loads.push(() => { log.push("ended " + id); ended(); }));
      } };
      if (updates) handle.update = (p, replace) => log.push("update " + id + " " + JSON.stringify(p) + (replace ? " all" : ""));
      if (slow) handle.ready = new Promise((ready) => loads.push(ready));
      return handle;
    } };
  }
  uxBridge.register("w", widget(true));
  uxBridge.register("fixed", widget(false));
  uxBridge.register("slow", widget(true, true));
  uxBridge.register("late", widget(false, false, true));
  uxBridge.register("sizes", { fills: true, mount(el) { live++;
    el.innerHTML = '<input type="radio" name="size" value="s"><input type="radio" name="size" value="m" checked>'; return { update() {} }; } });
  // Adds to what the server painted, so it does not say that it fills the host.
  uxBridge.register("layer", { mount(el, props) {
    const id = el.dataset.channelBridgeId, layer = el.appendChild(document.createElement("i"));
    log.push("mount " + id + " " + JSON.stringify(props)); live++;
    return { ready: props.slow && new Promise((ready) => loads.push(ready)), update(p) { log.push("update " + id); },
      destroy() { log.push("destroy " + id); layer.remove(); live--; } };
  } });
  window.host = (id) => document.querySelector('#box [data-channel-bridge-id="' + id + '"]');
  uxBridge.scan(document);`;

const host = (id, props, { pkg = "w", tag = "div", more = "", inner = "" } = {}) =>
  `<${tag} data-channel-bridge-id="${id}" data-channel-bridge-package="${pkg}"`
  + (props === null ? "" : ` data-channel-bridge-props='${JSON.stringify(props)}'`) + `${more}>${inner}</${tag}>`;
const box = (inner) => `<section id="box">${inner}</section>`;
const morph = (inner) => ({ op: "morph", target: "#box", html: box(inner) });
const WAYS = {
  morph,
  outer: (inner) => ({ op: "swap", target: "#box", html: box(inner), swap: "outerHTML" }),
  inner: (inner) => ({ op: "swap", target: "#box", html: inner, swap: "innerHTML" }),
};

async function start(t) {
  await t.ev(bridge + ";0");
  await t.ev(ADAPTERS + ";0");
  await t.painted();
}
// What the adapters wait for has come.
const loaded = async (t) => { await t.ev("loads.splice(0).forEach((go) => go()); 0"); await t.painted(); };
const log = (t) => t.ev("log.splice(0)");

// The visitor has typed, scrolled and is in the field.
const use = (t, id) => t.ev(`window.was = host("${id}"); was.querySelector("input").value = "typed"; was.querySelector("input").focus();
  was.querySelector("input").setSelectionRange(1, 3); was.querySelector(".long").scrollTop = 300; 0`);
const used = (t, id) => t.ev(`(() => { const h = host("${id}"), i = h.querySelector("input");
  return [h === was, i && i.value, !!i && document.activeElement === i, i && i.selectionStart, h.childElementCount && h.querySelector(".long").scrollTop,
    h.classList.contains("lib")]; })()`);

const kept = (paint) => ({
  html: box("<h2>1</h2>" + host("a", { n: 1, m: 2 })),
  async run(t) {
    await start(t);
    await use(t, "a");
    await log(t);
    await t.push(paint("<h2>2</h2>" + host("a", { m: 2, n: 1 }, { inner: "<b>from the server</b>" })));
    const same = [await log(t), await used(t, "a")];
    await t.push(paint("<h2>3</h2>" + host("a", { n: 5 })));
    return [same, [await log(t), await used(t, "a")], await t.ev("[live, document.querySelectorAll('h2').length, document.querySelectorAll('[data-channel-bridge-id]').length]")];
  },
});

export const cases = {
  ...Object.fromEntries(Object.entries(WAYS).map(([name, paint]) => ["kept: " + name, kept(paint)])),
  "kept: in a browser without moveBefore": { ...kept(morph), async run(t) {
    await t.ev("delete Element.prototype.moveBefore");
    return kept(morph).run(t);
  } },
  ...Object.fromEntries([true, false].map((moves) => ["kept: the caret in an editor, moveBefore " + moves, { html: box(host("a", {})), async run(t) {
    await start(t);
    if (!moves) await t.ev("delete Element.prototype.moveBefore");
    await t.ev(`window.ed = host("a").appendChild(document.createElement("div")); ed.contentEditable = "true"; ed.textContent = "typed";
      ed.focus(); getSelection().setBaseAndExtent(ed.firstChild, 2, ed.firstChild, 4); 0`);
    await t.push(morph("1" + host("a", {})));
    return t.ev("[document.activeElement === ed, getSelection().anchorNode === ed.firstChild, getSelection().anchorOffset, getSelection().focusOffset]");
  } }])),
  "kept: the host is the target": { html: box(host("a", { n: 1 })), async run(t) {
    await start(t);
    await use(t, "a");
    await log(t);
    const target = '[data-channel-bridge-id="a"]';
    await t.push({ op: "morph", target, html: host("a", { n: 1 }) }, { op: "swap", target, html: "<b>x</b>", swap: "innerHTML" },
      { op: "swap", target, html: host("a", { n: 2 }), swap: "outerHTML" });
    return [await log(t), await used(t, "a")];
  } },
  "two change places": { html: box(host("a", { n: 1 }) + host("b", { n: 1 })), async run(t) {
    await start(t);
    await t.ev(`window.a = host("a"); window.b = host("b"); a.querySelector("input").value = "in a"; b.querySelector("input").value = "in b"`);
    await log(t);
    await t.push(morph("<p>" + host("b", { n: 2 }) + "</p><hr>" + host("a", { n: 1 })));
    return [await log(t), await t.ev(`[host("a") === a, host("b") === b, [...document.querySelectorAll("#box input")].map((i) => i.value), live]`)];
  } },
  "no update: rebuilt": { html: box(host("a", { n: 1 }, { pkg: "fixed" })), async run(t) {
    await start(t);
    await use(t, "a");
    await log(t);
    await t.push(morph("1" + host("a", { n: 1 }, { pkg: "fixed" })));
    const same = [await log(t), await used(t, "a")];
    await t.push(morph("2" + host("a", { n: 2 }, { pkg: "fixed" })));
    return [same, await log(t), await t.ev(`[host("a").childElementCount, host("a").querySelector("input").value, live]`)];
  } },
  "one goes, one comes": { html: box(host("a", { n: 1 }) + host("b", { n: 1 })), async run(t) {
    await start(t);
    await log(t);
    // Two paints in one op: the page looks for lost widgets after each.
    await t.push({ op: "seq", ops: [morph(host("b", { n: 1 }) + host("c", { n: 1 })), morph(host("c", { n: 1 }) + host("b", { n: 1 }))] });
    return [await log(t), await t.ev("[live, Object.keys(uxBridge.instances).sort()]")];
  } },
  "the same id in an earlier region": { html: '<div id="first"></div>' + box(host("a", { n: 1 })), async run(t) {
    await start(t);
    await use(t, "a");
    await log(t);
    await t.push({ op: "swap", target: "#first", html: host("a", { n: 9 }), swap: "innerHTML" });
    await t.push(morph("1" + host("a", { n: 1 })));
    const same = [await log(t), await used(t, "a")];
    await t.push(morph("no widget"));
    return [same, await log(t), await t.ev("[live, uxBridge.instances.a.el.parentNode.id]")];
  } },
  "a name that only the parser takes": { html: box(host("a", { n: 1 }) + host("b", { n: 1 })), async run(t) {
    await start(t);
    // As a browser with the older rule for names; "!no" stands for one that is refused in every way.
    await t.ev(`{ const p = Element.prototype, set = p.setAttribute, node = p.setAttributeNode, bad = () => { throw new DOMException("bad name", "InvalidCharacterError"); };
      p.setAttribute = function (name, value) { return /^[@!]/.test(name) ? bad() : set.call(this, name, value); };
      p.setAttributeNode = function (attr) { return attr.name === "!no" ? bad() : node.call(this, attr); };
      window.said = []; console.error = (...a) => said.push(a[1]); } 0`);
    await t.push(WAYS.inner(host("a", { n: 1 }, { more: ' !no="x" @click="x" title="new"' }) + host("b", { n: 1 })));
    return t.ev(`[host("a").getAttribute("@click"), host("a").title, said, host("b") !== null, log.length, live, document.documentElement.children.length]`);
  } },
  "all go": { html: box(host("a", { n: 1 })), async run(t) {
    await start(t);
    await log(t);
    await t.push({ op: "swap", target: "#box", html: "", swap: "innerHTML" });
    return [await log(t), await t.ev("[live, Object.keys(uxBridge.instances), document.documentElement.children.length]")];
  } },
  "another adapter or tag": { html: box(host("a", { n: 1 }) + host("b", { n: 1 })), async run(t) {
    await start(t);
    await log(t);
    await t.push(morph(host("a", { n: 1 }, { pkg: "fixed" }) + host("b", { n: 1 }, { tag: "article" })));
    return [(await log(t)).sort(), await t.ev(`[live, host("b").localName, uxBridge.instances.a.package]`)];
  } },
  // ux-bridge.js comes after ux-channel.js has started, the adapter after an answer with new props.
  "an adapter whose script arrives late": { html: box(host("a", { n: 1, m: 1 }, { pkg: "held" }) + host("b", { n: 1 }, { pkg: "other" })), async run(t) {
    await start(t);
    await t.ev(`document.head.append(Object.assign(document.createElement("script"), { src: "/held.js" })); 0`);
    await t.push({ op: "bridge.update", id: "a", props: { n: 2 } });
    const before = await log(t);
    await t.deliver(`uxBridge.register("held", widget(true));`);
    await t.until("uxBridge.instances.a");
    return [before, await log(t), await t.ev("Object.keys(uxBridge.instances)")];
  } },
  "a paint while a mount of another package waits": { html: box(host("a", { n: 1 })), async run(t) {
    await start(t);
    await log(t);
    await t.push({ op: "bridge.mount", id: "a", package: "absent", props: { x: 1 } });
    await t.push(morph("1" + host("a", { n: 2 })));
    const painted = await log(t);
    await t.ev(`uxBridge.register("absent", widget(true)); 0`);
    await t.until("uxBridge.instances.a && uxBridge.instances.a.package === 'absent'");
    return [painted, await log(t)];
  } },
  "an adapter that nobody has": { html: box(host("a", { n: 1 })), async run(t) {
    await start(t);
    await log(t);
    await t.push(morph(host("a", { n: 1 }, { pkg: "nobody" })));
    return [await log(t), await t.ev("live")];
  } },
  "painted while it loads": { html: box(host("a", { n: 1 }, { pkg: "slow" })), async run(t) {
    await start(t);
    await t.push(morph("1" + host("a", { n: 1 }, { pkg: "slow" })));
    await t.push(morph("2" + host("a", { n: 2 }, { pkg: "slow" })));
    const before = await log(t);
    await t.ev("loads.forEach((ready) => ready()); 0");
    await t.painted();
    return [before, await log(t), await t.ev("live")];
  } },
  "gone while it loads": { html: box(host("a", { n: 1 }, { pkg: "slow" })), async run(t) {
    await start(t);
    await t.push(morph("no widget"));
    await t.ev("loads.forEach((ready) => ready()); 0");
    await t.painted();
    return [await log(t), await t.ev("[live, Object.keys(uxBridge.instances)]")];
  } },
  // Without "fills" the inside is the server's: its text, its fields and the widgets in it.
  "the inside is the server's": { html: box(host("s", { n: 1 }, { pkg: "layer", inner: '<p id="price">1</p>' + host("a", { n: 1 }) })), async run(t) {
    await start(t);
    await use(t, "a");
    await log(t);
    const paint = (n, price) => morph(price + host("s", { n }, { pkg: "layer", inner: '<p id="price">' + price + "</p>" + host("a", { n }) }));
    await t.push(paint(1, "2"));
    const same = [await log(t), await used(t, "a")];
    await t.push(paint(2, "3"));
    await t.push({ op: "bridge.update", id: "s", props: { n: 3 } });
    return [same, await log(t), await used(t, "a"), await t.ev("[price.textContent, host('s').querySelectorAll('i').length, live]")];
  } },
  "the inside is the server's, painted while it loads": { html: box(host("s", { slow: 1 }, { pkg: "layer", inner: "one" })), async run(t) {
    await start(t);
    await t.push(morph("1" + host("s", { slow: 1 }, { pkg: "layer", inner: "two" })));
    await loaded(t);
    await loaded(t);
    return [await log(t), await t.ev("[host('s').textContent, host('s').querySelectorAll('i').length, live]")];
  } },
  "spotlight and confetti": { html: box(host("s", {}, { pkg: "builtin/spotlight", inner: "one" }) + host("c", {}, { pkg: "builtin/confetti" })), async run(t) {
    await start(t);
    await t.ev(builtins + ";0");
    await t.painted();
    await t.push({ op: "bridge.call", id: "c", method: "burst", args: [] });
    await t.push(morph(host("s", {}, { pkg: "builtin/spotlight", inner: "two" }) + host("c", {}, { pkg: "builtin/confetti" })));
    await t.painted();
    return t.ev(`[host("s").textContent, host("s").querySelectorAll(".ux-spotlight").length, host("c").querySelectorAll("canvas").length,
      (({ width, height }) => host("c").firstChild.getContext("2d").getImageData(0, 0, width, height).data.some(Boolean))(host("c").firstChild)]`);
  } },
  "a preset keeps what the visitor did": { html: box(host("a", { items: [{ id: "1" }, { id: "2" }] }, { pkg: "sortablejs" })), async run(t) {
    await start(t);
    await t.ev("window.Sortable = { create: () => ({ destroy() {} }) }; 0");
    await t.ev(widgets + ";0");
    await t.painted();
    await t.ev("host('a').append(host('a').firstChild); 0"); // as after a drag
    await t.push(morph("x" + host("a", { items: [{ id: "1" }, { id: "2" }] }, { pkg: "sortablejs" })));
    return t.ev("host('a').textContent");
  } },
  "a destroy that empties the host around a kept widget": { html: box(host("s", {}, { pkg: "clears", inner: host("a", { n: 1 }) }) + host("b", { n: 1 })), async run(t) {
    await start(t);
    await t.ev(`uxBridge.register("clears", { mount(el) { return { destroy() { el.replaceChildren(); } }; } }); uxBridge.scan(document); 0`);
    await use(t, "a");
    await log(t);
    await t.push(morph("1" + host("s", {}, { pkg: "clears", inner: host("a", { n: 1 }) }) + host("b", { n: 1 })));
    return [await log(t), await used(t, "a"), await t.ev("[live, Object.keys(uxBridge.instances).sort(), document.documentElement.children.length]")];
  } },
  "radios of two widgets": { html: box(`<form>${host("a", {}, { pkg: "sizes" })}</form><form>${host("b", {}, { pkg: "sizes" })}</form>`), async run(t) {
    await start(t);
    await t.push(morph(`1<form>${host("a", {}, { pkg: "sizes" })}</form><form>${host("b", {}, { pkg: "sizes" })}</form>`));
    return t.ev("[...document.forms].map((f) => f.elements.size.value)");
  } },
  "a style with a variable": { html: box(host("a", {}, { more: ' style="--p:1px;padding:var(--p)"' })), async run(t) {
    await start(t);
    await t.push(morph(host("a", {}, { more: ' style="--p:9px;padding:var(--p)"' })));
    return t.ev("[getComputedStyle(host('a')).paddingTop, host('a').style.minHeight]");
  } },
  // Chart.js does so: it adds colours to the data that it is given.
  "a library that writes into its props": { html: box(host("a", { list: [{ n: 1 }] }, { pkg: "writes" })), async run(t) {
    await start(t);
    await t.ev(`uxBridge.register("writes", { fills: true, mount(el, props) { props.list[0].color = "red"; props.more = 1; log.push("mount");
      return { update(p) { log.push("update " + JSON.stringify(p)); if (p.list) p.list[0].color = "red"; } }; } }); uxBridge.scan(document); 0`);
    await t.painted();
    const out = [];
    for (const n of [1, 2, 2]) { await t.push(morph(host("a", { list: [{ n }] }, { pkg: "writes" }))); out.push(await log(t)); }
    await t.push({ op: "bridge.update", id: "a", props: { x: 1 } });
    return [out, await t.ev("[uxBridge.instances.a.props, JSON.parse(host('a').dataset.channelBridgeProps)]")];
  } },
  "the library and the server change class and style": { html: box(host("a", {}, { more: ' class="one two" style="height:100px;color:red;margin:1px"' })), async run(t) {
    await start(t);
    await t.ev("host('a').style.height = '400px'; host('a').classList.remove('two'); 0"); // the library's
    await t.push(morph(host("a", {}, { more: ' class="two three" style="height:100px;color:blue"' })));
    return t.ev("[host('a').style.height, host('a').style.color, host('a').style.marginTop, [...host('a').classList].sort()]");
  } },
  "an update right after a paint while it loads": { html: box(host("s", { slow: 1 }, { pkg: "layer" })), async run(t) {
    await start(t);
    await t.push(morph("1" + host("s", {}, { pkg: "layer" })), { op: "bridge.update", id: "s", props: { n: 2 } });
    await loaded(t);
    await loaded(t);
    return [await log(t), await t.ev("live")];
  } },
  "a field of the page with the same name goes": { html: box('<input name="q" id="page">' + host("a", {})), async run(t) {
    await start(t);
    await t.ev("page.focus(); 0");
    await t.push(morph("gone" + host("a", {})));
    return t.ev("document.activeElement === document.body");
  } },
  "the region keeps its scroll": { html: box(host("a", {})), async run(t) {
    await start(t);
    await t.ev(`document.head.append(Object.assign(document.createElement("style"), { textContent: "#box { height: 200px; overflow: auto }" }));
      host("a").style.height = "3000px"; box.scrollTop = 1500; 0`);
    await t.push(morph("1" + host("a", {})));
    return t.ev("document.querySelector('#box').scrollTop");
  } },
  "destroy that takes time": { html: box(host("a", { n: 1 }, { pkg: "late" }) + host("b", { n: 1 }, { pkg: "late" })), async run(t) {
    await start(t);
    await t.push(morph(host("a", { n: 2 }, { pkg: "late" }) + host("b", { n: 2 }, { pkg: "late" })));
    const waits = await log(t);
    await t.push(morph(host("a", { n: 3 }, { pkg: "late" })));
    await loaded(t);
    return [waits, await log(t), await t.ev("[live, Object.keys(uxBridge.instances)]")];
  } },
  // The server's attributes arrive, what the library set stays.
  "attributes": { html: box(host("a", { n: 1 }, { more: ' class="one two" style="color:red;width:10px" title="x"' })), async run(t) {
    await start(t);
    // The refused onclick stays the library's own.
    await t.ev(`host("a").setAttribute("onclick", "0"); 0`);
    await t.push({ op: "set_attr", target: '[data-channel-bridge-id="a"]', attrs: { lang: "de", onclick: "x" } });
    await t.push(morph(host("a", { n: 1 }, { more: ' class="two three" style="color:blue" data-x="1"' })));
    return t.ev(`[[...host("a").classList].sort(), host("a").style.color, host("a").style.width, host("a").style.minHeight,
      host("a").title, host("a").dataset.x, host("a").lang, host("a").getAttribute("onclick"), live, log.length]`);
  } },
  "bridge.update, then a paint": { html: box(host("a", { n: 1, m: 1 }) + host("b", null)), async run(t) {
    await start(t);
    await log(t);
    await t.push({ op: "bridge.update", id: "a", props: { n: 2 } }, { op: "bridge.update", id: "b", props: { n: 2 } });
    const written = [await log(t), await t.ev(`JSON.parse(host("a").dataset.channelBridgeProps)`)];
    await t.push(morph("1" + host("a", { n: 2, m: 1 }) + host("b", null)));
    const same = await log(t);
    await t.push(morph("2" + host("a", { n: 1, m: 1 }) + host("b", null)));
    return [written, same, await log(t)];
  } },
  "an optimistic paint that is taken back": { html: `<section id="box" data-channel-id="r">${host("a", { n: 1 })}</section>`, async run(t) {
    await start(t);
    await use(t, "a");
    await log(t);
    await t.ev(`window.back = uxChannel.optimisticMorph("r", '<section id="box">wait ${host("a", { n: 1 }).replace(/'/g, "\\'")}</section>'); back(); 0`);
    await t.painted();
    await t.push(morph(host("a", { n: 1 })));
    return [await log(t), await used(t, "a")];
  } },
  // What the check refuses today is refused also in the part that the widget does not take.
  "the check of the HTML": { html: box(host("a", { n: 1 })), async run(t) {
    await start(t);
    await log(t);
    await t.push(WAYS.inner(host("a", { n: 1 }, { more: ' onclick="ran = 1" title="new"', inner: '<img src="x" onerror="ran = 1">' })));
    await t.ev(`host("a").click()`);
    const first = [await log(t), await t.ev(`[ran, host("a").hasAttribute("onclick"), host("a").title, document.querySelectorAll("img").length]`)];
    await t.push(morph(host("a", { n: 1 }, { inner: "<noscript>x</noscript>" })));
    return [first, await log(t), await t.ev(`[ran, live]`)];
  } },
};
