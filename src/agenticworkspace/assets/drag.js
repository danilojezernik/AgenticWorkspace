/* Dragging a tab in the split center (EditorGroups, design 2026-11-29-vlecenje-zavihkov).
   A tab drops on a group side (splits it: left/right/top/bottom), on its center (moves to the end) or into the tab
   row (inserts before a tab; reorders within the same row). The zone is computed on every move from the current group
   positions (`measure`), not from the element under the pointer: the pointer is captured, the editor and terminal
   below it see nothing. On drop the server gets one `aw_tab_drop` event {root, tab, gid, where, before} — tabs by
   html id. */
(function () {
  "use strict";
  var LINE_INSET = 4;     // px: the insert line is this much shorter than the tab row at the top and bottom
  var GHOST_OFFSET = 12;  // px: the ghost by the pointer sits right of and below it
  var api;

  function minW() { return (window.awGroups && window.awGroups.MIN_W) || 160; }
  function minH() { return (window.awGroups && window.awGroups.MIN_H) || 120; }
  function rect(r) { return { left: r.left, top: r.top, width: r.width, height: r.height }; }
  function contains(o, x, y) { return x >= o.left && x < o.left + o.width && y >= o.top && y < o.top + o.height; }

  /* Gap between groups (--aw-gap): a new split takes half of it per side (groups.js, calc(… - var(--aw-gap) / 2)). */
  function gapOf(box) {
    if (typeof window.getComputedStyle !== "function") return 0;
    return parseFloat(window.getComputedStyle(box).getPropertyValue("--aw-gap")) || 0;
  }

  /* Group positions of the container in window px: island, bottom of the tab row, visible strip of the row and the
     tabs in order. */
  function measure(box) {
    var out = [], gap = gapOf(box);
    Array.prototype.forEach.call(box.querySelectorAll(":scope > .aw-cgroup"), function (el) {
      var lead = el.querySelector(".aw-tabgroup--lead"), o = el.getBoundingClientRect();
      var strip = lead && lead.querySelector(".q-tabs__content"), v = strip ? strip.getBoundingClientRect() : o;
      var tabs = lead ? lead.querySelectorAll(".q-tab") : [];
      out.push({ gid: el.dataset.gid, rect: rect(o), tabsBottom: lead ? lead.getBoundingClientRect().bottom : o.top,
                 strip: { left: v.left, right: v.right }, gap: gap,
                 tabs: Array.prototype.map.call(tabs, function (t) {
                   var r = t.getBoundingClientRect();
                   return { id: t.id, left: r.left, right: r.right };
                 }) });
    });
    return out;
  }

  function half(o, where) {
    var w = o.width / 2, h = o.height / 2;
    if (where === "left") return { left: o.left, top: o.top, width: w, height: o.height };
    if (where === "right") return { left: o.left + w, top: o.top, width: w, height: o.height };
    if (where === "top") return { left: o.left, top: o.top, width: o.width, height: h };
    return { left: o.left, top: o.top + h, width: o.width, height: h };
  }
  /* A side is offered only if both halves (without the gap between them) stay at least a minimum group (DESIGN.md
     "Center"). */
  function allowed(where, o, gap) {
    var g = gap || 0;
    return where === "left" || where === "right" ? (o.width - g) / 2 >= minW() : (o.height - g) / 2 >= minH();
  }

  function tabRow(s, x, source, own) {
    var all = s.tabs.filter(function (t) { return t.id !== source.id; });
    var visible = all.filter(function (t) { return t.left < s.strip.right; });   // hidden on the right (▾) are no target
    var before = null;
    if (x < s.strip.right) {                         // over ▾ and "+": the end
      for (var i = 0; i < visible.length; i++) {
        if ((visible[i].left + visible[i].right) / 2 > x) { before = visible[i]; break; }
      }
      if (!before && all.length > visible.length) before = all[visible.length];   // past the last visible: before the first hidden
    }
    if (own) {                                       // same place in the same row: no zone
      var now = s.tabs.map(function (t) { return t.id; }).indexOf(source.id);
      if (now === (before ? all.indexOf(before) : all.length)) return null;
    }
    var last = visible.length ? visible[visible.length - 1].right : s.strip.left;
    var cx = before && visible.indexOf(before) >= 0 ? Math.max(before.left, s.strip.left) : Math.min(last, s.strip.right);
    return { gid: s.gid, where: "tabs", before: before ? before.id : null, rect: null,
             line: { x: cx, top: s.rect.top + LINE_INSET, bottom: s.tabsBottom - LINE_INSET } };
  }

  /* Drop zone for the pointer (x, y) in window px; `source` = {id, gid} of the dragged tab. null = the drop does
     nothing. */
  function zone(groups, x, y, source) {
    var s = null;
    for (var i = 0; i < groups.length && !s; i++) if (contains(groups[i].rect, x, y)) s = groups[i];
    if (!s) return null;
    var own = s.gid === source.gid;
    if (own && s.tabs.length < 2) return null;       // the only tab by its own group: nothing changes
    if (y < s.tabsBottom) return tabRow(s, x, source, own);
    var o = s.rect, top = s.tabsBottom, h = o.top + o.height - top;
    var fx = (x - o.left) / o.width, fy = h > 0 ? (y - top) / h : 0.5;
    var sides = [["left", fx], ["right", 1 - fx], ["top", fy], ["bottom", 1 - fy]]
      .filter(function (r) { return r[1] < api.BAND && allowed(r[0], o, s.gap); });
    if (sides.length) {                              // in a corner the relatively closer of the allowed sides
      var side = sides.reduce(function (a, b) { return b[1] < a[1] ? b : a; });
      return { gid: s.gid, where: side[0], before: null, rect: half(o, side[0]), line: null };
    }
    return own ? null : { gid: s.gid, where: "center", before: null, rect: rect(o), line: null };
  }

  function element(cls) {
    var el = document.createElement("div");
    el.className = cls;
    el.style.display = "none";
    document.body.appendChild(el);
    return el;
  }
  /* Ghost by the pointer: the tab content (icon, name) without ✕, tooltip and ids. */
  function ghost(tab) {
    var el = element("aw-tabghost"), content = tab.querySelector(".q-tab__content");
    if (content) {
      var k = content.cloneNode(true);
      Array.prototype.forEach.call(k.querySelectorAll(".aw-tab-x, .q-tooltip"), function (x) { x.remove(); });
      Array.prototype.forEach.call(k.querySelectorAll("[id]"), function (x) { x.removeAttribute("id"); });
      k.removeAttribute("id");
      el.appendChild(k);
    }
    return el;
  }
  function place(el, r) {
    el.style.left = r.left + "px"; el.style.top = r.top + "px";
    el.style.width = r.width + "px"; el.style.height = r.height + "px";
    el.style.display = "block";
  }
  /* The click the browser fires after the drop must not activate the tab under the pointer. */
  function swallowClick() {
    function stop(ev) { ev.stopPropagation(); ev.preventDefault(); window.removeEventListener("click", stop, true); }
    window.addEventListener("click", stop, true);
    setTimeout(function () { window.removeEventListener("click", stop, true); }, 0);
  }
  /* After a cancel (Esc, focus lost) the button is still down: the click on a later release must not activate the
     tab. A new press means the release got lost (outside the window) — stop waiting, and that click stays a click. */
  function swallowAfterRelease() {
    function giveUp() {
      window.removeEventListener("pointerup", up, true);
      window.removeEventListener("pointerdown", giveUp, true);
    }
    function up() { giveUp(); swallowClick(); }
    window.addEventListener("pointerup", up, true);
    window.addEventListener("pointerdown", giveUp, true);
  }

  /* `pointerdown` on a center tab. Nothing happens below the threshold (a click stays a click). */
  function start(e) {
    var tab = e.currentTarget;
    if (e.button !== 0 || !tab || (e.target && e.target.closest && e.target.closest(".aw-tab-x"))) return;
    var box = tab.closest(".aw-cgroups"), grp = tab.closest(".aw-cgroup");
    if (!box || !grp) return;
    var source = { id: tab.id, gid: grp.dataset.gid }, x0 = e.clientX, y0 = e.clientY, pid = e.pointerId;
    var running = false, done = false, last = null, gh = null, highlight = null, line = null;

    function show(ev) {
      if (last && last.rect) place(highlight, last.rect); else highlight.style.display = "none";
      if (last && last.line) {
        place(line, { left: last.line.x - 1, top: last.line.top, width: 2,
                      height: last.line.bottom - last.line.top });
      } else line.style.display = "none";
      gh.style.left = (ev.clientX + GHOST_OFFSET) + "px";
      gh.style.top = (ev.clientY + GHOST_OFFSET) + "px";
      gh.style.display = "flex";
    }
    function foreign(ev) { return !!ev && ev.pointerId !== undefined && ev.pointerId !== pid; }   // other finger, pen
    function cancel() { var dragged = running && !done; cleanup(); if (dragged) swallowAfterRelease(); }
    function move(ev) {
      if (foreign(ev)) return;
      if (ev.buttons === 0) { cleanup(); return; }   // the release got lost: cancel, there will be no click
      if (!running) {
        if (Math.abs(ev.clientX - x0) < api.THRESHOLD && Math.abs(ev.clientY - y0) < api.THRESHOLD) return;
        running = true;
        try { tab.setPointerCapture(pid); } catch (err) { /* pointer already released */ }
        document.body.classList.add("aw-dragging");
        tab.classList.add("aw-tab--dragged");
        gh = ghost(tab); highlight = element("aw-tabdrop"); line = element("aw-tabdrop-line");
      }
      if (tab.isConnected === false) { cancel(); return; }   // the tab closed during the drag
      last = zone(api.measure(box), ev.clientX, ev.clientY, source);
      show(ev);
    }
    function drop(ev) {
      if (foreign(ev)) return;
      var z = running ? last : null, dragged = running;
      cleanup();
      if (dragged) swallowClick();
      if (z && typeof window.emitEvent === "function") {
        window.emitEvent("aw_tab_drop", { root: box.id, tab: tab.id, gid: z.gid, where: z.where, before: z.before });
      }
    }
    function key(ev) { if (ev.key === "Escape") cancel(); }
    function interrupted(ev) { if (!foreign(ev)) cleanup(); }   // the browser took the pointer: there will be no click
    function cleanup() {
      if (done) return;
      done = true;
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", drop);
      window.removeEventListener("pointercancel", interrupted);
      window.removeEventListener("keydown", key);
      window.removeEventListener("blur", cancel);
      try { if (tab.hasPointerCapture && tab.hasPointerCapture(pid)) tab.releasePointerCapture(pid); }
      catch (err) { /* the tab is gone */ }
      document.body.classList.remove("aw-dragging");
      tab.classList.remove("aw-tab--dragged");
      [gh, highlight, line].forEach(function (el) { if (el) el.remove(); });
    }
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", drop);
    window.addEventListener("pointercancel", interrupted);
    window.addEventListener("keydown", key);
    window.addEventListener("blur", cancel);
  }

  api = { start: start, zone: zone, measure: measure, THRESHOLD: 4, BAND: 0.25 };
  window.awDrag = api;
})();
