# For AI agents working on this repository

Read this first. People: see [CONTRIBUTING.md](CONTRIBUTING.md), whose rules apply to you too.

## Never

- **Never log in to Garmin or Google, or call them.** Tests use the fake in `tests/fakes.py`. `dev/garmin_probe.py` and
  `python -m alex.garmin_tools` use a real account: a person runs them.
- **Never open the user's own plan or logins.** Stay out of `%APPDATA%\ALEX Planner`, `%LOCALAPPDATA%\ALEX Planner`,
  `~/Library/Application Support/ALEX Planner`, the system's password store and any data folder. Never create a `workspace.json` in this
  repository.
- **Never use the `alex-planner` MCP tools to test a change.** They reach the running app, with a real plan in it.
- **Never edit or remake `tests/golden/` or `tests/fixtures/workspace_private.json`**, if they exist. They are private and not tracked. If one
  no longer matches, the code changed what goes to Garmin: say so.
- **Never remake `tests/reference/` to make a test pass.** Only when the output should change, and then show the difference
  ([how](tests/README.md#the-sample-season)).
- Never commit or push unless you are asked.
- Never put personal data in a test, an example or a document: names, places, race times, heart rates. Make them up.

## To run the app

Use folders of your own: set `ALEX_PLANNER_CONFIG_DIR` to an empty temp folder, and pass `--no-browser --port 8123 --data-folder` with another
one. Without them, the app opens the user's plan.

## Tests

```
python -m pytest tests -q -n auto -m "not slow"           # while you work
python -m pytest tests -q -n auto                         # before you say it is done
```

Report what skipped: only the private season's test should. Without Playwright's Chromium, the screens weren't checked.

## Where to look

| For | Read |
|---|---|
| The map of the code, and the one way to change data | [docs/architecture.md](docs/architecture.md) |
| What a key means, and what the schema can't say | [docs/data-model.md](docs/data-model.md) |
| A sport | [docs/sports/README.md](docs/sports/README.md) |
| Garmin's JSON, and **what nobody has checked on a watch** | [docs/garmin-format.md](docs/garmin-format.md) |
| The word to use | [CONTEXT.md](CONTEXT.md) |
| A `D-W` number in a comment, or an old code such as WP17 | [docs/DECISIONS.md](docs/DECISIONS.md) |

## What goes wrong most often

- A text in English only. French goes in the same change, and a server message needs its code.
- A sport's name in the core. Ask its module instead.
- A second way to do what `alex/ops.py` already does.
- A guess about Garmin stated as a fact. Say what it rests on: a file in `tests/fixtures/garmin/`, or nothing.
- The document that describes it left as it was. The table is in [CONTRIBUTING.md](CONTRIBUTING.md#which-document-to-update).
