// Cases for test_signal_path.py. `t` is from js_browser.mjs.
import fs from "node:fs";

const PATHS = ["a.__proto__.added", "a.constructor.prototype.added", "a.constructor.added", "constructor", "prototype.x"];
const seen = (t) => t.ev("[['added' in {}, 'added' in Object], uxChannel.signals]");

export const cases = {
  "from the server": { html: "", async run(t) {
    await t.push({ op: "signal.set", path: "a.b", value: 1 });
    for (const path of PATHS) await t.push({ op: "signal.set", path, value: "yes", persist: true });
    return seen(t);
  } },
  stored: { html: "", script: false, async run(t) {
    await t.ev(`localStorage.clear(); localStorage.setItem("channel:sig:a.b", "1");
      ${JSON.stringify(PATHS)}.forEach((p) => localStorage.setItem("channel:sig:" + p, '"yes"')); 0`);
    await t.ev(fs.readFileSync(process.argv[3], "utf8") + ";0");
    const out = await seen(t);
    await t.ev("localStorage.clear()");
    return out;
  } },
};
