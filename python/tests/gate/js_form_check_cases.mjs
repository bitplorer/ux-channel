// Cases for test_form_check.py. `t` is from js_browser.mjs.
const act = `type="submit" id="go" data-channel-action="save"`;
const form = (button, attrs = "", inner = "") => `<p id="above">x</p><form id="f" ${attrs}><input id="who" name="who" required>${inner}
  <button ${button}>go</button></form>`;
const seen = async (t) => [(await t.sent()).length, await t.focus(), await t.ev("document.querySelectorAll('.ux-busy, [aria-busy]').length")];
const click = (html) => ({ html, async run(t) { await t.click("go"); return seen(t); } });
const enter = (html) => ({ html, async run(t) {
  await t.ev("document.getElementById('mail').focus()");
  await t.key("Enter");
  return seen(t);
} });
const mail = `<input id="mail" name="mail">`;
const type = (text) => `document.getElementById("who").value = "${text}"`;

export const cases = {
  "click": click(form(act)),
  "enter": enter(form(act, "", mail)),
  "click, action on the form": click(form(`id="go"`, `data-channel-action="save"`)),
  "enter, action on the form": enter(form(`id="go"`, `data-channel-action="save"`, mail)),
  "novalidate": click(form(act, "novalidate")),
  "formnovalidate": click(form(act + " formnovalidate")),
  "type=button": click(form(act.replace("submit", "button"))),
  "outside the form": click(form("") + `<button ${act}>go</button>`),
  "fields with the names of the check": click(form(act, "", `<input name="reportValidity"><input name="noValidate" value="1">`)),
  "filled after it": { html: form(act), async run(t) {
    await t.click("go");
    await t.ev(type("ada"));
    await t.click("go");
    return (await t.sent()).length;
  } },
  "after a refusal of the server": { html: form(act), async run(t) {
    await t.ev(type("ada"));
    await t.click("go");
    await t.answer([], { ok: false, error: { code: "validation", message: "No", fields: { who: ["Taken"] } } });
    const marked = await t.ev("document.querySelectorAll('[aria-invalid=true]').length");
    await t.ev(type("eve"));
    await t.click("go");
    return [marked, (await t.sent()).length];
  } },
  "emptied while a call runs": { html: form(act), async run(t) {
    await t.ev(type("ada"));
    await t.click("go");
    await t.ev(type(""));
    await t.click("go");
    await t.answer();
    return [(await t.sent()).length, await t.focus()];
  } },
  // In one step, so the second click is always in the time of a double click.
  "double click, the answer empties the form": { html: form(act), run: (t) => t.ev(`(async () => {
    let told = 0;
    document.addEventListener("invalid", () => told++, true);
    ${type("ada")};
    go.click();
    while (!calls.length) await new Promise((r) => setTimeout(r));
    calls[0].answer();
    while (document.querySelector("[aria-busy]")) await new Promise((r) => setTimeout(r));
    ${type("")};
    go.click();
    return [calls.length, told];
  })()`) },
};