// Cases for test_peer_drivers.py. `t` is from js_browser.mjs.
import fs from "node:fs";

const drivers = fs.readFileSync(new URL("../../src/ux_channel/static/ux-peer-dom-drivers.js", import.meta.url), "utf8");
const MARKUP = `<b>new</b><img src=x onerror="window.ran = 1">`;

const puts = (call, before = "0") => ({ html: `<div id="w">old</div>`, async run(t) {
  await t.ev(before + ";0");
  await t.ev(drivers + ";0");
  await t.ev(`uxcPeerDom.${call};0`);
  await t.painted();
  return t.ev(`[document.getElementById("w").textContent, document.querySelectorAll("[onerror]").length, window.ran || 0]`);
} });

const shadow = (html) => `applyShadow("#w", ${JSON.stringify(html)})`;
const op = (op, html) => `applyDomOps([${JSON.stringify({ op, target: "#w", html })}])`;
const ALONE = "delete window.uxChannel";
export const cases = {
  "shadow": puts(shadow(MARKUP)),
  "morph": puts(op("morph", MARKUP)),
  "swap": puts(op("swap", MARKUP)),
  "shadow refused": puts(shadow("<noscript>x</noscript>")),
  "morph refused": puts(op("morph", "<noscript>x</noscript>")),
  "shadow alone": puts(shadow("<b>new</b>"), ALONE),
  "morph alone": puts(op("morph", "<b>new</b>"), ALONE),
};
