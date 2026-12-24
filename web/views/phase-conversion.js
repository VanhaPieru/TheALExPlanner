// The "+ strength" notes of the days become sessions (WP17 M3b, docs/data-model.md#sessions-days-and-weeks): a short
// offer above the library while a session from today on still has one, and the dialog that does it. The athlete picks a
// workout for each phase in use; one change (one Ctrl+Z) adds its session after each such day, and on the days of the
// ticked plans.
// Nothing is computed here: GET /api/strength-phases/conversion says what there is, POST .../convert does it. An athlete
// with one sport in use sees no offer; one whose sports all write the notes has nothing to replace them with, and
// nothing is asked of the server.

import { h, render } from "../components/dom.js";
import { t, fmtDate } from "../i18n.js";
import * as api from "../api.js";
import { state, enabledSports } from "../state.js";
import { sportUI } from "../sports/index.js";
import { selectInput } from "../components/inputs.js";
import { openDialog, toast } from "../components/dialog.js";

const undoToast = (message) => toast(message, { kind: "ok", action: { labelKey: "undo.undo", onClick: () => window.alex && window.alex.undo() } });

/** {el, refresh(sport)}: the offer, shown while two or more sports are in use and the library shows one whose workouts
 *  can take a note's place, or all of them (`sport` null). */
export function phaseConversion() {
  const el = h("div", { class: "callout small convert-offer", dataset: { role: "convert-offer" }, hidden: true });
  let seen = null;                                       // the answer of the workspace version `seen.ws`
  let asked = 0;

  const draw = (p, sport) => {
    const show = !!p && p.available && p.sessions.length > 0 && enabledSports().length > 1
      && (!sport || (p.sports || []).includes(sport));
    el.hidden = !show;
    if (!show) { render(el); return; }
    render(el,
      h("p", null, t("convert.offer", { count: p.sessions.length })),
      h("button", { type: "button", class: "btn small", dataset: { action: "convert" }, disabled: state.readOnly, onclick: () => openConversion() }, t("convert.button")));
  };

  return {
    el,
    async refresh(sport) {
      if (!enabledSports().some((k) => !sportUI(k).day.phases)) { draw(null); return; }
      const me = ++asked;
      if (!seen || seen.ws !== state.ws) {
        let answer = null;
        try { answer = await api.get("/api/strength-phases/conversion"); } catch (e) { e.handled = true; }
        if (me !== asked) return;
        seen = { ws: state.ws, answer };
      }
      draw(seen.answer, sport);
    },
  };
}

/** The dialog: a workout per phase in use, the sessions it touches, the plans (ticked unless archived), one Apply. */
async function openConversion() {
  let p;
  try { p = await api.get("/api/strength-phases/conversion"); } catch (e) { if (!e.handled) throw e; return; }
  const chosen = {};                                     // phase key -> workout id
  const ticked = new Set(p.plans.filter((x) => !x.archived).map((x) => x.id));
  const opts = [{ value: "", label: t("convert.keep") }, ...p.workouts.map((w) => ({ value: w.id, label: w.name }))];
  const sessions = h("ul", { class: "convert-sessions", dataset: { role: "convert-sessions" } });
  const plansBox = h("div", { dataset: { role: "convert-plans" } });
  let dlg = null;

  const planDays = (plan) => plan.days.filter((d) => chosen[d.key]).length;
  const update = () => {
    render(sessions, p.sessions.map((s) => h("li", { class: chosen[s.key] ? null : "muted", dataset: { session: s.id } },
      h("strong", null, fmtDate(s.date, "short")), " ", s.name, " · ",
      chosen[s.key] ? `+ ${(p.workouts.find((w) => w.id === chosen[s.key]) || {}).name}` : t("convert.stays", { key: s.key }))));
    for (const row of plansBox.querySelectorAll("[data-plan]")) {
      const n = planDays(p.plans.find((x) => x.id === row.dataset.plan));
      row.querySelector("[data-role=days]").textContent = n ? t("convert.plan_days", { count: n }) : "";
    }
    const any = p.sessions.some((s) => chosen[s.key]) || p.plans.some((x) => ticked.has(x.id) && planDays(x));
    if (dlg) dlg.querySelector('footer [data-action="apply"]').disabled = !any || state.readOnly;
  };

  const phaseBlock = (ph) => {
    const facts = [ph.when, ph.how_often].filter(Boolean).join(" · ");
    const pick = selectInput({ options: opts, value: "", ariaLabel: `${t("convert.workout")} · ${ph.key}`,
      onChange: (v) => { if (v) chosen[ph.key] = v; else delete chosen[ph.key]; update(); } });
    pick.el.dataset.phase = ph.key;
    return h("section", { class: "convert-phase" },
      h("h3", null, ph.phase && ph.phase !== ph.key ? `${ph.key} · ${ph.phase}` : ph.key, " ",
        h("span", { class: "small muted" }, [ph.sessions ? t("convert.sessions", { count: ph.sessions }) : null,
          ph.plan_days ? t("convert.plan_days", { count: ph.plan_days }) : null].filter(Boolean).join(" · "))),
      facts ? h("p", { class: "small muted" }, facts) : null,
      ph.exercises ? h("p", { class: "small convert-text" }, ph.exercises) : null,
      ph.notes ? h("p", { class: "small muted convert-text" }, ph.notes) : null,
      h("label", { class: "convert-pick" }, h("span", null, t("convert.workout")), pick.el));
  };

  render(plansBox, p.plans.map((plan) => {
    const box = h("input", { type: "checkbox", checked: ticked.has(plan.id),
      onchange: (ev) => { if (ev.target.checked) ticked.add(plan.id); else ticked.delete(plan.id); update(); } });
    return h("label", { class: "convert-plan", dataset: { plan: plan.id } }, box, h("span", null, plan.name),
      plan.applied ? h("span", { class: "tag" }, t("convert.applied")) : null,
      h("span", { class: "small muted", dataset: { role: "days" } }));
  }));

  const done = openDialog({
    titleKey: "convert.title", wide: true,
    body: h("div", { class: "convert", dataset: { role: "convert" } },
      h("p", { class: "small muted" }, t(p.workouts.length ? "convert.intro" : "convert.no_workouts")),
      p.workouts.length ? [
        p.phases.map(phaseBlock),
        p.sessions.length ? [h("h3", null, t("convert.sessions_title")), sessions] : null,
        p.plans.length ? [h("h3", null, t("convert.plans_title")), h("p", { class: "small muted" }, t("convert.plans_help")), plansBox] : null,
      ] : null),
    actions: [{ labelKey: "common.cancel", value: false },
      ...(p.workouts.length ? [{ labelKey: "convert.apply", value: "apply", kind: "primary", disabled: true }] : [])],
  });
  dlg = done.dialog;
  update();
  if (await done !== "apply") return;
  const out = await api.post("/api/strength-phases/convert", { workouts: chosen, plans: [...ticked] });
  undoToast([t("convert.done", { count: out.sessions }), out.plans.length ? t("convert.done_plans", { count: out.plans.length }) : null].filter(Boolean).join(" "));
}
