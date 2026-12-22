"""Terminal client (`assets/terminal.js`) in Node with a fake xterm.

Links: a click on an OSC 8 link or on a plain address goes to the server (the "aw_link" event), not through the default
xterm handlers. Those open an empty window (`window.open()`) and only then set its address — pywebview hands a new
window to the system browser with the address about:blank, and OSC 8 asks first as well.

Focus: a server request waits for a drawn and visible terminal; it does not interrupt a user who clicked or typed in the
meantime."""
import json
import shutil
import subprocess
from importlib.resources import files
from pathlib import Path

import pytest

TERMINAL_JS = Path(str(files("agenticworkspace"))) / "assets" / "terminal.js"

# A fake xterm with an addon manager as in the nicegui-xterm package (AddonManager: {instance, dispose, isDisposed}) and
# an addon for plain links with the default handler (as NiceGUI loads it in `mounted`).
SCRIPT = r"""
const emitted = [];
let opened = 0;
global.window = { open() { opened++; return null; } };
global.document = {};
global.requestAnimationFrame = (f) => setTimeout(f, 0);
require(process.argv[1]);

function WebLinks(handler) { this._handler = handler; this._options = {}; }
WebLinks.prototype.activate = function (t) { this._terminal = t; this._linkProvider = { dispose() {} }; };
WebLinks.prototype.dispose = function () { this._linkProvider.dispose(); };
const fallback = function (e, uri) { window.open(); };

const addons = [];
const noop = () => ({ dispose() {} });
const term = {
  options: { fontFamily: "IBM Plex Mono", fontSize: 14 }, cols: 80, rows: 24,
  buffer: { active: { baseY: 0, viewportY: 0 } },
  onResize: noop, onScroll: noop, onWriteParsed: noop, attachCustomKeyEventHandler() {},
  _addonManager: { _addons: addons },
  loadAddon(a) {
    const entry = { instance: a, dispose: a.dispose, isDisposed: false };
    addons.push(entry);
    a.dispose = () => {
      if (entry.isDisposed) return;
      addons.splice(addons.indexOf(entry), 1);
      entry.isDisposed = true;
      entry.dispose.call(a);
    };
    a.activate(this);
  },
};
term.loadAddon({ activate(t) { this._terminal = t; }, dispose() {}, proposeDimensions() { return null; } });
const old = new WebLinks(fallback);
term.loadAddon(old);
const el = { isConnected: true, offsetParent: null, querySelector: () => null, closest: () => null,
             addEventListener() {}, removeEventListener() {} };
const c = { terminal: term, fit_addon: { proposeDimensions: () => null }, $el: el,
            $emit(name, args) { emitted.push([name, args === undefined ? null : args]); } };
window.getElement = (id) => (id === 7 ? c : null);

window.awTerm.attach(7, {});
const out = {};
const webLinks = () => addons.filter((d) => d.instance instanceof WebLinks);
out.old_removed = !webLinks().some((d) => d.instance === old);
out.web_links = webLinks().length;
const lh = term.options.linkHandler;
out.osc8 = !!lh && typeof lh.activate === "function";
emitted.length = 0;
lh.activate({}, "http://localhost:3000", {});
lh.activate({}, "file:///C:/x", {});
webLinks()[0].instance._handler({}, "https://example.com/a");
webLinks()[0].instance._handler({}, "javascript:alert(1)");
out.emitted = emitted.slice();
out.opened = opened;
// attaching the same terminal again (detach, new view): still one addon for plain links
window.awTerm.detach(7);
window.awTerm.attach(7, {});
out.after_reattach = webLinks().length;
emitted.length = 0;
webLinks()[0].instance._handler({}, "http://127.0.0.1:8000/");
out.after_reattach_emitted = emitted.slice();
console.log(JSON.stringify(out));
"""


def test_links_go_to_server_without_empty_window() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not installed")
    out = subprocess.run([node, "-e", SCRIPT, str(TERMINAL_JS)], capture_output=True, text=True, encoding="utf-8",
                         timeout=30)
    assert out.returncode == 0, out.stderr
    r = json.loads(out.stdout.strip().splitlines()[-1])
    assert r["osc8"] is True                                     # OSC 8: no "Do you want to navigate" prompt
    assert r["old_removed"] is True and r["web_links"] == 1
    assert r["emitted"] == [["aw_link", {"uri": "http://localhost:3000"}],
                            ["aw_link", {"uri": "https://example.com/a"}]]
    assert r["opened"] == 0                                      # never an empty window
    assert r["after_reattach"] == 1
    assert r["after_reattach_emitted"] == [["aw_link", {"uri": "http://127.0.0.1:8000/"}]]


