// Issue display (QoL-5): lists with "Go to", severity badges, and where an issue lives in the app. Frozen after WP5.
// Issue shape (docs/architecture.md#the-api): {severity: "error" | "warning", where: {kind, id, field}, message}. v1
// shows the English `message` written by Python (language-and-units.md#api-messages).

import { h } from "./dom.js";
import { t, enumLabel } from "../i18n.js";
import { issueField } from "../api.js";

/** The view an issue belongs to, as a hash route with the field to focus: "#/profile?field=hr.rest". */
export function issueRoute(issue) {
  const w = (issue && issue.where) || {};
  const id = w.id ? encodeURIComponent(w.id) : "";
  const field = issueField(issue);
  const q = (params) => {
    const all = { ...params, field: field || undefined };
    const s = Object.entries(all).filter(([, v]) => v).map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join("&");
    return s ? `?${s}` : "";
  };
  switch (w.kind) {
    case "calendar": return `#/calendar${q({ entry: w.id })}`;
    case "instance": return `#/calendar${q({ instance: w.id })}`;
    case "week": return `#/calendar${q({ week: w.id })}`;
    case "workout": return `#/workouts/${id}${q({})}`;
    case "type": return `#/workouts${q({ type: w.id })}`;
    case "set": return `#/sets/${id}${q({})}`;
    case "plan": return `#/plans/${id}${q({})}`;
    case "zone": return `#/profile${q({ zone: w.id })}`;
    case "profile": return `#/profile${q({})}`;
    case "settings": return /^new_workout\./.test(w.field || "") ? "#/workouts/template" : `#/settings${q({})}`;      // QoL-20
    case "strength": return `#/settings${q({ strength: w.id })}`;
    default: return null;
  }
}

export function severityBadge(severity) {
  const warn = severity === "warning";
  return h("span", { class: ["badge", warn ? "warn" : "danger"], title: enumLabel("severity", severity) }, warn ? "!" : "×");
}

/**
 * issueList(issues, {compact (no "Go to" links), onJump(issue) (called before navigating)}) -> <ul>.
 * Errors first, then warnings; each row: badge, message, "Go to" link when the issue has a place in the app.
 */
export function issueList(issues, o = {}) {
  const sorted = [...(issues || [])].sort((a, b) => (a.severity === b.severity ? 0 : a.severity === "error" ? -1 : 1));
  if (!sorted.length) return h("p", { class: "muted small" }, t("issues.none"));
  return h("ul", { class: "list issue-list small" }, sorted.map((i) => {
    const route = o.compact ? null : issueRoute(i);
    return h("li", { class: i.severity === "warning" ? "warning" : "error" },
      severityBadge(i.severity),
      h("span", { class: "msg" }, i.message),
      route ? h("a", { href: route, class: "btn small", onclick: () => o.onJump && o.onJump(i) }, t("issues.jump_to")) : null);
  }));
}
