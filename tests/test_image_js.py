"""Contract of `assets/image.js`: fit, zoom around the pointer, limits, crisp pixels, restoring the last good image and
attaching listeners (design 2026-11-29-predogled-slik). The fake DOM mimics `margin:auto` in a surface with
`padding:16px`."""
import json
import shutil
import subprocess
from importlib.resources import files
from pathlib import Path

import pytest

from agenticworkspace.ui.components import theme

IMAGE_JS = Path(str(files("agenticworkspace"))) / "assets" / "image.js"

SCRIPT = r"""
const onDocument = {}, labels = {}, observed = [];
global.document = {
  addEventListener: (name, f, o) => { (onDocument[name] = onDocument[name] || []).push([f, o]); },
  getElementById: (id) => labels[id] || null,
};
global.window = { devicePixelRatio: 1, AW_TEXT: { image: { percent: "{n} %" } } };
window.ResizeObserver = function (cb) { this.observe = (el) => observed.push([el, cb]); };
require(process.argv[1]);
const S = window.awImage, MARGIN = 16;

function surface(id, cw, ch) {
  const s = { id, clientWidth: cw, clientHeight: ch, scrollLeft: 0, scrollTop: 0, dataset: { percent: "p-" + id },
    listeners: [], addEventListener(name, f, o) { this.listeners.push([name, f, o]); },
    getBoundingClientRect: () => ({ left: 0, top: 0 }), querySelector: (sel) => (sel === "img" ? s.img : null) };
  labels["p-" + id] = { textContent: "" };
  return s;
}
function image(s, o) {
  const img = { dataset: { kind: o.kind || "raster" }, naturalWidth: o.nw || 0, naturalHeight: o.nh || 0, style: {},
    src: o.src || "A", closest: (sel) => (sel === ".aw-image" ? s : null),
    getBoundingClientRect() {
      const iw = parseFloat(img.style.width) || img.naturalWidth;
      const ih = parseFloat(img.style.height) || img.naturalHeight;
      return { left: MARGIN + Math.max(0, (s.clientWidth - 2 * MARGIN - iw) / 2) - s.scrollLeft,
               top: MARGIN + Math.max(0, (s.clientHeight - 2 * MARGIN - ih) / 2) - s.scrollTop };
    } };
  if (o.w !== undefined) { img.dataset.w = o.w; img.dataset.h = o.h; }
  s.img = img;
  return img;
}
let n = 0;
function fresh(o, cw = 232, ch = 182) { const s = surface("s" + (++n), cw, ch); return [s, image(s, o)]; }
const pct = (s) => labels["p-" + s.id].textContent;
const out = {};

const [s1, i1] = fresh({ nw: 400, nh: 300 });
out.fit = [S.loaded(i1), i1.style.width, i1.style.height, pct(s1), S.state(s1).fit];
const [s2, i2] = fresh({ nw: 16, nh: 16 });
S.loaded(i2);
out.small = [pct(s2), i2.style.width];
S.step(s1, 1);
out.step = [S.state(s1).z, pct(s1), S.state(s1).fit, i1.style.width];

const [s3, i3] = fresh({ nw: 400, nh: 300 });
S.loaded(i3);
let prevented = false;
const wheelEvent = (ctrl) => ({ ctrlKey: ctrl, deltaY: -100, clientX: 116, clientY: 91, currentTarget: s3,
                                preventDefault: () => { prevented = true; } });
S.wheel(wheelEvent(true));
out.anchor = [prevented, S.state(s3).z, s3.scrollLeft, s3.scrollTop];
prevented = false;
S.wheel(wheelEvent(false));
out.no_ctrl = [prevented, S.state(s3).z];
// pinch (touchpad): many events with a tiny deltaY, zoom is proportional
const [sp, ip] = fresh({ nw: 400, nh: 300 });
S.loaded(ip);
for (let k = 0; k < 10; k++) S.wheel({ ctrlKey: true, deltaY: -10, clientX: 116, clientY: 91, currentTarget: sp,
                                       preventDefault: () => {} });
out.pinch = Math.round(S.state(sp).z * 1e6) / 1e6;

const [s4, i4] = fresh({ nw: 400, nh: 300 });
S.loaded(i4);
for (let k = 0; k < 20; k++) S.step(s4, 1);
const top = pct(s4);
for (let k = 0; k < 30; k++) S.step(s4, -1);
out.limits = [top, pct(s4), S.state(s4).z];
S.actual(s4);
const act = [pct(s4), S.state(s4).fit];
S.fit(s4);
out.actual = [...act, pct(s4), S.state(s4).fit];

const [s5, i5] = fresh({ nw: 400, nh: 300 });
S.loaded(i5);
S.step(s5, 1);
s5.clientWidth = 0;
S.apply(s5);
S.fit(s5);
out.hidden = [i5.style.width, S.state(s5).z];
const [s6, i6] = fresh({ nw: 400, nh: 300 }, 0, 0);
S.loaded(i6);
out.hidden_on_load = [i6.style.width === undefined, S.state(s6).z];

window.devicePixelRatio = 2;
const [s7, i7] = fresh({ nw: 400, nh: 300 });
S.loaded(i7);
S.actual(s7);
const crisp = [i7.style.imageRendering];
window.devicePixelRatio = 1.5;
S.actual(s7);
crisp.push(i7.style.imageRendering);
S.step(s7, 1);
S.step(s7, 1);
crisp.push(i7.style.imageRendering);
window.devicePixelRatio = 1;
const [s8, i8] = fresh({ kind: "svg", nw: 300, nh: 150, w: "24", h: "16" });
const svg = [S.loaded(i8), i8.style.width];
for (let k = 0; k < 7; k++) S.step(s8, 1);
crisp.push(i8.style.imageRendering);
out.crisp = crisp;
out.svg = svg;
const [s9, i9] = fresh({ kind: "svg", nw: 300, nh: 150, w: "0", h: "0" });
out.svg_no_size = [S.loaded(i9), i9.style.width, i9.style.height, pct(s9)];

const [, i10] = fresh({ nw: 10, nh: 10, src: "A" });
const r1 = S.loaded(i10) !== null;
i10.src = "B";
S.error(i10);
const afterError = i10.src;
const r2 = S.loaded(i10);
i10.src = "C";
out.restore = [r1, afterError, r2, S.loaded(i10) !== null];
out.restore_visible = i10.style.visibility || "";
const [, i11] = fresh({ nw: 10, nh: 10, src: "X" });
S.error(i11);
out.no_good = [i11.src, i11.style.visibility];
i11.src = "Y";
S.loaded(i11);
out.no_good.push(i11.style.visibility);

const s1b = surface("s1", 232, 182);
const i1b = image(s1b, { nw: 400, nh: 300 });
S.loaded(i1b);
out.again = [pct(s1b), S.state(s1b).fit];

const [s12, i12] = fresh({ nw: 400, nh: 300 });
S.loaded(i12);
S.loaded(i12);
const cb = observed.find(([el]) => el === s12)[1];
s12.clientWidth = 432; s12.clientHeight = 332;
cb();
const large = pct(s12);
S.step(s12, -1);
const z = S.state(s12).z;
s12.clientWidth = 232; s12.clientHeight = 182;
cb();
out.observer = [large, S.state(s12).z === z, observed.filter(([el]) => el === s12).length];

const [s13, i13] = fresh({ nw: 400, nh: 300 });
S.loaded(i13);
function press(o) {
  let p = false;
  S.key({ ctrlKey: !!o.ctrl, altKey: false, metaKey: false, key: o.key, preventDefault: () => { p = true; },
          target: { closest: (sel) => (o.outside ? null : sel === ".aw-image" ? s13 : null) } });
  return [pct(s13), p];
}
out.keys = [press({ ctrl: true, key: "=" }), press({ ctrl: true, key: "+" }), press({ ctrl: true, key: "-" }),
            press({ ctrl: true, key: "0" }), press({ key: "=" }), press({ ctrl: true, key: "=", outside: true })];

const [over, overOpts] = onDocument.pointerover[0];
out.pointerover_passive = !!overOpts && overOpts.passive === true;
out.keydown = !!onDocument.keydown && onDocument.keydown[0][0] === S.key;
out.wheel_on_document = "wheel" in onDocument;
const [s14] = fresh({ nw: 1, nh: 1 });
const overS14 = { target: { closest: (sel) => (sel === ".aw-image" ? s14 : null) } };
over(overS14); over(overS14); over({ target: { closest: () => null } }); over({ target: {} });
out.attached = s14.listeners.map(([name, f, o]) => [name, f === S.wheel, o && o.passive]);
// a surface created under a resting pointer (pointerover never reached it): the wheel attaches on image load
const [s15, i15] = fresh({ nw: 10, nh: 10 });
S.loaded(i15);
S.loaded(i15);
const onLoad = s15.listeners.map(([name, f, o]) => [name, f === S.wheel, o && o.passive]);
over({ target: { closest: (sel) => (sel === ".aw-image" ? s15 : null) } });
out.attached_on_load = [onLoad, s15.listeners.length];
out.constants = [S.MIN, S.MAX, S.STEP, S.MARGIN];
console.log(JSON.stringify(out));
"""


