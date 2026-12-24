// New versions (docs/user-guide.md#new-versions, alex/updates.py): the banner "Version X is available", and the part of
// Settings with the switch and "Check now". The app only tells: the button opens the release's page on GitHub.

import { h, render, once } from "../components/dom.js";
import { t, fmtDateTime } from "../i18n.js";
import * as api from "../api.js";
import { banner } from "../components/banner.js";
import { checkbox } from "../components/inputs.js";
import { field } from "../components/fields.js";

let known = null;                    // the server's last answer (GET /api/updates)
let redraw = () => {};               // the page's banners
let drawSection = () => {};          // the part of Settings, when it was shown
const HIDDEN = "alex.update_hidden";     // the version whose banner was closed, in this browser

const hidden = () => { try { return localStorage.getItem(HIDDEN); } catch (e) { return null; } };
const take = (answer) => { known = answer; redraw(); drawSection(answer); };
const open = () => window.open(known.url, "_blank", "noopener");

/** Once the page is there: a look when one is due. It never holds the page up, and a failure says nothing. */
export async function startUpdateCheck(draw) {
  redraw = draw;
  try { take(await api.post("/api/updates/check", { if_due: true }, { ifMatch: false })); } catch (e) { e.handled = true; }
}

/** The banner, or null: nothing newer, switched off, or closed for this version (the next version shows again). */
export function updateBanner() {
  if (!known || !known.enabled || !known.newer || hidden() === known.latest) return null;
  return banner({
    id: "update", kind: "info", message: t("updates.available", known),
    actions: [{ labelKey: "updates.open", onClick: open }],
    onDismiss: () => { try { localStorage.setItem(HIDDEN, known.latest); } catch (e) { known = null; } redraw(); },
  });
}

/** Settings: the switch, what the last look found, and "Check now" (it works with the switch off too). */
export function updatesSection() {
  const status = h("p", { class: "small muted", role: "status", dataset: { role: "update-status" } });
  const said = (s) => (s.failed ? t("settings.updates.failed") : s.newer ? t("updates.available", s)
    : s.checked_at ? t("settings.updates.none", { time: fmtDateTime(s.checked_at) }) : t("settings.updates.never"));
  const link = h("button", { type: "button", class: "btn small", hidden: true, dataset: { action: "open-update" }, onclick: open }, t("updates.open"));
  drawSection = (s) => {
    render(status, s.newer && !s.failed ? said(s) : `${t("settings.updates.have", s)} ${said(s)}`);
    link.hidden = !s.newer;
    auto.set(s.enabled);
  };
  const auto = checkbox({ labelKey: "settings.updates.auto", onChange: async (v) => {
    try { take(await api.put("/api/updates", { enabled: v }, { ifMatch: false })); } catch (e) { auto.set(!v); }      // (the shell says why)
  } });
  const now = h("button", { type: "button", class: "btn small", dataset: { action: "check-updates" },
    onclick: once(async () => { take(await api.post("/api/updates/check", {}, { ifMatch: false })); }) }, t("settings.updates.now"));
  api.get("/api/updates").then(take, (e) => { e.handled = true; });
  return h("div", { dataset: { role: "updates" } },
    h("h3", null, t("settings.updates.title")),
    field({ path: "update_check", control: auto, helpKey: "settings.updates.help" }),
    status, h("div", { class: "row" }, now, link));
}
