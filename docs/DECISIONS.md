# Decisions

Comments in the code cite numbers such as `D-W72`. This page says what each one means.

- One row per number, in order. A row says how the app behaves, in a sentence or two. The why and the details are in the
  [documents](../README.md#documents) for that part.
- **Changed by** names what came later: a decision that replaced the row or narrowed it, "removed" when the feature is
  gone, "history" when the row is about past work only. An empty cell means the row still describes the app.
- A row is a description, not a promise. When a row and the code disagree, the code is right and the row is a mistake.
- A change of behaviour gets a new number at the end of the table, and the old row names it in *Changed by*.

Sections: [First decisions](#first-decisions) · [D-W](#d-w) · [D-V](#d-v) · [Unused numbers](#unused-numbers) ·
[Old codes](#old-codes)

## First decisions

The first list had plain numbers. Comments cite some as "decision 9".

| # | Decision |
|---|---|
| 1 | The calendar opens on the month. |
| 2 | Plans apply as written: no run is dropped or scaled by itself. |
| 3 | Excel round trip. Replaced by D-W239. |
| 4 | The app can be shared, and has more sports than running (D-W353 and after). |
| 5 | Builders for workouts and plans; drag either onto the calendar; a profile for paces and heart rates. |
| 6 | MIT licence. |
| 7 | All texts go through `web/i18n/`. French was added later (D-W312). |
| 8 | The name is ALEX Planner, for "Athlete Logbook & EXercise planner". Share files end in `.alex.json`; Garmin names start with `ALEX · ` unless changed in Settings. |
| 9 | A pace target is a centre with a tolerance, which can differ on each side. |
| 10 | An HR target is a % of max HR, of HR reserve or of threshold HR. A cap has no low end; a floor from Settings is sent. |
| 11 | The quality-of-life list (old codes QoL-1 to QoL-14) is part of the first version. |
| 12 | A day shift of −3 to +3 days leaves the race where it is. |
| 13 | Moves and removals made on Garmin can be taken into the plan (D-W301). |
| 14 | Completed activities sit beside the plan (D-W262). |
| 15 | The `.ics` export stays. |
| 16 | Shifting or moving an applied plan changes future days only. |
| 17 | History: the order of work. |
| 18 | Garmin account tools act on workouts chosen by id, with a backup first. |
| 19 | Workouts are ordered lists of blocks (D-W24). |
| 20 | Zones have an HR and/or a pace definition (D-W31). |

## D-W

| # | Decision | Changed by |
|---|---|---|
| D-W01 | **Strict data format.** Every object in the schema is closed and every list of values is fixed. Some keys are always written (`null` when empty), the others are left out when empty; a reader accepts both. A test compares `alex/model.py` with the schema field by field. |  |
| D-W02 | **Undo** is `GET /api/changes`, `POST /api/undo` and `/api/redo`. One write path; a change is a list of whole objects before and after; undo swaps them. 50 deep, in memory. System changes (freezing, Garmin links) are saved but can't be undone. |  |
| D-W03 | **Lock and versions.** Writes carry `If-Match` with the workspace's etag: stale gives 409, a folder locked elsewhere gives 423. The lock beats every 60 s and is stale after 10 min. OneDrive conflict copies are listed, never merged. |  |
| D-W04 | **Extra routes** for where-used, impact, applied plans, a preview before a shift, and one Garmin dry run for push, prune and remove. The Sync badge counts without calling Garmin. |  |
| D-W05 | **`.ics` auto-export** is a setting (`settings.ics_auto_export`). `GET /api/export/ics` only downloads: a GET never changes anything. |  |
| D-W06 | **One error shape** everywhere: `{"error", "issues", "detail"}`, for FastAPI's own validation errors (422) too. |  |
| D-W07 | **Workout types have a stable key** (`ga`, `vo2max`). Everything refers to the key, so a rename rewrites nothing. A type in use can't be removed (409, with where it is used). |  |
| D-W08 | **A plan can have a phase per week** (`week_phases`); the plan's own `phase` is the default. |  |
| D-W09 | **A past day keeps what it was** in `frozen_snapshot`, also when it was never pushed. |  |
| D-W10 | **An applied plan stores its conflict choices** (`overrides`), so a new shift, always worked out from the plan, doesn't lose them. |  |
| D-W11 | **A pushed session is tied to its Garmin workout by id**, not by name. A Garmin workout shared by past and future days that has changed isn't edited in place: future days get a new one and the past keeps the old. |  |
| D-W12 | **Times are local**, ISO 8601 without an offset. Dates are local dates. |  |
| D-W13 | **Issues may carry a `code` and `params`** so the screen can translate them. | D-W332 |
| D-W14 | **Ids.** Sessions `c_` and applied plans `pi_` + random characters, never made from a date. Library items `set_`, `wo_`, `plan_` + a slug of the first name, unchanged by a rename. The zone key `none` is reserved. |  |
| D-W15 | **The `sport` list holds run, bike, swim and strength.** A sport is valid when its module exists; the validation says so, not the schema. `km` may be empty for a sport without distance. |  |
| D-W16 | **Race times accept `h:mm:ss`.** Step and recovery times are `mm:ss`; the minutes may pass 59. |  |
| D-W17 | **`alex/model.py` is plain dataclasses** with a small strict reader and writer. The JSON Schema is the strict contract; the fields on `/docs` show as optional. |  |
| D-W18 | A clickable mock lived in `docs/mock/`. | D-W261 (removed) |
| D-W19 | **Backups.** At most one per 10 minutes of editing, and always before a risky action (applying, removing or shifting a plan, a change to more than 20 items, an import, a restore, a migration). Each says why it was made. |  |
| D-W20 | **Frozen past.** A day before today refuses changes and deletion (409) but still takes a note and labels. *Unfreeze* is the way out, one session at a time. A push never touches a frozen day. | D-W190, D-W266, D-W318 (what a frozen day allows) |
| D-W21 | **Normalised Garmin steps** (`NormStep`) for comparing: Garmin's ids and display fields dropped, metres, seconds, pace to 1 s with the fast end first, repeats nested. |  |
| D-W22 | **Stored words stay in English** (`"Warm-up"`, `"Lap button"`). The screen always translates them (`enum.<name>.<slug>`). |  |
| D-W23 | **Each sport is a module** (`alex/sports/base.py`): its words, lengths, zones, names, Garmin encoding, estimates and checks. The core asks the module and never tests which sport it is. |  |
| D-W24 | **A workout is a list of blocks**: a step, a set from the library, or a repeat holding blocks. All blocks are equal and in any order. A step ends by distance, time, lap button or Fill. |  |
| D-W25 | **Block ids are stable** inside a workout: `b…` for library blocks, `d…` for blocks added on a day. Never used again after a deletion. |  |
| D-W26 | **At most one set is the main set.** Its name fills `{main}`. Any number of other sets, of any kind. |  |
| D-W27 | **The workout type is chosen, not guessed**; the builder proposes one from the main set. A type has a default zone for steps without a target; `"none"` means no target on purpose. A type's `speed_type` is shown when the day has strides or hill sprints. |  |
| D-W28 | **A day stays linked to its library workout** and stores only differences: changed values, removed and added blocks. Plan days use the same form. A change in the library reaches the day. |  |
| D-W29 | **Changing the order of blocks on a day** makes a copy for that day (`local_blocks`), shown as "own order". *Revert to library workout* and *Save this day as a new workout* undo or keep it. |  |
| D-W30 | **Names.** `{main}` is the main set; `{extras}` says what the day changes in other sets ("(no strides)", "+ 6 strides"). A day whose steps or order differ gets " (edited)", a halfway split " ½". Two different contents under one name are an error for runs. | D-W412, D-W476 (strength and swim) |
| D-W31 | **A zone can have an HR definition, a pace definition or both.** The zone's own choice, else the profile's, says which is sent; a zone without that one sends the other. |  |
| D-W32 | **Week labels and phases** live in `calendar_weeks`, so an empty week can have one. They win over the session's own. |  |
| D-W33 | **Plan weeks run Monday to Sunday.** The setting *week starts on* changes the display, and which week a start date falls in. |  |
| D-W34 | How the old Excel workbook was converted. | D-W261 (removed) |
| D-W35 | **All running words live in the run module** (set names, notes between sets, `.ics` category); the engine has hooks for them. A progression always uses both zones' pace definitions. | D-W524 (how it gets to its target) |
| D-W36 | **No repeat inside a repeat for runs.** Watches accept it, but Garmin Connect's web editor then fails to edit the workout. The data model is a tree, so another sport may allow it. | D-W361 (bike and swim: two levels) |
| D-W37 | **Engine details.** " (edited)" goes into `{extras}`, so a pattern without `{extras}` refuses an edited day. The fixed km are the steps, then the sets, in block order. |  |
| D-W38 | **One canonical file.** Keys in schema order, every collection sorted by id, UTF-8 without BOM. The etag is the start of the file's sha256. Load then save gives the same bytes. Display order is the screen's job. |  |
| D-W39 | **Three kinds of change:** `user` (frozen rules, undoable), `import` (whole replacement, undoable), `system` (freezing, Garmin links: saved, not undoable). A user change can never touch `garmin`, `actual` or the freeze. | D-W79 (unfreeze is its own action) |
| D-W40 | **Backups** hold the file as it was before the save; `backups/index.json` holds the reasons; the 50 newest are kept. A file that is damaged or from a newer version is refused and never overwritten. A restore backs up the current file first. | D-W538 (dates that don't exist) |
| D-W41 | **The data folder** is outside the app folder and gets `backups/` and `exports/`. The app remembered one folder per user. | D-W240, D-W241 (one folder per athlete) |
| D-W42 | **The lock** is taken only when free, ours, or left by a dead process on this PC. Otherwise the user decides. An unreadable lock counts as stale. A store without the lock refuses every write (423). | D-W539 (a lock file that disappears) |
| D-W43 | **Schema changes migrate step by step** (`MIGRATIONS` in `alex/model.py`), after a backup. A newer file is refused. | D-W539 (a read-only window) |
| D-W44 | How the workbook was imported. | D-W261 (removed) |
| D-W45 | **A race day in a plan is `final` or `tune_up`.** At most one final race. A tune-up race is an ordinary day for anchoring and shifting. |  |
| D-W46 | **A plan is placed by its race or by its start.** `race`: the final race lands on the chosen date. `start`: week 1 begins on that week's Monday. Days after the final race are allowed. |  |
| D-W47 | **The day shift (−3 to +3) moves everything but the final race.** A day landing on the race day is the only conflict inside a plan: keep its day, move it, or drop it. |  |
| D-W48 | Names and anchors of the plans imported from the workbook. | D-W261 (removed) |
| D-W49 | **Zones and types show in order of intensity**, slowest first, worked out from their definitions. No order is stored. |  |
| D-W50 | **Where-used names sets and types too.** `GET /api/setup` tells whether a folder is open and is how a second start finds the running app. |  |
| D-W51 | **What blocks a delete:** a library item or a day that can still change uses it (409). Frozen days never block. | D-W68 (an applied plan is archived) |
| D-W52 | **Applying and shifting.** Conflicts and their choices: on the race day, an existing session, today or past. A decision is asked for unless a default is given; the race day always needs one. Shifting works from the plan, never from moved dates, and only moves days after today. | D-W67, D-W68, D-W71, D-W189 |
| D-W53 | **The server gives session ids and drops system fields** on a create, so a paste is a create. A bulk change lists what it refused and can be tried first (`dry_run`). | D-W188 (any number of sessions a day) |
| D-W54 | **Previews of unsaved items** work like saved ones; what can't be built answers 422 with the issues. Weeks run Monday to Sunday; a typed label wins. Exports are built by the engine for every session. | D-W92 (what counts as quality) |
| D-W55 | **Saving a day as a new workout** copies its final blocks; the name pattern keeps its shape with the new name in front. The day is linked to the new workout, unless it is frozen. |  |
| D-W56 | **One process, one open folder.** Writes run one at a time. The server answers only to `127.0.0.1`, `localhost` and `[::1]`, and refuses what another site asks. | D-W531 |
| D-W57 | **Starting the app.** Port 8000, else the next free one up to 8019, else any. A second start opens the browser on the running copy. The launchers keep the Python environment outside the app folder. Python 3.12 or later. |  |
| D-W58 | **Front end:** plain ES modules in `web/`, no build step, nothing loaded from the internet. One module per screen. After each write the whole workspace is read again; the browser computes no workout. |  |
| D-W59 | **FullCalendar 6.1.20** is kept in `web/vendor/` as one file. Version 7 would need a bundler. |  |
| D-W60 | **Errors on screen.** Every failure becomes an `ApiError` with a kind (stale, changed on disk, in use, invalid, locked…). An issue lands on its field through the `data-field` path, else on the nearest parent. |  |
| D-W61 | **When things refresh.** The checks run after each write (600 ms later) and when the panel opens; the lock is read every 30 s and when the window gets the focus. |  |
| D-W62 | **Undo keys** act on the plan, except in a text box, where the browser undoes the typing. | D-W541 (never behind a dialog or a draft) |
| D-W63 | **The theme** belongs to the browser, not to the plan. Type colours belong to the plan; the dark theme mixes them into the surface. |  |
| D-W64 | **Shared components** in `web/components/` have one contract each, described in the file's header. |  |
| D-W65 | **The server sets the types of `.js`, `.css` and `.json` itself**: on Windows another program may have changed them, and the browser would refuse the modules. |  |
| D-W66 | **The core names no sport.** An item without one gets `settings.default_sport`, else the only installed sport. A test keeps `"run"` out of the core. |  |
| D-W67 | **A plan day has a stable id** (`pd_…`) and may have its own sport and km. The id is what links a session to its plan day. | D-W188 (several days on one weekday) |
| D-W68 | **Removing an applied plan** takes its days that aren't frozen; if past days remain, it stays as their history, marked `removed`. A plan anything refers to can't be deleted, only archived. |  |
| D-W69 | **A frozen day is shown from its snapshot**, never from today's library: name, km, time, type, description. Exports rebuild it from its stored steps. |  |
| D-W70 | **The schema is enforced on every save** by `alex/schema_check.py`, without a library. A refused change answers 422. Rule checks (`validate`) never block a save. |  |
| D-W71 | **A pasted day isn't linked to a plan.** A plan day moved by hand keeps its distance from its plan date when the plan shifts. A day put in the past freezes at once. |  |
| D-W72 | **A system change doesn't make a tab stale**: the store still accepts the etag from before it. A profile saved from such a tab is merged. | D-W533 |
| D-W73 | **No personal plan names in the code.** They came from a file in the data folder. | D-W261 (the import is gone; the rule stays) |
| D-W74 | **The `.ics` auto-export** runs after every way the plan can change, never in a read-only window. If it fails, the save stands and a warning shows until an export works. |  |
| D-W75 | **Local server only.** The `Origin` of a request, a read or a write, must be the app's own. Switching folders needs the open one's etag and lock. | D-W531 |
| D-W76 | **`/docs` works offline**: `web/api-docs.html` reads `/openapi.json`. |  |
| D-W77 | **A tab sends its writes one after the other**, so two quick saves never collide. |  |
| D-W78 | **Test libraries stay out of the app** (`requirements-dev.txt`). The one test that needs private data skips without it. |  |
| D-W79 | **Unfreezing is its own action**, undoable. A `frozen` value sent in a write is ignored, and the server always computes the snapshot. | D-W88 (a catch-up move unfreezes too), D-W535 (what a pushed day freezes again as) |
| D-W80 | **A day that undo or redo puts in the past freezes at once.** |  |
| D-W81 | **Removing an applied plan also removes today's day.** Only days before today are history. |  |
| D-W82 | **A day moved off the race day stays beside the race** when the whole plan moves. |  |
| D-W83 | **Schema 2** gave every plan day an id. The server renews an id that appears twice. |  |
| D-W84 | **A read sent before the last write is dropped** when it arrives late. |  |
| D-W85 | **The `.ics` warning also comes with undo, redo, restore and reload.** A frozen chip takes its colour from the snapshot. |  |
| D-W86 | **"Zone" is the definition, "target" is what a step sends.** Schema 3 renamed `targets` to `zones`. |  |
| D-W87 | **A frozen session records the plan**, not what was done. | D-W263 (what was done sits beside it) |
| D-W88 | **Catch-up:** dragging a frozen session onto today or later asks once, then unfreezes and moves it, as one change. Onto another past day it is refused. |  |
| D-W89 | **Saving a workout that future sessions use** shows the impact first: apply to all, save as a new workout, or cancel. Sessions edited on the day keep their own changes. Frozen ones never change. |  |
| D-W90 | **Updating the applied calendar after a plan edit** was to offer a "replace too" box. | D-W185 |
| D-W91 | **The words of `CONTEXT.md`**: session, day, applied plan, zone and target, main set. | D-W188 (a day may hold several sessions) |
| D-W92 | **Quality belongs to the type** (`quality`). A quality session is one whose type says so. A frozen day keeps the flag it had. |  |
| D-W93 | **Each sport names its mandatory fields** (run: km). A write without them is refused (422, one issue per field). |  |
| D-W94 | **A week's label and phase can be typed** (`PUT /api/weeks/{monday}`) and win over the applied plan's. |  |
| D-W95 | **A draft plan may miss mandatory fields** (shown as warnings) and can't be applied until they are filled. |  |
| D-W96 | **Strides and hill sprints are sets like the others**, with default counts, lengths and recoveries; the count is given where the set is used. |  |
| D-W97 | **A set's defaults are copied when it is added.** Changing the defaults later never changes a workout that already has the set. |  |
| D-W98 | **A session's own change survives** when the library workout loses that block: it becomes a block of that session only. |  |
| D-W99 | **The calendar shows the name Garmin gets** ("VO2 5×1000 m"), from `GET /api/calendar?resolved=true`. |  |
| D-W100 | **Field names:** `default_zone` and `zone_mode`. |  |
| D-W101 | **A session that can't be built still counts as quality** by its type. A draft's missing fields are warnings. |  |
| D-W102 | **The catch-up move** is `POST /api/calendar/{id}/catch-up`. Undo puts the frozen session back exactly. The Garmin link stays, and the next push reads the new date. |  |
| D-W103 | **`PUT /api/weeks/{monday}`**: 422 when the date isn't a Monday; a blank text clears the field; an empty week can be labelled. |  |
| D-W104 | **`?resolved=true`** adds each session's `name` (as sent to Garmin), `type` and `hash`. A frozen session answers from its snapshot. |  |
| D-W105 | **The calendar's rows are always Monday to Sunday**, whatever the setting, so the totals match the rows. |  |
| D-W106 | **The day editor works on a draft** and writes once, on *Save*. Dragging a block makes the day's own order. *Save as a new workout* saves the draft first. |  |
| D-W107 | **Moving and copying.** Drag moves, Ctrl-drag copies; a selection moves by the same number of days in one change. A copy isn't linked to a plan. Frozen sessions are skipped and counted. |  |
| D-W108 | **The "not on Garmin yet" dot** on a session. It shows only when the Garmin status is known. | D-W166 (same rule as the Sync count) |
| D-W109 | A list of what the first calendar left for later. All of it exists now. | history |
| D-W110 | **The set picker shows only the values that fit the set**, with the one recovery value that matches the set's own recovery. |  |
| D-W111 | **The set builder works on a draft.** A pattern has one segment whose count and length may stay empty; a custom set has any number. |  |
| D-W112 | **Saving a set in use shows the impact first**: save, save as a new set, or cancel. |  |
| D-W113 | **Deleting asks where-used first.** An item in use isn't deleted; the dialog lists the users. *Duplicate* makes "<name> (copy)". |  |
| D-W120 | **Profile and settings save at once**, field by field, and say afterwards how many sessions changed. A zone has its own *Save*, because its parts belong together. |  |
| D-W121 | **Pace estimate** by Riegel from the latest race. | D-W167 (one of several methods), D-W536 (which races are used) |
| D-W122 | **Changing the Garmin prefix or tag asks first** and explains the safe order of steps. |  |
| D-W123 | **`POST /api/zones/preview`** resolves an unsaved zone. *Open folder* shows the data folder in the file manager. |  |
| D-W124 | **A zone has no colour**; colours belong to workout types. |  |
| D-W125 | **Restoring a backup always asks**, backs up the current state first and clears undo. |  |
| D-W130 | **The workout builder works on a draft**, checked before saving (`/api/preview/workout/check`); errors show at their blocks. |  |
| D-W131 | **A new block goes after the chosen block.** A set or a repeat can't go inside a repeat for runs. Blocks move only inside their own list. | D-W361 (bike, swim) |
| D-W132 | **A new workout** starts with one Fill step, the library's most used type, and a name pattern that follows the name. | D-W288, D-W289 (starts from the template) |
| D-W133 | **The impact of a workout edit** lists sessions per plan, placed by hand, edited on the day and with their own order. |  |
| D-W134 | **How a session keeps its own change** when its block disappears: the block is added to that session, after the nearest earlier block that remains. Plan days too. |  |
| D-W135 | **The types editor** has one *Save*: name, colour, default zone, speed variant, quality, main-set kinds. |  |
| D-W140 | **The app's Garmin sync is `alex/garmin_sync.py`.** Push and remove start today at the earliest. A session that can't be built refuses the whole dry run (422, one issue per day). | D-W166, D-W412 (exceptions for other sports) |
| D-W141 | **Look first, then do exactly that.** A dry run is kept 30 minutes, for one use. If the plan changed since, nothing is sent (409). One Garmin operation at a time. | D-W162 (an edit during the push is kept) |
| D-W142 | **Which Garmin workout a name stands for:** the one live sessions are linked to, else the one with the right version tag, else the one frozen sessions use, else the first. A workout that is also on past days is forked, not edited. |  |
| D-W143 | **Links after a push:** workout id, calendar item id, version, time, the normalised steps and what the day was (D-W450), in one system change. A deleted workout's links are cleared. |  |
| D-W144 | **The first change to Garmin from a data folder makes a full backup first.** If it fails, nothing changes (502). | D-W527 (what it must hold) |
| D-W145 | **Login:** the password is used once and never stored, logged or repeated; an MFA code finishes the same login. 429 stops at once and is never retried. Tokens were kept in one folder per user. | D-W242, D-W260 (tokens encrypted per athlete) |
| D-W146 | **The status never calls Garmin.** Pending = sessions from today on with no link, or whose version, date or name differs from what was pushed. |  |
| D-W147 | A change to one browser test. | history |
| D-W148 | ***Back up Garmin first*** (on by default): at most one backup a day, taken before any change. The 30 newest are kept. The very first is always made. | D-W527 (what it must hold) |
| D-W149 | ***Clean up past workouts*** (off by default): a push also deletes the app's workouts not used for some days (0 to 30, 7 by default). Never a workout without the prefix, never one still in use. | D-W526 |
| D-W150 | **Garmin backup files** carry a tag per item and a block about how they were made. |  |
| D-W151 | **Whose workout it is:** Garmin's own (from a Garmin plan or coach) before the app's, before other. |  |
| D-W152 | **A backup is all or nothing**, except a workout that can't be read, which is listed as unreadable. A 429 or a lost login fails it. | D-W527 |
| D-W153 | **Half a second between Garmin calls** in the tools. The command line uses the saved login only. |  |
| D-W154 | **`plan.py garmin-backup`** uses the same backup code as the app. |  |
| D-W160 | **The halfway split is on by default** in a new workout. A session or a plan day can turn it off. |  |
| D-W161 | **A push links only what Garmin really has.** A session whose workout failed to update keeps its old link and stays pending. |  |
| D-W162 | **Links are saved on the plan as it is after the push**, so an edit made meanwhile is kept. |  |
| D-W163 | **The backup before a clean-up reaches back** to the last use of each workout it deletes. The first backup is never trimmed. |  |
| D-W164 | **Quick edits in Profile and Settings queue**, each on the previous answer, so both stick. |  |
| D-W165 | **The screens get a sport's words from the server** (`GET /api/sports/{sport}`): units, set kinds, step types, mandatory fields. |  |
| D-W166 | **No "dry run" on screen.** The button that runs a change names it and counts it: *Send 12 changes to Garmin*. The dot on a session follows the same rule as the Sync count. |  |
| D-W167 | **Pace methods side by side:** now, Garmin's own estimates, a race by Riegel, a race by Daniels, Garmin's VO2max through Daniels. The user picks; nothing updates by itself. Each value remembers its method and date. | D-W536 (which races are used) |
| D-W168 | **A shared Google calendar** instead of a published `.ics`, which refreshes slowly and leaves duplicates. | D-W317 to D-W330 |
| D-W169 | **The `.ics` download takes a range of dates.** Events keep their ids, so importing a range updates the same events. |  |
| D-W170 | **Run paces:** easy, mp, hmp, lt, 10k, 5k, 3k, vo2, mile. All optional. A warning when race paces are out of order; threshold and VO2max only have to lie between two of them. |  |
| D-W171 | **An AI never edits `workspace.json`.** It writes a share file to import, or uses the batch routes through the local server. |  |
| D-W172 | **The apply preview takes the choices** and answers what they lead to: what is left out, replaced or added beside. |  |
| D-W173 | **The plan builder** saved every edit at once. | D-W194 (it has a *Save*) |
| D-W174 | **`GET /api/plans/{id}/resolved`** gives each plan day the name and type its session will have. |  |
| D-W175 | **Save back to plan** compares the applied plan's sessions with its plan days and shows the difference first. Dates are ignored. A day takes its session's sport. A new plan made this way isn't archived, and is a draft only when a day lacks its size. | D-W193 (row by row) |
| D-W176 | **Totals per phase:** consecutive weeks with one phase. A week takes its label from the first session that belongs to it in its plan, before the day shift. |  |
| D-W177 | **Editing a plan's grid.** A copy of the final race is an ordinary day. Without a final race the plan is anchored by its start. Deleting a week moves the later ones. | D-W195 (paste adds beside) |
| D-W178 | **Plans on the calendar:** drag a plan onto a date to apply it. A highlighted applied plan offers shift or move, save back and remove. | D-W189 |
| D-W179 | **An applied plan shifts from its own sessions**, not from the library plan, so editing the plan afterwards changes nothing for a shift. |  |
| D-W180 | **Save-back's difference is a read**, so it works in a read-only window. |  |
| D-W181 | **Layout:** applied plans first in the sidebar; the builder's seven days fit a window of about 960 px. |  |
| D-W182 | **Changing the data folder in Settings.** | D-W246 (athletes) |
| D-W183 | A list of recent data folders. | D-W241 (the list of athletes) |
| D-W184 | **Garmin backups never go in the app folder.** |  |
| D-W185 | **After saving a plan that is on the calendar, the app offers to update it**, with a preview, as one change. Only future sessions that aren't frozen change. A session edited on the calendar is kept unless the user takes the plan's version. Fingerprints (`day_hashes`) tell a plan change from a calendar edit. A save back renews those of the days it wrote, added or removed only, so the plan's other changes are still offered. |  |
| D-W186 | **A plan applied before fingerprints existed** gets them at its next edit; until then a difference is shown as "may be your edit" and kept. |  |
| D-W187 | **Where the update is offered:** a bar in the plan builder, and *Update from plan…* on the calendar. Never a dialog by itself. |  |
| D-W188 | **Any number of sessions a day, of any sport.** A plan cell may hold several days. Only the final race day is protected: a day pushed onto it by a shift is a conflict that needs an answer. |  |
| D-W189 | **A date that already has a session of the same sport asks**, with *Add alongside* chosen; or replace, skip, move. Paste and drop just add beside. |  |
| D-W190 | **Time of day** (`slot`: am, pm, or none) orders a day's sessions. It is never sent to Garmin. | D-W318 (a start time) |
| D-W191 | **`.ics` ids with several sessions a day:** the first keeps the date's id, the next get `-2`, `-3`, so an update never duplicates. |  |
| D-W192 | **A plan made from the calendar** keeps several sessions a day. When a race date holds several, the longest one is the race. |  |
| D-W193 | **Save back is ticked row by row:** changed sessions (ticked), plan days no longer on the calendar and sessions added by hand (not ticked). A session taken in is linked to its new plan day. |  |
| D-W194 | **The plan builder has a draft and a *Save***: one save, one undo. Leaving with unsaved changes asks. |  |
| D-W195 | **A cell can hold several days.** Paste, drop and move put a day beside the others, never in their place. Moving the final race mark moves the one final race. |  |
| D-W196 | **Around the plan builder's draft.** Undo acts on the draft's own edits first. If the plan changed elsewhere, *Save* asks. Archive and duplicate work on the saved plan. | D-W540 (every editor asks) |
| D-W197 | **A choice for one day stands** even when another day changed the date it lands on. |  |
| D-W198 | **Halfway warnings only when a day asks for the split itself.** With the workout's default, an interval day is simply not split. |  |
| D-W199 | The order of the work toward sharing the app. | history |
| D-W200 | **The share file** (`.alex.json`): zones, types, sets, workouts and plans, in the workspace's shapes. Never the profile, settings, calendar or Garmin data. Ids and defaults may be left out; `assumptions` are shown and not stored. Its schema is generated from the workspace's. |  |
| D-W201 | **An export brings what it needs:** a plan's workouts, sets, zones and types. Zones name profile paces, so no personal number travels. |  |
| D-W202 | **Import: the recipient's own zones and types win** when the key exists. A workout, set or plan with the same id and other content is renamed by default, or replaced, or skipped. |  |
| D-W203 | **One preview, then one undoable change.** Errors block. A pace the recipient hasn't filled in is a warning. The preview shows assumptions and km per week at the recipient's paces. |  |
| D-W204 | **`python -m alex.exchange check FILE`** runs the same preview without the app: exit 0 fine, 1 blocking errors, 2 not a share file. |  |
| D-W205 | **Sharing on screen:** *Share…* on a workout, set or plan, *Share several…* in Settings, one import dialog. |  |
| D-W206 | **The welcome steps:** folder, start from examples, a share file or empty, paces, Garmin. Nothing about them is stored in the plan. |  |
| D-W207 | ***Empty* still brings the starter zones and types**, so the builders have something to pick. |  |
| D-W208 | **The examples are original**, with the plan "10K in 8 weeks". A test imports them and builds every day. |  |
| D-W209 | **The guide for share files** is `docs/exchange/README.md`, for people and AIs. A test checks its examples. |  |
| D-W210 | **Two imported workouts with one Garmin name are a warning**, because nothing clashes before a session exists. |  |
| D-W211 | **The welcome page imports without a preview** when nothing clashes; undo works. |  |
| D-W212 | **A misspelled pace name is an error**, not a missing pace. |  |
| D-W213 | **Share files are checked for types before being read.** At most 104 weeks and 5 MB. |  |
| D-W214 | **Replacing several workouts at once** carries sessions' own changes over one after the other. A speed type brings its base type. |  |
| D-W215 | **A copy to share is a `git archive`**, which leaves git-ignored files out. |  |
| D-W216 | **Deleting on Garmin takes an explicit list of ids**, shown first, run once, stopping at the first error. Never an activity. |  |
| D-W217 | **The Garmin library is read on request** into `garmin-cache/library.json`, with a calendar range of at most 3 years. Opening the page calls nothing. |  |
| D-W218 | **Filters work on that copy**; "not used since" says which range it knows. Steps are read one workout at a time. |  |
| D-W219 | **Before every delete, a backup of exactly those workouts.** If a full backup already holds them unchanged, they are copied from it. A failed backup stops the delete. |  |
| D-W220 | **The delete preview reads Garmin again.** Garmin's own workouts must be ticked one by one. Over 10 workouts, the phrase `DELETE <n>` is typed. |  |
| D-W221 | **Deleting workouts the plan links to is allowed**; the preview says so and the links are cleared. |  |
| D-W222 | **A restore** takes chosen workouts from a backup, doesn't upload again those the account already has, and puts the days back for all of them: future dates, all or none. So a restore that stopped can be run again. |  |
| D-W223 | **The Garmin account tab** on Sync, with presets, a table and a bar that counts the selection. |  |
| D-W224 | **The command line** can delete and restore too: preview unless `--execute`, with `--confirm "DELETE n"` over 10. It never writes a plan. |  |
| D-W225 | How the account tools were to be tried on a real account. | history |
| D-W226 | **Backup names say what they hold:** full, `-delete`, `-selected`, `-alex`. Only a full one counts as the day's backup. Backups made before a delete are never trimmed. |  |
| D-W227 | **The season chart** is drawn from the weekly totals the API already gives. A click moves the calendar. |  |
| D-W228 | **Printing is the browser's own**, from a sheet built on demand. The weekly totals match the calendar's. |  |
| D-W229 | **What can be printed:** the month or week on screen, another month, an applied plan, a phase, or two dates. |  |
| D-W230 | **The *This week* panel** shows today's session with its steps and the week. It showed planned km only. | D-W268 (km done too) |
| D-W231 | **Garmin at a glance** in that panel: login saved or not, last push, what is pending, the next workout. It never calls Garmin. |  |
| D-W232 | **The words of the km line** avoided "done". | D-W268 |
| D-W233 | **Find and replace** in a range or an applied plan: by workout or set; changes the workout, the set, halfway, strength or time of day. A preview lists every session and why some are skipped. One undoable change. Frozen days never change. |  |
| D-W234 | **A replaced set is the day's own change**, so the library and other days stay. A new workout drops the day's block changes, so such days are skipped unless asked. |  |
| D-W235 | **Copy a past block to a new race** makes a plan from the calendar, then opens *Apply*. Cancelling removes the plan again. |  |
| D-W236 | **Quick add is read by the server** (`alex/quick_add.py`), so its names and checks are the engine's. |  |
| D-W237 | **Quick add never guesses in silence and never creates anything.** Several matches or an unknown shape is an error that names the choices. |  |
| D-W238 | **Quick add fills the day editor**, never the calendar; the editor's *Save* writes. |  |
| D-W239 | **No Excel round trip.** Share files, `.ics`, printing and backups cover it. |  |
| D-W240 | **An athlete is a name for one data folder plus that person's Garmin login on this PC.** The data folder never records it. |  |
| D-W241 | **The list of athletes** is in the per-user `config.json`, with random ids (`a-…`). Folders inside each other, the app folder and the config folder are refused. | D-W534 (a file that can't be read) |
| D-W242 | **Garmin tokens are kept per athlete** in the config folder, never in a data folder. |  |
| D-W243 | **Switching athletes** checks the target first, is refused while Garmin is busy, forgets every Garmin state, and reloads. Other tabs follow. |  |
| D-W244 | **No automatic migration** from the time before athletes. | history |
| D-W245 | **The command lines follow one athlete** (`--athlete`), folder and login together. `app.py --data-folder` on a folder that is no athlete's runs with Garmin off. |  |
| D-W246 | **On screen:** the athlete's name in the header with a menu to switch, add, rename and manage. |  |
| D-W247 | **Removing an athlete from the list never touches the data folder.** It can forget the login on this PC. |  |
| D-W248 | **The first push records the Garmin account.** Another account can't change Garmin until the user says to use it from now on. |  |
| D-W249 | **The athlete list and logins are per PC.** The same synced folder is added on each PC. |  |
| D-W250 | **Miles are display and input only.** Everything stored, sent and computed is metric. |  |
| D-W251 | **A typed imperial value** is stored as km to 3 decimals, a pace per km to a tenth of a second. An input that wasn't edited keeps its value. |  |
| D-W252 | **Display:** distances to 1 decimal, totals to 0, paces to the second. Rep lengths are never converted. |  |
| D-W253 | **`mi` is a rep unit.** |  |
| D-W254 | **`{dist}` in a name** is the distance with its unit; `{km}` stays km. New patterns use `{dist}`. |  |
| D-W255 | **The server's texts follow the unit setting**; its numbers don't. |  |
| D-W256 | **Changing units re-sends only sessions whose text changes.** Frozen ones keep theirs. |  |
| D-W257 | **In miles, a bare total in quick add is miles**; `km` or `mi` typed wins. |  |
| D-W258 | **The unit setting belongs to the plan**, and changing it shows a preview first. |  |
| D-W259 | How units are tested: metric output unchanged, imperial numbers equal to metric. |  |
| D-W260 | **The Garmin login is encrypted per athlete.** Its key is in the system's password store, or made from an optional password that is stored nowhere and asked once per run. |  |
| D-W261 | **The Excel import, its tools and the clickable mock were removed.** |  |
| D-W262 | **Activities are only read from Garmin**, never written, and shown offline. |  |
| D-W263 | **The session holds the link and a headline** (`actual`). The full activity is in the athlete's `garmin-cache/`, never in `workspace.json`; it can be forgotten and read again. |  |
| D-W264 | Three levels of location. | D-W291 (only "none" exists) |
| D-W265 | **Matching by date and sport:** the same day first, then one day away within 30 %. The rest are extras. A new read never moves a link. | D-W529 (not before the session's day is over) |
| D-W266 | **Linking, unlinking and "not done" by hand** are undoable, also on frozen sessions. An activity unlinked by hand is never linked by itself again. |  |
| D-W267 | **The plan side of a comparison is what the watch had: steps, size, time and type.** Editing a workout never changes a past comparison. | D-W535 (a session corrected after *Unfreeze*) |
| D-W268 | **Done, short, long, missed, extra and other are computed**, not stored. Done = within 10 % or 0.5 km. | D-W490 to D-W523 (other sports) |
| D-W269 | **Reading is never automatic.** A prompt offers it when the last read is before today. A cancelled read keeps what it got. | D-W292, D-W295 (how much detail), D-W528 (how far back) |
| D-W270 | **The planned-vs-done record** holds planned steps, the summary, aligned steps and differences. Screens and AI answers are built from it. |  |
| D-W271 | **An AI reaches the app only through its HTTP API**, by a local server (`alex/mcp_server.py`) that finds the running app or starts it. |  |
| D-W272 | **Batch:** `POST /api/batch/preview` and `/apply`. Operations run in order on a copy and become one change. |  |
| D-W273 | **The preview is exactly what is written.** Kept 15 minutes, tied to the plan's version and athlete. A backup comes first. |  |
| D-W274 | **Batch limits:** 100 operations, 1,000 changed items, from today to two years ahead. Never a past day. |  |
| D-W275 | **The person confirms in the AI app**, not in the planner. A message in the app offers *Undo*. |  |
| D-W276 | **The change log says who:** a change by Claude is labelled, and Claude can only undo its own. |  |
| D-W277 | **No Garmin for the AI.** | D-W373 (reading activities), D-W380 (pushing) |
| D-W278 | **The AI sees the open athlete only.** It can't write the profile, zones, types or settings. |  |
| D-W279 | **AI access is set per PC:** off, read only, read and write (the default). | D-W534 (off when `config.json` can't be read) |
| D-W280 | **Activities reach an AI at a privacy level:** 2 (training only) or 3 (less detail). Never coordinates, Garmin ids, titles or notes. | D-W532 |
| D-W281 | **Schema 4.** Share files are written in the lowest schema that holds their items. |  |
| D-W282 | **Paces and heart rates can change from a date** (`profile.history`). A session uses the values of its date. A change sets values, never clears one. |  |
| D-W283 | **When the date comes**, past days freeze with their own values, then the change is copied into the profile. An edit made in a window opened before that keeps the new values it didn't touch. | D-W533 |
| D-W284 | **Planned changes can be edited and deleted; past ones only deleted**, which changes no session. |  |
| D-W285 | **A pace change on Garmin:** the sessions concerned are pending again. The same name may exist twice, once per period. |  |
| D-W286 | **Week notes** follow the rule of week labels: typed on the calendar first, else from the plan. Never sent to Garmin. |  |
| D-W287 | **Where notes show:** the week, *This week*, the plan builder, print, and one all-day `.ics` event. |  |
| D-W288 | **The new workout template** is a setting per sport. *Reset to built-in* removes it. |  |
| D-W289 | **Only *New workout* uses the template.** A deleted set or zone in it is left out with a warning. |  |
| D-W290 | **Pace history, the template and calendar notes never travel** in a share file. A plan's week notes do. |  |
| D-W291 | **No location is stored.** Coordinates are dropped before saving. |  |
| D-W292 | **A read fetches full details for the last 28 days only.** Older activities are fetched on request, except one whose numbers changed on Garmin: it is fetched again at once. | D-W295 (all at once) |
| D-W293 | **The first read of activities records the Garmin account** too, as the first push does. |  |
| D-W294 | **Garmin's place name is taken out of an activity's name.** A name left empty becomes the kind of activity. |  |
| D-W295 | ***Fetch details for N…*** fetches every activity still without details in the chosen range, in one run that can be cancelled. Edits still save meanwhile. |  |
| D-W296 | **Claude's week view is the plan only.** What was done comes from another tool, at the privacy level. |  |
| D-W297 | **A mouse click in quick add** completes the word, and fills the form only when it ends the line and nothing came from the editor. |  |
| D-W298 | **`garmin_workouts.json` keeps one workout per name** and lists the other version under `warnings`. A real push keeps both. |  |
| D-W299 | **No gaps when reading activities:** a read can't start later than the day after the last one. |  |
| D-W300 | **Moving a linked session** works out the days between plan and activity again; more than 3 days apart, the link is dropped. |  |
| D-W301 | ***Changes on Garmin* only reads Garmin.** Applying changes the plan; Garmin follows at the next push. |  |
| D-W302 | **Its range** is a week ago to four weeks ahead, or later if sessions were pushed further. At most 400 days. |  |
| D-W303 | **How a session is found on Garmin:** by its calendar item, else by its workout, nearest date first. |  |
| D-W304 | **Past days are information only** there. A session moved on Garmin onto a past day freezes with what was pushed. |  |
| D-W305 | **Choices:** moved: *Move* or *Keep*; removed: *Remove* or *Keep*. *Keep* is proposed for a final race, a session with a done activity, and one moved on both sides. |  |
| D-W306 | **Applying** backs up, makes the links true to Garmin, then makes one undoable change. A push right after changes nothing on Garmin. |  |
| D-W307 | **`POST /api/garmin/pull` and `/pull/apply`.** A check is used once and lives 30 minutes. A row without an answer is kept. |  |
| D-W308 | **Two guards:** another Garmin account gives no rows; when nothing pushed is found, everything is proposed as *Keep*. |  |
| D-W309 | **The push warns when it would undo a change made on Garmin.** It never blocks. | D-W385 (it blocks Claude's push) |
| D-W310 | **No automatic check** on start, no command line, no access for an AI. |  |
| D-W311 | **The screen:** Sync → *Changes on Garmin*. |  |
| D-W312 | **The language belongs to the PC** (`ui_language`; `auto` follows the browser). Never part of a plan. |  |
| D-W313 | API messages stayed in English. | D-W332 |
| D-W314 | The setup page stayed in English. | D-W334 |
| D-W315 | **FullCalendar needs no language file**; the browser gives the names of days and months. |  |
| D-W316 | **The French word list comes first:** a new term goes there before it is used. |  |
| D-W317 | **Google: the smallest permission** (`calendar.app.created`). The app makes its own calendar and touches no other. The user shares it in Google Calendar. |  |
| D-W318 | **Google login:** the user's own Desktop client, a loopback address, PKCE. The client and each login are encrypted in the config folder. Never retried by itself. |  |
| D-W319 | **An event's id is made from the session's id**, so nothing about events is stored per session. |  |
| D-W320 | **A session may have a start time** (`start`). It is shown and sent to Google, never to Garmin. |  |
| D-W321 | **Google sync: look first, then apply once.** Events made by others are never touched. An event that changed meanwhile stops the run. |  |
| D-W322 | **Past days are left alone** on the Google calendar. |  |
| D-W323 | **The plan wins:** an event edited or deleted in Google is put back. |  |
| D-W324 | **An event** has the session's name and duration as its title and the steps as its text, and no reminder. The `.ics` uses the same. |  |
| D-W325 | **The start time** is the session's, else the setting for afternoon sessions, else the weekday's. A second session follows the first. None: an all-day event. |  |
| D-W326 | **Nothing done, no profile, no Garmin data in events.** Week notes are on by default, session notes off. |  |
| D-W327 | **Event words are not translated**; units follow the setting. |  |
| D-W328 | **Google on screen:** a panel in Settings, a tab on Sync once set up, *Start* in the day editor. |  |
| D-W329 | ***Disconnect* forgets the login and keeps the calendar.** *Remove the calendar* deletes it. Always started by hand. |  |
| D-W330 | **No AI access to Google**, and no Google library: plain HTTPS requests. |  |
| D-W331 | **In French, the Google calendar is "agenda Google"**; the app's own is "calendrier". |  |
| D-W332 | **Every message a user may see has a `code` and `params`** beside its English text. The screens translate `api.<code>`. |  |
| D-W333 | **The English text stays in every answer**, for the command line, the AI and logs. Undo labels, Garmin texts and developer tools aren't translated. |  |
| D-W334 | **The setup page follows the language too.** |  |
| D-W335 | **Answers may carry extra code fields; requests stay strict.** |  |
| D-W340 | **The max HR log and the race-time predictor only read.** A value reaches the profile by a click. |  |
| D-W341 | **Where they are:** in Profile, *Max HR seen…* and *Predict race times…*. |  |
| D-W342 | Runs only. | D-W490 (rides have their own log) |
| D-W343 | **Max HR is the highest value held for 5 s** in an activity that shows no sign of a sensor error. The raw peak is shown too. |  |
| D-W344 | **The log never lowers the max HR.** It only offers a higher one. |  |
| D-W345 | **An activity can be marked real or wrong** (`garmin_sync.hr_marks`). Undoable, never shared. |  |
| D-W346 | **Race times by Daniels**, with Riegel and Cameron as checks. |  |
| D-W347 | **What a prediction is based on:** the best race or time trial of the last 8 weeks, else the newest. Fast stretches of training runs are listed to tick, never chosen by the app. A leg of a multisport race is neither an effort nor the next race. | D-W536 |
| D-W348 | **A range, not a probability:** wider for longer jumps, older efforts and stretches. The marathon's slow end is wider. |  |
| D-W349 | **Distances:** mile, 3K, 5K, 10K, half, marathon. |  |
| D-W350 | ***Use for paces…*** opens the pace comparison with that effort. |  |
| D-W351 | **Claude reads the estimates** with one tool, at the privacy level. It can't apply them. |  |
| D-W352 | **Units and language** follow the settings there too. |  |
| D-W353 | The order the sports were built in. | history |
| D-W354 | **Enabled sports** are in the profile; running alone when nothing is set. With one sport, no sport control shows. A sport with sessions ahead can't be turned off. Turning off deletes nothing. |  |
| D-W355 | **Turning a sport on** adds its default zones and types, as one undoable change. A starter library is offered, never added by itself. |  |
| D-W356 | **Enabled, not installed, is what counts** for new items, activity matching and profile checks. |  |
| D-W357 | **A session's size depends on the sport:** run km; bike a duration or km, never both; pool swim none; strength an optional duration. Outside running, a size is needed only when the workout has a Fill step. |  |
| D-W358 | **Totals are per sport**, in its own unit. Only time adds up across sports. No training-load score. |  |
| D-W359 | **Heart rates are shared; a sport may have its own** max and threshold. |  |
| D-W360 | **The app works values out and sends numbers:** watts, a pace, a time. Never a % of FTP or a Garmin zone number. |  |
| D-W361 | **A repeat may hold a repeat for bike and swim.** Not for running. | D-W390 (strength: one level) |
| D-W362 | **Zone and type keys are unique across sports**, and a workout uses only its own sport's. |  |
| D-W363 | **Sport screens are modules** in `web/sports/`. No other file names a sport; a test checks it. |  |
| D-W364 | **New schema numbers only add optional keys:** 5 sizes, 6 strength, 7 bike, 8 swim, 9 multisport. |  |
| D-W365 | **Swim lengths are in the pool's unit.** The profile has a pool; a workout may name its own. |  |
| D-W366 | **Open water is planned but never sent** as a swim workout to Garmin. |  |
| D-W367 | **Two sports on one day are two sessions.** | D-W482 (they can be joined) |
| D-W368 | **Garmin's exercise list is never in the repo.** Strength sessions have exercise lines. |  |
| D-W369 | **Profile has a tab per sport** when more than one is on. |  |
| D-W370 | **Libraries have a sport switch** when more than one is on. |  |
| D-W371 | **Garmin fixtures** are workouts made on Garmin's website, with personal fields removed. Modules are tested both ways against them. |  |
| D-W372 | **Left as they were:** the `.ics` identifiers, workouts found by name, Garmin's own plans. |  |
| D-W373 | **Claude may ask for a read of activities** (`sync_activities`). The answer is counts only. |  |
| D-W374 | **Multisport and triathlon** build one Garmin workout from several parts. |  |
| D-W380 | **Claude may push** when allowed: preview, push, status. Still no login, clean-up, removal, restore or delete. |  |
| D-W381 | **A push by Claude is confirmed in the chat**, after the whole list, and by the AI app's own prompt. |  |
| D-W382 | ***Claude can push to Garmin*** is a setting per PC, off by default. |  |
| D-W383 | **Claude's push covers today to 27 days ahead.** |  |
| D-W384 | **It is the same push as the button**, with the user's settings. Every change is in the preview. |  |
| D-W385 | **Refused** when a session was moved or removed on Garmin, and for a plan never pushed by hand. |  |
| D-W386 | **Own routes** (`/api/ai-push*`). The Garmin routes stay closed to an AI. |  |
| D-W387 | **The push runs in the app**; the tool waits 45 s at most, then asks for its status. |  |
| D-W388 | **Answers hold the plan's names and dates**, never Garmin ids, the account or Garmin's error texts. |  |
| D-W389 | **My exercises:** a list in the plan (name, Garmin exercise, per side, cue). Lines point to it. |  |
| D-W390 | **A strength workout is made of exercise lines** and rounds. One level of rounds; a line in a round has no sets of its own. |  |
| D-W391 | **Strength has no zones, targets, km, Fill or halfway.** The rest is the line's, else the workout's, else the athlete's setting. |  |
| D-W392 | **Garmin's exercise list is read without a login**, kept for 30 days on this PC, in the app's language. |  |
| D-W393 | **A Garmin match is suggested, never made in silence.** A line without one keeps its session off Garmin and nothing else. |  |
| D-W394 | **How strength goes to Garmin:** sets as a repeat; "each side" as a note; a hold per side as two steps; metres as lap button with a note; only a plain weight as kg. |  |
| D-W395 | **Strength counts sessions and time**, never km. |  |
| D-W396 | **The old "+ strength" labels** can be turned into sessions, future days only. |  |
| D-W397 | **A done strength session** is linked and shown. | D-W487 (line by line) |
| D-W398 | **Strength tests** use a made-up exercise list. |  |
| D-W399 | **One size at a time.** Both, or one the sport doesn't have, is refused. A new session starts at 10 km (6 mi) or 1:00. A duration can be typed 1:15, 1h15, 1h or 45. |  |
| D-W400 | **A sport counts in the week's km** when its usual size is a distance. |  |
| D-W401 | **The default sport counts only while it is enabled.** |  |
| D-W402 | **A disabled sport's items stay** readable and editable; new ones are refused. |  |
| D-W403 | **Default zones and types are added only when the plan has none** of that sport. |  |
| D-W404 | **A Fill by time** is rounded to 5 min, at least 5 min. |  |
| D-W405 | **An import turns a sport on only when the user ticks it.** Claude can't. |  |
| D-W406 | **A snapshot keeps the sport's own Garmin fields** (`extras`), which the core doesn't read. |  |
| D-W407 | **One file per sport for the screens**, with optional hooks described in its header. |  |
| D-W408 | **The last rest is left out** after the last exercise line or round, also when a cool-down follows. |  |
| D-W409 | **Exercise names are unique**, ignoring case and accents. A load over 1,000 kg becomes text. |  |
| D-W410 | **Only the app's screens start a read of the exercise list.** Never the server by itself, an AI or a test. |  |
| D-W411 | **A strength session that can't be sent is left out with its reason**; the rest of the push goes on. |  |
| D-W412 | **Two edited strength sessions with one name:** the first is sent, the others left out with a reason. | D-W476 |
| D-W413 | **Done strength:** Garmin's active sets are counted. On another day than planned, it is linked by itself only if a duration was typed. |  |
| D-W414 | **Pasted lines:** "3x8-10" is 8 reps with "8-10 reps" as a note. |  |
| D-W415 | **Turning old labels into sessions** changes plans only when ticked. Past days keep their text. |  |
| D-W416 | **Claude and exercises:** `find_exercise` reads the copy on this PC. A Garmin match must come from it. Claude can't delete an exercise. |  |
| D-W417 | **A past strength session keeps its lines, time and texts.** | D-W450, D-W535 (every sport) |
| D-W418 | **What Garmin has stays** when a session can no longer be sent, and the push says so. |  |
| D-W419 | **A strength session made from a label on the race day** belongs to no plan day. |  |
| D-W420 | **Reps are whole numbers**; a time is at least 1 s. |  |
| D-W421 | ***+ Exercise* is one box** for a name or a whole line. A new exercise is saved with its workout. Changing a saved exercise's match applies everywhere at once. |  |
| D-W422 | **A disabled sport's workouts are hidden**, not deleted. *New* asks for the sport when several are shown. |  |
| D-W423 | **Sport marks, tabs and totals show only with two or more sports.** |  |
| D-W424 | **The offer to turn labels into sessions** shows while a coming session still has one. |  |
| D-W425 | **Typed work never vanishes.** *Save* takes in a line still in the box, and stops when it can't read it. |  |
| D-W426 | **Suggestions** close once an amount is typed. Lines that can't be read stay in the paste panel. |  |
| D-W427 | **Rest "none"** is allowed on a line, not as a workout's rest. |  |
| D-W428 | **Exercise names have at most 80 characters.** |  |
| D-W429 | **French strength words:** a round is "tour"; the type is "Musculation". |  |
| D-W430 | **An invalid number gets a red border**, for every sport. |  |
| D-W431 | **A long strength session prints in full.** Exercises typed in a plan day are saved at once, the plan at its own *Save*. |  |
| D-W432 | **A Fill after a repeat without its last rest** counts what is really sent. In a run, a repeat that ends with a set leaves out the set's last step, a rep too. | D-W537 (bike) |
| D-W433 | **The bike profile:** FTP, own max and threshold HR, average speed (28 km/h unless typed), power or HR to send. |  |
| D-W434 | **What a ride sends:** the wanted value if the profile has it, else the other, else no target with the zone's name as a note. A missing value is never an error. |  |
| D-W435 | **One warning in Profile** while no bike zone can be sent. |  |
| D-W436 | **Bike zones:** seven levels and Sweet spot, by % of FTP; HR for the lower ones. |  |
| D-W437 | **Default bike types**, translated when the sport is turned on. |  |
| D-W438 | **Watts are whole**, at least 1 W apart; over 1000 W a warning. |  |
| D-W439 | **FTP can change from a date**, like run paces. One date may hold both sports' values. |  |
| D-W440 | **FTP from a test:** 20 min × 0.95, ramp × 0.75, 8 min × 0.90. |  |
| D-W441 | **Cadence belongs to the step**, not the zone. |  |
| D-W442 | **One average speed** for every estimate; a typed size wins. |  |
| D-W443 | **A session whose name has its duration** doesn't repeat it in a calendar title. |  |
| D-W444 | **Repeats inside repeats are sent as such**; sets with a rest between them are sent flat. |  |
| D-W445 | **Ride and Interval are the same step on Garmin.** |  |
| D-W446 | **What counts as a ride:** road, virtual, cyclocross, e-bike and others; not motorcycling. |  |
| D-W447 | **A new ride starts at 1:00.** |  |
| D-W448 | **Quick add reads 1h15, 1h and 2h30.** |  |
| D-W449 | **Bike zone limits:** HR 30 to 130 %. A zone the wrong way round sends no target. |  |
| D-W450 | **A pushed session keeps its day**, whatever its sport: time, type, quality, texts and km stay with the Garmin link. | D-W535 |
| D-W451 | **A dated change with two sports' values** lets one side be deleted after it was applied. |  |
| D-W452 | **Limits:** 24:00 for a duration, 300 km for a ride. A file with more still opens. |  |
| D-W453 | **Quick add:** "SST 90 min" is the set's length; "SST 2h 20 min" is a 2-hour ride with 20-minute reps. |  |
| D-W454 | **Claude's `scale_km` leaves sessions sized by time**, and rides, unless the sport is given. |  |
| D-W455 | **Small texts:** "no target" for a zone without a value; a past ride saved as a workout comes back with Interval steps. |  |
| D-W456 | **Screens:** a size is never carried to another sport; the first set of a ride is its main set; a new ride takes the shortest time that fits. |  |
| D-W457 | **Bike answers:** a new ride is Endurance; every block shows its time. |  |
| D-W458 | **Leaving with unsaved work asks first**, whichever way out: workouts, sets, types, a zone, a day. The *Cancel* button of a dialog drops it without asking. |  |
| D-W459 | ***+ Add set* when the sport has none:** make one and come back, or add the examples. |  |
| D-W460 | **Claude's preview of a ride** is at 1:00 or the shortest time that fits. |  |
| D-W461 | **A pool swim is made of lines** and rounds. No library of swim sets. |  |
| D-W462 | **A line has no unit of its own**; it is the pool's. Nothing converts a line. A typed unit that differs is refused. |  |
| D-W463 | **Threshold pace (CSS) is stored per 100 m**, shown per 100 of the pool's unit. |  |
| D-W464 | **The pool isn't dated.** Changing it applies at once to coming swims without their own. |  |
| D-W465 | **Without a CSS nothing is blocked:** efforts are sent, CSS zones send no target, estimates use 2:00 per 100 m. |  |
| D-W466 | **Rest has four forms:** a time, a send-off (`@1:50`), the lap button, none. `after` is the rest after the last rep. |  |
| D-W467 | **Reps go to Garmin as a repeat** without the last rest, then the rest after. |  |
| D-W468 | **Open water is a flag on the workout**, with a duration and a text. It shows as *plan only*. A pushed swim that becomes open water is removed from Garmin. |  |
| D-W469 | **Swim totals are in the profile pool's unit.** Open water adds no metres. |  |
| D-W470 | **A done pool swim compares distance** (±10 %, at least 100 m). |  |
| D-W471 | **Swim lines are read by one reader**, in English and French. Words it doesn't know are never dropped. |  |
| D-W472 | **A shared swim workout carries its pool.** |  |
| D-W473 | **Six starting swim zones**, and types without a default zone. |  |
| D-W474 | **Better to refuse than to misread.** A bare number after "rest" is refused; `4x50s` is seconds, with a warning; `1 500` is refused. |  |
| D-W475 | **The rest after the last rep** is written `then 1:00`, `then lap`, `then none`. The last line of a workout sends none. |  |
| D-W476 | **Two swim or strength sessions with one Garmin name:** one is left out with the reason, never the whole push. |  |
| D-W477 | **A warning on a line that was read** stays until dismissed. |  |
| D-W478 | **Swim screens:** what is sent by default sits with the CSS and the pool. |  |
| D-W479 | **A done swim shows its pace per 100** and isn't judged step by step. |  |
| D-W480 | **An imported swim keeps its pool** unless the reader's is the same. |  |
| D-W481 | **A pool swim has no duration.** One left over from open water is cleared. |  |
| D-W482 | **A brick is two normal sessions joined**, not a new kind of session. |  |
| D-W483 | **Done sessions add nothing to the plan file.** Details live in the activity cache. |  |
| D-W484 | **Runs are compared as before**, also a run with watts. |  |
| D-W485 | **A ride's steps are judged against the target they had:** watts by watts, HR by HR. A power target without watts isn't judged. |  |
| D-W486 | **A ride's chart** shows power as a 30 s average, with HR. |  |
| D-W487 | **Done strength is listed line by line**, never judged. 0 reps means "not counted". |  |
| D-W488 | **Reading a strength activity takes 6 requests.** The watch's guess of an exercise is never kept. |  |
| D-W489 | **A done swim line by line** isn't built: it needs a real pool swim to look at. |  |
| D-W490 | **The bike has its own max HR log**, from rides only. |  |
| D-W491 | ***Get FTP from Garmin*** reads one number on a click and saves it on a second one. Never written to Garmin. |  |
| D-W492 | **Claude gets done numbers for every sport** at levels 2 and 3; exercise names and line texts at level 2 only. |  |
| D-W493 | **One key, `multi`, joins sessions** and plan days. What belongs to the whole is on the first leg. |  |
| D-W494 | **Move, copy, catch up and unfreeze take every leg.** Delete takes the one named. One leg left is a plain session. |  |
| D-W495 | **The app never joins sessions by itself.** |  |
| D-W496 | **A leg is a run, a ride or a swim.** Each sport says whether it can be one. |  |
| D-W497 | **One Garmin workout**, made by joining the legs' own. |  |
| D-W498 | **Each leg's link keeps its own version**, plus the version of the whole. |  |
| D-W499 | **Transitions are on unless turned off.** The gaps between legs are for the calendar, never sent. |  |
| D-W500 | **With an open-water leg nothing is sent** unless the user ticks *send the others*. |  |
| D-W501 | **A multisport session never stops a push**; it is left out with its reason. |  |
| D-W502 | **Race days:** seven distances, targets from the athlete's zones, times from each sport's estimate. |  |
| D-W503 | **All legs of a plan's final race stay on race day.** |  |
| D-W504 | **One calendar event for the whole**, with the gaps in its length. |  |
| D-W505 | **Quick add of legs:** `brick … + …`, or `>` between them. |  |
| D-W506 | **A done multisport activity leg by leg** isn't built; until then no leg is called missed by mistake. |  |
| D-W507 | **Watts at 0 for a whole ride** count as no power meter. |  |
| D-W508 | **A ride's steps on the chart** are placed by elapsed time, so a stop doesn't shift them. |  |
| D-W509 | **Weights of a done set aren't shown**, because their unit isn't known for sure (`GARMIN_WEIGHT_KG`). |  |
| D-W510 | **A strength activity read without sets** shows neither sets nor its single lap. |  |
| D-W511 | **The whole has its own Garmin name** (`garmin.multi_name`). A workout never turns from one sport into multisport on Garmin: it is replaced. |  |
| D-W512 | **Legs moved apart on Garmin** are one row, with *Keep* proposed. |  |
| D-W513 | **Closing a joined session with unsaved changes asks first**, like any session (D-W458). The actions of its menu apply at once. |  |
| D-W514 | **Two sessions joined** take the order swim, bike, run. |  |
| D-W515 | **Race workouts have no target of their own**; the day's zone is used. |  |
| D-W516 | **A race day added to a plan** is saved at once, because it can add workouts. |  |
| D-W517 | ***Race day…* shows on a new session and in the plan bar.** It starts at 08:00. |  |
| D-W518 | **Quick add of several legs** is for a new session. A workout whose own name starts with "brick" wins. |  |
| D-W519 | **When the watch recorded one activity for the whole**, a leg without a link says so and isn't "missed". |  |
| D-W520 | **A duathlon's two runs** are linked in the order they were done. |  |
| D-W521 | **A leg sent alone** goes as an ordinary workout. A clash of names leaves it out. |  |
| D-W522 | **A plain run keeps its name** before a leg sent alone. |  |
| D-W523 | **A run done on another day shows on both days.** The session keeps the link; totals don't change. |  |
| D-W524 | **A Progression always reaches its target.** When the next step of the day runs at that pace or faster for a minute or more, the stages lead up to it. Otherwise the last stage is at the target. |  |
| D-W525 | **A push puts the new version on Garmin before the old one leaves.** If the new one can't be uploaded or scheduled, the old one stays, the message names the day, and the next push finishes. |  |
| D-W526 | **A push never deletes a workout that a session outside its dates is linked to.** *Prune* keeps the workout of a session that changed since its push. |  |
| D-W527 | **What the automatic backup must hold:** every workout the push updates or deletes, with its steps; else nothing changes. Others may be missing, but with more than one in ten the backup isn't the first or the day's. |  |
| D-W528 | **Every read of activities starts 3 days before the last day read**, since a watch may sync late. When the list of activities is lost, any read covers at least the last 28 days and says so. |  |
| D-W529 | **An activity never takes a session of a later day before that day is over**, by any rule. By hand, it can. |  |
| D-W530 | **Two athletes of one computer may use one Garmin account.** The preview names the other one, and the workouts their plan is linked to are left alone. An AI is told without a name. |  |
| D-W531 | **Requests from another site are refused, reads included.** Such a site may only open the app's pages by a link, and can't show them in a frame. |  |
| D-W532 | **Level 3 is called "less detail", not "anonymous"**: who asks for a range of days can work out the dates. |  |
| D-W533 | **A profile edited from before a pace change took effect is merged when it is saved.** What was typed wins; the rest keeps the new values. |  |
| D-W534 | **A `config.json` that can't be read is never written over by a setting.** A copy is kept beside it, AI access is off, and only the setup page can begin a new list. |  |
| D-W535 | **A past day that was pushed is what was pushed:** name, steps, km, time, type, quality and texts, even if the session was edited since. **A correction made after *Unfreeze* counts instead**, in planned vs done too, and nothing changes on Garmin. Unfrozen and not corrected, the day is what was pushed. |  |
| D-W536 | **A race result nobody can have run is kept with a warning and never used**: faster than 2:10 per km from 1 km up, than 1:30 under it, or slower than 30:00. |  |
| D-W537 | **On the bike, "none after the last" leaves out only a recovery** when the repeat ends with a set or a repeat. When that one ends with an effort, nothing is left out and a warning says so. |  |
| D-W538 | **A plan with a day that doesn't exist** (February 30) can't be read, and the newest good backup is offered. A race result on such a day is refused when the profile is saved; a file that has one still opens. |  |
| D-W539 | **A read-only window writes nothing:** an older file is brought up to date in memory, and saved by the first change made with the lock. A lock file that disappears is written again if nobody else was there. |  |
| D-W540 | **No editor writes over a change made elsewhere without asking.** *Save* lists what changed and offers *Back to editing*, *Take the new version* or *Keep mine*. With nothing typed, the new version shows. What was deleted can be saved as a new one. |  |
| D-W541 | **`Ctrl+Z` and `Ctrl+Y` never touch a saved change behind an open dialog or an unsaved draft**, except one that was saved from that dialog. The buttons at the top always work. The plan builder's draft takes the keys itself. |  |
| D-W542 | **A comma in a number box is a decimal sign.** With the app in English, one to three digits, a comma and three digits ("1,000", "42,195") can mean two numbers: it is refused, never guessed. |  |
| D-W543 | **The button of a dialog with a preview stays off until the preview of the current choices is there**: apply, shift or update a plan, find and replace, copy a past block. |  |
| D-W544 | **A value that a box refuses stops the save at that box.** It is never left out in silence. |  |
| D-W545 | **The app says that there is a new version, and never installs it.** It asks GitHub for the latest release's number once a day, on unless switched off, and sends nothing about the user or their version. A failure is silent, and the address of the release is made by the app, never taken from the answer. |  |

## D-V

Checks made by `alex/validate.py`.

| # | Decision | Changed by |
|---|---|---|
| D-V01 | **`alex/validate.py` is pure** and returns issues `{severity, where, message}`. The core owns ids, references, blocks, days, plans and weeks; the sport module owns the rest. |  |
| D-V02 | **An error is reported once, where it is.** A day that uses a broken workout, set, zone or type isn't built again. A frozen day only gets checks of its own. The validator never raises. |  |
| D-V03 | **Sport modules validate through the interface**; `installed_sports()` lists them. |  |
| D-V04 | **Errors and warnings.** Errors: what can't be built or sent. Warnings: a VO2max recovery outside 50 to 90 %, halfway in the sets, a name over 60 characters, paces out of order, an override that changes nothing, a race result nobody can have run, a last recovery to skip that isn't there. |  |

## Unused numbers

These were never given: D-W114 to D-W119, D-W126 to D-W129, D-W136 to D-W139, D-W155 to D-W159, D-W336 to D-W339 and
D-W375 to D-W379.

## Old codes

Comments, test names and test files also cite the piece of work a feature was built in. The codes say nothing about how
the app works; this list only makes them readable.

| Code | Work |
|---|---|
| WPD | Data contracts: the schema, `alex/model.py`, the sport interface |
| WP0 | First test harness |
| WP1 | Engine on blocks |
| WP2 | Data model and store |
| WP3 | Validation |
| WP4 | Local API and launchers |
| WP5 | Front-end shell and shared components |
| WP6, WP6b | Profile, zones, settings; comparing pace methods |
| WP7 | Set builder |
| WP8 | Workout builder and library |
| WP9 | Calendar |
| WP10, WP10c | Plan builder and library; several sessions a day |
| WP11 | Weeks and phases |
| WP12 | Garmin sync screen |
| WP13 | Excel round trip (never built) |
| WP14 | Share files, first start, packaging |
| WP15 | Removal of the Excel import |
| WP16 | Reviews |
| WP17 | Several sports, in the steps M0 to M8 below |
| WP18a, WP18b | Changes made on Garmin taken into the plan; planned vs done |
| WP19a, WP19b | Garmin account tools: backup; library, delete, restore |
| M0 to M8 | M1 core for several sports, M2 and M3 strength, M4 review, M5 bike, M6 swim, M7 done sessions per sport, M8 bricks and triathlon |
| QoL-1 to QoL-7 | Frozen past days; autosave and undo; one PC at a time; "not on Garmin yet" marks; issues list; where-used and impact; keyboard and multi-select |
| QoL-8 to QoL-14 | Season chart; *This week*; find and replace; quick add; copy a block to a new race; printing; Garmin at a glance |
| QoL-15 to QoL-20 | Miles; paces from a date; French; completed activities; week notes; the new-workout template |
| QoL-21 to QoL-23 | Google calendar; AI access; several athletes |
| BK, SW, MS, PD with a number | Design points of the bike (D-W433 to D-W448), swim (D-W461 to D-W473), multisport (D-W482, D-W493 to D-W506) and done sessions per sport (D-W483 to D-W492) |
| Other short codes: `B2`, `T1`, `G4`, `S5`, `R3`, `m12`, "wave", "fix pack" | Steps of a piece of work or points of a review. They have no list; read them as "see the code here" |
