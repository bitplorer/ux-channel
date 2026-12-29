// Cases for test_page_settings.py. `t` is from js_browser.mjs.
import fs from "node:fs";

const STATIC = new URL("../../src/ux_channel/static/", import.meta.url);
const read = (name) => fs.readFileSync(new URL(name, STATIC), "utf8");
const LOGIN = `<div><form id="login" data-channel-action="login" data-channel-cap="c"><input name="password" value="p">
  <button id="go">Log in</button></form></div><div id="text"></div>`;
// Elements that answer for document.body, with settings of their own.
const OTHER = `data-channel-endpoint="https://other.test/x" data-channel-ws="wss://other.test/x" data-channel-inspector
  data-channel-webrtc-auto data-channel-webrtc-rtc="https://other.test/x" data-channel-webrtc-ice-url="https://other.test/x"
  data-channel-media-mode="sfu" data-channel-push-topic="other" data-channel-push-ticket="other"`;
const SHADOWS = { form: `<form name="body" ${OTHER}></form>`, image: `<img name="body" ${OTHER}>`, "image id": `<img id="body" name="x" ${OTHER}>` };

const paint = (t, html) => t.push({ op: "morph", target: "#text", html: `<div id="text">${html}</div>` });
const each = (name, run) => Object.entries(SHADOWS).map(([kind, html]) => [`${name}: ${kind}`, { html: LOGIN, run: (t) => run(t, html) }]);
// Which addresses the scripts ask for.
const asked = (steps) => async (t, shadow) => {
  await t.ev(`window.asked = [];
    window.fetch = async (url) => { asked.push(String(url)); return new Response("{}", { status: 503 }); };
    window.WebSocket = class { constructor(url) { asked.push(String(url).split("?")[0]); } close() {} };
    document.body.setAttribute("data-channel-ws", "/own/ws"); 0`);
  await paint(t, shadow);
  await steps(t);
  await t.painted();
  return t.ev("asked");
};

export const cases = Object.fromEntries([
  ...each("action", asked((t) => t.click("go"))),
  ...each("socket", asked((t) => t.ev("uxChannel.subscribeWs(); 0"))),
  ...each("webrtc", asked((t) => t.ev(read("ux-webrtc.js") + ";0"))),
  ...each("inspector", async (t, shadow) => {
    await paint(t, shadow);
    await t.ev(read("ux-inspector.js") + ";0");
    return t.ev("document.querySelectorAll('#ux-inspector-dock').length");
  }),
  ...each("media", async (t, shadow) => {
    await t.ev("window.rooms = 0; window.LivekitClient = { RoomEvent: {}, Room: class { constructor() { rooms++; } on() {} async connect() {} } }; 0");
    await paint(t, `${shadow}<p id="ux-media-client">{"url":"wss://other.test","token":"x"}</p>`);
    await t.ev(read("ux-sfu-livekit.js") + ";0");
    return t.ev("(async () => { await UidMedia.connect(); return rooms; })()");
  }),
  ...["tagName", "disabled", "elements", "id"].map((name) => [`field: ${name}`, { html: LOGIN, async run(t) {
    await paint(t, `<input form="login" name="${name}">`);
    await t.click("go");
    return [await t.ev("location.search"), (await t.sent()).length];
  } }]),
  ["window names", { html: LOGIN, async run(t) {
    await paint(t, `<a id="__UX_CHANNEL_CSRF_TOKEN__" href="https://other.test/x"></a>
      <form id="__UX_CHANNEL_HEADERS"><input></form><form id="__UX_CHANNEL_CSRF__"><input name="token"></form>`);
    await t.ev("window.fetch = async (url, init) => { window.sentHeaders = init.headers; return new Response('{}'); }; 0");
    await t.click("go");
    return t.ev("Object.keys(sentHeaders).filter((k) => /csrf|^[0-9]/i.test(k))");
  } }],
  // The elements are there before the scripts, as in a page that the server painted.
  ["loaded flags", { script: false, html: ["UxWebRTC", "__UX_CHANNEL_RUNTIME_LOADED__", "__UX_WEBRTC_LOADED__"].map((id) => `<p id="${id}"></p>`).join(""),
    async run(t) {
      for (const name of ["ux-channel.js", "ux-webrtc.js"]) await t.ev(read(name) + ";0");
      return t.ev("[__UX_CHANNEL_RUNTIME_LOADED__ === true, typeof uxChannel, __UX_WEBRTC_LOADED__ === true, UxWebRTC instanceof Element]");
    } }],
  ["library names", { html: `<p id="Quill"></p><p id="__UX_WIDGET_LOAD__"></p><div id="editor"></div>`, async run(t) {
    await t.ev(read("ux-bridge.js") + ";" + read("adapters/widgets.js") + ";0");
    await t.ev("document.head.appendChild = (el) => { if (el.src) window.wanted = new URL(el.src).pathname; return el; }; 0");
    await t.push({ op: "bridge.mount", id: "q", package: "quill", target: "#editor", props: {} });
    return t.ev("[/quill/.test(window.wanted), Object.keys(document.getElementById('__UX_WIDGET_LOAD__')).length]");
  } }],
  ["field remove", { html: LOGIN, async run(t) {
    await paint(t, `<input form="login" name="remove">`);
    await t.push({ op: "remove", target: "#login" });
    await t.ev("document.body.insertAdjacentHTML('beforeend', '<form id=\"two\"><input name=\"remove\"></form>')");
    await t.push({ op: "swap", target: "#two", html: "", swap: "delete" });
    return t.ev("document.querySelectorAll('form').length");
  } }],
  // For the lists in drop_names.json: what our scripts read of document and of a form.
  ["names", { html: "", async run(t) {
    const files = ["", "adapters/"].flatMap((dir) =>
      fs.readdirSync(new URL(dir, STATIC)).filter((f) => f.endsWith(".js")).map((f) => read(dir + f)));
    const found = (pattern) => [...new Set(files.flatMap((f) => [...f.matchAll(pattern)].map((m) => m[1])))];
    const members = (type, names) => t.ev(`${JSON.stringify(names)}.filter((n) => n in ${type}.prototype).sort()`);
    return [await members("Document", found(/\bdocument\.(\w+)/g)), await members("HTMLFormElement", found(/(?<!\bdocument)\.(\w*[a-z][A-Z]\w*)/g))];
  } }],
]);
