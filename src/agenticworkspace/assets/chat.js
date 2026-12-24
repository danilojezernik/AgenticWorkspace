/* Chat tab (DESIGN §4.4a): at the bottom the list follows new messages; while the user reads older ones the position
   does not move and "Latest message" shows (like "To bottom" in the terminal). The jump is instant (no animations,
   §9).
   Links in replies never open in the app window: the server checks them and opens a web address in the browser, a
   path it has found on disk in the editor or in File Explorer.
   Ctrl+V with an image in the input: the image (shrunk if needed) is sent to the address of the tab's hidden uploader;
   the server (ChatTab._on_image) saves it, attaches it to the next message and with `token` inserts the image label
   ("[Image n]") at the caret position of the paste (like "[Image #1]" in Claude Code). Local, no dependencies. */
(function () {
  "use strict";
  var NEAR = 48;                    // px: this close to the bottom still counts as "at the bottom"
  var MAX_EDGE = 1568;              // px: longer image side — Claude shrinks a bigger one itself, a bigger upload is waste
  var SOFT_BYTES = 1000000;         // above this the image goes as JPEG: less for Claude, preview and chat record

  function el(id) { return document.getElementById("c" + id); }
  /* Input field: NiceGUI 3.19 puts the `id` on the `<textarea>` itself (not on the wrapper), so `querySelector` finds
     no descendant. */
  function field(root) {
    if (!root) return null;
    if (root.tagName === "TEXTAREA") return root;
    return root.querySelector ? root.querySelector("textarea") : null;
  }
  function atBottom(list) { return list.scrollHeight - list.scrollTop - list.clientHeight < NEAR; }
  function show(jump, on) { if (jump) jump.classList.toggle("aw-chat-jump--on", on); }
  function toBottom(list) { list.scrollTop = list.scrollHeight; }

  /* Attach following to the list (`.aw-chat-list`) and the button; the element may not be drawn yet — try again. */
  function follow(listId, jumpId, tries) {
    var list = el(listId), jump = el(jumpId);
    tries = tries || 0;
    if (!list) {
      if (tries < 50) setTimeout(function () { follow(listId, jumpId, tries + 1); }, 50);
      return;
    }
    if (list.awChat) return;
    var state = {bottom: true, jump: jump};
    list.awChat = state;
    list.addEventListener("scroll", function () {
      state.bottom = atBottom(list);
      if (state.bottom) show(state.jump || el(jumpId), false);
    }, {passive: true});
    function changed() {
      if (state.bottom) {
        toBottom(list);
        show(state.jump || el(jumpId), false);
      } else {
        show(state.jump || el(jumpId), true);
      }
    }
    new MutationObserver(changed).observe(list, {childList: true, subtree: true, characterData: true});
    var ro = new ResizeObserver(changed);
    ro.observe(list);
    if (list.firstElementChild) ro.observe(list.firstElementChild);
    links((list.closest && list.closest(".aw-chatpanel")) || list, listId);
    toBottom(list);
  }

  /* Links of the whole chat panel — the replies in the list and the side answer (/btw) beside it: a click sends the
     address to the server (`aw_link` of the list's element) and never navigates. Once per panel: when the tab moves to
     another group the list may be drawn anew in a panel that already listens — the event leaves from the list that is
     in the page at the click.
     The list is a plain element, so it has no Vue `$emit`: the server's listener is a DOM listener and the address
     goes as a property of a DOM event (`uri` — the only one the server asks for). */
  function links(scope, listId) {
    if (scope.awLinks) return;
    scope.awLinks = true;
    function link(e) {
      var a = e.target && e.target.closest ? e.target.closest("a[href]") : null;
      return a && scope.contains(a) ? a : null;
    }
    function open(e) {
      var a = link(e);
      if (!a) return;
      e.preventDefault();
      var list = el(listId);
      if (!list) return;
      var ev = new CustomEvent("aw_link");
      ev.uri = a.getAttribute("href");
      list.dispatchEvent(ev);
    }
    scope.addEventListener("click", open);
    /* A middle click would open a new WebView2 window; the right click stays (context menu). */
    scope.addEventListener("auxclick", function (e) { if (e.button === 1) open(e); });
    /* A dragged link dropped into the window would navigate it away from the app. */
    scope.addEventListener("dragstart", function (e) { if (link(e)) e.preventDefault(); });
  }

  /* Click on "Latest message": to the bottom and follow again. */
  function jump(listId, jumpId) {
    var list = el(listId);
    if (!list) return;
    toBottom(list);
    if (list.awChat) list.awChat.bottom = true;
    show(el(jumpId), false);
  }

  function hint(message) {
    // in the style of the app notices (toast.notify, DESIGN §7)
    try {
      window.Quasar.Notify.create({message: message, position: "bottom-right", icon: "warning", group: false,
                                   classes: "aw-toast aw-toast--warning", timeout: 5000});
    } catch (e) { /* no notice */ }
  }

  function clipboardImages(data) {
    // only images without text (a screenshot); text wins and is pasted as usual
    if (!data || data.getData("text/plain")) return [];
    var out = [], items = data.items || [];
    for (var i = 0; i < items.length; i++) {
      if (items[i].kind === "file" && /^image\//.test(items[i].type)) {
        var f = items[i].getAsFile();
        if (f) out.push(f);
      }
    }
    return out;
  }

  function toBlob(canvas, type, quality) {
    return new Promise(function (ok) { canvas.toBlob(ok, type, quality); });
  }

  /* An image with its longer side up to MAX_EDGE: PNG up to SOFT_BYTES, else JPEG (white background instead of
     transparency). GIF stays as it is (animation). A small image within the limits stays unchanged. */
  function shrink(file) {
    if (file.type === "image/gif" || typeof createImageBitmap !== "function") return Promise.resolve(file);
    return createImageBitmap(file).then(function (bmp) {
      var scale = Math.min(1, MAX_EDGE / Math.max(bmp.width, bmp.height));
      if (scale === 1 && file.size <= SOFT_BYTES) { bmp.close(); return file; }
      var c = document.createElement("canvas");
      c.width = Math.max(1, Math.round(bmp.width * scale));
      c.height = Math.max(1, Math.round(bmp.height * scale));
      var g = c.getContext("2d");
      g.drawImage(bmp, 0, 0, c.width, c.height);
      bmp.close();
      return toBlob(c, "image/png").then(function (png) {
        if (png && png.size <= SOFT_BYTES) return png;
        g.globalCompositeOperation = "destination-over";
        g.fillStyle = "white";
        g.fillRect(0, 0, c.width, c.height);
        return toBlob(c, "image/jpeg", 0.85);
      });
    });
  }

  /* Ctrl+V in the input (`inputId` is the q-input element) → images to `url`; attaching again to the same DOM does
     nothing. */
  function paste(inputId, url, maxBytes, tries) {
    var root = el(inputId);
    tries = tries || 0;
    if (!root) {
      if (tries < 50) setTimeout(function () { paste(inputId, url, maxBytes, tries + 1); }, 50);
      return;
    }
    if (root.awPaste) return;
    root.awPaste = true;
    var failed = function () { hint(window.AW_TEXT.chat.image_transfer_failed); };
    function send(file) {
      return shrink(file).then(function (blob) {
        if (!blob || blob.size > maxBytes) return hint(window.AW_TEXT.chat.image_still_too_large);
        var ext = blob.type === "image/jpeg" ? "jpg" : (blob.type.split("/")[1] || "png");
        var form = new FormData();
        form.append("file", blob, "image." + ext);
        return fetch((window.path_prefix || "") + url, {method: "POST", body: form})
          .then(function (r) { if (!r.ok) failed(); });
      }).catch(failed);
    }
    root.addEventListener("paste", function (e) {
      var files = clipboardImages(e.clipboardData);
      if (!files.length) return;
      e.preventDefault();
      var ta = field(root);
      if (ta) root.awCaret = [ta.selectionStart, ta.selectionEnd];      // the image label goes there
      /* in sequence: attachments keep the paste order, and the server checks the limits one by one */
      files.reduce(function (prev, file) {
        return prev.then(function () { return send(file); });
      }, Promise.resolve());
    }, true);
  }

  /* Label of a pasted image at the caret (field in focus) or where it was at the paste; a space before it if it would
     stick to a word, and after it only if there is none yet. The `input` event reports the new text to the field and
     the server as if the user had typed it. */
  function token(inputId, text) {
    var root = el(inputId);
    var ta = field(root);
    if (!ta) return;
    var len = ta.value.length, at = root.awCaret || [len, len];
    var focused = document.activeElement === ta;
    var start = Math.min(focused ? ta.selectionStart : at[0], len);
    var end = Math.min(Math.max(focused ? ta.selectionEnd : at[1], start), len);
    if (start > 0 && !/\s/.test(ta.value.charAt(start - 1))) text = " " + text;
    if (/\s/.test(ta.value.charAt(end))) text = text.replace(/\s+$/, "");      // no double space
    ta.setRangeText(text, start, end, "end");
    root.awCaret = [ta.selectionStart, ta.selectionEnd];
    ta.dispatchEvent(new Event("input", {bubbles: true}));
  }

  // After an input from history is inserted (the server set the value): focus, caret to the end and the recall mark
  // that ↑/↓ compare with the text (`recall` null = the input is not recalled). After the new value is drawn (Vue sets
  // it asynchronously).
  function settle(inputId, recall, tries) {
    setTimeout(function () {
      var root = el(inputId);
      var ta = field(root);
      if (!ta) {                    // a new Chat tab: the field is still being drawn
        if ((tries || 0) < 5) settle(inputId, recall, (tries || 0) + 1);
        return;
      }
      if (recall === null) delete ta.dataset.awRecall;
      else ta.dataset.awRecall = recall;
      ta.focus();
      var n = ta.value.length;
      ta.setSelectionRange(n, n);
      root.awCaret = [n, n];
    }, tries ? 50 : 0);
  }

  window.awChat = {follow: follow, jump: jump, paste: paste, token: token, settle: settle};
})();
