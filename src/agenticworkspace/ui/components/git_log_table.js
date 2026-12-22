// Git Log table with a branch graph. Only visible rows are drawn (fixed row height), so it stays fast even with a
// long history. Python computes the graph (columns, nodes, child → parent edges) (git/log.py: layout).
const LANE = 14;
const PAD = 9;
// commit label (JetBrains Log): a "tag" outline with a point on the left, coloured by the ref kind (CSS)
const TAG = "M5.3 3h7.2A1.5 1.5 0 0 1 14 4.5v7a1.5 1.5 0 0 1-1.5 1.5H5.3a1.5 1.5 0 0 1-1.13-.51L1.4 9.3a2 2 0 0 1 0-2.6l2.77-3.19A1.5 1.5 0 0 1 5.3 3Z";
const ORDER = { local: 1, tag: 2, remote: 3, head: 0 };

// Tooltip part of one ref: a whole catalog sentence per kind; " (HEAD)" marks a checked-out ref that is not a branch.
function refTitle(name, kind, cur) {
  const texts = {
    local: cur ? window.AW_TEXT.git_log.ref_local_current : window.AW_TEXT.git_log.ref_local,
    remote: window.AW_TEXT.git_log.ref_remote,
    tag: window.AW_TEXT.git_log.ref_tag,
    head: window.AW_TEXT.git_log.ref_head,
  };
  const text = texts[kind] ? texts[kind].replace("{name}", () => name) : name + " — " + kind;    // `$&` stays literal
  return kind !== "local" && cur ? text + " (HEAD)" : text;
}

// A local branch and remote ones with the same name are one label ("origin & dev"); the current branch comes first.
export function refLabels(refs) {
  const out = [];
  const locals = new Map();
  for (const [name, kind, cur] of refs || []) {
    if (kind !== "local") continue;
    const l = { key: "l:" + name, kind, cur: !!cur, name, remotes: [], parts: [refTitle(name, kind, cur)] };
    locals.set(name, l);
    out.push(l);
  }
  for (const [name, kind, cur] of refs || []) {
    if (kind === "local") continue;
    if (kind === "remote") {
      const i = name.indexOf("/");
      const remote = i > 0 ? name.slice(0, i) : name;
      const short = i > 0 ? name.slice(i + 1) : name;
      if (short === "HEAD") continue;
      const l = locals.get(short);
      if (l) {
        l.remotes.push(remote);
        l.parts.push(refTitle(name, kind, false));
        continue;
      }
    }
    out.push({ key: kind + ":" + name, kind, cur: !!cur, name, remotes: [], parts: [refTitle(name, kind, cur)] });
  }
  for (const l of out) {
    l.text = l.remotes.length ? l.remotes.join(" & ") + " & " + l.name : l.name;
    l.title = l.parts.join(" · ");
  }
  out.sort((a, b) => (b.cur - a.cur) || (ORDER[a.kind] - ORDER[b.kind]));
  return out;
}

