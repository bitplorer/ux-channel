/* uxchannel 0.1.2 — ux-bridge */
/**
 * ux-bridge — island mount registry for ux-channel.
 * Load once. A second include is a no-op (keeps adapters + instances).
 * Load adapters (builtins.js / widgets.js) *after* this file, at any time: register
 * mounts the hosts that wait for them.
 *
 * Public surface: register / apply / scan / instances / version.
 * keep / html are for ux-channel.js: a mounted host survives a paint around it.
 * Scan passes the host element as op._el so mount does not re-query.
 *
 * Mount: one at a time per id. It ends when adapter.mount and, if the handle has
 * one, handle.ready resolve; until then scan skips the id and its other ops wait.
 * Nothing else on the page waits: ux-channel.js goes on after a mount op.
 * Update: adapter.update(handle, props) → handle.update(props) → remount.
 *         Before the mount it changes the props that the mount starts with.
 * Call:   adapter.call(handle, method, args) → handle[method](...args).
 *         Nothing happens before the adapter is there: a call is not kept.
 * Adapters put methods on the handle; they should not re-wrap these verbs.
 * Event:  mount(el, props, emit) -> emit("change", { order: [...] }) runs the action of the
 * signed control next to the host (ch.bridge.event_attrs). What an update or a call of the
 * server changes is not an event.
 *
 * Paint: an adapter with ``fills: true`` fills its host itself. Such a host, if it comes
 * back with the same id, package and tag, stays the same element with all that is in it.
 * The server's attributes arrive, and changed props go to update once.
 * Every other widget that a paint touches is ended before it and mounted anew after it:
 * its inside is the server's. So is one with changed props and no update.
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
  var hosts = Object.create(null); // id -> its mount, also while it loads
  var waiting = Object.create(null); // id -> its mount op, until the adapter is there

  function register(name, adapter) {
    if (!name || !adapter || typeof adapter.mount !== "function") {
      throw new Error("uxBridge.register(name, { mount, fills?, update?, call?, destroy? })");
    }
    adapters[name] = adapter;
    // Its script may come long after the page was scanned: mount the hosts that wait for it.
    // After the script, so that the last register of a name counts.
    Promise.resolve().then(function () {
      Object.keys(waiting).forEach(function (id) {
        var op = waits(id);
        if (op && op.package === name) apply(Object.assign({}, op, { props: waitingProps(op, hostFor(op)) }));
      });
      scan(document, name);
    });
  }

  function hostFor(op) {
    if (op && op._el) return op._el;
    if (op && op.target) {
      try { // "#id" takes the id as it is, as in ux-channel.js
        return (/^#\S+$/.test(op.target) && document.getElementById(op.target.slice(1))) || document.querySelector(op.target);
      } catch (e) {
        return null;
      }
    }
    if (!op || !op.id) return null;
    return document.querySelector('[data-channel-bridge-id="' + String(op.id).replace(/["\\]/g, "\\$&") + '"]');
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
        var later = !op._el && hostFor(op);
        if (later) {
          waiting[id] = Object.assign({}, op, { named: later.getAttribute("data-channel-bridge-package") });
          keepProps(waiting[id], later, op.props || {});
        }
        return Promise.resolve();
      }
      // A scan mounts what the page names. An op that asked for another package still waits.
      if (!op._el || (waiting[id] && waiting[id].package === op.package)) delete waiting[id];
      var el = hostFor(op);
      if (!el) {
        console.warn("[ux-bridge] host not found for", id);
        return Promise.resolve();
      }
      var attached = el.isConnected;
      var before = hosts[id];
      var props = op.props || {};
      var mount = (hosts[id] = {
        id: id,
        package: op.package,
        el: el,
        adapter: adapter,
        props: props,
        // The host as the server painted it, to tell its attributes from the library's.
        painted: before && before.el === el ? before.painted : el.cloneNode(false),
        asking: {}, // event -> its last one, until the answer is applied
        quiet: 0, // updates and calls that run
      });
      var gone = function () {
        return mount.stale || (attached && !el.isConnected);
      };
      var mounting = Promise.resolve()
        .then(function () {
          var old = instances[id];
          delete instances[id];
          return old && old.dispose();
        })
        .then(function () {
          if (!gone()) return adapter.mount(el, ownCopy(props), emitter(mount));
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
              if (gone()) return dispose();
              mount.handle = handle;
              mount.dispose = dispose;
              instances[id] = mount;
            },
            function (error) {
              dispose();
              throw error;
            }
          );
        });
      var settled = function () {
        delete loading[id];
        if (instances[id] !== mount) delete hosts[id];
        // A new host with this id may be waiting.
        if (gone()) scan();
      };
      loading[id] = mounting.then(settled, settled);
      // A new promise, so a failure that no caller handles is still reported.
      return mounting.then(function () {});
    }
    if (op.op === "bridge.update") {
      var inst = instances[id];
      var asked = !op._el && waits(id); // with _el it is for the mounted widget
      if (asked || !inst) {
        var host = hostFor(asked || op);
        if (!host || !(asked || host.hasAttribute("data-channel-bridge-package"))) {
          console.warn("[ux-bridge] update missing instance", id);
          return Promise.resolve();
        }
        // Not mounted yet: its mount starts with these props.
        var now = asked ? waitingProps(asked, host) : readProps(host);
        keepProps(asked, host, op.replace ? op.props || {} : Object.assign({}, now, op.props));
        return Promise.resolve();
      }
      inst.props = op.replace ? op.props || {} : Object.assign({}, inst.props, op.props);
      writeProps(inst.el, inst.props);
      writeProps(inst.painted, inst.props);
      // The visitor is ahead of these props: after the answer to the last event.
      if (asks(inst)) {
        // Only that answer knows what the visitor did, no push and no earlier answer.
        inst.late = inst.late || Object.values(inst.asking).some(function (asked) { return asked.applying; });
        return Promise.resolve();
      }
      if (inst.adapter.update) {
        return quietly(inst, function () { return inst.adapter.update(inst.handle, ownCopy(op.props), op.replace); });
      }
      var handle = inst.handle;
      if (handle && typeof handle.update === "function") {
        return quietly(inst, function () { return handle.update(ownCopy(op.props), op.replace); });
      }
      apply({
        op: "bridge.mount",
        id: id,
        package: inst.package,
        props: inst.props,
        _el: inst.el,
      });
      return Promise.resolve(); // as above: the caller does not wait for a library
    }
    if (op.op === "bridge.call") {
      var inst2 = instances[id];
      if (!inst2) return Promise.resolve();
      if (inst2.adapter.call) {
        return quietly(inst2, function () { return inst2.adapter.call(inst2.handle, op.method, op.args || []); });
      }
      var h = inst2.handle;
      if (h && typeof h[op.method] === "function") {
        return quietly(inst2, function () { return h[op.method].apply(h, op.args || []); });
      }
      console.warn("[ux-bridge] method not found", op.method);
      return Promise.resolve();
    }
    if (op.op === "bridge.destroy") {
      delete waiting[id];
      var inst3 = instances[id];
      if (!inst3) return Promise.resolve();
      // Now, not later: a second call for this id must not end it again.
      delete instances[id];
      delete hosts[id];
      var ended = new Promise(function (resolve) { resolve(inst3.dispose()); });
      var free = function () { delete loading[id]; };
      // The next mount of this id waits for it.
      loading[id] = ended.then(free, free);
      return ended;
    }
    return Promise.resolve();
  }

  function asks(m) {
    return Object.keys(m.asking).length > 0;
  }

  // Many libraries report as an event what code changed: that must not go to the server.
  function quietly(m, run) {
    m.quiet++;
    var done = new Promise(function (resolve) { resolve(run()); });
    var end = function () { m.quiet--; };
    done.then(end, end);
    return done;
  }

  function emitter(m) {
    return function emit(event, values) {
      var channel = global.uxChannel;
      // Not before the mount has settled, and nothing after its end.
      if (instances[m.id] !== m || m.quiet || !channel || !channel.sendEvent) return;
      var asked = { values: ownCopy(values || {}), over: over, applying: false };
      if (channel.sendEvent(m.id, event, asked)) m.asking[event] = asked;
      // The last answer is applied. If it refused or painted, the server's props are right.
      function over(refused) {
        delete m.asking[event];
        m.late = m.late || refused;
        if (instances[m.id] !== m || !m.late || asks(m)) return;
        m.late = false;
        settle({ op: "bridge.update", id: m.id, props: m.props, replace: true, _el: m.el });
      }
    };
  }

  // For the library: Chart.js writes into its props, and then they no longer equal the server's.
  function ownCopy(value) {
    if (Array.isArray(value)) return value.map(ownCopy);
    if (Object.prototype.toString.call(value) !== "[object Object]") return value;
    if (Object.getPrototypeOf(value) !== Object.prototype) return value; // an object of the page
    return Object.fromEntries(Object.entries(value).map(function (e) { return [e[0], ownCopy(e[1])]; }));
  }

  function writeProps(el, props) {
    el.setAttribute("data-channel-bridge-props", JSON.stringify(props));
  }

  // The mount op that waits for this id. It ends when its host is gone, or when a paint names
  // a package that the host did not name at the time of the op: then the page is newer.
  function waits(id) {
    var op = waiting[id];
    var el = op && hostFor(op);
    var pkg = el && el.getAttribute("data-channel-bridge-package");
    if (!el || (pkg && pkg !== op.package && pkg !== op.named)) delete waiting[id];
    return waiting[id];
  }

  // The props of a mount op that waits. On its host a later paint can replace them, but a host
  // that names another package has the props of that one.
  function namesOther(op, el) {
    var pkg = el.getAttribute("data-channel-bridge-package");
    return pkg && pkg !== op.package;
  }

  function waitingProps(op, el) {
    return namesOther(op, el) ? op.props : readProps(el, op.props);
  }

  function keepProps(op, el, props) {
    if (op) op.props = props;
    if (!op || !namesOther(op, el)) writeProps(el, props);
  }

  // other: for a host without the attribute, whose props came with an op
  function readProps(el, other) {
    if (!el.hasAttribute("data-channel-bridge-props")) return other || {};
    try {
      return JSON.parse(el.getAttribute("data-channel-bridge-props")) || {};
    } catch (e) {
      return {};
    }
  }

  // The order of the keys does not matter.
  function sameProps(a, b) {
    var text = function (value) {
      return JSON.stringify(value, function (key, v) {
        if (!v || typeof v !== "object" || Array.isArray(v)) return v;
        var sorted = Object.create(null);
        Object.keys(v).sort().forEach(function (k) { sorted[k] = v[k]; });
        return sorted;
      });
    };
    return text(a) === text(b);
  }

  // Only what changed between two paints, so what the library set stays.
  function takeAttributes(el, was, now) {
    var names = was.getAttributeNames().concat(now.getAttributeNames());
    names.forEach(function (name, i) {
      var value = now.getAttribute(name);
      if (names.indexOf(name) !== i || value === was.getAttribute(name)) return;
      if (name === "class") {
        was.classList.forEach(function (c) { if (!now.classList.contains(c)) el.classList.remove(c); });
        now.classList.forEach(function (c) { if (!was.classList.contains(c)) el.classList.add(c); });
      } else if (name === "style") {
        Array.from(was.style).forEach(function (p) { el.style.removeProperty(p); });
        el.style.cssText += now.style.cssText;
      } else copyAttribute(el, now, name);
    });
  }

  // As a node: the parser takes names, such as @click, that setAttribute refuses in some browsers.
  function copyAttribute(to, from, name) {
    var attr = from.getAttributeNode(name);
    try {
      if (attr) to.setAttributeNode(attr.cloneNode());
      else to.removeAttribute(name);
    } catch (e) {
      // One bad name must not keep the other hosts out of the page.
      console.error("[ux-bridge] attribute not set:", name, e);
    }
  }

  // moveBefore keeps focus and iframes; without it the element leaves the page for a moment.
  function place(parent, el, next) {
    try {
      parent.moveBefore(el, next);
    } catch (e) {
      parent.insertBefore(el, next);
    }
  }

  function allHosts() {
    return Array.from(document.querySelectorAll("[data-channel-bridge-id]"));
  }

  // The mounts in root (and root itself), without what another library built.
  function mountsIn(root) {
    var found = Object.keys(hosts)
      .map(function (id) { return hosts[id]; })
      .filter(function (m) { return m.el.isConnected && root.contains(m.el); });
    return found.filter(function (m) {
      return !found.some(function (other) { return other !== m && other.adapter.fills && other.el.contains(m.el); });
    });
  }

  function fills(m) {
    return m.adapter.fills;
  }

  // For a host that a paint does not keep; what the paint brought is mounted after it has ended.
  function end(m) {
    // One that still loads ends itself when it is ready.
    if (instances[m.id] !== m) m.stale = true;
    else {
      settle({ op: "bridge.destroy", id: m.id });
      loading[m.id].then(function () { scan(); });
    }
  }

  /**
   * Take the hosts that a library fills out of the way of a paint of root; back() ends it.
   * Until then an empty host as the server painted it stands for each, so the paint and
   * Idiomorph never touch a live one. ``root`` is what to paint, ``focused`` says that the
   * focus is in one of them.
   */
  function keep(root) {
    var found = mountsIn(root);
    var mounts = found.filter(fills);
    var others = found.filter(function (m) { return !fills(m); });
    if (!mounts.length) {
      others.forEach(end);
      return { root: root, focused: false, back: function () {} };
    }
    var active = document.activeElement;
    var focused = mounts.some(function (m) { return m.el.contains(active); });
    var text = document.getSelection();
    var range = focused && active.isContentEditable && text.anchorNode
      ? [text.anchorNode, text.anchorOffset, text.focusNode, text.focusOffset] : null;
    var scrolled = [];
    var aside = document.createElement("div");
    // After body: a selector finds the painted host first.
    document.documentElement.appendChild(aside);
    mounts.forEach(function (m) {
      [m.el].concat(Array.from(m.el.querySelectorAll("*"))).forEach(function (el) {
        if (el.scrollTop || el.scrollLeft) scrolled.push([el, el.scrollTop, el.scrollLeft]);
      });
      var standIn = m.painted.cloneNode(false);
      if (m.el === root) root = standIn;
      m.el.parentNode.insertBefore(standIn, m.el);
      // A form of its own: the radios of two widgets must not become one group.
      place(aside.appendChild(document.createElement("form")), m.el, null);
    });
    // Now: a destroy may empty its host, and a widget that stays was in it.
    others.forEach(end);
    // A host with the same id elsewhere in the page is not the one that this paint brings back.
    var elsewhere = allHosts().filter(function (el) { return !root.contains(el); });
    function back() {
      var changed = mounts.filter(function (m) {
        var now = allHosts().filter(function (el) {
          return el.getAttribute("data-channel-bridge-id") === m.id && elsewhere.indexOf(el) === -1;
        })[0];
        var pkg = now && now.getAttribute("data-channel-bridge-package");
        var props = now ? readProps(now, m.props) : m.props;
        var differs = !sameProps(props, m.props);
        var loads = instances[m.id] !== m;
        var updates = loads || m.adapter.update || (m.handle && typeof m.handle.update === "function");
        if (!now || now.localName !== m.el.localName || (pkg && pkg !== m.package) || (differs && !updates && !asks(m))) {
          m.el.remove();
          end(m);
          return false;
        }
        place(now.parentNode, m.el, now);
        now.remove();
        takeAttributes(m.el, m.painted, now);
        m.painted = now.cloneNode(false);
        m.props = props;
        return differs || asks(m);
      });
      aside.remove();
      scrolled.forEach(function (s) {
        if (s[0].scrollTop !== s[1]) s[0].scrollTop = s[1];
        if (s[0].scrollLeft !== s[2]) s[0].scrollLeft = s[2];
      });
      if (focused && active.isConnected) {
        // Only a browser without moveBefore has lost the focus; the caret of an editor goes in every one.
        if (document.activeElement !== active) active.focus({ preventScroll: true });
        if (range) text.setBaseAndExtent.apply(text, range);
      }
      changed.forEach(function (m) {
        settle({ op: "bridge.update", id: m.id, props: m.props, replace: true, _el: m.el });
      });
    }
    return { root: root, focused: focused, back: back };
  }

  // Nobody waits for it; a failure is reported as an error that no caller handles.
  function settle(op) {
    new Promise(function (resolve) { resolve(apply(op)); });
  }

  // The HTML of root as the server knows it, without what the libraries built: to paint it again later.
  function html(root) {
    var copy = root.cloneNode(true);
    var live = Array.from(root.querySelectorAll("*"));
    var copies = Array.from(copy.querySelectorAll("*"));
    mountsIn(root).filter(fills).forEach(function (m) {
      var painted = m.painted.cloneNode(false);
      if (m.el === root) copy = painted;
      else copies[live.indexOf(m.el)].replaceWith(painted);
    });
    return copy.outerHTML;
  }

  // An op set these attributes on a host: from now on they are the server's.
  function note(el, names) {
    var id = el.getAttribute("data-channel-bridge-id");
    if (!hosts[id] || hosts[id].el !== el) return;
    names.forEach(function (name) { copyAttribute(hosts[id].painted, el, name); });
  }

  // only: just the hosts of this package
  function scan(root, only) {
    Object.keys(waiting).forEach(waits);
    var nodes = (root || document).querySelectorAll(
      "[data-channel-bridge-id][data-channel-bridge-package]"
    );
    Array.prototype.forEach.call(nodes, function (el) {
      var id = el.getAttribute("data-channel-bridge-id");
      var pkg = el.getAttribute("data-channel-bridge-package");
      if (!id || !pkg || loading[id] || (only && pkg !== only)) return;
      // Skip a mounted id, unless its host was replaced by this one.
      if (instances[id] && instances[id].el.isConnected !== false) return;
      apply({
        op: "bridge.mount",
        id: id,
        package: pkg,
        props: readProps(el),
        _el: el,
      });
    });
  }

  global.uxBridge = {
    register: register,
    apply: apply,
    scan: scan,
    keep: keep,
    html: html,
    note: note,
    instances: instances,
    version: "0.1.2",
  };
})(typeof window !== "undefined" ? window : globalThis);
