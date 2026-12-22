"""Contract of `assets/drag.js`: dragging a tab in the split center — drop zones and flow (design
2026-11-29-vlecenje-zavihkov)."""
import json
import re
import shutil
import subprocess
from importlib.resources import files
from pathlib import Path

import pytest

from agenticworkspace.ui.components import theme

ASSETS = Path(str(files("agenticworkspace"))) / "assets"
GROUPS_JS = ASSETS / "groups.js"
DRAG_JS = ASSETS / "drag.js"

# Two groups: g1 600 × 400 px at (0, 0) with tabs t1–t3 (visible strip of the row up to 500 px, then ▾ and "+");
# g2 300 × 400 px at (606, 0) with tab t4 (too narrow for a left/right split: 150 < 160).
GROUPS = r"""
const GR = [
  { gid: "g1", rect: { left: 0, top: 0, width: 600, height: 400 }, tabsBottom: 32, strip: { left: 0, right: 500 },
    tabs: [{ id: "t1", left: 0, right: 100 }, { id: "t2", left: 100, right: 200 },
           { id: "t3", left: 200, right: 300 }] },
  { gid: "g2", rect: { left: 606, top: 0, width: 300, height: 400 }, tabsBottom: 32, strip: { left: 606, right: 850 },
    tabs: [{ id: "t4", left: 606, right: 706 }] },
];
"""

ZONE_SCRIPT = r"""
global.window = {};
require(process.argv[1]);
require(process.argv[2]);
""" + GROUPS + r"""
const D = window.awDrag, out = {};
const points = { left: [20, 200], right: [580, 200], top: [300, 40], bottom: [300, 390], center: [300, 200],
  corner: [10, 40], before_t2: [140, 16], end: [450, 16], over_buttons: [520, 16], own_alone: [700, 200],
  outside: [2000, 2000] };
for (const [name, [x, y]] of Object.entries(points)) out["t4:" + name] = D.zone(GR, x, y, { id: "t4", gid: "g2" });
const own = { center: [300, 200], left: [20, 200], same_place: [140, 16], before_t1: [40, 16], end: [450, 16],
  narrow: [620, 200], narrow_top: [756, 60], narrow_corner: [636, 106] };
for (const [name, [x, y]] of Object.entries(own)) out["t2:" + name] = D.zone(GR, x, y, { id: "t2", gid: "g1" });
// g5: visible strip up to 250 px, t3 and t5 hidden (▾); g6: 324 px with a 6 px gap — half after a split 159 < 160
const GR2 = [
  { gid: "g5", rect: { left: 0, top: 0, width: 600, height: 400 }, tabsBottom: 32, strip: { left: 0, right: 250 },
    tabs: [{ id: "t1", left: 0, right: 100 }, { id: "t2", left: 100, right: 200 },
           { id: "t3", left: 260, right: 360 }, { id: "t5", left: 360, right: 460 }] },
  { gid: "g6", rect: { left: 700, top: 0, width: 324, height: 400 }, tabsBottom: 32,
    strip: { left: 700, right: 1000 }, gap: 6, tabs: [{ id: "t6", left: 700, right: 800 }] },
];
const other = { id: "t4", gid: "g9" };
out["hidden:past_visible"] = D.zone(GR2, 230, 16, other);
out["hidden:over_button"] = D.zone(GR2, 260, 16, other);
out["gap:left"] = D.zone(GR2, 710, 200, other);
console.log(JSON.stringify(out));
"""