export default {
  template: `
    <div ref="box" class="aw-lg" tabindex="0" role="grid" :aria-label="gridLabel" :aria-rowcount="rows.length"
         :aria-activedescendant="selected ? 'aw-lg-' + selected : null" @scroll.passive="onScroll" @keydown="onKey">
      <div class="aw-lg-spacer" :style="{ height: rows.length * rh + 'px' }">
        <div v-for="r in visible" :key="r.sha" :id="'aw-lg-' + r.sha" role="row"
             :aria-selected="r.sha === selected ? 'true' : 'false'"
             :class="['aw-lg-row', { 'aw-lg-row--on': r.sha === selected, 'aw-lg-row--head': r.head, 'aw-lg-row--dim': r.dim }]"
             :style="{ top: r.i * rh + 'px', height: rh + 'px' }"
             @click="select(r.sha)" @dblclick="$emit('open', { sha: r.sha })">
          <div class="aw-lg-msg" role="gridcell">
            <svg v-if="graph" class="aw-lg-graph" :width="gw" :height="rh" aria-hidden="true" focusable="false">
              <path v-for="(e, k) in r.edges" :key="k" :d="e.d" :class="'aw-lg-e aw-lg-c' + e.c"/>
              <circle :cx="r.cx" :cy="rh / 2" :r="r.head ? 5 : r.merge ? 3.5 : 4" :class="['aw-lg-n', 'aw-lg-c' + r.color]"/>
              <circle v-if="r.head" class="aw-lg-hole" :cx="r.cx" :cy="rh / 2" r="2.2"/>
            </svg>
            <span class="aw-lg-subject" :title="r.subject">{{ r.subject }}</span>
            <span v-if="r.labels.length" class="aw-lg-refs">
              <span v-for="l in r.labels" :key="l.key" :class="['aw-lg-ref', 'aw-lg-ref--' + l.kind, { 'aw-lg-ref--cur': l.cur }]"
                    :title="l.title">
                <svg class="aw-lg-ref-ic" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path :d="tag"/></svg>
                <span class="aw-lg-ref-name">{{ l.text }}</span>
              </span>
            </span>
          </div>
          <div class="aw-lg-author" role="gridcell" :title="r.author">{{ r.author }}</div>
          <div class="aw-lg-date" role="gridcell" :title="r.date"><span class="aw-lg-dl">{{ r.date }}</span><span class="aw-lg-ds">{{ r.dshort || r.date }}</span></div>
          <div class="aw-lg-hash" role="gridcell">{{ r.short }}</div>
        </div>
      </div>
    </div>`,
  props: {
    rows: Array, // [{sha, short, subject, author, date, dshort, refs:[[name, kind, current]], head, merge, dim, g:[col, color, width, edges]}]
    selected: String,
    graph: Boolean,
  },
  emits: ["select", "open", "more"],
  data() {
    return { top: 0, height: 600, rh: 24, tag: TAG };
  },
  computed: {
    gridLabel() {
      return window.AW_TEXT.git_log.label;
    },
    gw() {
      let w = 1;
      for (const r of this.rows || []) if (r.g && r.g[2] > w) w = r.g[2];
      return PAD * 2 + Math.min(w, 24) * LANE - LANE + 2;
    },
    visible() {
      const rows = this.rows || [];
      const first = Math.max(0, Math.floor(this.top / this.rh) - 8);
      const last = Math.min(rows.length, Math.ceil((this.top + this.height) / this.rh) + 8);
      const out = [];
      const h = this.rh;
      const x = (c) => PAD + c * LANE;
      const y = (v) => (v * h) / 2;
      for (let i = first; i < last; i++) {
        const r = rows[i];
        const g = r.g || [0, 0, 1, []];
        const edges = (g[3] || []).map((e) => {
          const [x1, y1, x2, y2, c] = e;
          const a = x(x1), b = x(x2), ya = y(y1), yb = y(y2);
          const d = a === b ? `M${a},${ya} L${b},${yb}` : `M${a},${ya} C${a},${(ya + yb) / 2} ${b},${(ya + yb) / 2} ${b},${yb}`;
          return { d, c };
        });
        out.push({ ...r, i, edges, cx: x(g[0]), color: g[1], labels: refLabels(r.refs) });
      }
      return out;
    },
  },
  mounted() {
    const v = getComputedStyle(this.$refs.box).getPropertyValue("--aw-row-h");
    if (parseInt(v)) this.rh = parseInt(v);
    this.ro = new ResizeObserver(() => (this.height = this.$refs.box ? this.$refs.box.clientHeight : 600));
    this.ro.observe(this.$refs.box);
    this.height = this.$refs.box.clientHeight || 600;
  },
  unmounted() {
    if (this.ro) this.ro.disconnect();
  },
  watch: {
    selected() {
      this.$nextTick(() => this.reveal());
    },
  },
  methods: {
    onScroll() {
      const box = this.$refs.box;
      this.top = box.scrollTop;
      if (box.scrollTop + box.clientHeight >= box.scrollHeight - this.rh * 4 && !this.asked) {
        this.asked = true;
        this.$emit("more", {});
        setTimeout(() => (this.asked = false), 1500);
      }
    },
    select(sha) {
      this.$emit("select", { sha });
    },
    index() {
      return (this.rows || []).findIndex((r) => r.sha === this.selected);
    },
    reveal() {
      const i = this.index();
      const box = this.$refs.box;
      if (i < 0 || !box) return;
      const y = i * this.rh;
      if (y < box.scrollTop) box.scrollTop = y;
      else if (y + this.rh > box.scrollTop + box.clientHeight) box.scrollTop = y + this.rh - box.clientHeight;
    },
    onKey(e) {
      const rows = this.rows || [];
      if (!rows.length) return;
      let i = this.index();
      const page = Math.max(1, Math.floor(this.$refs.box.clientHeight / this.rh) - 1);
      if (e.key === "ArrowDown") i = Math.min(rows.length - 1, i + 1);
      else if (e.key === "ArrowUp") i = Math.max(0, i < 0 ? 0 : i - 1);
      else if (e.key === "PageDown") i = Math.min(rows.length - 1, i + page);
      else if (e.key === "PageUp") i = Math.max(0, i - page);
      else if (e.key === "Home") i = 0;
      else if (e.key === "End") i = rows.length - 1;
      else if (e.key === "Enter" && i >= 0) {
        this.$emit("open", { sha: rows[i].sha });
        e.preventDefault();
        return;
      } else return;
      e.preventDefault();
      this.select(rows[i].sha);
    },
  },
};
