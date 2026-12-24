// The zones table's cross-reference helpers (Profile): which zones nothing uses, and which look like duplicates of
// another (same sport, same source, resolved pace, HR or power range the same or within a few units; same seconds from the
// CSS or same effort). Only for showing:
// nothing is merged (docs/ROADMAP.md#ideas is the proposal for that). The ranges come from GET /api/zones (rows'
// `pace` / `hr` / `power`).

/** Both ends within this many s/km (pace), bpm (HR) or watts (power) count as "likely the same zone". */
export const PACE_TOL_S = 5;
export const HR_TOL_BPM = 2;
export const POWER_TOL_W = 3;

/** True when the zone can be deleted: no library object and no day that can still change uses it (frozen past days
 *  don't count, D-W20), the same rule as the delete. */
export function isUnused(wu) {
  return !wu || !((wu.workouts || []).length || (wu.plans || []).length || (wu.sets || []).length
    || (wu.types || []).length || wu.calendar_future);
}

const close = (a, b, tol) => (a == null && b == null) || (a != null && b != null && Math.abs(a - b) <= tol);

function sameRange(x, y, tol) {
  if (!x || !y || x.kind === "None" || x.kind !== y.kind || !!x.is_cap !== !!y.is_cap) return false;
  if (x.low == null && x.high == null) return false;
  return close(x.low, y.low, tol) && close(x.high, y.high, tol);
}

/** Where a definition takes its value from. Only zones with the same source are compared: a zone
 *  following a profile pace moves with the profile, a typed (custom) pace stays as typed, so the two are not the same
 *  zone even when today's values are close. Pace: "profile:<key>" whatever the offset, in s or in % (the zone editor
 *  shows both as one choice, WP16 3a), or "custom"; a centre with no source is its own (null: never compared).
 *  HR: its basis. */
export function paceSource(zone) {
  const c = (zone.pace && zone.pace.centre) || {};
  if (c.pct_of) return `profile:${c.pct_of}`;
  if (c.from_profile) return `profile:${c.from_profile}`;
  if (c.pace) return "custom";
  return null;
}
export const hrSource = (zone) => `hr:${(zone.hr && zone.hr.basis) || "max"}`;

/** {zoneKey: [{key, why: ["pace"|"hr"|"power"|"css"|"effort"]}]} for every zone that has a likely duplicate. A power
 *  definition is always a % of the FTP, so two are of one source. Paces from the CSS are the same with the same seconds;
 *  an effort says little beside a pace, so it is compared only between zones that have nothing else. */
export function findDuplicates(rows) {
  const out = {};
  for (let i = 0; i < rows.length; i++) {
    for (let j = i + 1; j < rows.length; j++) {
      const a = rows[i], b = rows[j];
      if ((a.zone.sport || "") !== (b.zone.sport || "")) continue;
      const why = [];
      if (a.zone.pace && b.zone.pace && paceSource(a.zone) && paceSource(a.zone) === paceSource(b.zone) && sameRange(a.pace, b.pace, PACE_TOL_S)) why.push("pace");
      if (a.zone.hr && b.zone.hr && hrSource(a.zone) === hrSource(b.zone) && sameRange(a.hr, b.hr, HR_TOL_BPM)) why.push("hr");
      if (a.zone.power && b.zone.power && sameRange(a.power, b.power, POWER_TOL_W)) why.push("power");
      if (a.zone.css && b.zone.css && (a.zone.css.offset_s || 0) === (b.zone.css.offset_s || 0)) why.push("css");
      if (a.zone.effort && a.zone.effort === b.zone.effort && !a.zone.css && !b.zone.css) why.push("effort");
      if (!why.length) continue;
      (out[a.zone.key] = out[a.zone.key] || []).push({ key: b.zone.key, why });
      (out[b.zone.key] = out[b.zone.key] || []).push({ key: a.zone.key, why });
    }
  }
  return out;
}

/** The rows to show for a filter: "all" (display order), "unused_first", "unused", "dupes" (each group of look-alikes
 *  kept together, in display order of its first zone). */
export function filterRows(rows, mode, dupes) {
  if (mode === "unused") return rows.filter((r) => isUnused(r.where_used));
  if (mode === "unused_first") return [...rows.filter((r) => isUnused(r.where_used)), ...rows.filter((r) => !isUnused(r.where_used))];
  if (mode === "dupes") {
    const pos = new Map(rows.map((r, i) => [r.zone.key, i]));
    const seen = new Set();
    const out = [];
    for (const r of rows) {
      if (!dupes[r.zone.key] || seen.has(r.zone.key)) continue;
      // the connected group of look-alikes, in display order
      const group = new Set([r.zone.key]);
      const todo = [r.zone.key];
      while (todo.length) for (const d of dupes[todo.pop()] || []) if (!group.has(d.key)) { group.add(d.key); todo.push(d.key); }
      [...group].sort((x, y) => pos.get(x) - pos.get(y)).forEach((k) => { seen.add(k); out.push(rows[pos.get(k)]); });
    }
    return out;
  }
  return rows;
}
