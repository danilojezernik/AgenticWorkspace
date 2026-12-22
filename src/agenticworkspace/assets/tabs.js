/* Tab rows (center and dock, DESIGN §6.3): no arrows — the ▾ menu lists the tabs that are not visible, and the
   vertical wheel scrolls the row sideways. Local, no dependencies. */
(function () {
  "use strict";
  var TOL = 1;                      // px: a tab cut off by less still counts as visible (rounding)

  /* Ids of the tabs (`.q-tab`) of the row next to the ▾ button that are not fully inside the visible strip — in row
     order. */
  function hidden(btn) {
    var c = btn.parentElement && btn.parentElement.querySelector(":scope > .aw-tabs .q-tabs__content");
    if (!c) return [];
    var cr = c.getBoundingClientRect(), ids = [];
    Array.prototype.forEach.call(c.querySelectorAll(".q-tab"), function (t) {
      var r = t.getBoundingClientRect();
      if (r.left < cr.left - TOL || r.right > cr.right + TOL) ids.push(t.id);
    });
    return ids;
  }

  /* Vertical wheel over a row that can scroll → horizontal scroll. Shift, Ctrl (window zoom) and horizontal scrolling
     (touchpad) stay the browser's; over a row without overflow the page/editor scrolls as before. */
  function wheel(e) {
    if (e.shiftKey || e.ctrlKey || !e.deltaY || Math.abs(e.deltaX) > Math.abs(e.deltaY)) return;
    var c = e.target && e.target.closest ? e.target.closest(".aw-tabs .q-tabs__content") : null;
    if (!c || c.scrollWidth <= c.clientWidth) return;
    c.scrollLeft += e.deltaY;
    e.preventDefault();
  }

  /* Non-passive `wheel` (needed for preventDefault) only on the tab row: on the document every scroll (terminal,
     editor, tree) would wait for the main thread. The row gets it on the first pointer entry, once. */
  function bind(e) {
    var c = e.target && e.target.closest ? e.target.closest(".aw-tabs .q-tabs__content") : null;
    if (!c || c.awWheel) return;
    c.awWheel = true;
    c.addEventListener("wheel", wheel, { passive: false });
  }

  /* Project tabs in the top bar (div `.aw-ptabs`, not q-tabs): class `aw-ptabs--overflow` when they do not fit (shows
     the ▾ of all projects), and the selected project inside the visible strip. The row stays, a redraw only replaces
     the children, so a ResizeObserver (size) and a MutationObserver (children) watch it. The selected one scrolls into
     the visible strip on a size change (`align`) or a new selection, not on every class change — a manual wheel
     scroll stays. */
  function fitProjects(c, align) {
    var over = c.scrollWidth > c.clientWidth + TOL;
    c.classList.toggle("aw-ptabs--overflow", over);
    var on = c.querySelector(".aw-ptab--on");
    var moved = on !== c.awSelected;
    c.awSelected = on;
    if (!over || !on || !(align || moved)) return;
    var cr = c.getBoundingClientRect(), r = on.getBoundingClientRect();
    if (r.left < cr.left) c.scrollLeft -= cr.left - r.left;
    else if (r.right > cr.right) c.scrollLeft += r.right - cr.right;
  }

  function watchProjects() {
    var c = document.querySelector(".aw-title .aw-ptabs");
    if (!c || c.awObserved || !window.ResizeObserver) return !!c;
    c.awObserved = true;
    new ResizeObserver(function () { fitProjects(c, true); }).observe(c);
    new MutationObserver(function () { fitProjects(c, false); }).observe(c, { childList: true, subtree: true,
                                                                            attributes: true,
                                                                            attributeFilter: ["class"] });
    c.addEventListener("wheel", function (e) {
      if (e.shiftKey || e.ctrlKey || !e.deltaY || c.scrollWidth <= c.clientWidth) return;
      c.scrollLeft += e.deltaY;
      e.preventDefault();
    }, { passive: false });
    fitProjects(c, true);
    return true;
  }

  window.awTabs = { hidden: hidden, wheel: wheel, fitProjects: fitProjects };
  document.addEventListener("pointerover", bind, { passive: true });
  // the project row appears while the page is built (NiceGUI/Vue): watch the document until it shows up — but at most
  // WAIT_MS; pages without it (start screen) do not carry the observer all the time
  var WAIT_MS = 30000;
  if (!watchProjects()) {
    var waiter = new MutationObserver(function () { if (watchProjects()) waiter.disconnect(); });
    waiter.observe(document.documentElement, { childList: true, subtree: true });
    setTimeout(function () { waiter.disconnect(); }, WAIT_MS);
  }
})();
