// Case for test_python_selectors.py, which gives the page and the selectors. `t` is from js_browser.mjs.
const { html, asked } = JSON.parse(process.env.SELECTOR_CASES);

export const cases = {
  "wrong": { html, async run(t) {
    return t.ev(`${JSON.stringify(asked)}.filter(([, attr, id, selector]) => {
      try { const found = [...document.querySelectorAll(selector)]; return found.length !== 1 || found[0].getAttribute(attr) !== id; } catch { return true; }
    }).map(([name, , id]) => name + ": " + id)`);
  } },
};
