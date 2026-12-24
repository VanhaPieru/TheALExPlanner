// What a multisport session made of these sports is called, and the order its legs are usually done in (WP17 M8,
// docs/user-guide.md#multisport-and-race-day). Here because only web/sports/ names sports; which sports can be a
// leg is the server's (`can_be_leg`).

/** The usual order of the legs: what two sessions joined start in, and what "+ Then…" offers next. */
export const USUAL_ORDER = ["swim", "bike", "run"];

const rank = (sport) => { const i = USUAL_ORDER.indexOf(sport); return i < 0 ? USUAL_ORDER.length : i; };

/** `items` in the usual order of their sports (`sportOf(item)`); the same sport keeps the order given. */
export const usualOrder = (items, sportOf) => items.map((x, i) => [x, i]).sort((a, b) => rank(sportOf(a[0])) - rank(sportOf(b[0])) || a[1] - b[1]).map((p) => p[0]);

const BY_ORDER = { "swim,bike,run": "multisport.kind.triathlon", "run,bike,run": "multisport.kind.duathlon", "swim,run": "multisport.kind.aquathlon" };

/** The i18n key of the word for legs of these sports, in their order: a triathlon, a duathlon or an aquathlon by that
 *  order, a brick for rides and runs only, else "multisport". */
export function kindKey(sports) {
  const known = BY_ORDER[sports.join(",")];
  if (known) return known;
  const set = [...new Set(sports)].sort().join(",");
  return set === "bike,run" ? "multisport.kind.brick" : "multisport.kind.multisport";
}

/** The sport "+ Then…" starts on after a leg of `prior`: the next of the usual order that is offered, else the last one
 *  picked this way (`last`), else another one, else the same. */
export function nextSport(prior, offered, last) {
  const after = USUAL_ORDER.slice(rank(prior) + 1).find((k) => offered.includes(k));
  if (after) return after;
  if (last && last !== prior && offered.includes(last)) return last;
  return offered.find((k) => k !== prior) || offered[0] || prior;
}
