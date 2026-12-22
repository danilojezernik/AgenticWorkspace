// Editor syntax colours from the theme tokens `--aw-cm-*` (style.css, DESIGN §2.4), the same ones Chat and diffs
// use. The CodeMirror themes `darcula` / `vscodeLight` keep their structure (which kind of code gets which colour);
// only each colour is replaced by its token, so every app theme can tune it to ≥ 4.5 : 1 on its own backgrounds.
//
// How: the theme's HighlightStyle has a StyleModule with one rule per colour (`.ͼ1b{color:#cc7832}`). Its rules are
// copied once, with the colour swapped for `var(--aw-cm-…)` and the selector prefixed by `.cm-editor` (more specific,
// so it wins over the original). Done when the first editor appears: the CodeMirror bundle is loaded by then.
(() => {
  // CodeMirror theme → original colour (lower case) → token suffix; every colour of both themes is listed
  // (test_style.py reads them from the installed bundle). vscodeLight links take the name colour, invalid code the
  // string red.
  const MAP = {
    "darcula": {"#cc7832": "k", "#bd93f9": "n", "#61a151": "c", "#6a8759": "s", "#a9b7c6": "v", "#ffc66d": "p",
                "#ff79c6": "tag", "#ffb86c": "t"},
    "vscodeLight": {"#0000ff": "k", "#af00db": "kc", "#0070c1": "v", "#267f99": "t", "#795e26": "f", "#098658": "n",
                    "#383a42": "o", "#a31515": "s", "#008000": "c", "#4078f2": "v", "#e45649": "s"}
  };

  // The HighlightStyle inside a theme extension (nested arrays, facet providers `.value`, precedence `.inner`).
  function findStyle(ext, HighlightStyle, depth = 0) {
    if (!ext || depth > 6) return null;
    if (ext instanceof HighlightStyle) return ext;
    if (Array.isArray(ext)) {
      for (const part of ext) {
        const found = findStyle(part, HighlightStyle, depth + 1);
        if (found) return found;
      }
      return null;
    }
    if (typeof ext === "object") {
      return findStyle(ext.value, HighlightStyle, depth + 1) || findStyle(ext.inner, HighlightStyle, depth + 1);
    }
    return null;
  }

  function themeRules(name, rules, map) {
    return rules.replace(/([^{}]+)\{([^{}]*)\}/g, (all, selector, body) => {
      // `color` only (not `background-color` / `border-color`)
      const swapped = body.replace(/(^|[;\s])color:\s*(#[0-9a-fA-F]{6})\b/g, (m, lead, hex) => {
        const token = map[hex.toLowerCase()];
        if (!token) console.warn("aw syntax: colour without a token in", name, hex);
        return token ? `${lead}color: var(--aw-cm-${token})` : m;
      });
      if (swapped === body) return "";
      return selector.split(",").map((s) => `.cm-editor ${s.trim()}`).join(", ") + ` {${swapped}}\n`;
    });
  }

  let started = false;
  async function apply() {
    started = true;
    try {
      const CM = await import("nicegui-codemirror");
      let css = "";
      for (const [name, map] of Object.entries(MAP)) {
        const style = findStyle(CM.themes[name], CM.HighlightStyle);
        if (!style || !style.module) {
          console.warn("aw syntax: no HighlightStyle in theme", name);
          continue;
        }
        css += themeRules(name, style.module.getRules(), map);
      }
      const el = document.createElement("style");
      el.id = "aw-syntax";
      el.textContent = css;
      document.head.appendChild(el);
    } catch (err) {
      console.warn("aw syntax: editor colours stay as in the CodeMirror theme", err);
    }
  }

  // Wait for the first editor, then stop watching. Only added nodes are checked (Chat streams many changes).
  const isEditor = (n) => n.nodeType === 1 && (n.matches(".cm-editor") || n.querySelector(".cm-editor") !== null);
  const observer = new MutationObserver((records) => {
    if (!started && records.some((r) => [...r.addedNodes].some(isEditor))) {
      observer.disconnect();
      apply();
    }
  });
  const watch = () => {
    if (document.querySelector(".cm-editor")) apply();     // mounted before this ran (restored tabs)
    else observer.observe(document.body, {childList: true, subtree: true});
  };
  if (document.body) watch(); else document.addEventListener("DOMContentLoaded", watch);
})();
