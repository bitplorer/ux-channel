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
  };0`;

const shows = (name, props, update) => ({ html: `<div id="w"></div>`, async run(t) {
  await t.ev(LIBRARIES);
  await t.ev(read("ux-bridge.js") + ";0");
  await t.ev(read("adapters/widgets.js") + ";0");
  await t.ev(`uxBridge.apply(${JSON.stringify({ op: "bridge.mount", id: "w", package: name, target: "#w", props })})`);
  if (update) await t.ev(`uxBridge.apply(${JSON.stringify({ op: "bridge.update", id: "w", props: update })})`);
  await t.painted();
  return t.ev(`[document.body.innerText.trim().split(/\\n+/), document.querySelectorAll(".added").length, window.ran || 0]`);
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
};
