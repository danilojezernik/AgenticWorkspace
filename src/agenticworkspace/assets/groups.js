/* Separators of the split center (EditorGroups, design 2026-11-29-razdeljen-urejevalnik).
   Groups are siblings in the `.aw-cgroups` container, positioned absolutely in % (computed by GroupTree in Python).
   The container carries the tree in `data-layout`; dragging a separator recomputes the positions of all groups in the
   split live (the same formulas as `editor_groups.group_style`/`sep_style`) and on release sends the ratio to the
   server (`aw_group_ratio`). A group never goes below MIN_W × MIN_H px (DESIGN.md "Center"); if there is not enough
   room for both sides, it stays in the middle. */
(function () {
  "use strict";
  var MIN_W = 160, MIN_H = 120;     // px: the tab row still visible plus a few lines of content
  var THRESHOLD = 2;                // px: movement from which the gesture is a drag (a plain click sends nothing)

  function pct(x) { return (Math.round(x * 10000) / 10000) + "%"; }
  function span(start, size) {
    var a = start <= 0.0001 ? "0px" : "var(--aw-gap) / 2";
    var b = start + size >= 99.9999 ? "0px" : "var(--aw-gap) / 2";
    return ["calc(" + pct(start) + " + " + a + ")", "calc(" + pct(size) + " - " + a + " - " + b + ")"];
  }
  function place(node, r, out) {
    if (node.type === "group") { out.groups[node.id] = r; return; }
    out.seps[node.id] = { r: r, horizontal: node.horizontal, ratio: node.ratio };
    if (node.horizontal) {
      var h = r.height * node.ratio / 100;
      place(node.first, { left: r.left, top: r.top, width: r.width, height: h }, out);
      place(node.second, { left: r.left, top: r.top + h, width: r.width, height: r.height - h }, out);
    } else {
      var w = r.width * node.ratio / 100;
      place(node.first, { left: r.left, top: r.top, width: w, height: r.height }, out);
      place(node.second, { left: r.left + w, top: r.top, width: r.width - w, height: r.height }, out);
    }
  }
  /* Minimum size of a subtree in px at its inner ratios: those do not change while an outer separator is dragged, so
     each side of a split in the same direction must get its own size within its share. */
  function minSize(node) {
    if (node.type === "group") return { w: MIN_W, h: MIN_H };
    var a = minSize(node.first), b = minSize(node.second);
    var p = Math.min(Math.max(node.ratio, 1), 99) / 100;
    var along = function (x, y) { return Math.max(x / p, y / (1 - p)); };
    return node.horizontal ? { w: Math.max(a.w, b.w), h: along(a.h, b.h) }
                           : { w: along(a.w, b.w), h: Math.max(a.h, b.h) };
  }
  function find(node, id) {
    if (!node || node.type !== "split") return null;
    if (node.id === id) return node;
    return find(node.first, id) || find(node.second, id);
  }
  function layout(tree) {
    var out = { groups: {}, seps: {} };
    place(tree, { left: 0, top: 0, width: 100, height: 100 }, out);
    return out;
  }
  function apply(box, tree) {
    var out = layout(tree);
    Object.keys(out.groups).forEach(function (id) {
      var el = box.querySelector(':scope > [data-gid="' + id + '"]');
      if (!el) return;
      var r = out.groups[id], x = span(r.left, r.width), y = span(r.top, r.height);
      el.style.left = x[0]; el.style.width = x[1]; el.style.top = y[0]; el.style.height = y[1];
    });
    Object.keys(out.seps).forEach(function (id) {
      var el = box.querySelector(':scope > [data-split="' + id + '"]');
      if (!el) return;
      var s = out.seps[id], r = s.r, x, at;
      if (s.horizontal) {
        x = span(r.left, r.width); at = r.top + r.height * s.ratio / 100;
        el.style.left = x[0]; el.style.width = x[1]; el.style.top = "calc(" + pct(at) + " - var(--aw-gap) / 2)";
      } else {
        x = span(r.top, r.height); at = r.left + r.width * s.ratio / 100;
        el.style.top = x[0]; el.style.height = x[1]; el.style.left = "calc(" + pct(at) + " - var(--aw-gap) / 2)";
      }
    });
  }
  /* Ratio limits (in %) for split `node` with a rectangle of `total` px: both sides at least their minimum size. */
  function limits(node, total) {
    var a = minSize(node.first), b = minSize(node.second);
    var lo = Math.max(5, (node.horizontal ? a.h : a.w) / total * 100);
    var hi = Math.min(95, 100 - (node.horizontal ? b.h : b.w) / total * 100);
    return lo > hi ? [(lo + hi) / 2, (lo + hi) / 2] : [lo, hi];
  }

  /* Bring the active tab of each group into view. When the tab row width changes (split, separator, window, side
     panel) Quasar only recomputes the arrows: the active tab would stay outside the visible strip. The row is also
     observed (ResizeObserver), so this holds on every later width change. */
  var TAB_MARGIN = 2;               // px: horizontal margin of a tab (.aw-tabs .q-tab margin)
  var observer = null, observed = [];
  function show(c) {
    var t = c.querySelector(".q-tab--active");
    if (!t) return;
    var cr = c.getBoundingClientRect(), tr = t.getBoundingClientRect();
    if (!cr.width) return;            // hidden row (e.g. a project tab in the background): nothing to scroll
    if (tr.left - TAB_MARGIN < cr.left) c.scrollLeft -= cr.left - (tr.left - TAB_MARGIN);
    else if (tr.right + TAB_MARGIN > cr.right) c.scrollLeft += tr.right + TAB_MARGIN - cr.right;
  }
  /* A closed group: stop observing its row and do not keep it in memory. */
  function forget(c) {
    var i = observed.indexOf(c);
    if (i < 0) return;
    observer.unobserve(c);
    observed.splice(i, 1);
  }
  function reveal(box) {
    if (typeof box === "string") box = document.getElementById(box);
    if (!box) return;
    window.requestAnimationFrame(function () {
      observed.filter(function (x) { return x.isConnected === false; }).forEach(forget);
      Array.prototype.forEach.call(box.querySelectorAll(":scope > .aw-cgroup .q-tabs__content"), function (c) {
        show(c);
        if (window.ResizeObserver && observed.indexOf(c) < 0) {
          observer = observer || new window.ResizeObserver(function (entries) {
            entries.forEach(function (v) {   // on removal the size changes to 0: unobserve at once
              if (v.target.isConnected === false) forget(v.target); else show(v.target);
            });
          });
          observed.push(c);
          observer.observe(c);
        }
      });
    });
  }

  function drag(e) {
    var sep = e.currentTarget;
    if (e.button !== 0 || !sep) return;
    var box = sep.parentElement, tree;
    try { tree = JSON.parse(box.dataset.layout || "null"); } catch (err) { return; }
    var node = find(tree, sep.dataset.split);
    if (!node) return;
    e.preventDefault();
    var rect = box.getBoundingClientRect(), sr = layout(tree).seps[node.id].r;
    var total = node.horizontal ? rect.height * sr.height / 100 : rect.width * sr.width / 100;
    var start = node.horizontal ? rect.top + rect.height * sr.top / 100 : rect.left + rect.width * sr.left / 100;
    if (total <= 0) return;
    var lim = limits(node, total), x0 = e.clientX, y0 = e.clientY, running = false;
    try { sep.setPointerCapture(e.pointerId); } catch (err) { /* pointer already released */ }
    sep.classList.add("aw-cgroup-sep--active");
    function move(ev) {
      if (!running && Math.abs(ev.clientX - x0) < THRESHOLD && Math.abs(ev.clientY - y0) < THRESHOLD) return;
      running = true;
      var pos = node.horizontal ? ev.clientY : ev.clientX;
      node.ratio = Math.min(lim[1], Math.max(lim[0], (pos - start) / total * 100));
      apply(box, tree);
    }
    function up() {
      sep.removeEventListener("pointermove", move);
      sep.removeEventListener("pointerup", up);
      sep.removeEventListener("pointercancel", up);
      sep.classList.remove("aw-cgroup-sep--active");
      if (running && typeof window.emitEvent === "function") {
        window.emitEvent("aw_group_ratio", { root: box.id, split: node.id, ratio: node.ratio });
      }
    }
    sep.addEventListener("pointermove", move);
    sep.addEventListener("pointerup", up);
    sep.addEventListener("pointercancel", up);
  }

  window.awGroups = { drag: drag, limits: limits, minSize: minSize, layout: layout, reveal: reveal,
                       MIN_W: MIN_W, MIN_H: MIN_H };
})();
