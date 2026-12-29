// Cases for test_inspector.py. `t` is from js_browser.mjs.
import fs from "node:fs";

const inspector = fs.readFileSync(new URL("../../src/ux_channel/static/ux-inspector.js", import.meta.url), "utf8");
const MARKUP = `"><img src=x onerror="window.ran = 1"><i class=added>`;

async function shows(t, frames) {
  await t.ev(`window.fetch = async () => ({ json: async () => ({ frames: ${JSON.stringify(frames)} }) });
    document.body.setAttribute("data-channel-inspector", "")`);
  await t.ev(inspector + ";0");
  await t.until(`uidInspector.frames().length === ${frames.length}`);
  await t.painted();
  return t.ev(`({
    ran: window.ran || 0,
    added: document.querySelectorAll("#ux-inspector-dock :is(img, .added)").length,
    streams: [...document.querySelectorAll(".ux-insp-streams .row")].map((r) => [r.dataset.req, r.textContent]),
    frames: [...document.querySelectorAll(".ux-insp-frames .row")].map((r) => [r.dataset.seq, r.textContent]),
  })`);
}

export const cases = {
  "local and server frames": { html: "", async run(t) {
    await shows(t, [{ seq: 1, ts: 1, kind: "server", summary: "one" }, { seq: 1, ts: 2, kind: "server", summary: "after a restart" }]);
    await t.ev(`uidInspector.push({ kind: "local", summary: "two" }); uidInspector.push({ kind: "local", summary: "three" })`);
    return t.ev(`[...document.querySelectorAll(".ux-insp-frames .row")].map((_, i) => {
      const row = document.querySelectorAll(".ux-insp-frames .row")[i];
      row.click();
      return [row.dataset.seq, row.textContent, JSON.parse(document.querySelector(".ux-insp-detail pre").textContent).summary];
    })`);
  } },
  "markup is text": { html: "", run: (t) => shows(t, [
    { seq: MARKUP, ts: 1, kind: MARKUP, summary: MARKUP, request_id: MARKUP, action: MARKUP, duration_ms: MARKUP, ok: false },
  ]) },
  "a request": { html: "", async run(t) {
    const seen = await shows(t, [
      { seq: 1, ts: 1, kind: "intent.in", summary: "intent Cart.add", request_id: "r1", action: "Cart.add" },
      { seq: 2, ts: 2, kind: "result.out", summary: "result ok=True", request_id: "r1", action: "Cart.add", duration_ms: 3, ok: true },
      { seq: 3, ts: 3, kind: "custom", summary: "other", request_id: "__proto__" },
    ]);
    await t.ev(`document.querySelector('[data-req="r1"]').click(); document.querySelector('[data-seq="2"]').click()`);
    return [seen.streams, seen.frames, await t.ev(`[document.querySelectorAll(".ux-insp-frames .row").length,
      document.querySelector(".ux-insp-streams .on").dataset.req, JSON.parse(document.querySelector(".ux-insp-detail pre").textContent).summary]`)];
  } },
};
