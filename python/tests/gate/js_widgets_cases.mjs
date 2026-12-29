// Cases for test_widgets.py. `t` is from js_browser.mjs.
import fs from "node:fs";

const read = (name) => fs.readFileSync(new URL(`../../src/ux_channel/static/${name}`, import.meta.url), "utf8");
const MARKUP = `<img class=added src=x onerror="window.ran = 1">A & B`;

// The page has the libraries, so nothing comes from a CDN. These parts of them take HTML, as the real ones do.
const LIBRARIES = `
  const box = () => document.body.appendChild(document.createElement("div"));
  window.L = {
    map: () => ({ setView() { return this; }, removeLayer() {}, invalidateSize() {}, remove() {} }),
    tileLayer: (_url, o) => ({ addTo() { box().innerHTML = o.attribution; } }),
    marker: () => ({ bindPopup(html) { box().innerHTML = html; }, addTo() {} }),
  };
  window.Sortable = { create: () => ({ destroy() {} }) };
  window.Swiper = class { update() {} };
  window.Quill = class {
    constructor(el) { this.root = el; this.clipboard = { convert: ({ html }) => ({ read: html }) }; }
    setContents(delta) { this.root.textContent = "read by Quill: " + delta.read; }
  };
  window.mermaid = { initialize: (o) => { window.level = o.securityLevel; }, run: async ({ nodes }) => { nodes[0].textContent = "level " + level; } };
  // As the full build does it: a text in "x" is code.
  window.lottie = { loadAnimation({ container, animationData, path }) {
    container.textContent = JSON.stringify({ animationData, path });
    (function look(n) { if (!n || typeof n !== "object") return; if (n.x) { try { eval(String(n.x)); } catch (e) {} } Object.values(n).forEach(look); })(animationData);
    return { destroy() {}, setSpeed() {} };
  } };0`;

const shows = (name, props, update) => ({ html: `<div id="w"></div>`, async run(t) {
  await t.ev(LIBRARIES);
  await t.ev(read("ux-bridge.js") + ";0");
  await t.ev(read("adapters/widgets.js") + ";0");
  await t.ev(`uxBridge.apply(${JSON.stringify({ op: "bridge.mount", id: "w", package: name, target: "#w", props })})`);
  if (update) await t.ev(`uxBridge.apply(${JSON.stringify({ op: "bridge.update", id: "w", props: update })})`);
  await t.painted();
  return t.ev(`[document.body.innerText.trim().split(/\\n+/), document.querySelectorAll(".added").length, window.ran || 0]`);
} });

// Each part is refused by the strict policy, and none of them is a handler.
const PARTS = { html: `<b class=added>bold</b><iframe class=added src="/x"></iframe><base class=added href="https://other.test/">
  <form name=body class=kept></form><svg><style>b{}</style></svg>` };
const parts = (name, props) => ({ html: `<div id="w"></div>`, async run(t) {
  await shows(name, props).run(t);
  return t.ev(`[[...document.querySelectorAll("#w .added, body > div .added")].map((el) => el.localName), document.querySelectorAll(".kept[name], svg style").length, document.baseURI]`);
} });
const CODE = "window.ran = 1";
const ANIMATION = { fonts: { list: [{ fName: "a", fPath: "https://other.test/a.css" }] },
  layers: [{ ks: { o: { k: 1, x: CODE }, r: { k: 1, x: [CODE] }, p: { s: true, x: { k: 5 }, y: { k: 6 } } } }, { i: { x: [0.8], y: [1] } }], assets: [] };
const lottie = (props, answer) => ({ html: `<div id="w"></div>`, async run(t) {
  await t.ev(`window.fetch = async (url) => { window.asked = String(url); return new Response(${JSON.stringify(JSON.stringify(answer || {}))}); }; 0`);
  await shows("lottie-web", props).run(t);
  const { animationData } = JSON.parse(await t.ev("document.getElementById('w').textContent"));
  return [await t.ev("[window.ran || 0, window.asked || '']"), animationData.fonts.list, animationData.layers, animationData.assets];
} });

const BOLD = { html: "<b class=added>bold</b>" };
const POINT = { lat: 1, lng: 1 };
export const cases = {
  "sortable label": shows("sortablejs", { items: [{ id: "a", label: MARKUP }] }),
  "sortable label object": shows("sortablejs", { items: [{ id: "a", label: { html: MARKUP } }] }),
  "sortable id": shows("sortablejs", { items: [{ id: MARKUP }] }),
  "sortable update": shows("sortablejs", { items: [] }, { items: [{ id: "a", label: MARKUP }] }),
  "sortable html": shows("sortablejs", { items: [{ id: "a", label: "no", ...BOLD }] }),
  "swiper text": shows("swiper", { slides: [MARKUP], navigation: false }),
  "swiper update": shows("swiper", { slides: [], navigation: false }, { slides: [MARKUP] }),
  "swiper html": shows("swiper", { slides: [BOLD], navigation: false }),
  "leaflet text": shows("leaflet", { attribution: MARKUP, markers: [{ ...POINT, popup: MARKUP }] }),
  "leaflet html": shows("leaflet", { attribution: BOLD, markers: [{ ...POINT, popup: BOLD }] }),
  "quill html": shows("quill", { html: MARKUP }),
  "quill update": shows("quill", {}, { html: MARKUP }),
  "sortable handler": shows("sortablejs", { items: [{ id: "a", html: MARKUP }] }),
  "swiper handler": shows("swiper", { slides: [{ html: MARKUP }], navigation: false }),
  "leaflet handler": shows("leaflet", { attribution: { html: MARKUP }, markers: [{ ...POINT, popup: { html: MARKUP } }] }),
  "sortable parts": parts("sortablejs", { items: [{ id: "a", ...PARTS }] }),
  "swiper parts": parts("swiper", { slides: [PARTS], navigation: false }),
  "leaflet parts": parts("leaflet", { attribution: PARTS }),
  "mermaid": shows("mermaid", { chart: "A", securityLevel: "loose" }),
  "mermaid update": shows("mermaid", { chart: "A" }, { chart: "B", securityLevel: "loose" }),
  "lottie data": lottie({ animationData: ANIMATION }),
  "lottie file": lottie({ src: "/files/a.json" }, { ...ANIMATION, assets: [{ id: "i", u: "images/", p: "b.png" }] }),
};
