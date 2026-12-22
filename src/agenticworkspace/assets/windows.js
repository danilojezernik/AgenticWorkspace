/* Large modal dialogs as real windows: move by dragging the header, resize by dragging an edge or a corner,
   double click on the header = whole screen and back. Applies only to cards with the class `aw-window` (Conflicts,
   Merge Tool, Push, Settings, diffs in the Git Log); small confirmation dialogs stay put.
   A dialog stays wholly inside the app window: it can be neither pushed nor stretched past the edge.
   A dialog "detaches" (position:fixed at its measured place) only once the pointer moves past the threshold with the
   button held; a plain click changes nothing, until then Quasar places it.
   The position holds while the dialog exists in the DOM (not saved between starts). */
(function () {
  "use strict";
  var EDGE = 6;         // px: band along the edge that resizes
  var HEADER = 44;      // px: height of the band at the top that moves the dialog
  var THRESHOLD = 3;    // px: movement from which a click becomes a drag
  var MIN_W = 320, MIN_H = 160;
  var LIVE = "button,a,input,textarea,select,label,[role=button],[role=tab],[role=checkbox],[role=switch]," +
             "[role=radio],[contenteditable],.q-field,.q-btn,.q-tab,.q-item,.q-toggle,.q-checkbox,.q-radio," +
             ".q-chip,.cm-editor,.q-splitter__separator";
  var gesture = null;   // { k, edge, x0, y0, l, t, w, h, running }

  /* Shift twice (as in JetBrains): "Search Everywhere". Counts only a clean press of the key — Shift pressed and
     released with no other key or click in between — and two such presses within DOUBLE_MS. Works everywhere, also
     in the editor and the terminal. */
  var DOUBLE_MS = 400;
  var shiftClean = false, shiftBefore = 0;
  function shiftReset() { shiftClean = false; shiftBefore = 0; }
  document.addEventListener("keydown", function (e) {
    if (e.isComposing || e.keyCode === 229) { shiftReset(); return; }      // input method composition: Shift switches its mode
    if (e.key === "Shift" && !e.ctrlKey && !e.altKey && !e.metaKey) { if (!e.repeat) shiftClean = true; }
    else shiftReset();
  }, true);
  document.addEventListener("wheel", shiftReset, true);      // Shift+wheel (horizontal scroll) is not a press
  window.addEventListener("blur", shiftReset);               // Win+Shift+S, Alt+Tab
  document.addEventListener("keyup", function (e) {
    if (e.key !== "Shift") return;
    if (!shiftClean) { shiftBefore = 0; return; }
    shiftClean = false;
    var now = Date.now();
    if (now - shiftBefore <= DOUBLE_MS) {
      shiftBefore = 0;
      if (typeof window.emitEvent === "function") window.emitEvent("aw_search_everywhere");
    } else shiftBefore = now;
  }, true);

  function card(el) {
    var k = el && el.closest ? el.closest(".q-dialog__inner > .aw-window") : null;
    return k && !k.parentElement.classList.contains("q-dialog__inner--maximized") ? k : null;
  }

  /* Which edge/corner is under the pointer: a string of the letters n, s, w, e or "". An edge with the card's
     scrollbar stays with the scrollbar. */
  function edge(k, x, y) {
    var r = k.getBoundingClientRect(), s = "";
    var scrollY = k.offsetWidth - k.clientWidth > 2, scrollX = k.offsetHeight - k.clientHeight > 2;
    if (y - r.top < EDGE) s += "n"; else if (r.bottom - y < EDGE && !scrollX) s += "s";
    if (x - r.left < EDGE) s += "w"; else if (r.right - x < EDGE && !scrollY) s += "e";
    return s;
  }

  function inHeader(k, e) {
    return e.clientY - k.getBoundingClientRect().top <= HEADER && !e.target.closest(LIVE);
  }

  function detach(k) {
    if (k.dataset.awWindow) return;
    var r = k.getBoundingClientRect(), s = k.style;
    k.dataset.awWindow = "1";
    s.position = "fixed"; s.margin = "0"; s.maxWidth = "none"; s.maxHeight = "none";
    s.boxSizing = "border-box";
    place(k, r.left, r.top, r.width, r.height);
  }

  function place(k, x, y, w, h) {
    var vw = window.innerWidth, vh = window.innerHeight, s = k.style;
    w = Math.max(MIN_W, Math.min(w, vw));
    h = Math.max(MIN_H, Math.min(h, vh));
    x = Math.max(0, Math.min(x, vw - w));      // the dialog stays wholly inside the app
    y = Math.max(0, Math.min(y, vh - h));
    s.left = x + "px"; s.top = y + "px"; s.width = w + "px"; s.height = h + "px";
  }

  function cursor(s) {
    if (!s) return "";
    if (s === "n" || s === "s") return "ns-resize";
    if (s === "w" || s === "e") return "ew-resize";
    return s === "nw" || s === "se" ? "nwse-resize" : "nesw-resize";   // sl-ok: resize edge names
  }

  /* A press only records a possible gesture: no preventDefault, so click, focus and double click work as usual. */
  document.addEventListener("pointerdown", function (e) {
    shiftClean = false; shiftBefore = 0;   // Shift+click (selection) is not a Shift press
    if (e.button !== 0) return;
    var k = card(e.target);
    if (!k) return;
    var s = edge(k, e.clientX, e.clientY);
    if (!s && !inHeader(k, e)) return;
    gesture = { k: k, edge: s, x0: e.clientX, y0: e.clientY, running: false };
  }, true);

  document.addEventListener("pointermove", function (e) {
    var p = gesture;
    if (!p) {                         // no gesture: only the cursor at the edge
      var k = card(e.target);
      if (k) {
        var c = cursor(edge(k, e.clientX, e.clientY));
        if (k.style.cursor !== c) k.style.cursor = c;
      }
      return;
    }
    if (e.buttons === 0) { end(); return; }      // button released outside the app window
    var dx = e.clientX - p.x0, dy = e.clientY - p.y0;
    if (!p.running) {
      if (Math.abs(dx) < THRESHOLD && Math.abs(dy) < THRESHOLD) return;
      detach(p.k);
      delete p.k.dataset.awWindowPrev;  // a manual change cancels "back" after a double click
      var r = p.k.getBoundingClientRect();
      p.l = r.left; p.t = r.top; p.w = r.width; p.h = r.height; p.running = true;
      document.body.style.userSelect = "none";
      document.body.style.cursor = p.edge ? cursor(p.edge) : "move";
    }
    e.preventDefault();
    var l = p.l, t = p.t, w = p.w, h = p.h;
    if (!p.edge) { l += dx; t += dy; }
    else {
      /* the opposite edge stays still; the dragged edge stops at the edge of the app window */
      if (p.edge.indexOf("e") >= 0) w = Math.max(MIN_W, Math.min(p.w + dx, window.innerWidth - p.l));
      if (p.edge.indexOf("s") >= 0) h = Math.max(MIN_H, Math.min(p.h + dy, window.innerHeight - p.t));
      if (p.edge.indexOf("w") >= 0) { w = Math.max(MIN_W, Math.min(p.w - dx, p.l + p.w)); l = p.l + p.w - w; }
      if (p.edge.indexOf("n") >= 0) { h = Math.max(MIN_H, Math.min(p.h - dy, p.t + p.h)); t = p.t + p.h - h; }
    }
    place(p.k, l, t, w, h);
  }, true);

  function end() {
    if (!gesture) return;
    var wasRunning = gesture.running;
    gesture = null;
    if (!wasRunning) return;
    document.body.style.userSelect = "";
    document.body.style.cursor = "";
  }
  document.addEventListener("pointerup", end, true);
  document.addEventListener("pointercancel", end, true);

  document.addEventListener("dblclick", function (e) {
    var k = card(e.target);
    if (!k || edge(k, e.clientX, e.clientY) || !inHeader(k, e)) return;
    detach(k);
    if (k.dataset.awWindowPrev) {
      var p = k.dataset.awWindowPrev.split(",").map(Number);
      delete k.dataset.awWindowPrev;
      place(k, p[0], p[1], p[2], p[3]);
    } else {
      var r = k.getBoundingClientRect();
      k.dataset.awWindowPrev = [r.left, r.top, r.width, r.height].join(",");
      place(k, 8, 8, window.innerWidth - 16, window.innerHeight - 16);
    }
  }, true);

  /* Own title bar (title_bar.py): the window exposes aw_titlebar_*, only then the page shows the buttons — ☐ ✕ and
     the top edge. In a browser and in tests the functions are missing: the buttons stay hidden, the window keeps the
     system title bar. */
  var root = document.documentElement;
  function titleBarApi() {
    var api = window.pywebview && window.pywebview.api;
    return api && api.aw_titlebar_state ? api : null;
  }
  window.awTitleBar = {
    check: function () {
      var api = titleBarApi();
      if (!api) return;
      root.classList.add("aw-titlebar-own");
      api.aw_titlebar_state().then(window.awTitleBar.state, function () {});
    },
    maximized: false,
    state: function (s) {
      window.awTitleBar.maximized = !!(s && s.maximized);
      root.classList.toggle("aw-window-maximized", window.awTitleBar.maximized);
      if (s && typeof s.active === "boolean") window.awTitleBar.active(s.active);   /* also after navigation */
      document.querySelectorAll("[data-aw-titlebar-btn=maximize]").forEach(window.awTitleBar.label);
    },
    /* the button may not be drawn yet when the state arrives: the label is refreshed also on hover and focus */
    label: function (b) {
      var name = window.awTitleBar.maximized ? window.AW_TEXT.window.restore : window.AW_TEXT.window.maximize;
      b.setAttribute("aria-label", name);
      b.setAttribute("title", name);
    },
    active: function (yes) {        /* also to the server: "finished" counts as seen only with the window in front */
      root.classList.toggle("aw-window-inactive", !yes);
      if (typeof window.emitEvent === "function") window.emitEvent("aw_window_active", !!yes);
    }
  };
  window.addEventListener("pywebviewready", window.awTitleBar.check);
  window.awTitleBar.check();
  ["mouseover", "focusin"].forEach(function (kind) {
    document.addEventListener(kind, function (e) {
      var b = e.target.closest && e.target.closest("[data-aw-titlebar-btn=maximize]");
      if (b) window.awTitleBar.label(b);
    });
  });

  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("[data-aw-titlebar-btn]");
    var api = b && titleBarApi();
    if (!api) return;
    var what = b.getAttribute("data-aw-titlebar-btn");
    if (what === "minimize") api.aw_titlebar_minimize();
    else if (what === "maximize") api.aw_titlebar_maximize().then(function (m) { window.awTitleBar.state({maximized: m}); });
    else if (what === "close") api.aw_titlebar_close();
  });

  document.addEventListener("mousedown", function (e) {
    var r = e.button === 0 && e.target.closest && e.target.closest("[data-aw-titlebar-edge]");
    var api = r && titleBarApi();
    if (!api) return;
    e.preventDefault();
    api.aw_titlebar_edge(r.getAttribute("data-aw-titlebar-edge"));
  }, true);

  /* × on the app window: the window (close_guard.py) asks the page. The page confirms receipt and asks the server for
     the dialog; without a live connection it does not answer and the window closes by itself after a short wait. */
  window.addEventListener("aw-close-request", function () {
    var api = window.pywebview && window.pywebview.api;
    if (!api || !api.aw_close_ack || !(window.socket && window.socket.connected)) return;
    if (typeof window.emitEvent !== "function") return;
    try { window.emitEvent("aw_close_request"); } catch (e) { return; }   /* without confirmation the window closes */
    api.aw_close_ack();
  });

  /* Windows notification when an agent waits for you (attention.py → os_notice.py): the window shows it only when it
     is not in front. In a browser and in tests the function is missing and nothing happens. A click brings the window
     up; the server shows the session. */
  window.awNotice = {
    show: function (o) {
      var api = window.pywebview && window.pywebview.api;
      if (!api || !api.aw_notice || !o) return;
      api.aw_notice(String(o.title || ""), String(o.body || ""), String(o.key || ""))
        .then(null, function () {});
    },
    click: function (k) {
      if (typeof window.emitEvent === "function") window.emitEvent("aw_notice_click", String(k));
    }
  };

  /* When the app window is resized, detached dialogs stay reachable */
  window.addEventListener("resize", function () {
    document.querySelectorAll(".q-dialog__inner > [data-aw-window]").forEach(function (k) {
      var r = k.getBoundingClientRect();
      place(k, r.left, r.top, r.width, r.height);
    });
  });
})();
