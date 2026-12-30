// Cases for test_copy.py. `t` is from js_browser.mjs. The clipboard is a stand-in.
const stub = (clipboard) => `<script>window.copied = []; Object.defineProperty(navigator, "clipboard", { value: ${clipboard} });</script>`;
const works = stub("{ writeText: async (text) => { copied.push(text); } }");
const refuses = stub(`{ writeText: async () => { throw new DOMException("no", "NotAllowedError"); } }`);
const button = (more = "", inner = "Copy") => `<button type="button" id="go" data-channel-copy="a &quot;link&quot;\n&lt;b&gt;" ${more}>${inner}</button>`;
async function enter(t) { await t.input("Key", { type: "keyDown", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, text: "\r" }); await t.painted(); }
const after = (html, act = (t) => t.click("go")) => ({ html, async run(t) {
  await act(t);
  return t.ev(`[copied, [...document.querySelectorAll("#ux-channel-toasts > div")].map((el) => el.getAttribute("role") + ": " + el.textContent), calls.length]`);
} });

export const cases = {
  "a click": after(works + button()),
  "a click on the icon in it": after(works + button("", `<b id="icon">c</b>`), (t) => t.click("icon")),
  "a key": after(works + button(), async (t) => { await t.ev("go.focus()"); await enter(t); }),
  "no request": after(works + button(`data-channel-action="x"`)),
  "Enter in a field sends the form": { html: works + `<form data-channel-action="save"><input id="field">${button().replace('type="button" ', "")}</form>`, async run(t) {
    await t.ev("field.focus()"); await enter(t);
    return [await t.ev("copied"), await t.sent()];
  } },
  "without a text": after(works + button().replace(/data-channel-copy="[^"]*"/, `data-channel-copy=""`)),
  "what the app hears": { html: refuses + button(), async run(t) {
    await t.ev(`window.heard = null; uxChannel.on("channel:error", (d) => { heard = [d.kind, d.error.code, d.error.message.slice(0, 11)]; }); 1`);
    await t.click("go");
    return t.ev("heard");
  } },
  "a script clicks": after(works + button(), (t) => t.ev("go.click()")),
  "disabled": after(works + button(`aria-disabled="true"`)),
  "only a button": after(works + `<div id="go" data-channel-copy="x">text</div>`),
  "refused": after(refuses + button()),
  "no clipboard": after(stub("undefined") + button()),
  "other HTML has the same names": after(works + `<p id="go2">evil</p><form name="clipboard"><input name="writeText"></form><img name="navigator"><button type="button" data-channel-copy="evil">Copy</button>` + button()),
  "a push does not copy": after(works + button(), (t) => t.push({ op: "set_attr", target: "#go", attrs: { "data-channel-copy": "x" } }, { op: "focus", target: "#go" })),
};