# Focus: the request comes from the server while the xterm component may not be drawn yet or the panel not visible yet
# (tab switch).
FOCUS = r"""
let active = "tab";
const listeners = [];
global.window = {};
global.document = {
  get activeElement() { return active; },
  addEventListener(name, f) { listeners.push([name, f]); },
  removeEventListener(name, f) {
    const i = listeners.findIndex((p) => p[0] === name && p[1] === f);
    if (i >= 0) listeners.splice(i, 1);
  },
};
const user = (name) => listeners.filter((p) => p[0] === name).forEach((p) => p[1]({}));
const queue = [];
global.requestAnimationFrame = (f) => { queue.push(f); };
const step = (n) => { for (let i = 0; i < n; i++) { const f = queue.shift(); if (f) f(); } };
require(process.argv[1]);
const noop = () => ({ dispose() {} });
function component(name) {
  const term = { name, focused: 0, options: {}, cols: 80, rows: 24, buffer: { active: { baseY: 0, viewportY: 0 } },
    onResize: noop, onScroll: noop, onWriteParsed: noop, attachCustomKeyEventHandler() {},
    focus() { this.focused++; active = name; } };
  const el = { isConnected: true, offsetParent: null, querySelector: () => null, closest: () => null,
    addEventListener() {}, removeEventListener() {},
    getBoundingClientRect: () => ({ width: 600, height: 300 }) };
  return { terminal: term, fit_addon: { proposeDimensions: () => null }, $el: el, $emit() {} };
}
const comps = { 1: component("a"), 2: component("b") };
let drawn = false;
window.getElement = (id) => (drawn ? comps[id] : null);
const out = {};

// 1) the component is not drawn yet, then hidden, then visible → one focus
window.awTerm.focus(1);
step(3);
drawn = true;
window.awTerm.attach(1, {});
window.awTerm.attach(2, {});
step(3);
out.hidden = comps[1].terminal.focused;
comps[1].$el.offsetParent = {};
step(3);
out.visible = comps[1].terminal.focused;

// 2) a newer request for another terminal cancels the older one
active = "tab";
comps[1].$el.offsetParent = null;
window.awTerm.focus(1);
window.awTerm.focus(2);
comps[2].$el.offsetParent = {};
comps[1].$el.offsetParent = {};
step(5);
out.latest = [comps[1].terminal.focused, comps[2].terminal.focused];

// 3) the user clicked elsewhere or started typing in the meantime (e.g. in the editor): the focus stays there
for (const action of ["pointerdown", "keydown"]) {
  active = "tab";
  comps[1].$el.offsetParent = null;
  window.awTerm.focus(1);
  step(1);
  user(action);
  active = "editor";
  comps[1].$el.offsetParent = {};
  step(5);
  out[action] = [comps[1].terminal.focused, active];
}

// 4) the focus moves without the user (the "Start agent" button vanishes, a menu returns focus to its trigger): the
// terminal gets it
active = "button";
comps[1].$el.offsetParent = null;
window.awTerm.focus(1);
step(1);
active = "body";
comps[1].$el.offsetParent = {};
step(5);
out.without_user = [comps[1].terminal.focused, active];
out.listeners = listeners.length;                 // unsubscribes once the wait is over
console.log(JSON.stringify(out));
"""


def test_focus_waits_for_visible_terminal() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not installed")
    out = subprocess.run([node, "-e", FOCUS, str(TERMINAL_JS)], capture_output=True, text=True, encoding="utf-8",
                         timeout=30)
    assert out.returncode == 0, out.stderr
    r = json.loads(out.stdout.strip().splitlines()[-1])
    assert r["hidden"] == 0 and r["visible"] == 1
    assert r["latest"] == [1, 1]                    # 1 from step 1; the other terminal got the newer request
    assert r["pointerdown"] == [1, "editor"] and r["keydown"] == [1, "editor"]
    assert r["without_user"] == [2, "a"]
    assert r["listeners"] == 0
