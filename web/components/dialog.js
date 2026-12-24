// Dialogs and toasts. Frozen after WP5. Dialogs use the native <dialog> (focus trapped, Esc closes).

import { h, focusables } from "./dom.js";
import { t } from "../i18n.js";

/**
 * openDialog({title or titleKey, body (Node | string | array), actions: [{label or labelKey, value, kind: "primary"
 * | "danger", disabled}], wide, dismissable = true, onOpen(dialog)}) -> Promise resolving to the clicked action's
 * value, or null when dismissed (Esc, the close button). The first "primary" action gets the focus, else the first
 * focusable element. The returned promise has `.dialog` (the element) and `.close(value)`.
 */
export function openDialog(o) {
  let resolve;
  const done = new Promise((r) => { resolve = r; });
  const titleId = `dlg-${Math.random().toString(36).slice(2, 8)}`;
  const close = (value) => {
    if (!dlg.open) return;
    dlg.close();
    placeToasts();
    dlg.remove();
    resolve(value);
  };
  const actions = (o.actions || [{ labelKey: "common.ok", value: true, kind: "primary" }]).map((a) =>
    h("button", {
      type: "button", class: ["btn", a.kind], disabled: !!a.disabled, dataset: { action: String(a.value) },
      onclick: () => close(a.value),
    }, a.labelKey ? t(a.labelKey) : a.label));
  const dlg = h("dialog", { class: ["dialog", o.wide && "wide"], "aria-labelledby": titleId },
    h("header", null,
      h("h2", { id: titleId }, o.titleKey ? t(o.titleKey) : o.title),
      o.dismissable === false ? null : h("button", { type: "button", class: "close", "aria-label": t("common.close"), onclick: () => close(null) }, "×")),
    h("div", { class: "body" }, typeof o.body === "string" ? h("p", null, o.body) : o.body),
    h("footer", null, actions));
  dlg.addEventListener("cancel", (ev) => {
    ev.preventDefault();
    if (o.dismissable !== false) close(null);
  });
  document.body.appendChild(dlg);
  dlg.showModal();
  placeToasts();
  const primary = dlg.querySelector("footer .btn.primary") || focusables(dlg.querySelector(".body"))[0];
  if (primary) primary.focus();
  if (o.onOpen) o.onOpen(dlg);
  done.dialog = dlg;
  done.close = close;
  return done;
}

/** confirmDialog({title/titleKey, message/messageKey, confirmKey (default common.ok), danger}) -> Promise<boolean>. */
export async function confirmDialog(o) {
  const v = await openDialog({
    title: o.title, titleKey: o.titleKey || "common.confirm",
    body: o.messageKey ? t(o.messageKey, o.params) : o.message,
    actions: [
      { labelKey: "common.cancel", value: false },
      { labelKey: o.confirmKey || "common.ok", label: o.confirmLabel, value: true, kind: o.danger ? "danger primary" : "primary" },
    ],
  });
  return v === true;
}

// ----------------------------------------------------------------------------- a dialog with something unsaved
const guards = new Map();                 // open dialog -> {unsaved, leave}

/**
 * Esc, ×, the browser's Back (app.js, leaveDialogs) and closing the tab ask before what is unsaved in a dialog is
 * dropped: `risk()` says whether something is, `close()` closes it. Its Cancel button discards without asking.
 */
export function guardClose(dlg, risk, close) {
  let asked = null;                       // one question, however often it is asked for
  /** Whether something is unsaved, what is typed in the box in use included. */
  const unsaved = () => {
    const at = document.activeElement;
    if (at && dlg.contains(at) && at.matches("input, textarea, select")) { at.blur(); if (at.isConnected) at.focus(); }
    return risk();
  };
  /** Closes it when nothing is lost or the answer is yes; resolves to whether it is closed. */
  const leave = () => {
    if (!unsaved()) { close(); return Promise.resolve(true); }
    if (!asked) {
      const at = document.activeElement;
      asked = confirmDialog({ messageKey: "multisport.discard", confirmKey: "multisport.discard_ok", danger: true }).then((ok) => {
        asked = null;
        if (ok) close(); else if (at && at.isConnected) at.focus();
        return ok;
      });
    }
    return asked;
  };
  const stop = (ev) => {
    if (!unsaved()) return;
    ev.preventDefault();
    ev.stopImmediatePropagation();
    leave();
  };
  guards.set(dlg, { unsaved, leave });
  dlg.addEventListener("close", () => guards.delete(dlg));
  dlg.addEventListener("cancel", stop, true);              // (before the dialog's own listener)
  dlg.querySelector("header").addEventListener("click", (ev) => { if (ev.target.closest(".close")) stop(ev); }, true);
}
/** Whether a guarded dialog holds something unsaved. */
export const unsavedIn = (dlg) => guards.has(dlg) && guards.get(dlg).unsaved();
/** Before the page changes under them: each dialog with something unsaved asks. False: stay. */
export async function leaveDialogs() {
  for (const g of [...guards.values()].reverse()) if (g.unsaved() && !(await g.leave())) return false;
  return true;
}
window.addEventListener("beforeunload", (ev) => {
  if ([...guards.values()].some((g) => g.unsaved())) { ev.preventDefault(); ev.returnValue = ""; }
});

// ----------------------------------------------------------------------------- toasts
/** The messages sit in the dialog on top, when one is open: the page behind it can't be seen well or clicked. */
function placeToasts() {
  const box = document.getElementById("toasts") || h("div", { id: "toasts", class: "toasts", "aria-live": "polite" });
  const place = [...document.querySelectorAll("dialog[open]")].pop() || document.body;
  if (box.parentElement !== place) place.appendChild(box);
  return box;
}

/**
 * toast(message, {kind: "info" | "ok" | "warn" | "error", action: {label or labelKey, onClick}, timeout ms (0 = stay)})
 * Shown in the #toasts live region (bottom right). Returns a function that removes it.
 */
export function toast(message, o = {}) {
  const box = placeToasts();
  const remove = () => { el.classList.add("leaving"); setTimeout(() => el.remove(), 200); };
  const el = h("div", { class: ["toast", o.kind || "info"], role: o.kind === "error" ? "alert" : "status" },
    h("span", { class: "msg" }, message),
    o.action ? h("button", { type: "button", class: "btn small", onclick: () => { remove(); o.action.onClick(); } },
      o.action.labelKey ? t(o.action.labelKey) : o.action.label) : null,
    h("button", { type: "button", class: "close", "aria-label": t("common.close"), onclick: remove }, "×"));
  box.appendChild(el);
  const timeout = o.timeout ?? (o.kind === "error" ? 9000 : 5000);
  if (timeout) setTimeout(remove, timeout);
  return remove;
}