# Fake DOM for the flow: listeners on `window` are recorded by name (with capture), elements are stubs.
FLOW_SCRIPT = r"""
global.window = {};
const L = {};
window.addEventListener = (n, f, cap) => { (L[n] = L[n] || []).push({ f, cap: !!cap }); };
window.removeEventListener = (n, f) => { L[n] = (L[n] || []).filter((x) => x.f !== f); };
const emitted = [];
window.emitEvent = (n, a) => emitted.push([n, a]);
function stub() {
  const cls = new Set();
  return { style: {}, children: [], textContent: "",
    classList: { add: (...c) => c.forEach((x) => cls.add(x)), remove: (...c) => c.forEach((x) => cls.delete(x)),
                 contains: (c) => cls.has(c) },
    appendChild(c) { this.children.push(c); return c; }, remove() {}, removeAttribute() {},
    cloneNode() { return stub(); }, querySelector: () => stub(), querySelectorAll: () => [] };
}
global.document = { createElement: () => stub(), body: stub() };
require(process.argv[1]);
require(process.argv[2]);
""" + GROUPS + r"""
const D = window.awDrag;
D.measure = () => GR;
const box = { id: "c7" }, grp = { dataset: { gid: "g1" } };
const tab = Object.assign(stub(), { id: "t2", isConnected: true, setPointerCapture() {}, releasePointerCapture() {},
  closest: (s) => (s === ".aw-cgroups" ? box : s === ".aw-cgroup" ? grp : null) });
const fire = (n, ev) => (L[n] || []).slice().forEach((x) => x.f(ev));
const listeners = () => ["pointermove", "pointerup", "pointercancel", "keydown", "blur"]
  .reduce((s, n) => s + (L[n] || []).length, 0);
function press(x, y, o) {
  D.start(Object.assign({ button: 0, target: { closest: () => null }, currentTarget: tab, clientX: x, clientY: y,
                          pointerId: 1, preventDefault() {} }, o || {}));
}
const move = (x, y) => fire("pointermove", { clientX: x, clientY: y, pointerId: 1 });
const release = (x, y) => fire("pointerup", { clientX: x, clientY: y, pointerId: 1 });
const state = () => ({ body: document.body.classList.contains("aw-dragging"),
                       tab: tab.classList.contains("aw-tab--dragged"), listeners: listeners() });
const out = {};
// threshold: a move below 4 px is a click
press(150, 16); move(152, 18); out.threshold_during = state(); release(152, 18);
out.threshold = { emitted: emitted.length, click: (L.click || []).length, ...state() };
// drop on the left side of g1
press(150, 16); move(20, 200); out.during = state(); release(20, 200);
out.drop = { event: emitted.pop(), ...state() };
const swallow = (L.click || []).filter((x) => x.cap);
let stopped = 0, prevented = 0;
swallow.forEach((x) => x.f({ stopPropagation() { stopped++; }, preventDefault() { prevented++; } }));
out.click = { capture: swallow.length, stopped, prevented };
(L.click || []).slice().forEach((x) => window.removeEventListener("click", x.f, true));
// cancel: Esc, focus lost, pointercancel, tab disappears
out.cancel = {};
for (const [name, f] of [["esc", () => fire("keydown", { key: "Escape" })], ["blur", () => fire("blur", {})],
                         ["cancel", () => fire("pointercancel", { pointerId: 1 })],
                         ["gone", () => { tab.isConnected = false; move(25, 200); }]]) {
  press(150, 16); move(20, 200); f(); release(20, 200);
  out.cancel[name] = { emitted: emitted.length, ...state() };
  tab.isConnected = true;
}
// after Esc the button release does not click; after focus loss a new press (release lost outside the window)
// stops waiting
const clicks = () => (L.click || []).filter((x) => x.cap).length;
const noClicks = () => (L.click || []).slice().forEach((x) => window.removeEventListener("click", x.f, true));
noClicks();
press(150, 16); move(20, 200); fire("keydown", { key: "Escape" }); release(20, 200);
out.esc_click = clicks();
noClicks();
press(150, 16); move(20, 200); fire("blur", {}); fire("pointerdown", { pointerId: 1 }); release(20, 200);
out.blur_new_press = { click: clicks(), waiting: (L.pointerup || []).length + (L.pointerdown || []).length };
// a lost pointerup: a move without a pressed button cancels
press(150, 16); move(20, 200); fire("pointermove", { clientX: 30, clientY: 200, pointerId: 1, buttons: 0 });
out.no_button = { emitted: emitted.length, ...state() };
// a foreign pointer (other finger, pen) does not drop the drag
press(150, 16); move(20, 200); fire("pointerup", { clientX: 20, clientY: 200, pointerId: 2 });
out.foreign = { emitted: emitted.length, ...state() };
release(20, 200);
out.foreign_after = emitted.length;
// ✕ and the right button do not start a drag
press(150, 16, { target: { closest: (s) => (s === ".aw-tab-x" ? {} : null) } });
out.x = listeners();
press(150, 16, { button: 2 });
out.right = listeners();
console.log(JSON.stringify(out));
"""


