// Cases for test_refused_html.py. `t` is from js_browser.mjs.
const PAGE = '<div id="box"><p id="old">old</p></div><i id="later"></i>';
const BAD = '<p onclick="ran = 1">new <a href="javascript:ran = 1">link</a><img src="x" onerror="ran = 1"><img src="y" onerror="ran = 1"></p>';
const box = (inner) => `<div id="box">${inner}</div>`;
const WAYS = {
  morph: (inner) => ({ op: "morph", html: box(inner) }),
  outer: (inner) => ({ op: "swap", swap: "outerHTML", html: box(inner) }),
  inner: (inner) => ({ op: "swap", swap: "innerHTML", html: inner }),
  beside: (inner) => ({ op: "swap", swap: "beforeend", html: inner }),
};

// The box, whether a handler ran, the console, the failed ops, and whether the next op ran.
async function paint(t, op) {
  await t.ev(`window.ran = 0; window.said = []; window.failed = [];
    console.warn = (...parts) => said.push(parts);
    document.addEventListener("channel:opError", (e) => failed.push(e.detail.op.op + ": " + e.detail.error.message)); 0`);
  await t.push({ target: "#box", ...op }, { op: "set_text", target: "#later", text: "ran" });
  await t.ev(`document.querySelectorAll("#box p, #box a").forEach((el) => el.click()); 0`);
  return t.ev(`[document.getElementById("box").innerHTML, ran, said, failed, document.getElementById("later").textContent]`);
}

// The browser writes the cleaned HTML in another way than it read it.
const writes = (change) => `const native = Object.getOwnPropertyDescriptor(Element.prototype, "innerHTML");
  Object.defineProperty(Element.prototype, "innerHTML", { ...native,
    get() { const html = native.get.call(this); return this.isConnected ? html : ${change}; } }); 0`;

export const cases = {
  "an optimistic paint": { html: PAGE, async run(t) {
    const undo = `const undo = uxChannel.optimisticMorph("box", "<p>new</p><noscript>x</noscript>"); const kept = box.innerHTML; undo();`;
    await t.ev(`document.getElementById("box").dataset.channelId = "box"; ${undo} window.seen = [kept, box.innerHTML]; 0`);
    return t.ev("seen");
  } },
};
for (const [way, op] of Object.entries(WAYS)) {
  cases[`attributes: ${way}`] = { html: PAGE, run: (t) => paint(t, op(BAD)) };
  cases[`all of it: ${way}`] = { html: PAGE, run: (t) => paint(t, op("<p>new</p><noscript>x</noscript>")) };
  cases[`the check cannot run: ${way}`] = { html: PAGE, run: async (t) => { await t.ev("window.DOMParser = undefined; 0"); return paint(t, op(BAD)); } };
  cases[`a noscript after the cleaning: ${way}`] = { html: PAGE, run: async (t) => {
    await t.ev(writes("html + '<noscript>x</noscript>'")); return paint(t, op(BAD)); } };
  cases[`a handler after the cleaning: ${way}`] = { html: PAGE, run: async (t) => {
    await t.ev(writes(`html.replace("<p>", '<p onclick="ran = 1">')`)); return paint(t, op(BAD)); } };
  cases[`nothing refused: ${way}`] = { html: PAGE, run: (t) => paint(t, op("<p>new</p>")) };
  cases[`empty: ${way}`] = { html: PAGE, run: (t) => paint(t, op("")) };
}
