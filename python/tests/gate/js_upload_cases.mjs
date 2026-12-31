// Cases for test_upload_client.py. `t` is from js_browser.mjs. The requests with files wait in `uploads`.
const RULE = { field: "files", max_bytes: 1000, max_files: 2, types: [".pdf", ".png"] };
const attrs = (cap = "c1") => `data-channel-action="add" data-channel-cap="${cap}" data-channel-uploads='${JSON.stringify(RULE)}'`;
const inner = (cap) => `<input type="file" multiple id="files" name="files"><p id="error" data-channel-error="files" hidden></p>
  <input id="note" name="note" value="hi">
  <progress id="bar" data-channel-upload-progress hidden></progress>
  <button type="button" id="stop" data-channel-upload-cancel hidden>Cancel</button>
  <button type="submit" id="go" ${attrs(cap)}>Send</button>`;
const form = (cap) => `<form id="f" data-channel-id="f">${inner(cap)}</form>`;

const alone = (cap) => `<div data-channel-id="d"><input type="file" id="files" name="files" ${attrs(cap)} data-channel-on="change">
  <progress id="bar" data-channel-upload-progress hidden></progress>
  <button type="button" id="stop" data-channel-upload-cancel hidden>Cancel</button></div>`;
const ALONE = alone();
const change = "document.getElementById('files').dispatchEvent(new Event('change', { bubbles: true })), 1";

const STUB = `
  window.uploads = [];
  window.XMLHttpRequest = class {
    constructor() { this.upload = {}; this.headers = {}; this.open_ = false; }
    open(method, url) { this.url = method + " " + url; }
    setRequestHeader(name, value) { this.headers[name] = value; }
    getResponseHeader(name) { return name.toLowerCase() === "content-type" ? "application/ux-channel+json" : null; }
    send(body) { this.body = body; this.open_ = true; uploads.push(this); }
    abort() { if (!this.open_) return; this.open_ = false; this.aborted = true; this.upload.onloadend?.(); this.onabort(); this.onloadend?.(); }
    sent(part) { this.upload.onprogress({ loaded: this.body.size * part, total: this.body.size }); if (part === 1) { this.upload.onload(); this.upload.onloadend?.(); } }
    fail() { this.open_ = false; this.upload.onloadend?.(); this.onerror(); this.onloadend?.(); }
    answer(result, status) { this.open_ = false; this.status = status || 200; this.responseText = JSON.stringify({ v: "1", ok: true, ops: [], ...result }); this.onload(); this.onloadend?.(); }
  };
  // [name, size] or [name, size, a character for the content]
  window.pick = (...files) => {
    const list = new DataTransfer();
    files.forEach(([name, size, char]) => list.items.add(new File([(char || "x").repeat(size)], name, { lastModified: 1 })));
    document.getElementById("files").files = list.files;
  };`;

const ready = async (t, ...files) => { await t.ev(STUB + "1"); await t.ev(`pick(...${JSON.stringify(files)})`); };
const send = async (t, ...files) => { await ready(t, ...files); await t.click("go"); };
const upload = async (t, code) => { await t.ev(`uploads.at(-1).${code}, 1`); await t.painted(); };
const count = (t) => t.ev("[uploads.length, calls.length]");
const error = (t) => t.ev("document.getElementById('error').textContent");
const picked = (t) => t.ev("document.getElementById('files').files.length");
const toasts = (t) => t.ev("[...document.querySelectorAll('#ux-channel-toasts > *')].map((n) => n.textContent)");
// [progress shown and its value, cancel shown, busy]
const shown = (t) => t.ev(`[bar.hidden ? null : Math.round(bar.value * 100), !document.getElementById("stop").hidden, go.getAttribute("aria-busy")]`);

// Whether the browser would ask before it leaves the page.
const asks = (t) => t.ev(`!dispatchEvent(new Event("beforeunload", { cancelable: true }))`);

const PDF = ["a.pdf", 10], PNG = ["é.PNG", 5, "y"];
const EXPIRED = { ok: false, error: { code: "cap_expired", message: "expired", details: { once: false } } };