def _node(script: str) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    out = subprocess.run([node, "-e", script, str(GROUPS_JS), str(DRAG_JS)],
                         capture_output=True, text=True, encoding="utf-8", timeout=30, check=True).stdout
    return json.loads(out)


def test_drag_js_contract() -> None:
    js = DRAG_JS.read_text(encoding="utf-8")
    for event in ("pointermove", "pointerup", "pointercancel", "keydown", "blur", "aw_tab_drop"):
        assert f'"{event}"' in js, event
    assert "THRESHOLD: 4" in js
    assert "http://" not in js and "https://" not in js    # no CDN
    assert 'asset_url("drag.js")' in Path(theme.__file__).read_text(encoding="utf-8")


def _z_index(css: str, selector: str) -> int:
    """Last `z-index` in the rules whose selector list contains `selector`."""
    z = 0
    for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        if selector in [s.strip() for s in sel.split(",")]:
            m = re.search(r"z-index:\s*(\d+)", body)
            z = int(m.group(1)) if m else z
    return z


def test_ghost_is_above_drop_zone() -> None:
    """The ghost by the pointer is created before the zone highlight: without a higher z-index the zone would cover it
    (faint in the light theme)."""
    css = (ASSETS / "style.css").read_text(encoding="utf-8")
    assert _z_index(css, ".aw-tabghost") > _z_index(css, ".aw-tabdrop") > 0
    assert _z_index(css, ".aw-tabghost") > _z_index(css, ".aw-tabdrop-line")


