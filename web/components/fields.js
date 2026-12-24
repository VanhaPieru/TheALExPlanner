// Labelled fields and field-level issues (QoL-5, docs/architecture.md#the-api issue shape). Frozen after WP5.
//
// field({labelKey, control, path, helpKey}) wraps a control (inputs.js) with its label, help text and an issue slot,
// and marks it with data-field="<path>". showIssues(form, issues) then puts every issue next to the field its
// `where.field` names: "hr.rest" -> data-field="hr.rest"; "blocks.b3.params.reps" -> data-field="blocks.b3.params.reps",
// else the closest parent path that has a field ("blocks.b3.params", "blocks.b3"). Request errors (422,
// where.kind "request", "body.hr.max") are mapped without their "body." prefix. Issues with no field are returned
// so the caller can show them above the form (issueSummary).

import { h, uid, focusables } from "./dom.js";
import { typedText, putTyped } from "./inputs.js";
import { t } from "../i18n.js";
import { issueField } from "../api.js";

/**
 * field({label or labelKey, control (from inputs.js) or input element, path, help or helpKey, wide})
 * -> <div class="field" data-field=path>: label, control, help, issue slot (aria-describedby wired).
 */
export function field(o) {
  const ctl = o.control || null;
  const input = ctl ? ctl.input : o.input;
  const el = ctl ? ctl.el : o.input;
  if (input && !input.id) input.id = uid("f");
  const helpId = uid("help");
  const issuesId = uid("issues");
  const help = (o.help || o.helpKey) ? h("p", { class: "small muted field-help", id: helpId }, o.helpKey ? t(o.helpKey) : o.help) : null;
  const slot = h("div", { class: "field-issues", id: issuesId });
  if (input) {
    const described = [help ? helpId : null, issuesId].filter(Boolean).join(" ");
    input.setAttribute("aria-describedby", described);
  }
  const isCheck = el && el.classList && el.classList.contains("check");
  const label = isCheck ? null : h("label", { for: input && input.id }, o.labelKey ? t(o.labelKey) : (o.label ?? ""));
  return h("div", { class: ["field", o.wide && "wide"], dataset: o.path ? { field: o.path } : undefined }, label, el, help, slot);
}

/** A grid of fields: formGrid(3, field(...), field(...)). */
export function formGrid(cols, ...fields) {
  return h("div", { class: `grid${cols}` }, ...fields);
}

/** Remove the issues shown by showIssues (the controls' own syntax messages stay). */
export function clearIssues(root) {
  root.querySelectorAll(".issue-server").forEach((el) => el.remove());
  root.querySelectorAll("[data-field] [aria-invalid]:not([data-refused])").forEach((el) => el.removeAttribute("aria-invalid"));
  root.querySelectorAll(".issue-summary").forEach((el) => el.remove());
}

/** Whether a box on screen under root holds a text its field refuses (it never reached the draft): a save stops there,
 *  with the box in use and its message shown. */
export function stopAtRefused(root) {
  const input = [...root.querySelectorAll("[data-refused]")].find((i) => i.offsetParent);
  if (!input) return false;
  input.dispatchEvent(new Event("blur"));                  // (its message may have given its place to another box's)
  input.scrollIntoView({ block: "nearest" });
  input.focus();
  return true;
}

const IN_USE = "input:not([type=checkbox]):not([type=radio]):not([type=button]):not([type=color]), textarea";
/**
 * redrawer(host, draw, hold) -> again(): draw `host` once more after the data was read again, without taking anything
 * from under the person who is using it. While one of its boxes has the focus (or a save is on its way: hold()), the
 * drawing waits until the box is left, and until a click that was started is over. The focus of any other control goes
 * back to the same one, and a text its box refused is put back.
 */
