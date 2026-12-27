/* uxchannel 0.1.2 — ux-bridge */
/**
 * ux-bridge — island mount registry for ux-channel.
 * Load once. A second include is a no-op (keeps adapters + instances).
 * Load adapters (builtins.js / widgets.js) *after* this file.
 *
 * Public surface: register / apply / scan / instances / version.
 * Scan passes the host element as op._el so mount does not re-query.
 *
 * Mount: one at a time per id. It ends when adapter.mount and, if the handle has
 * one, handle.ready resolve; until then scan skips the id and its other ops wait.
 * Nothing else on the page waits: ux-channel.js goes on after a mount op.
 * Update: adapter.update(handle, props) → handle.update(props) → remount.
 * Call:   adapter.call(handle, method, args) → handle[method](...args).
 * Adapters put methods on the handle; they should not re-wrap these verbs.
 */
(function (global) {
  "use strict";

  if (global.uxBridge && global.uxBridge.register) {
    try {
      console.warn("[ux-bridge] already loaded — skipping re-init (adapters preserved)");
    } catch (e0) {}
    return;
  }

  var adapters = Object.create(null);
  var instances = Object.create(null);
  var loading = Object.create(null); // id -> promise, until that mount has settled

  function register(name, adapter) {
    if (!name || !adapter || typeof adapter.mount !== "function") {
      throw new Error("uxBridge.register(name, { mount, update?, call?, destroy? })");
    }
    adapters[name] = adapter;
  }

  function hostFor(op) {
    if (op && op._el) return op._el;
    if (op && op.target) {
      try {
        return document.querySelector(op.target);
      } catch (e) {
        return null;
      }
    }
    if (!op || !op.id) return null;
    return document.querySelector('[data-channel-bridge-id="' + op.id + '"]');
  }

  function apply(op) {
    if (!op || !op.op) return Promise.resolve();
    var id = op.id;
    if (loading[id]) {
      var queued = loading[id].then(function () {
        return apply(op);
      });
      // A click must not stay busy until a slow library has loaded.
      return op.op === "bridge.mount" ? queued : Promise.resolve();
    }
    if (op.op === "bridge.mount") {
      var adapter = adapters[op.package];
      if (!adapter) {
        console.warn("[ux-bridge] no adapter for package:", op.package);
        return Promise.resolve();
      }
      var el = hostFor(op);
      if (!el) {
        console.warn("[ux-bridge] host not found for", id);
        return Promise.resolve();
      }
      var attached = el.isConnected;
      var mounting = Promise.resolve()
        .then(function () {
          var old = instances[id];
          delete instances[id];
          return old && old.dispose();
        })
        .then(function () {
          return adapter.mount(el, op.props || {});
        })
        .then(function (handle) {
          var dispose =
            typeof handle === "function"
              ? handle
              : handle && handle.destroy
                ? function () {
                    return handle.destroy();
                  }
                : function () {};
          return Promise.resolve(handle && handle.ready).then(
            function () {
              if (attached && !el.isConnected) return dispose();
              instances[id] = {
                package: op.package,
                handle: handle,
                el: el,
                dispose: dispose,
                adapter: adapter,
              };
            },
            function (error) {
              dispose();
              throw error;
            }
          );
        });
      var settled = function () {
        delete loading[id];
        // The host went away meanwhile; a new one with this id may be waiting.
        if (attached && !el.isConnected) setTimeout(scan, 0);
      };
      loading[id] = mounting.then(settled, settled);
      // A new promise, so a failure that no caller handles is still reported.
      return mounting.then(function () {});
    }
    if (op.op === "bridge.update") {
      var inst = instances[id];
      if (!inst) {
        console.warn("[ux-bridge] update missing instance", id);
        return Promise.resolve();
      }
      if (inst.adapter.update) {
        return Promise.resolve(inst.adapter.update(inst.handle, op.props, op.replace));
      }
      var handle = inst.handle;
      if (handle && typeof handle.update === "function") {
        return Promise.resolve(handle.update(op.props, op.replace));
      }
      apply({
        op: "bridge.mount",
        id: id,
        package: inst.package,
        props: op.props,
        target: op.target,
      });
      return Promise.resolve(); // as above: the caller does not wait for a library
    }
    if (op.op === "bridge.call") {
      var inst2 = instances[id];
      if (!inst2) return Promise.resolve();
      if (inst2.adapter.call) {
        return Promise.resolve(
          inst2.adapter.call(inst2.handle, op.method, op.args || [])
        );
      }
      var h = inst2.handle;
      if (h && typeof h[op.method] === "function") {
        return Promise.resolve(h[op.method].apply(h, op.args || []));
      }
      console.warn("[ux-bridge] method not found", op.method);
      return Promise.resolve();
    }
    if (op.op === "bridge.destroy") {
      var inst3 = instances[id];
      if (!inst3) return Promise.resolve();
      return Promise.resolve()
        .then(function () {
          return inst3.dispose && inst3.dispose();
        })
        .then(function () {
          delete instances[id];
        });
    }
    return Promise.resolve();
  }

  function scan(root) {
    var nodes = (root || document).querySelectorAll(
      "[data-channel-bridge-id][data-channel-bridge-package]"
    );
    Array.prototype.forEach.call(nodes, function (el) {
      var id = el.getAttribute("data-channel-bridge-id");
      var pkg = el.getAttribute("data-channel-bridge-package");
      if (!id || !pkg || loading[id]) return;
      // Skip a mounted id, unless its host was replaced by this one.
      if (instances[id] && instances[id].el.isConnected !== false) return;
      var props = {};
      var raw = el.getAttribute("data-channel-bridge-props");
      if (raw) {
        try {
          props = JSON.parse(raw);
        } catch (e) {}
      }
      apply({
        op: "bridge.mount",
        id: id,
        package: pkg,
        props: props,
        _el: el,
      });
    });
  }

  global.uxBridge = {
    register: register,
    apply: apply,
    scan: scan,
    instances: instances,
    version: "0.1.2",
  };
})(typeof window !== "undefined" ? window : globalThis);
