// Links between the side pane and the result of the Merge Tool: colored bands (SVG) between matching parts of code,
// buttons next to each change and synchronized scrolling. Positions come from the editors' actual lines
// (CodeMirror: lineBlockAt / documentTop), links and anchors from Python (merge/view.py) — nothing is decorative.
export default {
  template: `
    <div ref="root" :class="['aw-mg', 'aw-mg--' + side]">
      <svg class="aw-mg-svg" aria-hidden="true" focusable="false">
        <defs><clipPath :id="clipId"><rect x="-2" :y="clip[0]" width="200%" :height="Math.max(0, clip[1] - clip[0])"/></clipPath></defs>
        <g :clip-path="'url(#' + clipId + ')'">
          <path v-for="p in paths" :key="p.id" :d="p.d" :class="p.cls"/>
        </g>
      </svg>
      <button v-for="b in buttons" :key="b.key" type="button" :class="['aw-mg-btn', b.cls]"
              :style="{ top: b.y + 'px' }" :aria-label="b.label" :title="b.label"
              @click="$emit('act', { link: b.link, act: b.act })">{{ b.glyph }}</button>
    </div>`,
  props: {
    pane: String, // id of the side's ui.codemirror element
    result: String, // id of the result's ui.codemirror element
    side: String, // left | right (where the side pane is relative to the result)
    links: Array, // [{id, side:[s,e], result:[s,e], cls, acts:[{act, glyph, label}]}]
    anchors: Array, // [[side line, result line], ...]
    current: String,
  },
  data() {
    return { paths: [], buttons: [], clip: [0, 0], clipId: "aw-mg-clip-" + Math.random().toString(36).slice(2) };
  },
  mounted() {
    this.expect = {};
    this.exactUntil = 0;
    this.tries = 0;
    this.attach();
  },
  unmounted() {
    this.detach();
  },
  watch: {
    links() { this.schedule(); },
    current() { this.schedule(); },
    pane() { this.detach(); this.tries = 0; this.attach(); },
    result() { this.detach(); this.tries = 0; this.attach(); },
  },
  methods: {
    view(id) {
      const el = id && typeof getElement === "function" ? getElement(id) : null;
      return el && el.editor ? el.editor : null;
    },
    attach() {
      const a = this.view(this.pane);
      const r = this.view(this.result);
      if (!a || !r) {
        if (this.tries++ < 400) this.retry = setTimeout(() => this.attach(), 50);
        return;
      }
      this.a = a;
      this.r = r;
      this.onA = () => this.scrolled("a");
      this.onR = () => this.scrolled("r");
      a.scrollDOM.addEventListener("scroll", this.onA, { passive: true });
      r.scrollDOM.addEventListener("scroll", this.onR, { passive: true });
      this.ro = new ResizeObserver(() => this.schedule());
      this.ro.observe(this.$refs.root);
      this.ro.observe(a.dom);
      this.ro.observe(r.dom);
      // content changes (editing, new content, decorations) change the line heights
      this.mo = new MutationObserver(() => this.schedule());
      for (const v of [a, r]) this.mo.observe(v.contentDOM, { childList: true, subtree: true, characterData: true });
      // the gutter is redrawn even without a content change (folding, scrolling): the number tones must follow
      for (const v of [a, r]) {
        const g = v.dom.querySelector(".cm-gutters");
        if (g) this.mo.observe(g, { childList: true, subtree: true, characterData: true });
      }
      this.schedule();
      this.$emit("ready"); // both editors are in the browser: the server may reveal the first conflict
    },
    detach() {
      clearTimeout(this.retry);
      clearTimeout(this.syncT);
      this.exactUntil = 0;
      this.expect = {};
      if (this.raf) cancelAnimationFrame(this.raf);
      this.raf = null;
      if (this.a) this.a.scrollDOM.removeEventListener("scroll", this.onA);
      if (this.r) this.r.scrollDOM.removeEventListener("scroll", this.onR);
      if (this.ro) this.ro.disconnect();
      if (this.mo) this.mo.disconnect();
      this.tint(this.a, []);
      if (this.side === "left") this.tint(this.r, []);
      this.a = this.r = this.ro = this.mo = null;
    },
    schedule() {
      if (!this.raf) this.raf = requestAnimationFrame(() => this.draw());
    },
    // top edge of line bound `n` (from 0) in screen coordinates; n == line count → bottom edge of the last
    y(view, n) {
      const doc = view.state.doc;
      if (n < doc.lines) return view.documentTop + view.lineBlockAt(doc.line(n + 1).from).top;
      return view.documentTop + view.lineBlockAt(doc.line(doc.lines).from).bottom;
    },
    draw() {
      this.raf = null;
      const root = this.$refs.root;
      if (!root || !this.a || !this.r || !this.a.dom.isConnected || !this.r.dom.isConnected) return;
      const box = root.getBoundingClientRect();
      const w = box.width;
      const ra = this.a.scrollDOM.getBoundingClientRect();
      const rr = this.r.scrollDOM.getBoundingClientRect();
      const top = Math.max(ra.top, rr.top) - box.top;
      const bottom = Math.min(ra.bottom, rr.bottom) - box.top;
      this.clip = [top, bottom];
      const left = this.side === "left"; // the side pane is left of this gutter, the result right
      // the curve runs between the edges (pa → pr); the straight parts (xa, xr) also cover the host's 1 px
      // border so it does not cut the band
      const pa = left ? 0 : w;
      const pr = left ? w : 0;
      const xa = left ? -1 : w + 1;
      const xr = left ? w + 1 : -1;
      const mid = w / 2;
      const lh = this.a.defaultLineHeight || 18;
      const paths = [];
      const buttons = [];
      const bandsA = []; // colored line numbers: the side pane
      const bandsR = []; // … and the result
      for (const k of this.links || []) {
        const a0 = this.y(this.a, k.side[0]) - box.top;
        const a1 = this.y(this.a, k.side[1]) - box.top;
        const r0 = this.y(this.r, k.result[0]) - box.top;
        const r1 = this.y(this.r, k.result[1]) - box.top;
        const cur = k.id === this.current;
        if (a1 - a0 >= 1) bandsA.push([a0 + box.top, a1 + box.top, k.cls, cur]);
        // the result of a resolved conflict has the "applied" tone, even when this gutter belongs to the unused side
        if (r1 - r0 >= 1) bandsR.push([r0 + box.top, r1 + box.top, k.cls === "other" || k.cls === "manual" ? "used" : k.cls, cur]);
        if (Math.max(a1, r1) < top - 4 || Math.min(a0, r0) > bottom + 4) continue;
        const upper = `M${xa},${a0} H${pa} C${mid},${a0} ${mid},${r0} ${pr},${r0} H${xr}`;
        if (a1 - a0 < 1 && r1 - r0 < 1) {
          paths.push({ id: k.id, d: upper, cls: `aw-mg-p aw-mg-p--line aw-mg-p--${k.cls}` });
        } else {
          const d = `${upper} V${r1} H${pr} C${mid},${r1} ${mid},${a1} ${pa},${a1} H${xa} Z`;
          paths.push({ id: k.id, d, cls: `aw-mg-p aw-mg-p--${k.cls}` });
          // current conflict: the same shape once more with a light tone (like the lines in the editors)
          if (cur) paths.push({ id: k.id + ":cur", d, cls: "aw-mg-p aw-mg-p--cur" });
        }
        (k.acts || []).forEach((act, i) => {
          const by = Math.round(a0 + Math.max(0, (lh - 20) / 2)); // middle of the part's first line (button 20 px)
          if (by < top || by > bottom - 20) return;
          buttons.push({ key: k.id + ":" + act.act, link: k.id, act: act.act, glyph: act.glyph, label: act.label,
                         cls: (act.cls || "") + " aw-mg-btn--" + i, y: by });
        });
      }
      this.paths = paths;
      this.buttons = buttons;
      // line numbers along the band get the same tone; the result colors only its left gutter (numbers)
      this.tint(this.a, bandsA);
      if (left) this.tint(this.r, bandsR);
    },
    // The band tone is painted on the editor's whole gutter (line numbers and folding) as a multi-layer
    // background, not on single cells: cells are missing for lines without a number (conflict markers) and in the
    // folding column, so white gaps would remain there. The gutter scrolls with the content, so the coordinates
    // are relative to its top edge.
    tint(view, bands) {
      const g = view && view.dom.querySelector(".cm-gutters");
      if (!g) return;
      const top = g.getBoundingClientRect().top;
      const vis = view.scrollDOM.getBoundingClientRect(); // layers only for the visible part (± window height)
      const fill = {
        conf: "var(--aw-mg-conf-bg)", used: "var(--aw-done-bg)", other: "var(--aw-mg-del-bg)", manual: "var(--aw-mg-del-bg)",
        added: "var(--aw-mg-add-bg)", deleted: "var(--aw-mg-del-bg)", "modified-ok": "var(--aw-mg-mod-bg)",
        "added-ok": "var(--aw-mg-add-bg)", "deleted-ok": "var(--aw-mg-del-bg)",
      };
      const layers = [];
      for (const [y0, y1, cls, cur] of bands) {
        if (y1 < vis.top - vis.height || y0 > vis.bottom + vis.height) continue;
        const t0 = Math.round(y0 - top); // both edges rounded separately: neighboring bands touch without a gap
        const at = `0 ${t0}px / 100% ${Math.round(y1 - top) - t0}px no-repeat`;
        if (cur) layers.push(`linear-gradient(var(--aw-mg-sel) 0 0) ${at}`);
        const c = fill[cls] || "var(--aw-mg-mod-bg)";
        layers.push(`linear-gradient(${c} 0 0) ${at}`);
      }
      const want = layers.length ? layers.join(",") + ",var(--aw-code)" : "";
      if (g.__awTint === want) return;
      g.__awTint = want;
      // the style sets the gutter background with !important, so the inline style must be so too
      if (want) g.style.setProperty("background", want, "important");
      else g.style.removeProperty("background");
    },
    // --- synchronized scrolling: the line in the middle of the visible part is mapped through the anchors ---
    scrolled(which) {
      const src = which === "a" ? this.a : this.r;
      const dst = which === "a" ? this.r : this.a;
      if (!src || !dst) return;
      const exp = this.expect[which];
      delete this.expect[which];
      // a result scroll soon after a programmatic reveal is the reveal itself (it may come later than the `sync` delay)
      const exact = which === "r" && performance.now() < this.exactUntil;
      if (exp === undefined || Math.abs(src.scrollDOM.scrollTop - exp) >= 2) {
        this.follow(src, dst, which === "a", exact);
        if (exact) this.exactUntil = 0; // a reveal is a single scroll: the next ones are the user's
      }
      this.schedule();
    },
    map(x, fromPane) {
      const an = this.anchors || [];
      const i0 = fromPane ? 0 : 1;
      const i1 = 1 - i0;
      let last = null;
      for (let k = 0; k < an.length - 1; k++) {
        const p = an[k];
        const q = an[k + 1];
        if (q[i0] === p[i0]) continue;
        last = [p, q];
        if (x < q[i0]) {
          if (x <= p[i0]) return p[i1];
          return p[i1] + ((x - p[i0]) / (q[i0] - p[i0])) * (q[i1] - p[i1]);
        }
      }
      if (!last) return x;
      return last[1][i1] + (x - last[1][i0]);
    },
    // after a programmatic reveal of a conflict in the result: the side is placed by the anchors. The editor
    // performs the reveal only on one of the next renders: if the result moves then, its scroll event aligns the
    // side (`scrolled`, without edge shortcuts in this window); the delay below covers a result that does not move
    sync() {
      clearTimeout(this.syncT);
      this.exactUntil = performance.now() + 1000;
      this.syncT = setTimeout(() => {
        if (!this.a || !this.r) return;
        this.follow(this.r, this.a, false, true);
        this.schedule();
      }, 80);
    },
    // exact: no edge shortcuts — with the result at the top or bottom, the side's conflict must still show
    follow(src, dst, fromPane, exact) {
      const s = src.scrollDOM;
      const d = dst.scrollDOM;
      let want;
      if (!exact && s.scrollTop <= 0) want = 0;
      else if (!exact && s.scrollTop + s.clientHeight >= s.scrollHeight - 1) want = d.scrollHeight;
      else {
        const sr = s.getBoundingClientRect();
        const midY = sr.top + s.clientHeight / 2;
        const blk = src.lineBlockAtHeight(midY - src.documentTop);
        const line = src.state.doc.lineAt(blk.from).number - 1;
        const frac = blk.height ? Math.min(1, Math.max(0, (midY - src.documentTop - blk.top) / blk.height)) : 0;
        const t = Math.max(0, this.map(line + frac, fromPane));
        const n = Math.min(dst.state.doc.lines - 1, Math.floor(t));
        const tb = dst.lineBlockAt(dst.state.doc.line(n + 1).from);
        const ty = dst.documentTop + tb.top + Math.min(1, t - n) * tb.height;
        const dr = d.getBoundingClientRect();
        want = d.scrollTop + ty - (dr.top + d.clientHeight / 2);
      }
      const before = d.scrollTop;
      d.scrollTop = Math.max(0, want);
      if (Math.abs(d.scrollTop - before) >= 1) this.expect[fromPane ? "r" : "a"] = d.scrollTop;
    },
  },
};
