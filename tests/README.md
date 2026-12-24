# Tests

```
python -m pip install -r requirements-dev.txt
python -m playwright install chromium --only-shell        # once, for the browser tests
python -m pytest tests -q -n auto                         # everything
python -m pytest tests -q -n auto -m "not slow"           # without the browser
```

## Rules

- **No test reaches Garmin, Google, or a real user's files.** `conftest.py` gives every test a throw-away user: its own config, home and app
  folders, and a password store in memory. A test that reads Garmin's exercise list for real fails.
- The app under test runs on copies in temp folders, with a fixed clock and fixed ids.
- A test that needs a library that isn't there is skipped, and the end of the run warns when the browser tests were.
- Test data is made up. No one's name, place, race time or heart rate.
- Name a new file for what it covers. The codes in the older names (`wp17`, `qol18`) are explained at the end of
  [DECISIONS.md](../docs/DECISIONS.md#old-codes).

## Shared pieces

| File | What it is |
|---|---|
| `conftest.py` | The fixtures. `env` and `make_env` run the API on the sample season, `wpd_env` on the small plan; `browser` is one Chromium per worker |
| `fakes.py` | The fake Garmin: workouts, calendar, activities, and what a user does there by hand. It stores what Garmin stores, stale values and dropped exercises included |
| `fake_sport.py` | A made-up sport. It proves that the core works for a sport it has never heard of |
| `athlete_env.py` | Two athletes on one computer |
| `golden_lib.py`, `js_tokens.py`, `tierb_fr_data.py` | Helpers: how the reference output is written, a small reader of JavaScript, French test data |
| `fixtures/workspace_sample.json` | The sample season: 183 sessions, three plans. See below |
| `reference/` | The output that the sample season must give |
| `fixtures/workspace_wpd.json` | A small plan with a bit of everything: pushed, frozen and changed days |
| `fixtures/garmin/` | Workouts as Garmin answers them, for each sport, with ids, people and names replaced by `dev/garmin_fixtures.py`. The reference for Garmin's format |
| `fixtures/swim_lines.txt` | Lines as coaches write them, and what each should give |
| `fixtures/lines_sport.js`, `pool_sport.js` | Made-up sports for the front end |

### The sample season

`fixtures/workspace_sample.json` is a made-up runner's season: a 10K, a half marathon and a marathon. `dev/sample_season.py` writes it, week by
week, so read it there. Everything in it is invented: keep it so.

```
python dev/sample_season.py                               # writes the season. A test checks that the file is what it writes
python dev/sample_season.py --reference                   # writes reference/ with the engine as it is now
```

`reference/` is what the engine gives for that season: Garmin's JSON, the schedule, the summaries, the `.ics`. `test_golden_workspace` compares
them byte for byte. **A difference means that the code changed what goes to Garmin or to a calendar.** If you didn't mean it, fix the code.

Write `reference/` again only on purpose: when the output should change, or when you changed the season. Read its difference line by line before
you commit it, and say in the commit what changed and why. Never do it only to make a test pass.

### Private data

`fixtures/workspace_private.json` and `golden/` are a real season and its output. They are git-ignored, and only their owner has them. One test,
`test_the_private_season_gives_its_golden`, makes the same comparison with them, and skips when they aren't there. Never edit, remake or
commit them.

## The files by area

| Area | Files |
|---|---|
| Data model, schema, store, undo, lock | `test_model_roundtrip`, `test_wp2_store`, `test_wp2_plans_profile`, `test_validate`, `test_data_safety` |
| Past days | `test_frozen_weeks` |
| Engine and what must stay pure | `test_engine_blocks`, `test_engine_purity`, `test_golden_workspace` |
| The API | `test_api_app`, `test_api_core`, `test_api_calendar`, `test_api_plans`, `test_api_previews`, `test_api_stubs` |
| Messages and languages | `test_api_messages`, `test_qol17_language`, `test_web_e2e_french`, `test_web_e2e_french_api` |
| Units | `test_units`, `test_units_quick_add`, `test_web_e2e_imperial` |
| New versions, and releases | `test_updates`, `test_web_e2e_updates` |
| Athletes and logins | `test_athletes_*`, `test_config_unreadable`, `test_web_e2e_athletes` |
| Calendar | `test_wp9_api`, `test_wp10c_doubles`, `test_week_notes`, `test_tierb_find_replace`, `test_tierb_this_week`, `test_web_e2e_calendar`, `test_web_e2e_notes`, `test_web_e2e_this_week`, `test_web_e2e_tierb_find_replace`, `test_web_e2e_volume_print` |
| Drafts, typing, clicks and keys | `test_web_e2e_changed_elsewhere`, `test_web_e2e_typing`, `test_web_e2e_forms`, `test_web_e2e_clicks` |
| Quick add | `test_qol11_quick_add`, `test_wp17_quick_add_legs`, `test_web_e2e_quick_add` |
| Workouts and sets | `test_wp7_sets`, `test_wp8_workouts`, `test_workout_template`, `test_web_e2e_sets`, `test_web_e2e_workouts`, `test_web_e2e_template` |
| Plans | `test_wp10_plans`, `test_plan_update`, `test_save_back`, `test_web_e2e_plans` |
| Profile, zones, paces | `test_wp6_profile`, `test_wp6b_paces`, `test_pace_history`, `test_pace_history_garmin`, `test_web_e2e_profile`, `test_web_e2e_pace_history` |
| Push to Garmin | `test_wp12_sync`, `test_wp12_cleanup`, `test_wp16_2a_garmin`, `test_garmin_fixtures`, `test_garmin_safety`, `test_garmin_shared`, `test_garmin_errors`, `test_web_e2e_sync` |
| Changes on Garmin | `test_wp18a_pull`, `test_web_e2e_pull` |
| Garmin account tools | `test_wp19a_backup`, `test_wp19b_api`, `test_wp19b_tools`, `test_web_e2e_garmin_account` |
| Activities, planned vs done | `test_qol18_*`, `test_garmin_probe`, `test_web_e2e_planned_done` |
| Done sessions per sport | `test_wp17_done_*`, `test_web_e2e_done_*` |
| Fitness tools | `test_tools_fitness*`, `test_wp17_bike_hr`, `test_wp17_ftp`, `test_web_e2e_tools`, `test_web_e2e_bike_m7` |
| Google calendar and `.ics` | `test_qol21_*`, `test_web_e2e_qol21_*` |
| Share files | `test_wp14_*`, `test_web_e2e_share`. `test_wp14_content` runs the examples of the [guide](../docs/exchange/README.md) |
| AI | `test_qol22_*`, `test_ai_push`, `test_wp17_ai`, `test_wp17_bike_ai`, `test_tools_fitness_ai`, `test_web_e2e_ai` |
| Several sports, and the hooks of a sport | `test_wp17_core`, `test_wp16_2a_sport`, `test_web_e2e_multisport`, `test_web_e2e_sports`, `test_web_e2e_sport_hooks`, `test_web_e2e_shared_lines` |
| Strength | `test_wp17_strength*`, `test_wp17_phases`, `test_web_e2e_strength*` |
| Bike | `test_wp17_bike*`, `test_web_e2e_bike*` |
| Swim | `test_wp17_swim*`, `test_web_e2e_swim` |
| Joined sessions and race days | `test_wp17_multi*`, `test_wp17_race`, `test_web_e2e_multi`, `test_web_e2e_race` |
| Command line | `test_wp15_cli`, `test_athletes_cli` |
| Files of the front end, without a browser | `test_web_static`: keys, no outside address, no sport name in the core |
| References to the documents | `test_docs_references`: every document, section and decision number that the code or a document names exists |
| The tests themselves | `test_athletes_isolation`, `test_browser_fixture`, `test_web_e2e` (the shell and shared parts) |

`python dev/screenshots.py FOLDER` runs the browser flows that only take pictures.
