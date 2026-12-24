# The ALEX Planner

*Athlete Logbook & EXercise planner.* Plan your training on a calendar, send it to your Garmin watch, and compare what you did with what you
planned. It runs on your own computer, in your browser, without an account or a cloud.

- **Calendar.** Drag sessions, copy weeks, type `GA 10 + 6 strides` to add one. Each week shows its distance, sessions and phase.
- **Library.** Workouts and sets that you build once. Change a set and every coming session that uses it follows. Say "13 km with 5×1000 m",
  and the app works out the easy running around it.
- **Plans.** Put a whole plan on the calendar from your race date, move it, change it, and share it as a file. Shared workouts run at
  each person's own paces.
- **Garmin.** Workouts go to Garmin Connect with their targets, on the right days. The app shows what will change before it changes
  anything, and touches only its own workouts.
- **Planned vs done.** Reads your activities and compares them with the plan, step by step. No GPS position is kept.
- **Four sports.** Running, and strength, bike and swimming when you tick them. Bricks and triathlons too.
- **Also:** a Google calendar to share, an `.ics` file, printing, race-time predictions, kilometres or miles, English or French, and
  [access for an AI](docs/ai-access.md) that shows you each change first.

Running is in real use. **Strength, bike, swim and multisport are new: the app has not yet sent them to a real Garmin account or watch**
([what is still to check](docs/garmin-and-google.md#not-tried-yet-on-a-watch)).

**Other watches:** only Garmin works today. Other brands are planned, with no date yet.

> ALEX Planner isn't made, endorsed or supported by Garmin. Garmin has no public interface for what it does, so it uses the same
> private one as Garmin Connect's website, through the open-source `python-garminconnect` library. It can stop working at any time,
> and you use it with your own account at your own risk. Garmin and Garmin Connect are trademarks of Garmin Ltd. or its subsidiaries;
> Google Calendar is a trademark of Google LLC.

## Install

You need Windows or macOS, and a screen at least 960 pixels wide. There is no phone version. The app is made and tested on Windows.

1. **Install [Python](https://www.python.org/downloads/) 3.12 or later.** "Install for me only" is enough.
2. **Download `ALEX-Planner.zip`** from the [latest release](https://github.com/VanhaPieru/TheALEXPlanner/releases/latest), and unzip it where it
   can stay.
3. **Double-click `Start ALEX Planner.bat`**, or `start.command` on a Mac. The first start installs the libraries and takes a few minutes. If a
   Mac refuses, run `chmod +x start.command` once in that folder.
4. **Follow the setup page** in your browser: your name, a folder for your plan, then your units, sports and paces. The examples include a plan,
   "10K in 8 weeks".

Then open **Plans**, pick one, and *Apply* it to your race date. You can log in to Garmin at any time from **Sync**, or never.

On Linux, `bash start.command` does the same. It isn't tested there.

**To update,** close the app and unzip the new version over the old folder. Your plan isn't in it: it is in the data folder you chose. The
app tells you when there is a new version, and never installs one by itself.

## Your data

Your plan is one file in a folder you choose. Your Garmin and Google logins are encrypted, on your computer. The app works with your
Garmin and Google accounts only when you ask it to, yourself or through an AI you allowed. If you use strength, it also downloads Garmin's
public exercise list now and then. Once a day, it asks GitHub whether there is a new version: you can switch that off in Settings. It
sends nothing to anyone else. [What is stored where](docs/garmin-and-google.md#what-is-stored-where).

## Documents

| To | Read |
|---|---|
| Use the app | [User guide](docs/user-guide.md) |
| Connect Garmin or Google Calendar | [Garmin and Google Calendar](docs/garmin-and-google.md) |
| Use it with an AI such as Claude | [Using an AI](docs/ai-access.md) |
| Turn a plan from a book or a PDF into a file | [Share files](docs/exchange/README.md), [examples](examples/README.md) |
| See what is planned and what doesn't work yet | [Roadmap](docs/ROADMAP.md), [changelog](CHANGELOG.md) |
| Change the code | [Contributing](CONTRIBUTING.md), then [architecture](docs/architecture.md) and [data model](docs/data-model.md) |
| Add or change a sport | [Sports](docs/sports/README.md): [strength](docs/sports/strength.md), [bike](docs/sports/bike.md), [swim](docs/sports/swim.md), [joined sessions](docs/sports/multisport.md) |
| Know how it talks to Garmin | [Sync](docs/sync.md), [Garmin's workout format](docs/garmin-format.md), [planned vs done](docs/planned-vs-done.md) |
| Add a text or a unit | [Language and units](docs/language-and-units.md) |
| Know a word, or why something is so | [Words](CONTEXT.md), [decisions](docs/DECISIONS.md) |

## Licence

[MIT](LICENSE). The calendar grid is [FullCalendar](https://fullcalendar.io) (MIT), included in `web/vendor/`.
