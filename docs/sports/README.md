# Sports

The app plans running, strength, cycling and swimming. The core of the code knows none of them by name. This document is
for someone who changes a sport or adds one.

Each other sport has its own page: [strength](strength.md), [bike](bike.md), [swim](swim.md). Sessions of several sports done
back to back are in [multisport](multisport.md). Running has no page: its rules are the shared ones, plus
[the few below](#running).

> Running is the only sport this app has pushed to a real Garmin account and followed on a watch. The other three, and joined
> sessions, are tested against Garmin's data format but not on a device. See
> [garmin-format.md](../garmin-format.md#not-verified-on-a-device).

## Rules for every sport

1. **A sport shows only when it is enabled.** An athlete who only runs sees no filter, tab, mark or column for the other
   sports.
2. **No sport's name outside its module**, in Python and in JavaScript. A view asks the sport's module what to show. Tests check
   both sides.
3. **Each sport counts in its own unit**: kilometres for running, hours for cycling, metres or yards for swimming. Time is the
   only total that adds across sports. There is no combined load score.
4. **The app computes, Garmin receives numbers.** A step carries its watts or its pace. It never relies on a value set on the
   watch, such as Garmin's own FTP.
5. **Same sport, same things.** A run uses zones, types and sets of running only.

**Enabled and installed.** A sport is *installed* when the app has a module for it. It is *enabled* when the athlete ticks it in
the Profile (`profile.sports`, in display order; without the key, running only).

- Enabling a sport for the first time adds its default zones and types. This is one change, with one undo.
- Disabling hides it and deletes nothing. It is refused while the sport has sessions from today on.
- Creating an item of a sport that isn't enabled is refused. An import that brings one offers to enable the sport.
- A Garmin activity is linked only to enabled sports.

Zone and type keys are unique across the workspace, so a sport's default keys carry its name (`bike_endurance`, `swim_css`).
The names on screen are free.

## The sport module

### In Python

`SportModule` in `alex/sports/base.py` is the interface. Nearly every method has a neutral default, so a sport writes only what
differs. Each one's docstring is its reference. By topic:

| Topic | Methods, for example |
|---|---|
| Size of a session | `size_kinds`, `session_fields`, `fill_use`, `fill_rules`, `max_km` |
| Vocabulary for the editors | `step_types`, `end_kinds`, `units`, `set_kinds`, `max_repeat_depth` |
| Blocks of its own | `block_kinds`, `expand_block`, `block_text`, `validate_workout` |
| Zones | `zone_modes`, `resolve_zone`, `sent_mode`, `default_zones`, `zone_rank` |
| Names and texts | `name_values`, `own_name`, `target_text`, `event_lines` |
| Estimates and totals | `estimate`, `session_seconds`, `week_total` |
| To Garmin | `garmin_sport_type`, `garmin_step_type`, `garmin_end_condition`, `garmin_target`, `garmin_step_extras`, `garmin_workout_extras` |
| Can it be sent | `garmin_blocker`, `plan_only`, `stops_the_rest`, `garmin_lost` |
| From Garmin, and past days | `normalise_garmin_steps`, `block_from_norm`, `payload_from_norm` |
| Done activities | `garmin_activity_types`, `detail_calls`, `done_rows`, `measures_distance` |
| Profile | `change_keys`, `validate_profile`, `pace_methods`, `garmin_value_call`, `fitness_tools` |
| Joined sessions | `can_be_leg`, `legs_clash`, `race_leg` |

A sport module is pure: no file, no network, no clock.

A frozen day keeps only its normalised steps. So a sport with fields of its own (a stroke, an exercise) must be able to read
them back from those steps: `step_extras_from_norm`, `block_from_norm`, `workout_from_norm`.

### In the browser

`web/sports/<sport>.js` holds what the screens do differently: words, starting values, fields, previews, a section in the
Profile. The header of `web/sports/index.js` describes every hook and its default. `web/sports/modules.js` lists the files. A
sport without a file still works, with the vocabulary that `GET /api/sports` gives.

## Adding a sport

1. `alex/sports/<sport>.py` with a `SportModule`, registered in `alex/sports/__init__.py`.
2. The sport's key in the `Sport` list of both schema files, and any new block kind or field. A new field also goes in
   `alex/model.py`, with a new schema version ([data-model.md](../data-model.md#versions)).
3. `web/sports/<sport>.js` and its line in `modules.js`.
4. Its name (`enum.sport.<key>`) and other texts in `en.json` and `fr.json`.
5. An example share file in `examples/`, and a section in [exchange/README.md](../exchange/README.md) if it has blocks of its
   own.
6. Tests. Start from `tests/fake_sport.py`, a made-up sport that shares nothing with running and goes through the whole app.
   `tests/fixtures/lines_sport.js` does the same for the browser's hooks.

If you have to add an `if` for your sport in the core or in a view, a hook is missing. Add the hook, with a default that keeps
the others as they are.

## Sizes and week totals

| Sport | Size of a session | Fill steps | Week total |
|---|---|---|---|
| Run | Distance, always | At least one | km or miles |
| Bike | Duration or distance, never both. Needed when the workout has a fill | Optional | Hours |
| Swim | None: the lines say it all. Open water: a duration | None | Metres or yards, the unit of the profile's pool |
| Strength | None. A duration can be typed, for the total | None | Hours |

- The rounding and minimum of a fill come from the sport. For a time, both are 5 minutes.
- A ride by distance still counts its estimated time in the week's hours.
- The top-level `km` of a week counts running only. Each sport also has its own entry: sessions, quality sessions, size, time,
  and the same for what was done.

## Running

`alex/sports/run.py`. Its workouts are built from steps, sets and repeats ([data-model.md](../data-model.md#blocks)).

**Time estimates.** A step that ends on time gets a distance from its zone's pace, or from the default pace without one.

**How a set is written out**

- One kind of repetition, without a rest between sets: one repeat of sets × reps.
- Several different repetitions done once each, without a rest between sets: one repeat over all of them.
- Otherwise each set is written in full, with the rest between them.
- *Skip last recovery* uses Garmin's own switch when the last step is a recovery or a rest. For another kind of step, the last
  pass is written apart without it.
- A repeat with *skip the last step on the last pass* leaves out what it ends with, a repetition too. When a repeat ends with a
  set, a ride keeps the repetition ([bike.md](bike.md#targets)).

**A repeat inside a repeat** isn't allowed: Garmin's website can't edit a run that has one.

**Progression.** It always gets to its end zone. What comes right after it on that day decides how:

- **The next step runs at the end zone's pace or faster, for a minute or more:** stage *i* of *n*, counting from 0, runs at
  `start + (end − start) × i ÷ n`. The last stage is still a little slower, and the next step is the arrival.
- **Anything else** (a cool-down, strides, a step without a pace, nothing): stage *i* runs at `start + (end − start) × i ÷ (n − 1)`, so the
  last one is at the end zone. There are at least two stages. A progression under 200 m is one step, at the end zone.

The next step's pace is its zone's pace definition, even when the zone is sent as a heart rate. The minute and the 200 m are constants
in `alex/engine.py`.

*Example, from 6:00 to 4:50 over 12 km:* 6:00, 5:42, 5:25, 5:08 before a set at 4:50; 6:00, 5:37, 5:13, 4:50 before a cool-down.

**Names of sets** are made from their content: `5×1000 m`, `2×(1200-800-800 m)`, `14+12 min`, `6×12s hills`, `13 km @ MP`. A typed
name wins.

**Types with speed.** A type can name a second type that the calendar shows when the day has strides or hill sprints: "Easy"
becomes "Easy + speed".

**Suggested paces.** From a race result, the Profile shows the same paces worked out by several methods side by side
(`alex/sports/run_paces.py`). They are suggestions; the user picks. The race-time predictor is in
[planned-vs-done.md](../planned-vs-done.md#fitness-tools).
