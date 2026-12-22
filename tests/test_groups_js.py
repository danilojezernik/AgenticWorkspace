"""Contract of `assets/groups.js`: dragging a separator of the split center (minimum sizes, same positions as
Python)."""
import json
import shutil
import subprocess
from importlib.resources import files
from pathlib import Path

import pytest

from agenticworkspace.ui.components import theme
from agenticworkspace.ui.components.editor_groups import group_style
from agenticworkspace.ui.components.group_tree import GroupTree

GROUPS_JS = Path(str(files("agenticworkspace"))) / "assets" / "groups.js"

# Fake DOM: a 700 × 500 px group container at (0, 0); separator `s1`; groups by `data-gid`.
SCRIPT = r"""
global.window = {};
require(process.argv[1]);
const emitted = [];
window.emitEvent = (name, a) => emitted.push([name, a]);
function container(tree) {
  const els = {};
  const box = { id: "c7", dataset: { layout: JSON.stringify(tree) },
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 700, height: 500 }),
    querySelector(sel) { const m = sel.match(/data-(gid|split)="([^"]+)"/); const k = m[1] + ":" + m[2];
      return els[k] || (els[k] = { style: {} }); } };
  return [box, els];
}
function separator(box, id) {
  const L = {};
  return { L, dataset: { split: id }, parentElement: box, setPointerCapture() {},
    classList: { add() {}, remove() {} },
    addEventListener: (n, f) => { L[n] = f; }, removeEventListener: (n) => { delete L[n]; } };
}
function press(sep, x) {
  window.awGroups.drag({ button: 0, currentTarget: sep, clientX: x, clientY: 250, pointerId: 1, preventDefault() {} });
}
function drag(tree, id, x0, x1) {
  const [box, els] = container(tree), sep = separator(box, id);
  press(sep, x0);
  sep.L.pointermove({ clientX: x1, clientY: 250 });
  sep.L.pointerup({});
  return els;
}
const two = JSON.parse(process.argv[2]), three = JSON.parse(process.argv[3]), three70 = JSON.parse(process.argv[4]);
const out = {};
out.far_left = (drag(two, "s1", 350, -1000), emitted.pop());
out.far_right = (drag(two, "s1", 350, 5000), emitted.pop());
const els = drag(two, "s1", 350, 490); out.seventy = [emitted.pop(), els["gid:g1"].style, els["gid:g2"].style];
// a plain click (no move) sends nothing
const [box] = container(two), sep = separator(box, "s1");
press(sep, 350);
sep.L.pointerup({}); out.click = emitted.length;
// three columns ([a] | [c]) | [d]: the outer separator does not go left below 2 × 160 px
out.three = (drag(three, "s1", 466, -1000), emitted.pop());
// inner separator at 70 %: the left subtree must be wide enough that [c] (30 %) also has at least 160 px
out.three70 = (drag(three70, "s1", 560, -1000), emitted.pop());
console.log(JSON.stringify(out));
"""


# Fake DOM of a tab row: content 0–100 px, tabs 60 px each (with a 2 px margin); the active one is `active`.
REVEAL_SCRIPT = r"""
const observed = [], unobserved = [];
global.window = { requestAnimationFrame: (f) => f(), ResizeObserver: class {
  constructor(cb) { this.cb = cb; window.ro = this; }
  observe(el) { observed.push(el); } unobserve(el) { unobserved.push(el); } } };
require(process.argv[1]);
function row(active, scrollLeft) {
  const c = { scrollLeft, width: 100, isConnected: true };
  c.getBoundingClientRect = () => ({ left: 0, right: c.width, width: c.width });
  const tabs = [0, 1, 2].map(i => ({ i, getBoundingClientRect: () => ({ left: i * 64 + 2 - c.scrollLeft,
                                                                        right: i * 64 + 62 - c.scrollLeft }) }));
  c.querySelector = (sel) => sel === ".q-tab--active" ? tabs[active] : null;
  return c;
}
const container = (rows) => ({ querySelectorAll: () => rows });
const right = row(2, 0), left = row(0, 120), shown = row(1, 40);
const out = {};
window.awGroups.reveal(container([right, left, shown]));
Object.assign(out, { right: right.scrollLeft, left: left.scrollLeft, shown: shown.scrollLeft,
                     first: observed.length });
window.awGroups.reveal(container([right, left, shown]));
out.second = observed.length;
// the group narrows to 70 px: the observer brings the active tab (26–86) back into view
shown.width = 70; window.ro.cb([{ target: shown }]); out.narrower = shown.scrollLeft;
// a closed group: the observer unobserves it (on removal the size changes to 0)
left.isConnected = false; window.ro.cb([{ target: left }, { target: left }]);
out.unobserve_on_change = unobserved.length;
// a closed group the observer did not report: the next `reveal` unobserves it
right.isConnected = false; window.awGroups.reveal(container([shown])); out.unobserve_on_reveal = unobserved.slice();
out.unobserve_on_reveal = out.unobserve_on_reveal.map(x => x === left ? "left" : x === right ? "right" : "?");
// a hidden row (a project tab in the background, width 0): no scroll
const hidden = row(2, 0); hidden.width = 0;
window.awGroups.reveal(container([hidden])); out.hidden = hidden.scrollLeft;
console.log(JSON.stringify(out));
"""


