// Table of SQLite database rows (read-only view, ui/components/db_view.py): a table page (up to 100 rows) or
// a query result (up to 1000). Python prepares the cells (`cell`): [text, kind] — "" text, "n" NULL,
// "#" number, "b" BLOB. The header sorts (table page only); a double click or Enter on a cell opens the whole value.
// Keyboard: the table is one Tab stop, the arrows move the active cell (aria-activedescendant); Ctrl+C emits
// "copy" with the active cell (Python prepares the value — the cell holds only shortened text).
export default {
  template: `
    <div ref="box" class="aw-db-grid" tabindex="0" role="grid" :aria-label="label"
         :aria-rowcount="(rows || []).length + 1" :aria-colcount="(columns || []).length + 1"
         :aria-activedescendant="active ? cellId(active[0], active[1]) : null" @keydown="onKey" @focus="onFocus">
      <table class="aw-db-t">
        <thead><tr role="row">
          <th class="aw-db-rn" role="columnheader"><span class="aw-sr-only">{{ rowHeader }}</span></th>
          <th v-for="(c, j) in columns" :key="j" role="columnheader" :class="{ 'aw-db-num': (nums || [])[j] }"
              :aria-sort="sortable ? (sortCol === j ? (desc ? 'descending' : 'ascending') : 'none') : null">
            <button v-if="sortable" type="button" class="aw-db-sort" :title="sortTitle(c, j)"
                    @click="$emit('sort', { col: j })">
              <span class="aw-db-cn">{{ c }}</span><span class="aw-db-arrow" aria-hidden="true">{{ arrow(j) }}</span>
            </button>
            <span v-else class="aw-db-cn" :title="c">{{ c }}</span>
          </th>
        </tr></thead>
        <tbody>
          <tr v-for="(r, i) in rows" :key="offset + i" role="row">
            <td class="aw-db-rn" role="rowheader">{{ offset + i + 1 }}</td>
            <td v-for="(v, j) in r" :key="j" :id="cellId(i, j)" role="gridcell"
                :class="['aw-db-c', kinds[v[1]] || '', { 'aw-db-num': (nums || [])[j], 'aw-db-c--on': isActive(i, j) }]"
                :aria-selected="isActive(i, j) ? 'true' : 'false'" :title="v[0].length > 40 ? v[0] : null"
                @click="activate(i, j)" @dblclick="open(i, j)">{{ v[0] }}</td>
          </tr>
        </tbody>
      </table>
    </div>`,
  props: {
    columns: Array, // column names
    nums: Array, // a column of numbers only: aligned right
    rows: Array, // [[[text, kind], …], …]
    offset: Number, // number of the first row − 1
    sortable: Boolean,
    sortCol: Number, // −1 = database order
    desc: Boolean,
    label: String,
  },
  emits: ["sort", "open", "copy"],
  data() {
    return { active: null, kinds: { n: "aw-db-null", "#": "", b: "aw-db-blob" } };
  },
  watch: {
    rows() {
      // new page or result: the active cell stays in the same place if it exists
      const rows = this.rows || [];
      if (!this.active || !rows.length) this.active = null;
      else {
        const i = Math.min(this.active[0], rows.length - 1);
        const j = Math.min(this.active[1], (rows[i] || []).length - 1);
        this.active = j < 0 ? null : [i, j];
      }
      if (this.$refs.box && !(this.$refs.box.contains(document.activeElement))) this.$refs.box.scrollTop = 0;
    },
  },
  computed: {
    rowHeader() {
      return window.AW_TEXT.db.row_header;
    },
  },
  methods: {
    cellId(i, j) {
      return "aw-db-" + this.$.uid + "-" + i + "-" + j;
    },
    isActive(i, j) {
      return !!this.active && this.active[0] === i && this.active[1] === j;
    },
    arrow(j) {
      return this.sortCol === j ? (this.desc ? "↓" : "↑") : "";
    },
    sortTitle(c, j) {
      if (this.sortCol !== j) return (window.AW_TEXT.db.sort_by).replace("{column}", () => c);    // `$&` in the name stays literal
      return this.desc ? window.AW_TEXT.db.sorted_desc : window.AW_TEXT.db.sorted_asc;
    },
    activate(i, j) {
      this.active = [i, j];
      this.$nextTick(() => this.reveal());
    },
    open(i, j) {
      this.active = [i, j];
      this.$emit("open", { row: i, col: j });
    },
    onFocus() {
      if (!this.active && (this.rows || []).length && (this.columns || []).length) this.active = [0, 0];
    },
    reveal() {
      if (!this.active) return;
      const el = document.getElementById(this.cellId(this.active[0], this.active[1]));
      if (el) el.scrollIntoView({ block: "nearest", inline: "nearest" });
    },
    onKey(e) {
      if (e.target !== this.$refs.box) return; // sort button in the header: Enter/Space click it
      const rows = this.rows || [];
      const cols = (this.columns || []).length;
      if (!rows.length || !cols) return;
      if ((e.ctrlKey || e.metaKey) && !e.altKey && (e.key === "c" || e.key === "C")) {
        if (!this.active) return;
        e.preventDefault();
        this.$emit("copy", { row: this.active[0], col: this.active[1] });
        return;
      }
      let [i, j] = this.active || [0, 0];
      const page = Math.max(1, Math.floor(this.$refs.box.clientHeight / 24) - 2);
      if (e.key === "ArrowDown") i = Math.min(rows.length - 1, i + 1);
      else if (e.key === "ArrowUp") i = Math.max(0, i - 1);
      else if (e.key === "ArrowRight") j = Math.min(cols - 1, j + 1);
      else if (e.key === "ArrowLeft") j = Math.max(0, j - 1);
      else if (e.key === "PageDown") i = Math.min(rows.length - 1, i + page);
      else if (e.key === "PageUp") i = Math.max(0, i - page);
      else if (e.key === "Home") e.ctrlKey ? (i = 0) : (j = 0);
      else if (e.key === "End") e.ctrlKey ? (i = rows.length - 1) : (j = cols - 1);
      else if (e.key === "Enter" && this.active) {
        e.preventDefault();
        this.$emit("open", { row: i, col: j });
        return;
      } else return;
      e.preventDefault();
      this.activate(i, j);
    },
  },
};