def _rules(css: str, selector: str) -> str:
    """Bodies of all rules whose selector list contains `selector` (in order); comments do not count."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return ";".join(body for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
                    if selector in [s.strip() for s in sel.split(",")])


def test_drop_zone_does_not_hide_content() -> None:
    """The zone is a translucent highlight (≤ 20 % of the accent colour), not a backdrop: code below stays readable.
    Previously `--aw-acc-tint` 70 % — it nearly covered it in dark themes and blurred it in the light one."""
    css = (ASSETS / "style.css").read_text(encoding="utf-8")
    zone = _rules(css, ".aw-tabdrop")
    m = re.search(r"background:\s*color-mix\(in srgb,\s*var\(--aw-acc-btn\)\s*(\d+)%,\s*transparent\)", zone)
    assert m and int(m.group(1)) <= 20, zone
    assert "--aw-acc-tint" not in zone and "var(--aw-acc-btn)" in zone.split("box-shadow", 1)[1]
    assert "var(--aw-acc-btn)" in _rules(css, ".aw-tabdrop-line")     # line in the zone colour (Islands: blue)


def test_drag_zone() -> None:
    r = _node(ZONE_SCRIPT)
    half = {"left": 0, "top": 0, "width": 300, "height": 400}
    assert (r["t4:left"]["gid"], r["t4:left"]["where"], r["t4:left"]["rect"]) == ("g1", "left", half)
    assert (r["t4:right"]["where"], r["t4:right"]["rect"]) == ("right", {"left": 300, "top": 0, "width": 300,
                                                                         "height": 400})
    assert (r["t4:top"]["where"], r["t4:top"]["rect"]) == ("top", {"left": 0, "top": 0, "width": 600, "height": 200})
    assert r["t4:bottom"]["where"] == "bottom"
    assert (r["t4:center"]["where"], r["t4:center"]["rect"]) == ("center", {"left": 0, "top": 0, "width": 600,
                                                                            "height": 400})
    assert r["t4:corner"]["where"] == "left"
    assert (r["t4:before_t2"]["where"], r["t4:before_t2"]["before"], r["t4:before_t2"]["line"]["x"]) == ("tabs", "t2",
                                                                                                         100)
    assert (r["t4:end"]["where"], r["t4:end"]["before"], r["t4:end"]["line"]["x"]) == ("tabs", None, 300)
    assert (r["t4:over_buttons"]["where"], r["t4:over_buttons"]["before"]) == ("tabs", None)
    assert r["t4:own_alone"] is None and r["t4:outside"] is None
    assert r["t2:center"] is None and r["t2:same_place"] is None
    assert r["t2:left"]["where"] == "left"
    assert (r["t2:before_t1"]["where"], r["t2:before_t1"]["before"]) == ("tabs", "t1")
    assert (r["t2:end"]["where"], r["t2:end"]["before"]) == ("tabs", None)
    assert (r["t2:narrow"]["gid"], r["t2:narrow"]["where"]) == ("g2", "center")
    assert (r["t2:narrow_top"]["gid"], r["t2:narrow_top"]["where"]) == ("g2", "top")


def test_drag_zone_hidden_tabs() -> None:
    """Past the last visible tab, when tabs on the right are hidden (▾): insert before the first hidden one, the line
    after the last visible one."""
    r = _node(ZONE_SCRIPT)
    z = r["hidden:past_visible"]
    assert (z["where"], z["before"], z["line"]["x"]) == ("tabs", "t3", 200)
    assert (r["hidden:over_button"]["where"], r["hidden:over_button"]["before"]) == ("tabs", None)


def test_drag_zone_corner_takes_allowed_side() -> None:
    """In the corner of a narrow group (left/right not allowed) the top side is also within the ¼ band: that one, not
    the center."""
    r = _node(ZONE_SCRIPT)
    assert (r["t2:narrow_corner"]["gid"], r["t2:narrow_corner"]["where"]) == ("g2", "top")


def test_drag_side_accounts_for_gap() -> None:
    """A half after the split also loses half of the gap between groups: 324 px with a 6 px gap does not give two of
    160 px."""
    r = _node(ZONE_SCRIPT)
    assert r["gap:left"]["where"] == "center"


def test_drag_after_cancel_does_not_click() -> None:
    r = _node(FLOW_SCRIPT)
    assert r["esc_click"] == 1
    assert r["blur_new_press"] == {"click": 0, "waiting": 0}


def test_drag_without_button_or_foreign_pointer() -> None:
    r = _node(FLOW_SCRIPT)
    assert r["no_button"] == {"emitted": 0, "body": False, "tab": False, "listeners": 0}
    assert r["foreign"] == {"emitted": 0, "body": True, "tab": True, "listeners": 5}
    assert r["foreign_after"] == 1


def test_drag_threshold() -> None:
    r = _node(FLOW_SCRIPT)
    assert r["threshold_during"] == {"body": False, "tab": False, "listeners": 5}
    assert r["threshold"] == {"emitted": 0, "click": 0, "body": False, "tab": False, "listeners": 0}


def test_drag_drop() -> None:
    r = _node(FLOW_SCRIPT)
    assert r["during"]["body"] is True and r["during"]["tab"] is True
    assert r["drop"] == {"event": ["aw_tab_drop", {"root": "c7", "tab": "t2", "gid": "g1", "where": "left",
                                                   "before": None}],
                         "body": False, "tab": False, "listeners": 0}


def test_drag_cancel() -> None:
    r = _node(FLOW_SCRIPT)
    for name in ("esc", "blur", "cancel", "gone"):
        assert r["cancel"][name] == {"emitted": 0, "body": False, "tab": False, "listeners": 0}, name
    assert r["x"] == 0 and r["right"] == 0


def test_drag_swallows_click() -> None:
    r = _node(FLOW_SCRIPT)
    assert r["click"] == {"capture": 1, "stopped": 1, "prevented": 1}