// After these ends of an upload its once-Cap expires: how many uploads there are then. One more than sent: it went again by itself.
const expire = async (t, sent, page) => {
  await t.ev(`window.fetch = async (url) => ({ ok: true, status: 200, redirected: false, url: String(url),
    headers: { get: () => "text/html" }, text: async () => ${JSON.stringify(`<!doctype html><body>${page}</body>`)} })`);
  await upload(t, `answer(${JSON.stringify({ ok: false, error: { code: "cap_expired", message: "expired", details: { once: true } } })}, 401)`);
  await t.until(`uploads.length > ${sent} || document.querySelector("#ux-channel-toasts")?.textContent.includes("too long")`);
  return t.ev("uploads.length");
};
const expired = (...ends) => ({ html: form(), async run(t) {
  await ready(t, PDF);
  for (const [i, steps] of ends.entries()) {
    await t.until(`(go.click(), uploads.length === ${i + 1})`);
    for (const step of steps) await (step === "cancel" ? t.click("stop") : upload(t, step));
  }
  await t.until(`(go.click(), uploads.length === ${ends.length + 1})`);
  return expire(t, ends.length + 1, form("c2"));
} });

export const cases = {
  "expired after a cut": expired(["sent(0.5)", "fail()"]),
  "expired after a lost answer": expired(["sent(1)", "fail()"]),
  "expired after a lost answer and a cut": expired(["sent(1)", "fail()"], ["sent(0.5)", "fail()"]),
  "expired after a cancel": expired(["sent(0.5)", "cancel"]),
  "expired after a replaced one and a lost answer": { html: ALONE, async run(t) {
    await ready(t);
    for (const [i, steps] of [["sent(0.5)"], ["sent(1)", "fail()"], []].entries()) {
      await t.ev(`pick(["${i}.pdf", 10])`);
      await t.ev(change);
      await t.until(`uploads.length === ${i + 1}`);
      for (const step of steps) await upload(t, step);
    }
    return expire(t, 3, alone("c2"));
  } },
  "the request": { html: form(), async run(t) {
    await send(t, PDF, PNG);
    return t.ev(`(async () => { const u = uploads[0]; const bytes = new Uint8Array(await u.body.arrayBuffer());
      return [u.url, u.headers["X-Channel"], u.headers["Content-Type"], btoa(String.fromCharCode(...bytes)), calls.length]; })()`);
  } },
  "no file": { html: form(), async run(t) {
    await send(t);
    return t.ev("[uploads.length, calls[0].form]");
  } },
  "progress": { html: form(), async run(t) {
    await send(t, PDF);
    const seen = [await shown(t)];
    await upload(t, "sent(0.5)");
    seen.push(await shown(t));
    await upload(t, "sent(1)");
    seen.push(await shown(t));
    await upload(t, "answer()");
    return [...seen, await shown(t), await picked(t), await toasts(t)];
  } },
  "a paint in between": { html: form(), async run(t) {
    await send(t, PDF);
    await t.push({ op: "morph", target: "#f", html: form() });
    await upload(t, "sent(0.5)");
    return t.ev(`[bar.hidden, bar.value, document.getElementById("stop").hidden]`);
  } },
  "cancel": { html: form(), async run(t) {
    await send(t, PDF);
    await upload(t, "sent(0.5)");
    await t.click("stop");
    const seen = [await t.ev("uploads[0].aborted"), await shown(t), await t.focus(), await toasts(t), await picked(t)];
    await t.until("(go.click(), uploads.length === 2)"); // the same file, once this is no double click any more
    return [...seen, await count(t)];
  } },
  "cancel after the last byte": { html: form(), async run(t) {
    await send(t, PDF);
    await upload(t, "sent(1)");
    await t.ev(`document.getElementById("stop").click()`);
    return t.ev("!!uploads[0].aborted");
  } },
  "refused before sending": { html: form(), async run(t) {
    await send(t, ["big.pdf", 1001], ["a.exe", 3], ["b.pdf", 1]);
    const seen = [await count(t), await error(t), await t.ev("document.getElementById('files').getAttribute('aria-invalid')"), await picked(t)];
    await t.ev("pick(['ok.pdf', 1000])");
    await t.click("go");
    return [...seen, await count(t), await error(t)];
  } },
  "refused by the server": { html: form(), async run(t) {
    await send(t, PDF);
    await upload(t, `answer(${JSON.stringify({ ok: false, error: { code: "validation", message: "no", fields: { files: ["Not today"] } } })}, 422)`);
    return [await error(t), await picked(t), await shown(t)];
  } },
  "no second try by itself": { html: form(), async run(t) {
    await send(t, PDF);
    await upload(t, `answer(${JSON.stringify({ ok: false, error: { code: "unavailable", message: "Full", retryable: true } })}, 503)`);
    return [await toasts(t), await count(t)];
  } },
  "cut off": { html: form(), async run(t) {
    await send(t, PDF);
    await upload(t, "sent(0.5)");
    await upload(t, "fail()");
    return [await toasts(t), await picked(t)];
  } },
  "cut off after the last byte": { html: form(), async run(t) {
    await send(t, PDF);
    await upload(t, "sent(1)");
    await upload(t, "fail()");
    return toasts(t);
  } },
  "silence": { html: form(), async run(t) {
    await t.ev("document.body.setAttribute('data-channel-timeout', '50')");
    await send(t, PDF);
    await t.until("uploads[0].aborted");
    await t.painted();
    return toasts(t);
  } },
  "an expired Cap": { html: form(), async run(t) {
    await t.ev(`window.fetch = async (url) => ({ ok: true, status: 200, redirected: false, url: String(url),
      headers: { get: () => "text/html" }, text: async () => ${JSON.stringify(`<!doctype html><body>${form("c2")}</body>`)} })`);
    await send(t, PDF);
    await upload(t, `answer(${JSON.stringify(EXPIRED)}, 401)`);
    await t.until("uploads.length === 2");
    return t.ev(`(async () => { const text = await uploads[1].body.slice(4).text();
      const end = text.lastIndexOf("}") + 1; return [JSON.parse(text.slice(0, end)).cap, text.slice(end)]; })()`);
  } },
  "leaving the page": { html: form(), async run(t) {
    await ready(t, PDF);
    const seen = [await asks(t)];
    await t.click("go");
    seen.push(await asks(t));
    await upload(t, "sent(0.5)");
    seen.push(await asks(t));
    await upload(t, "sent(1)");
    seen.push(await asks(t));
    await upload(t, "answer()");
    return [...seen, await asks(t)];
  } },
  "leaving after an end halfway": { html: ALONE, async run(t) {
    await ready(t);
    const seen = [];
    for (const end of ["fail()", "cancel", "answer({ ok: false, error: { code: 'validation', message: 'no' } }, 422)"]) {
      await t.ev(`pick(${JSON.stringify(PDF)})`);
      await t.ev(change);
      await t.until(`uploads.length === ${seen.length + 1}`);
      await upload(t, "sent(0.5)");
      const before = await asks(t);
      await (end === "cancel" ? t.click("stop") : upload(t, end));
      seen.push([before, await asks(t)]);
    }
    return seen;
  } },
  "a second click": { html: form(), async run(t) {
    await send(t, PDF);
    await t.click("go");
    await upload(t, "answer()");
    return count(t);
  } },
  "another file meanwhile": { html: form(), async run(t) {
    await send(t, PDF);
    await t.ev("pick(['b.pdf', 10])");
    await t.click("go");
    await upload(t, "answer()");
    await t.until("uploads.length === 2");
    return [await picked(t), await t.ev("uploads[1].body.slice(4).text().then((text) => text.includes('b.pdf'))")];
  } },
  // The same file cannot be chosen again in a field that still has it: no change event.
  "ends of a field that sends on change": { html: ALONE, async run(t) {
    await ready(t);
    const left = [];
    for (const end of ["fail()", "cancel", `answer(${JSON.stringify({ ok: false, error: { code: "validation", message: "no" } })}, 422)`]) {
      await t.ev(`pick(${JSON.stringify(PDF)})`);
      await t.ev(change);
      await t.until(`uploads.length === ${left.length + 1}`);
      await upload(t, "sent(0.5)");
      await (end === "cancel" ? t.click("stop") : upload(t, end));
      left.push(await picked(t));
    }
    return left;
  } },
  "a field that is emptied meanwhile": { html: ALONE, async run(t) {
    await ready(t, PDF);
    await t.ev(change);
    await t.until("uploads.length === 1");
    await upload(t, "sent(0.5)");
    await t.ev(`document.getElementById("files").value = "", ${change}`);
    await t.until("calls.length === 1");
    return t.ev(`[uploads[0].aborted, bar.hidden, document.getElementById("stop").hidden, calls.length]`);
  } },
  "a field that sends on change": { html: ALONE, async run(t) {
    await ready(t, PDF);
    await t.ev(change);
    await t.until("uploads.length === 1");
    await t.ev("pick(['b.pdf', 10])");
    await t.ev(change);
    await t.until("uploads.length === 2");
    await upload(t, "sent(0.5)");
    const seen = [await t.ev("[uploads[0].aborted, bar.hidden]")];
    await upload(t, "answer()");
    return [...seen, await picked(t), await t.ev("bar.hidden")];
  } },
  "an action that takes none": { html: form().replace(/ data-channel-uploads='[^']*'/, ""), async run(t) {
    await send(t, PDF);
    return t.ev("[uploads.length, calls[0].form.files]");
  } },
};
