// node js_browser.mjs <browser> <client.js> <idiomorph.js> <cases.mjs>: real keys and clicks in a real browser.
// Prints {case: result}. The page's calls wait in `calls` until the case answers them.
import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

const [binary, client, idiomorph, casesFile] = process.argv.slice(2);
const { cases } = await import(pathToFileURL(casesFile));
const profile = fs.mkdtempSync(path.join(os.tmpdir(), "ux-browser-"));
const browser = spawn(binary, ["--headless=new", "--disable-gpu", "--no-sandbox", "--disable-dev-shm-usage",
  "--no-first-run", "--remote-debugging-pipe", `--user-data-dir=${profile}`, "about:blank"],
  { stdio: ["ignore", "ignore", "ignore", "pipe", "pipe"] });

let id = 0, rest = "", onEvent = () => {};
const pending = new Map();
browser.stdio[4].setEncoding("utf8").on("data", (chunk) => {
  const parts = (rest + chunk).split("\0");
  rest = parts.pop();
  for (const part of parts) {
    const msg = JSON.parse(part);
    if (msg.method === "Inspector.targetCrashed") console.error("the page crashed"); // the limit in test_dialog.py ends it
    if (!msg.id) { onEvent(msg); continue; }
    const { resolve, reject, slow } = pending.get(msg.id);
    pending.delete(msg.id);
    clearTimeout(slow);
    if (msg.error) reject(new Error(JSON.stringify(msg.error))); else resolve(msg.result);
  }
});
function send(method, params = {}, sessionId) {
  return new Promise((resolve, reject) => {
    const slow = setTimeout(() => console.error("no answer for 20 s:", method, params.expression || ""), 20000).unref();
    pending.set(++id, { resolve, reject, slow });
    browser.stdio[3].write(JSON.stringify({ id, method, params, sessionId }) + "\0");
  });
}

const STUB = `
  window.calls = [];
  window.fetch = (url, init) => new Promise((resolve, reject) => {
    const body = JSON.parse(init.body);
    calls.push({ text: body.action + " " + JSON.stringify(body.args), form: body.form, open: true,
      fail() { this.open = false; reject(new Error("down")); },
      answer(ops, result) { this.open = false; resolve({ ok: true, status: 200, headers: { get: () => "application/json" },
        json: async () => ({ v: "1", ok: true, ops: ops || [], ...result }) }); } });
  });`;

