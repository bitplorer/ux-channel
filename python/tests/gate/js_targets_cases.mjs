// Cases for test_targets.py. `t` is from js_browser.mjs.
import fs from "node:fs";
import path from "node:path";

const load = (t, file) => t.ev(fs.readFileSync(path.join(path.dirname(process.argv[3]), file), "utf8") + "; 1");
const IDS = ["a.b", "a:b", "1x", "x@y.z", "k[0]", "q\"q", "b\\b"];
const quoted = (text) => text.replaceAll('"', "&quot;");
const each = (run) => ({ html: "<p id=a class=b>other</p>" + IDS.map((id) => `<input id="${quoted(id)}" value="v">`).join(""), async run(t) {
  await t.ev(`window.warned = []; console.warn = (...line) => warned.push(line.join(" ")); 1`);
  const wrong = [];
  for (const id of IDS) if (!(await run(t, id, `document.getElementById(${JSON.stringify(id)})`))) wrong.push(id);
  return [wrong, await t.ev("warned")];
} });

export const cases = {
  "focus": each(async (t, id, el) => { await t.push({ op: "focus", target: "#" + id, select: true }); return t.ev(`document.activeElement === ${el} && ${el}.selectionEnd === 1`); }),
  "set_attr": each(async (t, id, el) => { await t.push({ op: "set_attr", target: "#" + id, attrs: { title: "x" } }); return t.ev(`${el}.title === "x"`); }),
  "morph": each(async (t, id, el) => { await t.push({ op: "morph", target: "#" + id, html: `<input id="${quoted(id)}" value="new">` }); return t.ev(`${el}.value === "new"`); }),
  "CSS still works": { html: `<p id="cart" class="open">x</p><p id="q"><b>x</b></p>`, async run(t) {
    await t.push({ op: "set_text", target: "#cart.open", text: "1" }, { op: "set_text", target: "#q > b", text: "2" });
    return t.ev("document.body.textContent.slice(0, 2)");
  } },
  "focus: nothing there": { html: "", async run(t) {
    await t.ev(`window.warned = []; console.warn = (...line) => warned.push(line.join(" ")); 1`);
    await t.push({ op: "focus", target: "#no.one" });
    return t.ev("warned");
  } },
  "an error of a field": { html: IDS.map((id) => `<div><input name="${quoted(id)}"><span data-channel-error="${quoted(id)}"></span></div>`).join(""), async run(t) {
    await t.ev(`uxChannel.applyFieldErrors(${JSON.stringify(Object.fromEntries(IDS.map((id) => [id, "bad"])))})`);
    return t.ev(`[...document.querySelectorAll("div")].map((d) => d.children[0].getAttribute("aria-invalid") + d.children[1].textContent)`);
  } },
  "a bridge": { html: IDS.map((id) => `<div id="${quoted(id)}" data-channel-bridge-id="${quoted(id)}"></div>`).join(""), async run(t) {
    await load(t, "ux-bridge.js");
    await t.ev(`window.on = []; uxBridge.register("x", { mount: (el) => { on.push(el.id); return {}; } }); 1`);
    for (const id of IDS) await t.push({ op: "bridge.mount", id, package: "x" }, { op: "bridge.mount", id: "by " + id, package: "x", target: "#" + id });
    return t.ev(`${JSON.stringify(IDS)}.filter((id) => on.filter((one) => one === id).length !== 2)`);
  } },
  "the drivers of a peer": each(async (t, id, el) => { await load(t, "ux-peer-dom-drivers.js"); await t.ev(`uxcPeerDom.setPending(${JSON.stringify("#" + id)}, true)`); return t.ev(`${el}.getAttribute("aria-busy") === "true"`); }),
  "the picture of a participant": { html: `<video data-channel-media-video="Ann O'Neil &quot;A&quot;"></video>`, async run(t) {
    await load(t, "ux-sfu-livekit.js");
    return t.ev(`(async () => {
      let heard; const where = [];
      window.LivekitClient = { RoomEvent: { TrackSubscribed: "s" }, Room: class { on(name, f) { if (name === "s") heard = f; } async connect() {} } };
      await UidMedia.connect({ url: "u", token: "t", canPublish: false });
      heard({ kind: "video", attach: (el) => where.push(el.tagName) }, {}, { identity: ${JSON.stringify(`Ann O'Neil "A"`)} });
      return where;
    })()`);
  } },
  "a region": { html: IDS.map((id) => `<p data-channel-id="${quoted(id)}">old</p>`).join(""), async run(t) {
    return t.ev(`${JSON.stringify(IDS)}.map((id) => { const back = uxChannel.optimisticMorph(id, "<p>new</p>"); return !!back && document.querySelectorAll("p").length; })`);
  } },
};
