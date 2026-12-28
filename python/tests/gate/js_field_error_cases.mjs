// Cases for test_field_errors.py. `t` is from js_browser.mjs.
const form = (id, inner = "", email = "") => `<form id="${id}" data-channel-id="${id}">${inner}
  <input id="${id}-email" name="email" value="${email}"><input id="${id}-pw" type="password" name="password" data-ux-keep-value="1">
  <button id="${id}-go" type="submit" data-channel-action="${id}.go">go</button></form>`;
const page = form("news") + form("login");
const alert = `<p role="alert">Check the form</p>`;
const refused = { ok: false, error: { code: "validation", message: "Check the form", fields: { email: ["Bad"] } } };
const invalid = (t) => t.ev("[...document.querySelectorAll('[aria-invalid=true]')].map((n) => n.id)");
const toasts = (t) => t.ev("[...document.querySelectorAll('#ux-channel-toasts > *')].map((n) => n.textContent)");
const paint = (inner) => ({ op: "morph", target: "#login", html: form("login", inner, "typed") });
const seen = async (t) => [await invalid(t), await toasts(t)];

export const cases = {
  "the form that sent it": { html: page, async run(t) {
    await t.click("login-go");
    await t.answer([], refused);
    return seen(t);
  } },
  "painted with its error": { html: page, async run(t) {
    await t.ev("document.getElementById('login-email').value = 'typed'; document.getElementById('login-pw').value = 'pw'; document.getElementById('login-pw').focus()");
    await t.ev("document.getElementById('login').requestSubmit()");
    await t.answer([paint(alert)], refused);
    return [await toasts(t), await t.focus(), await t.ev("[document.getElementById('login-email').value, document.getElementById('login-pw').value]")];
  } },
  "painted without its error": { html: page, async run(t) {
    await t.click("login-go");
    await t.answer([paint("")], refused);
    return toasts(t);
  } },
  "the form is gone": { html: page, async run(t) {
    await t.click("login-go");
    await t.ev("document.getElementById('login').remove()");
    await t.answer([], refused);
    return seen(t);
  } },
  "no form": { html: page + `<button id="alone" data-channel-action="x">x</button>`, async run(t) {
    await t.click("alone");
    await t.answer([], refused);
    return seen(t);
  } },
  "a push": { html: page, async run(t) {
    await t.ev(`uxChannel.applyResult(${JSON.stringify({ v: "1", ops: [], ...refused })}).then(() => 1)`);
    return seen(t);
  } },
};