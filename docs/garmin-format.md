# Garmin's workout and activity format

What Garmin Connect's workout JSON looks like, what ALEX Planner writes in it, and what a completed activity holds.
When and why the app writes to Garmin is in [sync](sync.md).

ALEX Planner isn't made, endorsed or supported by Garmin. **Garmin publishes nothing about this format.** It was read from
workouts made on Garmin's website and from the open-source
[python-garminconnect](https://github.com/cyberjunky/python-garminconnect) library, and it can change without notice.

Each fact below comes from one of these:

- **website**: a workout built in Garmin Connect's own editor, then read back. Twelve of them, one per type, are in
  `tests/fixtures/garmin/` with every personal field removed.
- **sent**: a workout the app or a test script sent, that Garmin accepted and gave back.
- **watch**: seen on a watch.

What rests on none of them is in [Not verified on a device](#not-verified-on-a-device).

Contents: [The workout](#the-workout) · [Ids](#ids) · [Steps and repeats](#steps-and-repeats) · [Targets](#targets) ·
[Strength](#strength) · [Swim](#swim) · [Multisport](#multisport) · [Reading back](#reading-back) ·
[Activities](#activities) · [On the watch](#on-the-watch) · [Quirks](#quirks) ·
[Not verified on a device](#not-verified-on-a-device) · [The FIT format](#the-fit-format)

## The workout

`POST /workout-service/workout` creates one, `PUT` replaces one, `GET /workout-service/workout/{id}` reads one.
`GET /workout-service/workout/types` gives Garmin's own lists of ids (fixture `workout_types.json`).

A run, as the app sends it:

```json
{
  "workoutName": "ALEX · VO2 5×1000 m · 13 km",
  "description": "[ALEX:1a2b3c4d]",
  "sportType": {"sportTypeId": 1, "sportTypeKey": "running", "displayOrder": 1},
  "estimatedDurationInSecs": 4210,
  "workoutSegments": [{
    "segmentOrder": 1,
    "sportType": {"sportTypeId": 1, "sportTypeKey": "running", "displayOrder": 1},
    "workoutSteps": [
      {"type": "ExecutableStepDTO", "stepOrder": 1,
       "stepType": {"stepTypeId": 1, "stepTypeKey": "warmup", "displayOrder": 1},
       "endCondition": {"conditionTypeId": 3, "conditionTypeKey": "distance", "displayOrder": 3, "displayable": true},
       "endConditionValue": 3000.0,
       "targetType": {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone", "displayOrder": 4},
       "targetValueOne": 120.0, "targetValueTwo": 145.0}
    ]
  }]
}
```

- A workout has one **segment** per sport, so one segment unless it is multisport.
- `displayOrder` is cosmetic. Garmin gives its own back.
- The app adds the line `[ALEX:version]` at the end of the description. The version is the first 8 characters of a SHA-1
  of the whole payload. See [sync](sync.md#what-a-push-stores).
- The app cuts a description at 500 characters and a step's note at 200. The website allows 512 and 200.
- `estimatedDurationInSecs`: Garmin works it out itself only for steps that end on a time or a distance, so the app always
  sends its own.

## Ids

| Group | Values |
|---|---|
| `sportType` | running 1, cycling 2, other 3, swimming 4, strength_training 5, cardio_training 6, yoga 7, pilates 8, hiit 9, multi_sport 10, mobility 11, rucking 13 |
| `stepType` | warmup 1, cooldown 2, interval 3, recovery 4, rest 5, repeat 6, other 7, main 8 (swim) |
| `endCondition` | lap.button 1, time 2, distance 3, calories 4, power 5, heart.rate 6, iterations 7, fixed.rest 8, fixed.repetition 9, reps 10, repetition.swim.css.offset 16 |
| `targetType` | no.target 1, power.zone 2, cadence 3, heart.rate.zone 4, speed.zone 5, pace.zone 6, power.curve 16, swim.css.offset 17, swim.instruction 18 |
| `strokeType` | any_stroke 1, backstroke 2, breaststroke 3, drill 4, fly 5, free 6, individual_medley 7, mixed 8, individual_medley_by_round 9, reverse_individual_medley_by_round 10; none 0 |
| `drillType` | kick 1, pull 2, drill 3 |
| `equipmentType` | fins 1, kickboard 2, paddles 3, pull_buoy 4, snorkel 5; none 0 |
| Effort (`swim.instruction`) | recovery 1, very_easy 2, easy 3, moderate 4, hard 5, very_hard 6, all_out 7, fast 8, ascend 9, descend 10 |
| Units | meter 1 (factor 100), kilogram 8, yard 230 (factor 91.44), percent 253 |

Garmin's lists hold more (power over 3, 10 or 30 seconds, grade, resistance, velocity). The website's editor doesn't offer
them and the app doesn't use them.

## Steps and repeats

What the website's editor offers per type:

| Type | A step ends on | Targets | Second target |
|---|---|---|---|
| Run | time, distance, lap button, calories, heart rate | pace, cadence, heart rate, power | no |
| Bike | the same and power | speed, cadence, heart rate, power, % of FTP, power curve | yes, of another kind |
| Pool swim | distance, time, lap button | effort, pace, offset from the threshold pace | no |
| Strength | reps, time, calories, lap button, heart rate | none | no |

- **Values:** time in seconds, distance in metres, reps as a count. `calories`, `heart.rate` and `power` ends exist too, the
  last two with `endConditionCompare` `gt` or `lt`. The app never sends those three.
- **A repeat** is a `RepeatGroupDTO` step with `numberOfIterations` and its own `workoutSteps`. `skipLastRestStep: true` drops
  the last step of the last pass when it is a recovery or a rest.
- `stepOrder` counts every step and repeat of the workout from 1. `childStepId` is the number of the repeat, on the repeat and
  on the steps directly inside it.
- **A repeat inside a repeat** is accepted and stored (sent). The website shows it but offers no way to edit it, so the app
  never sends one for a run. A repeat that ends on time, as in a HIIT round, has `numberOfIterations: null`.

What the app writes:

| In the app | On Garmin |
|---|---|
| Warm-up, Cool-down | 1, 2 |
| Run, Ride, Swim, Interval, an exercise | interval 3 |
| Main (swim) | main 8 |
| Recovery, Rest | 4, 5 |
| A distance | `distance`, in metres, rounded to 10 m (not for swims) |
| A lap button | `lap.button` without a value (0 for swims) |
| "None after the last" | `skipLastRestStep: true` when the last step is a recovery or a rest. Otherwise the repeat has one pass less and the last pass follows it without its last step |
| Rounds, when a sport's `NESTED` constant is off | the passes written out one after the other |

## Targets

| Target | Fields |
|---|---|
| None | `targetType` no.target 1 |
| Heart rate | heart.rate.zone 4, bpm in `targetValueOne` and `targetValueTwo`, low first |
| Pace (run) | pace.zone 6, metres per second, **the fast end in `targetValueOne`**. Slow first shows the range the wrong way round in Garmin Connect |
| Power (bike) | power.zone 2, watts in `targetValueOne` and `targetValueTwo` |
| Cadence (bike) | cadence 3, rpm. Beside another target: `secondaryTargetType`, `secondaryTargetValueOne`, `secondaryTargetValueTwo` |

Also seen from the website, and never sent by the app:

- `zoneNumber` in place of values: one of the account's own zones on Garmin.
- **% of FTP:** power.zone with percents as values and `targetValueUnit` `{unitId: 253, unitKey: "percent", factor: 1.0}`. Bike
  only.
- Speed: speed.zone 5, metres per second.
- Power curve: `powerCurveDuration`, `powerCurveScale` and `powerCurveRange` on the step, without values.

## Strength

```json
{"type": "RepeatGroupDTO", "numberOfIterations": 3, "skipLastRestStep": false, "workoutSteps": [
  {"type": "ExecutableStepDTO", "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
   "endCondition": {"conditionTypeId": 10, "conditionTypeKey": "reps"}, "endConditionValue": 8.0,
   "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
   "category": "SQUAT", "exerciseName": "GOBLET_SQUAT",
   "weightValue": 16.0, "weightUnit": {"unitId": 8, "unitKey": "kilogram", "factor": 1000.0},
   "description": "slow down"},
  {"type": "ExecutableStepDTO", "stepType": {"stepTypeId": 5, "stepTypeKey": "rest"},
   "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"}, "endConditionValue": 60.0}]}
```

- **An exercise is a pair**, `category` and `exerciseName`. The same name exists in several categories.
- `category` with `exerciseName: null` is the category's general entry ("Plyo"). It is the way to send an exercise Garmin
  doesn't have, with the real name in the note (sent, watch).
- **A name Garmin doesn't know is dropped without an error:** the workout is accepted and the name comes back empty (sent). So
  the app checks the pair against Garmin's list before a push, and looks at what Garmin kept after it.
- `weightValue` is in kilograms whatever the unit's `factor` says (sent). No weight: the website writes "Body Weight".
- A warm-up or cool-down without an exercise is accepted.
- There is no distance end for strength and nothing for "each side".
- Seen from the website, never sent: `isMinReps` (*Reps+*) and `relativeWeight` (LIGHT, MODERATE, HEAVY).

Garmin's website keeps its exercise list and the names in its languages in files that need no login. They are Garmin's: the
app reads them from the user's PC when needed and keeps a copy there for 30 days. None is in this repo. The list isn't clean: a few
exercises have no English name, and some muscle names are misspelled.

## Swim

Workouts of type `swimming` are for a pool. Garmin has no open-water workout.

```json
{"type": "RepeatGroupDTO", "numberOfIterations": 10, "skipLastRestStep": true, "workoutSteps": [
  {"type": "ExecutableStepDTO", "stepType": {"stepTypeId": 8, "stepTypeKey": "main"},
   "endCondition": {"conditionTypeId": 3, "conditionTypeKey": "distance"}, "endConditionValue": 200.0,
   "preferredEndConditionUnit": {"unitId": 230, "unitKey": "yard", "factor": 91.44},
   "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
   "secondaryTargetType": {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "pace.zone"},
   "secondaryTargetValueOne": 0.9345794, "secondaryTargetValueTwo": 0.0,
   "strokeType": {"strokeTypeId": 6, "strokeTypeKey": "free"},
   "equipmentType": {"equipmentTypeId": 0, "equipmentTypeKey": null}},
  {"type": "ExecutableStepDTO", "stepType": {"stepTypeId": 5, "stepTypeKey": "rest"},
   "endCondition": {"conditionTypeId": 8, "conditionTypeKey": "fixed.rest"}, "endConditionValue": 20.0,
   "strokeType": {"strokeTypeId": 0, "strokeTypeKey": null},
   "equipmentType": {"equipmentTypeId": 0, "equipmentTypeKey": null}}]}
```

- **The pool** is on the workout: `poolLength` and `poolLengthUnit` (meter 1 or yard 230).
- **Distances are in the pool's unit:** 200 in a yard pool is 200 yards. `estimatedDistanceInMeters` is always in metres; the
  app works it out from the lines, so no rest gets in.
- **The target is in the *secondary* fields:** pace.zone 6 with one value in metres per second, swim.instruction 18 with the
  effort's id, or swim.css.offset 17 with seconds per 100. `targetType` is no.target, or `null` from the phone.
- **Efforts** *very easy* (2) and *fast* (8) are in Garmin's list but not in its editor. The app reads them and never sends
  them.
- **Drill, stroke and equipment** are three fields. A drill has a stroke too. One piece of equipment per step.
- **Rests** are `rest` steps after the swim:

| Rest | End | Value |
|---|---|---|
| A time | fixed.rest 8 | seconds |
| Send-off ("on 1:50") | fixed.repetition 9 | seconds from one start to the next (110) |
| Until the lap button | lap.button 1 | the app sends 0 |
| Around the threshold pace | repetition.swim.css.offset 16 | seconds per 100. Read, never sent. A watch that knows no threshold pace takes 2:00 per 100 m |

- **Reps** go as a repeat with `skipLastRestStep: true` and an explicit rest step after it. Garmin's editor builds the same.

## Multisport

`sportType` multi_sport 10, with **one segment per leg**. Each segment has its own `sportType` and steps. `stepOrder` and
`childStepId` count on from one segment to the next.

- `isSessionTransitionEnabled: true` makes the watch pause between legs. There is no transition step in the workout.
- The pool of a swim leg is on the workout. A workout has one pool, so all its swim legs share it. The app writes it on the
  segment as well.
- The website offers running, cycling, swimming, strength, cardio, HIIT, yoga, Pilates, mobility and other as legs. Open water
  isn't one of them.

The app makes this workout by joining the payloads each leg would have alone (`alex/multisport_garmin.py`).

## Reading back

`alex/sports/garmin_steps.py` turns any workout, the app's or Garmin's, into plain steps (`NormStep`): type, end, value,
target, note, repeats. Each sport module adds its own fields. Two workouts are the same when their plain steps are.

- Ids, orders and display fields are dropped. A pace is in seconds per km, whole, fast end first. A swim pace is per 100 m, to
  a tenth.
- Only the fields the end or the target uses are read. Garmin keeps old values: a lap-button step may still have the 1200 of
  an earlier edit.
- A step without a type and with `exerciseName: "WALK"` is a recovery. Garmin's website saves a run's *Recover* step that way.
- What the app has no word for is never guessed: an unknown end reads as "open", an unknown target as "none". For swims the
  unknown word is kept, so that a change of it is seen.
- Weights in pounds are turned into kilograms.

## Activities

Read with `python-garminconnect`, 0.5 s apart. One list call covers a range of days. Then per activity:

| Call | What the app takes |
|---|---|
| `get_activity` | the summary: times, distance, HR, power, training effect, feel and effort, Garmin's own score of the workout |
| `get_activity_laps` | the laps |
| `get_activity_details` (`maxchart` 10000, `maxpoly` 0) | nine series: time, distance, HR, speed, grade-adjusted speed, cadence, elevation, power, temperature |
| `get_activity_weather` | temperature, humidity, wind. Garmin answers in °F and mph; the app stores °C and km/h |
| `get_activity_hr_in_timezones` | time in each HR zone and the zones' limits |
| `get_activity_exercise_sets` (strength only) | the sets |

- **Which workout it came from:** `workoutId` on the list row and `metadataDTO.associatedWorkoutId` in the summary. Empty for
  an activity started without a workout.
- **Which step a lap belongs to:** `wktStepIndex` on the lap, counted over the unrolled steps. The answer meant for this
  (`get_activity_step_details`) was empty even for a structured run.
- With `maxchart` 2000 a 45-minute run comes back at one sample every 2 seconds; with 10000 at one a second.
- **The GPS track is in the series** (`directLatitude`, `directLongitude`) even when no track is asked for. The app keeps a
  fixed list of fields and drops every field about a place, a person or a device. See
  [planned vs done](planned-vs-done.md#privacy).
- **Size:** about 820 KB for the series of a 45-minute run as Garmin sends it, 70 to 90 KB as the app keeps it.
- **Strength:** the activity's type is `strength_training`, but Garmin's list only finds it under `fitness_equipment`. Each set
  has `setType` (ACTIVE or REST), `duration`, `repetitionCount`, `weight`, `wktStepIndex` and the watch's guesses of the
  exercise.
- Garmin answers 429 when asked too often. The app stops at once and never retries by itself.

## On the watch

Seen with strength workouts sent by a test script, on one watch model:

- The list cuts a workout's name after about 16 characters.
- The step list shows Garmin's exercise name, the reps and the weight or the time, and an icon when there is a note. A repeat
  is a bracket with "Repeat 2x"; a repeat inside a repeat is drawn as two brackets.
- A step starts with its own screen: the set number, Garmin's name, the count, the weight. The main screen then shows
  "REPS 0/10" and "SET 1/2" without the name.
- **The note is shown whole on a screen of its own**, one press down from the rest screen.
- A set ends with the lap button. A screen then lets the athlete correct the reps and the weight; the planned weight is
  filled in.
- The rest screen counts down and says what comes next.
- Garmin's manuals say that reps are counted from the wrist, and that leg exercises may not be counted. The screen then shows 0.
- A general entry shows the category ("Plyo") and the note.

## Quirks

- **A month of the calendar also holds about a week of its neighbours,** so an item near the end of a month comes back twice.
  Keep each id once.
- **Rest seconds counted as metres:** [users report](https://forum.intervals.icu/t/pool-swim-workouts-on-garmin-rest-time-added-to-total-distance-last-rest-in-repeat-skipped/133451)
  swim totals that include a rest's seconds. Values left on a lap-button rest
  do the same, which is why the app sends 0.
- **The last rest of a repeat** is [said to be skipped](https://forums.garmin.com/apps-software/mobile-apps-web/f/garmin-connect-web/415083/skip-last-recovery-issue-in-repeat-blocks-garmin-swim-2)
  by some watches even without `skipLastRestStep`. The explicit rest after
  the repeat doesn't depend on it.
- **Garmin's own plans** are a different thing. A cycling coach's sessions are calendar items of the type `fbtAdaptiveWorkout`
  without a workout id. A strength plan's sessions are real workouts that aren't in the library list. The app never touches
  either.
- **Workouts are found by name** as far as a person is concerned: two with the same name can exist, and Garmin doesn't mind.

## Not verified on a device

**Runs** have been pushed to a real account and done from a watch. For strength, bike, swim and multisport, the app has not yet
pushed anything to a real Garmin account or a watch. Their payloads are compared with the workouts of Garmin's website in the
tests; for strength, four workouts sent by a test script were accepted too.

| Sport | Open question | How to check |
|---|---|---|
| All three | Does Garmin accept the app's push, and does the page on its website show what was planned? | Push one throwaway session, look at it on connect.garmin.com, delete it |
| Bike | Does the device run a repeat inside a repeat, and count both levels? | A ride of 2 × (3 × (1 min / 30 s) + 2 min). If not, set `NESTED = False` in `alex/sports/bike.py` |
| Bike | Are the watts, the cadence and the note shown? Does a trainer hold the power? | The same ride, on a trainer |
| Swim | After the last rep, is there exactly one rest? | A pool swim: 200 easy, 4 × 50 with 20 s, 4 × 50 on 1:15, 2 rounds of 2 × 50 on 1:15 and 50 easy, 4 × 25 kick, 100 easy |
| Swim | Does the total on the watch include rest seconds? | The same swim should say 1100 |
| Swim | Does a send-off count down to the next start, also inside a round? | The same swim. If a round fails, set `NESTED = False` in `alex/sports/swim.py` |
| Swim | Is a rest under 15 s kept? | The same swim, with a rest of 10 s |
| Multisport | Does the watch offer the workout, show each leg's targets, and pause between legs? | A brick of two short legs, transitions on, then off |
| Multisport | What does Garmin record: one activity, one per leg, or both? Which one names the workout? | After that brick, `python dev/garmin_probe.py --type multi_sport --count 30` |
| Strength | Is the weight of a done set in grams or kilograms? | After a session with a known weight, `python dev/garmin_probe.py --type strength --count 30`, then set `GARMIN_WEIGHT_KG` in `alex/sports/strength_done.py` |

`dev/garmin_probe.py` only reads. It prints names of fields, kinds and yes or no answers, never a value of the person's.

## The FIT format

A watch gets a FIT file, which Garmin makes from the JSON. Its numbers are different: free is 6 in the JSON and 0 in FIT. Don't
mix the two. FIT can hold % of FTP and a send-off (`repetition_time`). See Garmin's
[FIT workout file](https://developer.garmin.com/fit/articles/file-types/workout.html).
