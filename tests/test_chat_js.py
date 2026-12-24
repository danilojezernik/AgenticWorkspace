"""Behaviour of `assets/chat.js`: a link in a reply never opens in the app window (security review S6)."""
import json
import shutil
import subprocess
from importlib.resources import files
from pathlib import Path

import pytest

CHAT_JS = Path(str(files("agenticworkspace"))) / "assets" / "chat.js"

# Fake DOM: a chat list with a link; `fire` returns whether the default action was prevented and whether `aw_link` went.
# As in the real window (NiceGUI 3.19) the list is a plain element: `getElement` gives the DOM node itself, which has no
# Vue `$emit` — the server's listener is a DOM listener, so the address has to leave as a DOM event.
SCRIPT = r"""
const L = {}, sent = [];
const list = { scrollHeight: 100, scrollTop: 0, clientHeight: 100, firstElementChild: null,
  addEventListener: (n, f) => { L[n] = f; }, contains: () => true,
  dispatchEvent: (ev) => { sent.push([ev.type, ev.uri]); } };
global.document = { getElementById: (id) => (id === "c1" ? list : null) };
global.window = { getElement: () => list };
global.CustomEvent = class { constructor(type) { this.type = type; } };
global.MutationObserver = class { observe() {} };
global.ResizeObserver = class { observe() {} };
require(process.argv[1]);
window.awChat.follow("1", "2");
const link = { getAttribute: () => "https://example.org/" };
function fire(name, button) {
  if (!L[name]) return null;
  let prevented = false;
  const before = sent.length;
  L[name]({ button: button, target: { closest: () => link }, preventDefault() { prevented = true; } });
  return [prevented, sent.length - before];
}
console.log(JSON.stringify({ click: fire("click", 0), middle: fire("auxclick", 1),
  right: fire("auxclick", 2), drag: fire("dragstart", 0), sent: sent }));
"""


def test_reply_links_do_not_open_app_window() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    out = subprocess.run([node, "-e", SCRIPT, str(CHAT_JS)], capture_output=True, text=True, encoding="utf-8",
                         timeout=30, check=True).stdout
    r = json.loads(out)
    assert r["click"] == [True, 1]            # click: the system browser via the server
    assert r["middle"] == [True, 1]           # a middle click does not open a new WebView2 window
    assert r["right"] == [False, 0]           # the right click stays (context menu)
    assert r["drag"] == [True, 0]             # a link cannot be dragged into the app window
    assert r["sent"] == [["aw_link", "https://example.org/"]] * 2     # the list's own event, with the address


# Fake DOM for Ctrl+V: a q-input, a clipboard with an image (or with text), `fetch` records the uploads.
PASTE = r"""
const L = {}, uploads = [];
const input = { addEventListener: (n, f, cap) => { L[n] = [f, cap]; } };
global.document = { getElementById: (id) => (id === "c5" ? input : null) };
global.window = { path_prefix: "" };
global.MutationObserver = class { observe() {} };
global.ResizeObserver = class { observe() {} };
global.FormData = class { append(k, v, name) { this.name = name; this.size = v.size; } };
global.fetch = (url, o) => { uploads.push([url, o.body.name, o.body.size]); return Promise.resolve({ ok: true }); };
global.createImageBitmap = () => Promise.resolve({ width: 800, height: 600, close() {} });
require(process.argv[1]);
window.awChat.paste("5", "/_nicegui/client/x/upload/5", 3750000);
window.awChat.paste("5", "/_nicegui/client/x/upload/5", 3750000);     // a second attach to the same DOM: nothing
function paste(text) {
  let prevented = false;
  const image = { size: 1234, type: "image/png", name: "image.png" };
  L.paste[0]({ clipboardData: { getData: () => text,
      items: [{ kind: "file", type: "image/png", getAsFile: () => image }] },
    preventDefault() { prevented = true; } });
  return prevented;
}
const withText = paste("text");
const withImage = paste("");
setTimeout(() => console.log(JSON.stringify({ capture: L.paste[1], withText, withImage, uploads })), 20);
"""


def test_ctrl_v_with_image_uploads_it() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    out = subprocess.run([node, "-e", PASTE, str(CHAT_JS)], capture_output=True, text=True, encoding="utf-8",
                         timeout=30, check=True).stdout
    r = json.loads(out)
    assert r["capture"] is True                # before Quasar's field
    assert r["withText"] is False              # text wins: a normal paste
    assert r["withImage"] is True
    assert r["uploads"] == [["/_nicegui/client/x/upload/5", "image.png", 1234]]    # a small image stays as it is


