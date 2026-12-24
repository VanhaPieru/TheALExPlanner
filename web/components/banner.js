// Page banners under the app bar (read-only lock, changed on disk, OneDrive conflict copies). Frozen after WP5.

import { h } from "./dom.js";
import { t } from "../i18n.js";

/**
 * banner({kind: "info" | "warn" | "danger", message, actions: [{label or labelKey, onClick, primary}],
 * onDismiss}) -> element (role="status", or "alert" for danger).
 */
export function banner(o) {
  return h("div", { class: ["banner", o.kind || "info"], role: o.kind === "danger" ? "alert" : "status", dataset: { banner: o.id || "" } },
    h("span", { class: "msg" }, o.message),
    (o.actions || []).map((a) => h("button", { type: "button", class: ["btn", "small", a.primary && "primary"], onclick: a.onClick },
      a.labelKey ? t(a.labelKey) : a.label)),
    o.onDismiss ? h("button", { type: "button", class: "close", "aria-label": t("common.close"), onclick: o.onDismiss }, "×") : null);
}
