# Planned vs done

How completed activities are read from Garmin, linked to the planned sessions and compared with them, and the fitness tools that use
them. This is for someone who changes `alex/activities*.py`, `matching.py`, `planned_done.py`, `ai_activities.py`, `fitness.py` or the
*Done* section of the day editor.

The app describes what was done. It doesn't grade it. A ✓ or a gap appears only where the watch had a target.

## What is read and kept

**Nothing is read by itself.** The user clicks *Read activities* (This week, the day editor, or Sync's *Logbook* tab), or answers
the question the app asks at start when the last read is before today. An AI can ask for the same read, in *Read only* too.

- **Days.** From 3 days before the last day read completely, to today. The days before are read again because a watch may send an
  activity late. The first read goes 28 days back.
- **Garmin is right inside those days.** A changed activity is updated. One that is gone leaves the index, its details are deleted,
  and its link is cleared.
- **Every activity gets a summary row. Full details** are read for the activities of an enabled sport dated in the last 28 days.
  *Fetch details from…* gets the older ones, in one run that can be cancelled.
- **An activity edited on Garmin.** New numbers: its details are read again in the same read, whatever its day. A new name, or another
  type of the same sport: the details stay, with the new name and type.
- **Requests.** One for the list, then five per activity in full: summary, laps, time series, weather and time in heart-rate zones.
  Strength needs a sixth, its sets. There is half a second between requests.
- **Stops.** A cancel, too many requests, a lost login or three failures in a row stop the read. What was read stays, and the days that are
  incomplete don't count as read.
- **A lost list.** When `activities.json` is damaged or gone, any read covers at least the last 28 days, up to today, and says so. The
  question at start proposes that read. Older days come back with a read from an older day.
- **Account.** Links are written only when the login is the Garmin account of the open athlete's folder.

The cache is in the athlete's folder. Deleting it loses nothing that can't be read again.

| File | Holds |
|---|---|
| `garmin-cache/activities.json` | One row per activity: id, name, type, start, distance, time, heart rate, climb, the Garmin workout it came from, and whether its details are here |
| `garmin-cache/activities/<id>.json.gz` | One activity in full: summary, laps, zones, weather and series, in columns. About 70 to 90 KB for 45 minutes at one sample a second |

The time series is asked for with 10 000 points, which keeps one sample a second up to about 2 h 45. The FIT file isn't used: it needs
another library and always holds the full track.

A session holds only its link, in `actual`: the activity's id, how it was linked, its start, type, distance, time and average heart rate,
and by how many days it is off. *Forget activity details* deletes the detail files; links and summary rows stay.

## Matching

`alex/matching.py` links activities to sessions at the end of a read. It is pure: no files, no clock, no Garmin. Only an
activity whose type an enabled sport accepts can be linked. Its day is the local date of its start.

The rules, in order, over sessions without a link and activities without one:

1. **The same Garmin workout.** Garmin says which workout an activity followed. The same date first, then a day either side, since one
   workout can be on several dates.
2. **The same day and sport.** One of each: linked. Several: in order (AM, none, PM) when the counts are equal and a time of day
   is set; else the pairing with the smallest total gap, so that a 6 km and a 16 km run aren't crossed. The legs of a joined session
   get theirs in the order they were done.
3. **A day off.** An activity on a day with no open session of its sport links to one a day before or after, when its size is
   within 30 % of the plan.
4. What is left is an **extra** (an enabled sport) or **other** (any other sport).

**A session keeps its chance until its day is over.** By none of these rules does an activity take a session of a later day before that
day has passed. A run on Monday isn't Tuesday's session, even with the same Garmin workout. On Wednesday, a read links them if
nothing was done on Tuesday. The user can link them by hand at once.

A read never moves a link, and never links a session marked *Not done* or an activity the user unlinked.

**By hand.** *Change…* offers the activities of that sport within three days. *Unlink* makes the activity an extra. *Not done*
marks the session missed. Each is one undo. They work on past days too, and change nothing else of a frozen session.

**A linked session that moves** keeps its link while the activity is within three days of it. Beyond that the link is dropped.

### Status

| Status | When |
|---|---|
| Done | Linked, within 10 % of the plan or 0.5 km (0.1 km for a swim), whichever is larger |
| Short, long | Linked, under or over that |
| Missed | A past day that was read, without a link; or marked *Not done* |
| Recorded as one | A leg of a joined session that the watch recorded as one activity |
| Nothing | Today or later; or a past day that was never read |

A session without a distance is compared by time. Statuses are computed each time, never stored.

**Done on another day.** Both days say it. The session's mark names the day ("✓ Sat"), and the activity's own day has an outlined chip
("Run · 13.2 km, planned Fri") that opens the session. Totals don't change.

### Totals

Sessions count in their own week. The distance done is every activity of the sport in the week of its start, linked or not. Each
sport has its own totals. "Other" activities never count.

## Privacy

**No location is stored, at any level.** Everything kept from Garmin goes through a list of allowed fields (`alex/activities.py`),
so a new field is dropped until someone adds it.

- The latitude and longitude channels of the series are dropped. No track is ever asked for.
- Dropped as well: place names, the weather station, device names and serial numbers, user ids, photos and links.
- Garmin puts the town in an activity's name. The app takes it out before it saves the name.
- The files are on this computer only. They aren't in share files, `.ics` files or Google events.
- `settings.activity_location` exists in the schema with other values. The app reads all of them as `none`.

Start time, distance and climb together can sometimes point to a route for someone who knows the area. They are kept, because pace on
hills makes no sense without them.

**What an AI gets** is built by the app in `alex/ai_activities.py`, field by field from its own lists. The user picks a level in Settings.
A tool can ask for a stricter level, never a looser one.

| | Level 2: training only (default) | Level 3: less detail |
|---|---|---|
| Summary, laps against the steps, weather | Yes | Yes |
| Series, one row every 100 m | Yes | Yes |
| Dates | The date and the hour of the start | Day numbers and the weekday, no time |
| Names | The planned session's | None: the type and the steps only |
| Strength and swim lines | With the planned exercise or line | "line 1", "line 2" |
| Elevation | In metres | From the start, which is 0 |

Level 3 isn't anonymous. Day 0 is the first day the AI asked for, so it can work out the dates.

Never, at any level: a place, an activity's title, notes, devices, Garmin ids. An activity is `act_1`, `act_2`…: the numbers are
never used twice while the app runs, and only those of the last five lists work.

**Heart rate is health data.** At both levels it leaves the computer through the user's own AI client, under that client's terms.

## The record

`alex/planned_done.py` builds one record per session on request, from the workspace and the cache. It is never stored. The screens and
the AI view both read it. Values are metric, with the unit in the key, and paces are in seconds per km.

| Part | Holds |
|---|---|
| `session` | Date, slot, sport, status, how it was linked, days off |
| `planned` | Name, type, size, and the steps with their repeats laid out. `source` says which steps: `pushed`, `frozen` or `current` |
| `done` | The summary, zones and weather, or null |
| `steps` | For each planned step: distance, time, pace, heart rate, power, `in_target` and how far off |
| `alignment` | How the laps were placed: `steps`, `laps_only` or `none`; a sport can add its own |
| `laps` | The laps that belong to no step |
| `lines` | A sport's own rows (strength) |
| `differences` | Distance, time and pace against the plan |
| `series` | Which channels exist, and where to get them |

**The plan is what the watch had:** its name, steps, size, time and type as stored by the push, else the frozen ones, else today's. So a
session, a workout or an FTP changed later doesn't change how a past session compares. A past session the user corrected after
*Unfreeze* is the exception: it compares with the correction.

**Which lap is which step** (`align`):

1. Laps that carry Garmin's step number go to that step. Several laps of one step are added up. Which of three ways Garmin
   numbers the steps isn't confirmed, so all three are tried. The placement that contradicts the fewest laps (a rest on a work step)
   wins, then the one that skips the fewest steps. On a tie, the complete session wins. If that doesn't settle it, the laps are listed alone.
2. No lap has a number, and there are as many laps as steps: one each.
3. The plan is one step: every lap is that step's. "6 km easy" with a lap every kilometre is one row.
4. Else the laps are listed on their own, with a sentence saying so. The app doesn't guess.

`in_target` uses the step's range and adds no tolerance. A heart rate to "stay under" has no low end: the one Garmin gets
(`hr_cap_floor_bpm`) is there because Garmin wants a range, and a step under it is in target. A missing value hides its column; it is
never shown as 0.

**The routes.** `GET /api/calendar/{id}/planned-vs-done` gives one record, and `GET /api/planned-vs-done?from&to` a range with its weeks and
extras. The series has its own route, `GET /api/activities/{id}/series?channels=hr,speed&every=5`, averaged over that many seconds.

## Screens

- **Calendar and This week:** a mark on each past session: ✓, ↓, ↑ or ✕, with a tooltip such as "Done: 13.2 km of 13 km". An extra has
  a dashed chip. Other activities have a small grey one, when *Show other activities* is on.
- **Day editor, *Done*:** the headline, a planned/done/difference table, the step table, and a chart. The buttons are *Change…*,
  *Unlink*, *Not done* and *Fetch details*.
- **Week lines and the volume chart:** planned and done, per sport.
- **Sync, *Logbook* tab:** the last read, reading again from a date, fetching older details, and *Forget activity details*.

## Done per sport

The core names no sport. A sport module says which Garmin types it accepts, which extra request it needs (`detail_calls`), whether power
is judged (`judges_power`), and can give its own rows (`done_rows`).

### Bike

The step table has a **Power** column: the lap's average watts, weighted by time when a step has several laps. A power target is judged by
watts, and the gap is to the nearest end ("−8 W"). Without a power meter there is no column and nothing is judged. Watts
at 0 for a whole ride count as no power meter. A heart-rate target is judged in bpm.

The chart shows power as a 30-second average, because watts jump every second, with heart rate. Steps are placed by elapsed time, so
a stop doesn't shift them. Coasting downhill lowers the average of a long step, and the help says so.

### Strength

One row per exercise line, not per set: 3 × 8 planned, "8 / 8 / 6" done, "3 of 3". It is never judged.

- "—" is a set whose reps the watch didn't count. It records 0 for those.
- Sets go to lines by the step number, round by round. If that doesn't fit the plan, each set is listed on its own.
- The watch's guess of the exercise is neither kept nor shown. Sets without a planned step are in *Other sets*.
- **Weights aren't shown.** The watch records them, but the unit isn't confirmed, so `GARMIN_WEIGHT_KG` in
  `alex/sports/strength_done.py` is unset. Setting it turns them on.
- "Each side": reps are as recorded. The app can't know whether the watch counted one side or both.

An activity read before its sets were asked for says so, with *Fetch details*.

### Swim

A swim shows its headline and its laps. Comparing it line by line isn't built: the app needs to see how Garmin returns a real pool swim
first. Rests, drills and the pool the watch was set to are what isn't known.

### Multisport

Each leg is linked like any session. When the watch recorded one activity for the whole, its legs say "Recorded as one multisport
activity" instead of "Missed", and their own numbers aren't shown
([sports/multisport.md](sports/multisport.md#limits)).

## Fitness tools

Three tools on the Profile screen. None of them changes anything without a click, and each change is one undo that records where the
value came from. The first two make no Garmin request: they read the cache.

### Max HR log

*Max HR seen…* for running and *Max HR log…* for the bike. One row per activity of the last 12 months, 8 weeks, or all of them:
Garmin's own maximum, and the **held peak**, the highest heart rate held for 5 seconds.

Wrist readings can jump, or lock on to the step rate. The first check that fires is shown on the row. The limits are constants in
`alex/hr_readings.py` and `alex/sports/run_fitness.py`.

| Check | When | Sport |
|---|---|---|
| Jump | The peak follows a rise of 20 bpm or more in 5 s; for a run, without a matching change of speed | Both |
| Short | The maximum is 6 bpm or more above the held peak | Both |
| Cadence | For a minute, the heart rate is within 3 of the steps per minute | Run |
| Early | The peak is in the first 8 minutes, at an easy pace | Run |
| Above | 8 bpm or more above the profile's max, on an easy day | Both |

- Garmin gives a run's cadence per foot. When its median is under 120, the app doubles it before the cadence check.
- What is offered is always the held peak, never the raw maximum. A row with a jump, cadence or early flag offers nothing.
- The user can mark a row *Real* or *Not real*. Marks are kept in the workspace, so they outlive the cache.
- **The app never proposes a lower max.** If nothing comes within 3 bpm of the profile's, it says so.
- *Use as max HR* applies from today or from a later date. Past days don't change.
- **The bike has its own log**, of rides only, and writes the bike's own max. Many riders' max on the bike is lower than when
  running. If the bike has no max of its own and a ride's highest is lower than the shared one, the app says it and has no button.
- An activity without details isn't checked, and the row says so. Garmin's *Smart* recording, with a sample every few seconds, is
  allowed for: a held peak needs two samples.

### Race-time predictor

*Predict race times…*, for running. It starts from an **effort** and gives the equal times from the mile to the marathon.

**Efforts** come from the last 12 months: races typed in the profile, race activities, long laps at a standard distance (time trials), and
the fastest mile, 3K, 5K and 10K inside hard runs. The one used is the best race or time trial of the last 8 weeks, else the newest. A
stretch of a training run is never picked by itself, because it is usually slower than race form. The user can tick another, or two to
average.

- A race activity within 5 % of the race's distance counts as that distance in its finish time, since GPS is a little off on a measured
  course. If it is longer, with a warm-up recorded, the fastest stretch is used.
- A step faster than 10 m/s between two samples is a GPS jump and is dropped.
- A leg of a multisport race is no effort. Its heart rate still counts in the max HR log.
- **A result nobody can have run isn't used:** faster than 2:10 per km from 1 km up, faster than 1:30 per km under 1 km, or slower than
  30:00 per km. "3:45" typed for a marathon is 3 min 45 s. The profile keeps such a race with a warning, and the paces it suggests leave it
  out too. A typed effort or goal with such a time is refused. A race that is possible but outside 2:30 to 10:00 per km gets a
  warning and is used.

**Formulas.** The prediction is Daniels' (VDOT), because the training paces the app suggests come from the same number. The two others
are shown beside it.

| Formula | Form |
|---|---|
| Daniels and Gilbert | VDOT from the effort's speed and time, then the time with the same VDOT at the other distance |
| Riegel | T2 = T1 × (D2 / D1)^1.06 |
| Cameron | T2 = T1 × (D2 / D1) × a(D1) / a(D2), with a(d) = 13.49681 − 0.000030363 d + 835.7114 / d^0.7905, d in metres |

**The range** is the lowest and highest of the three, then 1 % wider for each doubling of the distance, 1 % for an effort inside a run, and
1 % for one older than 8 weeks. For a marathon from an effort shorter than a half, the slow end uses Riegel with 1.08, and a note
says that most runners are slower than these formulas. No probability is given: the studies don't support one.

*Goal check* gives the equal times for a goal ("a 23:00 5K is a 13:22 3K"). Its distance is that of the next final race of the plans on the
calendar, unless another is typed. Only a race of the same sport counts, never a leg of a multisport race. *Use for paces…* opens the pace comparison with that effort.
*Add to recent races* saves a race or a time trial in the profile.

### FTP from Garmin

*Get from Garmin* beside the bike's FTP makes one request, when clicked. It shows Garmin's number beside the profile's, and saves it only
on a second click, with the day it was read. A number outside 50 to 600 W is refused. The app can't tell whether Garmin worked it out or
the user typed it. Garmin's power zones aren't copied, and nothing is written to Garmin.

## Sources

- Riegel, P. S. (1981). Athletic records and human endurance. *American Scientist* 69(3): 285–290.
- Daniels, J., Gilbert, J. (1979). *Oxygen Power: Performance Tables for Distance Runners.* Speed is in metres a minute and time in
  minutes. Some websites give other units, which is wrong. The code is within 9 s of the published table, from 5K to the marathon.
- Cameron's formula: <https://runbundle.com/tools/race-predictors/general-race-predictors>. Its middle term prints D1 where it means d.
- Vickers, A. J., Vertosick, E. A. (2016). An empirical study of race times in recreational endurance runners. *BMC Sports Science,
  Medicine and Rehabilitation* 8:26. <https://pmc.ncbi.nlm.nih.gov/articles/PMC5000509/>. Riegel holds up to the half; its marathon
  is about 10 minutes too fast for the median runner.
- Tanaka, H., Monahan, K. D., Seals, D. R. (2001). Age-predicted maximal heart rate revisited. *J Am Coll Cardiol* 37(1): 153–156.
  <https://pubmed.ncbi.nlm.nih.gov/11153730/>. About ±10 bpm for one person, so the app never offers an age formula.
- Wrist heart rate against a chest strap or ECG: <https://pubmed.ncbi.nlm.nih.gov/29135785/>,
  <https://pmc.ncbi.nlm.nih.gov/articles/PMC7458324>.