def test_image_js_zoom() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    out = subprocess.run([node, "-e", SCRIPT, str(IMAGE_JS)],
                         capture_output=True, text=True, encoding="utf-8", timeout=30, check=True).stdout
    res = json.loads(out)
    # default "Fit": a large image shrinks to the surface content (232 − 2·16 = 200 × 150), a small one stays 100 %
    assert res["fit"] == [[400, 300], "200px", "150px", "50 %", True]
    assert res["small"] == ["100 %", "16px"]
    assert res["step"] == [0.625, "63 %", False, "250px"]
    # Ctrl+wheel: the point under the pointer (image pixel 200, 150) stays under the pointer
    assert res["anchor"] == [True, 0.625, 25, 18.75]
    # pinch: 10 × deltaY −10 = one wheel notch (−100) → ×1.25 in total (0.5 → 0.625), not ×1.25¹⁰
    assert res["pinch"] == 0.625
    assert res["no_ctrl"] == [False, 0.625]
    assert res["limits"] == ["3200 %", "5 %", 0.05]
    assert res["actual"] == ["100 %", False, "50 %", True]
    # a hidden panel (keep-alive) measures 0: the zoom is not knocked down to 5 %
    assert res["hidden"] == ["250px", 0.625]
    assert res["hidden_on_load"] == [True, 1]
    # crisp pixels once an image pixel covers at least 2 device pixels; never for SVG
    assert res["crisp"] == ["pixelated", "", "pixelated", ""]
    assert res["svg"] == [[24, 16], "24px"]
    assert res["svg_no_size"] == [[0, 0], "200px", "150px", "100 %"]
    # invalid SVG: the last good image comes back; reloading it is not a new image
    assert res["restore"] == [True, "A", None, True]
    assert res["restore_visible"] == ""
    # invalid already on open (no last good image): hidden instead of a broken icon, the first valid one shows it
    assert res["no_good"] == ["X", "hidden", ""]
    # a surface with the same id (tab moved to another group) keeps its zoom
    assert res["again"] == ["63 %", False]
    assert res["observer"] == ["100 %", True, 1]
    assert res["keys"] == [["63 %", True], ["78 %", True], ["63 %", True], ["100 %", True],
                           ["100 %", False], ["100 %", False]]
    assert res["pointerover_passive"] is True
    assert res["keydown"] is True
    assert res["wheel_on_document"] is False
    assert res["attached"] == [["wheel", True, False]]         # once per surface, non-passive (preventDefault)
    assert res["attached_on_load"] == [[["wheel", True, False]], 1]     # already before pointerover, then not again
    assert res["constants"] == [0.05, 32, 1.25, 16]


def test_image_js_contract() -> None:
    js = IMAGE_JS.read_text(encoding="utf-8")
    assert "http://" not in js and "https://" not in js    # no CDN
    src = Path(theme.__file__).read_text(encoding="utf-8")
    assert 'asset_url("image.js")' in src
