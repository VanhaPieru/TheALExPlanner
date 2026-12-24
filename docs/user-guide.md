# User guide

What each screen does. To install the app, see the [README](../README.md). To connect it to Garmin or to Google Calendar, see
[garmin-and-google.md](garmin-and-google.md).

- [Start and the data folder](#start-and-the-data-folder)
- [Calendar](#calendar)
- [Quick add](#quick-add)
- [Workouts and sets](#workouts-and-sets)
- [Plans](#plans)
- [Strength, bike, swim](#strength-bike-swim)
- [Multisport and race day](#multisport-and-race-day)
- [Profile](#profile)
- [Planned vs done and fitness tools](#planned-vs-done-and-fitness-tools)
- [Print and .ics](#print-and-ics)
- [Settings, units and language](#settings-units-and-language)
- [Saving, undo and backups](#saving-undo-and-backups)
- [Athletes and a second PC](#athletes-and-a-second-pc)
- [Command line](#command-line)

## Start and the data folder

Double-click `Start ALEX Planner.bat` on Windows, or `start.command` on a Mac. The browser opens on your calendar. Close the app's window
to stop it. Starting it a second time opens the browser on the copy that is already running.

**The first time**, a setup page asks for your name and a **data folder**, outside the app's folder. Then a few steps, each of which
can be skipped and done later:

1. **Units**, **sports**, and what to **start from**: the examples (a running library and a plan, "10K in 8 weeks"), a file someone
   shared with you, or empty.
2. **Your paces**, from a recent race. Shared workouts run at *your* paces, so this one matters.
3. **Garmin:** log in, or plan without it.

**The data folder is your plan.** It holds `workspace.json` (everything you entered), `backups/`, `exports/`, `garmin-backups/` and
`garmin-cache/` (activities read from Garmin). Don't edit `workspace.json` by hand while the app is open. It can be in OneDrive or a
similar folder, if you open it on one computer at a time.

**The address** is `http://127.0.0.1:8000`, or the next free port up to 8019; the window shows it. The app answers on your own computer only.

**The launcher** makes a private Python environment outside the app's folder the first time (`%LOCALAPPDATA%\ALEX Planner\venv`,
or `~/Library/Application Support/ALEX Planner/venv`). `ALEX_PLANNER_VENV` puts it somewhere else.

**Options**, typed after the launcher in a terminal, or after `python app.py`:

| Option | Does |
|---|---|
| `--no-browser` | Doesn't open the browser |
| `--port 8123` | Uses that port only, and doesn't start if it is taken |
| `--athlete NAME` | Opens that athlete for this run |
| `--data-folder PATH` | Opens that folder for this run. If it is no athlete's on this computer, Garmin is off |

## Calendar

A month or a week of sessions, with a line of totals per week. Three things are above it: **This week** (today's steps in full, the week, and
where Garmin stands), the **volume chart** (one bar per week, by type of workout, with phases and races), and the sidebar with your plans
and workouts to drag onto a day.

| To | Do |
|---|---|
| Edit a session | Click it. *Save* or *Cancel* |
| Add one | Click an empty part of a day, or press `Q` |
| Add a second one that day | *+ Add session* in the editor. *Time of day* (morning, evening) puts them in order |
| Move, copy | Drag; Ctrl-drag |
| Select several | Ctrl-click or Shift-click. Then `Alt`+arrows, `Ctrl+C`, `Ctrl+V`, `Delete` |

- **A change to one day** stays on that day: another number of reps, a set left out or added, another target. The session is then marked
  "(edited)". The workout in the library doesn't change.
- **A session's own start time** is for exports and Google Calendar; Settings has one for each weekday, and keeps the one it had when what you
  type isn't a time. *Time of day* isn't sent to Garmin.
- **The week dialog** sets a label, a phase and a note, which win over what a plan says for that week. The *Phases* panel totals each phase.
- **Applied plans** are in the sidebar. Click one to shift it, move it, update it from its plan, save it back, or remove its
  future days.
- **Find and replace…** changes a workout or a set on many days at once: "every tempo from June on becomes 3×10 min". It lists each day
  before and after, and changes only the rows you tick, as one undo.
- **A dot** marks a session that isn't on Garmin yet, or changed since.

**Past days are frozen.** A session keeps what it was on its day, even if you later change the workout or your paces. You can still
change its note. *Unfreeze to edit* opens the rest until midnight. What you correct
then counts, in planned vs done too, and Garmin keeps what was sent. If you correct nothing, a session that was sent shows again what the
watch had.
A session you missed can be dragged to today or later: it becomes a normal session again.

## Quick add

The first line of the day editor takes a session as you would say it. Under it, you see what was understood. **Enter** fills the
editor, and nothing is saved before *Save*. Suggestions come from your own workouts.

```
<workout or type> [<set>] <total> [+ <set>] [- <set>] [NN%] [am|pm]
```

The names in these examples are those of someone's library: a workout "VO2", a type "GA".

| Typed | Gives |
|---|---|
| `GA 10` | The only workout of type GA, 10 km |
| `VO2 6x800 13` | VO2, 13 km, with 6×800 m as its main set |
| `VO2 5x3min 13` | The same with 5×3 min |
| `VO2 13 80%` | A recovery of 80 % of each rep |
| `VO2 Ladder 14` | The set "Ladder" as the main set |
| `MP 16km 26` | 26 km, of which 16 km at marathon pace |
| `GA 10 + 6 strides` | With 6 strides added before the cool-down |
| `VO2 13 - strides` | Without its strides |
| `GA 10 pm` | In the evening |
| `Long pro 18`, `lp 18` | The start of a name, or its initials |
| `14` | The workout already in the editor, 14 km |

- Capitals, spaces and `x`, `×` or `*` make no difference. `13,5` is 13.5.
- A number alone is the total. With two distances, the one that has a unit is the set's: `MP 26 16km` works too.
- A set of the same kind as one that is already in the workout changes it instead of adding another.
- A bare number is in your unit, km or miles. `10k` and `6mi` always mean what they say.
- For a ride, type a time: `endurance 1h30`. For a swim, the workout's name is enough.

**It never guesses.** When two workouts fit, or two numbers could both be the total, it asks which one. When a word isn't one of yours, it
says so, and suggests the nearest. Enter does nothing until the line is clear.

**Several sports in one line**, for someone with two of run, bike and swim:

| Typed | Gives |
|---|---|
| `brick 1h + 5 km` | A ride, then a run, joined |
| `css swim > endurance 1h > easy 5` | Three legs. `>` separates them |

A size alone (`1h`) takes the workout you use most in your joined sessions. These work for a new session only.

## Workouts and sets

**A workout** is a list of blocks: a warm-up, steps, sets, a cool-down. **A set** is a group of repeats you use in several workouts,
such as 5×1000 m, with its recovery. Change the set and every workout that uses it follows.

- A **fill** step takes what is left of the day's distance. "10 km with 6 strides" works out the easy part by itself, for any total.
- A **progression** speeds up from one zone to another. It always gets you to its target pace. If the next step already runs at that pace or
  faster for a minute or more, it leads up to it. Otherwise its last stage is at the target.
- A set can be a **pattern**: its reps and length can then be changed on one day.
- The builder shows the result while you type, and what each step sends to the watch.
- Before a change is saved, it lists the days that it changes. Past days don't change.
- **New workout template**, above the library, is what *New workout* starts from.
- The name on the watch comes from the name pattern. `{dist}` is the day's distance with its unit.
- **Types**, under the library, give workouts their colour and their usual zone.

Changes are a draft, marked *Unsaved changes*, until *Save*. What you type while a save is on its way stays in the draft.

## Plans

A plan is a grid of weeks and weekdays, without dates. Build one here, make one from weeks of the calendar (*From calendar…*), or get one
from someone.

**Apply** puts it on the calendar, from a race date or a start date. A day shift of −3 to +3 days moves the training days, not the
race. When a day already has a session, you choose: add beside it, replace it, skip, or another day. It is one undo. Its button
stays off until the preview shows your last choices, as in every dialog with a preview.

**After that, the plan and the calendar are separate.** Two dialogs bring them together, and both list each difference first:

| | Does |
|---|---|
| *Update the calendar…* | Brings the plan's changes to the days after today. Sessions you edited keep your edit, unless you pick the plan's |
| *Save back…* | Writes what you changed on the calendar into the plan |

*Copy a past block to a new race…* takes weeks you did, asks which day was the race and when the new one is, and opens the
same *Apply* dialog.

**Sharing.** *Share…* on a workout, a set or a plan makes a file `name.alex.json`. It holds those items and the zones and types they
use, and never your profile, your calendar or your Garmin data. *Import share file…* shows what a file adds and at what paces, and is one undo. An AI can
turn a plan from a book or a PDF into such a file: see [exchange/README.md](exchange/README.md).

## Strength, bike, swim

Tick your sports in **Profile › Sports**. Without them, the app is about running only. Unticking one hides it and deletes nothing. With
two or more, the Workouts, Sets and Profile screens get tabs, and the calendar a filter.

> For bike, swim, strength and joined sessions, the app has not yet sent a workout to a real Garmin account or watch.

**Strength.** A workout is a list of exercises: sets, reps or time, load, rest, per side or not. Its size is a time. *Paste lines*
reads lines such as `Step-up 3x8/leg backpack` or `A 2x15 + B 2x15`. Each exercise is matched to one of Garmin's, so that the watch
shows its picture. The app suggests it and you confirm it once.

**Bike.** Zones are a share of your **FTP** or of your heart rate, or both. *From a test…* works the FTP out from a 20-minute, 8-minute or
ramp test. *Send zones as* chooses watts or heart rate, and one zone can have its own choice. A session has a time or a distance; your average speed gives
the other one.

**Swim.** You type a workout as you would write it on a card:

```
400 easy
8 x 50 drill, rest 0:20
10 x 100 css, rest 0:15
4 x 50 fast, on 1:10
```

Zones are a pace added to your **CSS**, the pace you could hold for a long time. *From a test…* works it out from a 400 and a 200. Your pool
is in metres or yards, and a 200 stays a 200. An open-water swim has a time only and stays in the app, because Garmin has no such workout.

## Multisport and race day

*Join with…* in the day editor joins two sessions of a day, a ride and a run for example, into one. *Separate* undoes that. They
move and copy together, and go to Garmin as one multisport workout.

*Race day…*, on a new session or in the plan editor, makes a whole triathlon, duathlon or aquathlon in one step, from the sprint to the
full distance. Every distance, target, time and transition can be changed. The first values are a starting point, not a race plan.

If a leg is in open water, nothing is sent to Garmin: on the day, use the watch's own triathlon activity. *Send the other legs* sends
the rest.

## Profile

- **Heart rate:** max, resting and threshold. **Paces:** easy to mile, and your recent races. They are saved as you type.
- *Suggest paces from a race…* and *Compare pace methods…* propose paces. Nothing changes until you accept one.
- **Planned pace changes** take effect from a date, after a race for example. Sessions before it keep the paces of today. The calendar marks the day.
- **Zones** say what each kind of step sends to the watch: a pace range, or a heart-rate limit. The table shows what uses each one, and
  flags two that are nearly the same.
- Each sport has its own tab, with its own values.

A change here gives the future sessions that use it a new version. The impact line says how many are already on Garmin and need a push.

## Planned vs done and fitness tools

*Read activities* gets your completed activities from Garmin. The app asks at start when it has been a day, and never reads
by itself. Each one is linked to its session by workout, day and sport.

| Mark | Means |
|---|---|
| ✓ | Done, within 10 % or 0.5 km |
| ↓ ↑ | Shorter, longer |
| ✕ | Missed, or marked *Not done* |
| Dashed chip | Done, but in no session |

The **Done** section of a session compares the plan with what the watch recorded, step by step where it can. *Change…* and *Unlink* correct a link.

**Two tools in Profile** read the same data. *Max HR seen…* lists the highest heart rate of each run and flags those that
look like a sensor error; the bike has its own. *Predict race times…* gives your equal times from the mile to the marathon, with a range. Neither
changes anything without a click.

**No GPS, map or place is ever kept.** How it all works, and what an AI may see, is in [planned-vs-done.md](planned-vs-done.md).

## Print and .ics

**Print…**, under the calendar, prints a month, a phase, a plan, or the weeks between two dates, on A4 or Letter. Your browser can save it as a
PDF. It is the plan at a glance, without the steps of each day.

**The `.ics` file**, from Sync, is for any calendar app. Each session is an event with its steps, and each week note is an all-day event.
*Also write plan.ics…* in Settings keeps `exports/plan.ics` up to date after every change.

## Settings, units and language

- **Units:** kilometres or miles, for everything you read and type. Reps keep their own unit: 8×400 m stays in metres. Garmin gets the
  same numbers either way, and the watch shows its own units. Changing it first shows what it does to names on Garmin.
- **Language:** English or French, or the browser's. **Theme:** light, dark, or the system's.
- **Garmin:** the prefix of workout names (`ALEX · `) and the days before an old workout is cleaned up. Changing the prefix opens a few
  steps to follow, because the app knows its own workouts by it.
- **Fill steps:** how they are rounded, and their minimum.
- **AI access:** whether an AI on this computer can read your plan, change it, or push. See [ai-access.md](ai-access.md).
- **Backups** and the **keyboard shortcuts**.

### New versions

When it opens, the app asks GitHub for the number of the latest version, at most once a day. If it is newer than yours, a line at the top says
so, with a button that opens its page: what changed, and the download. Close the line, and it stays away until the next version. **The app never
installs anything by itself**: close it, unzip the new version over the old folder, and start it again.

Nothing about you or your plan is sent. GitHub sees your internet address, like any website you visit. *Settings › New versions* switches the
daily look off, and *Check now* looks at once. It is a choice of this computer.

## Saving, undo and backups

What you do on the calendar itself is saved at once. So are Profile, Settings and the two options of a push on the Sync screen; if you leave while
such a save is waiting, the browser asks. The day editor, the builders, the types and the zones wait for *Save*.

- **A value that a box refuses** stops the save, at that box.
- **Leaving with something unsaved** asks first. In the day editor, that is *Esc*, ×, *Back* or closing the tab. Its *Cancel* drops your
  changes without asking.
- **Undo and redo** are the buttons at the top. They act on the last saved change, or on your unsaved edits in the plan builder. `Ctrl+Z` and
  `Ctrl+Y` do the same, with two limits. While a dialog is open, they act only on what was saved from that dialog. While something else on the
  screen is unsaved, they ask you to save or discard it first. In a text box, they undo your typing.
- The last 50 changes are kept until you close the app, switch athletes, restore a backup, or take the folder over from another window.
- What was sent to Garmin isn't undone by `Ctrl+Z`. Undo the plan, then push again.
- **Backups:** the app saves a copy of your plan before every risky action, and every 10 minutes while you edit. The 50 newest are
  kept. *Settings › Show backups and restore…* goes back to one.
- If OneDrive or a similar service makes a second copy of `workspace.json`, the app says so. It never deletes one.
- **One window at a time.** If the folder is open on another computer, this window is read-only and says where. *Take over* makes this one the
  editor. If the app was closed badly, the folder is simply opened again.

**When something changes while you edit it**, by an AI, another window or an undo:

| | |
|---|---|
| You typed nothing | The new version shows |
| You typed something | A note says so. *Save* lists what changed and asks: *Back to editing*, *Take the new version* or *Keep mine* |
| It was deleted | You can save what you typed as a new one. With nothing typed, the editor closes |

For workout types, *Keep mine* writes only the types that you changed.

## Athletes and a second PC

An **athlete** is a name, a data folder and a Garmin login on this computer. Several people can plan in one app, one at a time.

- The name in the header opens the list. **Switching** closes one folder and opens the other. Nothing in either changes.
- *Add athlete…* takes a new folder, or one that already holds a plan.
- *Manage athletes…* renames one, finds a folder that moved, or removes one from the list. Removing never touches the folder.
- Anyone using your computer account can use the Garmin logins saved on it. Add someone's only if they agree.

**On a second computer:** install the app, and on the setup page choose the folder of your plan, once it is synced and not open
elsewhere. Log in to Garmin again there. If it is another Garmin account than the plan was sent to, the app says so before it
sends anything.

**"This PC's settings file can't be read."** The file with the list of athletes is damaged. Your plans aren't touched. The app says where the
file is and keeps a copy beside it. Close the app and repair the file, or start the app again and choose the folder of your plan on the setup
page: that begins a new list. Then log in to Garmin again, add the other athletes, and turn AI access back on if you use it.

## Command line

`plan.py` reads the plan of the athlete that the app opens, and changes nothing. It works while the app is open.

| Command | Does |
|---|---|
| `python plan.py check` | Checks the plan and lists the next sessions. The total has only the km of the sports that count in km |
| `python plan.py export` | Writes `garmin_workouts.json` and `plan.ics` to `exports/` |
| `python plan.py push --dry-run` | Shows what a push would change on Garmin |
| `python plan.py prune --dry-run` | Lists the plan's workouts on Garmin that no session uses |
| `python plan.py remove --dry-run` | Shows what taking the plan off Garmin would change; `--future-only` from today on |
| `python plan.py garmin-backup` | Saves every Garmin workout and calendar entry to a file |

Options: `--athlete NAME`, `--folder PATH`, `--from` and `--to` (dates), `--out FOLDER`. A real push is made in the app only.

`python -m alex.exchange check FILE.alex.json` checks a share file without the app.
