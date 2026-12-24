// Running on screen (WP17, docs/sports/README.md#in-the-browser): what the screens do the running way. Only what
// differs from the neutral defaults of index.js is here; the vocabulary (step types, end kinds, set kinds, units, fill
// rules, repeat depth) is the server's (GET /api/sports). The values are today's, so a run-only athlete sees no change.

import { defaultKm } from "../units.js";

export const run = {
  key: "run",

  // ---------------------------------------------------------------- its words where the shared text says "step"
  words: {
    addStep: "workouts.builder.add_step",                // "+ Run step"
    addStepIn: "workouts.builder.add_step_in",
    dayAddStep: "day_editor.add_step",
    stepKind: "enum.block_kind.step",                    // "Run step"
    refusedNest: "workouts.builder.refused_nest",
    noBlocks: "workouts.builder.no_blocks",
    defaultZone: "workouts.builder.default_zone",        // "Run steps without a target use ..."
    edited: "preview.edited",
    typesHelp: "workouts.types.help",
    resetTemplate: "workouts.template.reset_confirm",
  },

  // ---------------------------------------------------------------- the workout builder and the day editor
  /** "+ Run step": 1 km. */
  newStep: () => ({ type: "Run", ends: "Distance", km: defaultKm(1, 1) }),
  /** The step of a new repeat group, and "+ Run step in this group": a minute. */
  repeatStep: () => ({ type: "Run", ends: "Time", time: "1:00" }),
  /** The step type that goes from its target to a second one over its distance: it fills and has "progress to". */
  progressType: "Progression",
  /** "+ Add set" picks a set of this kind first. */
  preferredSetKind: "Strides",
  /** What a new workout's typed name goes in front of, without a template's pattern. */
  patternHead: "{extras} · {dist}",
  /** A run's day has the strength-training phase beside it ("+ strength", the plan's phases). */
  day: { phases: true },

  // ---------------------------------------------------------------- the set builder
  newSet: () => ({
    kind: "VO2max",
    segment: { reps: 5, length: 1000, unit: "m", recovery: { by: "% of rep", pct: 70 } },
  }),
  /** A new recovery's values. A recovery distance keeps metric in both modes, like a rep's length (100 m);
   *  the lap button's estimate is only for the totals, so it is round in the display units. */
  recovery: (by) => ({ "% of rep": { pct: 70 }, Time: { time: "2:00" }, Distance: { km: 0.1 },
    "Lap button": { lap_km: defaultKm(0.05, 0.05) } })[by],
  segmentLength: 1000,
  /** The preview's sample length by unit, and its sample reps for a unit (pattern sets without their own). */
  sampleLength: { m: 1000, km: 5, mi: 1, min: 20, s: 30 },
  sampleReps: { m: 5 },

  // ---------------------------------------------------------------- the Profile's paces (profile.run.*)
  paces: {
    /** The paces the profile form lists when the server hasn't said (GET /api/sports, profile_pace_keys). */
    keys: ["easy", "mp", "hmp", "lt", "10k", "5k", "3k", "vo2", "mile"],
    /** The pace a new zone's pace definition starts from. */
    base: "easy",
    zoneMode: "pace",
  },
};