def test_groups_js_active_tab_into_view() -> None:
    """On a row width change Quasar only recomputes the arrows: `reveal` brings the active tab of each group into view
    (with the margin) and observes the row (ResizeObserver) for later width changes; it unobserves closed rows."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    out = subprocess.run([node, "-e", REVEAL_SCRIPT, str(GROUPS_JS)],
                         capture_output=True, text=True, encoding="utf-8", timeout=30, check=True).stdout
    r = json.loads(out)
    assert r["right"] == 190 + 2 - 100                 # right tab edge 190 (+ margin 2) to the content edge 100
    assert r["left"] == 0                              # left edge −118 (− margin 2) to 0
    assert r["shown"] == 40                            # already fully visible (26–86): no scroll
    assert r["first"] == 3 and r["second"] == 3        # each row is observed once
    assert r["narrower"] == 40 + 86 + 2 - 70           # after narrowing: right edge 86 (+ margin 2) to the new edge 70
    assert r["unobserve_on_change"] == 1
    assert r["unobserve_on_reveal"] == ["left", "right"]
    assert r["hidden"] == 0


def _three(s1: float, s2: float) -> dict:
    t3 = GroupTree()
    for k in "acd":
        t3.add(k)
    t3.split("d", "right")      # s1: [a,c] | [d]
    t3.split("c", "right")      # s2: ([a] | [c]) | [d]
    t3.set_ratio("s1", s1)
    t3.set_ratio("s2", s2)
    return t3.snapshot()["root"]


def _trees() -> tuple[dict, dict, dict]:
    t = GroupTree()
    for k in "ab":
        t.add(k)
    t.split("b", "right")
    two = t.snapshot()["root"]
    return two, _three(66.6667, 50), _three(80, 70)


def test_groups_js_contract() -> None:
    js = GROUPS_JS.read_text(encoding="utf-8")
    for event in ("pointermove", "pointerup", "pointercancel"):
        assert f'"{event}"' in js, event
    assert '"aw_group_ratio"' in js and "MIN_W = 160, MIN_H = 120" in js
    assert "http://" not in js and "https://" not in js    # no CDN
    src = Path(theme.__file__).read_text(encoding="utf-8")
    assert 'asset_url("groups.js")' in src


def test_groups_js_drag() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    two, three, three70 = _trees()
    out = subprocess.run([node, "-e", SCRIPT, str(GROUPS_JS), json.dumps(two), json.dumps(three),
                          json.dumps(three70)],
                         capture_output=True, text=True, encoding="utf-8", timeout=30, check=True).stdout
    r = json.loads(out)
    name, a = r["far_left"]
    assert name == "aw_group_ratio" and a["root"] == "c7" and a["split"] == "s1"
    assert a["ratio"] == pytest.approx(160 / 700 * 100)                     # at least 160 px on the left
    assert r["far_right"][1]["ratio"] == pytest.approx(100 - 160 / 700 * 100)
    (_, a70), g1, g2 = r["seventy"]
    assert a70["ratio"] == pytest.approx(70)
    t = GroupTree()
    for k in "ab":
        t.add(k)
    t.split("b", "right")
    t.set_ratio("s1", 70)
    rects = t.rects()
    assert g1 == group_style(rects["g1"]) and g2 == group_style(rects["g2"])  # same positions as Python
    assert r["click"] == 0
    assert r["three"][1]["ratio"] == pytest.approx(320 / 700 * 100)
    assert r["three70"][1]["ratio"] == pytest.approx(160 / 0.3 / 700 * 100)    # [c] = 30 % of the left = 160 px
