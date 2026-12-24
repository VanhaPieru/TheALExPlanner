# Strength

How strength workouts work, for someone who changes `alex/sports/strength.py` or `web/sports/strength/`. What a line becomes on
Garmin is in [garmin-format.md](../garmin-format.md#strength).

> The app has not yet pushed a strength workout to a real account. Four workouts sent by a test script were accepted and shown on
> one watch.

## Rules

1. **The user's words come first.** The app shows the name the user typed. Garmin's name shows where it matters: in the
   picker and in the watch preview.
2. **Nothing is matched silently.** A Garmin exercise found by the app is marked *suggested* until the user saves the line.
3. **Garmin's list stays Garmin's.** The plan, share files and this repository hold only the keys of the exercises in use, never the
   list.
4. **Strength never blocks a run.** A session that can't be sent is left out of the push with its reason, and the rest goes on.
5. There is no zone, target, distance, fill or halfway cut.

## Data

### My exercises

```json
"exercises": [
  {"id": "split_squat", "name": "Split squat", "sport": "strength",
   "garmin": {"category": "LUNGE", "key": "LUNGE"},
   "per_side": true,
   "cue": "front knee over the foot"}
]
```

An exercise is made when the user types a new name in a workout. It is a list, and not a name on each line, so that the match to
Garmin is made once and corrected in one place.

- `garmin` is left out while there is no match. Without `key`, it is the category's general entry.
- `per_side` is the default for new lines. `cue` is shown with every line.
- Names are unique, ignoring case and accents.
- An exercise that a workout uses can't be deleted.

### A line

A block of kind `exercise`:

| Key | Meaning |
|---|---|
| `exercise` | The id in *My exercises* |
| `sets` | 1 when left out. Not used inside a round |
| `length`, `unit` | One set: 10 `reps`, 30 `s`, 2 `min`, 20 `m`. Left out: until the lap button |
| `per_side` | Left out: the exercise's default |
| `load` | Free text: `20 kg`, `backpack`, `bodyweight` |
| `rest` | After each set: `0:45`, `lap` or `none`. Left out: see below |
| `note` | Free text |

**A round** is the ordinary repeat block. Each line in it is one set per round, so strength never needs a repeat inside a repeat.
**Warm-up**, **Rest** and **Cool-down** are ordinary steps that end on time or on the lap button.

**Rest.** The nearest one wins: the line's, the workout's, then the setting *Rest between sets* (`settings.rest_between_sets`;
left out, until the lap button). Changing the setting changes every workout that names none, so they are sent again. The rest
also follows a line's last set, as the pause before the next exercise. The last line or round of the workout has none.

### The workout and the session

- The workout's name is its name: there is no name pattern. A day whose lines differ gets ` (edited)`.
- `duration` can be typed on the workout or on one session; the session's wins. It counts in the week and goes to Garmin.
- Without one, the app estimates: 3 seconds per rep, the time of a timed set, 30 seconds for a set that ends on the lap button or a
  distance, twice as much per side, 45 seconds for a rest until the lap button, and 30 seconds between two lines. The estimate
  is shown as the placeholder of the field.
- A day can change a line's sets, amount, load, rest, per side and note, and add or remove lines.
- Two edited sessions can end up with the same name. The first is sent; the other is left out with the reason. Saving the day as a
  new workout solves it.

## Garmin's exercise list

Garmin's website serves its list of exercises, and their names in each language, as two files. They are undocumented and need no
login. `alex/garmin_exercises.py` reads them and keeps one copy per computer, in the config folder.

- **When.** Only when a screen asks: on the first use of strength, again when the copy is over 30 days old, or with a button in the
  Profile. An AI and the tests never cause a read.
- **How.** Over HTTPS, without cookies, with a size limit, and never following a link to another host. `ALEX_PLANNER_NO_EXERCISE_FETCH`
  turns it off, for tests.
- **When it fails**, the old copy stays. Without a copy, exercises are plain names that can be matched later.
- The lists for yoga, Pilates and mobility are left out.

**Matching** (`strength_match.py`). Names are compared without case, accents and punctuation, with a few synonyms ("RDL" is a Romanian
deadlift). An equal name is suggested; otherwise the five nearest are offered. A search over the whole list is always there. Each
candidate shows its equipment, because the watch shows a name such as "Dumbbell Row".

**No match.** The user takes the nearest exercise or the category's general entry, and their own name goes in the note. A line without a
match is fine for the calendar, but its session can't be sent.

A pair that isn't in Garmin's list is refused before a push, because Garmin accepts it and then drops the exercise without saying so.
After a push, the app compares what Garmin kept and reports what it lost.

## Per side

Garmin has nothing for "each side", neither in its format nor on the watch.

- **Repetitions:** one set with the count as written, and "each side" in the note. This is how lifters write it: "3×10 each side"
  is three sets of ten. The number on the watch is a reminder; the set ends with the lap button.
- **A timed hold:** two steps, "side 1" and "side 2", without a rest between them. One countdown can't cover both.

A done set therefore records one number for both sides.

## Typed lines

*Paste lines* reads a text the way people write training notes (`strength_paste.py`). Nothing is saved before the user has seen the
result.

| Typed | Read as |
|---|---|
| `Split squat 3x8/leg 20 kg` | 3 sets of 8 per side, load 20 kg |
| `Plank 3 x 30 sec (knees down)` | 3 sets of 30 s, with the note |
| `Calf raise 2x15 + Bent-knee calf raise 2x15` | Two lines |
| `Squat, row, press 3x6` | Three lines with the same amounts |
| `Pull-up 3 x max` | 3 sets until the lap button, note "max" |
| `Step-up 3x8-10` | 3 sets of 8, note "8-10 reps" |
| `Dead bug 2 sets` | 2 sets until the lap button |

A line it can't read becomes one line with the whole text as its name, and a mark. The words are read in English and French.
