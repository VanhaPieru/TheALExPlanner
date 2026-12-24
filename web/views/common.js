// Small helpers shared by the views (not part of the frozen components: views may change them).

import { h } from "../components/dom.js";
import { t } from "../i18n.js";
import { ApiError } from "../api.js";
import { state, sportInfo, multiSport } from "../state.js";
import { showIssues } from "../components/fields.js";
import { toast } from "../components/dialog.js";

/** Mark a control or a text that differs because several sports are in use (data-multisport): with one sport nothing on
 *  any screen carries the mark (docs/sports/README.md#rules-for-every-sport). */
export function markMultiSport(el) {
  if (multiSport()) el.dataset.multisport = ""; else delete el.dataset.multisport;
}

/** The errors the app shell always shows itself, whoever sent the request (app.js onApiError). */
const SHELL_KINDS = ["stale", "changed_on_disk", "locked", "network", "setup"];
/** A refused save (sent with `expectIssues`): its problems at their fields under `form`, any other reason as a message, so
 *  a save never fails without a word. What isn't an answer of the server is thrown again. */
export function showRefusal(e, form) {
  if (!(e instanceof ApiError)) throw e;
  if (SHELL_KINDS.includes(e.kind)) return;
  e.handled = true;
  if (e.kind === "invalid" && e.issues.length) { showIssues(form, e.issues, { summary: true }); return; }
  toast([...new Set([e.error, ...e.issues.map((i) => i.message)])].filter(Boolean).join(" · ") || t("errors.unknown"), { kind: "error" });
}

/** The focus after a line was removed: the line that took its place (`next`), else the box new ones are typed in (the
 *  one of the repeat `inside` it was in). */
export function focusAfterRemoval(root, next, inside) {
  const row = next && root.querySelector(`[data-block="${CSS.escape(next.id)}"]`);
  const to = (row && row.querySelector(next.kind === "repeat" ? ".handle" : ".row-toggle"))
    || root.querySelector(`[data-add-box="${CSS.escape(inside ? inside.id : "")}"]`);
  if (to) to.focus();
}

/** "2 workouts · 1 plan · 23 future days (4 on Garmin) · 9 past days (frozen)" from a WhereUsed. */
export function whereUsedText(wu) {
  if (!wu) return "";
  const parts = [];
  if (wu.sets && wu.sets.length) parts.push(t("where_used.sets", { count: wu.sets.length }));
  if (wu.workouts && wu.workouts.length) parts.push(t("where_used.workouts", { count: wu.workouts.length }));
  if (wu.plans && wu.plans.length) parts.push(t("where_used.plans", { count: wu.plans.length }));
  if (wu.templates && wu.templates.length) parts.push(t("where_used.template"));       // QoL-20 (D-W289)
  if (wu.calendar_future) parts.push(t("where_used.future_days", { count: wu.calendar_future }));
  if (wu.calendar_on_garmin) parts.push(t("where_used.on_garmin", { count: wu.calendar_on_garmin }));
  if (wu.calendar_past) parts.push(t("where_used.past_days", { count: wu.calendar_past }));
  return parts.length ? parts.join(" · ") : t("where_used.unused");
}

/** whereUsedText plus, when library objects use the item, a closed <details> listing them by name, each linked to its
 *  editor (sets, workouts, plans; types are named only). A zone's workouts say how they use it (wu.workout_via). */
export function whereUsedDetails(wu) {
  const text = whereUsedText(wu);
  if (!wu) return text;
  const ws = state.ws || {};
  const nameOf = (coll, key, id) => { const x = (ws[coll] || []).find((o) => o[key] === id); return (x && x.name) || id; };
  const via = wu.workout_via || {};
  const link = (route, coll, id, extra) => h("li", { dataset: { ref: id } },
    h("a", { href: `#/${route}/${encodeURIComponent(id)}` }, nameOf(coll, "id", id)),
    extra ? h("span", { class: "muted" }, ` · ${extra}`) : null);
  const groups = [
    ["sets", (wu.sets || []).map((id) => link("sets", "sets", id))],
    ["workouts", (wu.workouts || []).map((id) => link("workouts", "workouts", id,
      (via[id] || []).map((k) => t(`where_used.via.${k}`)).join(", ")))],
    ["plans", (wu.plans || []).map((id) => link("plans", "plans", id))],
    ["types", (wu.types || []).map((k) => h("li", { dataset: { ref: k } }, nameOf("types", "key", k)))],
    ["templates", (wu.templates || []).map((k) => h("li", { dataset: { ref: k } }, h("a", { href: "#/workouts/template" }, t("where_used.template_link"))))],
  ].filter(([, items]) => items.length);
  if (!groups.length) return text;
  return h("details", { class: "where-used", dataset: { role: "where-used" } },
    h("summary", null, text),
    groups.map(([kind, items]) => h("div", { dataset: { kind } },
      h("div", { class: "muted" }, t(`where_used.group.${kind}`)), h("ul", null, items))));
}

/** The note on screens that only show data until their work package builds the editor. */
export function readOnlyNote() {
  return h("p", { class: "callout small read-only-note" }, t("common.read_only_view"));
}

/** The default "Add after" block id: the last block before the cool-down steps that end the workout, so a new block
 *  lands before the cool-down (the last block when there is none; null = at the start). The closing step type is the sport's. */
export function defaultAfter(blocks, sport) {
  const closing = sportInfo(sport).closing_step_type;
  let i = blocks.length - 1;
  while (i >= 0 && blocks[i].kind === "step" && closing && blocks[i].type === closing) i--;
  return i >= 0 ? blocks[i].id : null;
}
