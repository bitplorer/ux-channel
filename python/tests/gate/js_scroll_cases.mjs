// Cases for test_scroll.py. `t` is from js_browser.mjs.
const wide = `<div style="width: 900px; height: 900px">x</div>`;
const box = (attr, inner = wide, css = "") => `<div ${attr} style="overflow: auto; width: 200px; height: 200px; ${css}">${inner}</div>`;
const region = (inner) => `<div data-channel-id="r" id="r">${inner}</div>`;
const page = (inner) => `<div style="width: 3000px; height: 3000px">${inner}</div>`;
const paint = (html, target = "#r") => ({ op: "morph", target, html });
// Where the first box stands, right after the paint.
const at = `(() => { const b = document.querySelector("[style*=overflow]"); return [b.scrollLeft, b.scrollTop]; })()`;
const scrolled = (before, after = before) => ({ html: page(region(before)), async run(t) {
  await t.ev(`document.querySelector("[style*=overflow]").scrollTo({ left: 115, top: 60, behavior: "instant" }); 0`);
  await t.push(paint(region(after)));
  return t.ev(at);
} });

export const cases = {
  "a box with an id": scrolled(box(`id="b"`)),
  "a box with an id, moved": scrolled(box(`id="b"`), "<p>first</p>" + box(`id="b"`)),
  "a box with an id, smooth": scrolled(box(`id="b"`, wide, "scroll-behavior: smooth")),
  "a box that got shorter": scrolled(box(`id="b"`), box(`id="b"`, `<div style="width: 900px">x</div>`)),
  "another box": scrolled(box(`id="b"`), box(`id="c"`)),
  "a box without an id": scrolled(box("")),
  "the target": { html: page(box(`id="r"`)), async run(t) {
    await t.ev(`r.scrollTo(115, 60)`);
    await t.push(paint(box("")));
    return t.ev(at);
  } },
  "the page": { html: page(region(`<button id="far" style="margin: 2000px">x</button>`)), async run(t) {
    await t.ev(`far.focus(); scrollTo(300, 200)`);
    await t.push(paint(region(`<button id="far" style="margin: 2000px">y</button>`)));
    return t.ev("[scrollX, scrollY]");
  } },
};