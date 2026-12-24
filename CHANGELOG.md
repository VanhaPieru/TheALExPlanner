# Changelog

What changed for someone who uses the app, newest first. Versions follow [semantic versioning](https://semver.org): until 1.0, a
minor version can change anything. A newer version always opens the plan of an older one; the reverse isn't true.

## 0.9.0

The first public version.

- A calendar of sessions, a library of workouts and sets, plans applied from a race date, and quick add.
- Running, strength, bike and swimming, and sessions joined into bricks and triathlons.
- Garmin Connect: push, changes made on Garmin, planned vs done, and tools for the whole workout library.
- A Google calendar, `.ics` files, printing and share files.
- A max heart-rate log, a race-time predictor, and FTP from Garmin.
- Access for an AI through a local MCP server.
- Kilometres and miles, English and French, several athletes on one computer.
- A line at the top when there is a new version. It never installs anything, and you can switch it off in Settings.

**Known limits:** strength, bike, swim and joined sessions have not yet been sent by the app to a real Garmin account or watch. See
[docs/ROADMAP.md](docs/ROADMAP.md).

### Changed since the private versions

- **Progression:** it always reaches its target pace. Coming sessions with one may show as changed since the push.
- **Bike:** *none after the last* leaves out a recovery only. A set that ends with an effort keeps it, and a warning says so.
- **Push:** the old workout stays on Garmin until the new one is there. If something fails, the app names the day; push again to finish. A
  later session outside the dates of the push, or one that *Prune* finds changed, keeps its workout.
- **Backup before a push:** nothing is changed on Garmin when a workout to change or delete can't be saved first.
- **Restore:** one that stopped in the middle can be run again, and puts the missing days back.
- **Two athletes with one Garmin account** get a warning, and a push leaves the other plan's workouts alone.
- **No internet** is said as such, and not as a login that is over.
- **Reading activities** goes 3 days back, for a watch that synced late. A renamed activity keeps its details. If the list of activities
  is damaged, the last 28 days are read again.
- **A run done a day early** is linked once the day of its session is over, or by hand at once.
- **Past weeks** keep the planned time, types and quality sessions of the runs that were sent.
- **A past session you unfreeze and correct** counts as corrected, in planned vs done too. Garmin keeps what was sent.
- **Heart rate:** a step under a "stay under" limit is always in target.
- **Races:** a result that nobody can have run gets a warning and isn't used. A leg of a triathlon isn't taken for a race of its own.
- **Save back to a plan:** *Update from plan* still offers the plan's other changes, and a day keeps the sport of its session.
- **AI access:** level 3 is called "less detail", because an AI can work out the dates.
- **Changed elsewhere:** when an AI, another window or an undo changes what you are editing, *Save* shows the change and asks which version to
  keep.
- **Unsaved changes:** the day editor asks before *Esc*, × or *Back* drops them. `Ctrl+Z` no longer undoes a saved change behind an open dialog or
  a draft.
- **Typing:** a form drawn again after a save keeps what you type. A value that a box refuses stops the save there.
- **Numbers:** a decimal comma works in every number box. In English, "1,000" is refused, because it can mean two numbers.
- **An exercise's cue** saved right after a rename no longer brings the old name back.
- **A new workout** opens in the sport you pick, even while it is still loading.
- **Double clicks** duplicate, archive or delete once. *Apply* waits for the preview of your last
  choices.
- **Joined sessions** selected on the calendar keep all their legs when you change month.
- **A damaged settings file** is kept in a copy and never erased, and the app says what to do.
- **Another website** can't call the app, or show it inside its own page.
