// Cases for test_long_press.py. `t` is from js_browser.mjs.
// A long press opens a menu. Its button then closes it: "close" is sent only if a click counts.
const closed = `<div data-channel-id="r" id="r"><button id="b" data-channel-action="open" data-channel-on="longpress delay:50">b</button></div>`;
const opened = `<div data-channel-id="r" id="r"><button id="b" data-channel-action="close" aria-controls="m" aria-expanded="true">b</button>
  <div id="m" data-channel-popover="b"><button id="other" data-channel-action="other">other</button></div></div>`;

const middle = (t, id) => t.ev(`(() => { const b = document.getElementById("${id}").getBoundingClientRect(); return { x: b.x + b.width / 2, y: b.y + b.height / 2 }; })()`);
const touch = (t, type, ...touchPoints) => t.input("Touch", { type, touchPoints });
const mouse = (t, type, at, more) => t.input("Mouse", { type, ...at, button: "left", clickCount: 1, ...more });
const clicks = (t, n) => t.until(`window.clicks === ${n}`);
async function tap(t, id) {
  await touch(t, "touchStart", await middle(t, id));
  await touch(t, "touchEnd");
}

// The press goes on for longer than the 360 ms that the client once waited for its click.
const LONG = 500;
async function hold(t, press, ms = LONG) {
  await t.ev("window.clicks = 0; window.addEventListener('click', () => { window.clicks += 1; }, true)");
  const at = await middle(t, "b");
  await press(at);
  await t.answer([{ op: "morph", target: "#r", html: opened }]);
  await t.ev(`new Promise((r) => setTimeout(r, ${ms}))`);
  return at;
}
const finger = (t, ms) => hold(t, (at) => touch(t, "touchStart", at), ms);

async function released(t) {
  await finger(t);
  await touch(t, "touchEnd");
  await clicks(t, 1);
  const after = await t.sent();
  await tap(t, "b");
  await clicks(t, 2);
  return [after, await t.sent()];
}

async function withButton(t, more) {
  const at = await hold(t, (p) => mouse(t, "mousePressed", p, more));
  await mouse(t, "mouseReleased", at, more); // no click comes if the paint replaced the button
  await t.painted();
  const after = await t.sent();
  await mouse(t, "mousePressed", at, more);
  await mouse(t, "mouseReleased", at, more);
  await t.painted();
  return [after, await t.sent()];
}

export const cases = {
  "finger": { html: closed, run: released },
  "finger, a click without pointerId": { html: closed, async run(t) {
    await t.ev("window.addEventListener('click', (ev) => Object.defineProperty(ev, 'pointerId', { value: undefined }), true)");
    return released(t);
  } },
  "mouse": { html: closed, run: (t) => withButton(t, {}) },
  "pen": { html: closed, run: (t) => withButton(t, { pointerType: "pen" }) },
  "cancelled": { html: closed, async run(t) {
    await finger(t, 0);
    await touch(t, "touchCancel");
    await tap(t, "b");
    await clicks(t, 1);
    return t.sent();
  } },
  "moved away": { html: closed, async run(t) {
    const { x, y } = await finger(t, 0);
    await touch(t, "touchMove", { x: x + 200, y: y + 200 });
    await touch(t, "touchEnd");
    await tap(t, "b");
    await clicks(t, 1);
    return t.sent();
  } },
  "second finger": { html: closed, async run(t) {
    const first = { ...await finger(t), id: 0 };
    await touch(t, "touchStart", first, { ...await middle(t, "other"), id: 1 });
    await touch(t, "touchEnd");
    await t.painted();
    const after = await t.sent();
    await tap(t, "b");
    await t.until("calls.length === 2");
    return [after, await t.sent()];
  } },
  "another click while the finger is down": { html: closed, async run(t) {
    await finger(t);
    await t.click("other");
    await t.answer();
    await touch(t, "touchEnd");
    await clicks(t, 2);
    return t.sent();
  } },
  "a key right after": { html: closed, async run(t) {
    await finger(t, 0);
    await t.ev("b.focus()");
    await t.input("Key", { type: "keyDown", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, text: "\r" });
    await clicks(t, 1);
    return t.sent();
  } },
  "swipe": { html: `<div id="s" data-channel-on="swipe.horizontal" style="width:300px"><button id="b" data-channel-action="next" data-channel-on="click swipe.left">b</button></div>
    <button id="other" data-channel-action="other">other</button>`, async run(t) {
    await t.ev("window.clicks = 0; window.addEventListener('click', () => { window.clicks += 1; }, true)");
    const { x, y } = await middle(t, "s");
    await t.drag(x, y, x - 100, y);
    await clicks(t, 1);
    const after = await t.sent();
    await t.click("other");
    return [after, await t.sent()];
  } },
};