export function redrawer(host, draw, hold = () => false) {
  let waiting = false;
  let pressed = false;
  const inUse = () => { const a = document.activeElement; return !!a && host.contains(a) && a.matches(IN_USE); };
  const again = () => {
    waiting = pressed || hold() || inUse();
    if (waiting) return;
    const at = document.activeElement;
    const own = at && at !== host && host.contains(at) ? at.closest("[data-field]") : null;
    const nth = own ? focusables(own).indexOf(at) : -1;
    const boxes = (f) => [...f.querySelectorAll(IN_USE)];
    const refused = [...host.querySelectorAll("[data-field] [data-refused]")].map((input) => {
      const f = input.closest("[data-field]");
      return { path: f.dataset.field, at: boxes(f).indexOf(input), text: typedText(input) };
    });
    draw();
    const find = (path) => host.querySelector(`[data-field="${CSS.escape(path)}"]`);
    for (const { path, at: i, text } of refused) {
      const input = find(path) && boxes(find(path))[i];
      if (input) { putTyped(input, text); input.dispatchEvent(new Event("change")); }
    }
    const back = own && find(own.dataset.field) && focusables(find(own.dataset.field))[nth];
    if (back) back.focus({ preventScroll: true });
  };
  const later = () => setTimeout(() => { if (waiting && host.isConnected) again(); }, 0);
  host.addEventListener("focusout", later);
  host.addEventListener("pointerdown", () => {
    pressed = true;
    const up = () => { pressed = false; document.removeEventListener("pointerup", up, true); document.removeEventListener("pointercancel", up, true); later(); };
    document.addEventListener("pointerup", up, true);
    document.addEventListener("pointercancel", up, true);
  }, true);
  return again;
}

/** The data-field element an issue belongs to under root (exact path, else its closest parent path). */
export function fieldFor(root, path) {
  if (!path) return null;
  const parts = path.split(".");
  while (parts.length) {
    const p = parts.join(".");
    const el = root.querySelector(`[data-field="${CSS.escape(p)}"]`);
    if (el) return el;
    parts.pop();
  }
  return null;
}

/**
 * Show `issues` next to their fields under `root`. Options: strip (a path prefix to drop, e.g. "settings."),
 * summary (true: also show the unmatched ones in a box at the top of root). Returns the unmatched issues.
 */
export function showIssues(root, issues, o = {}) {
  clearIssues(root);
  const unmatched = [];
  for (const issue of issues || []) {
    let path = issueField(issue);
    if (o.strip && path.startsWith(o.strip)) path = path.slice(o.strip.length);
    const f = fieldFor(root, path);
    if (!f) { unmatched.push(issue); continue; }
    // (a field of a sport's own inside a block has its own slot, for what it can't read: data-issues)
    const slot = [...f.querySelectorAll(".field-issues")].find((x) => !x.closest("[data-issues]")) || f.appendChild(h("div", { class: "field-issues" }));
    const error = issue.severity !== "warning";
    slot.appendChild(h("p", { class: [error ? "field-issue" : "field-warn", "issue-server"], role: error ? "alert" : null }, issue.message));
    if (error) f.querySelectorAll("input, select, textarea").forEach((i) => i.setAttribute("aria-invalid", "true"));
  }
  if (o.summary && unmatched.length) root.prepend(issueSummary(unmatched));
  return unmatched;
}

/** A box listing issues that belong to no field (or to the whole object). */
export function issueSummary(issues) {
  return h("div", { class: "callout danger issue-summary", role: "alert" },
    h("ul", { class: "plain" }, issues.map((i) => h("li", { class: i.severity === "warning" ? "field-warn" : "field-issue" }, i.message))));
}

/** Focus and highlight the field for `path` (used by the issues panel's "Go to"). */
export function focusField(root, path) {
  const f = fieldFor(root, path);
  if (!f) return false;
  f.classList.add("flash");
  setTimeout(() => f.classList.remove("flash"), 1600);
  f.scrollIntoView({ block: "center", behavior: "smooth" });
  const input = [...f.querySelectorAll("input, select, textarea, button")].find((i) => !i.disabled);
  if (input) input.focus({ preventScroll: true });
  else {
    f.tabIndex = -1;            // nothing editable (a read-only screen): focus the field itself
    f.focus({ preventScroll: true });
  }
  return true;
}
