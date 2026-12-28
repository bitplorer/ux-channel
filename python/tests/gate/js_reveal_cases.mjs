// Cases for test_reveal.py. `t` is from js_browser.mjs.
const field = (more = "") => `<form id="f"><input id="pw" type="password" name="password" data-ux-keep-value="1">
  <input id="mail" name="email" value="a"><button id="show" type="button" data-channel-reveal="pw" aria-pressed="false" ${more}>Show</button></form>`;
const region = (inner) => `<div data-channel-id="r" id="r">${inner}</div>`;
const state = (t) => t.ev("[pw.type, pw.value, show.getAttribute('aria-pressed')]");
async function typed(t) { await t.ev("pw.value = 'typed'"); await t.click("show"); }

export const cases = {
  "show and hide": { html: region(field()), async run(t) {
    await typed(t);
    const on = await state(t);
    await t.click("show");
    return [on, await state(t), await t.sent()];
  } },
  "no spelling service": { html: region(field()), async run(t) { await typed(t); return t.ev("pw.spellcheck"); } },
  "never a request": { html: region(field(`data-channel-action="x"`)), async run(t) { await typed(t); return [(await state(t))[0], await t.sent()]; } },
  "a paint hides it": { html: region(field()), async run(t) {
    await typed(t);
    await t.push({ op: "morph", target: "#r", html: region(field()) });
    const hidden = await state(t);
    await t.click("show");
    return [hidden, await state(t)];
  } },
  "hidden when the form goes": { html: region(field()), async run(t) {
    await typed(t);
    await t.ev("window.addEventListener('submit', (ev) => { ev.preventDefault(); window.went = pw.type; }); f.requestSubmit()");
    return [await t.ev("went"), await state(t)];
  } },
  "hidden when the button sends": { html: region(field().replace("</form>", `<button id="go" type="submit" data-channel-action="login">Go</button></form>`)), async run(t) {
    await typed(t);
    await t.click("go");
    return [await state(t), (await t.sent()).length];
  } },
  "hidden when its dialog closes": { html: region(`<dialog open id="d" data-channel-modal="x"><button id="x" data-channel-action="close">x</button>${field()}</dialog>`), async run(t) {
    await typed(t);
    const on = await state(t);
    await t.key("Escape");
    await t.answer([], { ok: false, error: { code: "forbidden", message: "no" } });
    return [on, await t.open(), await state(t)];
  } },
  "hidden when its panel closes": { html: region(`<button id="o" data-channel-action="toggle" aria-controls="p" aria-expanded="true">o</button><div id="p" data-channel-popover="o">${field()}</div>`), async run(t) {
    await typed(t);
    await t.key("Escape");
    await t.answer([], { ok: false, error: { code: "forbidden", message: "no" } });
    return [await t.ev("p.getClientRects().length"), await state(t)];
  } },
  "only a password": { html: region(field().replace('reveal="pw"', 'reveal="mail"')), async run(t) {
    await t.click("show");
    return t.ev("[mail.type, show.getAttribute('aria-pressed')]");
  } },
  "only in its component": { html: region(field().replace(/<button.*button>/, "")) + `<div data-channel-id="s"><button id="show" data-channel-reveal="pw">Show</button></div>`,
    async run(t) { await typed(t); return t.ev("pw.type"); } },
};