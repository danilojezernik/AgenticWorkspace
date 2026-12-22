"""Contract of `assets/tabs.js`: which tabs of a row are not fully visible (the ▾ list) and the wheel over the tab row
(design 2026-11-29-seznam-skritih-zavihkov)."""
import json
import shutil
import subprocess
from importlib.resources import files
from pathlib import Path

import pytest

from agenticworkspace.ui.components import theme

TABS_JS = Path(str(files("agenticworkspace"))) / "assets" / "tabs.js"

# Fake DOM: row content 0–100 px; tabs c1 0–60, c2 60–99, c3 99–160 (partly visible), c4 160–220.
SCRIPT = r"""
const onDocument = {};
// a page without the project row (start screen): a document observer and the timer that stops it
const observers = [], timers = [];
global.document = { addEventListener: (name, f, o) => { onDocument[name] = [f, o]; },
                    querySelector: () => null, documentElement: { name: "html" } };
global.MutationObserver = function (f) {
  const o = { f, target: null, stopped: false };
  observers.push(o);
  this.observe = (target) => { o.target = target; };
  this.disconnect = () => { o.stopped = true; };
};
global.setTimeout = (f, ms) => { timers.push([f, ms]); };
global.window = {};
require(process.argv[1]);
const content = { getBoundingClientRect: () => ({ left: 0, right: 100 }),
  querySelectorAll: (sel) => sel === ".q-tab" ? [[0, 60], [60, 99], [99, 160], [160, 220]].map(([l, r], i) =>
    ({ id: "c" + (i + 1), getBoundingClientRect: () => ({ left: l, right: r }) })) : [] };
const row = { querySelector: (sel) => sel === ":scope > .aw-tabs .q-tabs__content" ? content : null };
const out = {};
out.hidden = window.awTabs.hidden({ parentElement: row });
out.no_row = window.awTabs.hidden({ parentElement: { querySelector: () => null } });
function wheel(o) {
  const c = { scrollLeft: 0, scrollWidth: o.sw, clientWidth: 100 };
  let prevented = false;
  const e = { deltaY: o.dy, deltaX: o.dx || 0, shiftKey: !!o.shift, ctrlKey: !!o.ctrl,
              preventDefault: () => { prevented = true; },
              target: { closest: (sel) => sel === ".aw-tabs .q-tabs__content" ? c : null } };
  window.awTabs.wheel(e);
  return [c.scrollLeft, prevented];
}
out.scroll = wheel({ dy: 40, sw: 220 });
out.shift = wheel({ dy: 40, sw: 220, shift: true });
out.ctrl = wheel({ dy: 40, sw: 220, ctrl: true });       // Ctrl+wheel = window zoom, not a row scroll
out.no_scroll = wheel({ dy: 40, sw: 100 });
out.horizontal = wheel({ dy: 10, dx: 50, sw: 220 });
out.outside = (() => { let p = false; window.awTabs.wheel({ deltaY: 40, deltaX: 0, shiftKey: false,
  preventDefault: () => { p = true; }, target: { closest: () => null } }); return p; })();
// the wheel is not on the document (a non-passive listener would hold scrolling everywhere); a row gets it on the
// first `pointerover`
out.wheel_on_document = "wheel" in onDocument;
const [over, overOpts] = onDocument.pointerover || [null, null];
out.pointerover_passive = !!overOpts && overOpts.passive === true;
const attached = [];
const strip = { addEventListener: (name, f, o) => attached.push([name, f === window.awTabs.wheel, o && o.passive]) };
const inTab = { closest: (sel) => sel === ".aw-tabs .q-tabs__content" ? strip : null };
over({ target: inTab }); over({ target: inTab }); over({ target: { closest: () => null } });
out.attached = attached;
out.waits_for_document = observers.length === 1 && observers[0].target === document.documentElement;
out.timer_ms = timers.map(([, ms]) => ms);
timers.forEach(([f]) => f());
out.stopped_after_time = observers[0].stopped;
// project row: 0–100 px visible, content 300 px; the selected tab at 150–200 (outside the visible strip)
function projects() {
  const classes = new Set();
  let selected = { getBoundingClientRect: () => ({ left: 150, right: 200 }) };
  const c = { scrollLeft: 0, scrollWidth: 300, clientWidth: 100,
    classList: { toggle: (n, f) => { if (f) classes.add(n); else classes.delete(n); } },
    getBoundingClientRect: () => ({ left: 0, right: 100 }),
    querySelector: (sel) => sel === ".aw-ptab--on" ? selected : null };
  return { c, classes, fresh: () => { selected = { getBoundingClientRect: () => ({ left: 150, right: 200 }) }; } };
}
const p = projects(), fit = window.awTabs.fitProjects;
fit(p.c, true);
out.overflow = p.classes.has("aw-ptabs--overflow");
out.aligned = p.c.scrollLeft;
p.c.scrollLeft = 0;                             // the user scrolled the row with the wheel
fit(p.c, false);                                // a class change (focus, hover): the same selection
out.manual_scroll_stays = p.c.scrollLeft;
p.fresh();                                      // a redraw: the selected one is a new element
fit(p.c, false);
out.on_new_selection = p.c.scrollLeft;
p.c.scrollLeft = 0;
fit(p.c, true);                                 // a size change
out.on_resize = p.c.scrollLeft;
p.c.scrollWidth = 100;
fit(p.c, true);
out.no_overflow = p.classes.has("aw-ptabs--overflow");
console.log(JSON.stringify(out));
"""


def _run() -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    out = subprocess.run([node, "-e", SCRIPT, str(TABS_JS)],
                         capture_output=True, text=True, encoding="utf-8", timeout=30, check=True).stdout
    return json.loads(out)


def test_tabs_js_hidden_and_wheel() -> None:
    """`hidden` returns the tabs that are not fully inside the visible strip of the row (partly cut ones too); the
    vertical wheel over a row that can scroll scrolls it sideways — otherwise (Shift, horizontal scroll, no overflow)
    it does not interfere."""
    r = _run()
    assert r["hidden"] == ["c3", "c4"]
    assert r["no_row"] == []
    assert r["scroll"] == [40, True]
    assert r["shift"] == [0, False]
    assert r["ctrl"] == [0, False]
    assert r["no_scroll"] == [0, False]
    assert r["horizontal"] == [0, False]
    assert r["outside"] is False
    assert r["wheel_on_document"] is False
    assert r["pointerover_passive"] is True
    assert r["attached"] == [["wheel", True, False]]           # once per row, non-passive (preventDefault)


def test_tabs_js_project_row() -> None:
    """Project tabs: ▾ on overflow; the selected one scrolls into the visible strip on a size or selection change, a
    manual scroll stays on another class change. A page without the row watches the document only up to a time
    limit."""
    r = _run()
    assert r["waits_for_document"] is True
    assert r["timer_ms"] == [30000]
    assert r["stopped_after_time"] is True
    assert r["overflow"] is True and r["aligned"] == 100
    assert r["manual_scroll_stays"] == 0
    assert r["on_new_selection"] == 100
    assert r["on_resize"] == 100
    assert r["no_overflow"] is False


def test_tabs_js_contract() -> None:
    js = TABS_JS.read_text(encoding="utf-8")
    assert "http://" not in js and "https://" not in js    # no CDN
    src = Path(theme.__file__).read_text(encoding="utf-8")
    assert 'asset_url("tabs.js")' in src
