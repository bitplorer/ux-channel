/**
 * uxchannel client runtime v0.1.2
 * Intent → POST/SSE → apply Result.ops
 *
 * Closed core. Ops are minted in Python (or a driver). This file only applies
 * the payload. New behaviour uses a door — do not add applyOp cases.
 *   uxChannel.on(event, fn)           "channel:beforeApply", "channel:afterApply", "channel:error", …
 *   uxChannel.registerOp(name, fn)    apply adapter for a non-core op name
 *   uxChannel.configure({…})          intended side effects, visible
 *   uxBridge.register(pkg, impl)      islands / fx (separate file)
 * Unknown op → registerOp handler or channel:unknownOp + no-op.
 * Client bag is uxChannel.signals — written only by signal.set.
 *
 * - focus/scroll restore, concurrency, version check
 * - bridge orphan reaper, optimistic hooks, SSE apply
 * - EventSource push: data-channel-push-topic / subscribePush
 */
(function (global) {
  "use strict";

  // Idempotent: a second <script src=ux-channel.js> must not double-bind clicks.
  if (global.__UX_CHANNEL_RUNTIME_LOADED__ === true) { // an element with this id is not true
    try {
      console.warn("[ux-channel] runtime already loaded — skipping re-init");
    } catch (e0) {}
    return;
  }
  global.__UX_CHANNEL_RUNTIME_LOADED__ = true;

  // The page's settings are on the real body: the getter of the class, which no element can stand in for.
  function pageBody(page) {
    return nativeRead(Document, "body", page || document);
  }

  // Not by tagName: that can be a field of the form.
  function isForm(el) {
    return el instanceof HTMLFormElement;
  }

  var ENDPOINT_ATTR = "data-channel-endpoint";
  var DEFAULT_ENDPOINT = "/ux-channel/action";
  var VERSION = "0.1.2";
  var active = 0;
  var maxConcurrent = 3;
  var queue = [];
  var signals = Object.create(null);
  var opHandlers = Object.create(null);
  var CORE_OPS = {
    morph: 1, swap: 1, remove: 1, set_text: 1, set_attr: 1, clear_errors: 1,
    toast: 1, navigate: 1, reload: 1, refresh: 1, push_url: 1, focus: 1, scroll: 1,
    dispatch: 1, "signal.set": 1, noop: 1,
    "bridge.mount": 1, "bridge.update": 1, "bridge.call": 1, "bridge.destroy": 1,
    seq: 1, "timer.set": 1, "timer.clear": 1, invoke: 1
  };
  var optimisticStack = [];
  var effectTimers = Object.create(null);
  var effectTimerGen = 1;

  // ── Client error plane ─────────────────────────────────────────────
  // Body attrs / uxChannel.configure({ ... }):
  //   data-channel-auto-toast="0"
  //   data-channel-toast-refresh-errors
  //   data-channel-field-errors="0"
  //   data-channel-error-log="32"
  var errorLog = [];
  var errorConfig = {
    autoToast: true,
    toastRefreshErrors: false,
    fieldErrors: true,
    logSize: 40,
    dedupeMs: 2500,
  };
  var recentToasts = Object.create(null);
  var SIG_PREFIX = "channel:sig:";

  function hydrateSignalsFromStorage() {
    try {
      if (typeof localStorage === "undefined") return;
      for (var i = 0; i < localStorage.length; i++) {
        var k = localStorage.key(i);
        if (!k || k.indexOf(SIG_PREFIX) !== 0) continue;
        var path = k.slice(SIG_PREFIX.length);
        try {
          var raw = localStorage.getItem(k);
          if (raw == null) continue;
          setByPath(signals, path, JSON.parse(raw));
        } catch (e1) {}
      }
    } catch (e0) {}
  }

  function emitChannel(name, detail) {
    try { document.dispatchEvent(new CustomEvent(name, { detail: detail })); }
    catch (e) {}
  }

  function readErrorConfigFromDom() {
    var b = pageBody();
    if (!b) return;
    if (b.getAttribute("data-channel-auto-toast") === "0") errorConfig.autoToast = false;
    if (b.hasAttribute("data-channel-toast-refresh-errors")) errorConfig.toastRefreshErrors = true;
    if (b.getAttribute("data-channel-field-errors") === "0") errorConfig.fieldErrors = false;
    var n = parseInt(b.getAttribute("data-channel-error-log") || "", 10);
    if (isFinite(n) && n > 0) errorConfig.logSize = n;
  }

  function configureErrors(opts) {
    if (!opts) return Object.assign({}, errorConfig);
    if (typeof opts.autoToast === "boolean") errorConfig.autoToast = opts.autoToast;
    if (typeof opts.toastRefreshErrors === "boolean") errorConfig.toastRefreshErrors = opts.toastRefreshErrors;
    if (typeof opts.fieldErrors === "boolean") errorConfig.fieldErrors = opts.fieldErrors;
    if (typeof opts.logSize === "number" && opts.logSize > 0) errorConfig.logSize = opts.logSize;
    if (typeof opts.dedupeMs === "number" && opts.dedupeMs >= 0) errorConfig.dedupeMs = opts.dedupeMs;
    return Object.assign({}, errorConfig);
  }

  function pushErrorLog(entry) {
    entry.ts = entry.ts || Date.now();
    errorLog.push(entry);
    while (errorLog.length > errorConfig.logSize) errorLog.shift();
    return entry;
  }

  function lastErrors(n) {
    return errorLog.slice(-(n || 10));
  }

  function clearErrorLog() { errorLog = []; }

  function safeToast(message, level, durationMs) {
    message = String(message || "");
    if (!message) return;
    if (level === "error" && !errorConfig.autoToast) return;
    var now = Date.now();
    if (recentToasts[message] && now - recentToasts[message] < errorConfig.dedupeMs) return;
    recentToasts[message] = now;
    Object.keys(recentToasts).forEach(function (k) {
      if (now - recentToasts[k] > errorConfig.dedupeMs * 4) delete recentToasts[k];
    });
    toast(message, level || "info", durationMs);
  }

  /** Central error bus: log + channel:error + optional toast. */
  function reportError(kind, payload) {
    payload = payload || {};
    var errObj = payload.error || null;
    var entry = {
      kind: kind || "unknown",
      message: payload.message || (errObj && (errObj.message || errObj.code)) || "Error",
      code: payload.code || (errObj && errObj.code) || null,
      error: errObj,
      result: payload.result || null,
      source: payload.source || null,
      op: payload.op || null,
      status: payload.status || null,
      retryable: payload.retryable != null
        ? payload.retryable
        : !!(errObj && errObj.retryable),
      ts: Date.now(),
    };
    pushErrorLog(entry);
    emitChannel("channel:error", {
      result: entry.result,
      error: entry.error || { code: entry.code || kind, message: entry.message },
      kind: entry.kind,
      source: entry.source,
      status: entry.status,
      op: entry.op,
      entry: entry,
    });
    if (payload.toast !== false && errorConfig.autoToast) {
      safeToast(entry.message, payload.level || "error", payload.durationMs);
    }
    return entry;
  }

  function applyFieldErrors(fields, root) {
    if (!errorConfig.fieldErrors || !fields) return;
    root = root || document;
    Object.keys(fields).forEach(function (name) {
      var msgs = fields[name];
      var text = Array.isArray(msgs) ? msgs.join(" ") : String(msgs || "");
      var nodes = qsa(having("data-channel-error", name), root);
      if (!nodes.length) {
        var input = qs(having("name", name), root);
        if (input && input.parentNode) {
          var sib = input.parentNode.querySelector("[data-channel-error]");
          if (sib) nodes = [sib];
        }
      }
      nodes.forEach(function (n) {
        n.textContent = text;
        n.hidden = !text;
        n.setAttribute("role", "alert");
      });
      var field = qs(having("name", name), root);
      if (field) {
        field.setAttribute("aria-invalid", text ? "true" : "false");
        if (text) field.classList.add("ux-field-error");
        else field.classList.remove("ux-field-error");
      }
    });
    emitChannel("channel:fieldErrors", { fields: fields });
  }

  // The form an answer belongs to. A paint may have replaced it since: then its id finds it.
  function formThatSent(sent) {
    var ctrl = sent.ctrl;
    var form = isForm(ctrl) ? ctrl : ctrl.form || ctrl.closest("form");
    return !form || form.isConnected ? form : document.getElementById(form.getAttribute("id")); // form.id can be a field
  }

  // The answer painted its own error, so a toast would say it twice.
  function showsError(ops, text) {
    return ops.some(function (op) {
      var region = op && op.op === "morph" && op.target && qs(op.target);
      return !!region && qsa("[role=\"alert\"]", region).some(function (n) {
        return !n.hidden && n.textContent.indexOf(text) !== -1;
      });
    });
  }

  function clearFieldErrors(root) {
    root = root || document;
    qsa("[data-channel-error]", root).forEach(function (n) {
      n.textContent = "";
      n.hidden = true;
    });
    qsa(".ux-field-error", root).forEach(function (n) {
      n.classList.remove("ux-field-error");
      n.removeAttribute("aria-invalid");
    });
  }

  function endpoint() {
    var el = pageBody() && pageBody().getAttribute(ENDPOINT_ATTR);
    return el || DEFAULT_ENDPOINT;
  }

  function concurrency() {
    var raw = pageBody() && pageBody().getAttribute("data-channel-concurrency");
    var n = raw ? parseInt(raw, 10) : maxConcurrent;
    return isFinite(n) && n > 0 ? n : maxConcurrent;
  }

  function isDev() {
    return !!(pageBody() && pageBody().hasAttribute("data-channel-dev"));
  }

  function parseJSON(raw, fallback) {
    if (raw == null || raw === "") return fallback;
    try { return JSON.parse(raw); } catch (e) { return fallback; }
  }

  // "#id" takes the id as it is: "#a.b", "#a:b" and "#1x" are other selectors for CSS, or none.
  // Only if there is no such element, CSS decides.
  function qs(sel, root) {
    var page = root || document;
    try {
      return (/^#\S+$/.test(sel) && page.getElementById && page.getElementById(sel.slice(1))) || page.querySelector(sel);
    } catch (e) { return null; }
  }

  // The selector for an attribute with this value, whatever characters it has.
  function having(attr, value) {
    return "[" + attr + '="' + String(value).replace(/["\\]/g, "\\$&") + '"]';
  }

  function qsa(sel, root) {
    try { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
    catch (e) { return []; }
  }

  var toastHost = null;

  function toast(message, level, durationMs) {
    var host = toastHost;
    if (!host) {
      host = toastHost = document.createElement("div");
      host.id = "ux-channel-toasts";
      host.setAttribute("aria-live", level === "error" ? "assertive" : "polite");
      host.setAttribute("popover", "manual");
      host.style.cssText = "position:fixed;z-index:99999;inset:auto 1rem 1rem auto;margin:0;padding:0;border:0;overflow:visible;background:none;display:flex;flex-direction:column;gap:.5rem;max-width:22rem;font:14px/1.4 system-ui,sans-serif;pointer-events:none;";
    }
    raiseToasts();
    var colors = { info: "#1e293b", success: "#166534", warning: "#854d0e", error: "#991b1b" };
    var el = document.createElement("div");
    el.setAttribute("role", "status");
    el.textContent = message;
    el.setAttribute("style", "pointer-events:auto;background:" + (colors[level] || colors.info) + ";color:#fff;padding:.75rem 1rem;border-radius:.5rem;box-shadow:0 4px 12px rgba(0,0,0,.15);");
    host.appendChild(el);
    setTimeout(function () { if (el.parentNode) el.remove(); }, durationMs || 4000);
  }

  // Everything outside the top dialog is inert, and not read out. So the toasts live in it.
  function raiseToasts() {
    if (!toastHost) return;
    var top = modals.filter(function (m) { return m.shown; }).pop();
    var parent = top ? top.el : pageBody();
    if (toastHost.parentNode !== parent) parent.appendChild(toastHost);
    if (!toastHost.showPopover) return;
    if (toastHost.matches(":popover-open")) toastHost.hidePopover();
    toastHost.showPopover();
  }

  // --- Dialogs -----------------------------------------------------------
  // <dialog open data-channel-modal="id-of-the-control-that-closes-it">: the server says
  // that it is open, the browser does the rest (Escape, focus, inert page).
  var MODAL_ATTR = "data-channel-modal";
  var modals = []; // bottom to top: { el, opener, shown, closing, holder, again }

  function openerNow() {
    var active = document.activeElement;
    var ctrl = answerTo && answerTo.ctrl && !answerTo.event && !isForm(answerTo.ctrl) ? answerTo.ctrl : active;
    if (answerTo && answerTo.pageKey && active !== pageBody()) ctrl = active; // back to the text, not to the button
    var opener = asOpener(ctrl);
    // The item of a menu goes with the menu. The focus is then on what opened that.
    if (opener && !opener.under && ctrl !== active) opener.under = asOpener(active);
    return opener;
  }

  function asOpener(el) {
    if (!el || el === pageBody()) return null;
    var under = modals.filter(function (m) { return m.el.contains(el); }).pop();
    return {
      el: el,
      id: el.getAttribute("id"),
      key: el.hasAttribute("data-channel-action") ? capKey(el) : null,
      under: under ? under.opener : null, // if that dialog is gone too
    };
  }

  function focusOpener(opener) {
    for (; opener; opener = opener.under) {
      var el = opener.el;
      if (!el.isConnected && opener.id) el = document.getElementById(opener.id);
      else if (!el.isConnected && opener.key) {
        el = qsa("[data-channel-action]").filter(function (c) { return capKey(c) === opener.key; })[0];
      }
      if (!el) continue;
      el.focus();
      if (el !== opener.el) caretAfterText(el);
      if (document.activeElement === el) return;
    }
  }

  // A field that a paint made new has its caret before the text.
  function caretAfterText(field) {
    if (keepKind(field) && field.selectionEnd === 0) field.setSelectionRange(field.value.length, field.value.length);
  }

  // After each paint: the dialogs that the browser shows are the ones the server painted open.
  function syncModals() {
    hideClosing();
    var painted = qsa("dialog[" + MODAL_ATTR + "]").filter(function (el) { return el.showModal; });
    if (!painted.length && !modals.length) return;
    var active = document.activeElement;
    var gone = [];
    modals = modals.filter(function (m) {
      var el = m.el;
      if (!el.isConnected) {
        el = el.id && painted.filter(function (p) { return p.id === m.el.id; })[0];
        if (!el) { gone.push(m); return false; }
        m.el = el;
        m.shown = false;
      }
      if (m.closing) { // its answer decides, not a push
        if (el.hasAttribute("open") && answerTo && m.holder && answerTo === m.holder.item) m.again = true;
        el.removeAttribute("open");
        return true;
      }
      if (el.hasAttribute("open")) return true;
      if (!m.shown) return false;
      if (!el.matches(":modal")) { closedByVisitor(m); return true; }
      el.setAttribute("open", ""); // close() does nothing without it
      el.close();
      gone.push(m);
      return false;
    });
    var known = modals.map(function (m) { return m.el; });
    painted.forEach(function (el) {
      if (el.hasAttribute("open") && known.indexOf(el) === -1) modals.push({ el: el, opener: openerNow() });
    });
    var raised = false;
    modals.forEach(function (m) {
      if (m.closing || (m.shown && !raised)) return;
      if (m.shown) m.el.close(); // one below was painted new: keep the order
      m.el.removeAttribute("open");
      m.el.showModal();
      m.shown = raised = true;
      if (active && active !== document.activeElement && m.el.contains(active)) active.focus();
    });
    var last = gone.pop();
    // The visitor who closed it may be typing somewhere else by now.
    if (last && (!last.closing || document.activeElement === pageBody())) focusOpener(last.opener);
    if (last || raised || (toastHost && !toastHost.isConnected)) raiseToasts();
  }

  function runningLike(ctrl) {
    var key = Object.keys(signalInFlight).filter(function (k) {
      var h = signalInFlight[k];
      return !h.live && capKey(h.ctrl) === capKey(ctrl) && keepComponentId(h.ctrl) === keepComponentId(ctrl);
    })[0];
    return key && signalInFlight[key];
  }

  // A second click could open again what the first one closes. With values of its own it is
  // no double click, so it may follow right after the answer that opened the thing.
  function clickOnce(ctrl) {
    if (!runningLike(ctrl) && !isControlDisabled(ctrl)) fireControl(ctrl, "click", takeForm(ctrl));
    return runningLike(ctrl);
  }

  // Closed by Escape, by the backdrop or by a form with method=dialog. The server hears it
  // as a click on the dismiss control. If that fails, the dialog is open again as it was.
  function closedByVisitor(m) {
    m.shown = false;
    m.closing = true;
    hidePasswords(m.el);
    focusOpener(m.opener); // the browser does it too, but not if a paint replaced the opener
    raiseToasts();
    var ctrl = document.getElementById(m.el.getAttribute(MODAL_ATTR));
    if (!ctrl || !m.el.contains(ctrl)) { // outside, HTML of a visitor could name any control
      console.warn("[ux-channel] the server does not know that the dialog is closed: no control in it with the id in " + MODAL_ATTR, m.el);
      m.closing = false;
      return;
    }
    var holder = clickOnce(ctrl);
    m.holder = holder;
    Promise.resolve(holder && holder.done).then(function () {
      m.closing = false;
      if (m.el.isConnected && (!holder || holder.refused || m.again)) m.el.setAttribute("open", "");
      m.again = false;
      syncModals();
    });
  }

  function onDialogClose(ev) {
    var m = modals.filter(function (x) { return x.el === ev.target; })[0];
    if (m && m.shown && !m.el.hasAttribute("open")) closedByVisitor(m);
  }

  // Safari before 27.3 has no closedby="any".
  var pressedBackdrop = false;
  function onBackdrop(ev) {
    var el = ev.target;
    if (el.tagName !== "DIALOG" || el.getAttribute("closedby") !== "any") return false;
    var box = el.getBoundingClientRect();
    return ev.clientX < box.left || ev.clientX > box.right || ev.clientY < box.top || ev.clientY > box.bottom;
  }
  function closeOnBackdrop() {
    if (!global.HTMLDialogElement || "closedBy" in global.HTMLDialogElement.prototype) return;
    document.addEventListener("pointerdown", function (ev) { pressedBackdrop = onBackdrop(ev); }, true);
    document.addEventListener("click", function (ev) {
      if (pressedBackdrop && onBackdrop(ev)) ev.target.close();
    }, true);
  }

  // --- Popovers ----------------------------------------------------------
  // <div id="menu" data-channel-popover="id-of-the-control-that-closes-it">: a panel that the
  // server painted open. It stays where the page has it. Escape closes the top one, a click
  // outside each one that it is outside of.
  var POPOVER_ATTR = "data-channel-popover";
  var closing = []; // hidden until the server has answered: { el, display, holder, again }
  var pressedOutside = [];

  function controls(ctrl, panel) {
    return !!panel.id && (ctrl.getAttribute("aria-controls") || "").split(/\s+/).indexOf(panel.id) !== -1;
  }

  // HTML of a visitor could name any control of the page. So one outside the panel must say
  // itself that it has this panel open.
  function acceptedControl(panel) {
    var ctrl = document.getElementById(panel.getAttribute(POPOVER_ATTR));
    return ctrl && ctrl.hasAttribute("data-channel-action") && (panel.contains(ctrl) || saysOpen(ctrl, panel)) ? ctrl : null;
  }

  function saysOpen(ctrl, panel) {
    return controls(ctrl, panel) && ctrl.getAttribute("aria-expanded") === "true" && document.getElementById(panel.id) === panel;
  }

  function closeControl(panel) {
    var ctrl = acceptedControl(panel);
    if (ctrl) return ctrl;
    console.warn("[ux-channel] popover ignored: " + POPOVER_ATTR + " names no control in it, and none with aria-controls and aria-expanded=true for it", panel);
    return null;
  }

  // Top one first: a panel inside another one comes later in the page.
  function openPopovers() {
    var dialog = modals.filter(function (m) { return m.shown; }).pop();
    return qsa("[" + POPOVER_ATTR + "]", dialog ? dialog.el : document).filter(function (el) {
      return el.getClientRects().length && closeControl(el);
    }).reverse();
  }

  function closePopover(panel) {
    var entry = { el: panel, display: panel.style.display, holder: clickOnce(closeControl(panel)) };
    closing.push(entry);
    hidePasswords(panel);
    hideClosing();
    // Whatever the answer is, the page then has what the server painted.
    Promise.resolve(entry.holder && entry.holder.done).then(function () {
      closing.splice(closing.indexOf(entry), 1);
      if (entry.el.style.getPropertyPriority("display")) entry.el.style.display = entry.display;
      var ctrl = entry.again && document.getElementById(entry.el.getAttribute(POPOVER_ATTR));
      if (!ctrl || ctrl.getAttribute("aria-expanded") !== "false" || entry.holder.key.indexOf(hostKey(ctrl) + "|") !== 0) return;
      var holder = clickOnce(ctrl);
      if (holder) holder.item.atEnd = entry.again.atEnd;
    });
  }

  // Also after each paint: a push knows nothing of the closing yet.
  function hideClosing() {
    closing.forEach(function (entry) {
      var now = entry.el.isConnected ? entry.el : entry.el.id && document.getElementById(entry.el.id);
      if (!now || (answerTo && entry.holder && answerTo === entry.holder.item)) return;
      entry.el = now;
      if (!now.style.getPropertyPriority("display")) entry.display = now.style.display; // a paint wrote it
      now.style.setProperty("display", "none", "important");
    });
  }

  function onEscape(ev) {
    if (ev.key !== "Escape" || ev.isComposing || ev.defaultPrevented) return;
    var panel = openPopovers()[0];
    if (!panel) return;
    ev.preventDefault(); // a dialog under it stays open
    var opener = openerOf(panel);
    closePopover(panel);
    if (opener) opener.focus();
  }

  // HTML of a visitor may name the panel too. So first the control that the panel names, then
  // the one that the visitor uses now.
  function openerOf(panel) {
    return [acceptedControl(panel), document.activeElement, answerTo && answerTo.ctrl].concat(qsa("[aria-controls]"))
      .filter(function (el) { return el && el.isConnected && controls(el, panel) && !panel.contains(el); })[0];
  }

  function outsideOf(target) {
    return function (panel) {
      return panel.getAttribute("role") !== "tooltip" && !panel.contains(target)
        && !qsa("[aria-controls]").some(function (el) { return controls(el, panel) && el.contains(target); });
    };
  }

  // Before the click, which runs too: what it opens must not be closed again.
  function onPopoverPress(ev) {
    var outside = ev.isPrimary && ev.button === 0 ? openPopovers().filter(outsideOf(ev.target)) : [];
    if (ev.type === "pointerup") {
      outside.filter(function (panel) { return pressedOutside.indexOf(panel) !== -1; }).forEach(closePopover);
      outside = [];
    }
    pressedOutside = outside;
  }

  // --- Arrow keys --------------------------------------------------------
  // <div role="menu" data-channel-keys>: the arrow keys move the focus between its items. The
  // role says which items and which arrows. Only a click, Enter or Space on an item chooses.
  var KEYS_ATTR = "data-channel-keys";
  var GROUP_ITEMS = {
    menu: "[role^=menuitem]",
    menubar: "[role^=menuitem]",
    listbox: "[role=option]",
    tablist: "[role=tab]",
    toolbar: "button, a[href], [role=button], input[type=checkbox]", // not a field that needs the arrows itself
  };
  var GROUPS = Object.keys(GROUP_ITEMS).map(function (role) { return "[role=" + role + "]"; }).join();
  var openPanels = []; // the ids of the popovers that the last paint showed

  // Not the items of a menu inside a menubar or toolbar. One with aria-disabled can be read, so it stays.
  function itemsOf(group) {
    return qsa(GROUP_ITEMS[group.getAttribute("role")], group).filter(function (el) {
      return el.parentElement.closest(GROUPS) === group && el.getClientRects().length && !el.matches(":disabled") && !isForm(el);
    });
  }

  function groupOf(item) {
    var group = item && item.parentElement && item.parentElement.closest(GROUPS);
    return group && group.hasAttribute(KEYS_ATTR) && itemsOf(group).indexOf(item) !== -1 ? group : null;
  }

  // <input aria-controls="hits"> and <div role="listbox" id="hits" data-channel-keys>: one belongs to the
  // other. In the same component, and only one field: HTML of a visitor could name the list too. Not a
  // field in which the browser needs the arrows itself, no password, and one in which somebody can write.
  function fieldOf(list) {
    if (!list.matches("[role=listbox][id][" + KEYS_ATTR + "]")) return null;
    var fields = qsa("input[aria-controls]").filter(function (el) {
      return controls(el, list) && keepKind(el) === "text" && el.type !== "password" && !el.hasAttribute("list") && !el.readOnly && !isControlDisabled(el)
        && keepComponentId(el) === keepComponentId(list) && el.getClientRects().length;
    });
    return fields.length === 1 ? fields[0] : null;
  }

  // Where Tab enters the group.
  function firstStop(items) {
    return items.filter(function (el) { return el.getAttribute("aria-selected") === "true"; })[0]
      || items.filter(function (el) { return !isControlDisabled(el); })[0] || items[0];
  }

  // Only here, never from the server: without the script Tab must reach each item.
  function setTabStop(group, item) {
    var items = itemsOf(group);
    var stop = item || firstStop(items);
    items.forEach(function (el) { el.setAttribute("tabindex", el === stop ? "0" : "-1"); });
  }

  // An item that is no button takes the focus only with a tabindex.
  function focusItem(item) {
    setTabStop(item.parentElement.closest(GROUPS), item);
    item.focus();
  }

  function onGroupFocus(ev) {
    var group = groupOf(ev.target);
    if (!group) return;
    if (ev.type === "focusin") setTabStop(group, ev.target);
    else if (groupOf(ev.relatedTarget) !== group) setTabStop(group);
  }

  function groupsLike(role, component) {
    return qsa("[" + KEYS_ATTR + "][role=" + role + "]").filter(function (el) { return keepComponentId(el) === component; });
  }

  // Before a paint: the item with the focus, and what finds it again.
  function focusedItem() {
    var el = document.activeElement, group = groupOf(el);
    if (!group) return null;
    var panel = group.closest("[" + POPOVER_ATTR + "]");
    var role = group.getAttribute("role"), component = keepComponentId(group);
    var opener = panel && asOpener(openerOf(panel)), field = asOpener(fieldOf(group));
    if (field && opener) field.under = opener; // if the field goes with the panel
    return {
      el: el,
      id: el.getAttribute("id"),
      key: el.hasAttribute("data-channel-action") ? capKey(el) : null,
      at: itemsOf(group).indexOf(el),
      group: group,
      groupId: group.getAttribute("id"),
      role: role,
      component: component,
      nth: groupsLike(role, component).indexOf(group),
      opener: field || opener,
      field: !!field,
    };
  }

  function sameItem(was) {
    var group = was.group;
    if (was.groupId) group = document.getElementById(was.groupId);
    else if (!group.isConnected) group = groupsLike(was.role, was.component)[was.nth];
    var items = group && group.matches("[" + KEYS_ATTR + "]") && group.matches(GROUPS) ? itemsOf(group) : [];
    // Not by the element: a morph may have made it the item of another record.
    var same = items.filter(function (el) {
      return was.id ? el.getAttribute("id") === was.id : was.key && el.hasAttribute("data-channel-action") && capKey(el) === was.key;
    });
    // Beside a field these are the hits of another text: the visitor has not read them yet.
    return same.length === 1 ? same[0] : was.field ? null : items[Math.min(was.at, items.length - 1)];
  }

  // After each paint. `was` is focusedItem() before it.
  function syncKeys(was) {
    var active = document.activeElement;
    // Something else may have the focus by now, such as the target of a focus op.
    if (was && (active === was.el || !active || active === pageBody())) {
      var item = sameItem(was);
      if (!item) focusOpener(was.opener);
      else if (item !== active) focusItem(item);
    }
    var shownNow = qsa("[" + POPOVER_ATTR + "][id]").filter(function (el) { return el.getClientRects().length; });
    shownNow.filter(function (el) { return openPanels.indexOf(el.id) === -1; }).forEach(enterPanel);
    openPanels = shownNow.map(function (el) { return el.id; });
    qsa("[" + KEYS_ATTR + "]").filter(function (el) { return el.matches(GROUPS); }).forEach(function (group) {
      var on = document.activeElement;
      setTabStop(group, groupOf(on) === group ? on : null);
    });
  }

  // The menu or list in an open panel.
  function panelGroup(panel) {
    return [panel].concat(qsa("[" + KEYS_ATTR + "]", panel)).filter(function (el) {
      return el.hasAttribute(KEYS_ATTR) && el.matches("[role=menu], [role=listbox]");
    })[0];
  }

  function panelItems(panel) {
    var group = panelGroup(panel);
    return group ? itemsOf(group) : [];
  }

  // Only for the visitor who opened it: a push must not take the focus from a text.
  function enterPanel(panel) {
    var opener = openerOf(panel), active = document.activeElement, ctrl = answerTo && answerTo.ctrl;
    // After a page key the focus is still in the text: only if the visitor did nothing there since.
    var byPageKey = answerTo && answerTo.pageKey === steps && answerTo.taken === edits;
    // Safari does not focus a clicked button, and a paint may have replaced it.
    var opened = opener && acceptedControl(panel) && saysOpen(opener, panel) && (opener === active || (ctrl && (active === pageBody() || byPageKey)
      && (ctrl === opener || (!!opener.id && ctrl.getAttribute("id") === opener.id))));
    var items = opened ? panelItems(panel) : [];
    var chosen = items.filter(function (el) { return el.getAttribute("aria-selected") === "true"; })[0];
    var field = items.length && fieldOf(panelGroup(panel));
    if (field) field.focus(); // the visitor types first
    else if (items.length) focusItem(chosen || items[answerTo && answerTo.atEnd ? items.length - 1 : 0]);
  }

  // The menu first: a dialog that its item opened gives the focus back to the control of the menu.
  function afterPaint(was) {
    hideClosing();
    syncKeys(was);
    syncModals();
  }

  function isHorizontal(group) {
    var way = group.getAttribute("aria-orientation");
    return way ? way === "horizontal" : !group.matches("[role=menu], [role=listbox]");
  }

  // The next item that starts with this letter. An icon before the text does not count.
  function byLetter(items, at, letter) {
    return items.slice(at + 1).concat(items.slice(0, at + 1)).filter(function (el) {
      var name = (el.getAttribute("aria-label") || el.textContent).replace(/^[^\p{L}\p{N}]+/u, "");
      return name.toLocaleLowerCase().indexOf(letter.toLocaleLowerCase()) === 0;
    })[0];
  }

  function onGroupKey(ev) {
    var item = ev.target, key = ev.key;
    if (ev.defaultPrevented || ev.isComposing || ev.ctrlKey || ev.altKey || ev.metaKey) return;
    if (ev.shiftKey && key !== "Tab" && key.length > 1) return;
    var group = groupOf(item);
    var down = { ArrowDown: 1, ArrowUp: -1 }[key];
    if (down && (!group || isHorizontal(group))) { onOpenerKey(ev, item, down); return; }
    if (!group) return;
    if (key === "Tab") { leaveMenu(group); return; }
    if (key === "Enter" || key === " ") { chooseByKey(ev, item); return; }
    var items = itemsOf(group), at = items.indexOf(item), last = items.length - 1;
    var field = fieldOf(group);
    if (field && (key.length === 1 || key === "Backspace" || (key === "ArrowUp" && at === 0))) {
      if (key === "ArrowUp") ev.preventDefault(); // else it lands in the text
      field.focus();
      caretAfterText(field);
      return;
    }
    var rtl = getComputedStyle(group).direction === "rtl";
    var step = { ArrowDown: 1, ArrowUp: -1, ArrowRight: rtl ? -1 : 1, ArrowLeft: rtl ? 1 : -1 }[key];
    var sideways = key === "ArrowLeft" || key === "ArrowRight";
    var next = null;
    if (key === "Home") next = items[0];
    else if (key === "End") next = items[last];
    else if (step && sideways === isHorizontal(group)) next = stepFrom(group, items, at, step);
    else if (step) next = besideMenu(group, step);
    else if (key.length === 1 && group.matches("[role=menu], [role=menubar], [role=listbox]")) next = byLetter(items, at, key);
    if (!next) return;
    ev.preventDefault(); // the page would scroll
    focusItem(next);
  }

  // A menu, a menubar and tabs go round. A list and a toolbar end.
  function stepFrom(group, items, at, step) {
    var round = !group.matches("[role=listbox], [role=toolbar]");
    return items[round ? (at + step + items.length) % items.length : Math.max(0, Math.min(at + step, items.length - 1))];
  }

  // From an open menu of a menubar to the control beside the one that opened it.
  function besideMenu(menu, step) {
    var opener = openerOf(menu), bar = groupOf(opener);
    if (!bar || !bar.matches("[role=menubar]")) return null;
    leaveMenu(menu);
    var items = itemsOf(bar);
    return stepFrom(bar, items, items.indexOf(opener), step);
  }

  // Down and up on the control of a menu or list: into it, and open it before, as Enter does. In a
  // text field only down, into the list that is there.
  function onOpenerKey(ev, opener, step) {
    var list = step > 0 && qsa("[role=listbox][id]").filter(function (el) { return controls(opener, el) && fieldOf(el) === opener && itemsOf(el).length; })[0];
    if (list) {
      ev.preventDefault();
      focusItem(firstStop(itemsOf(list)));
      return;
    }
    if (!opener.matches("button[data-channel-action], [role=menuitem][data-channel-action]")
        || !/^(true|menu|listbox)$/.test(opener.getAttribute("aria-haspopup"))) return;
    var shut = closing.filter(function (entry) { return entry.el.getAttribute(POPOVER_ATTR) === opener.getAttribute("id"); })[0];
    var expanded = shut ? "false" : opener.getAttribute("aria-expanded"), open = expanded === "true";
    var panel = open && openPopovers().filter(function (el) { return controls(opener, el); })[0];
    var items = panel ? panelItems(panel) : [];
    if (open ? !items.length : expanded !== "false" || isControlDisabled(opener)) return;
    ev.preventDefault();
    if (open) focusItem(items[step > 0 ? 0 : items.length - 1]);
    else if (!ev.repeat) {
      opener.click();
      var running = runningLike(opener);
      if (shut && shut.again) shut.again.atEnd = step < 0;
      else if (running) running.item.atEnd = step < 0; // with its answer the last item gets the focus
    }
  }

  // Leaving a menu or a list that opened closes it, as a click outside does. The focus is
  // then on its opener, and Tab goes on from there. In a larger panel Tab goes to the rest of it.
  function leaveMenu(group) {
    if (openPopovers().indexOf(group) === -1) return;
    var opener = openerOf(group);
    closePopover(group);
    if (opener) opener.focus();
  }

  // A button does it by itself. A key that is held would also choose in the menu that it opened.
  function chooseByKey(ev, item) {
    var itself = /^(BUTTON|INPUT)$/.test(item.tagName) || (item.tagName === "A" && ev.key === "Enter");
    if (itself && !ev.repeat) return;
    ev.preventDefault();
    if (ev.repeat || isControlDisabled(item)) return;
    choosing = true;
    try { item.click(); } finally { choosing = false; }
  }

  // --- Page keys ---------------------------------------------------------
  // <button aria-keyshortcuts="Control+K Meta+K" data-channel-shortcut>: this key clicks it, wherever
  // the focus is. Meta counts on a Mac, where Control edits text, and Control elsewhere.
  var warnedKeys = {};

  function onPageKey(ev) {
    var mac = /^(Mac|iP)/.test(navigator.platform);
    if (ev.defaultPrevented || ev.isComposing || ev.altKey || ev.ctrlKey === mac || ev.metaKey !== mac) return;
    // With letters of another script the place of the key counts, and for digits: a French keyboard has signs there.
    var place = String(ev.code).replace(/^(Key|Digit)/, "");
    var key = (ev.key === "/" || (/^[!-~]$/.test(ev.key) && !/^\d$/.test(place)) ? ev.key : place).toUpperCase();
    if (!/^[A-Z0-9/]$/.test(key) || (ev.shiftKey && key !== "/")) return;
    var name = (mac ? "META+" : "CONTROL+") + key;
    // click() also works on what the visitor can not press: behind a dialog, inert, invisible, in closed details.
    var dialogs = qsa("dialog:modal");
    var found = qsa("button[data-channel-action][data-channel-shortcut]").filter(function (el) {
      return (el.getAttribute("aria-keyshortcuts") || "").toUpperCase().split(/\s+/).indexOf(name) !== -1
        && dialogs.every(function (d) { return d.contains(el); }) && !el.closest("[inert], details:not([open]) > :not(summary)")
        && el.getClientRects().length && getComputedStyle(el).visibility === "visible";
    });
    if (!found.length) return;
    var forText = /^[ACVXYZ]$/.test(key);
    if ((forText || found.length > 1) && !warnedKeys[name]) {
      warnedKeys[name] = true;
      console.warn("[ux-channel] data-channel-shortcut: " + (forText ? "this key edits text, so it stays with the browser:" : "more than one button has this key, so none is clicked:"), name, found);
    }
    if (forText) return;
    ev.preventDefault();
    if (found.length > 1) return; // one of them may be HTML of a visitor
    var button = found[0];
    if (!ev.repeat && !isControlDisabled(button) && !runningLike(button)) button.click();
    var running = runningLike(button);
    if (running) running.item.pageKey = steps; // see enterPanel
  }

  // Opt-in live value. Copies onto an element the morph already left in the
  // document. Property write only: never setAttribute, never parse or insert.
  // The six text-like input types are one class. Textarea is its own class.
  var KEEP_TEXT_TYPE = {
    password: 1,
    text: 1,
    email: 1,
    search: 1,
    tel: 1,
    url: 1,
  };

  function keepKind(el) {
    if (!el || !el.tagName) return "";
    var tag = String(el.tagName).toLowerCase();
    if (tag === "textarea") return "textarea";
    if (tag !== "input") return "";
    if (KEEP_TEXT_TYPE[String(el.type || "").toLowerCase()]) return "text";
    return "";
  }

  // Final class check. One line switches this to strict same-type.
  function sameKeepKind(a, b) {
    var ka = keepKind(a);
    var kb = keepKind(b);
    return !!ka && ka === kb;
  }

  function closestChannelRoot(el) {
    var node = el && nativeRead(global.Node, "parentNode", el);
    while (node && node.nodeType === 1) {
      if (node.getAttribute && node.getAttribute("data-channel-id")) return node;
      node = nativeRead(global.Node, "parentNode", node);
    }
    return null;
  }

  function keepComponentId(el) {
    var root = closestChannelRoot(el);
    var id = root && root.getAttribute("data-channel-id");
    return id || "";
  }

  function keepFormPart(el) {
    var form = el.form || null;
    if (!form) return "none";
    var id = form.getAttribute && form.getAttribute("id");
    if (id) return "id:" + id;
    var name = form.getAttribute && form.getAttribute("name");
    if (name) return "name:" + name;
    return "unnamed";
  }

  function keepParts(el) {
    if (!el || !el.hasAttribute || !el.hasAttribute("data-ux-keep-value")) return null;
    var name = el.getAttribute("name");
    var component = keepComponentId(el);
    var formPart = keepFormPart(el);
    return [component, formPart, name];
  }

  function keepKey(el, kind) {
    var parts = keepParts(el);
    if (!parts || !kind) return "";
    return JSON.stringify([parts[0], parts[1], parts[2], kind]);
  }

  var keepFailed = null;

  // Reason: naming a throw must not itself throw, and two fields that throw
  // the same message each warn once. An empty message uses the constructor
  // name, or Error when that name is empty.
  function keepErrorName(e) {
    var sawMessage = false;
    var message = null;
    try {
      message = e.message;
      sawMessage = true;
    } catch (ignored) {}
    if (sawMessage && typeof message === "string" && message) return message;
    if (sawMessage && message === "") {
      try {
        var ctor = e.constructor;
        var name = ctor && ctor.name;
        if (typeof name === "string" && name) return name;
      } catch (ignoredName) {}
      return "Error";
    }
    try {
      return String(e);
    } catch (ignored2) {}
    return "unknown error";
  }

  function keepFailure(e, el) {
    if (keepFailed && el) {
      if (keepFailed.indexOf(el) !== -1) return;
      keepFailed.push(el);
    }
    console.warn("[ux-channel] data-ux-keep-value ignored: " + keepErrorName(e), e);
  }

  function keepIgnored(el) {
    if (!keepKind(el)) return true;
    // Reason: no name is ignored, and every ignored field warns once.
    if (!el.getAttribute || !el.getAttribute("name")) return true;
    var form = el.form || null;
    var unnamed = !!(form && !(form.getAttribute && (form.getAttribute("id") || form.getAttribute("name"))));
    if (!keepComponentId(el) && !form) return true;
    if (!keepComponentId(el) && unnamed) return true;
    return false;
  }

  function collectOne(el) {
    if (keepIgnored(el)) return { warn: 1 };
    var kind = keepKind(el);
    return {
      key: keepKey(el, kind),
      value: el.value,
      tagName: el.tagName,
      type: el.type,
      kind: kind,
      el: el,
      name: el.getAttribute("name") || "",
    };
  }

  // A sibling with a different name is not this item. A missing or same name
  // means the key cannot be decided.
  function otherKeepField(item, el) {
    var name = "";
    try {
      if (el.name) name = String(el.name);
    } catch (e) {}
    if (!name) {
      try {
        name = el.getAttribute("name") || "";
      } catch (e2) {
        return false;
      }
    }
    return !!(item.name && name && name !== item.name);
  }

  // Reason: a throw on one field must not drop the morph or clear the others.
  function snapshotKeepValues(root) {
    var saved = [];
    var groups = Object.create(null);
    if (!root || typeof root.querySelectorAll !== "function") return saved;
    var nodes = root.querySelectorAll("[data-ux-keep-value]");
    var i, el, item, keys, k, list;
    for (i = 0; i < nodes.length; i++) {
      el = nodes[i];
      try {
        item = collectOne(el);
      } catch (e) {
        // Reason: the warning is for this read, so it is logged before the morph.
        keepFailure(e, el);
        continue;
      }
      if (item.warn) {
        console.warn("[ux-channel] data-ux-keep-value ignored");
        continue;
      }
      if (!item.key) continue;
      if (!groups[item.key]) groups[item.key] = [];
      groups[item.key].push(item);
    }
    keys = Object.keys(groups);
    for (k = 0; k < keys.length; k++) {
      list = groups[keys[k]];
      if (list.length !== 1) continue;
      saved.push(list[0]);
    }
    return saved;
  }

  function restoreKind(item, el) {
    if (sameKeepKind(item, el)) return item.kind;
    return keepKind(el);
  }

  function writeKeep(el, value) {
    el.value = value;
  }

  function restoreKeepValues(root, saved) {
    if (!root || !saved || !saved.length) return;
    if (typeof root.querySelectorAll !== "function") return;
    var nodes;
    try {
      nodes = root.querySelectorAll("[data-ux-keep-value]");
    } catch (re) {
      // Reason: a throw while listing fields only warns, then restore stops.
      keepFailure(re, root);
      return;
    }
    var i, item, j, el, key, matches;
    for (i = 0; i < saved.length; i++) {
      item = saved[i];
      matches = [];
      var skipItem = false;
      for (j = 0; j < nodes.length; j++) {
        el = nodes[j];
        try {
          key = keepKey(el, restoreKind(item, el));
        } catch (e) {
          // Reason: skip this item when its own element throws, or when this
          // node's key cannot be decided. A different field must not be blanked.
          keepFailure(e, el);
          if (el === item.el || !otherKeepField(item, el)) {
            skipItem = true;
            break;
          }
          continue;
        }
        if (key && key === item.key) matches.push(el);
      }
      if (skipItem) continue;
      if (matches.length !== 1) continue;
      el = matches[0];
      try {
        // Reason: a throw while reading this field's type must skip the item
        // and still restore the fields after it.
        if (!sameKeepKind(item, el)) continue;
        writeKeep(el, item.value);
      } catch (e) {
        keepFailure(e, el);
        continue;
      }
    }
  }

  // An answer does not overwrite a field that the visitor changed after its request left.
  var edits = 0; // counts the changes, so that a request knows which ones came later
  var edited = new WeakMap(); // field -> { at, state, sent } of its last change
  var answerTo = null; // the request whose answer is applied now
  var answering = false; // the same for a request of a script too, which has no answerTo

  function fieldState(el) {
    if (el.type === "checkbox" || el.type === "radio") return el.checked;
    if (el.type === "select-multiple") {
      return Array.prototype.map.call(el.selectedOptions, function (o) { return o.value; });
    }
    return el.value;
  }

  // False: a select has no such option any more, and shows what the server painted.
  function setFieldState(el, state) {
    if (el.type === "checkbox" || el.type === "radio") el.checked = state;
    else if (el.tagName !== "SELECT") el.value = state;
    else {
      var options = Array.prototype.slice.call(el.options);
      var kept = [].concat(state).every(function (v) { return options.some(function (o) { return o.value === v; }); });
      options.forEach(function (o) { o.selected = kept ? [].concat(state).indexOf(o.value) !== -1 : o.defaultSelected; });
      return kept;
    }
    return true;
  }

  // The state that the server painted, whatever the visitor did since.
  function paintedState(el) {
    if (el.type === "checkbox" || el.type === "radio") return el.defaultChecked;
    if (el.tagName !== "SELECT") return el.defaultValue;
    var on = Array.prototype.filter.call(el.options, function (o) { return o.defaultSelected; });
    if (!on.length && !el.multiple) on = Array.prototype.slice.call(el.options, 0, 1);
    return on.map(function (o) { return o.value; });
  }

  function noteEdit(ev) {
    var el = ev.target;
    if (!el || !/^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) || el.type === "file") return;
    var last = edited.get(el);
    // The change event of a text comes on leaving the field, maybe after the request.
    if (ev.type === "change" && last && String(last.state) === String(fieldState(el))) return;
    edited.set(el, { at: ++edits, state: fieldState(el) });
  }

  function editedAfter(el, at) {
    var last = edited.get(el);
    return !!last && last.at > at;
  }

  // The nearest id around a field: that of its row, if the rows have one.
  function rowId(el) {
    var row = el.parentElement && el.parentElement.closest("[id]");
    return row && row.getAttribute("id");
  }

  function fieldKey(el) {
    var group = el.type === "checkbox" || el.type === "radio" ? el.value : "";
    return JSON.stringify([keepComponentId(el), keepFormPart(el), rowId(el), el.id, el.getAttribute("name"),
      keepKind(el) || el.type, group]);
  }

  function isRecordField(f) {
    var name = f.getAttribute("name");
    return !!name && /^(INPUT|TEXTAREA|SELECT)$/.test(f.tagName)
      && !/^(file|submit|button|reset|image)$/.test(f.type)
      && !/^_ux_|csrf|xsrf|authenticity/i.test(name); // new with every answer
  }

  // What a field or a control belongs to: the actions of its form with their args, and
  // what the form shows. Position, id and names can be the same for another record.
  function belongsTo(el) {
    var form = isForm(el) ? el : el.form || el.closest("form");
    var thing = { actions: [], painted: {}, live: {} };
    (form ? [form].concat(qsa("[data-channel-action]", form)) : [el]).forEach(function (c) {
      if (c.getAttribute("data-channel-action")) thing.actions.push(capKey(c));
    });
    (form ? qsa("input, textarea, select", form) : [el]).forEach(function (f) {
      if (!isRecordField(f)) return;
      thing.painted[fieldKey(f)] = String(paintedState(f)).trim();
      thing.live[fieldKey(f)] = String(fieldState(f)).trim();
    });
    return thing;
  }

  function hasArgs(key) {
    return key.slice(-3) !== "\n{}";
  }

  // Without args only what the form shows can tell: the same fields, and in each what the
  // server had painted before, or what `sent` told it. Else it may be another record.
  function sameRecord(was, now, sent) {
    return Object.keys(was.painted).every(function (key) {
      var value = now.painted[key];
      return value === was.painted[key] || (sent && value === sent.live[key]);
    });
  }

  function sameControls(was, now) {
    return was.actions.every(function (key) { return now.actions.indexOf(key) !== -1; });
  }

  function sameThing(was, now, sent) {
    return sameControls(was, now)
      && ((was.actions.length && was.actions.every(hasArgs)) || sameRecord(was, now, sent));
  }

  // For ops that no field was sent for: they overwrite no typed text, however old. Except in the forms that the
  // calls in `asked` sent: they are empty again.
  function unasked(ops, asked) {
    var live = {};
    function wasSent(f) {
      return asked.some(function (sent) {
        var form = formThatSent(sent);
        return !!form && !editedAfter(f, sent.taken) && formFields(form).indexOf(f) !== -1;
      });
    }
    ops.forEach(function (op) {
      var root = op && op.op === "morph" && qs(op.target);
      if (root) qsa("input, textarea, select", root).forEach(function (f) {
        if (String(fieldState(f)) === String(paintedState(f)) || wasSent(f)) edited.delete(f); // nothing to keep
        var key = fieldKey(f), value = String(fieldState(f)).trim();
        live[key] = key in live && live[key] !== value ? null : value; // two records on the page: it tells neither
      });
    });
    return { taken: 0, live: live };
  }

  function snapshotEdits(root) {
    var fields = qsa("input, textarea, select", root);
    // What waits for its delay is not sent yet, so nobody but the visitor has it.
    var waits = Object.keys(signalPending).map(function (key) { return signalPending[key].ctrl; });
    function waiting(el) { return waits.some(function (ctrl) { return Node.prototype.contains.call(ctrl, el); }); }
    return fields.filter(function (el) {
      if (!answerTo) return edited.has(el) && waiting(el);
      var last = edited.get(el);
      // The event of a widget did not send the text next to it.
      return editedAfter(el, answerTo.taken)
        || (answerTo.event && last && !last.sent && String(fieldState(el)) !== String(paintedState(el)));
    }).map(function (el) {
      var key = fieldKey(el), thing = belongsTo(el);
      return {
        el: el, key: key, thing: thing, waits: waiting(el), last: Object.assign(edited.get(el), { state: fieldState(el) }),
        alone: fields.filter(function (other) {
          return fieldKey(other) === key && sameThing(thing, belongsTo(other));
        }).length === 1,
      };
    });
  }

  function restoreEdits(root, saved) {
    if (!saved.length) return;
    var fields = qsa("input, textarea, select", root);
    // A morph may have made the element a field of another record.
    saved.forEach(function (item) { edited.delete(item.el); });
    saved.forEach(function (item) {
      var named = fields.filter(function (el) { return fieldKey(el) === item.key; });
      var found = named.filter(function (el) { return sameThing(item.thing, belongsTo(el), answerTo); });
      if (item.alone && found.length === 1 && setFieldState(found[0], item.last.state)) {
        edited.set(found[0], item.last);
        return;
      }
      // The name only: the key of a checkbox holds its value.
      console.warn("[ux-channel] changed field not kept: it is gone or may belong to something else", item.el.getAttribute("name"));
      if (named.length && !(item.waits && !item.el.isConnected)) tellVisitor("Your last change was not kept. The page shows something else now.");
    });
  }

  function tellVisitor(message) {
    reportError("stale", { message: message, code: "stale", source: "client", level: "warning" });
  }

  // --- A refused choice --------------------------------------------------
  // The server still has the old one, and the same choice again would be no change. So the
  // field goes back. Not for text: somebody typed that.
  // field -> what the server has since the last paint of the field: { state, at, back, unsure }.
  // at: the edit it is from. back: the field was put back to it. unsure: a call since then may have saved another one.
  var accepted = new WeakMap();

  function isChoice(el) {
    return el.tagName === "SELECT" || (el.tagName === "INPUT" && (el.type === "checkbox" || el.type === "radio"));
  }

  function sameGroup(a, b) {
    return a === b || (a.type === "radio" && b.type === "radio" && !!a.name && a.name === b.name && a.form === b.form);
  }

  // What a call of this control says: its own field, for a radio the group, else those in it.
  function choicesOf(ctrl) {
    var fields = isForm(ctrl) ? formFields(ctrl)
      : !isChoice(ctrl) ? qsa("input, select", ctrl)
      : ctrl.type === "radio" ? qsa("input[type=radio]").filter(function (el) { return sameGroup(el, ctrl); }) : [ctrl];
    return fields.filter(isChoice).map(function (el) { return { el: el, state: fieldState(el) }; });
  }

  function choseLater(choice, sent) {
    return sent.choices.some(function (c) { return sameGroup(c.el, choice.el) && editedAfter(c.el, sent.taken); });
  }

  function serverState(el) {
    return accepted.has(el) ? accepted.get(el).state : paintedState(el);
  }

  // Before the answer is painted. A later call may have been refused first and set the field back.
  function acceptChoices(sent) {
    var fresh = sent.choices.filter(function (c) { return !accepted.has(c.el) || accepted.get(c.el).at <= sent.taken; });
    var again = fresh.filter(function (choice) {
      return !choseLater(choice, sent) && fresh.some(function (c) {
        return sameGroup(c.el, choice.el) && accepted.has(c.el) && accepted.get(c.el).back;
      });
    });
    again.forEach(function (c) { setFieldState(c.el, c.state); });
    fresh.forEach(function (c) { accepted.set(c.el, { state: c.state, at: sent.taken }); });
  }

  // Before the answer is painted, too. If the server may have another choice than the one it told,
  // the field stays: an old choice would look like the saved one. Returns these fields.
  function refuseChoices(sent, result) {
    var sure = surelyNotDone(result), error = result.error || {};
    // Of a form only what was wrong: a missing address must not take the tick from another field.
    var wrong = !isChoice(sent.ctrl) && error.code === "validation" ? Object.keys(error.fields || {}) : null;
    var tried = (sent.replaced || []).concat(sure ? [] : sent.choices).filter(function (c) {
      return String(c.state) !== String(serverState(c.el));
    }).map(function (c) { return c.el; });
    var kept = [];
    sent.choices.filter(function (c) { return c.el.isConnected; }).map(function (choice) {
      var unsure = sent.choices.some(function (c) {
        return sameGroup(c.el, choice.el) && (tried.indexOf(c.el) !== -1 || (accepted.has(c.el) && accepted.get(c.el).unsure));
      });
      var stays = choseLater(choice, sent) || (wrong && wrong.indexOf(choice.el.name) === -1);
      return { el: choice.el, state: serverState(choice.el), unsure: unsure, stays: stays };
    }).forEach(function (c) {
      if (c.unsure) {
        accepted.set(c.el, { state: c.state, at: sent.taken, unsure: true });
        if (sure && !c.stays) kept.push(c.el);
      } else if (sure && sent.isChange && !c.stays) {
        setFieldState(c.el, c.state);
        edited.delete(c.el);
        accepted.set(c.el, { state: c.state, at: accepted.has(c.el) ? accepted.get(c.el).at : 0, back: true });
      }
    });
    return kept;
  }

  // The server painted these fields, or one of them.
  function paintedAnew(root) {
    [root].concat(qsa("input, select", root)).forEach(function (field) {
      if (accepted.has(field)) choicesOf(field).forEach(function (c) { accepted.delete(c.el); });
    });
  }

  // Not after a time limit or a lost connection: the choice may have arrived.
  function surelyNotDone(result) {
    var error = result.error || {}, meta = result.meta || {};
    if (result.ok !== false) return false;
    if (error.retryable === true) return true;
    if (meta.client) return meta.http_status >= 400 && meta.http_status < 500; // no Result: from a proxy or a middleware
    return !/^(timeout|unavailable|render_error|cancelled)$/.test(error.code);
  }

  function snapshotFocus() {
    var ae = document.activeElement;
    if (!ae || ae === pageBody()) return null;
    var selStart = null, selEnd = null;
    try {
      if (typeof ae.selectionStart === "number") {
        selStart = ae.selectionStart;
        selEnd = ae.selectionEnd;
      }
    } catch (e) {}
    var key = focusKey(ae), named = namedLike(key), thing = belongsTo(ae);
    var same = ofThing(thing, named);
    return {
      el: ae,
      id: ae.id || null,
      key: key,
      alone: named.length === 1,
      thing: thing,
      count: same.length,
      at: same.indexOf(ae),
      selStart: selStart,
      selEnd: selEnd,
    };
  }

  // What a field keeps when it is painted without an id: component, form, name and kind.
  function focusKey(el) {
    if (!el.getAttribute("name")) return null;
    return JSON.stringify([keepComponentId(el), keepFormPart(el), rowId(el), el.getAttribute("name"), keepKind(el) || el.type,
      el.type === "checkbox" || el.type === "radio" ? el.value : ""]);
  }

  function namedLike(key) {
    return key ? qsa("[name]", pageBody()).filter(function (el) { return focusKey(el) === key; }) : [];
  }

  // Asks once for each form: that reads all of its fields.
  function ofThing(thing, fields, sent) {
    var known = new Map();
    return fields.filter(function (el) {
      var owner = el.form || el;
      if (!known.has(owner)) known.set(owner, sameThing(thing, belongsTo(el), sent));
      return known.get(owner);
    });
  }

  // The only field of its name, if it belongs to the same controls, or the same place among the ones that belong to the same thing.
  // Null: that cannot be told, and a wrong field would take what the visitor types.
  function sameField(snap) {
    var named = namedLike(snap.key);
    if (snap.alone && named.length === 1) return sameControls(snap.thing, belongsTo(named[0])) ? named[0] : null;
    var same = ofThing(snap.thing, named, answerTo);
    if (same.length !== snap.count) return null;
    return same.indexOf(snap.el) !== -1 ? snap.el : same[snap.at];
  }

  function restoreFocus(snap) {
    if (!snap) return;
    var el = null;
    if (snap.id) el = document.getElementById(snap.id);
    // Outside of body: a widget that is aside for this paint.
    if (!pageBody().contains(el)) el = null;
    if (!el && snap.key) el = sameField(snap);
    if (el && el.focus) {
      el.focus();
      try {
        if (snap.selStart != null && typeof el.setSelectionRange === "function") {
          el.setSelectionRange(snap.selStart, snap.selEnd);
        }
      } catch (e) {}
    } else if (!el && snap.key && document.activeElement === snap.el) snap.el.blur(); // it may be a field of another row now
  }

  // A paint keeps the elements, but it can take them out for a moment, or make the page shorter until it is done.
  function snapshotScroll(target) {
    var boxes = [target].concat(qsa("*", target)).filter(function (el) { return el.scrollTop || el.scrollLeft; });
    return boxes.concat(window).map(function (el) {
      return { el: el, to: { top: el === window ? el.scrollY : el.scrollTop, left: el === window ? el.scrollX : el.scrollLeft, behavior: "instant" } };
    });
  }

  function restoreScroll(saved) {
    saved.forEach(function (box) { box.el.scrollTo(box.to); });
  }

  var painting = 0;

  // The browser says blur also when a paint takes the focused field away. That is no
  // leaving, unless there is text in it that no request has taken: it would be gone.
  function blurOfPaint(el) {
    var last = edited.get(el);
    return painting > 0 && (!last || !!last.sent);
  }

  // false, as for applySwap: the HTML was refused and the page is as it was.
  function applyMorph(targetSel, html) {
    // Reason: a morph started from a connectedCallback must not wipe the
    // outer list, or one field warns again for the same throw.
    var previous = keepFailed;
    keepFailed = [];
    painting++;
    try {
      var was = focusedItem();
      var done = applyMorphBody(targetSel, html);
      afterPaint(was);
      return done;
    } finally {
      painting--;
      keepFailed = previous;
    }
  }

  // paint(root) with the mounted widgets of target out of its way; they come back after it.
  function aroundWidgets(target, paint) {
    var kept = global.uxBridge && global.uxBridge.keep && global.uxBridge.keep(target);
    if (!kept) return paint(target, false);
    try {
      return paint(kept.root, kept.focused);
    } finally {
      kept.back();
    }
  }

  // A widget's own elements are not part of what the server painted.
  function paintedHtml(el) {
    return global.uxBridge && global.uxBridge.html ? global.uxBridge.html(el) : el.outerHTML;
  }

  function applyMorphBody(targetSel, html) {
    var target = qs(targetSel);
    if (!target) {
      console.warn("[ux-channel] morph target not found:", targetSel);
      return null;
    }
    html = guardedHtml(html, null, targetSel);
    if (html === null) return false;
    var scrollSnap = snapshotScroll(target);
    var painted = aroundWidgets(target, function (root, inWidget) {
      return morphInto(root, targetSel, html, inWidget);
    });
    // Now, with the widgets back in it, the page is as long as before.
    restoreScroll(scrollSnap);
    return painted;
  }

  // Idiomorph 0.7.3, its dist/idiomorph.min.js as it is. https://github.com/bigskysoftware/idiomorph
  // Zero-Clause BSD: Permission to use, copy, modify, and/or distribute this software for any purpose with or
  // without fee is hereby granted. THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES WITH
  // REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE
  // AUTHOR BE LIABLE FOR ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES WHATSOEVER RESULTING
  // FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING
  // OUT OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
  // prettier-ignore
  var Idiomorph=function(){"use strict";const e=()=>{};const n={morphStyle:"outerHTML",callbacks:{beforeNodeAdded:e,afterNodeAdded:e,beforeNodeMorphed:e,afterNodeMorphed:e,beforeNodeRemoved:e,afterNodeRemoved:e,beforeAttributeUpdated:e},head:{style:"merge",shouldPreserve:e=>e.getAttribute("im-preserve")==="true",shouldReAppend:e=>e.getAttribute("im-re-append")==="true",shouldRemove:e,afterHeadMorphed:e},restoreFocus:true};function t(t,e,n={}){t=d(t);const r=f(e);const o=u(t,r,n);const i=a(o,()=>{return c(o,t,r,e=>{if(e.morphStyle==="innerHTML"){s(e,t,r);return Array.from(t.childNodes)}else{return l(e,t,r)}})});o.pantry.remove();return i}function l(e,t,n){const r=f(t);s(e,r,n,t,t.nextSibling);return Array.from(r.childNodes)}function a(e,t){if(!e.config.restoreFocus)return t();let n=document.activeElement;if(!(n instanceof HTMLInputElement||n instanceof HTMLTextAreaElement)){return t()}const{id:r,selectionStart:o,selectionEnd:i}=n;const l=t();if(r&&r!==document.activeElement?.id){n=e.target.querySelector(`[id="${r}"]`);n?.focus()}if(n&&!n.selectionEnd&&i){n.setSelectionRange(o,i)}return l}const s=function(){function e(e,t,n,r=null,o=null){if(t instanceof HTMLTemplateElement&&n instanceof HTMLTemplateElement){t=t.content;n=n.content}r||=t.firstChild;for(const i of n.childNodes){if(r&&r!=o){const a=d(e,i,r,o);if(a){if(a!==r){m(e,r,a)}p(a,i,e);r=a.nextSibling;continue}}if(i instanceof Element&&e.persistentIds.has(i.id)){const s=h(t,i.id,r,e);p(s,i,e);r=s.nextSibling;continue}const l=u(t,i,r,e);if(l){r=l.nextSibling}}while(r&&r!=o){const c=r;r=r.nextSibling;f(e,c)}}function u(e,t,n,r){if(r.callbacks.beforeNodeAdded(t)===false)return null;if(r.idMap.has(t)){const o=document.createElement(t.tagName);e.insertBefore(o,n);p(o,t,r);r.callbacks.afterNodeAdded(o);return o}else{const i=document.importNode(t,true);e.insertBefore(i,n);r.callbacks.afterNodeAdded(i);return i}}const d=function(){function e(e,t,n,r){let o=null;let i=t.nextSibling;let l=0;let a=n;while(a&&a!=r){if(c(a,t)){if(s(e,a,t)){return a}if(o===null){if(!e.idMap.has(a)){o=a}}}if(o===null&&i&&c(a,i)){l++;i=i.nextSibling;if(l>=2){o=undefined}}if(a.contains(document.activeElement))break;a=a.nextSibling}return o||null}function s(e,t,n){let r=e.idMap.get(t);let o=e.idMap.get(n);if(!o||!r)return false;for(const i of r){if(o.has(i)){return true}}return false}function c(e,t){const n=e;const r=t;return n.nodeType===r.nodeType&&n.tagName===r.tagName&&(!n.id||n.id===r.id)}return e}();function f(e,t){if(e.idMap.has(t)){l(e.pantry,t,null)}else{if(e.callbacks.beforeNodeRemoved(t)===false)return;t.parentNode?.removeChild(t);e.callbacks.afterNodeRemoved(t)}}function m(t,e,n){let r=e;while(r&&r!==n){let e=r;r=r.nextSibling;f(t,e)}return r}function h(e,t,n,r){const o=r.target.id===t&&r.target||r.target.querySelector(`[id="${t}"]`)||r.pantry.querySelector(`[id="${t}"]`);i(o,r);l(e,o,n);return o}function i(t,n){const r=t.id;while(t=t.parentNode){let e=n.idMap.get(t);if(e){e.delete(r);if(!e.size){n.idMap.delete(t)}}}}function l(t,n,r){if(t.moveBefore){try{t.moveBefore(n,r)}catch(e){t.insertBefore(n,r)}}else{t.insertBefore(n,r)}}return e}();const p=function(){function e(e,t,n){if(n.ignoreActive&&e===document.activeElement){return null}if(n.callbacks.beforeNodeMorphed(e,t)===false){return e}if(e instanceof HTMLHeadElement&&n.head.ignore){}else if(e instanceof HTMLHeadElement&&n.head.style!=="morph"){m(e,t,n)}else{r(e,t,n);if(!f(e,n)){s(n,e,t)}}n.callbacks.afterNodeMorphed(e,t);return e}function r(e,t,n){let r=t.nodeType;if(r===1){const o=e;const i=t;const l=o.attributes;const a=i.attributes;for(const s of a){if(d(s.name,o,"update",n)){continue}if(o.getAttribute(s.name)!==s.value){o.setAttribute(s.name,s.value)}}for(let e=l.length-1;0<=e;e--){const c=l[e];if(!c)continue;if(!i.hasAttribute(c.name)){if(d(c.name,o,"remove",n)){continue}o.removeAttribute(c.name)}}if(!f(o,n)){u(o,i,n)}}if(r===8||r===3){if(e.nodeValue!==t.nodeValue){e.nodeValue=t.nodeValue}}}function u(n,r,o){if(n instanceof HTMLInputElement&&r instanceof HTMLInputElement&&r.type!=="file"){let e=r.value;let t=n.value;i(n,r,"checked",o);i(n,r,"disabled",o);if(!r.hasAttribute("value")){if(!d("value",n,"remove",o)){n.value="";n.removeAttribute("value")}}else if(t!==e){if(!d("value",n,"update",o)){n.setAttribute("value",e);n.value=e}}}else if(n instanceof HTMLOptionElement&&r instanceof HTMLOptionElement){i(n,r,"selected",o)}else if(n instanceof HTMLTextAreaElement&&r instanceof HTMLTextAreaElement){let e=r.value;let t=n.value;if(d("value",n,"update",o)){return}if(e!==t){n.value=e}if(n.firstChild&&n.firstChild.nodeValue!==e){n.firstChild.nodeValue=e}}}function i(e,t,n,r){const o=t[n],i=e[n];if(o!==i){const l=d(n,e,"update",r);if(!l){e[n]=t[n]}if(o){if(!l){e.setAttribute(n,"")}}else{if(!d(n,e,"remove",r)){e.removeAttribute(n)}}}}function d(e,t,n,r){if(e==="value"&&r.ignoreActiveValue&&t===document.activeElement){return true}return r.callbacks.beforeAttributeUpdated(e,t,n)===false}function f(e,t){return!!t.ignoreActiveValue&&e===document.activeElement&&e!==document.body}return e}();function c(t,e,n,r){if(t.head.block){const o=e.querySelector("head");const i=n.querySelector("head");if(o&&i){const l=m(o,i,t);return Promise.all(l).then(()=>{const e=Object.assign(t,{head:{block:false,ignore:true}});return r(e)})}}return r(t)}function m(e,t,r){let o=[];let i=[];let l=[];let a=[];let s=new Map;for(const n of t.children){s.set(n.outerHTML,n)}for(const u of e.children){let e=s.has(u.outerHTML);let t=r.head.shouldReAppend(u);let n=r.head.shouldPreserve(u);if(e||n){if(t){i.push(u)}else{s.delete(u.outerHTML);l.push(u)}}else{if(r.head.style==="append"){if(t){i.push(u);a.push(u)}}else{if(r.head.shouldRemove(u)!==false){i.push(u)}}}}a.push(...s.values());let c=[];for(const d of a){let n=document.createRange().createContextualFragment(d.outerHTML).firstChild;if(r.callbacks.beforeNodeAdded(n)!==false){if("href"in n&&n.href||"src"in n&&n.src){let t;let e=new Promise(function(e){t=e});n.addEventListener("load",function(){t()});c.push(e)}e.appendChild(n);r.callbacks.afterNodeAdded(n);o.push(n)}}for(const f of i){if(r.callbacks.beforeNodeRemoved(f)!==false){e.removeChild(f);r.callbacks.afterNodeRemoved(f)}}r.head.afterHeadMorphed(e,{added:o,kept:l,removed:i});return c}const u=function(){function e(e,t,n){const{persistentIds:r,idMap:o}=d(e,t);const i=a(n);const l=i.morphStyle||"outerHTML";if(!["innerHTML","outerHTML"].includes(l)){throw`Do not understand how to morph style ${l}`}return{target:e,newContent:t,config:i,morphStyle:l,ignoreActive:i.ignoreActive,ignoreActiveValue:i.ignoreActiveValue,restoreFocus:i.restoreFocus,idMap:o,persistentIds:r,pantry:s(),callbacks:i.callbacks,head:i.head}}function a(e){let t=Object.assign({},n);Object.assign(t,e);t.callbacks=Object.assign({},n.callbacks,e.callbacks);t.head=Object.assign({},n.head,e.head);return t}function s(){const e=document.createElement("div");e.hidden=true;document.body.insertAdjacentElement("afterend",e);return e}function c(e){let t=Array.from(e.querySelectorAll("[id]"));if(e.id){t.push(e)}return t}function u(n,e,r,t){for(const o of t){if(e.has(o.id)){let t=o;while(t){let e=n.get(t);if(e==null){e=new Set;n.set(t,e)}e.add(o.id);if(t===r)break;t=t.parentElement}}}}function d(e,t){const n=c(e);const r=c(t);const o=f(n,r);let i=new Map;u(i,o,e,n);const l=t.__idiomorphRoot||t;u(i,o,l,r);return{persistentIds:o,idMap:i}}function f(e,t){let n=new Set;let r=new Map;for(const{id:i,tagName:l}of e){if(r.has(i)){n.add(i)}else{r.set(i,l)}}let o=new Set;for(const{id:i,tagName:l}of t){if(o.has(i)){n.add(i)}else if(r.get(i)===l){o.add(i)}}for(const i of n){o.delete(i)}return o}return e}();const{normalizeElement:d,normalizeParent:f}=function(){const o=new WeakSet;function e(e){if(e instanceof Document){return e.documentElement}else{return e}}function r(e){if(e==null){return document.createElement("div")}else if(typeof e==="string"){return r(l(e))}else if(o.has(e)){return e}else if(e instanceof Node){if(e.parentNode){return new i(e)}else{const t=document.createElement("div");t.append(e);return t}}else{const t=document.createElement("div");for(const n of[...e]){t.append(n)}return t}}class i{constructor(e){this.originalNode=e;this.realParentNode=e.parentNode;this.previousSibling=e.previousSibling;this.nextSibling=e.nextSibling}get childNodes(){const e=[];let t=this.previousSibling?this.previousSibling.nextSibling:this.realParentNode.firstChild;while(t&&t!=this.nextSibling){e.push(t);t=t.nextSibling}return e}querySelectorAll(r){return this.childNodes.reduce((t,e)=>{if(e instanceof Element){if(e.matches(r))t.push(e);const n=e.querySelectorAll(r);for(let e=0;e<n.length;e++){t.push(n[e])}}return t},[])}insertBefore(e,t){return this.realParentNode.insertBefore(e,t)}moveBefore(e,t){return this.realParentNode.moveBefore(e,t)}get __idiomorphRoot(){return this.originalNode}}function l(n){let r=new DOMParser;let e=n.replace(/<svg(\s[^>]*>|>)([\s\S]*?)<\/svg>/gim,"");if(e.match(/<\/html>/)||e.match(/<\/head>/)||e.match(/<\/body>/)){let t=r.parseFromString(n,"text/html");if(e.match(/<\/html>/)){o.add(t);return t}else{let e=t.firstChild;if(e){o.add(e)}return e}}else{let e=r.parseFromString("<body><template>"+n+"</template></body>","text/html");let t=e.body.querySelector("template").content;o.add(t);return t}}return{normalizeElement:e,normalizeParent:r}}();return{morph:t,defaults:n}}();
  if (!global.Idiomorph) global.Idiomorph = Idiomorph; // for ux-motion and the reload of a dev server

  // The visitor opens and closes these, and no request tells the server. So they stay as they are until the
  // server's own value changes: el -> whether the server painted it open.
  var OPENS = "details, dialog:not([" + MODAL_ATTR + "])";
  var paintedOpen = new WeakMap();
  function noteOpen() {
    qsa(OPENS).forEach(function (el) { if (!paintedOpen.has(el)) paintedOpen.set(el, el.hasAttribute("open")); });
  }

  var NAME = /^[A-Za-z_][\w.:-]*$/; // the parser takes other names too, setAttribute and createElement do not
  var FRAME_LIMITS = /^(sandbox|allow|allowfullscreen|referrerpolicy|credentialless|csp)$/;

  // As nodes, for the names that setAttribute refuses. Returns the names of those that changed.
  function copyAttributes(el, next, which) {
    var gets = attributesOf(next), had = attributesOf(el);
    var gone = Array.from(had).filter(function (a) { return which(a.name) && !gets.getNamedItem(a.name); });
    var fresh = Array.from(gets).filter(function (a) { return which(a.name) && (!had.getNamedItem(a.name) || had.getNamedItem(a.name).value !== a.value); });
    gone.forEach(function (a) { had.removeNamedItem(a.name); });
    fresh.forEach(function (a) { had.setNamedItem(document.importNode(a)); });
    return gone.concat(fresh).map(function (a) { return a.name; });
  }

  // What would be wrong for an element that stays. False: Idiomorph leaves it as it is.
  function beforeMorph(el, next) {
    if (el.nodeType !== 1) return true;
    var tag = nativeRead(global.Element, "localName", el);
    // A script in painted HTML never runs, but one that is changed in the page could.
    if (tag === "script") return el.type === next.type && /json$/i.test(el.type);
    if (tag === "iframe" || tag === "link") {
      // The others hold from the next load on, so what loads comes after them.
      var loads = tag === "link" ? "href" : "src";
      var changed = copyAttributes(el, next, function (name) { return name !== loads; });
      if (tag === "iframe" && next.hasAttribute(loads) && changed.some(function (name) { return FRAME_LIMITS.test(name); })) el.setAttribute(loads, next.getAttribute(loads));
    }
    copyAttributes(el, next, function (name) { return !NAME.test(name); });
    if ((tag === "details" || tag === "dialog") && el.matches(OPENS)) {
      var open = next.hasAttribute("open");
      if (paintedOpen.get(el) === open) next.toggleAttribute("open", el.hasAttribute("open"));
      paintedOpen.set(el, open);
    }
    return true;
  }

  // What Idiomorph reads of an element. In a form a field with such a name answers instead.
  var MEMBERS = /^(attributes|childNodes|contains|firstChild|getAttribute|hasAttribute|insertBefore|matches|moveBefore|nextSibling|nodeType|parentElement|parentNode|previousSibling|querySelectorAll|removeAttribute|removeChild|setAttribute|tagName)$/;
  function hidesMembers(el) {
    if (!isForm(el)) return false;
    return Array.from(nativeRead(global.HTMLFormElement, "elements", el))
      .concat(Array.from(Element.prototype.querySelectorAll.call(el, "img, input[type=image]")))
      .some(function (field) { return MEMBERS.test(field.getAttribute("name")) || MEMBERS.test(field.id); });
  }

  // Ids that Idiomorph cannot use: with a quote or a backslash it finds no element, or another one. And an element
  // that is new and has an id in it that the page has already comes from createElement: that makes no svg, and
  // refuses some names that the parser takes. So the way to an id in an svg has to be the old one.
  function unusable(el, target) {
    if (/["\\\n\r\f]/.test(el.id)) return true;
    function way(from) {
      for (var names = [], at = from; at && at.closest("svg, math"); at = nativeRead(global.Node, "parentElement", at)) names.push(at.localName);
      return names.join();
    }
    return !!el.closest("svg, math") && way(el) !== way(qs('[id="' + el.id + '"]', target));
  }

  // What a form, or a control without one, stands for, as in belongsTo. By name: `next` is not in the page yet.
  // With `outer`, the elements with a form attribute, all of `el` counts and what belongs to it from outside.
  function recordOf(el, outer) {
    var nth = {}, all = [el];
    if (outer) all = all.concat(qsa("input, textarea, select, [data-channel-action]", el), outer.filter(function (f) {
      return !!el.id && f.getAttribute("form") === el.id && !el.contains(f);
    }));
    return {
      actions: all.filter(function (c) { return c.hasAttribute("data-channel-action"); }).map(capKey),
      fields: all.filter(isRecordField).map(function (f) {
        var name = JSON.stringify([f.name, /^(checkbox|radio)$/.test(f.type) && f.value]);
        nth[name] = (nth[name] || 0) + 1;
        return { el: f, name: name + nth[name], painted: String(paintedState(f)).trim() };
      }),
    };
  }

  function sameRecordIn(was, now) {
    if (!sameControls(was, now)) return false;
    if (was.actions.length && was.actions.every(hasArgs)) return true;
    return was.fields.every(function (f) {
      return now.fields.some(function (g) {
        return g.name === f.name && (g.painted === f.painted || (!!answerTo && g.painted === answerTo.live[fieldKey(f.el)]));
      });
    });
  }

  var BEGINS = "form, input, textarea, select, button, a[href], [data-channel-action]"; // what a visitor can begin something with
  function formAround(el) {
    return (!isForm(el) && el.form) || Element.prototype.closest.call(el, "form");
  }

  // Which field, button or link it is, and where it goes. Text types are one: a shown password is type=text.
  function sortOf(el) {
    var all = attributesOf(el);
    function at(name) { var a = all.getNamedItem(name); return a && a.value; }
    var type = String(at("type")).toLowerCase().replace(/^(null|password|email|search|tel|url)$/, "text");
    var says = el.localName === "button" || /^(checkbox|radio|button|submit|image|reset)$/.test(type) ? at("value") : null;
    return JSON.stringify([type, says, at("name"), at("form"), at("action"), at("formaction"), at("href")]);
  }

  // What a visitor can begin something with is a new element if it is another one, or stands for another record: a
  // press that began on the old one, its open picker, a chosen file and a text that waits for its delay all go
  // with that. In doubt it is a new one. Returns what Idiomorph asks before it changes `el` to be like `next`.
  function replacer(target, painted, replaced) {
    var forms = new Map(); // element -> its form before the paint
    var stays = new Map(); // form -> what is painted for it
    var records = new Map(); // form -> its record before the paint
    var around = isForm(target) ? null : formAround(target);
    var outer = qsa("[form]", target), outerNext = qsa("[form]", painted);
    [target].concat(qsa(BEGINS, target)).forEach(function (el) {
      if (el.matches(BEGINS)) forms.set(el, formAround(el));
      if (isForm(el) || (el === target && around)) records.set(el, recordOf(el, outer));
    });
    function same(el, next) {
      if (el === target && around) {
        if (!sameRecordIn(records.get(el), recordOf(next, outerNext))) return false;
        stays.set(around, null); // the painted part has no form of its own
      }
      if (el.nodeType !== 1 || next.nodeType !== 1 || !(el.matches(BEGINS) || next.matches(BEGINS))) return true;
      if (sortOf(el) !== sortOf(next)) return false;
      if (el.hasAttribute("data-channel-action") || next.hasAttribute("data-channel-action")) {
        if (capKey(el) !== capKey(next) || (!isForm(el) && !sameRecordIn(recordOf(el), recordOf(next)))) return false;
      }
      if (isForm(el)) {
        // One that Idiomorph made for this paint has no record and is still empty.
        if (records.has(el) && !sameRecordIn(records.get(el), recordOf(next, outerNext))) return false;
        stays.set(el, next);
        return true;
      }
      var form = forms.has(el) ? forms.get(el) : formAround(el);
      return el.hasAttribute("form") || (form ? stays.has(form) && stays.get(form) === formAround(next) : !formAround(next));
    }
    return function (el, next) {
      if (same(el, next)) return beforeMorph(el, next);
      var fresh = document.importNode(next, true);
      Element.prototype.before.call(el, fresh); // the old one goes at the end, as Idiomorph goes on from its place
      replaced.push({ el: el, fresh: fresh });
      return false;
    };
  }

  // A call that still waits reads its component and its target from the parents of its control. If the paint takes
  // that out of the page, it gets empty copies of them. Returns what to do after the paint.
  function keepPlaces(target) {
    var held = Object.keys(signalPending).map(function (key) { return signalPending[key].ctrl; });
    Object.keys(signalInFlight).forEach(function (key) {
      var h = signalInFlight[key];
      held.push(h.ctrl, h.next && h.next.ctrl);
      h.waiting.forEach(function (item) { held.push(item.ctrl); });
    });
    if (signalState) held.push(signalState.longEl);
    function parent(el) { return nativeRead(global.Node, "parentNode", el); }
    var places = held.filter(function (el) { return el && Node.prototype.contains.call(target, el); }).map(function (el) {
      for (var up = [el]; el !== target; up.push(el)) el = parent(el);
      return up;
    });
    return function () {
      places.forEach(function (up) {
        if (up[0].isConnected) return;
        for (var top = up.shift(); up.length && parent(top) === up[0];) top = up.shift();
        up.forEach(function (el) {
          var shell = Node.prototype.cloneNode.call(el, false);
          shell.append(top);
          top = shell;
        });
      });
    };
  }

  // A press on a label, or on a button outside of its form, reaches the new one too. So these are new as well.
  function replaceAround(replaced) {
    if (!replaced.length) return;
    var fresh = new Set(replaced.map(function (r) { return r.fresh; }));
    var around = qsa("label").filter(function (label) {
      for (var at = label.control; at; at = nativeRead(global.Node, "parentNode", at)) if (fresh.has(at)) return true;
      return false;
    });
    fresh.forEach(function (form) {
      if (isForm(form)) around = around.concat(formFields(form).filter(function (f) { return !Node.prototype.contains.call(form, f); }));
    });
    around.forEach(function (el) {
      var copy = el.cloneNode(true);
      if (/^(INPUT|TEXTAREA|SELECT)$/.test(copy.tagName)) setFieldState(copy, copy.type === "file" ? "" : paintedState(copy)); // a copy has the typed text
      el.replaceWith(copy);
    });
  }

  function morph(target, next) {
    if (hidesMembers(target) || hidesMembers(next)) { Element.prototype.replaceWith.call(target, next); return; }
    var putBack = keepPlaces(target);
    var mark = "data-ux-" + Math.random().toString(36).slice(2); // nobody else can have painted it
    // A form that hides members is a new one with each paint: it is not there while Idiomorph works.
    qsa("form", target).filter(hidesMembers).forEach(function (form) { Element.prototype.remove.call(form); });
    var forms = qsa("form", next).filter(hidesMembers);
    forms.forEach(function (form, i) {
      var place = document.createElement("ux-form");
      place.setAttribute(mark, i);
      Element.prototype.replaceWith.call(form, place);
    });
    // Without their id these are new too. They get it back below.
    var odd = [next].concat(qsa("*", next)).filter(function (el) { return !NAME.test(el.localName); });
    var hidden = [next].concat(qsa("[id]", next)).filter(function (el) {
      return el.hasAttribute("id") && (unusable(el, target) || odd.some(function (o) { return o.contains(el); }));
    });
    var ids = hidden.map(function (el) { return el.id; });
    hidden.forEach(function (el, i) { el.removeAttribute("id"); el.setAttribute(mark, i); });
    var replaced = [];
    try {
      // The focus is given back here, for all fields.
      Idiomorph.morph(target, next, { restoreFocus: false, callbacks: { beforeNodeMorphed: replacer(target, next, replaced) } });
    } finally {
      replaced.forEach(function (r) { Element.prototype.remove.call(r.el); });
      putBack();
      replaceAround(replaced);
      qsa("[" + mark + "]").forEach(function (el) {
        var i = el.getAttribute(mark);
        if (el.localName === "ux-form") { el.replaceWith(forms[i]); return; }
        el.removeAttribute(mark);
        el.setAttribute("id", ids[i]);
      });
    }
  }

  // Rows are matched by id, and without one by their place: then a row that goes takes its state from the next one.
  var warnedRows = {};
  function warnRows(root, targetSel) {
    if (warnedRows[targetSel]) return;
    // The time to find the old row for each new one grows with the square of their number.
    var many = qsa("*", root).filter(function (el) {
      var rows = Array.from(el.children || []).filter(function (row) { return !row.hasAttribute("id") && row.tagName === el.firstElementChild.tagName; });
      return rows.length >= 200;
    })[0];
    if (many) {
      console.warn("[ux-channel] a long list without ids in " + targetSel + " is slow to paint. Give each row the id of its record.", many);
      warnedRows[targetSel] = true;
      return;
    }
    var CONTROL = "input[name], textarea[name], select[name], [data-channel-action]";
    function kind(el) {
      return [el.getAttribute("name"), el.getAttribute("data-channel-action"), /^(radio|checkbox)$/.test(el.type) && el.value].join();
    }
    qsa(CONTROL, root).some(function (ctrl) {
      for (var row = ctrl.parentElement; row && row !== root; row = row.parentElement) {
        var other = row.nextElementSibling;
        if (!other || other.tagName !== row.tagName || row.hasAttribute("id") || other.hasAttribute("id")) continue;
        if (!qsa(CONTROL, other).some(function (el) { return kind(el) === kind(ctrl); })) continue;
        console.warn("[ux-channel] rows without an id in " + targetSel + ": when one goes, its state can end up at another. Give each row the id of its record.", row);
        return warnedRows[targetSel] = true;
      }
    });
  }

  function morphInto(target, targetSel, html, inWidget) {
    var focusSnap = inWidget ? null : snapshotFocus();
    var keepSnap = snapshotKeepValues(target);
    var editSnap = snapshotEdits(target);
    var tpl = document.createElement("template");
    tpl.innerHTML = String(html).trim();
    var next = tpl.content.firstElementChild;
    if (!next) {
      var checked = guardedHtml(html, target, targetSel);
      if (checked === null) return false;
      target.innerHTML = checked;
      restoreEdits(target, editSnap);
      restoreFocus(focusSnap);
      return target;
    }
    // ch.refresh often leaves these out. Without them the next op would not find the element.
    ["data-channel-id", "id"].forEach(function (name) {
      var value = Element.prototype.getAttribute.call(target, name);
      if (value && !Element.prototype.hasAttribute.call(next, name) && !Element.prototype.querySelector.call(next, having(name, value))) {
        Element.prototype.setAttribute.call(next, name, value);
      }
    });
    // Reason: a throw while restoring kept values only warns. It does not
    // replace a morph error, and it does not create an op error when the
    // morph succeeded.
    try {
      morph(target, next);
    } finally {
      try {
        var root = nativeRead(global.Node, "parentNode", target) ? target : qs(targetSel); // another tag is another element
        if (root) {
          paintedAnew(root);
          restoreKeepValues(root, keepSnap);
          restoreEdits(root, editSnap);
        }
      } catch (re) {
        keepFailure(re);
      }
    }
    if (isDev()) warnRows(next, targetSel);
    restoreFocus(focusSnap);
    reaperBridges();
    return qs(targetSel) || next;
  }

  function applySwap(targetSel, html, mode) {
    var target = qs(targetSel);
    if (!target) return;
    mode = mode || "outerHTML";
    if (mode === "innerHTML") {
      var checked = guardedHtml(html, target, targetSel);
      if (checked === null) return false;
      aroundWidgets(target, function (root) {
        var editSnap = snapshotEdits(root);
        root.innerHTML = checked;
        restoreEdits(root, editSnap);
      });
      reaperBridges();
      return;
    }
    if (mode === "outerHTML") return applyMorph(targetSel, html);
    if (mode === "delete") { Element.prototype.remove.call(target); reaperBridges(); return; }
    if (mode === "none") return;
    var into = mode === "beforebegin" || mode === "afterend" ? nativeRead(global.Node, "parentElement", target) : target;
    // insertAdjacentHTML parses for a body when it inserts into <html>.
    if (into && nativeRead(global.Element, "localName", into) === "html") into = document.createElement("body");
    var checkedBeside = guardedHtml(html, into, targetSel);
    if (checkedBeside === null) return false;
    target.insertAdjacentHTML(mode, checkedBeside);
    reaperBridges();
  }

  function reaperBridges() {
    if (!global.uxBridge || !global.uxBridge.instances) return;
    var inst = global.uxBridge.instances;
    Object.keys(inst).forEach(function (id) {
      var host = qs(having("data-channel-bridge-id", id));
      if (!host) {
        if (global.uxBridge.apply) {
          global.uxBridge.apply({ op: "bridge.destroy", id: id });
        }
      }
    });
  }

  function setByPath(obj, path, value) {
    var parts = String(path).split(".");
    if (parts.some(function (part) { return /^(__proto__|constructor|prototype)$/.test(part); })) {
      throw new Error("signal path refused: " + path); // it leads out of the signals
    }
    var cur = obj;
    for (var i = 0; i < parts.length - 1; i++) {
      if (!cur[parts[i]] || typeof cur[parts[i]] !== "object") cur[parts[i]] = {};
      cur = cur[parts[i]];
    }
    cur[parts[parts.length - 1]] = value;
  }

  function safeHref(href) {
    if (!href || typeof href !== "string") return null;
    if (href.indexOf("\\") !== -1) return null;
    if (!safeHref._catC) {
      var parts = "0-1f,7f-9f,ad,378-379,380-383,38b,38d,3a2,530,557-558,58b-58c,590,5c8-5cf,5eb-5ee,5f5-605,61c,6dd,70e-70f,74b-74c,7b2-7bf,7fb-7fc,82e-82f,83f,85c-85d,85f,86b-86f,88f-897,8e2,984,98d-98e,991-992,9a9,9b1,9b3-9b5,9ba-9bb,9c5-9c6,9c9-9ca,9cf-9d6,9d8-9db,9de,9e4-9e5,9ff-a00,a04,a0b-a0e,a11-a12,a29,a31,a34,a37,a3a-a3b,a3d,a43-a46,a49-a4a,a4e-a50,a52-a58,a5d,a5f-a65,a77-a80,a84,a8e,a92,aa9,ab1,ab4,aba-abb,ac6,aca,ace-acf,ad1-adf,ae4-ae5,af2-af8,b00,b04,b0d-b0e,b11-b12,b29,b31,b34,b3a-b3b,b45-b46,b49-b4a,b4e-b54,b58-b5b,b5e,b64-b65,b78-b81,b84,b8b-b8d,b91,b96-b98,b9b,b9d,ba0-ba2,ba5-ba7,bab-bad,bba-bbd,bc3-bc5,bc9,bce-bcf,bd1-bd6,bd8-be5,bfb-bff,c0d,c11,c29,c3a-c3b,c45,c49,c4e-c54,c57,c5b-c5c,c5e-c5f,c64-c65,c70-c76,c8d,c91,ca9,cb4,cba-cbb,cc5,cc9,cce-cd4,cd7-cdc,cdf,ce4-ce5,cf0,cf4-cff,d0d,d11,d45,d49,d50-d53,d64-d65,d80,d84,d97-d99,db2,dbc,dbe-dbf,dc7-dc9,dcb-dce,dd5,dd7,de0-de5,df0-df1,df5-e00,e3b-e3e,e5c-e80,e83,e85,e8b,ea4,ea6,ebe-ebf,ec5,ec7,ecf,eda-edb,ee0-eff,f48,f6d-f70,f98,fbd,fcd,fdb-fff,10c6,10c8-10cc,10ce-10cf,1249,124e-124f,1257,1259,125e-125f,1289,128e-128f,12b1,12b6-12b7,12bf,12c1,12c6-12c7,12d7,1311,1316-1317,135b-135c,137d-137f,139a-139f,13f6-13f7,13fe-13ff,169d-169f,16f9-16ff,1716-171e,1737-173f,1754-175f,176d,1771,1774-177f,17de-17df,17ea-17ef,17fa-17ff,180e,181a-181f,1879-187f,18ab-18af,18f6-18ff,191f,192c-192f,193c-193f,1941-1943,196e-196f,1975-197f,19ac-19af,19ca-19cf,19db-19dd,1a1c-1a1d,1a5f,1a7d-1a7e,1a8a-1a8f,1a9a-1a9f,1aae-1aaf,1acf-1aff,1b4d-1b4f,1b7f,1bf4-1bfb,1c38-1c3a,1c4a-1c4c,1c89-1c8f,1cbb-1cbc,1cc8-1ccf,1cfb-1cff,1f16-1f17,1f1e-1f1f,1f46-1f47,1f4e-1f4f,1f58,1f5a,1f5c,1f5e,1f7e-1f7f,1fb5,1fc5,1fd4-1fd5,1fdc,1ff0-1ff1,1ff5,1fff,200b-200f,202a-202e,2060-206f,2072-2073,208f,209d-209f,20c1-20cf,20f1-20ff,218c-218f,2427-243f,244b-245f,2b74-2b75,2b96,2cf4-2cf8,2d26,2d28-2d2c,2d2e-2d2f,2d68-2d6e,2d71-2d7e,2d97-2d9f,2da7,2daf,2db7,2dbf,2dc7,2dcf,2dd7,2ddf,2e5e-2e7f,2e9a,2ef4-2eff,2fd6-2fef,2ffc-2fff,3040,3097-3098,3100-3104,3130,318f,31e4-31ef,321f,a48d-a48f,a4c7-a4cf,a62c-a63f,a6f8-a6ff,a7cb-a7cf,a7d2,a7d4,a7da-a7f1,a82d-a82f,a83a-a83f,a878-a87f,a8c6-a8cd,a8da-a8df,a954-a95e,a97d-a97f,a9ce,a9da-a9dd,a9ff,aa37-aa3f,aa4e-aa4f,aa5a-aa5b,aac3-aada,aaf7-ab00,ab07-ab08,ab0f-ab10,ab17-ab1f,ab27,ab2f,ab6c-ab6f,abee-abef,abfa-abff,d7a4-d7af,d7c7-d7ca,d7fc-f8ff,fa6e-fa6f,fada-faff,fb07-fb12,fb18-fb1c,fb37,fb3d,fb3f,fb42,fb45,fbc3-fbd2,fd90-fd91,fdc8-fdce,fdd0-fdef,fe1a-fe1f,fe53,fe67,fe6c-fe6f,fe75,fefd-ff00,ffbf-ffc1,ffc8-ffc9,ffd0-ffd1,ffd8-ffd9,ffdd-ffdf,ffe7,ffef-fffb,fffe-ffff,1000c,10027,1003b,1003e,1004e-1004f,1005e-1007f,100fb-100ff,10103-10106,10134-10136,1018f,1019d-1019f,101a1-101cf,101fe-1027f,1029d-1029f,102d1-102df,102fc-102ff,10324-1032c,1034b-1034f,1037b-1037f,1039e,103c4-103c7,103d6-103ff,1049e-1049f,104aa-104af,104d4-104d7,104fc-104ff,10528-1052f,10564-1056e,1057b,1058b,10593,10596,105a2,105b2,105ba,105bd-105ff,10737-1073f,10756-1075f,10768-1077f,10786,107b1,107bb-107ff,10806-10807,10809,10836,10839-1083b,1083d-1083e,10856,1089f-108a6,108b0-108df,108f3,108f6-108fa,1091c-1091e,1093a-1093e,10940-1097f,109b8-109bb,109d0-109d1,10a04,10a07-10a0b,10a14,10a18,10a36-10a37,10a3b-10a3e,10a49-10a4f,10a59-10a5f,10aa0-10abf,10ae7-10aea,10af7-10aff,10b36-10b38,10b56-10b57,10b73-10b77,10b92-10b98,10b9d-10ba8,10bb0-10bff,10c49-10c7f,10cb3-10cbf,10cf3-10cf9,10d28-10d2f,10d3a-10e5f,10e7f,10eaa,10eae-10eaf,10eb2-10efc,10f28-10f2f,10f5a-10f6f,10f8a-10faf,10fcc-10fdf,10ff7-10fff,1104e-11051,11076-1107e,110bd,110c3-110cf,110e9-110ef,110fa-110ff,11135,11148-1114f,11177-1117f,111e0,111f5-111ff,11212,11242-1127f,11287,11289,1128e,1129e,112aa-112af,112eb-112ef,112fa-112ff,11304,1130d-1130e,11311-11312,11329,11331,11334,1133a,11345-11346,11349-1134a,1134e-1134f,11351-11356,11358-1135c,11364-11365,1136d-1136f,11375-113ff,1145c,11462-1147f,114c8-114cf,114da-1157f,115b6-115b7,115de-115ff,11645-1164f,1165a-1165f,1166d-1167f,116ba-116bf,116ca-116ff,1171b-1171c,1172c-1172f,11747-117ff,1183c-1189f,118f3-118fe,11907-11908,1190a-1190b,11914,11917,11936,11939-1193a,11947-1194f,1195a-1199f,119a8-119a9,119d8-119d9,119e5-119ff,11a48-11a4f,11aa3-11aaf,11af9-11aff,11b0a-11bff,11c09,11c37,11c46-11c4f,11c6d-11c6f,11c90-11c91,11ca8,11cb7-11cff,11d07,11d0a,11d37-11d39,11d3b,11d3e,11d48-11d4f,11d5a-11d5f,11d66,11d69,11d8f,11d92,11d99-11d9f,11daa-11edf,11ef9-11eff,11f11,11f3b-11f3d,11f5a-11faf,11fb1-11fbf,11ff2-11ffe,1239a-123ff,1246f,12475-1247f,12544-12f8f,12ff3-12fff,13430-1343f,13456-143ff,14647-167ff,16a39-16a3f,16a5f,16a6a-16a6d,16abf,16aca-16acf,16aee-16aef,16af6-16aff,16b46-16b4f,16b5a,16b62,16b78-16b7c,16b90-16e3f,16e9b-16eff,16f4b-16f4e,16f88-16f8e,16fa0-16fdf,16fe5-16fef,16ff2-16fff,187f8-187ff,18cd6-18cff,18d09-1afef,1aff4,1affc,1afff,1b123-1b131,1b133-1b14f,1b153-1b154,1b156-1b163,1b168-1b16f,1b2fc-1bbff,1bc6b-1bc6f,1bc7d-1bc7f,1bc89-1bc8f,1bc9a-1bc9b,1bca0-1ceff,1cf2e-1cf2f,1cf47-1cf4f,1cfc4-1cfff,1d0f6-1d0ff,1d127-1d128,1d173-1d17a,1d1eb-1d1ff,1d246-1d2bf,1d2d4-1d2df,1d2f4-1d2ff,1d357-1d35f,1d379-1d3ff,1d455,1d49d,1d4a0-1d4a1,1d4a3-1d4a4,1d4a7-1d4a8,1d4ad,1d4ba,1d4bc,1d4c4,1d506,1d50b-1d50c,1d515,1d51d,1d53a,1d53f,1d545,1d547-1d549,1d551,1d6a6-1d6a7,1d7cc-1d7cd,1da8c-1da9a,1daa0,1dab0-1deff,1df1f-1df24,1df2b-1dfff,1e007,1e019-1e01a,1e022,1e025,1e02b-1e02f,1e06e-1e08e,1e090-1e0ff,1e12d-1e12f,1e13e-1e13f,1e14a-1e14d,1e150-1e28f,1e2af-1e2bf,1e2fa-1e2fe,1e300-1e4cf,1e4fa-1e7df,1e7e7,1e7ec,1e7ef,1e7ff,1e8c5-1e8c6,1e8d7-1e8ff,1e94c-1e94f,1e95a-1e95d,1e960-1ec70,1ecb5-1ed00,1ed3e-1edff,1ee04,1ee20,1ee23,1ee25-1ee26,1ee28,1ee33,1ee38,1ee3a,1ee3c-1ee41,1ee43-1ee46,1ee48,1ee4a,1ee4c,1ee50,1ee53,1ee55-1ee56,1ee58,1ee5a,1ee5c,1ee5e,1ee60,1ee63,1ee65-1ee66,1ee6b,1ee73,1ee78,1ee7d,1ee7f,1ee8a,1ee9c-1eea0,1eea4,1eeaa,1eebc-1eeef,1eef2-1efff,1f02c-1f02f,1f094-1f09f,1f0af-1f0b0,1f0c0,1f0d0,1f0f6-1f0ff,1f1ae-1f1e5,1f203-1f20f,1f23c-1f23f,1f249-1f24f,1f252-1f25f,1f266-1f2ff,1f6d8-1f6db,1f6ed-1f6ef,1f6fd-1f6ff,1f777-1f77a,1f7da-1f7df,1f7ec-1f7ef,1f7f1-1f7ff,1f80c-1f80f,1f848-1f84f,1f85a-1f85f,1f888-1f88f,1f8ae-1f8af,1f8b2-1f8ff,1fa54-1fa5f,1fa6e-1fa6f,1fa7d-1fa7f,1fa89-1fa8f,1fabe,1fac6-1facd,1fadc-1fadf,1fae9-1faef,1faf9-1faff,1fb93,1fbcb-1fbef,1fbfa-1ffff,2a6e0-2a6ff,2b73a-2b73f,2b81e-2b81f,2cea2-2ceaf,2ebe1-2f7ff,2fa1e-2ffff,3134b-3134f,323b0-e00ff,e01f0-10ffff".split(",");
      var ranges = [];
      var ri;
      var part;
      var dash;
      var one;
      for (ri = 0; ri < parts.length; ri++) {
        part = parts[ri];
        dash = part.indexOf("-");
        if (dash < 0) {
          one = parseInt(part, 16);
          ranges.push([one, one]);
        } else {
          ranges.push([parseInt(part.slice(0, dash), 16), parseInt(part.slice(dash + 1), 16)]);
        }
      }
      safeHref._catC = ranges;
    }
    var catC = safeHref._catC;
    function inCatC(cp) {
      var lo = 0;
      var hi = catC.length - 1;
      var mid;
      var span;
      while (lo <= hi) {
        mid = (lo + hi) >> 1;
        span = catC[mid];
        if (cp < span[0]) hi = mid - 1;
        else if (cp > span[1]) lo = mid + 1;
        else return true;
      }
      return false;
    }
    var n = 0;
    var cp;
    while (n < href.length) {
      cp = href.codePointAt(n);
      if (inCatC(cp)) return null;
      n += cp > 65535 ? 2 : 1;
    }
    var h = href.trim();
    if (!h || h.indexOf("//") === 0) return null;
    var path = h.split("?")[0].split("#")[0];
    if (path.indexOf(":") !== -1) {
      var pre = h.split(":")[0];
      var scheme = pre.replace(/[\s\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]/g, "");
      if (scheme !== pre) h = scheme + h.slice(pre.length);
      var lower = h.toLowerCase();
      var schemeL = scheme.toLowerCase();
      if (schemeL === "http" || schemeL === "https") {
        var rest = h.slice(h.indexOf(":"));
        if (rest.slice(0, 3) !== "://") return null;
        var authority = rest.slice(3).split("/")[0].split("?")[0].split("#")[0];
        if (!authority || authority.charAt(0) === "/" || authority.charAt(0) === "@") return null;
      }
      if (schemeL === "javascript" || schemeL === "data" || schemeL === "vbscript" || schemeL === "file") return null;
      if (schemeL !== "http" && schemeL !== "https" && schemeL !== "mailto" && schemeL !== "tel") {
        if (/^[a-z][a-z0-9+.-]*:/.test(lower)) return null;
      }
    }
    return h;
  }

  // Same names as python/src/ux_channel/render/drop_names.json.
  var DROP_CONTENT = ["iframe", "noembed", "noframes", "noscript", "object", "plaintext", "script", "template", "xmp"];
  var DROP_VOID = ["base", "embed", "link", "meta"];
  var DROP_ANIMATE = ["animate", "animatemotion", "animatetransform", "set"];
  var DROP_ANIMATE_NAME = ["href", "xlink:href"];
  var DROP_ANIMATE_URL = ["by", "from", "to", "values"];

  // URL attributes. data-* is not included; only the exact "data" attribute is.
  var URL_ATTRS = {
    action: 1, archive: 1, background: 1, cite: 1, classid: 1, code: 1,
    codebase: 1, data: 1, dynsrc: 1, formaction: 1, href: 1, icon: 1,
    longdesc: 1, lowsrc: 1, manifest: 1, ping: 1, poster: 1, profile: 1,
    src: 1, usemap: 1
  };

  function isUrlAttr(name) {
    var n = String(name == null ? "" : name).replace(/^\s+|\s+$/g, "").toLowerCase();
    if (URL_ATTRS[n]) return true;
    return n.length > 4 && (n.slice(-5) === ":href" || n.slice(-4) === ":src");
  }

  // Same drop list as the server's _event_or_srcdoc: srcdoc, or on* longer than "on".
  function isEventOrSrcdoc(name) {
    var token = String(name == null ? "" : name).replace(/^\s+|\s+$/g, "").toLowerCase();
    if (token === "srcdoc") return true;
    return token.length > 2 && token.indexOf("on") === 0;
  }

  function isSrcTypeAttr(name) {
    var n = String(name == null ? "" : name).replace(/^\s+|\s+$/g, "").toLowerCase();
    return n === "src" || (n.length > 4 && n.slice(-4) === ":src");
  }

  // safeHref blocks these. set_attr keeps them: // on any URL attr, and
  // blob / safe raster image data on src-type attributes only.
  function urlAttrKept(name, value) {
    var h = String(value == null ? "" : value).replace(/^\s+|\s+$/g, "");
    if (h.indexOf("//") === 0) return true;
    if (!isSrcTypeAttr(name)) return false;
    if (/^blob:/i.test(h)) return true;
    return /^data:image\/(png|jpeg|gif|webp|avif)($|[;,])/i.test(h);
  }

  // Second layer. The server already removed on*, srcdoc, and dangerous URLs
  // in both modes. Off mode still carries a <script> tag. If this check
  // cannot run, or a second parse disagrees, the fragment is not inserted.
  // context: the element that the HTML goes into; without one, a template.
  // The same HTML gives other elements in a div, a tbody and an svg, so the
  // check parses it where it will be parsed. Only noscript is still another
  // thing there: elements in this inert document, text in a page that runs
  // scripts. It would never show, so HTML with one is refused.
  // Refused attributes go and the rest stays. null: all of it is refused, and
  // the caller leaves the page as it is. The console gets the names without the
  // values, which may hold a secret. target: where the HTML goes. strict: also
  // without the elements that the server's strict policy drops.
  function guardedHtml(html, context, target, strict) {
    var raw = String(html == null ? "" : html);
    if (!raw) return raw;
    var refused = [];
    var safe = null;
    try {
      safe = checkedHtml(raw, context, refused, strict);
    } catch (eGuard) {
      refused = ["the check cannot run"];
    }
    if (safe === null) console.warn("[ux-channel] blocked unsafe html, nothing painted", target, refused.join(", "));
    else if (refused.length) console.warn("[ux-channel] blocked unsafe " + (strict ? "parts" : "attributes") + " in html", target, refused.join(", "));
    return safe;
  }

  function checkedHtml(raw, context, refused, strict) {
    if (hasNoscript(raw, refused)) return null;
    var root = guardRoot(raw, context);
    if (strict) stripStrict(root, refused);
    stripRefusedAttrs(root, refused);
    if (treeHasRefused(root)) return null;
    if (!refused.length) return raw;
    var cleaned = nativeRead(global.Element, "innerHTML", root);
    // The page parses this text, not raw.
    if (hasNoscript(cleaned, refused)) return null;
    var again = guardRoot(cleaned, context);
    if (strict && stripStrict(again, refused)) return null;
    return treeHasRefused(again) ? null : cleaned;
  }

  // HTML that comes as data, such as the props of a widget: the server's policy has not seen it.
  function strictHtml(html, context) {
    return guardedHtml(html, context, "of a widget", true);
  }

  // True if there was something to take out.
  function stripStrict(root, refused) {
    var before = refused.length;
    elementList(root).forEach(function (el) {
      var tag = nativeRead(global.Element, "localName", el).toLowerCase();
      if ([].concat(DROP_CONTENT, DROP_VOID, DROP_ANIMATE).indexOf(tag) !== -1 || (tag === "style" && styleRefused(el))) {
        refused.push(tag);
        global.Element.prototype.remove.call(el);
        return;
      }
      ["name", "id"].forEach(function (name) {
        if (!hidesMember(tag, global.Element.prototype.getAttribute.call(el, name))) return;
        refused.push(tag + " " + name);
        global.Element.prototype.removeAttribute.call(el, name);
      });
    });
    return refused.length > before;
  }

  // As _style_refused of the server.
  function styleRefused(el) {
    return nativeRead(global.Element, "namespaceURI", el) !== "http://www.w3.org/1999/xhtml"
      || /<[a-z\/!?]/i.test(nativeRead(global.Node, "textContent", el));
  }

  // A form or an image answers for its name on document, a field on its form. Ours read methods and camelCase there.
  function hidesMember(tag, value) {
    if (!value) return false;
    return ((tag === "form" || tag === "img") && value in global.Document.prototype)
      || (/^closest$|[a-z][A-Z]/.test(value) && value in global.HTMLFormElement.prototype);
  }

  function hasNoscript(html, refused) {
    var found = /<noscript[\s\/>]/i.test(html);
    if (found) refused.push("noscript");
    return found;
  }

  function guardRoot(raw, context) {
    // A document of its own: nothing loads and no handler fires.
    var doc = new DOMParser().parseFromString("<!doctype html>", "text/html");
    var root = context ? doc.importNode(context, false) : doc.createElement("template");
    root.innerHTML = raw;
    return root;
  }

  // For what the guard reads of an element: the getter of the class. A form
  // answers with a field of its own first, if one has the name of the property.
  function nativeRead(type, name, node) {
    return Object.getOwnPropertyDescriptor(type.prototype, name).get.call(node);
  }

  function attributesOf(el) {
    return nativeRead(global.Element, "attributes", el);
  }

  // What the HTML made, also inside a template, which keeps its elements
  // apart. The root is a stand-in and is not judged.
  function elementList(root) {
    var list = [];
    (function add(node) {
      if (node instanceof global.HTMLTemplateElement) node = node.content;
      var type = node instanceof global.DocumentFragment ? global.DocumentFragment : global.Element;
      type.prototype.querySelectorAll.call(node, "*").forEach(function (el) {
        list.push(el);
        if (el instanceof global.HTMLTemplateElement) add(el);
      });
    })(root);
    return list;
  }

  function stripRefusedAttrs(root, refused) {
    var all = elementList(root);
    var i;
    var el;
    var attrs;
    var names;
    var n;
    var name;
    for (i = 0; i < all.length; i++) {
      el = all[i];
      attrs = attributesOf(el);
      names = [];
      for (n = 0; n < attrs.length; n++) names.push(attrs[n].name);
      for (n = 0; n < names.length; n++) {
        name = names[n];
        // The attribute node, not getAttribute. A throwing getter is how a
        // keep-value field is skipped, and it must not blank the fragment.
        var attrValue = null;
        var ai;
        for (ai = 0; ai < attrs.length; ai++) {
          if (attrs[ai].name === name) {
            attrValue = attrs[ai].value;
            break;
          }
        }
        if (isEventOrSrcdoc(name) || dangerousUrlValue(name, attrValue, nativeRead(global.Element, "tagName", el))) {
          global.Element.prototype.removeAttribute.call(el, name);
          var what = nativeRead(global.Element, "localName", el) + " " + name;
          if (refused.indexOf(what) === -1) refused.push(what);
        }
      }
    }
  }

  function treeHasRefused(root) {
    var all = elementList(root);
    var i;
    var el;
    var attrs;
    var a;
    var attr;
    for (i = 0; i < all.length; i++) {
      el = all[i];
      attrs = attributesOf(el);
      for (a = 0; a < attrs.length; a++) {
        attr = attrs[a];
        if (isEventOrSrcdoc(attr.name) || dangerousUrlValue(attr.name, attr.value, nativeRead(global.Element, "tagName", el))) {
          return true;
        }
      }
    }
    return false;
  }

  function hrefHasControl(raw) {
    var i = 0;
    var cp;
    while (i < raw.length) {
      cp = raw.codePointAt(i);
      i += cp > 65535 ? 2 : 1;
      if (cp < 32 || (cp >= 127 && cp <= 159)) return true;
    }
    return false;
  }

  function dangerousUrlValue(name, value, tag) {
    var raw = String(value == null ? "" : value);
    if (!raw) return false;
    var isUrl = isUrlAttr(name);
    // These hold a URL among other things, so it can be anywhere in the value.
    var holdsUrl = /^(image)?srcset$/i.test(name) || /^(meta|animate\w*|set)$/i.test(tag);
    if (!isUrl && !holdsUrl) return false;
    if (isUrl && hrefHasControl(raw)) return true;
    var decoded = decodeUrlEntities(raw);
    var flat = "";
    var i = 0;
    var cp;
    while (i < decoded.length) {
      cp = decoded.codePointAt(i);
      i += cp > 65535 ? 2 : 1;
      if (cp <= 32 || (cp >= 127 && cp <= 159)) continue;
      flat += String.fromCodePoint(cp);
    }
    var low = flat.toLowerCase();
    if (isUrl && !holdsUrl) return /^(javascript:|vbscript:|data:text\/html)/.test(low);
    return /javascript:|vbscript:|data:text\/html/.test(low);
  }

  function decodeUrlEntities(s) {
    return String(s).replace(
      /&(#x[0-9a-f]+|#\d+|colon|tab|newline|amp);?/gi,
      function (all, body) {
        var low = body.toLowerCase();
        var cp;
        if (low.charAt(0) === "#") {
          var hex = low.charAt(1) === "x";
          cp = parseInt(hex ? low.slice(2) : low.slice(1), hex ? 16 : 10);
          if (!isFinite(cp) || cp < 0 || cp > 0x10ffff) return all;
          try { return String.fromCodePoint(cp); } catch (eEnt) { return all; }
        }
        if (low === "colon") return ":";
        if (low === "tab") return "\t";
        if (low === "newline") return "\n";
        if (low === "amp") return "&";
        return all;
      }
    );
  }

  // On these a word for "off" has a meaning. On any other attribute, being there is what counts.
  // true_false_words of ux-dom has the same list.
  var TRUE_FALSE = /^(aria-.*|data-.*|contenteditable|draggable|focusable|spellcheck|writingsuggestions|hx-(boost|history|push-url|replace-url|validate))$/i;
  var ON_OFF = /^auto(capitalize|complete|correct)$/i;

  function booleanAttr(name, on) {
    if (TRUE_FALSE.test(name)) return String(on);
    if (ON_OFF.test(name)) return on ? "on" : "off";
    if (/^translate$/i.test(name)) return on ? "yes" : "no";
    return on ? "" : null;
  }

  function applyOp(op) {
    if (!op || !op.op) return;
    if (renewal && op.target) touched.push(op.target);
    switch (op.op) {
      case "morph":
      case "swap":
        if ((op.op === "morph" ? applyMorph(op.target, op.html) : applySwap(op.target, op.html, op.swap)) === false) {
          throw new Error("unsafe html refused");
        }
        noteOpen();
        break;
      case "remove":
        var rm = qs(op.target); if (rm) { Element.prototype.remove.call(rm); reaperBridges(); }
        break;
      case "set_text":
        var te = qs(op.target); if (te) te.textContent = op.text; break;
      case "set_attr":
        var ae = qs(op.target);
        if (ae && op.attrs) {
          if ("checked" in op.attrs || "selected" in op.attrs) paintedAnew(ae.closest("select") || ae);
          var written = [];
          Object.keys(op.attrs).forEach(function (k) {
            var v = op.attrs[k];
            if (isEventOrSrcdoc(k)) {
              console.warn("[ux-channel] blocked unsafe set_attr", k, v);
              return;
            }
            if (typeof v === "boolean") v = booleanAttr(k, v);
            if (v === null || v === undefined) {
              ae.removeAttribute(k);
              written.push(k);
              return;
            }
            // Dict and list values are refused. String(object) is
            // "[object Object]" and would not match the server.
            if (typeof v === "object") {
              console.warn("[ux-channel] blocked unsafe set_attr", k, v);
              return;
            }
            if (isUrlAttr(k)) {
              var raw = typeof v === "string" ? v : String(v);
              var forms = [];
              var current = raw;
              var blocked = false;
              var pass;
              for (pass = 0; pass < 3; pass++) {
                if (forms.indexOf(current) !== -1) break;
                forms.push(current);
                if (urlAttrKept(k, current)) {
                  blocked = false;
                  break;
                }
                if (!safeHref(current) && String(current).replace(/^\s+|\s+$/g, "")) {
                  blocked = true;
                }
                var decoded = decodeUrlEntities(current);
                if (decoded === current) break;
                current = decoded;
              }
              if (blocked) {
                console.warn("[ux-channel] blocked unsafe set_attr", k, raw);
                return;
              }
              var normalized = safeHref(raw);
              ae.setAttribute(k, normalized || raw);
              written.push(k);
              return;
            }
            ae.setAttribute(k, v);
            written.push(k);
          });
          if (global.uxBridge && global.uxBridge.note) global.uxBridge.note(ae, written);
        }
        break;
      case "clear_errors":
        var root = op.target ? qs(op.target) : document;
        if (root) {
          qsa("[data-channel-error]", root).forEach(function (n) { n.textContent = ""; n.hidden = true; });
        }
        break;
      case "toast": toast(op.message || "", op.level || "info", op.duration_ms); break;
      case "navigate":
        var nh = safeHref(op.href);
        if (!nh) { console.warn("[ux-channel] blocked unsafe navigate", op.href); break; }
        if (op.replace) location.replace(nh); else location.href = nh;
        break;
      case "reload": location.reload(); break;
      case "refresh":
        // A push or a timer that asks for the page could go on for ever.
        if (!answering) { console.warn("[ux-channel] refresh works only in the answer to an action"); break; }
        [].concat(op.targets || []).forEach(function (target) { stale.push({ target: String(target), sent: answerTo, tries: 0 }); });
        break;
      case "push_url":
        var ph = safeHref(op.href);
        if (!ph) { console.warn("[ux-channel] blocked unsafe push_url", op.href); break; }
        if (op.replace) history.replaceState(null, "", ph);
        else history.pushState(null, "", ph);
        break;
      case "focus":
        var fe = qs(op.target);
        if (fe && fe.focus) { fe.focus(); if (op.select && fe.select) fe.select(); }
        else console.warn("[ux-channel] focus target not found:", op.target);
        break;
      case "scroll":
        if (op.target) {
          var se = qs(op.target);
          if (se && se.scrollIntoView) se.scrollIntoView({ behavior: op.behavior || "auto", block: "nearest" });
        } else {
          window.scrollTo({ top: op.top || 0, left: op.left || 0, behavior: op.behavior || "auto" });
        }
        break;
      case "dispatch":
        var de = op.target ? qs(op.target) : pageBody();
        if (de) de.dispatchEvent(new CustomEvent(op.name, { detail: op.detail, bubbles: op.bubbles !== false }));
        break;
      case "signal.set":
        setByPath(signals, op.path, op.value);
        // Optional persist of this path (server allowlisted — never money/secrets)
        var doPersist = op.persist === true || (op.meta && op.meta.persist === true);
        if (doPersist && op.path && typeof localStorage !== "undefined") {
          try {
            localStorage.setItem(SIG_PREFIX + String(op.path), JSON.stringify(op.value));
          } catch (e) {}
        }
        document.dispatchEvent(new CustomEvent("channel:signal", {
          detail: { path: op.path, value: op.value, persist: !!doPersist }
        }));
        break;
      case "noop": break;
      case "bridge.mount":
      case "bridge.update":
      case "bridge.call":
      case "bridge.destroy":
        if (global.uxBridge && typeof global.uxBridge.apply === "function") {
          return global.uxBridge.apply(op);
        }
        console.warn("[ux-channel] bridge op without uxBridge:", op.op);
        break;
      case "seq":
        (op.ops || []).forEach(applyOp);
        break;
      case "timer.set":
        (function (top) {
          var tid = String(top.id || "t");
          var ms = Math.max(0, Math.min(Number(top.ms) || 0, 600000));
          var body = top.ops || [];
          var gen = effectTimerGen;
          if (effectTimers[tid] && effectTimers[tid].handle) {
            try { clearTimeout(effectTimers[tid].handle); } catch (eT) {}
          }
          var handle = setTimeout(function () {
            if (gen !== effectTimerGen) return;
            delete effectTimers[tid];
            body.forEach(applyOp);
          }, ms);
          effectTimers[tid] = { handle: handle, gen: gen };
        })(op);
        break;
      case "timer.clear":
        (function (cid) {
          if (effectTimers[cid] && effectTimers[cid].handle) {
            try { clearTimeout(effectTimers[cid].handle); } catch (eC) {}
          }
          delete effectTimers[cid];
        })(String(op.id || ""));
        break;
      case "invoke":
        document.dispatchEvent(new CustomEvent("channel:invoke", {
          detail: { ref: op.ref, method: op.method, args: op.args || {} }
        }));
        (op.ops || []).forEach(applyOp);
        break;
      default:
        return applyRegisteredOp(op);
    }
  }

  function applyRegisteredOp(op) {
    var fn = opHandlers[op.op];
    if (typeof fn === "function") return fn(op);
    emitChannel("channel:unknownOp", { op: op });
    if (isDev()) console.warn("[ux-channel] unknown op:", op.op);
  }

  // Apply adapter only. Product rules stay in Python / the driver that minted the op.
  function registerOp(name, fn) {
    if (typeof name !== "string" || !name || typeof fn !== "function") return false;
    if (CORE_OPS[name]) {
      if (isDev()) console.warn("[ux-channel] registerOp refused core op:", name);
      return false;
    }
    opHandlers[name] = fn;
    return true;
  }

  function checkRuntime(result) {
    var rt = result && result.meta && result.meta.runtime;
    if (rt && rt.split(".")[0] !== VERSION.split(".")[0] && isDev()) {
      console.warn("[ux-channel] server runtime", rt, "client", VERSION);
    }
  }

  /** Normalize WS envelope {type:"result", ok, ops, ...} or bare Result. */
  function normalizeResult(raw) {
    if (!raw || typeof raw !== "object") return raw;
    // Already a Result shape
    if ("ok" in raw || "ops" in raw || raw.error) return raw;
    return raw;
  }

  /**
   * Client hooks — document CustomEvents + uxChannel.on / reportError.
   *   channel:beforeApply   { result, preventApply, source } — set preventApply to cancel
   *   channel:beforeOp      { op, index, result, source }
   *   channel:afterOp       { op, index, result, source }
   *   channel:unknownOp     { op } — no handler, no core case
   *   channel:error         all reported failures (kind, entry, ...)
   *   channel:fieldErrors   validation fields painted
   *   channel:refreshErrors meta.refresh_errors
   *   channel:opError       single op threw
   *   channel:networkError  fetch/timeout
   *   channel:afterApply / channel:applied
   *   channel:push / channel:pushError / channel:wsError
   */
  function canonicalJson(v) {
    if (v === null || typeof v !== "object") return JSON.stringify(v);
    if (Array.isArray(v)) return "[" + v.map(canonicalJson).join(",") + "]";
    var keys = Object.keys(v).sort();
    return "{" + keys.map(function (k) { return JSON.stringify(k) + ":" + canonicalJson(v[k]); }).join(",") + "}";
  }

  function applyResult(result, applyOpts) {
    applyOpts = applyOpts || {};
    if (!result) return Promise.resolve(result);
    result = normalizeResult(result);
    checkRuntime(result);

    var cancelBox = { result: result, preventApply: false, source: applyOpts.source || null };
    emitChannel("channel:beforeApply", cancelBox);
    if (cancelBox.preventApply) {
      emitChannel("channel:applyCancelled", cancelBox);
      return Promise.resolve(result);
    }

    return Promise.resolve().then(function () { return applyResultOps(result, applyOpts); });
  }

  function applyResultOps(result, applyOpts) {

    var errs = (result.meta && result.meta.refresh_errors) || null;
    if (errs && errs.length) {
      emitChannel("channel:refreshErrors", { result: result, errors: errs, source: applyOpts.source });
      if (isDev()) console.warn("[ux-channel] refresh_errors", errs);
      if (errorConfig.toastRefreshErrors && result.ok !== false) {
        safeToast("Some regions failed to refresh", "warning", 3500);
      }
    }

    var toastLater = null;
    if (result.ok === false && result.error) {
      var err = result.error;
      var kind = (result.meta && result.meta.error_kind)
        || (err.code === "validation" ? "validation"
        : err.code === "render_error" ? "refresh"
        : err.code === "unauthorized" || err.code === "forbidden" || err.code === "cap_expired" ? "auth"
        : err.code === "network" || err.code === "timeout" || err.code === "rate_limited" ? "network"
        : "protocol");
      var ops0 = result.ops || [];
      var hasErrToast = ops0.some(function (o) {
        return o && o.op === "toast" && (o.level === "error" || o.level === "danger");
      });
      reportError(kind, {
        message: err.code === "cap_expired" ? EXPIRED_TEXT : err.message || err.code || "Error",
        code: err.code,
        error: err,
        result: result,
        source: applyOpts.source || "apply",
        toast: !hasErrToast && err.code !== "validation",
        retryable: err.retryable,
      });
      if (err.code === "validation" && !hasErrToast) toastLater = err.message || err.code;
      var root = applyOpts.sent ? formThatSent(applyOpts.sent) : document;
      if (err.fields && root) applyFieldErrors(err.fields, root);
    }

    if (result.ok === false && optimisticStack.length) {
      var rb = optimisticStack.pop();
      if (rb && rb.html && rb.target) applyMorph(rb.target, rb.html);
    }
    if (result.ok && optimisticStack.length) optimisticStack.pop();

    var ops = result.ops || [];
    var sent = applyOpts.keepTyped ? unasked(ops, applyOpts.asked || []) : applyOpts.sent || null;
    var kept = [];
    if (sent && sent.choices && result.ok === true) acceptChoices(sent);
    if (sent && sent.choices && result.ok === false) kept = refuseChoices(sent, result);
    var chain = Promise.resolve();
    for (var i = 0; i < ops.length; i++) {
      (function (op, idx) {
        chain = chain.then(function () {
          try {
            if (result.ok === false && /^(navigate|reload|refresh)$/.test(op.op)) {
              if (isDev()) console.warn("[ux-channel] skip navigate on failed result");
              return;
            }
            emitChannel("channel:beforeOp", { op: op, index: idx, result: result, source: applyOpts.source || null });
            answerTo = sent;
            answering = /^(http|sse-response)$/.test(applyOpts.source);
            var r;
            var event = answerTo && answerTo.event;
            painting++;
            if (event) event.applying = true;
            var was = focusedItem();
            try { r = applyOp(op); afterPaint(was); } finally {
              answerTo = null;
              answering = false;
              painting--;
              if (event) event.applying = false;
            }
            if (r && typeof r.then === "function") {
              var done = Promise.resolve(r).then(function (v) {
                emitChannel("channel:afterOp", { op: op, index: idx, result: result, source: applyOpts.source || null });
                return v;
              }).catch(function (e) {
                reportError("op", {
                  message: "Op failed: " + (op.op || "?") + " — " + ((e && e.message) || e),
                  op: op,
                  source: applyOpts.source || "apply",
                  toast: isDev(),
                  level: "warning",
                });
                emitChannel("channel:opError", { op: op, index: idx, error: e, result: result });
              });
              // A library may load slowly or never. Only its own island waits for it.
              return op.op === "bridge.mount" ? undefined : done;
            }
            emitChannel("channel:afterOp", { op: op, index: idx, result: result, source: applyOpts.source || null });
            if (op.op === "navigate" || op.op === "reload") return new Promise(function () {});
          } catch (e) {
            reportError("op", {
              message: "Op failed: " + (op.op || "?") + " — " + ((e && e.message) || e),
              op: op,
              source: applyOpts.source || "apply",
              toast: isDev(),
              level: "warning",
            });
            emitChannel("channel:opError", { op: op, index: idx, error: e, result: result });
          }
        });
      })(ops[i], i);
    }
    return chain.then(function () {
      // Unless the answer has painted them.
      if (kept.some(function (el) { return el.isConnected && accepted.has(el) && accepted.get(el).unsure; })) {
        tellVisitor("Your last choice was not saved, but one before it may be. Check before you go on.");
      }
      if (toastLater && !showsError(ops, toastLater)) safeToast(toastLater, "error");
      emitChannel("channel:afterApply", result);
      emitChannel("channel:applied", result);
      if (global.uxBridge && typeof global.uxBridge.scan === "function") {
        global.uxBridge.scan(document);
      }
      reaperBridges();
      refresh();
      return result;
    });
  }

  function requestId() {
    return "req_" + Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
  }

  function fetchTimeoutMs() {
    var raw = pageBody() && pageBody().getAttribute("data-channel-timeout");
    var n = raw ? parseInt(raw, 10) : 30000;
    return isFinite(n) && n > 0 ? n : 30000;
  }

  function parseSSE(text) {
    var results = [];
    var blocks = text.split("\n\n");
    blocks.forEach(function (b) {
      var lines = b.split("\n");
      var data = [];
      lines.forEach(function (ln) {
        if (ln.indexOf("data:") === 0) data.push(ln.slice(5).trim());
      });
      if (data.length) {
        try {
          var env = JSON.parse(data.join("\n"));
          if (env && env.result) results.push(env.result);
          else if (env && env.ops) results.push(env);
        } catch (e) {}
      }
    });
    return results;
  }

  function parseRetryAfter(h) {
    if (h == null || h === "") return null;
    var s = String(h).trim();
    if (/^\d+(\.\d+)?$/.test(s)) return Math.max(0, parseFloat(s));
    // HTTP-date
    var t = Date.parse(s);
    if (!isNaN(t)) return Math.max(0, (t - Date.now()) / 1000);
    return null;
  }

  function mergeRetryAfter(body, res) {
    if (!body || typeof body !== "object") return body;
    var ra = null;
    try { ra = parseRetryAfter(res.headers.get("Retry-After")); } catch (e) {}
    if (ra == null && body.meta && body.meta.retry_after != null) {
      ra = parseRetryAfter(body.meta.retry_after);
    }
    if (ra == null) return body;
    body.meta = body.meta || {};
    if (body.meta.retry_after == null) body.meta.retry_after = ra;
    if (body.error && body.error.retryable == null && (body.error.code === "rate_limited" || res.status === 429)) {
      body.error.retryable = true;
    }
    return body;
  }

  function syntheticFailure(code, message, status, retryable) {
    return {
      ok: false,
      v: "1",
      ops: [],
      error: { code: code, message: message, retryable: !!retryable },
      meta: { http_status: status || null, client: true },
    };
  }


  // An object that the page's script has set. An element with this id is none.
  function pageSetting(name) {
    var value = window[name];
    return Object.prototype.toString.call(value) === "[object Object]" ? value : null;
  }

  /**
   * Build Intent headers: optional host CSRF + stable X-Channel: 1.
   *
   * Host token (optional):
   *   window.__UX_CHANNEL_CSRF__ = { token: "…", headers?: ["X-App-CSRF"] }
   *   or meta/input whose name matches /csrf|xsrf|authenticity/i
   *   or window.__UX_CHANNEL_HEADERS
   * Channel CSRF is always set last and never read from the host token.
   */
  function buildIntentHeaders(base) {
    var headers = base || {};
    var token = "";
    var forwardAs = ["X-CSRFToken", "X-CSRF-Token"];

    function isHostCsrfName(n) {
      if (!n) return false;
      n = String(n).toLowerCase();
      return n !== "x-channel" && /csrf|xsrf|authenticity[_-]?token/.test(n);
    }

    try {
      var cfg = pageSetting("__UX_CHANNEL_CSRF__");
      if (cfg) {
        if (cfg.token) token = String(cfg.token);
        if (cfg.headers && cfg.headers.length) {
          forwardAs = [];
          for (var i = 0; i < cfg.headers.length; i++) {
            var h = String(cfg.headers[i] || "");
            if (h && h.toLowerCase() !== "x-channel") forwardAs.push(h);
          }
          if (!forwardAs.length) forwardAs = ["X-CSRFToken", "X-CSRF-Token"];
        }
      }
      if (!token && typeof window !== "undefined") {
        token = typeof window.__UX_CHANNEL_CSRF_TOKEN__ === "string" ? window.__UX_CHANNEL_CSRF_TOKEN__ : "";
      }
    } catch (e0) {}

    try {
      if (!token && typeof document !== "undefined" && document.querySelectorAll) {
        var nodes = document.querySelectorAll("meta[name], input[name]");
        for (var j = 0; j < nodes.length; j++) {
          var nm = (nodes[j].getAttribute("name") || "").trim();
          if (!isHostCsrfName(nm)) continue;
          var val = nodes[j].tagName === "META"
            ? (nodes[j].getAttribute("content") || "")
            : (nodes[j].value || "");
          val = String(val).trim();
          if (val) { token = val; break; }
        }
      }
    } catch (e1) {}

    if (token) {
      for (var k = 0; k < forwardAs.length; k++) headers[forwardAs[k]] = token;
    }

    try {
      var extra = pageSetting("__UX_CHANNEL_HEADERS");
      if (extra) {
        Object.keys(extra).forEach(function (key) {
          if (extra[key] != null && extra[key] !== "") headers[key] = String(extra[key]);
        });
      }
    } catch (e2) {}

    headers["X-Channel"] = "1";
    return headers;
  }


  // --- Expired Caps ------------------------------------------------------
  // A Cap lives for minutes, an open page for hours. The page asks for itself again,
  // so the server decides who gets which Cap as on a first load, and only the Caps
  // are taken from the answer: typed text, focus and scroll stay.
  var EXPIRED_TEXT = "This page was open for too long. Reload it to go on.";
  var sentCaps = Object.create(null); // Caps whose action may have run
  var renewedCaps = Object.create(null); // old Cap -> new one
  var renewals = 0;
  var renewal = null; // the one that runs now: calls and connections share it
  var touched = []; // targets of the ops since it began: newer than its page

  function capControls(root) {
    return qsa("[data-channel-action][data-channel-cap]", root);
  }

  function capKey(el) {
    return el.getAttribute("data-channel-action") + "\n"
      + canonicalJson(parseJSON(el.getAttribute("data-channel-args"), {}));
  }

  // The newest Cap after `cap`, for a call that waited while another one renewed. One
  // that was sent stays: a newer one would hide that its action may have run.
  function newestCap(cap) {
    while (!sentCaps[cap] && renewedCaps[cap]) cap = renewedCaps[cap];
    return cap;
  }

  function placeCap(old, next) {
    capControls().forEach(function (el) {
      if (el.getAttribute("data-channel-cap") === old) el.setAttribute("data-channel-cap", next);
    });
  }

  function takeCaps(page) {
    var fresh = Object.create(null);
    capControls(page).forEach(function (el) {
      var key = capKey(el);
      (fresh[key] = fresh[key] || []).push(el.getAttribute("data-channel-cap"));
    });
    capControls().forEach(function (el) {
      var old = el.getAttribute("data-channel-cap");
      var next = (fresh[capKey(el)] || []).shift(); // to one control only: it may be a once-Cap
      if (!next || next === old) return;
      renewedCaps[old] = next;
      delete renewedCaps[next]; // from a cached page: it is the newest again, never a circle
      if (!sentCaps[old]) el.setAttribute("data-channel-cap", next);
    });
    renewals++;
  }

  // Who a push ticket was signed for. Only compared: the server checks the signature.
  function ticketSubject(ticket) {
    var packed = ticket.charAt(0) === "."; // zlib
    var bytes = atob(ticket.split(".")[packed ? 1 : 0].replace(/-/g, "+").replace(/_/g, "/"));
    if (!packed) return JSON.stringify([JSON.parse(bytes).sub]);
    var stream = new Blob([Uint8Array.from(bytes, function (c) { return c.charCodeAt(0); })]).stream();
    return new Response(stream.pipeThrough(new DecompressionStream("deflate"))).json()
      .then(function (claims) { return JSON.stringify([claims.sub]); });
  }

  // Resolves to the parsed page, or to false when it is painted for another sign-in.
  function takePage(html) {
    var page = new DOMParser().parseFromString(html, "text/html");
    var old = pageBody().getAttribute(PUSH_TICKET_ATTR);
    var next = pageBody(page).getAttribute(PUSH_TICKET_ATTR);
    if (!old !== !next) return false;
    return Promise.all(old ? [ticketSubject(old), ticketSubject(next)] : []).then(function (subs) {
      if (subs[0] !== subs[1]) return false;
      if (next) pageBody().setAttribute(PUSH_TICKET_ATTR, next);
      takeCaps(page);
      return page;
    });
  }

  // Resolves to the page as the server paints it now, to null if this visitor does not
  // get it any more, to false if it is for another sign-in, and to undefined if the server gave no answer: try again later.
  function renewPage() {
    if (renewal) return renewal;
    var ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    var timer = setTimeout(function () { if (ctrl) ctrl.abort(); }, fetchTimeoutMs());
    touched = [];
    renewal = fetch(location.href, {
      headers: { Accept: "text/html" },
      credentials: "same-origin",
      mode: "same-origin",
      cache: "no-store",
      redirect: "manual", // to the login: nothing for this visitor
      signal: ctrl ? ctrl.signal : undefined,
    })
      .then(function (res) {
        if (!res.ok) return res.status >= 500 || res.status === 408 || res.status === 429 ? undefined : null;
        return res.text().then(function (html) {
          return Promise.resolve(html).then(takePage).catch(function (err) {
            console.warn("[ux-channel] page not renewed", err);
            return null; // it cannot be read, and would not be next time
          });
        });
      })
      .catch(function (err) {
        if (isDev()) console.warn("[ux-channel] page not renewed", err);
      })
      .then(function (page) {
        clearTimeout(timer);
        renewal = null;
        return page;
      });
    return renewal;
  }

  // --- The op `refresh` --------------------------------------------------
  // Paints elements again as the page shows them now. All that wait share one request.
  var stale = []; // { target, sent, tries }. `sent`: the call whose answer asked for it, null for a script
  var refreshing = false;
  var REFRESH_TRIES = 3; // a part that pushes paint all the time is newer than every page

  function pageMayBeOld() {
    reportError("refresh", { message: "This page may show old data. Reload it to go on.", code: "refresh_failed",
      source: "page", level: "warning" });
  }

  // From the next page. False if there were enough.
  function askAgain(item) {
    return ++item.tries < REFRESH_TRIES && !!stale.push(item);
  }

  function refresh() {
    if (refreshing || !stale.length) return;
    refreshing = true;
    // A page that is on its way already may be older than the action.
    Promise.resolve(renewal).then(function () {
      var asked = stale.splice(0), at = location.href;
      return renewPage().then(function (page) {
        if (page === false) return location.reload(); // no page has parts of two visitors
        // A script has changed the address meanwhile: that was the page of the old one.
        if (page && location.href !== at) page = asked.map(askAgain).every(Boolean);
        else if (page) return takeRegions(page, asked);
        if (!page) pageMayBeOld();
      });
    }).catch(function (err) {
      console.warn("[ux-channel] page not refreshed", err);
    }).then(function () {
      refreshing = false;
      refresh(); // asked for since then
    });
  }

  // Resolves to true once `intent` has a new Cap. `sentBefore`: an earlier call had the
  // same Cap, so its action may have run and only the answer got lost. `seen`: the
  // renewals there were when this call left.
  function renewIntent(intent, error, sentBefore, seen) {
    // Not said: the Cap ended while its call waited, which is noticed for once-Caps only.
    var once = !error.details || error.details.once !== false;
    if (sentBefore && (once || intent.idempotency_key)) return Promise.resolve(false);
    var old = intent.cap;
    delete sentCaps[old];
    return (renewals > seen ? Promise.resolve() : renewPage()).then(function () {
      var next = newestCap(old);
      if (renewals === seen || next === old) return false;
      placeCap(old, next);
      intent.cap = next;
      return true;
    });
  }

  // --- Files -------------------------------------------------------------
  // They go to /upload, beside the form. The body: four bytes with the length of the
  // Intent, the Intent, and the bytes of each file, in the order of `intent.files`.

  // What the action of a control takes: { field, max_bytes, max_files, types }, or null.
  function uploadRule(ctrl) {
    return parseJSON(ctrl.getAttribute("data-channel-uploads"), null);
  }

  // The chosen files for the action. They leave `form`: JSON cannot hold them.
  function takeFiles(rule, form) {
    var files = rule && form ? [].concat(form[rule.field] || []) : [];
    if (!files.length || !files.every(function (f) { return f instanceof File; })) return [];
    delete form[rule.field];
    return files;
  }

  function fileKeys(files) {
    return JSON.stringify(files.map(function (f) { return [f.name, f.size, f.lastModified]; }));
  }

  // The same check and texts as Uploads.check on the server, which has the last word.
  function wrongFiles(rule, files) {
    var wrong = files.length > rule.max_files ? ["at most " + rule.max_files + " file" + (rule.max_files > 1 ? "s" : "")] : [];
    files.slice(0, rule.max_files).forEach(function (f) {
      if (f.size > rule.max_bytes) wrong.push(f.name + ": larger than " + Number((rule.max_bytes / 1e6).toPrecision(6)) + " MB");
      var known = rule.types.some(function (type) { return f.name.toLowerCase().slice(-type.length) === type; });
      if (rule.types.length && !known) wrong.push(f.name + ": only " + rule.types.join(", "));
    });
    return wrong;
  }

  function uploadRoot(item) {
    return formThatSent(item) || regionOf(item.ctrl);
  }

  // `part` of the bytes that are sent, 0 to 1. Null: it is over. Looked up each time, a paint may have replaced them.
  function showUpload(item, part) {
    var root = uploadRoot(item);
    qsa("progress[data-channel-upload-progress]", root).forEach(function (bar) {
      bar.hidden = part === null;
      bar.value = part || 0;
    });
    qsa("button[data-channel-upload-cancel]", root).forEach(function (button) {
      var over = part === null || part === 1; // all is sent, so the action may run
      if (over && document.activeElement === button) {
        var field = qs(having("name", item.rule.field), root);
        if (field) field.focus();
      }
      button.hidden = over;
    });
  }

  function cancelUpload(button) {
    Object.keys(signalInFlight).forEach(function (key) {
      var holder = signalInFlight[key];
      if (!holder.item.files.length || holder.allSent || !uploadRoot(holder.item).contains(button)) return;
      holder.cancelled = true;
      holder.waiting.length = 0;
      holder.abort();
    });
  }

  // Out of the field, unless it has other ones by now.
  function clearFiles(item) {
    var sent = item.files.map(function (f) { return fileKeys([f]); });
    qsa("input[type=file]" + having("name", item.rule.field), uploadRoot(item)).forEach(function (input) {
      if (Array.from(input.files).every(function (f) { return sent.indexOf(fileKeys([f])) !== -1; })) input.value = "";
    });
  }

  // Like fetch, which cannot tell how much of a body is sent.
  function postFiles(url, init, onProgress) {
    return new Promise(function (resolve, reject) {
      var xhr = new XMLHttpRequest();
      xhr.open("POST", url);
      Object.keys(init.headers).forEach(function (name) { xhr.setRequestHeader(name, init.headers[name]); });
      xhr.upload.onprogress = function (ev) { onProgress(ev.total ? ev.loaded / ev.total : 0); };
      xhr.upload.onload = function () { onProgress(1); };
      // Leaving the page ends the upload, so the browser asks first. Both ends: an early answer has no end of the upload.
      function ask(ev) { ev.preventDefault(); }
      window.addEventListener("beforeunload", ask);
      xhr.upload.onloadend = xhr.onloadend = function () { window.removeEventListener("beforeunload", ask); };
      var received = { get: function (name) { return xhr.getResponseHeader(name); } };
      xhr.onload = function () {
        resolve({
          status: xhr.status,
          headers: received,
          text: function () { return Promise.resolve(xhr.responseText); },
          json: function () { return new Promise(function (r) { r(JSON.parse(xhr.responseText)); }); },
        });
      };
      xhr.onerror = function () { reject(new Error("network")); };
      xhr.onabort = function () { reject(new DOMException("aborted", "AbortError")); };
      init.signal.addEventListener("abort", function () { xhr.abort(); });
      xhr.send(init.body);
    });
  }

  function postIntent(intent, attempt, holder) {
    attempt = attempt || 0;
    holder = holder || {};
    var files = (holder.item && holder.item.files) || [];
    function dropped() { return { ok: !holder.cancelled, ops: [], meta: { replaced: true } }; }
    var ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    holder.abort = function () {
      holder.replaced = true;
      try { if (ctrl) ctrl.abort(); } catch (e) {}
    };
    if (holder.replaced) return Promise.resolve(dropped());
    var timer = null;
    var ms = fetchTimeoutMs();
    function wait() {
      clearTimeout(timer);
      if (ctrl) timer = setTimeout(function () { try { ctrl.abort(); } catch (e) {} }, ms);
    }
    wait();
    var accept = intent.accept_stream ? "text/event-stream, application/ux-channel+json" : "application/ux-channel+json";
    var type = files.length ? "application/ux-channel+upload" : "application/ux-channel+json";
    var headers = buildIntentHeaders({
      "Content-Type": type,
      Accept: accept,
      "X-Channel-Client-Version": VERSION,
    });
    intent.cap = newestCap(intent.cap);
    if (files.length) intent.files = files.map(function (f) { return { name: f.name, size: f.size }; });
    var payload = JSON.stringify(intent);
    var kept = holder.kept && !files.length ? new Blob([payload]).size : 0;
    if (keepaliveBytes + kept > KEEPALIVE_MAX_BYTES) kept = 0;
    keepaliveBytes += kept;
    function release() { keepaliveBytes -= kept; kept = 0; }
    var seen = renewals;
    var sentBefore = !!sentCaps[intent.cap];
    if (intent.cap) sentCaps[intent.cap] = 1;
    // The second send after an expired Cap, else `show`. Null: nothing to renew.
    function renewed(body, show) {
      var error = (body && body.error) || {};
      var next = body && body.meta && body.meta.once_cap;
      if (next) { // the action refused the values and used up the old one
        renewedCaps[intent.cap] = next;
        placeCap(intent.cap, next);
      }
      if (error.code === "validation" && (next || !sentBefore)) delete sentCaps[intent.cap]; // to be corrected
      if (error.code !== "cap_expired" || holder.renewed || holder.replaced) return null;
      holder.renewed = true; // once per call
      return renewIntent(intent, error, sentBefore, seen).then(function (ok) {
        return ok ? postIntent(intent, 0, holder) : show(body);
      });
    }
    function sendFiles() {
      var length = new DataView(new ArrayBuffer(4));
      length.setUint32(0, new Blob([payload]).size);
      holder.allSent = false;
      showUpload(holder.item, 0);
      return postFiles(endpoint().replace(/\/action(?=$|\?)/, "/upload"), {
        headers: headers,
        body: new Blob([length, payload].concat(files)),
        signal: ctrl.signal,
      }, function (part) {
        if (holder.replaced) return;
        wait(); // the limit is for silence, not for the whole upload
        holder.allSent = part === 1;
        showUpload(holder.item, part);
      });
    }
    return (files.length ? sendFiles() : fetch(endpoint(), {
      method: "POST",
      headers: headers,
      body: payload,
      keepalive: kept > 0,
      credentials: "same-origin",
      signal: ctrl ? ctrl.signal : undefined,
    }))
      .then(function (res) {
        if (timer) clearTimeout(timer);
        if (holder.replaced) return dropped();
        var ct = res.headers.get("content-type") || "";
        if (ct.indexOf("event-stream") !== -1) {
          return res.text().then(function show(text) {
            if (holder.replaced) return dropped();
            var parts = parseSSE(text);
            var again = renewed(parts[0], function () { return show(text); });
            if (again) return again;
            var chain = Promise.resolve();
            parts.forEach(function (body) {
              chain = chain.then(function () {
                if (holder.replaced) return dropped();
                return applyResult(body, { source: "sse-response", sent: holder.item });
              });
            });
            return chain.then(function () { return parts[parts.length - 1] || { ok: true, ops: [] }; });
          });
        }
        if (ct.indexOf("json") === -1) {
          return res.text().then(function (t) {
            if (holder.replaced) return dropped();
            var body = syntheticFailure(
              res.status === 429 ? "rate_limited" : "http_error",
              "non-JSON response (" + res.status + "): " + String(t).slice(0, 120),
              res.status,
              res.status === 429
            );
            return applyResult(body, { source: "http", sent: holder.item }).then(function () { return body; });
          });
        }
        return res.json().then(function show(body) {
          release();
          // Sent again by itself only if the server says that the action has not started.
          if (attempt < 1 && !files.length && (res.status === 503 || res.status === 504) && body && body.error && body.error.retryable === true) {
            return new Promise(function (r) { setTimeout(r, 400); }).then(function () {
              return postIntent(intent, attempt + 1, holder);
            });
          }
          var again = renewed(body, show);
          if (again) return again;
          if (holder.answered) holder.answered(); // applying it may never end (navigate, a hanging library)
          if (holder.replaced) return dropped();
          if (body && body.ok === undefined && res.status >= 400) {
            body = syntheticFailure(
              (body.error && body.error.code) || ("http_" + res.status),
              (body.error && body.error.message) || body.detail || ("HTTP " + res.status),
              res.status,
              res.status === 429
            );
          }
          body = mergeRetryAfter(body, res);
          if (res.status === 429) {
            var ra = body && body.meta && body.meta.retry_after;
            var msg = (body.error && body.error.message) || "Too many requests";
            if (ra != null && Number(ra) > 0) msg = msg + " — retry after " + Math.ceil(Number(ra)) + "s";
            if (body && body.ok !== false) safeToast(msg, "warning");
            else if (errorConfig.autoToast) { /* applyResult will toast error */ }
            emitChannel("channel:retryAfter", { seconds: ra, result: body, status: res.status });
          }
          return applyResult(body, { source: "http", sent: holder.item }).then(function () { return body; });
        });
      })
      .catch(function (err) {
        if (timer) clearTimeout(timer);
        if (err && err.handled) throw err; // a second send has shown it
        var cut = files.length > 0 && !holder.allSent; // the server runs nothing without the last byte
        // The mark of the Cap stays: a newer call may have set it, or a cancel came with the last byte.
        if (holder.replaced) return dropped();
        if (cut && !sentBefore) delete sentCaps[intent.cap];
        var msg = cut ? "The upload was interrupted. Nothing was saved. Send it again."
          : err && err.name === "AbortError"
          ? "This is taking longer than expected and may still finish. Check before you try again."
          : "The connection was lost, and this may be done all the same. Check before you try again.";
        var body = syntheticFailure(
          err && err.name === "AbortError" ? "timeout" : "network",
          msg,
          null,
          cut // else it may have arrived
        );
        // applyResult reports protocol-style error once (avoid double toast)
        emitChannel("channel:networkError", { error: err, message: msg, result: body });
        emitChannel("channel:applyError", err);
        return applyResult(body, { source: "network", sent: holder.item }).then(function () {
          var e = new Error(msg);
          e.result = body;
          e.handled = true;
          throw e;
        });
      })
      .finally(release);
  }

  function enqueue(fn) {
    return new Promise(function (resolve, reject) {
      queue.push({ fn: fn, resolve: resolve, reject: reject });
      pump();
    });
  }

  function pump() {
    while ((leaving || active < concurrency()) && queue.length) {
      (function (item) {
        active++;
        Promise.resolve()
          .then(item.fn)
          .then(item.resolve, item.reject)
          .then(function () {
            active--;
            pump();
          });
      })(queue.shift());
    }
  }

  function peerHello() {
    return {
      profiles: ["web.v1"],
      features: ["seq", "invoke"],
      ir: "1",
    };
  }

  function attachHello(intent) {
    if (!intent || typeof intent !== "object") return intent;
    var meta = intent.meta && typeof intent.meta === "object" ? intent.meta : {};
    if (!meta.hello) meta.hello = peerHello();
    intent.meta = meta;
    return intent;
  }

  function runAction(action, args, cap, target, opts) {
    opts = opts || {};
    var intent = {
      v: "1",
      action: action,
      args: args || {},
      form: opts.form,
      cap: cap || undefined,
      target: target || undefined,
      request_id: requestId(),
      idempotency_key: opts.idempotency_key,
      accept_stream: !!opts.stream,
    };
    attachHello(intent);
    if (opts.optimistic && target) {
      var el = qs(target);
      if (el) optimisticStack.push({ target: target, html: paintedHtml(el) });
      if (opts.optimisticHtml) applyMorph(target, opts.optimisticHtml);
    }
    return enqueue(function () { return postIntent(intent, 0, opts.abortHolder); });
  }

  // --- Signal → Intent ----------------------------------------------------
  // Triad: data-channel-action (WHAT) · data-channel-on (WHEN) · data-channel-target (WHERE)
  // Grammar: "signal [mod:value]…"  e.g. "input delay:200" · "swipe.horizontal threshold:48"
  // Values: closest form → Intent.form; named control value → form too.
  // Cap hashes data-channel-args only. Live field values must not join args.
  var signalState = null;
  var pressId = null; // the last press, for a browser whose click has no pointerId (Safari before 18.2)
  var spentPress = null; // the press that was a long press or a swipe: the click it ends with does not count
  var signalInFlight = Object.create(null);
  var signalCooling = Object.create(null);
  var signalPending = Object.create(null); // control key + signal -> { ctrl, signal, press, timer }
  var signalThrottleAt = Object.create(null);
  var leaving = false; // the page goes away now: nothing may wait
  var SIGNAL_SWIPE_THRESHOLD = 48;
  var SIGNAL_AXIS_LOCK = 10;
  var SIGNAL_MIN_VELOCITY = 0.35;
  var SIGNAL_COOLDOWN_MS = 280;
  var SIGNAL_LONGPRESS_MS = 520;
  var WAITING_MAX = 5; // submits of one control that wait for its answer
  var SIGNAL_DEBOUNCE_MS = { input: 300, change: 180 };
  var KEEPALIVE_MAX_BYTES = 60000; // all running calls together; over 64 KiB the browser refuses the call
  var keepaliveBytes = 0;
  var SIGNAL_LEAF = {
    "click": 1, "change": 1, "input": 1, "blur": 1, "longpress": 1,
    "swipe.left": 1, "swipe.right": 1, "swipe.up": 1, "swipe.down": 1
  };

  function parseDuration(v) {
    if (v == null || v === "") return null;
    var s = String(v).toLowerCase().replace(/\s+/g, "");
    var m = s.match(/^(\d+(?:\.\d+)?)(ms|s)?$/);
    if (!m) {
      var n0 = parseInt(s, 10);
      return isFinite(n0) ? n0 : null;
    }
    var num = parseFloat(m[1]);
    if (m[2] === "s") num *= 1000;
    return isFinite(num) ? Math.round(num) : null;
  }

  function parseOnSpec(raw) {
    var spec = { signals: {}, order: [], off: false };
    if (raw == null || raw === "") return null;
    var parts = String(raw).split(/\s+/);
    var current = null;
    for (var i = 0; i < parts.length; i++) {
      var p = parts[i].replace(/^\s+|\s+$/g, "").toLowerCase();
      if (!p) continue;
      if (p === "none" || p === "off") { spec.off = true; continue; }
      var colon = p.indexOf(":");
      if (colon > 0) {
        var key = p.slice(0, colon);
        var val = p.slice(colon + 1);
        if (!current) continue;
        if (!spec.signals[current]) { spec.signals[current] = {}; spec.order.push(current); }
        if (key === "delay" || key === "debounce") {
          var d = parseDuration(val);
          if (d != null) spec.signals[current].delay = d;
        } else if (key === "threshold") {
          var th = parseDuration(val);
          if (th != null) spec.signals[current].threshold = th;
        } else if (key === "throttle") {
          var th2 = parseDuration(val);
          if (th2 != null) spec.signals[current].throttle = th2;
        } else if (key === "once" && (val === "1" || val === "true" || val === "yes")) {
          spec.signals[current].once = true;
        }
        continue;
      }
      if (p === "once" && current) {
        if (!spec.signals[current]) { spec.signals[current] = {}; spec.order.push(current); }
        spec.signals[current].once = true;
        continue;
      }
      current = p;
      if (!spec.signals[current]) { spec.signals[current] = {}; spec.order.push(current); }
    }
    return spec;
  }

  function ownOnSpec(el) {
    return el && el.getAttribute ? parseOnSpec(el.getAttribute("data-channel-on")) : null;
  }

  function effectiveOnSpec(el) {
    var own = ownOnSpec(el);
    if (own && own.off) return { signals: {}, order: [], off: true };
    var inherited = null;
    var a = el.parentElement;
    while (a && a !== pageBody() && a !== document.documentElement) {
      var s = ownOnSpec(a);
      if (s) {
        if (s.off) break;
        var leafOnly = { signals: {}, order: [], off: false };
        for (var i = 0; i < s.order.length; i++) {
          var n = s.order[i];
          if (SIGNAL_LEAF[n]) {
            leafOnly.signals[n] = Object.assign({}, s.signals[n]);
            leafOnly.order.push(n);
          }
        }
        if (leafOnly.order.length) { inherited = leafOnly; break; }
      }
      a = a.parentElement;
    }
    var merged = own || inherited;
    if (own && inherited) {
      merged = { signals: {}, order: own.order.slice(), off: own.off };
      var k;
      for (k in own.signals) merged.signals[k] = Object.assign({}, own.signals[k]);
      if (!own.off) {
        for (k in inherited.signals) {
          if (!merged.signals[k]) {
            merged.signals[k] = Object.assign({}, inherited.signals[k]);
            merged.order.push(k);
          }
        }
      }
    }
    if (!merged || (!merged.order.length && !merged.off)) {
      return { signals: { click: {} }, order: ["click"], off: false };
    }
    if (own && el.getAttribute && el.getAttribute("data-channel-action")) {
      var onlySynth = true;
      for (var j = 0; j < own.order.length; j++) {
        if (SIGNAL_LEAF[own.order[j]]) { onlySynth = false; break; }
      }
      if (onlySynth && !merged.signals.click) {
        merged.signals.click = {};
        merged.order.push("click");
      }
    }
    return merged;
  }

  function acceptsSignal(el, signal) {
    if (!el) return false;
    var spec = effectiveOnSpec(el);
    if (spec.off) return false;
    return !!spec.signals[signal];
  }

  function signalOpts(el, signal) {
    var spec = effectiveOnSpec(el);
    return (spec.signals && spec.signals[signal]) || {};
  }

  function effectiveTarget(el) {
    var a = el, t;
    while (a && a !== document.documentElement) {
      if (a.getAttribute) {
        t = a.getAttribute("data-channel-target");
        if (t) return t;
      }
      a = a.parentElement;
    }
    return undefined;
  }

  function isTypingSurface(el) {
    if (!el || el === pageBody()) return false;
    var tag = String(el.tagName).toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select") return true;
    return !!el.isContentEditable;
  }

  function isControlDisabled(el) {
    if (!el) return true;
    if (el.disabled === true) return true; // of a form it can be a field
    if (el.getAttribute && el.getAttribute("aria-disabled") === "true") return true;
    if (el.closest) {
      var fs = el.closest("fieldset");
      if (fs && fs.disabled) return true;
    }
    return false;
  }

  function groupKey(el) {
    var id = el.getAttribute("id"); // form.id can be a field with the name "id"
    if (id) return "#" + id;
    var region = el.closest("[data-channel-id]");
    return "el:" + (region ? region.getAttribute("data-channel-id") : "");
  }

  function hostKey(el) {
    if (el.getAttribute("id")) return groupKey(el);
    // Without an id: what tells two fields or two rows apart and survives a morph.
    return [groupKey(el), el.getAttribute("name"),
      el.getAttribute("data-channel-action"), el.getAttribute("data-channel-args")].join("|");
  }

  function controlFromEl(el) {
    if (!el) return null;
    if (el.getAttribute && el.getAttribute("data-channel-action")) return el;
    if (el.querySelector) {
      var inner = el.querySelector("[data-channel-action]");
      if (inner) return inner;
    }
    return null;
  }

  function collectForm(el) {
    if (!el || !el.closest) return undefined;
    var form = isForm(el) ? el : el.closest("form");
    if (!form) return undefined;
    try {
      var fd = new FormData(form);
      var formObj = {};
      fd.forEach(function (v, k) {
        if (k.slice(0, 4) === "_ux_") return; // for the browser's own post
        if (v instanceof File && !v.name && !v.size) return; // a file field without a file
        if (Object.prototype.hasOwnProperty.call(formObj, k)) {
          if (!Array.isArray(formObj[k])) formObj[k] = [formObj[k]];
          formObj[k].push(v);
        } else formObj[k] = v;
      });
      return formObj;
    } catch (eF) {
      return undefined;
    }
  }

  // The mouse or finger of the click that runs now, and the box of what it hit. Null for a key.
  var clicked = null;
  var steps = 0; // counts what can bring the visitor to another control: a press of the pointer, or a key other than Enter and space
  var turns = 0; // counts the changes between a press (pointer, Enter or space) and each other key: a double press has none
  var pressedWith = "";
  var keyed = false; // Enter or space is down: a click that comes now is from the key
  var choosing = false; // our own click() for Enter or space on an item that is no button
  var scripted = false; // the click that runs now is from a script of the page, also while a key is down
  var keyUp;
  // A press counts from where and when it goes down, however long it is held: the place,
  // and the calls that it may repeat. Null once a call has used it.
  var pressed = null;

  var answers = []; // the calls whose answer came in the last 280 ms, also while it is still applied

  function noteTurn(by) {
    if (by !== pressedWith) turns++;
    pressedWith = by;
    closing.forEach(function (entry) { entry.again = null; }); // the visitor went on
  }

  function notePress(ev) {
    var waiting = Object.keys(signalInFlight).map(function (k) { return signalInFlight[k]; }).filter(function (h) { return !h.hasAnswer; });
    pressed = { x: ev.clientX, y: ev.clientY, calls: Object.assign({}, signalCooling, signalInFlight), answers: answers.concat(waiting) };
  }

  function noteAnswer(holder) {
    holder.hasAnswer = true;
    answers.push(holder);
    setTimeout(function () {
      var at = answers.indexOf(holder);
      if (at !== -1) answers.splice(at, 1);
    }, SIGNAL_COOLDOWN_MS);
  }

  function byKey() {
    return keyed && !clicked && !scripted;
  }

  // What a call remembers of its press.
  function pressNow() {
    return { steps: steps, turns: turns, keyed: byKey(), on: document.activeElement };
  }

  function noteClick(ev) {
    var on = ev.detail && ev.target.closest("[data-channel-action], button, input");
    var at = pressed && pressed.x !== undefined ? pressed : ev; // a key has no place
    scripted = !ev.isTrusted && !choosing;
    clicked = on ? { x: at.x, y: at.y, box: on.getBoundingClientRect() } : null;
  }

  // The visitor did not go anywhere since the call `last`: the pointer is in the same box, or
  // it is a second key press and no key moved the focus. What is there may be another control by now.
  // A click without a pointer or a key is from a script or from assistive technology, and means its own control.
  function samePlace(last) {
    if (!clicked) return byKey() && last.press.steps === steps;
    var box = last.box;
    return !!box && clicked.x >= box.left && clicked.x <= box.right && clicked.y >= box.top && clicked.y <= box.bottom;
  }

  var MOVED_TEXT = "Only your first click counted. The page changed under the second one. Click again if you meant both.";

  // The call this one repeats, if its answer came a moment ago: the second half of a double click.
  // `moved`: on what the answer put in the place of its control.
  function repeated(ctrl, key, action, signal) {
    var item = takeForm(ctrl), found = null;
    var calls = Object.assign({}, (clicked || byKey()) && pressed && pressed.calls, signalCooling);
    pressed = null;
    Object.keys(calls).forEach(function (k) {
      var last = calls[k];
      if (!last.cooled) return; // no answer yet, or its next submit went out
      if (last.press.turns !== turns) return; // such as Escape, then up: two presses that are both meant
      var same = k === key && (ctrl.getAttribute("id") || hasArgs(item.key) || sameThing(last.item.thing, item.thing, last.item));
      if (!same && !(last.action === action && last.signal === signal && samePlace(last))) return;
      if (formEditedAfter(ctrl, last.item.taken) || (last.refused && !sameSubmit(item, last.item))) return;
      if (!found || same) found = { moved: !same };
    });
    return found;
  }

  // Enter or space on what the answer to the last one gave the focus to, such as the first item of the
  // menu that it opened. Whatever its action is, the visitor did not go there. A field that calls on
  // change is no such thing for itself: two quick presses of a checkbox are two. `field`: its action, if
  // the press is on one.
  function givenByAnswer(ctrl, key, field) {
    return byKey() && (pressed ? pressed.answers : answers).some(function (last) {
      return last.hasAnswer && last.press.keyed && last.press.steps === steps && last.key !== key
        && !(last.live && (last.action === field || last.press.on === document.activeElement))
        && !formEditedAfter(ctrl, last.item.taken);
    });
  }

  function liveForm(ctrl) {
    var formObj = collectForm(ctrl);
    var tag = String(ctrl.tagName).toLowerCase();
    if ((tag === "input" || tag === "textarea" || tag === "select") && ctrl.name) {
      formObj = Object.assign({}, formObj || {});
      if (formObj[ctrl.name] == null) formObj[ctrl.name] = ctrl.type === "file" ? Array.from(ctrl.files) : ctrl.value;
    }
    return formObj;
  }

  // The values of this moment, and what they are for. `event`: of a widget, only its own values.
  // It is { values, over(refused), applying }, see ux-bridge.js.
  function takeForm(ctrl, event) {
    var thing = belongsTo(ctrl);
    var form = event ? event.values : liveForm(ctrl);
    var rule = event ? null : uploadRule(ctrl); // now: a paint may take it away
    return { ctrl: ctrl, rule: rule, files: takeFiles(rule, form), form: form, taken: edits, key: capKey(ctrl), thing: thing, live: thing.live, event: event, choices: event ? [] : choicesOf(ctrl), press: pressNow() };
  }

  function sameSubmit(a, b) {
    return a.key === b.key && JSON.stringify(a.form) === JSON.stringify(b.form) && fileKeys(a.files) === fileKeys(b.files);
  }

  function isSubmitButton(el) {
    return el.matches("button, input") && /^(submit|image)$/.test(el.type);
  }

  // The browser checks a form before its submit event. A submit button with an action of its own
  // brings no such event, so the same check runs here: it shows what is wrong, at the first wrong field.
  function passesCheck(ctrl) {
    var form = isForm(ctrl) ? null : ctrl.closest("form");
    return !form || !isSubmitButton(ctrl) || ctrl.formNoValidate || nativeRead(HTMLFormElement, "noValidate", form)
      || HTMLFormElement.prototype.reportValidity.call(form);
  }

  // `item`: values taken earlier, by a call that had to wait. `waiting`: the ones after it.
  // `press`: of a call that starts later than its press.
  function fireControl(el, signal, item, waiting, event, press) {
    var ctrl = controlFromEl(el);
    if (!ctrl || (!item && isControlDisabled(ctrl))) return Promise.resolve();
    var action = ctrl.getAttribute("data-channel-action");
    if (!action) return Promise.resolve();
    // What data-channel-on says around a widget is for fields, such as "blur once".
    var opts = event || (item && item.event) ? {} : signalOpts(ctrl, signal);
    var key = hostKey(ctrl) + "|" + action + "|" + (signal || "");
    if (opts.once && signalThrottleAt[key + "|once"]) return Promise.resolve();
    // Live fields: later input/change of the same control aborts the in-flight
    // Intent (AbortController already on postIntent). A click or a submit with
    // other values waits for the answer, which may bring its Cap; the same
    // values are a double click, and dropped.
    var replace = (signal === "input" || signal === "change");
    var inflight = signalInFlight[key];
    if (inflight && !replace && !item && !(inflight.live && inflight.over)) {
      // Its answer may set the field back, so the values are taken now.
      item = takeForm(ctrl, event);
      if (inflight.live) { // Newest wins.
        dropPending(ctrl);
        if (!inflight.sent && !inflight.passed) inflight.item = item;
        else if (inflight.passed || !sameSubmit(item, inflight.item)) inflight.next = item;
        else inflight.item.event = event; // the widget may be another one by now
      } else if (!sameSubmit(item, inflight.waiting[inflight.waiting.length - 1] || inflight.item)) {
        if (!passesCheck(ctrl)) return Promise.resolve();
        if (inflight.waiting.length < WAITING_MAX) {
          dropPending(ctrl);
          inflight.waiting.push(item);
        } else {
          console.warn("[ux-channel] not sent, " + WAITING_MAX + " submits wait already:", action);
          tellVisitor("Not sent yet. Wait a moment, then try again.");
        }
      } else if (signal === "click") { // no double click: the menu is hidden already, so this opens it again
        closing.forEach(function (entry) { if (entry.holder === inflight) entry.again = {}; });
      }
      return Promise.resolve();
    }
    // Not a blur: the text of a field and the event of a widget are never a second press.
    var given = !item && (signal === "click" || signal === "submit") && givenByAnswer(ctrl, key);
    var again = replace || item ? null : repeated(ctrl, key, action, signal) || (given && { moved: true });
    if (again) {
      if (again.moved) tellVisitor(MOVED_TEXT);
      else if (isDev()) console.info("[ux-channel] second " + signal + " right after the answer dropped:", action);
      return Promise.resolve();
    }
    if (!item && !replace && signal !== "blur" && !passesCheck(ctrl)) return Promise.resolve();
    if (!item || signal === "blur") dropPending(ctrl, true); // this call has the latest text
    item = item || takeForm(ctrl, event);
    item.isChange = replace;
    if (replace && inflight && inflight.abort) {
      // Its answer will not be read, and it may have been saved.
      item.replaced = (inflight.item.replaced || []).concat(inflight.item.choices);
      try { inflight.abort(); } catch (eAb) {}
      if (inflight.item.files.length) showUpload(inflight.item, null); // the new call may have no files
    }
    var holder = {
      ctrl: ctrl,
      key: key,
      action: action,
      signal: signal,
      press: press || item.press,
      live: replace || signal === "blur", // carries text
      kept: replace || signal === "blur" || leaving, // outlives the page
      waiting: waiting || [],
      item: item,
      box: replace ? null : clicked ? clicked.box : ctrl.getBoundingClientRect(),
      replaced: false,
      abort: function () { holder.replaced = true; }
    };
    var args = parseJSON(ctrl.getAttribute("data-channel-args"), {});
    var cap = ctrl.getAttribute("data-channel-cap") || undefined;
    var target = ctrl.getAttribute("data-channel-target") || effectiveTarget(ctrl) || undefined;
    var idem = ctrl.getAttribute("data-channel-idempotency") || undefined;
    signalInFlight[key] = holder;
    if (opts.once) signalThrottleAt[key + "|once"] = 1;
    ctrl.setAttribute("aria-busy", "true");
    ctrl.classList.add("ux-busy");
    // Once: leaving the page starts a call that still waits.
    function run() {
      if (holder.sent || holder.passed) return holder.sent || Promise.resolve();
      holder.edits = (holder.item.event ? [] : fieldsWith(ctrl)).map(function (f) { return edited.get(f); })
        .filter(function (last) { return last && last.at <= holder.item.taken; });
      if (holder.item.files.length) {
        var rule = holder.item.rule;
        var fields = {};
        fields[rule.field] = wrongFiles(rule, holder.item.files);
        if (fields[rule.field].length) {
          var refused = syntheticFailure("validation", "Invalid input");
          refused.error.fields = fields;
          return holder.sent = applyResult(refused, { source: "client", sent: holder.item });
        }
        applyFieldErrors(fields, uploadRoot(holder.item)); // the last refusal is over
      }
      holder.edits.forEach(function (last) { last.sent = true; });
      return holder.sent = runAction(action, args, cap, target, {
        idempotency_key: idem,
        form: holder.item.form,
        abortHolder: holder,
      });
    }
    holder.run = run;
    var answered = new Promise(function (resolve) { holder.answered = function () { noteAnswer(holder); resolve(); }; });
    var done = (replace ? run() : afterLiveFields(ctrl, run, holder.live))
      .then(function (body) { holder.refused = !!body && body.ok === false; })
      .catch(function (err) {
        holder.refused = true;
        console.error("[ux-channel] signal", signal, err);
        if (!err || !err.handled) safeToast(String(err.message || err), "error");
      })
      .finally(function () {
        if (holder.refused) (holder.edits || []).forEach(function (last) { last.sent = false; });
        if (signalInFlight[key] !== holder) return;
        ctrl.removeAttribute("aria-busy");
        ctrl.classList.remove("ux-busy");
        if (holder.item.files.length) {
          showUpload(holder.item, null);
          // A file field that sends by itself cannot send the same file again while it still has it.
          if (!holder.refused || ctrl.type === "file") clearFiles(holder.item);
        }
        delete signalInFlight[key];
        noteAnswer(holder);
        if (holder.item.event && !holder.next) holder.item.event.over(holder.refused);
        if (holder.live) return;
        if (sendWaiting(holder)) return;
        holder.cooled = true;
        signalCooling[key] = holder;
        setTimeout(function () {
          if (signalCooling[key] === holder) delete signalCooling[key];
        }, SIGNAL_COOLDOWN_MS);
      });
    holder.first = Promise.race([answered, done]);
    holder.done = done;
    // The next value of a widget goes out with the Cap that this answer paints. Others wait
    // for that only while there is a next value: applying an answer may never end.
    if (item.event) holder.rest = done.then(goOn);
    holder.settled = holder.first.then(item.event ? function () { return holder.next ? holder.rest : undefined; } : goOn);
    function goOn() {
      holder.over = true;
      sendNext(holder);
      var now = signalInFlight[key];
      return now && now !== holder ? now.settled : undefined;
    }
    return done;
  }

  function sendNext(holder) {
    var item = holder.next;
    holder.next = null;
    if (!item) return;
    var ctrl = item.event ? document.getElementById(item.ctrl.id) : item.ctrl;
    if (ctrl && (!ctrl.isConnected || capKey(ctrl) === item.key)) fireControl(ctrl, "blur", item);
    else {
      tellVisitor("Your last change was not sent. The page shows something else now.");
      if (item.event) item.event.over(true);
    }
  }

  // For ux-bridge.js: a widget's event is a field that is left, with these values. False: no control for it.
  function sendEvent(id, event, asked) {
    var ctrl = document.getElementById(id + "--" + event);
    if (!ctrl || !ctrl.getAttribute("data-channel-action") || isControlDisabled(ctrl)) {
      if (isDev()) console.warn("[ux-channel] no control for the event", event, "of", id);
      return false;
    }
    fireControl(ctrl, "blur", null, null, asked);
    return true;
  }

  function fieldsWith(ctrl) {
    var form = ctrl.closest("form");
    return form ? formFields(form) : [ctrl];
  }

  function formFields(form) {
    return Array.from(nativeRead(HTMLFormElement, "elements", form));
  }

  function formEditedAfter(ctrl, at) {
    return fieldsWith(ctrl).some(function (el) { return editedAfter(el, at); });
  }

  // The next submit that waits, if its control still stands for the same thing.
  function sendWaiting(holder) {
    var item;
    while ((item = holder.waiting.shift())) {
      var ctrl = paintedAgain(item, holder.item);
      if (ctrl) {
        fireControl(ctrl, holder.signal, item, holder.waiting);
        return true;
      }
      console.warn("[ux-channel] not sent: its control is gone or stands for something else:", item.key);
      tellVisitor("Not sent. The page shows something else now. Check it, then try again.");
    }
    return false;
  }

  // The control with the action and args of `item`, which has the fresh Cap.
  function paintedAgain(item, sent) {
    var ctrl = item.ctrl;
    var same = qsa("[data-channel-action]").filter(function (el) {
      var now = belongsTo(el);
      return capKey(el) === item.key && keepComponentId(el) === keepComponentId(ctrl) && sameControls(item.thing, now)
        && (hasArgs(item.key) || (el.getAttribute("id") === ctrl.getAttribute("id") && sameRecord(item.thing, now, sent)));
    });
    return same.indexOf(ctrl) !== -1 ? ctrl : same[0];
  }

  // `passed`: a later call of the field goes out now, so an older text must not follow it.
  function dropPending(ctrl, passed) {
    Object.keys(signalPending).forEach(function (key) {
      if (hostKey(signalPending[key].ctrl) !== hostKey(ctrl)) return;
      clearTimeout(signalPending[key].timer);
      delete signalPending[key];
    });
    Object.keys(signalInFlight).forEach(function (key) {
      var holder = signalInFlight[key];
      if (hostKey(holder.ctrl) !== hostKey(ctrl)) return;
      holder.next = null;
      if (passed && holder.live) holder.passed = true;
    });
  }

  // Text that still waits for its delay goes out now. A "blur delay:" keeps its delay on blur.
  function sendPending(ev) {
    Object.keys(signalPending).forEach(function (key) {
      var pending = signalPending[key];
      if (!pending || (ev && ev.type === pending.signal)) return; // gone: an earlier one sent it
      clearTimeout(pending.timer);
      delete signalPending[key];
      fireControl(pending.ctrl, pending.signal, null, null, null, pending.press);
    });
  }

  function onPageHide(ev) {
    leaving = true;
    sendPending(ev);
    Object.keys(signalInFlight).forEach(function (key) {
      var holder = signalInFlight[key];
      if (holder.live) holder.run();
      sendNext(holder);
      while (sendWaiting(holder));
    });
    leaving = false;
  }

  function regionOf(el) {
    return (el.parentElement && el.parentElement.closest("[data-channel-id]")) || pageBody();
  }

  // An action must not overtake the text typed before it. Up to three calls run at
  // once, so it waits for the answers of the live fields in its component. A field's
  // own blur call, which starts here too, has no `settled` yet.
  // `live`: a blur call waits for one answer of each only, so two never wait for each other.
  // A click that closes a popover runs too, after it, or a late paint could open that again. A closing
  // dialog is the same: the client keeps it hidden until its answer, also from the click that opens it again.
  function afterLiveFields(el, run, live) {
    sendPending();
    var region = regionOf(el);
    var running = Object.keys(signalInFlight).map(function (key) { return signalInFlight[key]; })
      .filter(function (h) {
        return h.live && h.settled && (region.contains(h.ctrl) || regionOf(h.ctrl).contains(el));
      })
      .map(function (h) { return live ? h.first : (h.next && h.rest) || h.settled; })
      .concat(live ? [] : closing.concat(modals.filter(function (m) { return m.closing; }))
        .map(function (entry) { return entry.holder && entry.holder.done; }));
    return running.length && !leaving ? Promise.all(running).then(run) : run();
  }

  function scheduleSignal(el, signal) {
    var ctrl = controlFromEl(el);
    if (!ctrl) return;
    var opts = signalOpts(ctrl, signal);
    var key = hostKey(ctrl) + "|" + signal;
    var now = typeof performance !== "undefined" ? performance.now() : Date.now();
    if (opts.throttle != null) {
      var last = signalThrottleAt[key] || 0;
      if (now - last < opts.throttle) return;
      signalThrottleAt[key] = now;
      fireControl(ctrl, signal);
      return;
    }
    var delay = opts.delay;
    if (delay == null) delay = SIGNAL_DEBOUNCE_MS[signal];
    if (delay == null || delay <= 0) {
      fireControl(ctrl, signal);
      return;
    }
    if (signalPending[key]) clearTimeout(signalPending[key].timer);
    var press = pressNow();
    signalPending[key] = {
      ctrl: ctrl,
      signal: signal,
      press: press,
      timer: setTimeout(function () {
        delete signalPending[key];
        fireControl(ctrl, signal, null, null, null, press);
      }, delay),
    };
  }

  function conventionSuffix(signal) {
    if (signal === "swipe.left" || signal === "swipe.up") return "next";
    if (signal === "swipe.right" || signal === "swipe.down") return "prev";
    return null;
  }

  function matchConvention(root, signal) {
    var suffix = conventionSuffix(signal);
    if (!suffix || !root || !root.querySelectorAll) return null;
    var nodes = root.querySelectorAll("[data-channel-action]");
    var end = "." + suffix;
    for (var i = 0; i < nodes.length; i++) {
      if (isControlDisabled(nodes[i])) continue;
      var a = nodes[i].getAttribute("data-channel-action") || "";
      if (a === suffix || a.slice(-end.length) === end) return nodes[i];
    }
    return null;
  }

  function resolveSignalTarget(host, signal, clientX, clientY) {
    var i, el, ctrl, stack = [];
    if (typeof document.elementsFromPoint === "function" && clientX != null && clientY != null) {
      try { stack = document.elementsFromPoint(clientX, clientY) || []; }
      catch (ePt) { stack = []; }
    }
    for (i = 0; i < stack.length; i++) {
      el = stack[i];
      ctrl = el.closest ? el.closest("[data-channel-action]") : null;
      if (ctrl && !isControlDisabled(ctrl) && acceptsSignal(ctrl, signal)) return ctrl;
    }
    if (host && host.querySelectorAll) {
      var nodes = host.querySelectorAll("[data-channel-action]");
      for (i = 0; i < nodes.length; i++) {
        if (isControlDisabled(nodes[i])) continue;
        var own = ownOnSpec(nodes[i]);
        if (own && own.signals[signal] && SIGNAL_LEAF[signal]) return nodes[i];
      }
      for (i = 0; i < nodes.length; i++) {
        if (!isControlDisabled(nodes[i]) && acceptsSignal(nodes[i], signal)) return nodes[i];
      }
      ctrl = matchConvention(host, signal);
      if (ctrl) return ctrl;
      var root = host.id ? host : (host.closest && host.closest("[id]"));
      if (root && root !== host) {
        ctrl = matchConvention(root, signal);
        if (ctrl) return ctrl;
      }
    }
    return null;
  }

  function emitSignal(host, signal, clientX, clientY) {
    var target = resolveSignalTarget(host, signal, clientX, clientY);
    if (!target) return Promise.resolve();
    return fireControl(target, signal);
  }

  function synthThreshold(host, axisToken) {
    var a = host;
    while (a && a !== document.documentElement) {
      var spec = ownOnSpec(a);
      if (spec) {
        for (var i = 0; i < spec.order.length; i++) {
          var n = spec.order[i];
          if (axisToken === "horizontal" && (n === "swipe.horizontal" || n === "swipe.x") &&
              spec.signals[n] && spec.signals[n].threshold != null)
            return spec.signals[n].threshold;
          if (axisToken === "vertical" && (n === "swipe.vertical" || n === "swipe.y") &&
              spec.signals[n] && spec.signals[n].threshold != null)
            return spec.signals[n].threshold;
        }
      }
      a = a.parentElement;
    }
    return SIGNAL_SWIPE_THRESHOLD;
  }

  function findSwipeHost(start) {
    var el = start;
    while (el && el !== pageBody() && el !== document.documentElement) {
      var spec = ownOnSpec(el);
      if (spec) {
        for (var i = 0; i < spec.order.length; i++) {
          var n = spec.order[i];
          if (n === "swipe.horizontal" || n === "swipe.x")
            return { host: el, axis: "horizontal" };
          if (n === "swipe.vertical" || n === "swipe.y")
            return { host: el, axis: "vertical" };
        }
      }
      el = el.parentElement;
    }
    return null;
  }

  function clearLongTimer(st) {
    if (st && st.longTimer) { clearTimeout(st.longTimer); st.longTimer = null; }
  }

  function onPointerDown(ev) {
    if (ev.isPrimary === false) return;
    steps++;
    noteTurn("press");
    clicked = null;
    keyed = false;
    notePress(ev);
    pressId = ev.pointerId;
    if (spentPress === pressId) spentPress = null; // a mouse has the same id each time
    if (ev.pointerType === "mouse" && ev.button !== 0) return;
    if (isTypingSurface(ev.target)) return;
    var found = findSwipeHost(ev.target);
    var longEl = ev.target.closest && ev.target.closest("[data-channel-action]");
    if (longEl && (isControlDisabled(longEl) || !acceptsSignal(longEl, "longpress"))) longEl = null;
    if (!found && !longEl) return;
    var axis = found ? found.axis : null;
    var host = found ? found.host : longEl;
    if (axis) {
      try {
        if (host.style && !host.style.touchAction)
          host.style.touchAction = axis === "vertical" ? "pan-x" : "pan-y";
      } catch (eTA) {}
    }
    signalState = {
      host: host, axis: axis, id: ev.pointerId,
      x0: ev.clientX, y0: ev.clientY,
      t0: typeof performance !== "undefined" ? performance.now() : Date.now(),
      thr: found ? synthThreshold(host, axis) : SIGNAL_SWIPE_THRESHOLD,
      locked: null, dead: false, longEl: longEl, longTimer: null
    };
    if (longEl) {
      var lp = signalOpts(longEl, "longpress").delay;
      if (lp == null) lp = SIGNAL_LONGPRESS_MS;
      signalState.longTimer = setTimeout(function () {
        if (!signalState || signalState.id !== ev.pointerId || signalState.dead) return;
        signalState.dead = true;
        spentPress = ev.pointerId;
        var el = signalState.longEl;
        signalState = null;
        fireControl(el, "longpress");
      }, lp);
    }
    try { if (host && host.setPointerCapture) host.setPointerCapture(ev.pointerId); } catch (eCap) {}
  }

  function onPointerMove(ev) {
    if (!signalState || signalState.id !== ev.pointerId || signalState.dead) return;
    var st = signalState;
    var dx = ev.clientX - st.x0, dy = ev.clientY - st.y0;
    if (Math.abs(dx) > 6 || Math.abs(dy) > 6) clearLongTimer(st);
    if (!st.axis) return;
    if (!st.locked) {
      if (Math.abs(dx) < SIGNAL_AXIS_LOCK && Math.abs(dy) < SIGNAL_AXIS_LOCK) return;
      st.locked = Math.abs(dx) >= Math.abs(dy) ? "horizontal" : "vertical";
      if (st.locked !== st.axis) {
        st.dead = true;
        clearLongTimer(st);
        try { st.host && st.host.releasePointerCapture && st.host.releasePointerCapture(ev.pointerId); } catch (eRel) {}
        if (st.host && st.host.classList) st.host.classList.remove("ux-signal-active");
        signalState = null;
        return;
      }
      if (st.host && st.host.classList) st.host.classList.add("ux-signal-active");
    }
  }

  function commitSwipeSignal(st, dx, dy, dt) {
    var primary = st.axis === "vertical" ? dy : dx;
    var abs = Math.abs(primary);
    var velocity = dt > 0 ? abs / dt : 0;
    if (abs < st.thr && velocity < SIGNAL_MIN_VELOCITY) return null;
    if (st.axis === "vertical") return primary < 0 ? "swipe.up" : "swipe.down";
    return primary < 0 ? "swipe.left" : "swipe.right";
  }

  function onPointerUp(ev) {
    if (!signalState || signalState.id !== ev.pointerId) return;
    var st = signalState;
    signalState = null;
    clearLongTimer(st);
    if (st.host && st.host.classList) st.host.classList.remove("ux-signal-active");
    if (st.dead || !st.axis) return;
    var dx = ev.clientX - st.x0, dy = ev.clientY - st.y0;
    if (!st.locked) {
      if (Math.abs(dx) < 2 && Math.abs(dy) < 2) return;
      st.locked = Math.abs(dx) >= Math.abs(dy) ? "horizontal" : "vertical";
      if (st.locked !== st.axis) return;
    }
    var t1 = typeof performance !== "undefined" ? performance.now() : Date.now();
    var signal = commitSwipeSignal(st, dx, dy, Math.max(1, t1 - st.t0));
    if (!signal) return;
    spentPress = ev.pointerId;
    emitSignal(st.host, signal, ev.clientX, ev.clientY);
  }

  function onPointerCancel(ev) {
    if (!signalState || signalState.id !== ev.pointerId) return;
    clearLongTimer(signalState);
    if (signalState.host && signalState.host.classList)
      signalState.host.classList.remove("ux-signal-active");
    signalState = null;
  }

  function onFieldSignal(ev, signal) {
    var el = ev.target;
    if (!el || !el.closest) return;
    var ctrl = el.closest("[data-channel-action]");
    if (!ctrl || isControlDisabled(ctrl)) return;
    if (!acceptsSignal(ctrl, signal)) return;
    scheduleSignal(ctrl, signal);
  }
  function onInput(ev) { noteEdit(ev); onFieldSignal(ev, "input"); }
  function onChange(ev) { noteEdit(ev); onFieldSignal(ev, "change"); }
  function onBlur(ev) {
    if (!blurOfPaint(ev.target)) onFieldSignal(ev, "blur");
    sendPending(ev);
  }
  function pressesControl(el) {
    if (el.tagName === "TEXTAREA" || el.isContentEditable) return false;
    var form = el.form; // it may stand outside of it
    return !!el.closest("[data-channel-action]") || (!!form && (form.hasAttribute("data-channel-action") || !!qs("[data-channel-action]", form)));
  }

  // The click of space comes right after its keyup, and another key may have come up before.
  function onKeyUp(ev) {
    if (ev.key !== "Enter" && ev.key !== " ") return;
    keyed = true;
    clearTimeout(keyUp);
    keyUp = setTimeout(function () { keyed = false; });
  }

  function onKeyDown(ev) {
    clearTimeout(keyUp);
    keyed = ev.key === "Enter" || ev.key === " ";
    scripted = false;
    // Ctrl of a second Ctrl+K, or a Shift that is held, is no other key.
    if (!ev.repeat && !/^(Control|Shift|Alt|AltGraph|Meta)$/.test(ev.key)) noteTurn(keyed ? "press" : ev.key);
    if (keyed && !ev.repeat) notePress(ev);
    if (!keyed) steps++;
    // A held key is one press. After a paint it would press what has the focus then.
    else if (ev.key === "Enter" && ev.repeat && pressesControl(ev.target)) ev.preventDefault();
    // Inside a form the submit does it.
    if (ev.key === "Enter" && !ev.isComposing && ev.target.tagName === "INPUT" && !ev.target.form) sendPending(ev);
  }

  // Without the server: show a password that is typed, and hide it.
  var shown = new WeakMap(); // password input that is text now -> its button

  function togglePassword(button) {
    var input = document.getElementById(button.getAttribute("data-channel-reveal"));
    var ours = input && input.tagName === "INPUT" && keepComponentId(input) === keepComponentId(button);
    if (ours && input.type === "password") {
      input.type = "text";
      input.spellcheck = false; // a browser may send text to its spelling service
      shown.set(input, button);
    } else if (ours && shown.has(input)) input.type = "password";
    else {
      console.warn("[ux-channel] data-channel-reveal: no password input with this id in the component");
      return;
    }
    button.setAttribute("aria-pressed", String(input.type === "text"));
  }

  // The text is in the button itself: an id could be taken by HTML of a visitor.
  function copyText(button) {
    // Undefined without HTTPS.
    var done = navigator.clipboard ? navigator.clipboard.writeText(button.getAttribute("data-channel-copy")) : Promise.reject(new Error("no clipboard"));
    done.then(function () { safeToast("Copied.", "success"); }, function () {
      reportError("copy", { message: "Not copied. The browser did not allow it. Select the text and copy it yourself.",
        code: "copy_failed", source: "client", level: "warning" });
    });
  }

  // Before the form goes out: the browser stores what a text input holds, for its suggestions.
  // And when a dialog or a popover closes: it may open again.
  function hidePasswords(root) {
    (isForm(root) ? formFields(root) : root ? qsa("input", root) : []).forEach(function (input) {
      if (!shown.has(input)) return;
      input.type = "password";
      shown.get(input).setAttribute("aria-pressed", "false");
    });
  }

  // Its submit comes next, and decides.
  function submitsAction(el) {
    var button = el.closest("button, input");
    return !!button && isSubmitButton(button) && !!button.form && button.form.hasAttribute("data-channel-action");
  }

  function onClick(ev) {
    noteClick(ev);
    // A key or click() has detail 0, and no press.
    if (spentPress !== null && ev.detail && spentPress === (ev.pointerId === undefined ? pressId : ev.pointerId)) {
      spentPress = null;
      ev.preventDefault();
      ev.stopPropagation();
      return;
    }
    var el = ev.target.closest("[data-channel-action]");
    var calls = !!el && !isForm(el) && acceptsSignal(el, "click");
    // A key on what calls nothing itself: a link, a checkbox, a button of the page.
    if (!calls && !submitsAction(ev.target) && givenByAnswer(ev.target, "", el && el.getAttribute("data-channel-action"))) {
      ev.preventDefault();
      tellVisitor(MOVED_TEXT);
      return;
    }
    var reveal = ev.target.closest("[data-channel-reveal]");
    if (reveal) {
      ev.preventDefault();
      if (!isControlDisabled(reveal)) togglePassword(reveal);
      return;
    }
    var copy = ev.target.closest("button[data-channel-copy]");
    // Enter in a field clicks the submit button of its form: that must send, not copy.
    if (copy && (copy.type !== "button" || !copy.getAttribute("data-channel-copy"))) {
      console.warn("[ux-channel] data-channel-copy ignored: it needs a text and type=button", copy);
    } else if (copy) {
      ev.preventDefault();
      if (ev.isTrusted && !isControlDisabled(copy)) copyText(copy); // only the visitor, no script
      return;
    }
    var cancel = ev.target.closest("button[data-channel-upload-cancel]");
    if (cancel) {
      ev.preventDefault();
      cancelUpload(cancel);
      return;
    }
    if (!calls || isControlDisabled(el)) return;
    ev.preventDefault();
    hidePasswords(el.form || el.closest("form")); // no submit event comes
    fireControl(el, "click");
  }

  // Enter in a form without a submit button. The browser would load the page again
  // with what was typed in its address, and no action would run.
  function onEnterInForm(ev, form) {
    if (ev.submitter || form.hasAttribute("action") || (form.getAttribute("method") || "get").toLowerCase() !== "get") return;
    var controls = qsa("[data-channel-action]", form);
    if (!controls.length) return;
    ev.preventDefault();
    var buttons = controls.filter(function (el) {
      return !isTypingSurface(el) && !isControlDisabled(el) && acceptsSignal(el, "click");
    });
    if (buttons.length === 1) fireControl(buttons[0], "click");
    else if (buttons.length) {
      console.warn("[ux-channel] Enter did nothing: the form has " + buttons.length +
        " actions. Put data-channel-action on the form, or give its main button type=submit.");
    }
  }

  function onSubmit(ev) {
    var form = ev.target;
    if (!isForm(form)) return;
    if (!ev.submitter) clicked = null; // Enter in a field
    hidePasswords(form);
    if (!form.getAttribute("data-channel-action") && !ev.submitter && givenByAnswer(form, "")) {
      ev.preventDefault();
      tellVisitor(MOVED_TEXT);
      return;
    }
    if (!form.getAttribute("data-channel-action")) { sendPending(ev); onEnterInForm(ev, form); return; }
    ev.preventDefault();
    fireControl(form, "submit");
  }


  // --- Server push (SSE) -------------------------------------------------
  // Server: GET {path}/push/{topic}  →  Result JSON lines
  // Browser default: EventSource → applyResult (same ops as POST /action)
  //
  // Declarative (preferred):
  //   <body data-channel-endpoint="/ux-channel/action"
  //         data-channel-push-topic="live.board"
  //         data-channel-push-token="…">   <!-- optional -->
  //
  // Programmatic:
  //   uxChannel.subscribePush("live.board")
  //   uxChannel.subscribePush({ topic: "t", token: "…", onEvent: fn })
  //   uxChannel.unsubscribePush("live.board")

  var PUSH_TOPIC_ATTR = "data-channel-push-topic";
  var PUSH_URL_ATTR = "data-channel-push";
  var PUSH_TOKEN_ATTR = "data-channel-push-token";
  var PUSH_TICKET_ATTR = "data-channel-push-ticket";
  var PUSH_REGIONS_ATTR = "data-channel-push-regions";
  var pushSubs = Object.create(null); // key → { es, topic, url, open, close }

  // --- A live connection that was lost ------------------------------------
  // The page is loaded again before the connection: its ticket is too old after some
  // minutes, and what was pushed meanwhile is not sent again. All lost connections
  // share one load. A line is a push subscription or the WebSocket.
  var ENDED_TEXT = "This page gets no live updates any more. Reload it to go on.";
  var LINE_STEADY_MS = 30000; // open for longer: the next loss is a new one
  var LINE_REFUSED_MAX = 6; // in a row, while the page itself can be loaded
  var OFFLINE_ATTR = "data-channel-offline";
  var downLines = [];
  var lineTries = 0;
  var lineTimer = null;
  var linesBusy = false;
  var pushed = Object.create(null); // targets that pushes have changed

  function notePushed(ops) {
    (ops || []).forEach(function (op) {
      if (op && op.target && /^(morph|swap|set_text|set_attr)$/.test(op.op)) pushed[op.target] = true;
      if (op && op.op === "seq") notePushed(op.ops);
    });
  }

  // <html data-channel-offline> while the server cannot be reached, for a banner of the page.
  function setOffline(offline) {
    var root = document.documentElement;
    if (root.hasAttribute(OFFLINE_ATTR) === offline) return;
    if (offline) root.setAttribute(OFFLINE_ATTR, "");
    else root.removeAttribute(OFFLINE_ATTR);
    emitChannel("channel:connection", { online: !offline });
  }

  // The network is there again, which does not say that the server is: an open line does.
  function onOnline() {
    if (downLines.length) onVisible();
    else setOffline(false);
  }

  function lineOpened(line) {
    line.openedAt = Date.now();
    line.refused = 0;
    setOffline(false);
  }

  function lineDown(line) {
    if (line.openedAt && Date.now() - line.openedAt > LINE_STEADY_MS) lineTries = 0;
    line.openedAt = 0;
    if (line.refused >= LINE_REFUSED_MAX) { endLines([line]); return; }
    if (downLines.indexOf(line) === -1) downLines.push(line);
    waitForLines();
  }

  function forgetLine(line) {
    downLines = downLines.filter(function (l) { return l !== line; });
    if (!downLines.length && navigator.onLine !== false) setOffline(false); // nothing is left that could open
  }

  function endLines(lines) {
    lines.forEach(function (line) { line.close(); line.refused = 0; });
    reportError("auth", { message: ENDED_TEXT, code: "push_ended", source: "push", durationMs: 2147483647 });
  }

  // Any moment up to the limit: after a restart all pages lose the server at once.
  function waitForLines() {
    if (lineTimer || linesBusy || document.hidden) return; // a hidden page: onVisible
    lineTimer = setTimeout(function () {
      lineTimer = null;
      linesUp();
    }, Math.random() * Math.min(30000, 4000 * Math.pow(2, lineTries++)));
  }

  function onVisible() {
    if (document.hidden) return;
    clearTimeout(lineTimer);
    lineTimer = null;
    linesUp();
  }

  function linesUp() {
    if (linesBusy || document.hidden || !downLines.length) return;
    linesBusy = true;
    renewPage().then(function (page) {
      if (page === null || page === false) {
        endLines(Object.keys(pushSubs).map(function (key) { return pushSubs[key]; }).concat(wsLine));
      }
      if (page === undefined && downLines.length) setOffline(true); // the app may have closed them meanwhile
      if (!page) return;
      return Promise.resolve(page).then(takePushed).catch(function (err) {
        console.warn("[ux-channel] live regions not painted again", err); // the line opens all the same
      }).then(function () {
        downLines.splice(0).forEach(function (line) {
          line.refused = (line.refused || 0) + 1; // until it opens
          line.open();
        });
      });
    }).catch(function (err) {
      console.warn("[ux-channel] live connection not opened again", err);
    }).then(function () {
      linesBusy = false;
      if (downLines.length) waitForLines();
    });
  }

  // The regions that pushes paint, from a page loaded just now.
  function takePushed(page) {
    var targets = parseJSON(pageBody().getAttribute(PUSH_REGIONS_ATTR), [])
      .map(function (uid) { return having("data-channel-id", uid); });
    return takeRegions(page, targets.concat(Object.keys(pushed)).map(function (target) { return { target: target }; }));
  }

  function takeRegions(page, items) {
    var ops = [], old = false;
    items.forEach(function (item) {
      var target = item.target, now = qs(target), fresh = qs(target, page);
      var refreshed = "tries" in item; // of a push there is only the target
      if (refreshed && isDev() && !(now && fresh)) console.warn("[ux-channel] refresh target not found:", target);
      if (ops.some(function (op) { return op.target === target; }) || !now) return;
      if (!fresh || now.contains(pageBody())) { old = old || refreshed; return; }
      var newer = touched.some(function (t) {
        var here = qs(t), there = qs(t, page); // not here any more: removed, and the page still has it
        return here ? here.contains(now) || now.contains(here) : there && (there.contains(fresh) || fresh.contains(there));
      });
      if (newer) {
        // By another answer or a push.
        if (refreshed && !askAgain(item)) old = true;
        return;
      }
      ops.push({ op: "morph", target: target, html: fresh.outerHTML });
    });
    if (old) pageMayBeOld();
    if (!ops.length) return Promise.resolve();
    var asked = items.map(function (item) { return item.sent; }).filter(Boolean);
    return applyResult({ ok: true, ops: ops }, { source: "page", keepTyped: true, asked: asked });
  }

  function channelBasePath() {
    // Derive /ux-channel from endpoint /ux-channel/action
    var ep = endpoint();
    if (ep.indexOf("/action") !== -1) {
      return ep.replace(/\/?action\/?$/, "") || "/ux-channel";
    }
    // fallback: strip last segment
    var i = ep.lastIndexOf("/");
    return i > 0 ? ep.slice(0, i) : "/ux-channel";
  }

  function pushUrlFor(topic, token, ticket) {
    var base = channelBasePath().replace(/\/$/, "");
    var url = base + "/push/" + encodeURIComponent(topic);
    var q = [];
    if (token) q.push("token=" + encodeURIComponent(token));
    if (ticket) q.push("ticket=" + encodeURIComponent(ticket));
    if (q.length) url += "?" + q.join("&");
    return url;
  }

  function subscribePush(topicOrOpts, maybeOpts) {
    if (typeof EventSource === "undefined") {
      if (isDev()) console.warn("[ux-channel] EventSource missing — push disabled");
      return null;
    }
    var opts = {};
    var topic = null;
    var url = null;
    if (typeof topicOrOpts === "string") {
      // topic or absolute/relative URL
      if (topicOrOpts.indexOf("/push/") !== -1 || topicOrOpts.indexOf("://") !== -1) {
        url = topicOrOpts;
        var m = topicOrOpts.match(/\/push\/([^/?#]+)/);
        topic = m ? decodeURIComponent(m[1]) : topicOrOpts;
      } else {
        topic = topicOrOpts;
      }
      opts = maybeOpts || {};
    } else if (topicOrOpts && typeof topicOrOpts === "object") {
      opts = topicOrOpts;
      topic = opts.topic || null;
      url = opts.url || null;
    }
    if (!topic && !url) {
      if (isDev()) console.warn("[ux-channel] subscribePush requires topic or url");
      return null;
    }
    var key = topic || url;
    if (pushSubs[key]) pushSubs[key].close();
    var sub = {
      topic: topic,
      open: function () { openPush(sub, key, url, opts); },
      close: function () {
        forgetLine(sub);
        if (pushSubs[key] === sub) delete pushSubs[key];
        try { sub.es.close(); } catch (e) {}
      },
    };
    pushSubs[key] = sub;
    sub.open();
    return sub;
  }

  // Reads the page's ticket each time: it may have a newer one now.
  function openPush(sub, key, url, opts) {
    var topic = sub.topic;
    var token = opts.token || (pageBody() && pageBody().getAttribute(PUSH_TOKEN_ATTR)) || null;
    var ticket = opts.ticket || (pageBody() && pageBody().getAttribute(PUSH_TICKET_ATTR)) || null;
    if (!url) url = pushUrlFor(topic, token, ticket);
    else {
      if (token && url.indexOf("token=") === -1) {
        url += (url.indexOf("?") >= 0 ? "&" : "?") + "token=" + encodeURIComponent(token);
      }
      if (ticket && url.indexOf("ticket=") === -1) {
        url += (url.indexOf("?") >= 0 ? "&" : "?") + "ticket=" + encodeURIComponent(ticket);
      }
    }
    var es = new EventSource(url);
    sub.es = es;
    sub.url = url;

    es.onopen = function () { lineOpened(sub); };
    es.onmessage = function (ev) {
      if (!ev.data) return;
      // ignore SSE comment keepalives (browser usually doesn't fire these)
      var result;
      try { result = JSON.parse(ev.data); }
      catch (e) {
        if (isDev()) console.warn("[ux-channel] push bad JSON", e);
        emitChannel("channel:pushError", { topic: topic, url: url, reason: "bad_json", error: e });
        return;
      }
      // Reject non-Result payloads (avoid applying garbage)
      if (!result || (typeof result.ok === "undefined" && !result.ops && !result.error)) {
        if (isDev()) console.warn("[ux-channel] push non-result payload", result);
        return;
      }
      if (typeof opts.onEvent === "function") {
        try { opts.onEvent(result, ev); } catch (e2) { console.error(e2); }
      }
      notePushed(result.ops);
      applyResult(result, { source: "sse" }).then(function () {
        if (typeof opts.onApplied === "function") {
          try { opts.onApplied(result); } catch (e3) { console.error(e3); }
        }
        emitChannel("channel:push", { topic: topic, result: result });
      }).catch(function (err) {
        emitChannel("channel:pushError", { topic: topic, url: url, reason: "apply", error: err });
      });
    };
    es.onerror = function () {
      // The browser would try again with the old ticket; surface for app health UIs
      if (isDev()) console.warn("[ux-channel] push SSE error (will reconnect)", url, es.readyState);
      emitChannel("channel:pushError", {
        topic: topic,
        url: url,
        reason: "transport",
        readyState: es.readyState,
      });
      if (typeof opts.onError === "function") {
        try { opts.onError(es); } catch (e) {}
      }
      es.close();
      if (pushSubs[key] === sub) lineDown(sub);
    };
    if (isDev()) console.info("[ux-channel] push subscribed", url);
  }

  function unsubscribePush(topicOrKey) {
    var key = topicOrKey || "";
    var sub = pushSubs[key];
    if (!sub) {
      // try match by topic
      for (var k in pushSubs) {
        if (pushSubs[k] && pushSubs[k].topic === topicOrKey) { sub = pushSubs[k]; key = k; break; }
      }
    }
    if (sub) sub.close();
    return !!sub;
  }


  // --- WebSocket (optional duplex) ---------------------------------------
  var WS_ATTR = "data-channel-ws";
  var wsHandle = null;
  var lastWsBaseUrl = null;       // URL without query (reconnect rebuild)
  var lastWsOpts = {};
  var wsTopics = {};              // topic -> true (dynamic + body topics)
  var wsMessageHooks = [];
  var wsLine = {
    open: function () {
      subscribeWs(Object.assign({}, lastWsOpts, { url: lastWsBaseUrl, topics: _wsTopicList().join(",") }));
    },
    close: function () {
      var ws = wsHandle;
      wsHandle = null; // onclose of a socket that is not this one opens no other
      forgetLine(wsLine);
      try { if (ws) ws.close(); } catch (e) {}
    },
  };

  function _wsTopicList() {
    var out = [];
    for (var k in wsTopics) {
      if (Object.prototype.hasOwnProperty.call(wsTopics, k) && wsTopics[k]) out.push(k);
    }
    return out;
  }

  function _rememberTopics(topics) {
    if (!topics) return;
    var parts = Array.isArray(topics) ? topics : String(topics).split(",");
    for (var i = 0; i < parts.length; i++) {
      var t = String(parts[i]).replace(/^\s+|\s+$/g, "");
      if (t) wsTopics[t] = true;
    }
  }

  function _buildWsUrl(base, creds, topicsCsv) {
    var url = base;
    var q = [];
    if (creds && creds.token) q.push("token=" + encodeURIComponent(creds.token));
    if (creds && creds.ticket) q.push("ticket=" + encodeURIComponent(creds.ticket));
    if (topicsCsv) q.push("topics=" + encodeURIComponent(topicsCsv));
    if (q.length) url += (url.indexOf("?") >= 0 ? "&" : "?") + q.join("&");
    return url;
  }

  function wsControl() {
    var send = function (obj) { if (wsHandle && wsHandle.readyState === 1) wsHandle.send(JSON.stringify(obj)); };
    return {
      ws: wsHandle,
      send: send,
      subscribe: function (topic) {
        _rememberTopics(topic);
        send({ type: "subscribe", topic: topic });
      },
      close: wsLine.close,
    };
  }

  function subscribeWs(urlOrOpts, maybeOpts) {
    if (typeof WebSocket === "undefined") {
      if (isDev()) console.warn("[ux-channel] WebSocket missing");
      return null;
    }
    var opts = {};
    var url = null;
    if (typeof urlOrOpts === "string") {
      url = urlOrOpts;
      opts = maybeOpts || {};
    } else if (urlOrOpts && typeof urlOrOpts === "object") {
      opts = urlOrOpts;
      url = opts.url;
    }
    if (!url && pageBody()) url = pageBody().getAttribute(WS_ATTR);
    if (!url) {
      var base = channelBasePath().replace(/\/$/, "");
      url = (location.protocol === "https:" ? "wss:" : "ws:") + "//" + location.host + base + "/ws";
    }
    // relative /ux-channel/ws → absolute
    if (url.charAt(0) === "/") {
      url = (location.protocol === "https:" ? "wss:" : "ws:") + "//" + location.host + url;
    }
    // Strip existing query into base (avoid double-append on reconnect)
    var baseUrl = url;
    var qi = baseUrl.indexOf("?");
    if (qi >= 0) baseUrl = baseUrl.slice(0, qi);

    var token = opts.token != null ? opts.token : (pageBody() && pageBody().getAttribute(PUSH_TOKEN_ATTR)) || null;
    var ticket = opts.ticket != null ? opts.ticket : (pageBody() && pageBody().getAttribute(PUSH_TICKET_ATTR)) || null;
    var topics = opts.topics || (pageBody() && pageBody().getAttribute(PUSH_TOPIC_ATTR)) || null;
    _rememberTopics(topics);
    if (wsHandle && lastWsBaseUrl === baseUrl && (wsHandle.readyState === 0 || wsHandle.readyState === 1)) {
      return wsControl();
    }
    if (wsHandle || downLines.indexOf(wsLine) !== -1) wsLine.close(); // not when linesUp opens it again: the sign stays
    lastWsBaseUrl = baseUrl;
    lastWsOpts = opts;
    var fullUrl = _buildWsUrl(baseUrl, { token: token, ticket: ticket }, _wsTopicList().join(",") || null);
    var ws = new WebSocket(fullUrl);
    wsHandle = ws;
    ws.onmessage = function (ev) {
      var msg;
      try { msg = JSON.parse(ev.data); } catch (e) { return; }
      if (!msg || !msg.type) return;
      if (msg.type === "result") {
        notePushed(msg.ops);
        applyResult(msg, { source: "ws" }).catch(function (err) {
          emitChannel("channel:wsError", { reason: "apply", error: err });
        });
      } else if (msg.type === "error") {
        reportError("transport", {
          message: msg.message || msg.code || "WebSocket error",
          code: msg.code || "ws_error",
          error: { code: msg.code, message: msg.message },
          result: { ok: false, ops: [], error: { code: msg.code, message: msg.message } },
          source: "ws",
          toast: true,
        });
        emitChannel("channel:wsError", { reason: "protocol", code: msg.code, message: msg.message });
        if (isDev()) console.warn("[ux-channel] ws error", msg.code, msg.message);
      } else if (msg.type === "ping") {
        try { ws.send(JSON.stringify({ type: "pong" })); } catch (e2) {}
      } else if (msg.type === "subscribed" && msg.topic) {
        _rememberTopics(msg.topic);
      }
      if (typeof opts.onMessage === "function") {
        try { opts.onMessage(msg); } catch (e3) {}
      }
      for (var hi = 0; hi < wsMessageHooks.length; hi++) {
        try { wsMessageHooks[hi](msg); } catch (e4) {}
      }
    };
    ws.onerror = function () {
      if (isDev()) console.warn("[ux-channel] websocket error");
      emitChannel("channel:wsError", { reason: "transport" });
    };
    ws.onclose = function () {
      if (wsHandle !== ws) return;
      wsHandle = null;
      lineDown(wsLine);
    };
    ws.onopen = function () {
      lineOpened(wsLine);
      // Re-subscribe every tracked topic via protocol (covers dynamic subs after connect)
      var list = _wsTopicList();
      for (var i = 0; i < list.length; i++) {
        try { ws.send(JSON.stringify({ type: "subscribe", topic: list[i] })); } catch (e) {}
      }
    };
    return wsControl();
  }

  /** Register a listener without opening a second socket (autoSubscribeWs owns connect). */
  function onWsMessage(fn) {
    if (typeof fn === "function") wsMessageHooks.push(fn);
    return function off() {
      wsMessageHooks = wsMessageHooks.filter(function (f) { return f !== fn; });
    };
  }

  function autoSubscribeWs() {
    if (!pageBody() || !pageBody().hasAttribute(WS_ATTR)) return;
    subscribeWs();
  }

  function autoSubscribePush() {
    var body = pageBody();
    if (!body) return;
    // Prefer a single live transport: when data-channel-ws is set, WS owns Results.
    // (SSE + WS both applying the same morphs races and doubles traffic.)
    if (body.hasAttribute(WS_ATTR)) return;
    // multi: data-channel-push-topic="a,b" or single
    var topics = body.getAttribute(PUSH_TOPIC_ATTR);
    var explicitUrl = body.getAttribute(PUSH_URL_ATTR);
    if (explicitUrl) subscribePush(explicitUrl);
    if (topics) {
      topics.split(",").forEach(function (t) {
        t = t.replace(/^\s+|\s+$/g, "");
        if (t) subscribePush(t);
      });
    }
  }

  function scanBridges() {
    if (global.uxBridge && typeof global.uxBridge.scan === "function") {
      try { global.uxBridge.scan(document); } catch (eS) {}
    }
  }

  function init() {
    document.addEventListener("click", onClick);
    document.addEventListener("submit", onSubmit);
    document.addEventListener("pointerdown", onPointerDown, { passive: true });
    document.addEventListener("pointermove", onPointerMove, { passive: true });
    document.addEventListener("pointerup", onPointerUp, { passive: true });
    document.addEventListener("pointercancel", onPointerCancel, { passive: true });
    document.addEventListener("input", onInput, true);
    document.addEventListener("change", onChange, true);
    document.addEventListener("blur", onBlur, true);
    document.addEventListener("keydown", onKeyDown, true);
    document.addEventListener("keyup", onKeyUp, true);
    window.addEventListener("pagehide", onPageHide);
    document.addEventListener("close", onDialogClose, true);
    document.addEventListener("keydown", onEscape);
    document.addEventListener("pointerdown", onPopoverPress, true);
    document.addEventListener("pointerup", onPopoverPress, true);
    document.addEventListener("keydown", onGroupKey);
    document.addEventListener("keydown", onPageKey);
    document.addEventListener("focusin", onGroupFocus);
    document.addEventListener("focusout", onGroupFocus);
    closeOnBackdrop();
    afterPaint(null);
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("offline", function () { setOffline(true); });
    window.addEventListener("online", onOnline);
    scanBridges(); // an adapter that comes later mounts its own hosts (ux-bridge.js register)
    autoSubscribePush();
    autoSubscribeWs();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();

  /** Subscribe to document-level channel events (returns off()). */
  function on(eventName, fn) {
    if (typeof fn !== "function") return function () {};
    var h = function (ev) { fn(ev.detail, ev); };
    document.addEventListener(eventName, h);
    return function off() { document.removeEventListener(eventName, h); };
  }

  global.uxChannel = {
    runAction: runAction,
    applyResult: applyResult,
    sendEvent: sendEvent,
    postIntent: postIntent,
    peerHello: peerHello,
    subscribePush: subscribePush,
    unsubscribePush: unsubscribePush,
    subscribeWs: subscribeWs,
    onWsMessage: onWsMessage,
    on: on,
    registerOp: registerOp,
    reportError: reportError,
    configure: configureErrors,
    lastErrors: lastErrors,
    clearErrorLog: clearErrorLog,
    applyFieldErrors: applyFieldErrors,
    clearFieldErrors: clearFieldErrors,
    getWs: function () { return wsHandle; },
    signals: signals,
    version: VERSION,
    reaperBridges: reaperBridges,
    guardedHtml: function (html, element, target) { return guardedHtml(html, element, target); },
    strictHtml: strictHtml,
    optimisticMorph: function (uid, html) {
      var sel = having("data-channel-id", uid);
      var el = qs(sel);
      if (!el) return null;
      var prev = paintedHtml(el);
      applyMorph(sel, html);
      return function rollback() { applyMorph(sel, prev); };
    },
  };

  function bootClient() {
    noteOpen();
    readErrorConfigFromDom();
    try { hydrateSignalsFromStorage(); } catch (eH) {}
  }
  if (typeof document !== "undefined") {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", bootClient);
    } else {
      bootClient();
    }
  }

})(typeof window !== "undefined" ? window : globalThis);
