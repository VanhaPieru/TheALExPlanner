# Contributing

Bug reports, questions and changes are welcome. For anything larger than a fix, open an issue first: the [roadmap](docs/ROADMAP.md) says
what is planned and what was decided against.

A report from someone who tried a **strength, bike, swim or multisport** workout on a real watch is worth more than code just now. What to
look at is in [garmin-format.md](docs/garmin-format.md#not-verified-on-a-device).

## Set up

You need Python 3.12 or later and Git. Node isn't used: the front end is plain JavaScript modules, without a build step.

```
git clone <the repository>
python -m venv .venv
.venv\Scripts\activate                                    # source .venv/bin/activate on a Mac
python -m pip install -r requirements-dev.txt
python -m playwright install chromium --only-shell        # for the browser tests
python app.py
```

**Use a data folder made for development**, never your own plan: `python app.py --data-folder PATH`. With a folder that belongs to no
athlete, Garmin is off. Set `ALEX_PLANNER_CONFIG_DIR` to an empty folder to keep your athletes and logins out of it as well.

`http://127.0.0.1:8000/docs` on the running app is the reference of the API.

## Tests

```
python -m pytest tests -q -n auto                         # everything
python -m pytest tests -q -n auto -m "not slow"           # without the browser: while you work
python -m pytest tests/test_wp17_bike.py -q               # one file
```

- **No test reaches Garmin, Google or your own files.** A fake Garmin (`tests/fakes.py`) stands in, and each test runs as a throw-away
  user with its own folders and password store. Keep it so.
- **Without Playwright** the browser tests skip, and the run ends with a warning. A green run without them hasn't checked the screens.
- **A whole made-up season is compared byte for byte** with `tests/reference/`. If you change what goes to Garmin, write the reference again,
  read its difference, and say in the pull request which numbers change and why
  ([how](tests/README.md#the-sample-season)).
- **One test always skips for you**: the same comparison on a real season, which is private. Nothing else should skip.
- GitHub runs the suite on each pull request, shared between several machines.
- **In a browser test**, never give `wait_for_function` an async function: Playwright takes its promise for a yes and waits for nothing. Wait with
  `page.wait_for_timeout`, not `time.sleep`, which also holds up the page's own requests.
- A fix comes with a test that fails without it. A new screen gets a browser test, at 1920 and 960 pixels.

What each test file covers is in [tests/README.md](tests/README.md).

## House rules

**Data and safety**

- Every change to the plan goes through one path: a pure function makes patches, and `Store.apply_change` checks, backs up, logs and
  saves them. That gives undo, the lock and the etag. Never write `workspace.json` any other way
  ([architecture](docs/architecture.md#one-write-path)).
- Days before today are frozen. A link to an activity, a note and a few labels are all that can change.
- Everything stored is metric. Miles are for the screen.
- Nothing is sent to Garmin or Google without a check that the user sees first.
- Never keep a new field of an activity without adding it to the list in `alex/activities.py`. No positions, places, devices or ids.
- A new key in the plan needs the schema, the model, the exchange schema and, if old files must change, a migration
  ([data model](docs/data-model.md#versions)).

**Code**

- **The core names no sport.** What differs from one sport to another is a method of its module, in `alex/sports/` and `web/sports/`. Tests
  search for sport names elsewhere.
- `alex/engine.py`, `validate.py`, `ops.py`, `plans.py` and the sport modules are pure: no files, no network, no clock.
- Each file has one job, and its first lines say what it is. A comment says why, not what.
- A number that shows up in two places is a constant with a name.
- No new library without a reason. What the app needs is pinned in `requirements.txt`, what only the tests need in `requirements-dev.txt`.
- Nothing from another site in `web/`: the app works offline. FullCalendar is included in `web/vendor/`.
- A change to a shared component (`web/components/`, `web/api.js`, `web/state.js`) is a commit of its own, with the browser tests run.
- Files are UTF-8 without a byte-order mark.

**Texts**

- Every text is in English **and French** in the same change. A server message has a code. See
  [language and units](docs/language-and-units.md).
- Short and plain. Say what will happen, then ask. A button says what it does: "Send 12 changes to Garmin", not "OK".
- User data is never translated.

**Screens**

- For a computer: made for 1920 pixels, checked down to 960. There is no phone layout, so don't spend time on one.
- Someone who only runs sees nothing of the other sports.
- Everything works with the keyboard, in light and dark.
- Say what is wrong beside the field. Never lose what was typed.

**Decisions.** The code cites numbers such as `D-W123`. Each has a row in [DECISIONS.md](docs/DECISIONS.md). A change that goes against one
adds a new row with the next number, and marks the old one "replaced by". Numbers are never used again.

## Which document to update

In the same change as the code. A document says what the app does now: no dates, no "will", no history.

| If you change | Update |
|---|---|
| What a user sees or does | [docs/user-guide.md](docs/user-guide.md), and [CHANGELOG.md](CHANGELOG.md) |
| The plan's file | [docs/data-model.md](docs/data-model.md), the two schemas |
| Something in a share file, or an AI operation | [docs/exchange/README.md](docs/exchange/README.md). The app serves it to the AI, and tests run its examples |
| What is sent to Garmin or read from it | [docs/sync.md](docs/sync.md), [docs/garmin-format.md](docs/garmin-format.md) |
| Activities or the fitness tools | [docs/planned-vs-done.md](docs/planned-vs-done.md) |
| A sport | Its page in [docs/sports/](docs/sports/README.md) |
| What an AI may do or see | [docs/ai-access.md](docs/ai-access.md) |
| A term | [CONTEXT.md](CONTEXT.md), and the French list in [docs/language-and-units.md](docs/language-and-units.md) |
| How the parts fit | [docs/architecture.md](docs/architecture.md) |
| Something listed as a limit | [docs/ROADMAP.md](docs/ROADMAP.md) |

## Release

1. The whole suite passes, the browser tests included, on Windows.
2. Raise `__version__` in `alex/__init__.py`, and turn *Unreleased* in [CHANGELOG.md](CHANGELOG.md) into that version. The release page
   shows that text, and the app sends people there.
3. Open an old plan with the new version, on a copy.
4. `python dev/release.py v0.9.0` says whether the commit is ready.
5. Once it is on `main`, tag it with `v` and the version, and push the tag. GitHub checks it again, runs the whole suite, and publishes the
   release with `ALEX-Planner.zip`. If something fails, nothing is published.

If you give someone a zip yourself, make it with `git archive --format=zip -o alex-planner.zip HEAD`, never by zipping the
folder: a working folder can hold a plan.

## Security

Report a security problem in private, with GitHub's **Security › Report a vulnerability** on this repository. Please don't open a public issue
for it.

- The app listens on 127.0.0.1 only, and refuses changes asked for by another site's page.
- Logins are encrypted, with the key in the system's password store. Nothing in a log or an error should hold one. If you find
  a place that does, that is a security problem.
- **Never attach your own files to an issue**: not `workspace.json`, not a backup, not a client file for Google. A share file of made-up
  workouts shows a problem just as well.
