// Cases for test_offline_sign.py. `t` is from js_browser.mjs.
export const cases = {
  "the network goes and comes": {
    html: `<style>#banner { visibility: hidden } [data-channel-offline] #banner { visibility: visible }</style><p id="banner">No connection</p>`,
    async run(t) {
      const shows = () => t.ev("getComputedStyle(banner).visibility");
      await t.ev(`window.told = []; uxChannel.on("channel:connection", (d) => told.push(d.online)); 1`);
      const seen = [await shows()];
      await t.network(false);
      await t.until("told.length === 1");
      seen.push(await shows());
      await t.network(true);
      await t.until("told.length === 2");
      return [...seen, await shows(), await t.ev("told"), await t.sent()];
    } },
};
