// Strength's own sections (user-guide.md#strength-bike-swim): the Profile's My exercises and state of Garmin's list,
// and the Settings' rest between sets.

import { h, render } from "../../components/dom.js";
import { t, fmtDate } from "../../i18n.js";
import * as api from "../../api.js";
import { on, state } from "../../state.js";
import { textInput, checkbox } from "../../components/inputs.js";
import { confirmDialog, toast } from "../../components/dialog.js";
import { field } from "../../components/fields.js";
import { loadSportData } from "../index.js";
import { KEY, rows, catalogue, changeExercise, garminInfo, equipmentText, restValueText, NAME_MAX } from "./data.js";
import { matchChooser } from "./search.js";
import { restInput } from "./lines.js";

// ----------------------------------------------------------------------------- Profile
function profileMount(el) {
  let matching = null;                      // the id of the exercise whose match chooser is open
  const list = h("div", { dataset: { role: "my-exercises" } });
  const garmin = h("div", { class: "sx-list-state", dataset: { role: "garmin-list" } });
  render(el, list, garmin);

  const save = async (x, changes) => {
    try {
      await changeExercise(x.id, changes);
      await loadSportData();
    } catch (e) {
      if (!e.issues || !e.issues.length) throw e;
      e.handled = true;
      toast(e.issues[0].message, { kind: "error" });
      draw(true);
    }
  };

  const remove = async (x) => {
    if (!await confirmDialog({ titleKey: "strength.profile.delete_title", messageKey: "strength.profile.delete_confirm", params: { name: x.name }, confirmKey: "common.delete", danger: true })) return;
    try {
      await api.del(`/api/exercises/${encodeURIComponent(x.id)}`);
      await loadSportData();
    } catch (e) {
      if (e.kind !== "in_use") throw e;
      e.handled = true;
      toast(t("strength.profile.in_use", { name: x.name }), { kind: "error" });
    }
  };

  const rowsOf = (x) => {
    const info = x.garmin ? garminInfo(x.garmin) : null;
    // compared with what was sent last: the list isn't drawn again while its next field is typed in
    const last = { name: x.name, cue: x.cue || null };
    const name = textInput({ value: x.name, ariaLabel: t("strength.profile.name_of", { name: x.name }), maxlength: Math.max(NAME_MAX, x.name.length),
      onChange: (v) => { if (v && v !== last.name) { last.name = v; save(x, { name: v }); } else name.set(last.name); } });
    const cue = textInput({ value: x.cue, ariaLabel: t("strength.profile.cue_of", { name: x.name }), maxlength: 200,
      onChange: (v) => { if ((v || null) !== last.cue) { last.cue = v || null; save(x, { cue: v }); } } });
    const side = checkbox({ label: "", checked: !!x.per_side, onChange: (v) => save(x, { per_side: v || null }) });
    side.input.setAttribute("aria-label", t("strength.profile.side_of", { name: x.name }));
    const open = matching === x.id;
    const tr = h("tr", { dataset: { exercise: x.id } },
      h("td", null, name.el),
      h("td", null,
        info ? [h("span", { dataset: { role: "match-name" } }, info.name), equipmentText(info) ? h("span", { class: "muted small" }, ` · ${equipmentText(info)}`) : null]
          : h("span", { class: "tag warn sx-none" }, t("strength.text.no_match")),
        " ", h("button", { type: "button", class: "linklike small", dataset: { action: "change-match" }, "aria-expanded": String(open),
          "aria-label": t("strength.profile.match_of", { name: x.name }), onclick: () => { matching = open ? null : x.id; draw(true); } },
        t(info ? "strength.match.change" : "strength.match.choose"))),
      h("td", { class: "sx-center" }, side.el),
      h("td", null, cue.el),
      h("td", { class: "num" }, String(x.used_in_workouts)),
      h("td", { class: "sx-actions" }, x.used_in_workouts ? null
        : h("button", { type: "button", class: "btn small", dataset: { action: "delete-exercise" }, "aria-label": t("strength.profile.delete_of", { name: x.name }), onclick: () => remove(x) }, t("common.delete"))));
    if (!open) return tr;
    return [tr, h("tr", { class: "sx-chooser-row" }, h("td", { colspan: 6 }, matchChooser({ name: x.name, garmin: x.garmin,
      onClose: () => { matching = null; draw(true); },
      onChoose: async (g) => { matching = null; await save(x, { garmin: g }); draw(true); } })))];
  };

  const drawList = () => {
    const all = rows();
    render(list, all.length ? h("table", { class: "sx-table" },
      h("thead", null, h("tr", null, ["name", "garmin", "per_side", "cue", "used"].map((k) => h("th", { class: k === "used" && "num" }, t(`strength.profile.col_${k}`))), h("th", null))),
      h("tbody", null, all.map(rowsOf))) : h("p", { class: "muted" }, t("strength.profile.empty")));
  };

  const drawGarmin = () => {
    const cat = catalogue();
    const btn = h("button", { type: "button", class: "btn small", dataset: { action: "read-list" }, disabled: state.readOnly, onclick: async () => {
      btn.disabled = true;
      btn.textContent = t("strength.profile.reading");
      try {
        const res = await api.post("/api/exercise-catalogue/read", {}, { expectIssues: true });
        toast(t("strength.profile.read_done", { count: res.exercises }), { kind: "ok" });
        await loadSportData();
      } catch (e) {
        e.handled = true;
        toast((e.issues && e.issues[0] && e.issues[0].message) || e.error, { kind: "error" });
      }
      drawGarmin();
    } }, t("strength.profile.read_again"));
    render(garmin,
      h("p", { class: "small muted" }, cat.read
        ? t("strength.profile.list_read", { date: fmtDate(String(cat.read_at).slice(0, 10)), count: cat.exercises })
        : t("strength.profile.list_never")),
      btn);
  };

  /** Drawn again when the data is new, but not under a field being typed in. */
  function draw(force = false) {
    const typing = !force && list.contains(document.activeElement) && document.activeElement.matches("input[type=text]");
    if (!typing) drawList();
    drawGarmin();
  }
  draw(true);
  const off = on("sport-data", (k) => { if (k === KEY) draw(); });
  return () => off();
}

export const profile = { titleKey: "strength.profile.title", mount: profileMount };

// ----------------------------------------------------------------------------- Settings
export const settings = {
  mount(el, ctx) {
    const current = (ctx.get() || {}).rest_between_sets || null;
    const rest = restInput({ value: current, placeholder: restValueText("lap"), label: t("strength.settings.rest"), onValue: () => {},
      takes: (v) => v !== "none", helpKey: "strength.rest.help_lap" });
    rest.input.addEventListener("change", () => {
      const value = rest.get();
      if (value === undefined) return;                  // the field says what it takes
      ctx.save((x) => { if (value && value !== "lap") x.rest_between_sets = value; else delete x.rest_between_sets; });
    });
    rest.input.classList.add("sx-rest");
    render(el, h("div", { class: "sx-settings" }, field({ labelKey: "strength.settings.rest", control: rest, path: "rest_between_sets", helpKey: "strength.settings.rest_help" })));
    return () => {};
  },
};
