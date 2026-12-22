"""Contract of `assets/windows.js`: large modal dialogs can be moved and resized."""
import json
import shutil
import subprocess
from importlib.resources import files
from pathlib import Path

import pytest

from agenticworkspace.ui.components import theme

WINDOWS_JS = Path(str(files("agenticworkspace"))) / "assets" / "windows.js"
UI = Path(theme.__file__).parent.parent

# Fake DOM: one 600 × 400 card at (340, 200) in a 1280 × 800 app window; `large` tells whether it has class aw-window.
SCRIPT = r"""
const L = {};
global.window = { innerWidth: 1280, innerHeight: 800, addEventListener() {} };
global.document = { addEventListener: (n, f) => { L[n] = f; }, body: { style: {} }, querySelectorAll: () => [] };
require(process.argv[1]);
function card() {
  return { dataset: {}, style: {}, offsetWidth: 600, clientWidth: 600, offsetHeight: 400, clientHeight: 400,
    parentElement: { classList: { contains: () => false } },
    getBoundingClientRect() {
      const s = this.style, p = (v, d) => (v ? parseFloat(v) : d);
      const l = p(s.left, 340), t = p(s.top, 200), w = p(s.width, 600), h = p(s.height, 400);
      return { left: l, top: t, width: w, height: h, right: l + w, bottom: t + h };
    } };
}
function event(k, x, y, large) {
  return { button: 0, buttons: 1, clientX: x, clientY: y, preventDefault() {},
    target: { closest: (s) => (large && s.indexOf("aw-window") >= 0 ? k : null) } };
}
const pos = (k) => { const r = k.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; };
function click(k, x, y, large) { L.pointerdown(event(k, x, y, large)); L.pointerup(event(k, x, y, large)); }
function double(k, x, y) { click(k, x, y, true); click(k, x, y, true); L.dblclick(event(k, x, y, true)); }
function drag(k, x, y, dx, dy, large) {
  L.pointerdown(event(k, x, y, large)); L.pointermove(event(k, x + dx, y + dy, large));
  L.pointerup(event(k, x + dx, y + dy, large));
}
const out = {};
let k = card(); click(k, 600, 210, true);
out.click_detaches = "awWindow" in k.dataset;
k = card(); double(k, 600, 210); out.full_screen = pos(k);
double(k, 600, 20); out.back = pos(k);
k = card(); drag(k, 600, 210, 2000, 2000, true); out.move_past_edge = pos(k);
k = card(); drag(k, 600, 210, -50, -30, true); out.move = pos(k);
k = card(); drag(k, 938, 400, 100, 0, true); out.width = pos(k);
k = card(); drag(k, 600, 210, -50, -30, false); out.small_dialog = [pos(k), "awWindow" in k.dataset];
k = card(); drag(k, 600, 400, -50, -30, true); out.middle = "awWindow" in k.dataset;
k = card(); drag(k, 600, 210, -50, -30, true); out.moved_marked = "awWindow" in k.dataset;
console.log(JSON.stringify(out));
"""


def test_windows_js_contract() -> None:
    js = WINDOWS_JS.read_text(encoding="utf-8")
    assert ".q-dialog__inner > .aw-window" in js             # only marked large dialogs, not small confirmations
    assert ".q-dialog__inner > *" not in js
    assert "q-dialog__inner--maximized" in js              # full-screen dialogs stay put
    for event in ("pointerdown", "pointermove", "pointerup", "pointercancel", "dblclick"):
        assert f'"{event}"' in js, event
    assert ".cm-editor" in js and ".q-btn" in js           # dragging does not steal clicks from buttons and editor
    assert "http://" not in js and "https://" not in js    # no CDN
    src = Path(theme.__file__).read_text(encoding="utf-8")
    assert 'asset_url("windows.js")' in src
    assert theme.asset_url("windows.js").startswith("/assets/windows.js?v=")


def test_aw_window_class_only_on_large_dialogs() -> None:
    with_class = {p.name for p in UI.rglob("*.py") if "aw-window" in p.read_text(encoding="utf-8")}
    assert with_class == {"conflict_list.py", "git_log.py", "merge_tool.py", "push_dialog.py", "settings.py"}


def test_windows_js_behaviour() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    out = subprocess.run([node, "-e", SCRIPT, str(WINDOWS_JS)], capture_output=True, text=True, encoding="utf-8",
                         timeout=30, check=True).stdout
    r = json.loads(out)
    assert r["click_detaches"] is False                    # a plain click does not change the dialog
    assert r["full_screen"] == [8, 8, 1264, 784]           # double click on the header
    assert r["back"] == [340, 200, 600, 400]               # a second double click restores position and size
    assert r["move_past_edge"] == [680, 400, 600, 400]     # the dialog stays whole inside the app
    assert r["move"] == [290, 170, 600, 400]
    assert r["width"] == [340, 200, 700, 400]              # right edge; the left one stays
    assert r["small_dialog"] == [[340, 200, 600, 400], False]
    assert r["middle"] is False                            # dragging outside the header and edge does not move
    assert r["moved_marked"] is True                       # a moved dialog is marked (dataset.awWindow)