# Fake DOM for the image label: a textarea with a selection; `token` inserts the label at the caret position of the
# paste (or the current selection if the field has focus) and reports `input`.
LABEL = r"""
const L = {}, events = [];
const ta = { value: "", selectionStart: 0, selectionEnd: 0,
  setRangeText(t, s, e, mode) { this.value = this.value.slice(0, s) + t + this.value.slice(e);
    if (mode === "end") { this.selectionStart = this.selectionEnd = s + t.length; } },
  dispatchEvent(e) { events.push(e.type); } };
const input = { addEventListener: (n, f) => { L[n] = f; }, querySelector: () => ta };
global.document = { getElementById: (id) => (id === "c5" ? input : null), activeElement: null };
global.window = { path_prefix: "" };
global.Event = class { constructor(t) { this.type = t; } };
global.MutationObserver = class { observe() {} };
global.ResizeObserver = class { observe() {} };
global.fetch = () => Promise.resolve({ ok: true });
global.FormData = class { append() {} };
require(process.argv[1]);
window.awChat.paste("5", "/u", 3750000);
ta.value = "What is here?"; ta.selectionStart = ta.selectionEnd = 4;       // caret after "What"
L.paste({ clipboardData: { getData: () => "", items: [{ kind: "file", type: "image/png",
  getAsFile: () => ({ size: 1, type: "image/png" }) }] }, preventDefault() {} });
ta.selectionStart = ta.selectionEnd = 13;           // field without focus: the paste position applies
window.awChat.token("5", "[Image 1] ");
const unfocused = ta.value;
window.awChat.token("5", "[Image 2] ");            // a second image of the same paste: after the first
const second = ta.value;
document.activeElement = ta; ta.selectionStart = ta.selectionEnd = 0;   // in focus: the current caret
window.awChat.token("5", "[Image 3] ");
console.log(JSON.stringify({ unfocused, second, focused: ta.value, events }));
"""


def test_image_label_at_caret() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    out = subprocess.run([node, "-e", LABEL, str(CHAT_JS)], capture_output=True, text=True, encoding="utf-8",
                         timeout=30, check=True).stdout
    r = json.loads(out)
    assert r["unfocused"] == "What [Image 1] is here?"     # a space before the label (it would stick), one after exists
    assert r["second"] == "What [Image 1] [Image 2] is here?"
    assert r["focused"] == "[Image 3] What [Image 1] [Image 2] is here?"
    assert r["events"] == ["input", "input", "input"]


# Fake DOM for recalling an input from history: after drawing `settle` puts the caret at the end, focuses and remembers
# the recalled input; the ↑/↓ handlers (`_RECALL_JS`) send to the server only in an empty or unchanged recalled input.
RECALL = r"""
const ta = { value: "old", dataset: {}, focused: false, sel: null,
  focus() { this.focused = true; }, setSelectionRange(s, e) { this.sel = [s, e]; } };
const input = { querySelector: () => ta };
global.document = { getElementById: (id) => (id === "c5" ? input : null) };
global.window = {};
global.MutationObserver = class { observe() {} };
global.ResizeObserver = class { observe() {} };
require(process.argv[1]);
const up = eval(process.argv[2]), down = eval(process.argv[3]);
function key(h, value, recall, mod, caret) {
  const k = caret === undefined ? value.length : caret;
  const t = { value, selectionStart: k, selectionEnd: k, dataset: recall === undefined ? {} : { awRecall: recall } };
  let sent = null, prevented = false;
  global.emit = (v) => { sent = v; };
  h(Object.assign({ target: t, preventDefault() { prevented = true; } }, mod || {}));
  return [sent, prevented];
}
window.awChat.settle("5", "old");
setTimeout(() => {
  const after = { recall: ta.dataset.awRecall, focused: ta.focused, sel: ta.sel, caret: input.awCaret };
  window.awChat.settle("5", null);
  setTimeout(() => {
    console.log(JSON.stringify({ after, kept: "awRecall" in ta.dataset,
      upEmpty: key(up, ""), upRecalled: key(up, "a", "a"), upTyping: key(up, "ab", "a"),
      upShift: key(up, "", undefined, { shiftKey: true }),
      downEmpty: key(down, ""), downRecalled: key(down, "a", "a"),
      upSecondLine: key(up, "a\nb", "a\nb"), upFirstLine: key(up, "a\nb", "a\nb", null, 1),
      downFirstLine: key(down, "a\nb", "a\nb", null, 1), downLastLine: key(down, "a\nb", "a\nb") }));
  }, 5);
}, 5);
"""


def test_recall_input_from_history() -> None:
    from agenticworkspace.ui.components.chat_tab import _RECALL_JS, RECALL_DOWN, RECALL_UP

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    up = _RECALL_JS.format(cond=RECALL_UP)
    down = _RECALL_JS.format(cond=RECALL_DOWN)
    out = subprocess.run([node, "-e", RECALL, str(CHAT_JS), up, down], capture_output=True, text=True,
                         encoding="utf-8", timeout=30, check=True).stdout
    r = json.loads(out)
    assert r["after"] == {"recall": "old", "focused": True, "sel": [3, 3], "caret": [3, 3]}
    assert r["kept"] is False                         # `null`: the input is no longer recalled
    assert r["upEmpty"] == ["", True]
    assert r["upRecalled"] == ["a", True]
    assert r["upTyping"] == [None, False]             # a changed input: a plain caret move
    assert r["upShift"] == [None, False]
    assert r["downEmpty"] == [None, False]
    assert r["downRecalled"] == ["a", True]
    # a multi-line recall: ↑ recalls only with the caret in the first line, ↓ only in the last; else a line move
    assert r["upSecondLine"] == [None, False]
    assert r["upFirstLine"] == ["a\nb", True]
    assert r["downFirstLine"] == [None, False]
    assert r["downLastLine"] == ["a\nb", True]


