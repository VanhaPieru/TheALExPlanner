# Swim

How swims work, for someone who changes `alex/sports/swim.py`, `swim_lines.py` or `web/sports/swim/`. What a line becomes on Garmin is in
[garmin-format.md](../garmin-format.md#swim).

> The app has not yet pushed a swim to a real account or watch.

## Rules

1. **A swim is written the way a coach writes it:** a list of lines, such as "10×200 CSS / 20 s". There is no library of swim sets,
   because a line already is one.
2. **A line is never converted.** 200 typed is 200 sent, in the unit of the workout's pool.
3. **The unit is always shown** where a number could be read two ways: "2600 yd", "1:38 /100 yd".
4. **A missing threshold pace never blocks** a swim, a save or a push.
5. **Warnings advise, errors stop.** Only what can't be built is an error.

## Data

A block of kind `swim`:

| Key | Values | Left out |
|---|---|---|
| `type` | `Warm-up`, `Swim`, `Main`, `Cool-down` | `Swim` |
| `reps` | 1 to 99 | 1 |
| `length` | A distance up to 10,000, or a time up to 180 minutes | Until the lap button |
| `unit` | `s` or `min` | A distance, in the pool's unit |
| `stroke` | `free`, `back`, `breast`, `fly`, `im`, `mixed`, `any` | `free` |
| `drill` | `kick`, `pull`, `drill`, `none` | None |
| `equipment` | `fins`, `kickboard`, `paddles`, `pull_buoy`, `snorkel`, `none` | None |
| `target` | A swim zone, or `none` | The type's default zone, if it has one |
| `rest` | See [Rest](#rest) | |
| `after` | The rest after the last repetition, in the same forms | |
| `note` | Text | |

- `unit` never says `m` or `yd`. A line that named its own unit could disagree with its pool.
- Garmin takes one piece of equipment per step. A second one goes in the note.
- A day can change a line's value but not clear it. That is why `none` and `any` are values.

**A round** is the ordinary repeat block, holding lines and rests. A line with repetitions inside a round is a repeat inside a repeat; a
round inside a round is an error. As for the bike, `NESTED = False` in `swim.py` writes rounds out if a watch can't run them.

**A rest on its own** is an ordinary step of type Rest. It is the only plain step a swim has. The pause between rounds is such a step at
the end of the round, with `skip_last`.

## Rest

Four forms: a time (`0:20`), a send-off (`@1:50`: leave every 1:50), the lap button (`lap`), or `none`.

| Line | After each repetition | After the last one |
|---|---|---|
| `10×200` | Lap button | Lap button |
| `10×200 / 20 s` | 20 s | Lap button |
| `10×100 on 1:50` | Leave every 1:50 | Lap button |
| `400 easy` | | Lap button |
| `400 easy / 1:00` | | 1:00 |
| With `after` | As above | What `after` says |
| In a round, several repetitions | As above | The same as between them |
| In a round, one repetition | | None, unless given |
| The workout's last line | As above | Nothing |

A send-off needs a length. One that leaves less than 5 seconds, or is shorter than the swim, gives a warning, but only when there is a
threshold pace to judge it by.

## Zones

A swim zone is a number of seconds beside the threshold pace (`css.offset_s`, per 100 of the profile pool's unit, plus is slower), an
effort word (`effort`), or both.

| Key | Name | Offset | Effort | Sent |
|---|---|---|---|---|
| `swim_recovery` | Recovery | +20 | recovery | effort |
| `swim_easy` | Easy | +12 | easy | effort |
| `swim_endurance` | Endurance | +5 | moderate | pace |
| `swim_css` | CSS | 0 | hard | pace |
| `swim_fast` | Fast | −3 | very hard | pace |
| `swim_sprint` | Sprint | −15 | all out | effort |

There is no standard set of swim zones, so **the offsets are this app's choice**.

The five default types (Technique, Swim endurance, CSS, Swim speed, Open water) have no default zone. Most warm-up and drill lines have
no target, and a silent one would send a pace nobody asked for.

## Threshold pace

The critical swim speed (CSS) is the pace a swimmer can hold for about 1500 m.

- **From a test:** `(400 time − 200 time) ÷ 2`. *Example:* 6:30 and 3:00 give 1:45 per 100. Both times are in the profile pool's unit.
  Only the result is stored, with the date.
- It is stored per 100 m and shown per 100 of the pool's unit. A pace typed in yards comes back exactly.
- It can change from a date, like running paces.

**Without a CSS**, a zone with an effort sends the effort. A zone with only an offset sends no target, and its name goes in the note.
Estimates use 2:00 per 100 m. The Profile shows one warning.

Sources: [the CSS test](https://www.trainingpeaks.com/blog/how-to-use-critical-swim-speed-training/),
[how swim sets are written](https://www.usms.org/workout-library/glossary-of-swimming-terms).

**Estimates.** A line takes its length at its zone's pace, also when the effort is what is sent. A line without a pace takes CSS + 10 s
per 100. A swim or a rest until the lap button counts as 30 seconds. With a send-off, each repetition but the last takes the send-off, or
the swim if it is longer. Drills and equipment don't change the pace.

## Pools

- The pool is the workout's own, else the profile's, else 25 m. It can be 25 m, 50 m, 25 yd, or any length from 10 to 100.
- The profile's pool isn't dated. Changing it applies at once to coming swims without a pool of their own.
- From metres to yards, 200 stays 200. To a coach, 10×200 m and 10×200 yd are the same workout, and 218.7 yd can't be swum. The app says
  what happened: "Lengths are now yards".
- A length that isn't a whole number of pool lengths gives a warning.
- A workout's total is in its own pool's unit. A week's total is in the profile pool's unit.
- A done swim keeps its distance to four decimals of a kilometre. With two, 2600 yd would come back as 2603.
- In a share file, a workout carries its pool. On import it is dropped if it is the reader's own.

## Names and typed lines

**Names.** The usual pattern is `{main}{extras} · {dist}`: "CSS 10×200 · 2600 m". The main line is the longest one of type Main, else of
type Swim. A line in a round is named with its round: "3×(4×50 + 100)".

**Typed lines.** One reader (`swim_lines.py`) serves the box, *Paste lines* and the AI, in English and French. After the length, the parts
can come in any order.

| Part | Examples |
|---|---|
| Length | `10x200`, `400`, `10 min`, `6x30s` |
| Send-off | `@1:50`, `on 1:50`, `départ 1:50` |
| Fixed rest | `/ 20 s`, `15 s rest`, `r15`, `repos 15 s` |
| Rest after the last one | `then 1:00`, `then lap`, `puis 1:00` |
| Zone | Its name, `CSS+5`, an effort word |
| Stroke, drill, equipment | `back`, `kick`, `w/ board`, `dos`, `battements`, `planche` |
| Type | `WU`, `main`, `CD`, `échauffement` |
| Note | Text in brackets; `descend 1-4`, `build…` |
| Round | `3x(4x50 on 1:00 + 100 easy) / 1:00` |
| Several lines | `+`, or a new line |

Three principles decide the hard cases:

- **Better to refuse than to misread.** Words with two meanings are refused with a message that shows how to write each one. "Rest 30"
  could be a pause of 30 seconds or an easy swim. `1 500` is refused; `1 000` is 1000.
- **What isn't understood is never dropped.** The line stays in the box, with the unread words named.
- **A zone's name wins** over another meaning of the same word.

`CSS+7` needs a zone with exactly that offset; if there is none, the app offers to add it. A pace such as "1:45/100" isn't read: paces come
from zones. A typed unit that isn't the pool's stops the line.

`tests/fixtures/swim_lines.txt` lists over 450 lines and what each one gives. Add a line there when you change the reader.

## Open water

Garmin has no open-water workout, so an open-water swim stays in the app.

- `open_water: true` on the workout. It has a duration (5 minutes to 9:59) and a description, and no lines.
- It is on the calendar and in the week's sessions and time, not in its metres.
- It is never sent and never an error. The Sync screen says how many swims stay in the app.
- If a swim that was already on Garmin becomes open water, the next push removes it there.
- Turning open water off clears the duration of its coming sessions, since a pool swim has none.

**Done swims.** Every Garmin activity whose type contains `swimming` counts, in a pool or not. A done pool swim is compared with its plan by
distance, an open-water one by time.
