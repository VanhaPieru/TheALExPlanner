# Share files: a guide for people and for AIs

This guide is for a reader who has only this file and the schema, [exchange.schema.json](../schema/exchange.schema.json), which describes every field. The schema says what is allowed. This guide says what it **means**, and how to turn a training plan from a PDF or a web page into a file that the ALEX Planner can import.

1. [What a share file is](#1-what-a-share-file-is)
2. [Structure by example](#2-structure-by-example)
3. [The rules the schema can't hold](#3-the-rules-the-schema-cant-hold)
4. [Translating plan wording](#4-translating-plan-wording)
5. [Completing incomplete workouts](#5-completing-incomplete-workouts)
6. [When to ask instead of assuming](#6-when-to-ask-instead-of-assuming)
7. [`assumptions`](#7-assumptions)
8. [`ai-conversion.md`: the user's own defaults](#8-ai-conversionmd-the-users-own-defaults)
9. [A checklist for converting a plan](#9-a-checklist-for-converting-a-plan)
10. [Batch operations: changing a plan through the app](#10-batch-operations-changing-a-plan-through-the-app)

## 1. What a share file is

A share file is one JSON object saved as `NAME.alex.json` (UTF-8, no byte-order mark). It carries **zones**, workout **types**, **sets**, **exercises**, **workouts** and **plans**. It never carries a person's profile, settings, calendar, applied plans or Garmin data: any other top-level key is an error.

```jsonc
{
  "format": "alex-share",
  "schema": 3,
  "name": "10K in 8 weeks",
  "description": "Three runs a week, one quality session.",
  "sport": "run",
  "zones": [], "types": [], "sets": [], "workouts": [], "plans": []
}
```

| Key | Rule |
|---|---|
| `format` | required, always `"alex-share"` |
| `schema` | required: the workspace schema the items are written in: 3, or 4 when a plan has `week_notes`, 5 when a plan day has a `duration`, 6 when it holds exercises, 7 when it holds rides (a zone's `power`, a `cadence`, a `Ride` step), 8 when it holds swims (a `swim` line, a zone's `css` or `effort`, a `pool`, `open_water`), 9 when a plan has days joined into a multisport session (`multi`) (export writes the lowest that holds its items). A newer number than the app reads is refused |
| `name`, `description` | optional; the title and subtitle of the import preview |
| `sport` | optional; the sport of every item that doesn't name its own: `"run"`, `"strength"`, `"bike"` or `"swim"` |
| `zones`, `types`, `sets`, `exercises`, `workouts`, `plans` | optional lists (`exercises` for strength) |
| `app_version`, `exported` | optional; written by the app's export, never checked |

**Paces are never in a share file.** A zone points at a *profile pace* by name (`easy`, `mp`, `lt`, `10k`...), and each person has their own. That is why a plan shared with a friend runs at the friend's paces. A bike zone is a % of the rider's own FTP or heart rate in the same way: the FTP is never in the file. A swim zone is seconds beside the swimmer's own CSS, or an effort: the CSS is never in the file either.

### Checking a file

```
python -m alex.exchange check FILE.alex.json
```

This runs exactly the import preview, without the app and without writing anything. It checks the file against an **empty** workspace with a neutral runner (every profile pace from a 50:00 10K, max heart rate 185, resting 50, threshold 168, FTP 250 W), so a file passes only if it is **self-contained**: it must carry every zone and type it uses. It prints the rows that would be added, the issues, the assumptions and each plan's km per week, then `OK` or `N errors`. Exit code 0 means importable, 1 means errors that block the import, 2 means the file is not a share file or can't be read. `--json` prints the preview as JSON. An AI that can run commands should run this and fix every error before handing the file over.

### Importing

In the app: **Import share file…** (on the Workouts, Sets and Plans screens, in Settings, or on the welcome page after a first install). The preview lists what will be added, what the person already has, the clashes, the issues, **all the assumptions in one list**, and each plan's km per week at the person's own paces. Nothing is written until they click Import, and the import is one change that Undo takes back.

## 2. Structure by example

All examples are original. Ids are lower case letters, digits and `_`. By convention sets are `set_…`, workouts `wo_…`, plans `plan_…`.

### A set

A set is a block of repetitions: reps, length, a target zone and a recovery. A **fixed** set holds exact reps and lengths (here the wording "6×800 at 5K pace with a 400 m jog"):

```json
{
  "id": "set_6x800_5k",
  "name": "6 × 800 m @ 5K, 400 m jog",
  "kind": "VO2max",
  "segments": [
    {"reps": 6, "length": 800, "unit": "m", "target": "5k", "note": null,
     "recovery": {"by": "Distance", "km": 0.4, "target": "recovery"}}
  ],
  "between_sets": null,
  "name_override": null
}
```

A **pattern** set (`"pattern": true`) is a template with one segment whose reps, length and recovery are *defaults*; each workout block (and each plan day) then says how many reps, how long, and so on. Use a pattern when the same idea comes back with different numbers.

```json
{
  "id": "set_strides",
  "name": "Strides",
  "kind": "Strides",
  "pattern": true,
  "skip_last_recovery": true,
  "segments": [
    {"reps": 6, "length": 100, "unit": "m", "target": "strides", "note": null,
     "recovery": {"by": "Time", "time": "1:00", "target": "recovery"}}
  ],
  "between_sets": null,
  "name_override": null
}
```

Set kinds (running): `Strides`, `Hill sprints`, `VO2max`, `Tempo`, `Hill repeats`, `Race pace`, `Race`. `unit` is `m`, `km`, `mi`, `min` or `s` (a rep keeps its unit: "2 × 1 mile" is length 1, unit `mi`). A recovery is one of `{"by": "% of rep", "pct": 75}` (the recovery lasts that % of the rep's time), `{"by": "Time", "time": "2:00"}`, `{"by": "Distance", "km": 0.4}` or `{"by": "Lap button"}` (open-ended; add `"lap_km"` for an estimate). `target` is a zone key; leave it `null` for no target. `skip_last_recovery: true` drops the recovery after the last rep (almost always what a plan means). `sets` (default 1) and `between_sets` (`"3:00"`) describe several sets of reps with a rest between them.

### A workout

A workout is an ordered list of **blocks**. A block is a `step` (one run segment), a `set` (a library set) or a `repeat` (a group of blocks run several times). Here a 20 minute tempo run, using a time-based step:

```json
{
  "id": "wo_tempo_20",
  "name": "Tempo 20 min",
  "type": "threshold",
  "name_pattern": "Tempo 20 min{extras} · {dist}",
  "description": "Warm up, 20 minutes at threshold effort, cool down. About {dist}.",
  "blocks": [
    {"id": "b1", "kind": "step", "type": "Warm-up", "ends": "Fill", "share": 1},
    {"id": "b2", "kind": "step", "type": "Run", "ends": "Time", "time": "20:00", "target": "threshold"},
    {"id": "b3", "kind": "step", "type": "Cool-down", "ends": "Fill", "share": 1}
  ]
}
```

Step types: `Warm-up`, `Run`, `Interval`, `Recovery`, `Rest`, `Cool-down`, `Progression`. A step ends by `Distance` (`"km": 2`), `Time` (`"time": "20:00"`), `Lap button` or `Fill` (it takes its share of what is left of the day's total: section 3). `target` is a zone key; leave it out to get the workout type's default zone, or write `"none"` for no target. The workout's `type` is a type key; `name_pattern` builds the Garmin name (`{dist}` is the day's total with its unit, in km or miles as the person's Settings say; `{km}` the total in km without the unit; `{main}` the main set's name, `{extras}` what a day changes in the other sets; always include `{extras}`). A set block is `{"id": "b2", "kind": "set", "set": "set_strides", "params": {...}, "main": true}` where `main` marks the one main set (optional, at most one per workout).

**The workout has no distance of its own.** The distance is the *day's* `km` (a plan day or a calendar session), and the Fill steps absorb whatever the fixed parts don't use.

### The 14 km VO2 case

The wording: "VO2max session, 5 × 1 km hard, total 14 km". The structure: Warm-up Fill (share 1), the five hard kilometres with a recovery each, Cool-down Fill (share 1). The 14 km goes on the plan day. The engine does the arithmetic: the hard reps and the recoveries use about 7 km, so the warm-up and the cool-down get about 3.5 km each, and they adjust if the total or the recovery changes. This is a complete bundle (it carries every zone and type it uses, and the plan day that holds the 14 km):

```json
{
  "format": "alex-share",
  "schema": 3,
  "name": "VO2 session, 14 km",
  "sport": "run",
  "zones": [
    {"key": "recovery", "name": "Recovery", "hr": {"basis": "max", "low_pct": null, "high_pct": 70},
     "assumed_pace": {"from_profile": "easy", "offset_s": 40}},
    {"key": "easy", "name": "Easy", "hr": {"basis": "max", "low_pct": null, "high_pct": 78},
     "assumed_pace": {"from_profile": "easy"}},
    {"key": "vo2", "name": "VO2max",
     "pace": {"centre": {"from_profile": "vo2"}, "faster": {"s": 4}, "slower": {"s": 6}}}
  ],
  "types": [
    {"key": "easy", "name": "Easy", "color": "#7FB77E", "quality": false, "default_zone": "easy"},
    {"key": "intervals", "name": "Intervals", "color": "#C0392B", "quality": true, "default_zone": "easy",
     "main_kinds": ["VO2max", "Hill repeats"]}
  ],
  "sets": [
    {"id": "set_vo2_intervals", "name": "VO2 intervals", "kind": "VO2max", "pattern": true,
     "skip_last_recovery": true,
     "segments": [
       {"reps": 5, "length": 1000, "unit": "m", "target": "vo2", "note": null,
        "recovery": {"by": "% of rep", "pct": 75, "target": "recovery"}}
     ],
     "between_sets": null, "name_override": null,
     "assumptions": ["recovery not given: 75% of the rep time, jogged"]}
  ],
  "workouts": [
    {"id": "wo_vo2_5x1km", "name": "VO2 5 × 1 km", "type": "intervals",
     "name_pattern": "Intervals {main}{extras} · {dist}",
     "description": "Warm-up, 5 hard kilometres with recoveries, cool-down. About {dist}.",
     "blocks": [
       {"id": "b1", "kind": "step", "type": "Warm-up", "ends": "Fill", "share": 1},
       {"id": "b2", "kind": "set", "set": "set_vo2_intervals", "main": true,
        "params": {"sets": 1, "reps": 5, "length": 1000, "unit": "m", "recovery_pct": 75}},
       {"id": "b3", "kind": "step", "type": "Cool-down", "ends": "Fill", "share": 1}
     ]}
  ],
  "plans": [
    {"id": "plan_vo2_day", "name": "VO2 day", "weeks": 1, "anchor": "start", "week_labels": [],
     "phase": null, "notes": "One session, to show where the 14 km lives.",
     "days": [
       {"week": 1, "weekday": "Tue", "workout": "wo_vo2_5x1km", "km": 14,
        "assumptions": ["total distance 14 km taken from the plan's session description"]}
     ]}
  ]
}
```

If the main set alone were longer than the total (say 5 × 3 km at 14 km), the engine refuses: see section 6.

### A short plan

A four-week 5K plan, three runs a week, written the way a person or an AI would write it by hand: the file's `sport` covers every item, plan days have no ids, block ids are only written where a plan day needs them, and optional keys with a default are left out. The Thursday repeats change from week to week through `overrides` on the set block (`b2`), not through new workouts. This is a complete bundle too:

```json
{
  "format": "alex-share",
  "schema": 3,
  "name": "5K in 4 weeks",
  "description": "A short 5K block: easy runs, one session of repeats a week and a long run, ending with a race.",
  "sport": "run",
  "zones": [
    {"key": "recovery", "name": "Recovery", "hr": {"basis": "max", "low_pct": null, "high_pct": 70},
     "assumed_pace": {"from_profile": "easy", "offset_s": 40}},
    {"key": "easy", "name": "Easy", "hr": {"basis": "max", "low_pct": null, "high_pct": 78},
     "assumed_pace": {"from_profile": "easy"}},
    {"key": "strides", "name": "Strides",
     "pace": {"centre": {"from_profile": "mile"}, "faster": {"s": 5}, "slower": {"s": 10}}},
    {"key": "5k", "name": "5K pace",
     "pace": {"centre": {"from_profile": "5k"}, "faster": {"s": 5}, "slower": {"s": 5}}}
  ],
  "types": [
    {"key": "easy", "name": "Easy", "color": "#7FB77E", "quality": false, "default_zone": "easy",
     "speed_type": "easy_speed"},
    {"key": "easy_speed", "name": "Easy + speed", "color": "#4FA39A", "quality": false, "default_zone": "easy"},
    {"key": "long", "name": "Long run", "color": "#4C78A8", "quality": false, "default_zone": "easy"},
    {"key": "intervals", "name": "Intervals", "color": "#C0392B", "quality": true, "default_zone": "easy",
     "main_kinds": ["VO2max", "Hill repeats"]},
    {"key": "race", "name": "Race", "color": "#B03060", "quality": true, "default_zone": "easy",
     "main_kinds": ["Race"]}
  ],
  "sets": [
    {"id": "set_strides", "name": "Strides", "kind": "Strides", "pattern": true, "skip_last_recovery": true,
     "segments": [{"reps": 6, "length": 100, "unit": "m", "target": "strides", "note": null,
                   "recovery": {"by": "Time", "time": "1:00", "target": "recovery"}}],
     "between_sets": null, "name_override": null},
    {"id": "set_short_repeats", "name": "Short repeats", "kind": "VO2max", "pattern": true,
     "skip_last_recovery": true,
     "segments": [{"reps": 6, "length": 400, "unit": "m", "target": "5k", "note": null,
                   "recovery": {"by": "Distance", "km": 0.2, "target": "recovery"}}],
     "between_sets": null, "name_override": null,
     "assumptions": ["recovery not given: 200 m jog"]},
    {"id": "set_race_distance", "name": "Race distance", "kind": "Race", "pattern": true,
     "segments": [{"reps": 1, "length": 5, "unit": "km", "target": "5k", "note": null, "recovery": null}],
     "between_sets": null, "name_override": null}
  ],
  "workouts": [
    {"id": "wo_easy_run", "name": "Easy run", "type": "easy", "name_pattern": "Easy{extras} · {dist}",
     "blocks": [{"kind": "step", "type": "Run", "ends": "Fill"}]},
    {"id": "wo_easy_strides", "name": "Easy + strides", "type": "easy",
     "name_pattern": "Easy + strides{extras} · {dist}",
     "blocks": [
       {"kind": "step", "type": "Run", "ends": "Fill"},
       {"kind": "set", "set": "set_strides",
        "params": {"sets": 1, "reps": 6, "length": 100, "unit": "m", "recovery_time": "1:00"}}
     ]},
    {"id": "wo_long_run", "name": "Long run", "type": "long", "name_pattern": "Long run{extras} · {dist}",
     "blocks": [{"kind": "step", "type": "Run", "ends": "Fill"}]},
    {"id": "wo_5k_repeats", "name": "Repeats", "type": "intervals",
     "name_pattern": "Repeats {main}{extras} · {dist}",
     "blocks": [
       {"id": "b1", "kind": "step", "type": "Warm-up", "ends": "Fill", "share": 1},
       {"id": "b2", "kind": "set", "set": "set_short_repeats", "main": true,
        "params": {"sets": 1, "reps": 6, "length": 400, "unit": "m", "recovery_km": 0.2}},
       {"id": "b3", "kind": "step", "type": "Cool-down", "ends": "Fill", "share": 1}
     ]},
    {"id": "wo_race_5k", "name": "Race", "type": "race", "name_pattern": "Race {main}{extras} · {dist}",
     "blocks": [
       {"kind": "step", "type": "Warm-up", "ends": "Fill", "share": 1},
       {"kind": "set", "set": "set_race_distance", "main": true,
        "params": {"sets": 1, "reps": 1, "length": 5, "unit": "km"}},
       {"kind": "step", "type": "Cool-down", "ends": "Fill", "share": 1}
     ]}
  ],
  "plans": [
    {"id": "plan_5k_4wk", "name": "5K in 4 weeks",
     "phase": null, "notes": "Tue and Thu are the short runs, Sun the long one.",
     "week_labels": ["Start", "Build", "Peak", "Race week"],
     "assumptions": ["PDF gives no paces: every run uses the library zones"],
     "days": [
       {"week": 1, "weekday": "Tue", "workout": "wo_easy_run", "km": 5},
       {"week": 1, "weekday": "Thu", "workout": "wo_5k_repeats", "km": 7},
       {"week": 1, "weekday": "Sun", "workout": "wo_long_run", "km": 8},
       {"week": 2, "weekday": "Tue", "workout": "wo_easy_strides", "km": 6},
       {"week": 2, "weekday": "Thu", "workout": "wo_5k_repeats", "km": 8,
        "overrides": {"b2": {"params": {"reps": 8}}}},
       {"week": 2, "weekday": "Sun", "workout": "wo_long_run", "km": 10},
       {"week": 3, "weekday": "Tue", "workout": "wo_easy_run", "km": 6},
       {"week": 3, "weekday": "Thu", "workout": "wo_5k_repeats", "km": 10,
        "overrides": {"b2": {"params": {"reps": 5, "length": 800, "recovery_km": 0.4}}},
        "assumptions": ["PDF says '5 × 800 jog 400': 400 m jog"]},
       {"week": 3, "weekday": "Sun", "workout": "wo_long_run", "km": 11,
        "assumptions": ["PDF says '65 min': about 11 km at an easy pace"]},
       {"week": 4, "weekday": "Tue", "workout": "wo_easy_strides", "km": 5},
       {"week": 4, "weekday": "Thu", "workout": "wo_easy_run", "km": 4},
       {"week": 4, "weekday": "Sun", "workout": "wo_race_5k", "km": 8, "race": "final",
        "note": "Race day."}
     ]}
  ]
}
```

Notes on the plan example: the plan has no `weeks` (the highest day week is used) and no `anchor` (a plan with a final race is anchored on it, else on its start). The two `assumptions` on days stay in the file only for the preview. The week 3 override changes reps and length *and* the recovery distance, because a pattern's recovery is its own parameter (`recovery_km` for a recovery by distance, `recovery_pct` for a % of rep, `recovery_time`, `recovery_lap_km`). You may only give the recovery parameter of the kind the set uses.

## 3. The rules the schema can't hold

### Fills

A **Fill** step has no length of its own: it takes a share of what is left of the day's total `km` after everything else.

- The engine adds up everything that isn't a Fill: fixed steps, sets with their recoveries (recoveries count toward the total), repeats times their reps, and time-based steps converted to km at the zone's pace. The rest, `km` minus that, is shared out among the Fill steps.
- **At least one Fill per workout, at most two, and none inside a repeat.** A workout with no Fill is an error ("needs at least one Fill step"), so even a fixed-length workout carries one.
- With one Fill, it gets all of the rest. With two, shares split the rest in proportion (`share` defaults to 1, so two Fills with share 1 get half each; shares 1 and 2 give a third and two thirds). The **first** Fill is rounded to the settings' fill rounding (0.5 km by default), the second gets what remains.
- Each Fill must be at least the **fill minimum** (1.5 km by default; a workout may set its own with `fill_min_km`). Otherwise the day can't be built: "leaves 1.0 km for the warm-up (minimum 1.5); use at least 13.0 km". Fix it by raising the day's `km`, dropping a Fill (for example the warm-up), or cutting reps.
- A `Progression` step (a run that speeds up from one zone to another) must end by Fill and needs `target` and `progress_to`, both zones with a **pace** definition. One Progression step is enough to finish at `progress_to`: don't add a finish step to get there. Add one only when the plan asks for a longer part at that pace: the Progression then leads up to it.
- A time-based step or set (`"time": "20:00"`, a rep of 3 min) counts toward the km by the zone's pace (a pace zone's centre; a heart-rate zone's `assumed_pace`; else the settings' default pace, 6:40/km).

### Zones: `pct_of`, `from_profile`

A zone gives a heart-rate definition, a pace definition, or both. **Paces are always relative to a profile pace, never absolute.**

- Profile pace names (running): `easy`, `mp` (marathon), `hmp` (half marathon), `lt` (threshold, about one-hour race pace), `10k`, `5k`, `3k`, `vo2`, `mile`.
- A pace definition has a `centre` and optional tolerances `faster` and `slower`, each `{"s": 5}` (seconds per km) or `{"pct": 2}` (at most 60 s or 15 %). The centre is exactly one of: `{"from_profile": "mp"}` (optionally `"offset_s": 15`, seconds slower; negative is faster), `{"pct_of": "easy", "pct": 95}` (the profile pace's time per km times pct/100, so **95 means 5 % faster than easy pace** and 105 means 5 % slower), or `{"pace": "5:00"}` (absolute: **never use this in a share file**).
- A heart-rate definition is `{"basis": "max", "low_pct": 60, "high_pct": 75}`. `basis` is `max`, `hrr` (heart-rate reserve) or `lthr`. A `low_pct` of `null` makes it a **cap** ("below 78 % of max"), which is how easy zones are defined. Percentages are between 30 and 110.
- What the watch is sent depends on the zone's `mode` (`"hr"` or `"pace"`), else the person's profile default; a zone that has only one definition sends that one. A zone with only an HR definition should carry an `assumed_pace` (`{"from_profile": "easy"}`) so that distances and estimates work.
- **Zones and types are matched by key.** If the person already has a zone or type with that key, *theirs is used* and the file's is ignored: that is what makes a shared plan run at their own paces. So use the library's standard keys when the meaning matches: `recovery`, `easy`, `steady`, `marathon`, `half`, `threshold`, `10k`, `5k`, `vo2`, `strides`, and types `easy`, `easy_speed`, `long`, `steady`, `threshold`, `intervals`, `race_pace`, `race`. Copy their definitions from `examples/starter.alex.json`. Still carry them in the file, so that the check passes.

### Rides (`"sport": "bike"`)

A ride is written like a run, with these differences (`examples/starter-bike.alex.json` holds nine of them; a file with rides says `"schema": 7`).

- **Zones** have no pace: `"power": {"low_pct": 88, "high_pct": 94}` (% of FTP, 1 to 300, low below high) and / or `hr` (usually `"basis": "lthr"`, up to 130 %). `mode` is `"power"` or `"hr"`; left out, the rider gets watts when they have an FTP, else heart rate. **Never invent an FTP or write watts**: turn "at 230 W" into a % only when the plan says the FTP it is based on; "Z2" or "sweet spot" is one of the usual zones: `bike_recovery`, `bike_endurance`, `bike_tempo`, `bike_sweet_spot`, `bike_threshold`, `bike_vo2max`, `bike_anaerobic`, `bike_sprint` (copy their definitions from the example file).
- **Size.** A session is sized by time (`"duration": "1:15"`, h:mm) or by distance (`km`), never both. The Fill step is optional: with one, the session needs a size and the Fill takes what is left (5 minutes at least by time); without one, the steps give the time.
- **Step types:** `Warm-up`, `Ride` (steady), `Interval`, `Recovery`, `Rest`, `Cool-down`. Lengths are `min`, `s`, `km` or `mi`; a recovery is `Time`, `% of rep` or `Lap button`.
- **Set kinds:** `Tempo`, `Sweet spot`, `Threshold`, `VO2max`, `Anaerobic`, `Sprints`, `Cadence`, `Over-unders`, `Test`.
- **Cadence:** `"cadence": {"low": 85, "high": 95}` (rpm, 30 to 200) on a step or on a set's segment; it is sent beside the target.
- A set, or one more repeat, may sit inside a repeat (two levels): 3 × (4 × (2 min / 1 min) + 5 min). `skip_last` on a repeat leaves its last step out of the last pass; when it ends with a set or a repeat, only the recovery that one ends with.
- `name_pattern` ends with `· {size}` ("1h15", "100 km").

### Swims (`"sport": "swim"`)

A swim is a list of **lines**, each one what a coach writes on one row: `10x200 @ CSS, 20 s rest` (`examples/starter-swim.alex.json` holds six swims; a file with swims says `"schema": 8`).

- **Pool.** `"pool": {"length": 25, "unit": "yd"}` on the workout (`m` or `yd`, 10 to 100 long). **Every distance is in the pool's unit and is never converted**: `200` is 200 yd in a yard pool. Write the pool when the plan says which one it is for; the app's export always does. Left out, the lengths are read in the recipient's own pool; so is one equal to the pool they have set.
- **A line:** `{"kind": "swim", "type": "Main", "reps": 10, "length": 200, "target": "swim_css", "rest": "0:20"}`.
  - `type`: `Warm-up`, `Swim` (left out: this), `Main`, `Cool-down`. `reps`: 1 to 99, left out = 1.
  - `length`: a distance has no `unit`; a time has `"unit": "s"` or `"min"`. No length at all = until the lap button.
  - `target`: a swim zone, or `"none"`. `stroke`: `free` (left out: this), `back`, `breast`, `fly`, `im`, `mixed`, `any`. `drill`: `kick`, `pull`, `drill`. `equipment`: `fins`, `kickboard`, `paddles`, `pull_buoy`, `snorkel`. `note`: shown on the watch, 200 characters.
  - `rest`, after each rep, and `after`, after the last one: `"0:20"`, `"@1:50"` (a send-off: leave every 1:50), `"lap"` or `"none"`. Left out, both are the lap button. With one rep, `rest` is the rest after it.
- **A round:** `{"kind": "repeat", "reps": 3, "skip_last": true, "blocks": [lines, then {"kind": "step", "type": "Rest", "ends": "Time", "time": "1:00"}]}`: 3 × (the lines), 1:00 between the rounds. There is no pause between a round and the line after it unless a `Rest` says so. No round inside a round; a `Rest` (`Time` or `Lap button`) is the only step a swim has.
- **Zones:** `"css": {"offset_s": 5}` (whole seconds per 100 m beside the swimmer's CSS, -60 to 60, plus is slower) and / or `"effort"`: `recovery`, `easy`, `moderate`, `hard`, `very_hard`, `all_out`, `ascend`, `descend`. `mode` is `"css"` or `"effort"`. The usual ones: `swim_recovery`, `swim_easy`, `swim_endurance`, `swim_css`, `swim_fast`, `swim_sprint` (copy their definitions from the example file). **Never invent a CSS or write an absolute pace**: "at 1:45/100" becomes a zone only when the plan says the CSS it is based on.
- **Size.** The lines give the total and the time: a session has no `km` and no `duration`.
- **Open water:** `{"open_water": true, "duration": "0:45", "description": "Along the buoys, easy"}` with a `name`, no `pool` and no `blocks`; a session may have its own `duration`. It stays in the app: it is never sent to the watch.
- `name_pattern` is usually `{main}{extras} · {dist}` ("CSS 10×200 · 2600 yd").

### Strength sessions (`"sport": "strength"`)

A strength workout is a list of **exercise lines**. A file with exercises says `"schema": 6`. This is a complete bundle:

```json
{
  "format": "alex-share",
  "schema": 6,
  "name": "Runner's strength",
  "sport": "strength",
  "types": [
    {"key": "strength", "name": "Strength", "color": "#8E6C8A", "quality": false, "default_zone": null}
  ],
  "exercises": [
    {"id": "split_squat", "name": "Split squat", "per_side": true},
    {"id": "calf_raise", "name": "Calf raise"},
    {"id": "side_plank", "name": "Side plank", "per_side": true, "cue": "hips up"}
  ],
  "workouts": [
    {"id": "wo_strength_a", "name": "Strength A", "type": "strength", "duration": "0:35",
     "blocks": [
       {"kind": "step", "type": "Warm-up", "ends": "Time", "time": "5:00"},
       {"kind": "exercise", "exercise": "split_squat", "sets": 3, "length": 8, "unit": "reps",
        "load": "2 × 10 kg", "rest": "1:00"},
       {"kind": "exercise", "exercise": "calf_raise", "sets": 2, "length": 15, "unit": "reps", "load": "backpack"},
       {"kind": "repeat", "reps": 3, "blocks": [
         {"kind": "exercise", "exercise": "side_plank", "length": 30, "unit": "s"}
       ]}
     ]}
  ]
}
```

- **`exercises`** holds each exercise once: `id`, `name`, and optionally `per_side` and a `cue`. On import, one that the person already has under the same name is theirs. Leave `garmin` out: the person confirms the match with Garmin's list in the app. **Never invent a Garmin category or key.**
- **A line** is a block of kind `exercise`: `sets` (1 when left out), `length` with a `unit` (`reps`, `s`, `min`, `m`), and optionally `per_side`, `load` (free text, `"20 kg"`, `"backpack"`), `rest` (`"1:00"`, `"lap"` or `"none"`) and `note`. No `length` means until the lap button.
- **A round** ("3 rounds of…") is a `repeat`. Each line in it is one set per round, without `sets`.
- **Steps** are `Warm-up`, `Rest` and `Cool-down`, by `Time` or `Lap button`. There is no Fill, no zone and no `name_pattern`: the workout's name is its name.
- **Size.** `duration` (h:mm) is optional, on the workout or on a day. A session has no `km`.
- "3×8/leg" is 8 reps with `per_side`. "3×8-10" is 8, with a `note`. "To failure" is no `length`, with a `note`.

### Plan weeks on the calendar

- A plan is a list of **days**, each in a numbered `week` (1-based) and on a `weekday` (`Mon` to `Sun`). Weeks run Monday to Sunday (a person can set Sunday as the first day in Settings). Leave rest days out: a day with no entry is a rest day.
- `weeks` is the length; no day may be past it. Optional `week_labels` is one short text per week (index 0 = week 1), for the calendar. Optional `week_notes` (schema 4) is one note per week the same way (up to 500 characters, `null` for a week without one); a file that has them says `"schema": 4`.
- **Anchor.** `"start"`: the person picks a start date and week 1 begins on that week's Monday. `"race"`: the person picks the race date and the day marked `"race": "final"` lands on it; the other days are placed relative to it. A race anchor needs exactly one final race. Days after the final race are allowed.
- **Races.** `"race": "final"` marks the plan's goal race (at most one per plan; it never moves). `"race": "tune_up"` marks a race inside the block (any number; it moves with the plan). Use a race workout (a `Race` set) for both.
- **Day shift.** When applying a plan, a person may shift every day by -3 to +3 days (the final race never moves). Nothing to do for the file.
- **Doubles and `slot`.** Several days may share a week and weekday (two runs in one day, or a run and a strength day). Give each `"slot": "am"` or `"pm"` to order them; omitted means any time.
- **Overrides.** A plan day may change the workout it names without a new workout: `overrides` (block id → changes: `km`, `time`, `share`, `target`, `note`, and for a set block `params` or `set`; `reps` for a repeat), `removed` (block ids left out) and `added` (`[{"after": "b1", "block": {...}}]`; the new block's id must start with `d`, like `d1`). Prefer an override to a near-duplicate workout. A block that a day touches must have an id in the workout.
- `strength` is an old label for "strength today"; for a new plan, write a strength session instead. `note` is free text shown on the day. `halfway` (true or false) turns the halfway split of a workout on or off for that day.
- Every run day needs `km`; a ride with a Fill needs `duration` or `km`; a swim takes neither (open water may have a `duration`). A plan saved as `"draft": true` may lack them but can't be applied; do not use drafts in conversions.

### Days joined into a multisport session (`multi`, schema 9)

A brick (a ride, then a run) or a triathlon is several plan days, one per sport, joined by the same `multi.id`:

```json
[{"week": 3, "weekday": "Sat", "workout": "wo_endurance", "sport": "bike", "duration": "1:30",
  "multi": {"id": "ms_brick3", "leg": 1, "gap": "2:00"}},
 {"week": 3, "weekday": "Sat", "workout": "wo_easy", "km": 5, "multi": {"id": "ms_brick3", "leg": 2}}]
```

- 2 to 9 legs with the same week, weekday and `slot`, numbered 1 to n in the order they are done. Each is a running, bike or swim day.
- `id` is `ms_` and lowercase letters, digits or `_`, another one for each multisport session of the plan.
- Optional: `gap`, the planned transition after a leg (m:ss, not on the last one); `time`, the time expected for a leg (h:mm:ss);
  `km`, the distance of an open-water leg. On leg 1 only: `name`, for the whole.
- A race that is a triathlon has `"race": "final"` on leg 1 only; its other legs are fixed on race day with it.
- Join days only when the plan says they are done one after the other ("brick", "run off the bike"), not because they are on
  one day. Such a file says `"schema": 9`. The person needs both sports ticked in the app.

### Ids, references and clashes

- Everything is referenced **by id**: a set block names a set id, a plan day names a workout id, a step's `target` names a zone key, a workout's `type` names a type key. A reference to something not in the file (and not in the person's library) is an error. The check runs against an empty workspace, so the file must hold everything.
- On import, a zone or type whose **key** the person already has uses their own. A set, workout or plan whose **id** they already have is `same` when the content is identical (nothing to do) or a **clash** when not. A clash is resolved by the person: **Rename** (the default: keep both; the new item gets a fresh id and every reference in the file is rewritten), **Replace** (the file's version overwrites theirs) or **Skip** (keep theirs; references now point at it).
- So reusing an existing item is easy: copy its definition from `examples/starter.alex.json` unchanged and it will show as `same`. Changing even one number in a copy makes a clash.
- Two workouts that would produce the same Garmin name (the `name_pattern` filled in) but have different content are an error: give each workout a distinctive name pattern. Names over 60 characters are cut on some watches (a warning).
- Items can leave out `sport` (the file's `sport` applies). Block ids may be left out (numbered `b1`, `b2`, … in tree order) and so may plan day ids. Defaults when left out: set `pattern` false, `sets` 1, `skip_last_recovery` false; workout `fill_min_km` null and `halfway` false; plan `weeks`, `anchor`, `week_labels`; zone and type `name` (the key). Always write a `name_pattern` for a run, a ride or a swim. It ends with `· {dist}` (rides: `· {size}`), never `· {km} km`, so that a person who reads miles sees miles. A strength workout has none. Keys the schema lists as required and nullable (such as a set's `between_sets` and `name_override`, a segment's `note` and `recovery`, a plan's `phase` and `notes`) are written as `null`, as the examples do.
- Never write a profile, settings, calendar, calendar weeks, applied plans or Garmin links. A plan's `archived` is ignored.

## 4. Translating plan wording

| Plan wording | What to write |
|---|---|
| "easy", "EZ", "recovery run", "GA", "aerobic", "base run", "conversational" | Workout `wo_easy_run`: one `Run` step ending by Fill, zone `easy` (the type's default). "Recovery jog" or "very easy": zone `recovery` |
| "long run", "LR" | Workout `wo_long_run`: one `Run` Fill, type `long`, zone `easy` |
| "medium-long run", "mid-week long" | A long-run workout with a smaller `km` |
| "steady", "moderate", "marathon effort" | `Run` Fill with `"target": "steady"` (or `marathon` if the plan names marathon pace) |
| "threshold", "LT", "lactate threshold", "comfortably hard", "tempo" (see section 6: **tempo is ambiguous**) | Set of kind `Tempo`, zone `threshold`, recovery `Time` 1-2 min; or one `Run` step by Time at zone `threshold` for a continuous tempo. Type `threshold` |
| "cruise intervals", "5 × 1 mile at T, 1 min rest" | `Tempo` set: reps 5, length 1, unit `mi`, target `threshold`, recovery `Time` `"1:00"` |
| a total in miles ("6 miles easy", "MLR 11 mi") | The day's `km` in kilometres, to 3 decimals: 6 mi is `"km": 9.656`. Distances in a share file are **always km: 1 mi = 1.609344 km**; paces always per km (a pace given per mile, 9:00 /mi, is `"5:35.5"` per km: tenths of a second are allowed) |
| "6×800 @ 5K pace w/ 400 jog" | `VO2max` set: reps 6, length 800 m, target `5k`, recovery `Distance` 0.4 km (a fixed set, or a pattern with these as defaults). Type `intervals` |
| "intervals", "VO2max", "5 × 3 min hard", "3K-5K pace repeats" | `VO2max` set, target `vo2` (or `5k`/`3k` zone if named), reps in `min` or `m`. Recovery default: `% of rep` 75 |
| "fartlek", "8 × 1 min on / 1 min off" | `VO2max` or `Tempo` set by effort, reps 8, length 1 `min`, recovery `Time` `"1:00"`. If the effort is "hard", target `5k`; if "comfortably hard", `threshold` |
| "ladder 400-800-1200-800-400" | One fixed set with one segment per rung (`"reps": 1`, each its own length), recovery on each |
| "3 × (3 × 400) with 90 s between reps, 3 min between sets" | Pattern or fixed set with `"sets": 3`, reps 3, length 400, recovery `Time` `"1:30"`, `"between_sets": "3:00"` |
| "strides", "striders", "pick-ups", "accelerations", "6 × 20 s" | `Strides` set (default 6 × 100 m, recovery `Time` 1:00), after the easy run. For "20 s" use unit `s` |
| "hill sprints", "short hills, 8 × 10 s" | `Hill sprints` set: reps 8, length 10, unit `s`, no target, recovery `Time` 1:30 |
| "hill repeats", "6 × 90 s uphill" | `Hill repeats` set: reps 6, length 90, unit `s`, recovery `% of rep` 150 (jog down) |
| "MP", "marathon pace" | Zone `marathon`. "HMP", "half marathon pace": zone `half` |
| "race pace", "10K pace", "goal pace" | Zone `10k` (or `5k`, `half`, `marathon` for that race). Blocks of it: `Race pace` set |
| "last 5 km at MP", "finish fast", "fast finish" | `Run` Fill (zone `easy`) first, then a `Run` step `Distance` 5 km with `"target": "marathon"`. No warm-up or cool-down unless the plan has them |
| "progression run", "build from easy to MP" | One `Progression` step ending by Fill, `"target": "steady"`, `"progress_to": "marathon"` (a progression needs two zones with a **pace** definition, and `easy` has only a heart-rate cap), and say so in an assumption. That one step finishes at `progress_to` |
| "20 min at threshold", "40 min steady" | A `Run` step ending by `Time`, with the zone |
| "2 km warm-up, 2 km cool-down" | `Warm-up` and `Cool-down` steps ending by `Distance`, `km` 2. Without distances: Fill (section 5) |
| "jog recovery", "90 s rest", "walk 2 min" | Recovery `Time` (`"1:30"`); "400 m jog": `Distance` 0.4 km |
| "rest day", "off", "no running" | No plan day at all |
| "bike 1h easy", "swim 2000 m", with something to do | A ride or a swim of its own (section 3), if the person trains for that sport. Ask once if you don't know |
| "cross-train", "yoga", "walk", or a bike or swim day without detail | Leave it out of `days`, and mention it in the plan's `notes` or the neighbouring day's `note` |
| "strength", "gym", "core" | With exercises: a strength session of its own (section 3). Without: a `note` on the day |
| "race", "10K race", "time trial", "tune-up race 5K" | Workout with a `Race` set (pattern; length the race distance), day `"race": "final"` or `"tune_up"` |
| "Z1/Z2" (heart-rate zones) | `easy` zone (Z1: `recovery`). Z3: `steady`. Z4: `threshold`. Z5: `vo2` |
| "RPE 3-4", "by feel", "conversational" | Easy. RPE 6-7: `steady`/`threshold`. RPE 8-9: `vo2`/`5k` |
| Absolute paces ("4:55/km", "7:50/mile") | Never copy them. Pick the nearest zone and note it in an assumption (or ask, section 6) |
| Miles | Convert to km (1 mi = 1.609344 km), keep 3 decimals (10 mi is `16.093`), and say so once, in an assumption of the plan |
| "10-12 miles" | Take the lower end and say so in an assumption |
| "Week of 40 km" with no daily split | Ask (section 6) |

## 5. Completing incomplete workouts

Plans in PDFs are often incomplete ("VO2max: 5×1 km, 14 km total"). **You choose the structure, and the engine does the arithmetic.** Fill the gaps with these defaults, and write an `assumptions` line for each guess (section 7). The user's own defaults (section 8) override the ones below.

1. **Warm-up and cool-down.** When the total is longer than the main set, give the workout a `Warm-up` Fill (share 1) before and a `Cool-down` Fill (share 1) after: they share what is left 1:1. Never invent fixed warm-up distances.
2. **Fast finish.** "Last 5 km at MP": a `Run` Fill (easy) first, then the fixed fast `Run` step. No warm-up or cool-down.
3. **Recoveries not given**, by the main set's kind (each counts toward the total km):
   - `VO2max` (reps of 400 m to 5 min): `% of rep` 75 (the usual range is 50-90; outside it is a warning).
   - `Tempo` (threshold blocks): `Time` `"2:00"` for reps of 8 min or more, `"1:00"` for shorter ones.
   - `Hill repeats`: `% of rep` 150 (jog down).
   - `Race pace` blocks: `Time` `"2:00"`.
   - `Strides`: `Time` `"1:00"`; `Hill sprints`: `Time` `"1:30"`.
   - The recovery target is zone `recovery`. Use `skip_last_recovery: true` unless the plan says to jog after the last rep.
4. **Strides with no detail** ("add strides"): the library's `Strides` set, 6 × 100 m, after an easy run, on the days the plan names.
5. **Only a duration** ("60 min easy"): write km from the duration at an easy pace (about 6:30-7:00/km for most people), in an assumption, and use a Fill. If time vs distance matters a lot, ask.
6. **Reuse before duplicating.** Before writing a new set or workout, check the standard items in `examples/starter.alex.json` (and any library the user gave you) for one that matches. Copy it exactly (same id, same content): it imports as `same`. When only the numbers differ, keep the set and change them in the block `params` or a day's `overrides`.
7. **Pattern vs fixed.** Use a pattern set when the same session returns with different reps or lengths (strides, "N × 400 m", race distance). Use a fixed set for a session that appears once ("ladder 400-800-1200").
8. **Total km.** Every day needs a total. If the plan gives the parts but not the total, add them up (warm-up/cool-down at 1.5-2.5 km each). If it gives only weekly totals, ask.
9. **Names.** `name_pattern` is `<Short name>{extras} · {dist}`, with `{main}` for a quality day (`Intervals {main}{extras} · {dist}`). Keep it under 60 characters; make each workout's pattern distinct.
10. **The type** of a workout: `easy`, `long`, `steady`, `threshold`, `intervals`, `race_pace`, `race`. Strides on an easy run: type `easy` (the calendar shows `easy_speed` by itself).

## 6. When to ask instead of assuming

Ask when a guess could change the plan a lot or could be wrong in different ways. **Group the questions per pattern, not per workout**, and apply each answer to the whole plan. One message, a few questions, each with your proposed default.

| Situation | Example question |
|---|---|
| The main set alone is longer than the total, or leaves less than the fill minimum (1.5 km per fill) | "Four sessions are '5 × 3 km, 12 km total', which leaves no room to warm up. Drop the warm-up and cool-down, raise those days to 17 km, or cut to 3 reps?" |
| A term has two plausible meanings (tempo = threshold or marathon pace; "hard" = 5K or 10K pace; "strong" = steady or threshold) | "The plan says 'tempo' 6 times with no pace. Should I use threshold pace (about one-hour race pace) for all of them, or marathon pace?" |
| The wording matches no known workout type | "Week 3 has a 'pyramid session' with no distances. Should I use 400-800-1200-800-400 m at 5K pace, or leave it out?" |
| Time vs distance is unclear and changes the total a lot (more than about 20 %) | "The long runs are given in minutes (90, 100, 110). Should I convert at your easy pace, which I'd take as 6:45/km, into 13, 15 and 16 km?" |
| The same thing is missing across many days (the **pattern** case) | "All 8 VO2 days give no recovery. Should I use a 400 m jog for all of them?" |
| Units are unclear (miles or km) | "The plan has no units. Are the distances in miles or kilometres?" |
| Paces are absolute and don't match the user's zones | "The plan gives paces in min/mile. I'll map them to your zones (easy, marathon, threshold, 5K). Is that what you want?" |
| Days of another sport | "The plan has two bike sessions a week. Do you want them on your calendar as rides, or only as a note on the days beside them?" |
| Week totals without daily detail, or a race date and week count that don't fit | "The plan has 12 weeks but names the race in week 11. Is the last week a recovery week after the race?" |

Don't ask about things the defaults in section 5 settle (warm-up and cool-down, strides, recoveries by kind), or about things the file can carry as an `assumption` that the user can see in the preview. Once the user answers, save the answer to `ai-conversion.md` (section 8) if they agree.

## 7. `assumptions`

An `assumptions` list is a list of **short texts** on a set, workout, plan or plan day. Write **one per guess**, on the smallest item the guess belongs to (a day, else a workout or set, else the plan), in the **user's language**. Examples: `"recovery not given: 400 m jog"`, `"'tempo' taken as threshold pace"`, `"90 min easy converted to 13 km at 6:45/km"`, `"miles converted to km"`.

The import preview lists every assumption in one place (with the plan week and weekday it is about), so the user can review all the guesses before importing. Assumptions are **never stored** in the workspace after the import. Don't use them for explanations that belong in a plan's `notes` or a day's `note`.

## 8. `ai-conversion.md`: the user's own defaults

A user's answers to the questions of section 6 can be saved as **`ai-conversion.md` in their data folder** (the folder that holds `workspace.json`; Settings shows it). It is a plain Markdown file of short rules in the user's words, for example:

```
# Plan conversion defaults
- "tempo" means threshold pace.
- Unspecified VO2 recoveries: 400 m jog.
- My easy pace is about 6:45/km when a plan gives only minutes.
- Distances in plans are in miles unless stated; convert to km.
- I don't swim: leave swim days out.
```

If you can read the user's files, **read it first**: its rules override the generic defaults of section 5 and spare the user from answering the same questions again. If the user gives you answers worth keeping, offer to add them to the file (it is theirs; ask before writing it). **Never** put the file's contents into a share file, and never save it in the app's folder: it is personal. A share file must be correct without it.

## 9. A checklist for converting a plan

1. Read `ai-conversion.md` if you can reach it. Read `examples/starter.alex.json` for the standard zones, types, sets and workouts.
2. List the plan's distinct sessions. For each, find the standard workout or set that matches (section 4 and the starter file); write new ones only when nothing fits.
3. Fill the gaps with the section 5 defaults; collect the questions of section 6 and ask them in one message.
4. Write the file: top-level `format`, `schema`, `name`, `sport`; every zone and type you use, copied from the starter file; sets; workouts (a Fill in each); the plan with `week_labels`, one day per run, `race` on the final race (and tune-ups), `overrides` for numbers that change.
5. One `assumptions` line per guess.
6. Run `python -m alex.exchange check FILE.alex.json`. Fix every error and read every warning. Repeat until it prints `OK`.
7. Give the user the file, and tell them to review the assumptions in the import preview.

Common errors the check reports: a workout with no Fill step; a Fill inside a repeat; more than two Fills; a day whose Fills fall under the minimum (raise `km` or drop the warm-up); a `target` or `set` that names something not in the file; a race-anchored plan with no final race (or two); a day in a week past `weeks`; a run day with no `km`; two workouts that render the same Garmin name; recovery params that don't match the set's recovery kind; pattern params given to a set that isn't a pattern; two main sets in one workout.

## 10. Batch operations: changing a plan through the app

An AI connected to the app through `mcp_server.py` ([ai-access.md](../ai-access.md)) never edits files. It changes the open plan with a **batch**: a list of operations that the app previews as one combined change (`preview_changes`, or `POST /api/batch/preview`), shows to the user, and applies exactly as previewed (`apply_changes`, or `POST /api/batch/apply` with the preview's `preview_id` and its `etag` as `If-Match`). The applied batch is **one** change in the app ("Claude: <label>"), backed up first and undone with Ctrl+Z.

A batch is `{label, ops, strict}`. The operations run **in order**: each one sees what the ones before it did. Ids are the plan's own (`c_…` sessions, `wo_…` workouts, `set_…` sets, `plan_…` plans, `pi_…` applied plans). A new item may carry a `ref` (`"$tempo"`) that later operations of the same batch use instead of its id, which only exists once the preview has run. An import may rename what clashes with the user's items, so `import_share` names its refs by the file's ids: `"refs": {"$plan": "<the plan's id in the file>"}`.

| Group | `op` | Fields |
|---|---|---|
| Sessions | `add_session` | `date`, then `workout` + `km` (or `duration`, h:mm, for a ride, strength or open water; a pool swim takes neither) (+ `slot`, `start`, `note`, `overrides`, …) or `text`, a quick-add line of one session such as `"VO2 5x1000 12"` (for a brick add each one, then `join_sessions`) |
| | `edit_session` | `id`, `fields` (`km`, `duration`, `workout`, `note`, `slot`, `start`, `overrides`, `halfway`, `strength`, …) |
| | `move_session` | `id`, `to` (a date) or `days` |
| | `delete_session` | `id`. A leg of a multisport session: the others stay (a move takes them all) |
| | `join_sessions` | `sessions` (ids or refs, two or more of one day and one `slot`, in the order they are done), optional `name`, optional `gaps` (the planned transitions, m:ss or null, the first one after the first session): one multisport session. A session already in one brings its others |
| | `separate_sessions` | `session` (the multisport session's id, or one of its sessions): plain sessions again |
| | `shift_range` | `from`, `to`, `days`, optional `types` (workout type keys) |
| | `scale_km` | `from`, `to`, `factor` or `add_km`, optional `types`, optional `sport`; rounded to 0.5 km; without `sport` only the sports counted in km, and the answer says what was left alone |
| | `replace` | the find-and-replace request: `from`, `to` or `instance`, `find {workout, set, reps, length}`, `change {workout, set, sets, reps, length, unit, recovery_pct, halfway, strength, slot}`, `reset_own` |
| | `set_week` | `monday`, `label`, `phase`, `note`: a key left out keeps the week's value, `""` clears it |
| Library | `save_workout` / `save_set` / `save_plan` | `workout` / `set` / `plan`: the whole object (section 2). No id, or an unknown one: created. A known id: replaced (sessions keep their own changes) |
| | `delete_workout` / `delete_set` / `delete_plan` | `id`; refused while in use (`archive_plan` a plan that was applied) |
| | `archive_plan` | `id` |
| Exercises | `save_exercise` | `exercise`: `name`, `per_side`, `cue`, `garmin` (`category`, `key`: only a pair of the app's copy of Garmin's list). A known `id` changes the keys given. An `exercise` block of a saved workout, plan day or session may also name an exercise by its name: an unknown name adds it |
| Plans | `apply_plan` | `plan`, `anchor_date`, `anchor` (`race` / `start`), `day_shift` (−3…3), `on_conflict` (`add`, the default, `replace`, `skip`), `decisions` |
| | `shift_plan` | `instance`, `move_days` or `day_shift`, `decisions` |
| | `update_from_plan` | `instance`, `take_plan` (plan day ids) |
| | `remove_plan` | `instance` |
| Import | `import_share` | `file` (the share file's content), `decisions`, `refs` |

Example: add a tempo workout to the library, use it on a new session, move another session, and label the week.

```json
{
  "label": "Add a tempo run on Friday",
  "strict": true,
  "ops": [
    {"op": "save_workout", "ref": "$tempo", "workout": {"name": "Tempo 20", "type": "ga",
      "name_pattern": "Tempo 20{extras} · {dist}", "blocks": [
        {"id": "b1", "kind": "step", "type": "Warm-up", "ends": "Fill", "share": 1},
        {"id": "b2", "kind": "step", "type": "Run", "ends": "Time", "time": "20:00"},
        {"id": "b3", "kind": "step", "type": "Cool-down", "ends": "Fill", "share": 1}]}},
    {"op": "add_session", "date": "2026-11-27", "workout": "$tempo", "km": 10, "note": "steady"},
    {"op": "move_session", "id": "c_q1w2e3", "to": "2026-11-26"},
    {"op": "set_week", "monday": "2026-11-23", "label": "Build 1", "phase": "Build"}
  ]
}
```

Example: import a share file and apply its plan for a race, as one change.

```json
{
  "label": "Import the 10K plan and apply it for April 18",
  "ops": [
    {"op": "import_share", "file": {"format":"alex-share", "schema": 3, "sport": "run", "plans": []}, "refs": {}},
    {"op": "apply_plan", "plan": "plan_10k_4w", "anchor_date": "2027-04-18", "on_conflict": "add"}
  ]
}
```

(In a real import, `file` is the whole share file and `refs` names its plan, e.g. `{"$plan": "plan_10k"}`, so the next operation says `"plan": "$plan"`.)

The preview answers the combined diff (each session with its date, Garmin name and km before and after), the counts (sessions added, changed, moved, removed; library items; applied plans; week rows (label, phase, note); zones and types an import adds), the **km of every week it touches, before and after**, the problems that are **new** after the batch (not those already there) and the operations it refused, each with its index and the reason. A value of the wrong kind (a list where a text goes) refuses its own operation only. Show the user that summary before applying. With `strict` (the AI's default), any refused operation blocks the apply: fix it and preview again.

Rules the batch keeps whatever the request says:

- **No past days.** A batch never touches a date before today (nor past today + 2 years), never unfreezes a day and never catches one up. Frozen days are refused.
- **The rules of the screens.** Each operation is decided by the same code as the screen that does it (the set defaults, the nesting limit, the mandatory km, a plan still in use, a day landing on the final race day), and the store's own checks run on the result.
- **Exactly the preview.** A preview is kept 15 minutes (the last 5), for the athlete it was made for and for that day. If anything changed the plan since (the user typed in the browser, a day froze at midnight), the apply is refused: preview again and show the new summary. Never apply something the user hasn't seen.
- **Limits:** 100 operations, 1,000 written items per batch.
- **Not in a batch:** the profile (paces, FTP, heart rates, the list of sports), zones, types, settings, athletes, backups and anything Garmin. The user does those in the app.