async function page(html, { idio, script = true }) {
  const { targetId } = await send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });
  const call = (method, params) => send(method, params, sessionId);
  await call("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  const held = Promise.withResolvers(); // the request for /held.js, until t.deliver answers it
  const loaded = new Promise((resolve) => {
    onEvent = (msg) => {
      if (msg.sessionId !== sessionId) return;
      if (msg.method === "Page.loadEventFired") resolve();
      if (msg.method !== "Fetch.requestPaused") return;
      if (msg.params.request.url.endsWith("/held.js")) return held.resolve(msg.params.requestId);
      const code = [STUB, idio && fs.readFileSync(idiomorph, "utf8"), script && fs.readFileSync(client, "utf8")]
        .map((s) => "<script>" + (s || "").replace(/<\/script/gi, "<\\/script") + "</script>").join("");
      call("Fetch.fulfillRequest", { requestId: msg.params.requestId, responseCode: 200,
        responseHeaders: [{ name: "content-type", value: "text/html; charset=utf-8" }],
        body: Buffer.from(`<!doctype html><title>t</title><body>${html}${code}</body>`).toString("base64") }).catch(() => {}); // the icon, after the page was closed
    };
  });
  await call("Inspector.enable");
  await call("Page.enable");
  await call("Page.navigate", { url: "https://app.test/" });
  await loaded;
  const t = {
    async ev(expression) {
      const r = await call("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true, userGesture: false });
      if (r.exceptionDetails) throw new Error(expression + ": " + (r.exceptionDetails.exception.description || r.exceptionDetails.text));
      return r.result.value;
    },
    async until(expression) {
      for (const end = Date.now() + 20000; Date.now() < end;) if (await t.ev(`!!(${expression})`)) return;
      throw new Error("never true: " + expression);
    },
    // `more`: { modifiers: 1 Alt, 2 Ctrl, 4 Meta, 8 Shift } or { autoRepeat: true }.
    async key(name, more) {
      const code = { Escape: 27, Tab: 9, Enter: 13, End: 35, Home: 36, ArrowLeft: 37, ArrowUp: 38, ArrowRight: 39, ArrowDown: 40 }[name]
        || name.toUpperCase().charCodeAt(0);
      const typed = name === "Enter" ? { text: "\r" } : name.length === 1 ? { text: name } : {};
      const sent = { key: name, code: name, windowsVirtualKeyCode: code, ...more };
      await call("Input.dispatchKeyEvent", { type: "keyDown", ...typed, ...sent });
      await call("Input.dispatchKeyEvent", { type: "keyUp", ...sent });
      await t.painted();
    },
    async at(x, y) {
      for (const type of ["mousePressed", "mouseReleased"]) await call("Input.dispatchMouseEvent", { type, x, y, button: "left", clickCount: 1 });
      await t.painted();
    },
    input: (kind, params) => call(`Input.dispatch${kind}Event`, params),
    async drag(x, y, toX, toY) {
      await call("Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", clickCount: 1 });
      await call("Input.dispatchMouseEvent", { type: "mouseMoved", x: toX, y: toY, button: "left" });
      await call("Input.dispatchMouseEvent", { type: "mouseReleased", x: toX, y: toY, button: "left", clickCount: 1 });
      await t.painted();
    },
    async click(id) {
      const [x, y] = await t.ev(`(() => { const b = document.getElementById("${id}").getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2]; })()`);
      await t.at(x, y);
    },
    // A dialog's close event is a task of its own: two frames are after it.
    painted: () => t.ev("new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(r))))"),
    async answer(ops, result) {
      await t.until("calls.some((c) => c.open)");
      await t.ev(`calls.find((c) => c.open).answer(${JSON.stringify(ops || [])}, ${JSON.stringify(result || {})})`);
      await t.painted();
    },
    async push(...ops) { await t.ev(`uxChannel.applyResult({ v: "1", ok: true, ops: ${JSON.stringify(ops)} }).then(() => 1)`); await t.painted(); },
    deliver: async (script) => call("Fetch.fulfillRequest", { requestId: await held.promise, responseCode: 200,
      responseHeaders: [{ name: "content-type", value: "text/javascript" }], body: Buffer.from(script).toString("base64") }),
    // As when the Wi-Fi goes away and comes back.
    async network(up) {
      await call("Network.enable");
      await call("Network.emulateNetworkConditions", { offline: !up, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
    },
    sent: () => t.ev("calls.map((c) => c.text)"),
    focus: () => t.ev("document.activeElement.id || document.activeElement.tagName"),
    // The open modal dialogs. A dialog that only has the attribute is not one.
    open: () => t.ev("[...document.querySelectorAll('dialog')].filter((d) => d.open && d.matches(':modal')).map((d) => d.id)"),
  };
  return { t, close: () => send("Target.closeTarget", { targetId }) };
}

const out = {};
let failed = null;
try {
  for (const [name, { html, script, run }] of Object.entries(cases)) {
    for (const idio of [false, true]) {
      console.error(name, idio ? "idiomorph" : "plain"); // how far it came, if the run does not end
      const { t, close } = await page(html, { idio, script });
      try { out[`${name} ${idio ? "idiomorph" : "plain"}`] = await run(t); } catch (err) { out[`${name} ${idio ? "idiomorph" : "plain"}`] = String(err); }
      await close();
    }
  }
} catch (err) { failed = err; }
const ended = new Promise((resolve) => browser.once("exit", resolve));
send("Browser.close").catch(() => {});
await ended;
fs.rmSync(profile, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
if (failed) throw failed;
console.log(JSON.stringify(out));
process.exit(0);