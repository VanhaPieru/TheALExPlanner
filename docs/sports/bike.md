# Bike

How rides work, for someone who changes `alex/sports/bike.py` or `web/sports/bike/`. What a ride becomes on Garmin is in
[garmin-format.md](../garmin-format.md#targets).

> The app has not yet pushed a ride to a real account or watch.

## Rules

1. **Percentages in the plan, watts on the device.** Zones are a percentage of the FTP, so a plan survives a new FTP. The app sends
   the watts it computed, never a percentage or a zone number.
2. **A missing value never blocks a ride.** Without an FTP, heart rate is sent. Without either, the zone's name is.
3. **A ride is sized by time or by distance**, never both.
4. Pace, race times, the halfway cut and progression are running's. A ride has none.

The **FTP** (functional threshold power) is about the power a rider can hold for an hour. The **LTHR** is the heart rate at that
effort, usually a little lower than the same person's in running.

## Data

| Key | Value | Without it |
|---|---|---|
| `profile.bike.ftp` | Watts | No power target |
| `profile.bike.hr.max`, `.lthr` | Beats per minute | The shared heart rates of the profile. The resting rate is always shared |
| `profile.bike.zone_mode` | `power` or `hr` | `power` |
| `profile.bike.speed_kmh` | Average speed, for estimates only | 28 |
| `profile.history[].bike` | `ftp`, `hr` | That change leaves the bike alone |
| `zones[].power` | `low_pct` and `high_pct` of the FTP | The zone has no power |
| `cadence` on a step or a set's segment | `low` and `high`, in rpm | No cadence |

The FTP can change from a date, like running paces ([data-model.md](../data-model.md#profile-and-dated-changes)). A ride before a first
FTP is sent by heart rate, and by power from that date.

**The FTP from a test**, in the Profile:

| Test | FTP |
|---|---|
| 20 minutes, average power | × 0.95 |
| Ramp, best minute | × 0.75. Two tests can differ by about 10 % |
| 8 minutes, average power | × 0.90. Sources give 0.90 or 0.95; the app takes the lower |

The Profile can also read the FTP that Garmin keeps ([planned-vs-done.md](../planned-vs-done.md#fitness-tools)).

## Zones

Added when the bike is first enabled. After that they are the user's own.

| Key | Name | % of FTP | % of LTHR |
|---|---|---|---|
| `bike_recovery` | Recovery | 45–55 | up to 68 |
| `bike_endurance` | Endurance | 56–75 | 69–83 |
| `bike_tempo` | Tempo | 76–90 | 84–94 |
| `bike_sweet_spot` | Sweet spot | 88–94 | 90–95 |
| `bike_threshold` | Threshold | 91–105 | 95–105 |
| `bike_vo2max` | VO2max | 106–120 | 106–115 |
| `bike_anaerobic` | Anaerobic | 121–150 | none |
| `bike_sprint` | Sprint | 150–200 | none |

The levels are Coggan's. A target needs two ends, so the app closed the open ones: 45 %, 115 % of LTHR, 150 % and 200 %. Sweet spot
isn't one of his levels; its heart rate is this app's choice. The shortest efforts have no heart rate because it lags behind them.

*Example with an FTP of 200 W:* Sweet spot is 176 to 188 W.

Sources: [Coggan's power levels](https://www.trainingpeaks.com/blog/power-training-levels/),
[FTP tests](https://www.trainingpeaks.com/blog/the-physiology-of-ftp-and-new-testing-protocols/),
[the 8-minute test](https://trainright.com/ftp-tests-how-to-perform-20-minute-8-minute-and-ramp-tests/),
[sweet spot](https://www.trainerroad.com/blog/sweet-spot-training-everything-you-need-to-know/).

## Types

Ten types are added with the zones: Recovery ride, Endurance, Long ride, Tempo, Sweet spot, Threshold, VO2max, Anaerobic, Sprints and
FTP test. All but the first three count as quality sessions. Each has a default zone, so a warm-up, a cool-down or a fill without a
target rides at Endurance (at Recovery on a recovery ride). A step of type Rest never takes it.

## Targets

**Which one is sent.** A definition can be used on a day when that day's profile has its value.

1. What the zone asks for (`mode`), else what the profile asks for.
2. If it can't be used, the other one.
3. If neither can, no target. The zone's name goes in the step's note, so the device says "Threshold" and not nothing.

A missing value is never an error. The Profile shows one warning while no bike zone at all can be sent.

**Rounding.** Watts are whole. Two ends that come out equal are sent 1 W apart. A heart rate above the maximum is lowered to it; if the
low end gets there too, the target becomes the 5 beats below the maximum. A zone whose low end is above its high end sends nothing
until it is corrected.

**Cadence** belongs to a step or a set, never to a zone. It is the second target beside the power or the heart rate, or the only one
when nothing else is sent.

**Repeats.** A repeat can hold another repeat, which over-unders need: 3 × (4 × (2 min / 1 min) + 5 min). A set with a rest between its
sets doesn't need this; it is written out flat, which every device can run. If a device can't run a repeat in a repeat, `NESTED =
False` in `bike.py` writes the outer one out. Nothing else changes.

**None after the last.** *Skip the last step on the last pass* leaves out the step a repeat ends with. When the repeat ends with a set or
another repeat, only the recovery at the end of that one is left out. When that one ends with an effort, nothing is left out and a warning
says so. The fill, the totals, the summary and Garmin all count the same steps.

## Sizes and names

- With a fill step, the session gives a duration or a distance, and one workout serves both. *Example:* 15 min warm-up, 2 × 20 min with
  5 min between, a fill, 10 min cool-down. At 1h30 the fill lasts 20 min; at 1h12 it would last 2, so the app refuses and
  names the shortest size.
- Without a fill, the steps give the time. A duration typed anyway wins for the totals.
- One average speed turns time into distance and back, at every effort. Both are estimates, shown with "~".
- `{size}` in a name is "1h15", "45 min" or "100 km". A calendar title doesn't repeat a duration that the name already has.
- A set of kind *Over-unders* is named by the user, because its lengths don't say what it is.

## What isn't stored

- No average power on the session. It is read from the activity.
- No training load, no watts per kilogram, no power curve.
- Nothing about a power meter, or indoors and outdoors: the workout is the same.

## Limits

| Case | What happens |
|---|---|
| Free riding | A step without a target. The lowest target is 1 % of the FTP |
| A target above 1000 W | Sent, with a warning: some devices may not show it |
| Longer than 24 hours or 300 km | Refused |
| A step by distance in a ride by time | Allowed; its time comes from the average speed |
| A new FTP dated today | Today's ride changes, unless it is already frozen |
| Past rides | Keep the watts they had |
| A ride and a run done back to back | Two sessions, or one [joined session](multisport.md) |

**Done rides.** Any Garmin activity whose type says cycling or biking, a virtual ride, cyclocross or e-bike counts as a ride.
Motorcycling doesn't.
