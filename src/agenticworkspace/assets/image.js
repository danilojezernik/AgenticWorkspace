/* Image preview in the center (design 2026-11-29-predogled-slik): fit, zoom around the pointer, crisp pixels.
   The `.aw-image` surface (padding MARGIN) holds one `<img>`: `data-kind` raster|svg, for SVG also `data-w`/`data-h`
   (0 = unknown). The percent label lives in the file bar (`data-percent` = its html id). State is kept per surface
   html id, so it survives when the tab is drawn again (moved to another group). Local, no dependencies. */
(function () {
  "use strict";
  var MIN = 0.05, MAX = 32, STEP = 1.25, MARGIN = 16;
  var states = {};

  function state(s) { return states[s.id] || (states[s.id] = { z: 1, fit: true, w: 0, h: 0 }); }
  function clamp(z) { return Math.min(MAX, Math.max(MIN, z)); }

  /* Image size from the state. A hidden panel (keep-alive, layout restore) measures 0 — do nothing then, otherwise
     "Fit" would knock the zoom down to 5 %; the ResizeObserver applies it once the panel shows. */
  function apply(s) {
    var st = state(s), img = s.querySelector("img");
    if (!img || !s.clientWidth || !s.clientHeight) return;
    var cw = Math.max(1, s.clientWidth - 2 * MARGIN), ch = Math.max(1, s.clientHeight - 2 * MARGIN);
    var known = st.w > 0 && st.h > 0;
    if (st.fit) st.z = known ? clamp(Math.min(1, cw / st.w, ch / st.h)) : 1;
    img.style.width = (known ? st.w : cw) * st.z + "px";       // 100 % = one image pixel per CSS pixel
    img.style.height = (known ? st.h : ch) * st.z + "px";
    var crisp = img.dataset.kind === "raster" && st.z * (window.devicePixelRatio || 1) >= 2;
    img.style.imageRendering = crisp ? "pixelated" : "";
    var label = document.getElementById(s.dataset.percent);
    if (label) label.textContent = (window.AW_TEXT.image.percent).replace("{n}", Math.round(st.z * 100));
  }

  /* New zoom; the point (x, y) — the surface center by default — stays under the pointer. */
  function setZoom(s, z, x, y) {
    var st = state(s), img = s.querySelector("img");
    if (!img) return;
    if (x === undefined) {
      var r = s.getBoundingClientRect();
      x = r.left + s.clientWidth / 2;
      y = r.top + s.clientHeight / 2;
    }
    var before = img.getBoundingClientRect(), px = (x - before.left) / st.z, py = (y - before.top) / st.z;
    st.z = clamp(z);
    st.fit = false;
    apply(s);
    var after = img.getBoundingClientRect();
    s.scrollLeft += after.left + px * st.z - x;
    s.scrollTop += after.top + py * st.z - y;
  }

  function step(s, direction, x, y) {
    var z = state(s).z;
    setZoom(s, direction > 0 ? z * STEP : z / STEP, x, y);
  }
  function actual(s) { setZoom(s, 1); }
  function fit(s) { state(s).fit = true; apply(s); }

  /* `load` on <img> (ImageView sends the size to the server). Reloading the last good image after an error is not a
     new image: returns null, so the server does not hide the "SVG is not valid right now" note. */
  function loaded(img) {
    var s = img.closest ? img.closest(".aw-image") : null;
    if (!s) return null;
    if (img.awRestoring) {
      img.awRestoring = false;
      apply(s);
      return null;
    }
    var st = state(s), svg = img.dataset.kind === "svg";
    st.w = (svg ? parseFloat(img.dataset.w) : img.naturalWidth) || 0;     // SVG: the browser size is unreliable
    st.h = (svg ? parseFloat(img.dataset.h) : img.naturalHeight) || 0;
    img.awLastGood = img.src;
    img.style.visibility = "";
    attach(s);              // a surface created under a resting pointer is never reached by `pointerover`
    if (!s.awObserved && typeof window.ResizeObserver === "function") {
      s.awObserved = true;
      new window.ResizeObserver(function () { if (state(s).fit) apply(s); }).observe(s);
    }
    apply(s);
    return [st.w, st.h];
  }

  /* `error` on <img>: an invalid SVG while typing — the last good image stays. Without one (invalid already on
     open) the image is hidden, so the browser shows no broken icon; the first valid one shows it (`loaded`). */
  function error(img) {
    if (img.awLastGood && img.src !== img.awLastGood) {
      img.awRestoring = true;
      img.src = img.awLastGood;
    } else if (!img.awLastGood) {
      img.style.visibility = "hidden";
    }
  }

  /* Ctrl+wheel over the surface only zooms around the pointer; without Ctrl the browser scrolls (Shift = sideways).
     Zoom is proportional to `deltaY`: a wheel notch (100) = ×1.25, and a touchpad pinch (many tiny events) does not
     jump to the limit. `deltaMode` 1 (lines) ≈ 33 px per line, like Chromium. */
  function wheel(e) {
    if (!e.ctrlKey || !e.deltaY || !e.currentTarget) return;
    e.preventDefault();
    var d = e.deltaMode === 1 ? e.deltaY * 100 / 3 : e.deltaY;
    setZoom(e.currentTarget, state(e.currentTarget).z * Math.pow(STEP, -d / 100), e.clientX, e.clientY);
  }

  /* Keys with focus in the surface (tabindex=0); preventDefault, so the window does not zoom. */
  function key(e) {
    if (!e.ctrlKey || e.altKey || e.metaKey) return;
    var s = e.target && e.target.closest ? e.target.closest(".aw-image") : null;
    if (!s) return;
    if (e.key === "=" || e.key === "+") step(s, 1);
    else if (e.key === "-") step(s, -1);
    else if (e.key === "0") actual(s);
    else return;
    e.preventDefault();
  }

  /* Non-passive `wheel` only on the surface (like tabs.js): on the document every scroll would wait for the main
     thread. */
  function attach(s) {
    if (!s || s.awWheel) return;
    s.awWheel = true;
    s.addEventListener("wheel", wheel, { passive: false });
  }
  function onPointerOver(e) { attach(e.target && e.target.closest ? e.target.closest(".aw-image") : null); }

  window.awImage = {
    loaded: loaded, error: error, step: step, actual: actual, fit: fit, apply: apply,
    wheel: wheel, key: key, state: state, MIN: MIN, MAX: MAX, STEP: STEP, MARGIN: MARGIN,
  };
  document.addEventListener("pointerover", onPointerOver, { passive: true });
  document.addEventListener("keydown", key);
})();
