/* Client helper of the terminal (ARCHITECTURE §18.3). One single path to the size:
   ResizeObserver → fit (conditions: visible, size > 0, font loaded) → terminal.resize → "resize" event → Python
   (TerminalView.apply_size → PTY). A hidden or detached terminal is not measured and sends nothing. */
(function () {
  "use strict";
  if (window.awTerm) return;

  const DEBOUNCE_MS = 80;
  const MIN_W = 40, MIN_H = 20;
  const DROP_WAIT_MS = 2000;            // the longest the window + server need for the path of a dropped file
  const MAX_IMAGE = 20 * 1024 * 1024;   // like MAX_IMAGE_BYTES of the Python paste module
  const pending = {};                    // id → pending attach attempt (detach cancels it)
  const state = {};                     // id → {terminal, el, wrap, ro, timer, fontReady, sent, uploadUrl, cleanup[]}
  const drops = [];                     // pending drops on a terminal {id, names} until the server sends the paths
  const FOCUS_WAIT_MS = 2000;           // the longest drawing the component takes after a tab switch
  let focusTicket = 0;                  // only the latest focus request counts (awTerm.focus)

  function comp(id) {
    try {
      const c = window.getElement ? window.getElement(id) : null;
      return c && c.terminal && c.fit_addon && c.$el ? c : null;
    } catch (e) {
      return null;
    }
  }

  function visible(el) {
    if (!el || !el.isConnected || el.offsetParent === null) return false;
    const r = el.getBoundingClientRect();
    return r.width >= MIN_W && r.height >= MIN_H;
  }

  function fit(id) {
    const st = state[id], c = comp(id);
    if (!st || !c || c.terminal !== st.terminal) return false;
    if (!st.fontReady || !visible(c.$el)) return false;
    let d;
    try {
      d = c.fit_addon.proposeDimensions();
    } catch (e) {
      return false;
    }
    if (!d || !Number.isFinite(d.cols) || !Number.isFinite(d.rows) || d.cols < 2 || d.rows < 1) return false;
    if (d.cols !== c.terminal.cols || d.rows !== c.terminal.rows) {
      c.terminal.resize(d.cols, d.rows);            // fires onResize → report()
    } else {
      report(id, d.cols, d.rows);                   // same size as the default: the PTY must still learn it once
    }
    return true;
  }

  function report(id, cols, rows) {
    const st = state[id], c = comp(id);
    if (!st || !c) return;
    const key = cols + "x" + rows;
    if (st.sent === key) return;
    const viaXterm = st.inResize;
    st.sent = key;
    if (!viaXterm) c.$emit("resize", {cols: cols, rows: rows});   // otherwise the NiceGUI component emits it already
  }

  function schedule(id) {
    const st = state[id];
    if (!st) return;
    clearTimeout(st.timer);
    st.timer = setTimeout(function () { fit(id); }, DEBOUNCE_MS);  // the PTY gets the last value once things settle
  }

  function remeasure(term) {
    // The character width may have been measured with a fallback font: switching the family forces xterm to measure
    // again.
    const family = term.options.fontFamily;
    term.options.fontFamily = "monospace";
    term.options.fontFamily = family;
  }

  function loadFont(id) {
    const st = state[id];
    if (!st) return;
    const done = function () {
      if (state[id] !== st) return;
      remeasure(st.terminal);
      st.fontReady = true;
      fit(id);
    };
    if (!document.fonts || !document.fonts.load) return done();
    const size = st.terminal.options.fontSize || 14;
    const primary = String(st.terminal.options.fontFamily || "monospace").split(",")[0].trim();
    let finished = false;
    const once = function () { if (!finished) { finished = true; done(); } };
    // A sample with accented letters also loads Latin Extended (a separate file with `unicode-range`): otherwise xterm
    // would measure the first accented letter with a fallback font and remember the wrong width. Same for bold.
    const sample = "BESbswy čšžČŠŽ";  // sl-ok: font metrics sample with Slovene letters
    const font = size + "px " + primary;
    Promise.all([document.fonts.load(font, sample), document.fonts.load("bold " + font, sample),
                 document.fonts.ready]).then(once, once);
    setTimeout(once, 1500);                         // the font does not load: measure with the fallback, do not wait forever
  }

  function copy(text) {
    if (!text) return;
    const fallback = function () {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand("copy"); } catch (e) { /* no clipboard */ }
      ta.remove();
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).catch(fallback);
    } else {
      fallback();
    }
  }

  function hint(message, kind) {
    // in the style of the app notices (toast.notify, DESIGN §7): a card at the bottom right, icon of the kind
    const type = kind === "warning" ? "warning" : "info";
    try {
      window.Quasar.Notify.create({message: message, position: "bottom-right", icon: type, group: false,
                                   classes: "aw-toast aw-toast--" + type, timeout: 5000});
    } catch (e) { /* no notice */ }
  }

  function hasFiles(e) {
    const types = e.dataTransfer && e.dataTransfer.types;
    return !!types && Array.prototype.indexOf.call(types, "Files") >= 0;
  }

  function clipboardImage(data) {
    // only an image without text (a screenshot); text wins and xterm pastes it itself
    if (!data || data.getData("text/plain")) return null;
    const items = data.items || [];
    for (let i = 0; i < items.length; i++) {
      if (items[i].kind === "file" && /^image\//.test(items[i].type)) return items[i].getAsFile();
    }
    return null;
  }

  function uploadImage(id, file) {
    // the server (TerminalView._on_image) saves the image and pastes its path back via awTerm.paste
    const st = state[id];
    if (!st || !st.uploadUrl || !file) return hint(window.AW_TEXT.terminal.paste_unavailable, "warning");
    if (file.size > MAX_IMAGE) return hint(window.AW_TEXT.terminal.image_too_large, "warning");
    const form = new FormData();
    form.append("file", file, file.name || "image.png");
    const failed = function () { hint(window.AW_TEXT.chat.image_transfer_failed, "warning"); };
    fetch((window.path_prefix || "") + st.uploadUrl, {method: "POST", body: form})
      .then(function (r) { if (!r.ok) failed(); }, failed);
  }

  function pasteClipboardImage(id) {
    // right click, clipboard without text: an image as with Ctrl+V; if WebView2 does not allow reading, a hint for Ctrl+V
    const denied = function () { hint(window.AW_TEXT.terminal.paste_image_hint); };
    if (!navigator.clipboard || !navigator.clipboard.read) return denied();
    navigator.clipboard.read().then(function (items) {
      for (let i = 0; i < items.length; i++) {
        const type = items[i].types.find(function (t) { return /^image\//.test(t); });
        if (type) {
          return items[i].getType(type).then(function (blob) {
            uploadImage(id, new File([blob], "image." + type.split("/")[1], {type: type}));
          }, denied);
        }
      }
    }, denied);
  }

  function sameNames(a, b) {
    return a.length === b.length && a.slice().sort().join("\n") === b.slice().sort().join("\n");
  }

  function keyHandler(term) {
    return function (e) {
      if (e.type !== "keydown" || !e.ctrlKey || e.altKey || e.metaKey) return true;
      const key = (e.key || "").toLowerCase();
      if (key === "c" && (e.shiftKey || term.hasSelection())) {
        if (term.hasSelection()) {
          copy(term.getSelection());
          if (!e.shiftKey) term.clearSelection();
        }
        e.preventDefault();
        return false;                               // no \x03
      }
      if (key === "v") return false;                // no preventDefault: the browser fires "paste", xterm handles it
      return true;                                  // everything else (Ctrl+C without a selection too) goes to the program
    };
  }

  // Links: the default xterm handlers (OSC 8 and the WebLinksAddon that NiceGUI loads) open an empty window
  // (`window.open()`) and only then set its address; pywebview hands a new window to the system browser right away
  // with the address about:blank, and OSC 8 asks first as well. So both paths send the address to the server
  // (TerminalView._on_link).
  const LINK = /^https?:\/\/\S/i;

  function linkOpener(c) {
    return function (e, uri) {
      if (typeof uri === "string" && LINK.test(uri)) c.$emit("aw_link", {uri: uri});
    };
  }

  function relinkPlainUrls(term, handler) {
    // WebLinksAddon remembers its handler on load: it is replaced with a new instance of the same class
    const list = term._addonManager && term._addonManager._addons;
    const entry = Array.isArray(list) && list.find(function (a) {
      return a && !a.isDisposed && a.instance && "_handler" in a.instance && "_linkProvider" in a.instance;
    });
    if (!entry) {       // another version or load order: plain links open via the default window.open
      console.warn("awTerm: WebLinksAddon not found — plain links are not sent to the system browser");
      return;
    }
    const Addon = entry.instance.constructor;
    entry.instance.dispose();
    term.loadAddon(new Addon(handler));
  }

  function trackScroll(id) {
    const st = state[id];
    if (!st || !st.wrap) return;
    const buf = st.terminal.buffer.active;
    const scrolled = buf.baseY > 0 && buf.viewportY < buf.baseY;   // the alternate screen has baseY = 0
    st.wrap.classList.toggle("aw-term--scrolled", scrolled);
    if (!scrolled) st.wrap.classList.remove("aw-term--new");
    return scrolled;
  }

  function bind(id, c) {
    const term = c.terminal, el = c.$el;
    const st = state[id] = {terminal: term, el: el, wrap: el.closest(".aw-termwrap"), timer: null,
                            fontReady: false, sent: null, inResize: false, cleanup: []};
    const off = function (d) { if (d && d.dispose) st.cleanup.push(function () { d.dispose(); }); };

    off(term.onResize(function (e) {
      st.inResize = true;
      try { report(id, e.cols, e.rows); } finally { st.inResize = false; }
    }));
    off(term.onScroll(function () { trackScroll(id); }));
    off(term.onWriteParsed(function () {
      if (trackScroll(id) && st.wrap) st.wrap.classList.add("aw-term--new");
    }));
    term.attachCustomKeyEventHandler(keyHandler(term));
    const openLink = linkOpener(c);
    term.options.linkHandler = {activate: openLink};
    try { relinkPlainUrls(term, openLink); } catch (e) { console.warn("awTerm: replacing WebLinksAddon failed", e); }

    const viewport = el.querySelector(".xterm-viewport");
    if (viewport) {
      const onScroll = function () { trackScroll(id); };
      viewport.addEventListener("scroll", onScroll, {passive: true});
      st.cleanup.push(function () { viewport.removeEventListener("scroll", onScroll); });
    }

    const onContext = function (e) {
      e.preventDefault();
      if (term.hasSelection()) {
        copy(term.getSelection());
        term.clearSelection();
        return;
      }
      const denied = function () { hint(window.AW_TEXT.terminal.paste_hint); };
      if (!navigator.clipboard || !navigator.clipboard.readText) return denied();
      navigator.clipboard.readText().then(function (text) {
        if (text) return term.paste(text);
        pasteClipboardImage(id);                    // no text: maybe a screenshot
      }, denied);
    };
    el.addEventListener("contextmenu", onContext);
    st.cleanup.push(function () { el.removeEventListener("contextmenu", onContext); });

    // Ctrl+V with an image: captured before xterm (its text paste would be empty)
    const onPaste = function (e) {
      const image = clipboardImage(e.clipboardData);
      if (!image) return;
      e.preventDefault();
      e.stopPropagation();
      uploadImage(id, image);
    };
    el.addEventListener("paste", onPaste, true);
    st.cleanup.push(function () { el.removeEventListener("paste", onPaste, true); });

    // File drop: only the window (pywebview) knows the full path, so the page only remembers the target terminal
    const mark = function (on) { if (st.wrap) st.wrap.classList.toggle("aw-term--drop", on); };
    const onDragOver = function (e) {
      if (!hasFiles(e)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "copy";
      mark(true);
    };
    const onDragLeave = function (e) { if (!el.contains(e.relatedTarget)) mark(false); };
    const onDrop = function (e) {
      mark(false);
      if (!hasFiles(e)) return;
      e.preventDefault();                           // otherwise WebView2 would show the file instead of the app
      if (!window.pywebview) return hint(window.AW_TEXT.terminal.drop_app_only);
      const names = Array.prototype.map.call(e.dataTransfer.files || [], function (f) { return f.name; });
      const drop = {id: id, names: names};
      drops.push(drop);
      setTimeout(function () {
        const i = drops.indexOf(drop);
        if (i >= 0) {
          drops.splice(i, 1);
          hint(window.AW_TEXT.terminal.drop_failed, "warning");
        }
      }, DROP_WAIT_MS);
    };
    [["dragover", onDragOver], ["dragleave", onDragLeave], ["drop", onDrop]].forEach(function (p) {
      el.addEventListener(p[0], p[1]);
      st.cleanup.push(function () { el.removeEventListener(p[0], p[1]); });
    });

    if (window.ResizeObserver) {
      st.ro = new ResizeObserver(function () { schedule(id); });
      st.ro.observe(el);
      st.cleanup.push(function () { st.ro.disconnect(); });
    }

    // Display scale (devicePixelRatio): a listener holds for one value, so it subscribes again after a change.
    let mq = null;
    const onDpr = function () { watchDpr(); schedule(id); };
    const watchDpr = function () {
      if (mq) mq.removeEventListener("change", onDpr);
      mq = window.matchMedia("(resolution: " + window.devicePixelRatio + "dppx)");
      mq.addEventListener("change", onDpr);
    };
    if (window.matchMedia) {
      watchDpr();
      st.cleanup.push(function () { if (mq) mq.removeEventListener("change", onDpr); });
    }

    loadFont(id);
  }

  window.awTerm = {
    attach: function (id, opts) {
      const started = performance.now();
      const attempt = function () {
        const c = comp(id);
        if (c) {
          if (state[id] && state[id].terminal === c.terminal) return;   // already attached
          window.awTerm.detach(id);
          if (opts && opts.fontFamily) c.terminal.options.fontFamily = opts.fontFamily;
          if (opts && opts.fontSize) c.terminal.options.fontSize = opts.fontSize;
          bind(id, c);
          state[id].uploadUrl = (opts && opts.uploadUrl) || null;
          c.$emit("aw_ready");                      // only now Python starts the replay and reading
        } else if (performance.now() - started < 2000) {
          requestAnimationFrame(attempt);
        } else if (pending[id] === attempt) {
          setTimeout(attempt, 150);                 // the tab has not been shown yet (the component draws on first show)
        }
      };
      pending[id] = attempt;
      attempt();
    },
    detach: function (id) {
      delete pending[id];
      const st = state[id];
      if (!st) return;
      clearTimeout(st.timer);
      st.cleanup.forEach(function (fn) { try { fn(); } catch (e) { /* already removed */ } });
      delete state[id];
    },
    fit: function (id) { return fit(id); },
    setFontFamily: function (id, family) {
      const st = state[id];
      if (!st || !family) return;
      st.terminal.options.fontFamily = family;
      st.fontReady = false;
      loadFont(id);
    },
    setFontSize: function (id, px) {
      const st = state[id];
      if (!st) return;
      st.terminal.options.fontSize = px;
      st.fontReady = false;
      loadFont(id);
    },
    replay: function (id, text) {
      return new Promise(function (resolve) {
        const c = comp(id);
        if (!c || !text) return resolve();
        c.terminal.write(text, resolve);
      });
    },
    scrollToBottom: function (id) {
      const c = comp(id);
      if (!c) return;
      c.terminal.scrollToBottom();
      trackScroll(id);
      c.terminal.focus();
    },
    focus: function (id) {
      // A request from the server (session tab opened or selected): the component may still be drawing or the panel
      // not visible yet, so it waits up to FOCUS_WAIT_MS. Only the latest request counts; if the user clicked or typed
      // in the meantime, it does not interrupt. (A focus move alone is no sign: a vanished button or a closed menu
      // moves it without the user.)
      const ticket = ++focusTicket, started = performance.now();
      let acted = false;
      const onAct = function () { acted = true; };
      const stop = function () {
        document.removeEventListener("pointerdown", onAct, true);
        document.removeEventListener("keydown", onAct, true);
      };
      document.addEventListener("pointerdown", onAct, true);
      document.addEventListener("keydown", onAct, true);
      const attempt = function () {
        if (ticket !== focusTicket || acted) return stop();
        const st = state[id], c = comp(id);
        if (st && c && c.terminal === st.terminal && visible(c.$el)) {
          stop();
          c.terminal.focus();
        } else if (performance.now() - started < FOCUS_WAIT_MS) {
          requestAnimationFrame(attempt);
        } else {
          stop();
        }
      };
      attempt();
    },
    setThemeAll: function (palette) {               // theme switch: all attached terminals at once
      Object.keys(state).forEach(function (id) {
        const st = state[id];
        if (st && st.terminal) st.terminal.options.theme = palette;
      });
    },
    setFontAll: function (family) {                 // theme switch with its own code font: new character size → fit
      Object.keys(state).forEach(function (id) {
        const st = state[id];
        if (st && st.terminal && st.terminal.options.fontFamily !== family) window.awTerm.setFontFamily(id, family);
      });
    },
    size: function (id) {                           // for checks: the size as the view sees it
      const c = comp(id);
      return c ? {cols: c.terminal.cols, rows: c.terminal.rows} : null;
    },
    paste: function (id, text) {                    // path of a pasted image (server) or of a dropped file
      const st = state[id];
      if (!st || !text) return;
      st.terminal.paste(text);                      // through xterm: the program's paste mode (bracketed paste)
      st.terminal.focus();
    },
    dropText: function (text, message, names) {     // server (terminal_tab.on_native_drop): paths of one drop
      // the drop with the same file names; without names (path unknown) the oldest pending one
      const list = names || [];
      const i = list.length ? drops.findIndex(function (d) { return sameNames(d.names, list); })
                            : (drops.length ? 0 : -1);
      if (i < 0) return false;                      // the drop was not on a terminal
      const target = drops.splice(i, 1)[0];
      if (!text) {
        // an unsafe name or a file without a path (e.g. an image from a browser)
        hint(message || window.AW_TEXT.terminal.drop_failed, "warning");
        return false;
      }
      window.awTerm.paste(target.id, text);
      return true;
    },
  };
  // A drop elsewhere than on a terminal: in window mode NiceGUI itself cancels `dragover` and `drop` of files on
  // `document` (WebView2 does not replace the app with a view of the file); our own ban would block the editor too.

  let widthTimer = null, widthWatched = false;
  window.awLayout = {
    watchWidth: function () {
      const send = function () {
        if (window.emitEvent) window.emitEvent("aw_width", {width: window.innerWidth});
      };
      if (!widthWatched) {
        widthWatched = true;
        window.addEventListener("resize", function () {
          clearTimeout(widthTimer);
          widthTimer = setTimeout(send, 120);
        });
      }
      send();
    },
  };
})();
