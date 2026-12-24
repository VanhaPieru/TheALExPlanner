# Roadmap

What is still to check, what is planned, what doesn't work yet, and what was left out on purpose. There are no dates. To help, see
[CONTRIBUTING.md](../CONTRIBUTING.md).

## Waiting for a check

Built and tested on made-up data and a fake Garmin. Someone has to try it for real.

| What | To check |
|---|---|
| Strength, bike, swim, joined sessions | The first push to a real account, then the workout on a watch. The questions, one by one: [garmin-format.md](garmin-format.md#not-verified-on-a-device) |
| A done ride, step by step | A ride from a pushed workout, with a power meter |
| A done strength session, set by set | How the watch numbers the sets, and the unit of a weight |
| *Get from Garmin*, beside the bike's FTP, and a push by an AI | Both, on a real account |
| Google calendar | The whole path on a real Google account: set it up from nothing, update, change something on each side, update again |
| Max HR log | Its limits for a sensor error, on more people's runs. They are constants at the top of `alex/sports/run_fitness.py` and `alex/hr_readings.py` |
| French | A reading by someone who runs, rides, swims or lifts in French |
| Mac | The launcher and the password store, on a recent version of macOS |

## Planned

- **A done swim, line by line.** Waits for a look at what Garmin returns for a real pool swim.
- **A done triathlon or brick, leg by leg,** when the watch records one activity. Waits for a real one.
- **Other watches.** Only Garmin works today. Other brands are planned, with no date yet.
- **More changes from Garmin.** Today the app sees a session that was moved or removed there. Next: one whose steps were edited, and one that was
  added.

## Known limits

**On the screens**

- In a plan with two sports, a long week label or tune-up name makes the rows of the grid taller.
- On a screen about 960 pixels wide, a message can cover part of a long form until it is closed or goes away.
- A past day frozen by an older version may lack its planned time, type or quality. If its workout, the paces or the name prefix changed
  since, it shows today's estimate. A session edited after a push by an older version keeps the edited distance.
- In a profile window left open since before a pace change took effect, the line on the impact of a change still compares with the old
  profile. The save itself is right.
- Some messages of the *Garmin account* tab are in English in the French version.
- There is no phone layout.

**With Garmin**

- An open-water swim can't be sent: Garmin has no such workout.
- The weights of a done strength session aren't shown, because their unit isn't confirmed.
- With *Back up Garmin first* off, nothing checks that a workout is in a backup before a push deletes it.
- In a small Garmin account where two or more workouts can never be read, each push takes a new backup.
- Two athletes with one Garmin account: *Changes on Garmin* may list the other one's sessions, for information. And a workout that the
  other plan isn't linked to any more is offered for deletion.
- Garmin can change its private interface at any time. Then sync stops until `python-garminconnect` or the app is updated. The plan
  isn't affected.

**In general**

- One computer at a time can change a plan. The other is read-only until it takes over.
- The volume chart shows the whole season, without a zoom. A race typed on the calendar has a marker only if its workout is of type Race.

## Ideas

Nobody is working on these.

- **Zones:** merge two that are nearly the same. The Profile flags them today; they are fixed by hand. Only zones with the same source should ever
  merge: one that follows a pace of the profile will move, a typed one won't.
- **Strength:** left and right as separate sets; a current load per exercise that every line follows; progress per exercise; weights as a % of
  a best lift; the muscles a workout works.
- **Bike:** a ramp step; indoor rides marked; a speed per zone; done cadence, normalized power and time in power zones.
- **Swim:** another pool for one day; a swim typed straight onto a day; a planned distance in open water; send-offs relative to the CSS; a CSS
  suggested from done swims.
- **Joined sessions:** a brick kept in the library; strength as a leg; a page for race day.
- **Activities:** a map, or "the same loop as last week". Both need a position, and the app keeps none. It would be a choice, off by default.
- **AI:** a tool for the race day form.
- Notes and week labels in *Find and replace*.

## Decided against

| What | Why |
|---|---|
| A cloud, an account, a phone app | The plan is a file on your computer |
| Training load, form and fatigue scores, or a plan that adapts itself | The app shows the plan and what was done. It doesn't judge or coach |
| Advice on race pacing | The first values of a race are a start, and the form says so |
| Reading Garmin's own coaching plans into the app | They stay in Garmin Connect. The app leaves them alone |
| Changing done activities on Garmin | Garmin Connect does it. The app then reads them again |
| Heart-rate zones for swimming | A watch reads it poorly in water, and it is lower there |
| Converting a swim from metres to yards | A 200 is a 200 in either pool |
| Cardio, HIIT, yoga, Pilates and mobility workouts | Not what the app is for |
| Controlling an indoor trainer | The device does it, once the workout has a power target |