# NiceGUI 3.19 puts the `id` (`c5`) on the input's `<textarea>` itself, not on the wrapper: `getElementById` returns the
# field, which has no `textarea` descendant. Recall (`settle`), paste (`paste`) and the image label (`token`) must work
# that way too (measured in the real window 2026-12-17: without it ↓ and older ↑ did not work, the image label was not
# inserted).
FIELD = r"""
const L = {}, events = [];
const ta = { tagName: "TEXTAREA", value: "What is here?", selectionStart: 4, selectionEnd: 4, dataset: {},
  focused: false, sel: null, querySelector: () => null, addEventListener: (n, f) => { L[n] = f; },
  focus() { this.focused = true; }, setSelectionRange(s, e) { this.sel = [s, e]; },
  setRangeText(t, s, e, mode) { this.value = this.value.slice(0, s) + t + this.value.slice(e);
    if (mode === "end") { this.selectionStart = this.selectionEnd = s + t.length; } },
  dispatchEvent(e) { events.push(e.type); } };
global.document = { getElementById: (id) => (id === "c5" ? ta : null), activeElement: null };
global.window = { path_prefix: "" };
global.Event = class { constructor(t) { this.type = t; } };
global.MutationObserver = class { observe() {} };
global.ResizeObserver = class { observe() {} };
global.fetch = () => Promise.resolve({ ok: true });
global.FormData = class { append() {} };
require(process.argv[1]);
window.awChat.paste("5", "/u", 3750000);
L.paste({ clipboardData: { getData: () => "", items: [{ kind: "file", type: "image/png",
  getAsFile: () => ({ size: 1, type: "image/png" }) }] }, preventDefault() {} });
const capture = ta.awCaret;
ta.selectionStart = ta.selectionEnd = 13;           // field without focus: the paste position applies
window.awChat.token("5", "[Image 1] ");
const label = ta.value;
ta.value = "old";
window.awChat.settle("5", "old");
setTimeout(() => {
  console.log(JSON.stringify({ capture, label, events, recall: ta.dataset.awRecall, focused: ta.focused,
    sel: ta.sel }));
}, 5);
"""


def test_input_with_id_on_the_field_itself() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    out = subprocess.run([node, "-e", FIELD, str(CHAT_JS)], capture_output=True, text=True, encoding="utf-8",
                         timeout=30, check=True).stdout
    r = json.loads(out)
    assert r["capture"] == [4, 4]
    assert r["label"] == "What [Image 1] is here?"
    assert r["events"] == ["input"]
    assert r["recall"] == "old"
    assert r["focused"] is True
    assert r["sel"] == [3, 3]


# Fake DOM: the chat panel holds the list and, beside it, the side answer; the list is drawn anew when the tab moves.
PANEL = r"""
const P = {}, sent = [];
const panel = { addEventListener: (n, f) => { (P[n] = P[n] || []).push(f); }, contains: () => true };
function makeList(name) {
  return { scrollHeight: 100, scrollTop: 0, clientHeight: 100, firstElementChild: null, addEventListener: () => {},
    contains: () => false, closest: (sel) => (sel === ".aw-chatpanel" ? panel : null),
    dispatchEvent: (ev) => { sent.push([name, ev.type, ev.uri]); } };
}
let list = makeList("first");
global.document = { getElementById: (id) => (id === "c1" ? list : null) };
global.window = { getElement: () => list };
global.CustomEvent = class { constructor(type) { this.type = type; } };
global.MutationObserver = class { observe() {} };
global.ResizeObserver = class { observe() {} };
require(process.argv[1]);
window.awChat.follow("1", "2");
list = makeList("second");
window.awChat.follow("1", "2");
const link = { getAttribute: () => "https://example.org/" };
let prevented = false;
const click = { button: 0, target: { closest: () => link }, preventDefault() { prevented = true; } };
(P.click || []).forEach((f) => f(click));
console.log(JSON.stringify({ prevented: prevented, sent: sent,
  listeners: Object.keys(P).sort().map((k) => [k, P[k].length]) }));
"""


def test_links_beside_the_list_do_not_open_app_window() -> None:
    """The side answer (/btw) is drawn outside the list: a click on its link goes to the server too — once, also after
    the tab has moved to another group (a new list in the same panel)."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    out = subprocess.run([node, "-e", PANEL, str(CHAT_JS)], capture_output=True, text=True, encoding="utf-8",
                         timeout=30, check=True).stdout
    r = json.loads(out)
    assert r["prevented"] is True
    assert r["sent"] == [["second", "aw_link", "https://example.org/"]]      # from the list that is in the page now
    assert r["listeners"] == [["auxclick", 1], ["click", 1], ["dragstart", 1]]
