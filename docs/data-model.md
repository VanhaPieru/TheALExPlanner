# The data model

What `workspace.json` holds and the rules its schema can't express. For someone who changes the data, the engine, the
plans or an import.

- The shape: [`schema/workspace.schema.json`](schema/workspace.schema.json). It is strict: an unknown key is refused.
- The same shape in Python: the data classes in `alex/model.py`. A test compares the two.
- The checks: `alex/validate.py`. What is built from the data: `alex/engine.py`.
- Share files have a schema of their own and a guide: [exchange/README.md](exchange/README.md).

## Rules of the workspace

One file holds everything one athlete plans. It is always written the same way: keys in the schema's order,
collections sorted by id (the calendar by date, then id). Saving without a change gives the same bytes.

| Collection | Holds |
|---|---|
| `settings` | One object: the Garmin prefix and tag, rounding, units, language, week start, options |
| `profile` | One object: name, enabled sports, heart rate, run paces, race results, bike and swim values, dated changes |
| `zones`, `types` | What a step aims at; what kind of session a workout is. Identified by `key` |
| `sets`, `workouts`, `plans` | The library |
| `exercises` | The athlete's own strength exercises |
| `calendar` | The sessions |
| `calendar_weeks` | A label, phase and note typed on one week |
| `plan_instances` | Plans applied to the calendar |
| `garmin_sync`, `google_calendar` | When the last push and read were; the Google calendar in use |
| `strength_phases` | Texts of an older way to plan strength; see [Sessions, days and weeks](#sessions-days-and-weeks) |

Conventions:

- **Units.** Distances are km and paces are `m:ss` per km, whatever the user sees. A repetition's `length` is the
  exception: it is kept in its own `unit` (`m`, `km`, `mi`, `min`, `s`).
- **Times.** `m:ss` for paces, rests and steps; `h:mm` for a session's duration; `m:ss` or `h:mm:ss` for race times.
  Times of day are `HH:MM`, local.
- **Null or absent.** An older key is always written, as `null` when it is empty. A key added by a later schema is left
  out when it is empty.
- **References** use ids and keys, never names. Renaming a zone, set or workout changes nothing else.
- **Ids** are never reused. A session's is `c_` and random characters, a plan day's `pd_`, a joined session's `ms_`.
- **Errors don't block a save.** A structural error is refused. A broken rule (a day too short for its workout, say) is
  saved and shown as an issue. What can't be built can't be sent.

Settings that change how a workout is built, with their defaults: `fill_round_km` 0.5, `fill_min_km` 1.5,
`progression_stage_km` 3, `hr_cap_floor_bpm` 100, `default_pace_tolerance` 5 s, `default_pace` 6:40 per km.

## Blocks

A workout is a list of blocks. There are three kinds for a run or a ride; strength and swimming have lines of their own
([sports/strength.md](sports/strength.md), [sports/swim.md](sports/swim.md)).

| Kind | What it is |
|---|---|
| `step` | One step: a type, how it ends, a target, a note |
| `set` | A set of the library, with this workout's values for it. At most one set is the `main` one |
| `repeat` | Child blocks done `reps` times. `skip_last` leaves the last step out of the last pass; of a set or a repeat at the end, only the recovery |

A run's repeat holds steps only: no set and no other repeat. The bike and swim modules allow one repeat inside another.

Step types of a run: Warm-up, Run, Interval, Recovery, Rest, Cool-down, Progression. A step ends in one of four ways:

| `ends` | Value | |
|---|---|---|
| `Distance` | `km` | |
| `Time` | `time` | Its distance is estimated from the target's pace |
| `Lap button` | `lap_km` | An estimate; the watch waits for the button |
| `Fill` | `share` | Takes what the session's size leaves |

**Fill.** One workout serves every distance because of the fill: the user gives the session's size, the fixed blocks take
their part, and the fill steps take the rest.

- With one fill, it gets everything that is left.
- With two, the first gets `left × share1 ÷ (share1 + share2)`, rounded to `fill_round_km`. The second gets what then
  remains, so the total is exact.
- Each fill must reach the minimum: the workout's `fill_min_km`, or the settings' one. Under it, the day can't be built,
  and the message gives the size from which every size works.
- At most two fills, and none inside a repeat.
- A ride sized by time shares seconds in the same way.

*Example:* 12 km, a 2 km warm-up, 6 km of work, two fills with equal shares: 4 km are left, so 2 km each.

**Progression.** A fill step with `progress_to` goes from one zone to another, and always gets there. It is cut in
`max(1, round(km ÷ progression_stage_km))` equal stages. The centre and the tolerance of each stage are interpolated
between the two zones. It always uses the pace definitions, so both zones need one. How it reaches the second zone is in
[sports/README.md](sports/README.md#running).

**Halfway.** When it is on, the fill that contains the middle of the run is cut in two there, so the watch signals the
turning point. If the middle is within 0.1 km of the edge of a fill, the step change marks it already and nothing is cut. A
workout with a progression is never cut. The name gets ` ½` only when a cut was made.

**Recovery as a percentage.** `% of rep` gives the recovery that share of the repetition's time, rounded to 5 seconds.

A block's id starts with `b` in the library. A block added on one day has an id that starts with `d`. A day's changes name
blocks by these ids, so an id is never given to another block.

## Workouts and sets

**A pattern set** (`pattern: true`) is one repetition whose count, length and recovery are defaults. When it is added to a
workout, the server copies the defaults into the block's `params`. Changing the set later doesn't change workouts that
use it, except for what they never set.

A day can change one block's values (`overrides`). When the change names another `set`, its `params` stand alone: the
workout's own values belonged to the old set. Without `set`, they are merged with the workout's.

**Names** are built from `name_pattern`:

| Token | Gives |
|---|---|
| `{main}` | The main set, for example `VO2 5×1000 m (65% rec)` |
| `{extras}` | What that day changes in the other sets: ` + 6 strides`, ` (no strides)`. Also ` (edited)`, below |
| `{dist}` | The distance with its unit, in the user's units |
| `{size}` | The distance or the duration, whichever the session has |
| `{km}` | The distance in km, as a number |

A day whose steps or order differ from the workout's gets ` (edited)`. A pattern without `{extras}` refuses a day that has such a
change, so nearly every pattern has it. Two different workouts under one name on the calendar are an error, because
Garmin's list would show the same name twice for two things. Two versions of one workout on each side of a dated profile
change are allowed.

**Types** say what a session is for. A type has a color, a default zone for the steps without a target, and `quality`:
sessions of a quality type count in the week's total of quality sessions. `main_kinds` lets the editor propose the type for
a main set of those kinds. `speed_type` is the type the calendar shows when the day also has a set of speed work.

**What *New workout* starts from** is `settings.new_workout`, one template per sport. It is saved through
`/api/workout-template`; `PUT /api/settings` ignores it. A template that names a set that was deleted opens without that
set. One that names a missing zone opens with a step without a target. Quick add and copies don't use the template.

## Zones and types

A zone can hold several definitions of the same effort. Which ones exist depends on the sport.

**Heart rate** is a basis and two percentages. A zone without a low end is a cap: Garmin wants a range, so the low end sent
is `hr_cap_floor_bpm`.

| `basis` | bpm |
|---|---|
| `max` | `round(% × max)` |
| `hrr` | `round(rest + % × (max − rest))` |
| `lthr` | `round(% × LTHR)` |

**Pace** is a centre and a tolerance on each side, `faster` and `slower`, in seconds or in percent. The centre is one of:

- a pace of the profile (`from_profile`), with an optional `offset_s`,
- a percentage of a profile pace (`pct_of`, `pct`): 95 % of 5:00 is 4:45, so below 100 is faster,
- a fixed `pace`.

**Power** is a percentage range of the FTP ([sports/bike.md](sports/bike.md)). **CSS** and **effort** belong to swimming
([sports/swim.md](sports/swim.md)).

**What is sent** is the first of these that exists: the zone's own `mode`, the sport's mode in the profile, any
definition the zone has, nothing. A zone without a definition is allowed: it names the effort and sends no target.

**What estimates use** is the pace centre, else the zone's `assumed_pace`, else `default_pace`.

`"none"` is a reserved key: a step with that target has none, and doesn't take its type's default zone either.

Zones are referred to in the sets' segments and recoveries, the steps' `target` and `progress_to`, the types'
`default_zone`, and in the changes, added blocks and own blocks of plan days and sessions. Anything that renames, copies or
removes a zone key has to visit all of them. The order of zones on screen is worked out from their intensity; it isn't
stored.

## Profile and dated changes

The profile holds today's values. `profile.history` holds changes with a date: a planned drop of the 10K pace in March, a
new maximum heart rate from next Monday.

- A session is always built with the profile of its own date.
- A change only sets values. It can't clear one, and what it doesn't name stays as it is.
- A new change is dated today or later. There is one per date; a second one is merged into the first.
- When the date comes, the app first freezes the past days with their own values, then folds the change into the
  profile and marks it `applied`. An applied change is history: it can be deleted, not edited, and undo doesn't reach
  behind it.
- Plan days have no date, so they are shown with today's profile.
- On Garmin, a workout used on both sides of a change becomes two workouts with the same name.
- Bike changes can set the FTP and the bike's heart rates; swim changes the CSS. The pool length isn't dated.

`sources` remembers how a value was found (from Garmin, from a race result). A typed value has no source.

A profile with a race result on a day that doesn't exist isn't saved (422), and the message names the race. A file that
already holds one still opens.

When a client sends the profile without `history`, the stored one is kept. An empty list removes it.

## Sessions, days and weeks

An entry of `calendar` is one session: a date, a sport, a workout and a size. A day can hold any number of them.

- **Size** is `km` or `duration`, never both; the sport says which it takes. A run needs `km`.
- **`slot`** is `am` or `pm`, and orders the sessions of a day. **`start`** is a time for the calendar event.
  Neither is sent to Garmin.
- **A session stays linked to its workout.** Editing the workout changes every session that uses it, from today on.
- **What a session changes for itself** is kept beside the link: `overrides` (by block id), `removed`, `added` (each placed
  after a block) and `halfway`. If the order of blocks was changed, `local_blocks` holds the whole list and the session no
  longer follows the workout's blocks.
- *Revert to library workout* clears these changes. *Save this day as a new workout* moves them into a new workout and
  links the session to it.
- **`frozen`** and `frozen_snapshot` keep a past day as it was: [architecture.md](architecture.md#frozen-past-days).
  `corrected` marks a pushed past day changed after *Unfreeze*: it counts as it is, not as the watch had it. Only the app
  writes it.
- **`garmin`** is the link to what was pushed ([sync.md](sync.md#what-a-push-stores)). **`actual`** is the activity that
  was done ([planned-vs-done.md](planned-vs-done.md)).
- **`multi`** makes the session one leg of a joined session ([sports/multisport.md](sports/multisport.md)).

`custom_steps` is reserved. Nothing writes it.

**Weeks.** A session carries the label, phase and note its plan gave its week. What the user types on a week goes in
`calendar_weeks`, and wins. A note is text of at most 500 characters. In `PUT /api/weeks/{monday}`, a `note` left out stays
as it was, and a blank one is removed. In the `.ics` file and on Google, a week with a label, phase or note is an all-day
event.

**Find and replace** (`alex/find_replace.py`) takes the sessions of a date range, or of one applied plan, that use a workout
or a set, optionally only those with given repetitions or length. It can change the workout, the set or its values, the
size, the halfway cut, the strength text or the time of day.

- Frozen and past days are never changed.
- A session with block changes of its own is skipped unless the user includes it.
- A session that couldn't be built after the change is skipped, with the reason.
- It is one change, so one undo.

**The old strength labels.** Before strength workouts existed, a run could carry a `strength` key that named one of the
`strength_phases`. The data keeps both, and a session that has one still shows its text. A conversion in the Workouts view
turns the labels of coming sessions into strength sessions.

## Plans

A plan is a number of weeks and a list of days. A day has a week, a weekday, and the same content as a session. Weeks
always run from Monday to Sunday; `week_starts` changes the display only.

- **Day ids** (`pd_…`) are how everything recognises a plan day: updates, conflicts and shifts. The week and weekday can
  change.
- **Races.** A day can be the `final` race (at most one) or a `tune_up` race. Days after the final race are allowed.
- **Drafts.** A plan saved as `draft` may be incomplete. It can't be applied.
- **Archived** plans are hidden from the list. A plan in use can't be deleted.

**Applying a plan** creates a `plan_instance` and its sessions. Two ways to place it:

| `anchor` | |
|---|---|
| `race` | The final race lands on the chosen date and every other day moves by the same number of days |
| `start` | Week 1 is the week of the chosen date |

**Day shift** moves every day by −3 to +3 days, except the final race, which stays. A day that would land on the race is a
conflict: keep its original day, move it, or drop it. The answer is stored with the instance.

**A date that already has a session** is asked about: add beside it (the default), replace, skip, or move.

**After it is applied**, an instance keeps its own copy of the plan's layout and a hash of each day. *Update from plan*
compares them, so it can offer only the days that changed. A session that the user moved keeps its own shift, and a day whose session
the user deleted stays off. Shifts and updates touch the days after today only. Removing an instance takes today's session too;
it leaves the past ones and records the date.

**Save back** writes what changed on the calendar into the plan, or into a new plan. A day takes its session's sport. Only the
days it wrote, added or removed get a new hash, so *Update from plan* still offers what the plan itself changed. A new plan
made this way isn't archived, and is a draft only when a day lacks its size.

## Share files

A share file (`"format": "alex-share"`) holds zones, types, sets, workouts and plans. The format is described in
[exchange/README.md](exchange/README.md); these are the rules of an import and an export.

**Export**

- What an item needs comes along: a plan brings its workouts, their sets, their zones and types.
- The file names the lowest schema version that can hold its content, so older versions of the app can read it.
- Never in a file: the profile and its history, settings, the new-workout template, the calendar and its notes, anything
  from Garmin or Google. A plan's week notes are part of the plan and go with it, as does a swim workout's pool.

**Import**

| Status | Meaning |
|---|---|
| `add` | New |
| `same` | Already there, identical |
| `yours` | A zone or type with that key exists. The user's own is used |
| `clash` | A set, workout or plan with that id exists, with other content: rename (the default), replace or skip |

- *Replace* keeps the changes that sessions made for themselves.
- Issues are shown for the imported items only. An error blocks the import, except one caused by a value missing from the
  user's profile.
- An import is one change, so one undo.
- `python -m alex.exchange check FILE` checks a file against a made-up reference profile, so that the result doesn't depend
  on who runs it.

## Limits

| What | Limit |
|---|---|
| Session duration | 24:00 |
| One ride | 300 km |
| Day shift | −3 to +3 days |
| Week note | 500 characters |
| Workout name | A warning above 60 characters: a watch may cut it |
| Description sent to Garmin | 500 characters, the app's own mark included |
| Step note sent to Garmin | 200 characters |
| Heart-rate zone | 30 to 110 % (run), 30 to 130 % (bike) |
| Heart rate in the profile | Maximum and LTHR 60 to 250, resting 20 to 150 |
| Power zone | 1 to 300 % of the FTP |
| FTP | 50 to 600 W |
| Cadence | 30 to 200 rpm |
| CSS | 0:50 to 4:00 per 100 m; a zone is within 60 s of it |
| Pool | 10 to 100, in metres or yards |
| Joined session | 9 legs; name of 60 characters |
| Exercise name | 80 characters |
| Share file | 5 MB; a plan of 104 weeks |
| Garmin cleanup delay | 0 to 30 days (7 by default) |

## Versions

`schema` is the version of the file. The app opens an older file, saves a backup, and brings it up to date in one go. It
refuses a file from a newer version of the app.

A file with a session, a week, an applied plan or a pace change on a day that doesn't exist, such as February 30, can't be read
either. The app leaves it as it is, says where the date is, and offers the newest backup that can be read.

| Schema | Added |
|---|---|
| 2 | Plan days have ids |
| 3 | `targets` became `zones`; types got `quality`; drafts; pattern sets |
| 4 | Dated profile changes, week notes, the new-workout template, linked activities |
| 5 | Enabled sports; sessions sized by time |
| 6 | Strength: exercises, exercise lines |
| 7 | Bike: power zones, cadence |
| 8 | Swim: CSS and effort zones, swim lines, pools |
| 9 | Joined sessions |

From 4 on, each version only adds optional keys, so those steps change no data. To add a version: write
`_migrate_N_to_N+1` in `alex/model.py`, add it to `MIGRATIONS`, and update the schema file and the data classes together.
