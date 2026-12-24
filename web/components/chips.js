// Colour chips by workout type (type colours are user data, `types[].color`). Frozen after WP5.
//
// A chip gets its colour through CSS variables: --chip-bg (the type colour) and --chip-fg (black or white text,
// whichever reads better on it). In the dark theme styles.css mixes --chip-bg with the surface colour and uses
// light text, so the same data colour works in both themes without re-rendering.

import { h } from "./dom.js";

function rgb(hex) {
  const m = /^#?([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(String(hex || "").trim());
  if (!m) return [204, 204, 204];
  let s = m[1];
  if (s.length === 3) s = s.split("").map((c) => c + c).join("");
  return [0, 2, 4].map((i) => parseInt(s.slice(i, i + 2), 16));
}

/** Relative luminance (WCAG). */
export function luminance(hex) {
  const [r, g, b] = rgb(hex).map((v) => {
    const c = v / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

const DARK_TEXT_L = luminance("#1c2430");

/** Text colour for a background in the light theme, always at least 4.5:1 (WCAG AA) on it. */
export function textOn(hex) {
  // WCAG contrast of each candidate on this colour: the soft dark text when it reaches 4.5:1, else white, else black
  // (the mid tones neither soft dark nor white can reach it on)
  const L = luminance(hex);
  if ((L + 0.05) / (DARK_TEXT_L + 0.05) >= 4.5) return "#1c2430";
  if (1.05 / (L + 0.05) >= 4.5) return "#ffffff";
  return "#000000";
}

/** The style variables of a chip for a colour: {"--chip-bg": ..., "--chip-fg": ...}. */
export function chipVars(color) {
  const c = /^#?([0-9a-f]{3}|[0-9a-f]{6})$/i.test(String(color || "").trim()) ? color : "#CCCCCC";
  return { "--chip-bg": c, "--chip-fg": textOn(c) };
}

/** Put a chip colour on an existing element (e.g. a FullCalendar event). */
export function applyChipColor(el, color) {
  for (const [k, v] of Object.entries(chipVars(color))) el.style.setProperty(k, v);
  el.classList.add("chip-colored");
}

/** A small colour square (library lists, legends): the type's own colour in both themes. */
export function swatch(color, title) {
  return h("span", { class: "swatch", style: { background: chipVars(color)["--chip-bg"] }, title, "aria-hidden": title ? null : "true" });
}

/**
 * A type chip: typeChip({color, text, km, frozen, dirty, issue, title, href, onClick}).
 * `km` is shown bold after the text (already formatted). frozen = dimmed + lock, dirty = "not on Garmin yet" dot,
 * issue = outlined in the danger colour.
 */
export function typeChip(o) {
  const tag = o.href ? "a" : (o.onClick ? "button" : "span");
  return h(tag, {
    class: ["chip", "chip-colored", o.frozen && "frozen", o.dirty && "dirty", o.issue && "issue"],
    style: chipVars(o.color), href: o.href, title: o.title, type: tag === "button" ? "button" : null, onclick: o.onClick,
  }, o.text, o.km ? [" ", h("span", { class: "km" }, o.km)] : null);
}

/** A legend: [{color, label}] -> swatches with labels. */
export function legend(items) {
  return h("div", { class: "legend" }, items.map((i) => h("span", null, swatch(i.color), i.label)));
}
