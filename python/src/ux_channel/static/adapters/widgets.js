/**
 * widgets — vendor-island adapters shipped with ux-channel.
 * We wrap another library. Not a design system. Not the protocol.
 *
 * Python: widgets_script_tags() / bridge_script_tags(widgets=True)
 * Load after ux-bridge.js.
 *
 * Keys are npm names: leaflet, codemirror, tom-select, flatpickr,
 * sortablejs, swiper, mermaid, quill, lottie-web.
 *
 * If the page already loaded that library, the adapter uses the global.
 * CDN fetch is only the demo fallback.
 */
(function (global) {
  "use strict";
  if (!global.uxBridge) {
    console.warn("[widgets] uxBridge missing — load ux-bridge.js first");
    return;
  }
  if (global.__UX_WIDGETS_LOADED__ === true) {
    try { console.info("[widgets] re-registering adapters"); } catch (e0) {}
  }
  global.__UX_WIDGETS_LOADED__ = true;
  var reg = global.uxBridge.register.bind(global.uxBridge);

  // Props can come from an attribute of painted HTML, so their HTML goes through the check of ux-channel.js.
  function checked(html) {
    var channel = global.uxChannel;
    if (!channel || !channel.strictHtml) {
      console.warn("[widgets] HTML refused: load ux-channel.js first");
      return "";
    }
    return channel.strictHtml(html, document.createElement("div")) || "";
  }

  // HTML for a value of the app: a plain value is text, only {html: ...} is markup.
  function markup(value) {
    if (value && value.html != null) return checked(value.html);
    var box = document.createElement("div");
    box.textContent = value == null ? "" : value;
    return box.innerHTML;
  }

  // An exact version and its hash: the browser refuses a file that is not this one.
  function loadCss(href, id, integrity) {
    if (id && document.getElementById(id)) return;
    var l = document.createElement("link");
    l.rel = "stylesheet";
    l.integrity = integrity;
    l.crossOrigin = "anonymous";
    l.href = href;
    if (id) l.id = id;
    document.head.appendChild(l);
  }
  function loadScript(src, integrity) {
    return new Promise(function (resolve, reject) {
      var s = document.createElement("script");
      s.integrity = integrity;
      s.crossOrigin = "anonymous";
      s.src = src;
      s.onload = function () { resolve(); };
      s.onerror = reject;
      document.head.appendChild(s);
    });
  }
  var loading = Object.create(null);
  function once(key, fn) {
    if (!loading[key]) {
      loading[key] = fn().catch(function (error) {
        delete loading[key]; // the next mount tries again
        throw error;
      });
    }
    return loading[key];
  }
  // Only what a script put on window: an element with this id is not an own property.
  function isLoaded(name) {
    return Object.prototype.hasOwnProperty.call(global, name) && !!global[name];
  }

  function loadLeaflet() {
    if (isLoaded("L")) return Promise.resolve(global.L);
    return once("leaflet", function () {
      loadCss("https://unpkg.com/leaflet@1.9.4/dist/leaflet.css", "ux-leaflet-css",
        "sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY=");
      return loadScript("https://unpkg.com/leaflet@1.9.4/dist/leaflet.js",
        "sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo=").then(function () { return global.L; });
    });
  }
  reg("leaflet", {
    fills: true,
    mount: function (el, props) {
      props = props || {};
      el.style.minHeight = el.style.minHeight || "16rem";
      var map, markers = [];
      var handle = {
        ready: loadLeaflet().then(function (L) {
          map = L.map(el).setView(props.center || [20, 0], props.zoom || 2);
          L.tileLayer(props.tiles || "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
            attribution: markup(props.attribution || "© OpenStreetMap"),
          }).addTo(map);
          handle._applyMarkers(props.markers || [], props.fitMarkers);
          setTimeout(handle.invalidateSize, 50);
          return map;
        }),
        _applyMarkers: function (list, fit) {
          markers.forEach(function (m) { map.removeLayer(m); });
          markers = [];
          (list || []).forEach(function (m) {
            var ll = m.latlng || m.center || [m.lat, m.lng];
            if (!ll || ll[0] == null) return;
            var mk = global.L.marker(ll);
            if (m.popup) mk.bindPopup(markup(m.popup));
            mk.addTo(map);
            markers.push(mk);
          });
          if (fit && markers.length) {
            map.fitBounds(global.L.featureGroup(markers).getBounds().pad(0.2));
          }
        },
        update: function (p) {
          props = p || props;
          if (!map) return handle.ready;
          if (!p) return;
          if (p.center) map.setView(p.center, p.zoom != null ? p.zoom : map.getZoom());
          handle._applyMarkers(p.markers || [], p.fitMarkers);
        },
        setView: function (center, zoom) { if (map) map.setView(center, zoom != null ? zoom : map.getZoom()); },
        flyTo: function (center, zoom) { if (map) map.flyTo(center, zoom != null ? zoom : map.getZoom()); },
        invalidateSize: function () { if (map) map.invalidateSize(); },
        destroy: function () { if (map) { map.remove(); map = null; } },
      };
      return handle;
    },
  });

  function loadCM() {
    if (isLoaded("CodeMirror")) return Promise.resolve(global.CodeMirror);
    return once("codemirror", function () {
      loadCss("https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/codemirror.min.css", "ux-cm-css",
        "sha512-uf06llspW44/LZpHzHT6qBOIVODjWtv4MxCricRxkzvopAlSWnTf6hpZTFxuuZcuNE9CBQhqE0Seu1CoRk84nQ==");
      loadCss("https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/theme/material-darker.min.css", "ux-cm-theme",
        "sha512-2OhXH4Il3n2tHKwLLSDPhrkgnLBC+6lHGGQzSFi3chgVB6DJ/v6+nbx+XYO9CugQyHVF/8D/0k3Hx1eaUK2K9g==");
      return loadScript("https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/codemirror.min.js",
        "sha512-OeZ4Yrb/W7d2W4rAMOO0HQ9Ro/aWLtpW9BUSR2UOWnSV2hprXLkkYnnCGc9NeLUxxE4ZG7zN16UuT1Elqq8Opg==").then(function () { return global.CodeMirror; });
    });
  }
  reg("codemirror", {
    fills: true,
    mount: function (el, props) {
      props = props || {};
      el.innerHTML = "";
      var ta = document.createElement("textarea");
      ta.value = props.value || "";
      el.appendChild(ta);
      var cm = null;
      var handle = {
        ready: loadCM().then(function (CM) {
          cm = CM.fromTextArea(ta, {
            lineNumbers: props.lineNumbers !== false,
            theme: props.theme === "dark" ? "material-darker" : "default",
            readOnly: props.readOnly || false,
            tabSize: props.tabSize || 2,
            mode: props.language || "javascript",
          });
          cm.setSize("100%", el.clientHeight || 280);
          return cm;
        }),
        update: function (p) { props = p || props; if (cm && p && p.value != null) cm.setValue(p.value); },
        setValue: function (v) { if (cm) cm.setValue(v); },
        getValue: function () { return cm ? cm.getValue() : ta.value; },
        focus: function () { if (cm) cm.focus(); },
        destroy: function () { if (cm) { cm.toTextArea(); cm = null; } el.innerHTML = ""; },
      };
      return handle;
    },
  });

  function loadTom() {
    if (isLoaded("TomSelect")) return Promise.resolve(global.TomSelect);
    return once("tom-select", function () {
      loadCss("https://cdn.jsdelivr.net/npm/tom-select@2.3.1/dist/css/tom-select.default.min.css", "ux-ts-css",
        "sha256-NfDv6QrKTHFPRc1ROdhIffJpHnjU84SsJ/gXOPnWd50=");
      return loadScript("https://cdn.jsdelivr.net/npm/tom-select@2.3.1/dist/js/tom-select.complete.min.js",
        "sha256-KNeF6xW5o/tW1oae5XlS4JCNADoM+RHqrnoUqL6pvHY=").then(function () { return global.TomSelect; });
    });
  }
  reg("tom-select", {
    fills: true,
    mount: function (el, props) {
      props = props || {};
      el.innerHTML = "";
      var sel = document.createElement("select");
      if (props.multiple) sel.multiple = true;
      el.appendChild(sel);
      var ts = null;
      var handle = {
        ready: loadTom().then(function (TomSelect) {
          (props.options || []).forEach(function (o) {
            var opt = document.createElement("option");
            opt.value = o.value;
            opt.textContent = o.label;
            sel.appendChild(opt);
          });
          ts = new TomSelect(sel, {
            maxItems: props.multiple ? (props.maxItems || null) : 1,
            create: !!props.create,
            placeholder: props.placeholder || "Select…",
          });
          if (props.value != null) ts.setValue(props.value);
          return ts;
        }),
        update: function (p) {
          props = p || props;
          if (!ts || !p) return;
          if (p.options) {
            ts.clearOptions();
            p.options.forEach(function (o) { ts.addOption({ value: o.value, text: o.label }); });
            ts.refreshOptions(false);
          }
          if (p.value != null) ts.setValue(p.value);
        },
        setValue: function (v) { if (ts) ts.setValue(v); },
        clear: function () { if (ts) ts.clear(); },
        enable: function () { if (ts) ts.enable(); },
        disable: function () { if (ts) ts.disable(); },
        destroy: function () { if (ts) { ts.destroy(); ts = null; } el.innerHTML = ""; },
      };
      return handle;
    },
  });

  function loadFp() {
    if (isLoaded("flatpickr")) return Promise.resolve(global.flatpickr);
    return once("flatpickr", function () {
      loadCss("https://cdn.jsdelivr.net/npm/flatpickr@4.6.13/dist/flatpickr.min.css", "ux-fp-css",
        "sha256-GzSkJVLJbxDk36qko2cnawOGiqz/Y8GsQv/jMTUrx1Q=");
      loadCss("https://cdn.jsdelivr.net/npm/flatpickr@4.6.13/dist/themes/dark.css", "ux-fp-dark",
        "sha256-R3mLdqOKw6YrGuZYxWbg7TtMvLEVFzrmIPDbiVL5NhI=");
      return loadScript("https://cdn.jsdelivr.net/npm/flatpickr@4.6.13/dist/flatpickr.min.js",
        "sha256-Huqxy3eUcaCwqqk92RwusapTfWlvAasF6p2rxV6FJaE=").then(function () { return global.flatpickr; });
    });
  }
  reg("flatpickr", {
    fills: true,
    mount: function (el, props) {
      props = props || {};
      el.innerHTML = "";
      var input = document.createElement("input");
      input.type = "text";
      input.className = "ux-flatpickr-input";
      input.style.cssText = "width:100%;padding:.6rem .75rem;border-radius:.5rem;border:1px solid #334155;background:#0f172a;color:#e2e8f0";
      el.appendChild(input);
      var fp = null;
      var handle = {
        ready: loadFp().then(function (flatpickr) {
          fp = flatpickr(input, {
            mode: props.mode || "single",
            enableTime: !!props.enableTime,
            dateFormat: props.dateFormat || "Y-m-d",
            minDate: props.minDate || undefined,
            maxDate: props.maxDate || undefined,
            inline: !!props.inline,
            defaultDate: props.value || undefined,
          });
          return fp;
        }),
        update: function (p) { props = p || props; if (fp && p && p.value != null) fp.setDate(p.value, true); },
        setDate: function (v) { if (fp) fp.setDate(v, true); },
        clear: function () { if (fp) fp.clear(); },
        open: function () { if (fp) fp.open(); },
        close: function () { if (fp) fp.close(); },
        destroy: function () { if (fp) { fp.destroy(); fp = null; } el.innerHTML = ""; },
      };
      return handle;
    },
  });

  function loadSortable() {
    if (isLoaded("Sortable")) return Promise.resolve(global.Sortable);
    return once("sortablejs", function () {
      return loadScript("https://cdn.jsdelivr.net/npm/sortablejs@1.15.2/Sortable.min.js",
        "sha256-ymhDBwPE9ZYOkHNYZ8bpTSm1o943EH2BAOWjAQB+nm4=").then(function () { return global.Sortable; });
    });
  }
  reg("sortablejs", {
    fills: true,
    mount: function (el, props) {
      props = props || {};
      el.innerHTML = "";
      el.style.listStyle = "none";
      el.style.padding = "0";
      el.style.margin = "0";
      function paint(items) {
        el.innerHTML = "";
        (items || []).forEach(function (it) {
          var li = document.createElement("div");
          li.dataset.id = it.id;
          li.style.cssText = "padding:.75rem 1rem;margin:.35rem 0;border-radius:.75rem;background:rgba(30,41,59,.9);border:1px solid rgba(148,163,184,.2);cursor:grab";
          if (it.html) li.innerHTML = markup(it);
          else li.textContent = it.label || it.id;
          el.appendChild(li);
        });
      }
      paint(props.items || []);
      var sortable = null;
      var handle = {
        ready: loadSortable().then(function (Sortable) {
          sortable = Sortable.create(el, {
            animation: props.animation || 150,
            handle: props.handle || undefined,
            ghostClass: props.ghostClass || "opacity-50",
            group: props.group || undefined,
            disabled: !!props.disabled,
          });
          return sortable;
        }),
        update: function (p) {
          props = p || props;
          if (p && p.items) paint(p.items);
          if (sortable && p && p.disabled != null) sortable.option("disabled", !!p.disabled);
        },
        setOrder: function (ids) {
          if (!sortable) return;
          var by = {};
          (props.items || []).forEach(function (it) { by[it.id] = it; });
          var next = (ids || []).map(function (id) { return by[id]; }).filter(Boolean);
          props.items = next;
          paint(next);
        },
        toArray: function () { return sortable ? sortable.toArray() : []; },
        destroy: function () { if (sortable) { sortable.destroy(); sortable = null; } el.innerHTML = ""; },
      };
      return handle;
    },
  });

  function loadSwiper() {
    if (isLoaded("Swiper")) return Promise.resolve(global.Swiper);
    return once("swiper", function () {
      loadCss("https://cdn.jsdelivr.net/npm/swiper@11.2.10/swiper-bundle.min.css", "ux-swiper-css",
        "sha256-dMpqrlRo28kkeQw7TSGaCJuQo0utU6D3yjpz5ztvWrg=");
      return loadScript("https://cdn.jsdelivr.net/npm/swiper@11.2.10/swiper-bundle.min.js",
        "sha256-mF8SJMDu7JnTZ6nbNeWORLIefrnORYMbFbTBCOQf2X8=").then(function () { return global.Swiper; });
    });
  }
  reg("swiper", {
    fills: true,
    mount: function (el, props) {
      props = props || {};
      el.innerHTML = "";
      el.classList.add("swiper");
      el.style.width = "100%";
      var wrap = document.createElement("div");
      wrap.className = "swiper-wrapper";
      el.appendChild(wrap);
      if (props.pagination !== false) {
        var pag = document.createElement("div");
        pag.className = "swiper-pagination";
        el.appendChild(pag);
      }
      if (props.navigation !== false) {
        var prev = document.createElement("div");
        prev.className = "swiper-button-prev";
        var next = document.createElement("div");
        next.className = "swiper-button-next";
        el.appendChild(prev);
        el.appendChild(next);
      }
      function slides(list) {
        wrap.innerHTML = "";
        (list || []).forEach(function (s) {
          var slide = document.createElement("div");
          slide.className = "swiper-slide";
          slide.style.cssText = "padding:1.5rem;box-sizing:border-box";
          slide.innerHTML = markup(s);
          wrap.appendChild(slide);
        });
      }
      slides(props.slides || []);
      var sw = null;
      var handle = {
        ready: loadSwiper().then(function (Swiper) {
          sw = new Swiper(el, {
            loop: props.loop !== false,
            spaceBetween: props.spaceBetween || 16,
            slidesPerView: props.slidesPerView || 1,
            pagination: props.pagination === false ? undefined : { el: ".swiper-pagination", clickable: true },
            navigation: props.navigation === false ? undefined : { nextEl: ".swiper-button-next", prevEl: ".swiper-button-prev" },
            autoplay: props.autoplayMs ? { delay: props.autoplayMs } : undefined,
          });
          return sw;
        }),
        update: function (p) {
          props = p || props;
          if (p && p.slides) { slides(p.slides); if (sw) sw.update(); }
        },
        slideTo: function (i) { if (sw) sw.slideTo(i); },
        slideNext: function () { if (sw) sw.slideNext(); },
        slidePrev: function () { if (sw) sw.slidePrev(); },
        destroy: function () { if (sw) { sw.destroy(true, true); sw = null; } el.innerHTML = ""; },
      };
      return handle;
    },
  });

  function loadMermaid() {
    if (isLoaded("mermaid")) return Promise.resolve(global.mermaid);
    return once("mermaid", function () {
      return loadScript("https://cdn.jsdelivr.net/npm/mermaid@10.9.8/dist/mermaid.min.js",
        "sha256-jWB9fvHQd6iqIC4Y5iISv6mSxov+q8XPRdUaEo/mZ10=").then(function () {
        return global.mermaid;
      });
    });
  }
  // The level is one for the page, and a chart is text of anybody: it is set for each chart, and no prop changes it.
  function drawMermaid(node, theme) {
    return loadMermaid().then(function (mermaid) {
      mermaid.initialize({ startOnLoad: false, theme: theme || "dark", securityLevel: "strict" });
      return mermaid.run({ nodes: [node] });
    });
  }
  reg("mermaid", {
    fills: true,
    mount: function (el, props) {
      props = props || {};
      el.innerHTML = "";
      var pre = document.createElement("div");
      pre.className = "mermaid";
      pre.textContent = props.chart || "graph TD;A-->B";
      el.appendChild(pre);
      var handle = {
        ready: drawMermaid(pre, props.theme),
        update: function (p) {
          props = p || props;
          el.innerHTML = "";
          pre = document.createElement("div");
          pre.className = "mermaid";
          pre.textContent = (p && p.chart) || props.chart || "";
          el.appendChild(pre);
          return drawMermaid(pre, props.theme);
        },
        render: function (p) { return handle.update(p || props); },
        destroy: function () { el.innerHTML = ""; },
      };
      return handle;
    },
  });

  function loadQuill() {
    if (isLoaded("Quill")) return Promise.resolve(global.Quill);
    return once("quill", function () {
      loadCss("https://cdn.jsdelivr.net/npm/quill@2.0.2/dist/quill.snow.css", "ux-quill-css",
        "sha256-YAWsUh9IimrexPGsNujui9SYWqnr0UrXCEJw8bZCgtc=");
      return loadScript("https://cdn.jsdelivr.net/npm/quill@2.0.2/dist/quill.js",
        "sha256-5q7uUOOlr88Io5YhQk3lgYcoB/P3+5Awq1lf0rRa7+Y=").then(function () { return global.Quill; });
    });
  }
  // Through Quill's own reader, which keeps only what the editor can hold: no handler runs.
  function write(q, html) {
    q.setContents(q.clipboard.convert({ html: checked(html || "") }));
  }
  reg("quill", {
    fills: true,
    mount: function (el, props) {
      props = props || {};
      el.innerHTML = "";
      var box = document.createElement("div");
      el.appendChild(box);
      var q = null;
      var handle = {
        ready: loadQuill().then(function (Quill) {
          q = new Quill(box, {
            theme: props.theme || "snow",
            placeholder: props.placeholder || "Write…",
            readOnly: !!props.readOnly,
            modules: { toolbar: props.toolbar === false ? false : true },
          });
          if (props.html) write(q, props.html);
          return q;
        }),
        update: function (p) { props = p || props; if (q && p && p.html != null) write(q, p.html); },
        setContents: function (html) { if (q) write(q, html); },
        setText: function (t) { if (q) q.setText(t); },
        enable: function (on) { if (q) q.enable(on !== false); },
        destroy: function () { el.innerHTML = ""; q = null; },
      };
      return handle;
    },
  });

  // The light build: it has no code that runs expressions. It draws svg only, without effects.
  function loadLottie() {
    if (isLoaded("lottie")) return Promise.resolve(global.lottie);
    return once("lottie-web", function () {
      return loadScript("https://cdnjs.cloudflare.com/ajax/libs/lottie-web/5.12.2/lottie_light.min.js",
        "sha512-Pe5arL9TnWlLgXT1VY0d50tfo6J9bh0qM7irYJuACQcGz7mbIahBXZmNeav+46mTQBtPY170Vi89KDa4kd4QVg==").then(function () { return global.lottie; });
    });
  }
  // The page's own build may run expressions: a text in "x" is one. "fPath" loads a stylesheet.
  function dataOnly(node) {
    if (!node || typeof node !== "object") return node;
    Object.keys(node).forEach(function (key) {
      var value = node[key];
      var numbers = Array.isArray(value) ? value.every(function (n) { return typeof n === "number"; }) : typeof value !== "string";
      if (key === "fPath" || (key === "x" && !numbers)) delete node[key];
      else dataOnly(value);
    });
    return node;
  }
  function readAnimation(src) {
    var from = new URL(src, document.baseURI);
    return fetch(from).then(function (response) {
      if (!response.ok) throw new Error("[widgets] lottie: " + response.status + " for " + from);
      return response.json();
    }).then(function (data) {
      // Its images are next to the file, not next to the page.
      (data.assets || []).forEach(function (asset) {
        if (!asset.p || asset.e) return;
        asset.p = new URL((asset.u || "") + asset.p, from).href;
        asset.u = "";
        asset.e = 1; // "p" is the whole address
      });
      return data;
    });
  }
  reg("lottie-web", {
    fills: true,
    mount: function (el, props) {
      props = props || {};
      el.style.background = props.background || "transparent";
      var anim = null;
      var started = 0; // a slow file must not replace a later one
      function start(lottie) {
        var mine = ++started;
        if (anim) { anim.destroy(); anim = null; }
        if (!props.animationData && !props.src) return null;
        return Promise.resolve(props.animationData || readAnimation(props.src)).then(function (data) {
          if (mine !== started) return null;
          anim = lottie.loadAnimation({
            container: el,
            renderer: props.renderer === "canvas" ? "canvas" : "svg",
            loop: props.loop !== false,
            autoplay: props.autoplay !== false,
            animationData: dataOnly(data),
          });
          if (props.speed) anim.setSpeed(props.speed);
          return anim;
        });
      }
      var handle = {
        el: el,
        ready: loadLottie().then(start),
        play: function () { if (anim) anim.play(); },
        pause: function () { if (anim) anim.pause(); },
        stop: function () { if (anim) anim.stop(); },
        setSpeed: function (s) { if (anim) anim.setSpeed(s); },
        goToAndPlay: function (frame, isFrame) { if (anim) anim.goToAndPlay(frame, isFrame !== false); },
        update: function (p) {
          props = p || props;
          el.style.background = props.background || "transparent";
          if (isLoaded("lottie")) return start(global.lottie);
          handle.ready = loadLottie().then(start);
          return handle.ready;
        },
        destroy: function () { started++; if (anim) anim.destroy(); anim = null; el.innerHTML = ""; },
      };
      return handle;
    },
  });

  try {
    if (global.uxBridge && typeof global.uxBridge.scan === "function") global.uxBridge.scan(document);
  } catch (eScan) {}
})(typeof window !== "undefined" ? window : globalThis);
