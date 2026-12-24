// Tiny DOM helpers shared by every component and view. Frozen after WP5.

let counter = 0;
/** A unique id for label/aria wiring: uid("pace") -> "pace-7". */
export function uid(prefix = "id") {
  counter += 1;
  return `${prefix}-${counter}`;
}

/** A click's action that a double click, or another click while it runs, doesn't start again. */
export function once(action) {
  let running = false;
  return async (ev) => {
    if (running || (ev && ev.detail > 1)) return;
    running = true;
    try { await action(ev); } finally { running = false; }
  };
}

/**
 * h("div", {class: "row", onclick: fn, dataset: {id: "x"}, style: {...}}, child, "text", [more])
 * - attributes starting with "on" are event listeners
 * - `class` may be a string or an array (falsy entries dropped); `dataset` and `style` objects are merged
 * - boolean attributes: true sets "", false/null/undefined leaves it out
 * - children: nodes, strings, numbers, arrays (flattened), null/false (skipped)
 */
export function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null || v === false) continue;
      if (k === "class") el.className = Array.isArray(v) ? v.filter(Boolean).join(" ") : v;
      else if (k === "dataset") Object.assign(el.dataset, v);
      else if (k === "style" && typeof v === "object") {
        for (const [sk, sv] of Object.entries(v)) {
          if (sk.startsWith("--")) el.style.setProperty(sk, sv);
          else el.style[sk] = sv;
        }
      } else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2).toLowerCase(), v);
      else if (k === "value" && "value" in el) el.value = v;
      else if (k === "checked" || k === "selected" || k === "disabled" || k === "readOnly" || k === "hidden") el[k] = !!v;
      else if (v === true) el.setAttribute(k, "");
      else el.setAttribute(k, String(v));
    }
  }
  append(el, children);
  return el;
}

export function append(el, children) {
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.appendChild(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

export function clear(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
  return el;
}

/** Replace the children of `el`. */
export function render(el, ...children) {
  clear(el);
  return append(el, children);
}

/** Debounce a function (trailing call). */
export function debounce(fn, ms) {
  let timer = null;
  const d = (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
  d.cancel = () => clearTimeout(timer);
  return d;
}

const scripts = new Map();
/** Load a classic script from web/ once (vendored libraries, e.g. "vendor/fullcalendar-6.1.20/index.global.min.js"). */
export function loadScript(src) {
  if (!scripts.has(src)) {
    scripts.set(src, new Promise((resolve, reject) => {
      const s = document.createElement("script");
      s.src = src;
      s.onload = () => resolve();
      s.onerror = () => { scripts.delete(src); reject(new Error(`can't load ${src}`)); };
      document.head.appendChild(s);
    }));
  }
  return scripts.get(src);
}

/** Focusable descendants, in order. */
export function focusables(root) {
  return [...root.querySelectorAll("a[href], button, input, select, textarea, [tabindex]:not([tabindex='-1'])")]
    .filter((el) => !el.disabled && !el.hidden && el.offsetParent !== null);
}
