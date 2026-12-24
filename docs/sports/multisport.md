# Joined sessions

A brick (a ride, then a run), a triathlon, a duathlon: sessions of several sports done one after the other. This is for someone who
changes `alex/multisport.py`, `multisport_ops.py`, `multisport_garmin.py`, `race_day.py` or `web/views/legs.js`.

> The app has not yet pushed a joined session to a real account or watch, and no recorded one has been read back.

## Joined sessions

A joined session isn't a new kind of session. It is two to nine normal sessions with one optional key, `multi`, that says they belong
together and in which order. Each one is a **leg**.

So nothing else had to change: a leg has its own workout, size, edits, snapshot, weekly total and linked activity, like any session of its
sport. The price is that a brick isn't an item of the workout library. To do one again, copy it, put it in a plan, or type it in quick add.

Two sessions on one day are not a brick by themselves. A morning swim and an evening run stay two sessions, and two workouts on Garmin.

## Rules

1. **A leg is a session.** What isn't said here about a leg is what a session of its sport does.
2. The legs share **one date and one time of day**, and are numbered from 1 without a gap. The server refuses anything else.
3. Moving, copying, catching up and unfreezing take every leg. Deleting takes the one named. One leg left alone is a plain session.
4. **The app never joins sessions by itself.**
5. **A joined session never stops the push of the others.** It is left out with its reason. The one exception is a run leg that
   can't be built, which stops a push like any run.
6. A leg is a run, a ride or a swim. A sport says so with `can_be_leg()`; strength says no.

## Data

```json
[
  {"id": "c_a1", "date": "2030-05-18", "sport": "bike", "workout": "w_endurance", "duration": "1:00",
   "multi": {"id": "ms_7k2p", "leg": 1, "gap": "1:00", "name": "Saturday brick"}},
  {"id": "c_a2", "date": "2030-05-18", "sport": "run", "workout": "w_easy", "km": 5,
   "multi": {"id": "ms_7k2p", "leg": 2}}
]
```

| Key | On | Meaning | Left out |
|---|---|---|---|
| `id` | Every leg | The same on each | Required |
| `leg` | Every leg | 1 to 9 | Required |
| `gap` | All but the last | The planned transition after it | None |
| `time` | Any | The time expected for it | The session's own estimate |
| `km` | A leg that stays in the app (open water) | Its distance, 0.05 to 20 | Not shown |
| `name` | Leg 1 | The name of the whole | The legs' names, joined by " + " |
| `transitions` | Leg 1 | `false`: the watch doesn't pause between legs | It does |
| `send_rest` | Leg 1 | `true`: send the other legs when one is open water | Nothing is sent |
| `race` | Leg 1 | The race it was made as | Not made with the race form |

- When the order changes, the server moves the keys of leg 1 to the new first leg. The start time is on leg 1 too.
- `gap`, `time` and `km` are for the calendar and the race form. They never go to Garmin.
- **In a plan**, the same key is on plan days. When the plan is applied, each joined session gets the plan's `id` plus the
  instance's, so an update can recognise it. All the legs of the final race stay on race day.

**The link to Garmin.** Each leg keeps its own version and snapshot, as if it had been sent alone. Two more keys describe the whole:
`garmin.multi_hash`, its version, and `garmin.multi_name`, its name. A plain session with a `multi_hash` isn't up to date, because what
Garmin has is the joined workout it used to belong to.

**On Garmin** it is one workout, made by joining the payloads that the legs would have alone
([garmin-format.md](../garmin-format.md#multisport)). It is one row in a check and one item on Garmin's calendar.

- Joining two sessions already sent adds the joined workout and takes the two others off. Separating does the reverse.
- A workout never changes from one sport to multisport on Garmin. The other kind is uploaded as new.
- The links of all legs are written together or not at all.
- If the user moved the legs to different dates on Garmin, there is one row for the whole, and *Keep* is proposed.

**Open water.** Garmin has no open-water workout, not even as a leg. By default nothing of the whole is sent: on the day, the watch
should record the swim too, with its own triathlon activity. The user can tick *send the other legs*. One leg sent alone goes as an
ordinary workout of its sport, under the name of the whole when it has one.

**Two pools.** A Garmin workout has one pool. If two swim legs are in different pools, the whole is left out.

**On the calendar and in the `.ics` file** it is one event: the legs, plus the gaps. In the week, each leg counts in its own sport, and gaps
count nowhere.

## Race days

*Race day…* fills in a form with one row per leg, then makes the sessions in one change. The distances are in
`alex/sports/races.py`, and each one can be typed over.

| Race | Legs |
|---|---|
| Sprint triathlon | 750 m · 20 km · 5 km |
| Olympic triathlon | 1500 m · 40 km · 10 km |
| 70.3 (half) | 1.9 km · 90 km · 21.1 km |
| Full distance | 3.8 km · 180 km · 42.2 km |
| Sprint duathlon | run 5 km · bike 20 km · run 2.5 km |
| Duathlon | run 10 km · bike 40 km · run 5 km |
| Aquathlon | swim 1 km · run 5 km |

- **Workouts.** Each leg uses the workout of the last race made with the form, or a race workout that the form adds: one step,
  without a target of its own. A leg that only gets a target this way isn't marked "(edited)".
- **Targets** are the user's own zones at that date. The form starts from a zone for the swim and the bike, and leaves the run's to the
  workout, since the app can't know how someone runs after a ride. **These are starting values, not a race plan**, and the form says so.
- **Times** are each sport's own estimate. The bike's uses one average speed, which is often wrong for a race, so any time can be
  typed over. That changes the total and the event, not what is sent.
- **Transitions** start at 3:00 and 2:00, or 2:00 for an aquathlon.

The form is on a new session of the calendar and in the plan editor. "Ironman" is a brand, so the app doesn't use it.

## Actions on a group

| Action | Legs |
|---|---|
| Move, shift, a new date or time of day, a date changed on Garmin | All |
| Copy, copy of a plan's weeks | All, with a new id and no link |
| Catch up, unfreeze, freeze at midnight | All |
| Delete, from the calendar | All, after a question |
| Delete, in the editor | The open one. A small arrow offers all |
| Separate | They become plain sessions on the same day |
| Find and replace, an AI's `scale_km` | Each on its own |

Each is one undo. The rules are on the server (`with_legs` and `check_multi` in `alex/ops.py`), so every screen and an AI get the same ones.

**Quick add.** `brick 1h + 5 km` is a ride and a run. `>` joins any legs: `css swim > endurance 1h > easy 5`. In a `brick` line every `+`
separates two legs; elsewhere `+` still adds a set. A workout whose own name starts with "brick" wins.

## Limits

| Case | What happens |
|---|---|
| More than 9 legs | Refused |
| A morning session joined to an evening one | Refused. Change the time of day first |
| The same sport twice, even in a row | Allowed |
| A leg changed to a sport that can't be one | Refused: separate it first |
| One leg changed after a push | The whole workout is a new version |
| Fewer than two enabled sports that can be legs | Nothing about joined sessions is on screen. Past ones still show |
| A leg linked to an activity, then separated | Keeps its link |

**Done sessions.** If Garmin lists each leg as an activity of its own, each is linked like any session, and the two runs of a duathlon in
the order they were done. If the watch recorded one activity for the whole, the app doesn't read it leg by leg: the legs say
"Recorded as one multisport activity" and aren't called missed. The type it looks for is `WHOLE_ACTIVITY` in `alex/matching.py`, a
guess until a real one has been seen.
