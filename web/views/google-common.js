// QoL-21 G4 (docs/garmin-and-google.md#google-calendar, docs/sync.md#life-of-the-calendar): what the Settings panel
// (google-panel.js) and the Sync tab (google-sync.js) share: the links of the guided setup (clicks only, never a
// request: the app itself never contacts Google from the browser), opening Google's consent page, the plain words of
// the API's errors (`detail.google`) and the notices of these states (the calendar is gone, another Google account, the
// login ended).

import { h } from "../components/dom.js";
import { t } from "../i18n.js";
import * as api from "../api.js";
import { confirmDialog } from "../components/dialog.js";

export const WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];

/** The default name of the calendar (the server's own default is the same). */
export const DEFAULT_CALENDAR_NAME = "ALEX – runs";

/** The Google pages the guide points at (links to click: nothing is fetched from them). */
export const LINKS = {
  project: "https://console.cloud.google.com/projectcreate",
  api: "https://console.cloud.google.com/apis/library/calendar-json.googleapis.com",
  consent: "https://console.cloud.google.com/auth/overview",
  clients: "https://console.cloud.google.com/auth/clients",
  calendar: "https://calendar.google.com/calendar/r/settings",
};

/** An external link that opens in its own tab (the app stays where it is). */
export const extLink = (href, text, attrs = {}) => h("a", { href, target: "_blank", rel: "noopener noreferrer", ...attrs }, text);

/** `detail.google` of an API error: busy, stale, not_set_up, not_connected, reconnect, no_store, no_calendar,
 * calendar_gone, account_mismatch, athlete, offline, rate_limited, http, bad_client, folder_refused, name, export. */
export const kindOf = (e) => (e && e.detail && e.detail.google) || "";

const PLAIN = ["busy", "stale", "not_set_up", "not_connected", "reconnect", "no_store", "no_calendar", "athlete", "offline",
  "rate_limited", "bad_client", "folder_refused"];

/** The error in the UI language (the API's own text is English): the known kinds have their own words, the rest says
 * what Google answered. */
export function errorText(e) {
  const kind = kindOf(e);
  const d = (e && e.detail) || {};
  if (e && e.status === 423) return t("google.err.read_only");
  if (kind === "calendar_gone") return t("google.err.calendar_gone", { name: d.name || "" });
  if (kind === "account_mismatch") return t("google.err.account_mismatch", { calendar: d.calendar_account || "", connected: d.connected_account || "" });
  if (kind === "http") return t("google.err.http", { status: d.status || "", reason: d.reason || (e && e.error) || "" });
  if (kind === "export") return t("google.err.export", { detail: (e && e.error) || "" });
  if (PLAIN.includes(kind)) return t(`google.err.${kind}`);
  return (e && e.error) || t("errors.unknown");
}

/**
 * The notice an API error leads to: {kind: "warn" | "danger", text, actions: [{role, label, onClick, href}]}.
 * `acts` (all optional) are what the calling screen can do: connect(hintAccount), createAgain(name),
 * useNew(connectedAccount), replaceClient(). A screen without Connect (or Replace the client file) points to Settings.
 */
export function noticeFor(e, acts = {}) {
  const kind = kindOf(e);
  const d = (e && e.detail) || {};
  const text = errorText(e);
  const toSettings = { role: "to-settings", label: t("google.open_settings"), href: "#/settings" };
  const connect = (account) => (acts.connect ? { role: "connect", label: t("google.connect_again"), onClick: () => acts.connect(account) } : toSettings);
  if (kind === "calendar_gone") {
    // R1 (review Dec 3, 2026): a calendar is seen only through the Google Cloud project that made it, so "gone" is often a
    // second PC (or a replaced client file) with another project: the first choice is the first PC's client file.
    const actions = [acts.replaceClient
      ? { role: "replace-client", label: t("google.client.replace"), onClick: () => acts.replaceClient() }
      : toSettings];
    if (acts.createAgain) actions.push({ role: "create-again", label: t("google.create_again"), onClick: () => acts.createAgain(d.name) });
    return { kind: "warn", text: `${text} ${t("google.gone.other_client")}`, actions };
  }
  if (kind === "account_mismatch") {
    const actions = [];
    actions.push(acts.connect
      ? { role: "connect-that", label: t("google.connect_that", { account: d.calendar_account || "" }), onClick: () => acts.connect(d.calendar_account) }
      : toSettings);
    if (acts.useNew) actions.push({ role: "use-new", label: t("google.use_new", { account: d.connected_account || "" }), onClick: () => acts.useNew(d.connected_account) });
    return { kind: "warn", text, actions };
  }
  if (kind === "reconnect" || kind === "not_connected") return { kind: "warn", text, actions: [connect()] };
  if (kind === "not_set_up" || kind === "no_store" || kind === "no_calendar") return { kind: "warn", text, actions: [toSettings] };
  if (kind === "busy" || kind === "stale" || kind === "offline" || kind === "rate_limited") return { kind: "warn", text, actions: [] };
  return { kind: "danger", text, actions: [] };
}

/** Draw a notice: the text and its action buttons / links. */
export function noticeView(n, extra = {}) {
  if (!n) return null;
  return h("div", { class: ["callout", n.kind, "google-notice"], dataset: { role: "notice", kind: n.kind, ...extra } },
    h("p", null, n.text),
    n.actions && n.actions.length ? h("p", { class: "row google-notice-actions" }, n.actions.map((a) => (a.href
      ? h("a", { class: "btn small", href: a.href, dataset: { role: a.role } }, a.label)
      : h("button", { type: "button", class: "btn small", dataset: { role: a.role }, onclick: a.onClick }, a.label)))) : null);
}

/** Open Google's consent page in a new tab (the callback page there says "You can close this tab"). The panel keeps
 * a link for a browser that blocked the new tab. */
export function openConsent(url) {
  try { window.open(url, "_blank", "noopener"); } catch (err) { /* the link in the panel does the same */ }
}

/** *Create it again* asks first: the new calendar is empty and must be shared again (R1). Resolves to true to go on. */
export const confirmCreateAgain = (name) => confirmDialog({ titleKey: "google.create_again_title",
  message: t("google.create_again_confirm", { name: name || DEFAULT_CALENDAR_NAME }), confirmKey: "google.create_again_ok" });

/** POST /api/google/calendar {new: true}: a new calendar in the connected account (*Create it again* / *Use a new
 * calendar*). Resolves to the answer; the caller shows errors. */
export const createNewCalendar = (name) => api.post("/api/google/calendar", { name: name || DEFAULT_CALENDAR_NAME, new: true });
