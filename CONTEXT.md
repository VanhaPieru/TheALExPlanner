# Words

One word for each idea, in the code, on the screens and in the documents, and the words to avoid. The French ones are in
[docs/language-and-units.md](docs/language-and-units.md#french-words).

[Workouts](#workouts) · [Calendar](#calendar) · [Strength](#strength) · [Bike](#bike) · [Swim](#swim) · [Done](#done) ·
[Plans](#plans) · [Races](#races) · [Athletes and Garmin](#athletes-and-garmin)

## Workouts

**Workout**:
A reusable library definition of one training session: an ordered list of blocks, a type and a name pattern.
_Avoid_: template, session (for the library item)

**Block**:
One item of a workout: a step, a set or a repeat. All blocks are equal and can be reordered.

**Set**:
A reusable library pattern (VO2max intervals, strides, hill sprints) placed in a workout or a session as a block. Its
parameters (count, length, recovery) have defaults in the set and are given where it is used.

**Main set**:
The set that is the point of the workout; at most one per workout, optional. It names the workout and suggests its
type.
_Avoid_: key set, main slot

**Type**:
The kind of training a workout is (GA, Recovery, VO2max…), chosen explicitly; it sets the default zone and the colour.

**Quality type**:
A type whose sessions count as quality sessions (VO2max, threshold, long runs…); easy, general aerobic and recovery
types are not, nor are their speed variants.

**Speed variant**:
A type shown instead of its base type when a session adds a speed set (strides, hill sprints), e.g. "GA + speed".
_Avoid_: speed type

**Zone**:
A named intensity with a heart-rate definition and/or one of the sport's own (a pace for running, power for the bike),
sent to the watch by one of them.
_Avoid_: target (for the named intensity)

**Target**:
What one step sends to the watch: a heart-rate, pace or power range, or nothing. On the bike a cadence range may go with
it, or alone.

## Calendar

**Session**:
One dated, single-sport planned workout on the calendar. It may be joined to others of the same day, as a leg of a
multisport session.
_Avoid_: calendar entry, run, day (for the item)

**Multisport session**:
Two to nine sessions of one day and one time of day, joined because they are done one after the other. It has a name, a
start and an order; each session in it keeps its own sport and size, and counts in its own sport. Only the athlete joins them.
_Avoid_: combined session, triathlon (for any of them)

**Leg**:
One session of a multisport session, with its place in the order. In a plan, one plan day of it.
_Avoid_: segment (a part of a set), discipline (in English), part

**Brick**:
A multisport session of a ride, then a run.

**Race day**:
A multisport session made with the race day form: one leg per sport of the race, each with its distance, a zone and an expected
time. In a plan it can be the final race or a tune-up race.

**Transition**:
What is between two legs: the planned time from the end of one to the start of the next. It is not training time.
_Avoid_: rest, recovery, gap (on a screen)

**Enabled sport**:
A sport the athlete uses (`profile.sports`; run alone unless they tick more in Profile). An *installed* sport is one the
app knows; only an enabled one gives new items, screens and activities to link.
_Avoid_: active sport, available sport

**Session size**:
What a session is measured by, as its sport says: a distance, a duration, or nothing (strength has an optional
duration). The Fill steps share it.
_Avoid_: length (for the session), volume

**Day**:
A calendar date; it may hold any number of sessions, of any sport (a *double* when there are two).

**Time of day**:
A session's or plan day's optional AM or PM (`slot`); it orders the sessions of a day and is never sent to the watch.
_Avoid_: slot (in the UI)

**Occupied day**:
A date that already has a session of the plan day's sport when a plan is applied, shifted or updated; the plan's day
is added alongside by default, or replaces it, or is skipped or moved.

**Quality session**:
A session whose type is a quality type, whether or not its workout has a main set.

**Week label**:
A label typed for one calendar week ("Sick week", "Vacation"); it wins over the applied plan's phase for that week.

**Phase run**:
Consecutive calendar weeks with the same phase ("Marathon block"); the calendar totals each run (km, sessions,
quality sessions, time).

**Frozen session**:
A session dated before today, kept exactly as it was planned, or as the watch had it when it was pushed. It records the plan,
not what was actually done.
_Avoid_: completed, done

## Strength

**Exercise**:
One of the athlete's own exercises (*My exercises*), with its name, a cue, whether it is done per side, and the Garmin
exercise it is matched to.
_Avoid_: movement, Garmin exercise (that is the match)

**Exercise line**:
One exercise in a strength workout: sets, amount (reps, time, metres, or until the lap button), load, rest, note.
_Avoid_: step (a step is what the watch runs), set (for the line)

**Round**:
Exercise lines done one after the other and repeated; each line in it is one set per round.
_Avoid_: circuit, superset (as names in the UI)

**Left out**:
A strength session a push doesn't send, with the reason (an exercise has no Garmin exercise); the rest is sent.

## Bike

**FTP**:
Functional threshold power: the watts a rider can hold for about an hour. Power zones are percentages of it; without one,
rides are sent by heart rate.
_Avoid_: threshold (alone: it is a zone and a type), CP

**From a test**:
FTP worked out from a test's result (20 minutes, ramp, 8 minutes). *Use this FTP* saves it.

**Cadence**:
Pedal turns per minute asked of a step or a set's segment, as a range. It belongs to the step, never to the zone.

**Average speed**:
The one speed (28 km/h unless typed) that turns a ride's time into km and its km into time, in estimates only.

## Swim

**CSS**:
Critical swim speed: the pace per 100 a swimmer can hold for a long set, typed or worked out from a 400 and a 200. Swim zones are
seconds added to it.
_Avoid_: threshold pace (it is running's)

**Pool**:
The length and unit (25 m, 25 yd...) a swim is counted in. The profile has one; a workout may name its own. Changing it converts nothing:
a 200 stays a 200.

**Swim line**:
One line of a pool swim: reps, length, zone, rest, and if needed stroke, drill, equipment and note ("10×200 CSS / 20 s").

**Send-off**:
The time from one start to the next ("on 1:50"). What is left after the swim is the rest.
_Avoid_: interval (it is a kind of set), departure

**Open water**:
A swim that stays in the app: a duration and a description, never sent, as Garmin has no such workout.

## Done

**Activity**:
A completed workout the watch recorded and Garmin holds (a run, a ride, a walk). A **session** is what was planned; an
activity is what was done. Only an activity of an enabled sport can be linked, to a session of that sport.
_Avoid_: workout (the library item), run (for the record: a run is one kind of activity)

**Session link**:
The statement "this activity is that session", kept on the session (`actual`): **auto** (made by a read, by date and
sport), **manual** (chosen by the user, up to 3 days away) or **not done** (the user says it wasn't done; it is
missed and never auto-linked). A link is undoable and also allowed on a frozen session.
_Avoid_: match (for the stored state), pairing

**Extra**:
An activity of an enabled sport that no session took; it still counts in what the week has done. Unlinking an activity makes it an extra that no
read links again.

**Other**:
An activity of a sport the athlete has not enabled (a walk; a strength session while strength is off): kept as a
summary row, never linked, never counted.

**The read**:
Fetching the completed activities of a range of days from Garmin into the cache. Only on request, never on its own;
Garmin is only read, never written. It lists the whole range but gets the full activity only for the enabled sports, and
as a rule only for the last 28 days.

**Backfill**:
Fetching the full activity of older ones (*Fetch details from…*): all those still without it from a chosen day, in one go,
which can be cancelled.

**The cache**:
The athlete's local copy of what Garmin said about activities (`garmin-cache/` in the athlete's data folder: an index and
one file per activity). It is disposable: *Forget activity details* deletes the files, a read brings them back.
_Avoid_: history, archive

**Location level**:
How much of where an activity happened is kept. Only `none` is built: no coordinates, station, device or place name
reach any file; elevation, distance and Garmin's weather are kept.

## Plans

**Plan**:
A reusable multi-week template of plan days; it is never dated.
_Avoid_: block, program

**Plan day**:
One day of a plan (week and weekday) with its workout, distance and optional race role; a week and weekday may hold
several plan days.

**Draft plan**:
A plan saved while still incomplete; it can't be applied until every mandatory field is filled.

**Applied plan**:
A plan placed on dates, with its anchor and day shift; it puts sessions on the calendar.
_Avoid_: instance

## Races

**Race workout**:
A workout containing a Race set; it is about content, not about a plan.

**Final race**:
The plan day a plan is anchored on, or the legs of one multisport session (marked on the first); at most one per plan,
optional.

**Tune-up race**:
A race day inside a plan that anchors nothing and moves like any other day.

**Race result**:
A recorded race time in the profile, used to estimate paces.
_Avoid_: race (alone, for any of these four)

## Athletes and Garmin

**Athlete**:
A name for one data folder on this PC, plus that person's Garmin login on this PC; one is open at a time, and the data
folder never records it. Each athlete has a Profile screen (zones, heart rates, race results).
_Avoid_: profile (for the person: Profile is the zones and paces screen and `ws.profile`), user, account

**Garmin login** (of an athlete):
That athlete's saved Garmin session on this PC, encrypted (`<config>/garmin/<id>/garmin_login.enc`), optionally locked
with a password of its own that is asked once each time the app is started.
_Avoid_: tokens (in the UI)

**Recorded Garmin account**:
The Garmin display name the first push from a data folder went to (`garmin_sync.account`); a login into another account
can't change Garmin until the user says "use this account from now on".

**Changes on Garmin**:
Sessions the user moved or removed on Garmin (Garmin Connect or the watch) since the last push. *Check Garmin for changes*
only reads Garmin and lists them, each with *Move* / *Keep* or *Remove* / *Keep*; *Apply* takes the chosen ones into
the plan as one undoable change and never writes Garmin: a kept session goes back at the next push. The code says pull, check
and apply.
_Avoid_: pull, sync back, import (on screen)

**Push**:
Making Garmin's calendar and the app's own workouts there match the plan, for a range of dates. A **check** lists what it would
change, and always comes first.
_Avoid_: upload, sync (for this action), dry run (on screen)

**Version** (of a workout on Garmin):
A short code worked out from everything that is sent. The same version means nothing to send.
_Avoid_: hash (on screen)
