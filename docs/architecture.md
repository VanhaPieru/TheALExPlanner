# Architecture

How the app is built, for someone who opens the code for the first time.

## The parts

```
browser (web/)  ──HTTP──►  alex/api.py  ──►  alex/appstate.py  ──►  alex/store.py  ──►  workspace.json
                                │                (open athlete, lock)     (one write path)
AI app ─► mcp_server.py ─HTTP─►┤
                                ├──►  alex/ops.py, engine.py, plans.py, validate.py, sports/    (pure rules)
                                └──►  garmin_sync.py, google_sync.py    (the network, only when the user asks)
```

Everything runs on the user's own computer. `app.py` starts a small web server that answers on `127.0.0.1` only, and opens
the browser on it.

Five rules shape the code:

1. **One engine.** Every rule about workouts lives in Python. The browser asks the API and shows the answer; it computes no
   workout, name, zone or distance.
2. **One write path.** Only `Store.apply_change` writes `workspace.json`.
3. **The core names no sport.** What differs between running and swimming goes through a sport module
   ([sports/README.md](sports/README.md)).
4. **The network is asked for.** Garmin and Google are called only after a click, or a request of the user's AI app. Planning
   works offline.
5. **No personal data in the app folder.** The app refuses a data folder inside it.

There is no build step and no Node.js: the front end is plain ES modules.

### The code by job

| Job | Files |
|---|---|
| Start, find a running copy | `app.py`, `alex/instance.py`, the launchers `Start ALEX Planner.bat` and `start.command` |
| HTTP | `alex/api.py` (routes, answers, guards) |
| The open athlete, lock timer, freeze pass, `.ics` auto-export | `alex/appstate.py` |
| Saving, backups, undo, lock file | `alex/store.py`, `alex/schema_check.py` |
| The data | `alex/model.py` ([data-model.md](data-model.md)) |
| What a change does (pure) | `alex/ops.py`, `plans.py`, `find_replace.py`, `quick_add.py`, `race_day.py`, `multisport_ops.py`, `batch.py`, `exchange.py`, `phases.py`, `units_switch.py` |
| From blocks to steps and names (pure) | `alex/engine.py`, `alex/profile.py`, `alex/multisport.py`, `alex/sports/` |
| Checks (pure) | `alex/validate.py` |
| Past days | `alex/freeze.py` |
| Garmin | `garmin.py` (client, kinds of error), `garmin_login.py`, `garmin_sync.py` (push), `garmin_shared.py` (two athletes with one account), `garmin_pull.py` (changes made on Garmin), `garmin_tools.py`, `garmin_library.py`, `garmin_exercises.py`, `multisport_garmin.py` |
| Google | `google_cal.py`, `google_sync.py`, `secret_file.py` |
| Files to take away | `exports.py`, `ics.py`, `event_text.py` |
| Done activities | `activities.py`, `activities_read.py`, `matching.py`, `planned_done.py`, `fitness.py`, `hr_readings.py` |
| AI access | `mcp_server.py`, `alex/mcp_server.py`, `ai_access.py`, `ai_activities.py`, `ai_push.py` |
| Texts and units | `messages.py`, `ui_language.py`, `units.py` ([language-and-units.md](language-and-units.md)) |
| The update check | `updates.py` |
| Command line | `plan.py`, `python -m alex.garmin_tools`, `python -m alex.exchange` |

"Pure" means no file, no network and no clock: today's date is passed in. A test checks it for the engine.

## One write path

A change is data: a label, and a list of patches. Each patch names an object by its path and gives it whole, before and
after.

```json
{
  "label": "Move Easy run to Thursday",
  "patches": [
    {"path": ["calendar", "c_7f3a9c01"], "before": {"date": "2030-03-06"}, "after": {"date": "2030-03-07"}}
  ]
}
```

(The example shows one field; the real patch holds the whole session.) `before: null` creates, `after: null` deletes. The
store fills in `before` itself. Because objects are whole, the reverse of a change is the same patches swapped, in reverse
order. That is all undo needs.

`Store.apply_change`, under one lock:

1. The workspace lock is ours, the caller's etag is current, and the file on disk is the one we last wrote.
2. No patch touches a frozen day, except its free texts.
3. Apply the patches to a copy and check it against the schema.
4. Take a backup if one is due.
5. Write a temporary file and swap it in. Compute the new etag.
6. Record the reverse for undo and clear redo.
7. Run the hooks: the `.ics` auto-export.

A change without effect isn't saved or recorded. What the user sees as one action is one change, even when it moves forty
sessions, so it is one undo.

**Undo and redo** go through the same steps, checks included. The last 50 changes can be undone. The list lives in memory:
a restart, a reload from disk, a restored backup or a lost lock clears it.

**System changes** aren't undoable and don't show in the list: freezing past days, the links written by a push, the
links to activities. An undo never rolls these back. It restores what the user wrote and keeps the fields that belong to
the system as they are now. The other way round, a write from the browser can't set those fields; what it sends in them is
ignored. The marks on heart-rate readings and the list of unlinked activities are user changes on fields of their own, so an
undo of one never touches the other.

**Garmin and Google are never undone.** After an undo, the calendar shows what differs from Garmin and a new push repairs it.

## Files, backups and the lock

```
<data folder>/                  one per athlete, chosen by the user, outside the app folder
  workspace.json                everything planned
  workspace.lock                who has it open
  backups/                      the last 50, with their reasons in index.json
  exports/                      plan.ics, Garmin files, share files
  garmin-backups/               backups of the Garmin account
  garmin-cache/                 the workout library as last read, and what was read of done activities

<config folder>/                one per computer user
  config.json                   the athletes, the open one, language, AI access, the update check's switch
  update_check.json             what the last update check found
  config-unreadable-<date>.json a copy of a config.json that couldn't be read
  garmin/<athlete id>/          the Garmin login, encrypted
  google/                       the Google app's own file, and <athlete id>/ with each login, encrypted
```

The config folder is `%APPDATA%\ALEX Planner` on Windows, `~/Library/Application Support/ALEX Planner` on macOS and
`$XDG_CONFIG_HOME/alex-planner` elsewhere. `ALEX_PLANNER_CONFIG_DIR` overrides it.

### Backups

- At most one every 10 minutes of editing, taken before the first save after that time.
- Always before a risky change: applying, updating, shifting or removing a plan, a bulk change over 20 sessions, an import,
  a restore, a change made by an AI, a new schema version.
- The 50 newest are kept.

A restore puts everything back except the link to the Google calendar: that calendar still exists, so its link must too.

### The lock

A data folder may be on OneDrive and open on two computers. One edits, the others read.

`workspace.lock` holds the computer's name, its user's name, a random session id and a time refreshed every 60 seconds. A
lock is stale after 10 minutes without a refresh, or at once when the same computer's process is gone.

| Lock found | What happens |
|---|---|
| None, or a stale one from this computer | Opens for editing |
| Fresh, from another computer | Opens read-only, and offers to take over |
| Stale, from another computer | The same, and says it wasn't closed properly |

*Take over* reads the file again, then writes its own lock. The other window sees it within a minute and turns read-only.
Nothing is lost there, since every change was saved at once.

**A read-only window writes nothing**, not even the `.ics` file. It brings a plan of an older schema up to date in memory
only. The first save by the window that holds the lock backs the file up and writes the new shape.

**A lock file that disappears**, deleted by a clean-up or a sync service, is written again. This is done only while
`workspace.json` is the one the app knows and no other holder was seen. Undo stays.

### Changed on disk

Files have no real locks across a sync service, so the last guard is in the save. The store remembers the size, time and
hash of the file. If they differ before a save, the save is refused (409) and the page offers to reload. There is no merge.
Conflict copies left by the sync service are reported and never deleted.

### The etag

The etag is a hash of the data folder's path and the saved file. The path is in it so that two athletes with the same plan
don't share one. Each write from the page sends the etag it last saw. If another tab wrote since, the answer is 409. An etag
replaced only by a system change, such as freezing at midnight, stays valid.

A profile is saved whole. So when a planned pace change took effect after the page read it, the save is merged
(`profile_rebased` in `alex/ops.py`): what was typed wins, and the rest keeps the new values.

## Frozen past days

Editing a warm-up or a pace changes today and later. It must not change what was already done.

- **When.** A session is frozen once its date is before today, by the computer's clock. This runs when the app opens, at the
  first request after midnight, and before a check for Garmin. The pass holds the store's lock from its reading to its
  writing, so an edit saved at that moment is kept.
- **What is kept.** A snapshot: name, distance, summary, description, type, quality, time estimate and steps. If the session
  was pushed, all of these are what was pushed, even when it was edited since, because that is what the watch had. Two
  exceptions are kept as they are: a session given another sport since the push, and one corrected after *Unfreeze*.
- **Days from an older version** may lack the type, the quality or the time. The pass adds them, to links and to frozen days,
  while the library still builds the same version. After that, the day shows today's estimate, which is never stored.
- **What is shown.** A frozen day is always drawn from its snapshot, in the calendar, the weekly totals and the exports. Its
  workout may even be deleted.
- **What can still change.** The note, the strength text, the time of day, and the week's label, phase and note.
- **Everything else answers 409.** A bulk change leaves frozen days out and lists them.
- **A session put on a past date** is frozen at once. So is one that an undo or redo puts there.
- **The snapshot is the server's.** One sent by a client is ignored.

Two actions open a frozen day, one session at a time. *Unfreeze* lets the user edit it, and the next pass freezes it again.
A pushed day that wasn't changed freezes as the watch had it. One whose workout, size, blocks or halfway mark was changed is
marked `corrected`, and freezes as it then is. A note, a time of day or a start time is no correction, and undo takes the mark
away with the change. *Catch up* moves a missed session to today or later in one change, without the mark. An AI can do neither.

What this means for a push is in [sync.md](sync.md#push).

## Athletes and logins

An athlete is a name for one data folder, plus that person's Garmin and Google logins on this computer. It isn't a user
account: anyone who uses the computer's account can open every athlete.

- One athlete is open at a time. Nothing is shared between two of them.
- The list is in `config.json`. **A data folder never knows its athlete**, so the same folder can be opened from two computers
  that name it differently.
- An id (`a-` and eight characters) never changes and names the login folder. That folder is worked out from the id and
  never stored, so it can't be pointed at another athlete's.
- Two athletes can't share a folder, and one's folder can't be inside the other's.
- Adding, renaming or removing an athlete changes `config.json` only. It never touches a data folder.
- A folder that isn't there is an error, never a new empty plan: it may be a drive that isn't synced yet.
- `app.py --data-folder` on a folder that is no athlete's opens it with Garmin off.
- A row of the list that can't be read isn't shown, and stays in the file.

**When `config.json` can't be read**, the app keeps a copy beside it and says so: in the window of the launcher, on the setup
page, among the issues and in `plan.py`. It lists no athlete, AI access is off, and any change of the file is refused (409).
The plans aren't touched. Only the setup page can begin a new list. An athlete added there gets a new id, so the logins have to
be made again, and AI access stays off until it is turned on.

**Switching** prepares the new folder first, then releases the old lock and clears everything held in memory: the Garmin and
Google clients, checks waiting to be run, a login waiting for its code, AI previews, undo. It is refused while a Garmin
operation runs. Other tabs reload; if one writes first, its etag is wrong and it gets a 409.

**The logins** are encrypted files (`alex/garmin_login.py`, `alex/secret_file.py`):

- The key is random and kept in the system's password store (Windows Credential Manager, macOS Keychain, Linux Secret
  Service). The athlete's id is part of it, so a file copied to another athlete or computer doesn't open.
- An athlete can set a password for the Garmin login. The key then comes from the password and is stored nowhere. The app
  asks once per run.
- A file that doesn't open is never used. The answer is to log in again.
- A login folder inside a data folder, the app folder or OneDrive is refused.
- Without a password store, the app asks for a password. It never falls back to a readable file.

**The account guard.** The first push stores the name of the Garmin account in the plan. A later push with another account is
refused until the user confirms the change. This catches the right athlete with the wrong login.

## The API

`/docs` in the running app lists every route. It is made from the code, so it isn't repeated here.

| Status | Meaning |
|---|---|
| 403 | Asked by another website, or not allowed to an AI |
| 404 | Unknown id, or no data folder yet |
| 409 | The plan changed since it was read, the day is frozen, or the item is still used |
| 422 | The request or the result breaks a rule |
| 423 | Open read-only here |
| 500 | Unexpected, in the same shape |

Every error has one shape:

```json
{
  "error": "Total km missing",
  "code": "validate.total_km_missing",
  "issues": [
    {"severity": "error", "where": {"kind": "calendar", "id": "c_7f3a9c01", "field": "km"}, "message": "Total km missing"}
  ],
  "detail": {}
}
```

`where.field` can point into blocks (`blocks.b3.params.reps`), so the page can show the message beside the right input. `code`
and `params` let it show the message in French ([language-and-units.md](language-and-units.md#api-messages)).

A write may send `If-Match`. It answers with the new `ETag` and an `X-Change-Id`. `X-Alex-Warning` says that the change was
saved but something after it failed, such as writing the `.ics` file.

**Guards**

- A request whose `Host` isn't the local machine is refused (400), so a web page can't reach the app through a made-up domain
  name.
- **A request from another website is refused (403), whatever its method.** A read can open a folder or call Garmin too. The app
  looks at `Sec-Fetch-Site`, which must say `same-origin` or `none`, and at `Origin`, which must be exactly its own.
- A link on another site may only open a page: `/`, `/index.html`, `/docs`, `/setup`, and the address where Google's login
  comes back.
- The app can't be shown inside another page (`X-Frame-Options: DENY`, `frame-ancestors 'none'`).
- `GET /api/garmin/backups` refuses a network or device path before it opens anything, because opening one makes Windows sign in
  to that computer.
- There is no login. A program that sends neither header, such as the MCP server or a script, passes: any program of the same
  user can call the app.

## The front end

`web/` holds an HTML page, one stylesheet and ES modules. The only library is FullCalendar, kept in `web/vendor/`. Nothing is
loaded from the internet.

| File | Role |
|---|---|
| `app.js` | The shell: routes (`#/workouts/wo_x`), undo, banners, theme, issues, message about a change by an AI |
| `api.js` | The only place that calls the API. Sends writes one at a time, each with the newest etag. Drops a read that was sent before a write finished |
| `state.js` | The workspace as last read, the lock, the issues; events when they change |
| `i18n.js`, `units.js`, `api-messages.js` | Texts, miles, API messages |
| `components/` | Shared inputs, fields, dialogs, block lists, pickers. The top of each file says what it offers |
| `views/` | One file per screen or dialog, with `mount(el, route)` |
| `sports/` | What a sport adds to the screens ([sports/README.md](sports/README.md)) |

- **A write is saved at once.** After it, the page reads the workspace again. An editor keeps a draft until its *Save*.
- **Issues** come back with `where.field`; `showIssues` in `components/fields.js` puts each beside its input.
- **Status panels** on the calendar (this week, Garmin state) read the app's own files. They never call Garmin.
- Theme, print choices and folded panels are kept in the browser, not in the plan.
- The layout is for a computer screen, from about 960 pixels wide. There is no phone layout.

### Forms that lose nothing

The page follows a change made elsewhere by itself and takes its new etag. So the etag alone doesn't protect an open draft. These
shared parts do, and a new form uses them:

| Part | Where | For |
|---|---|---|
| `storedWatch` | `views/changed-elsewhere.js` | The one place that compares a draft with what is stored now. Every editor asks it right before it writes. A new editor must too. A push link or a freeze is no change |
| `redrawer` | `components/fields.js` | Draws a form again without taking the box in use, its text or its cursor away |
| `stopAtRefused` | `components/fields.js` | Stops a save at a box that refuses its text |
| `numberInput` | `components/inputs.js` | Every number box. Text that isn't a number is refused, never read as empty. It handles the decimal comma with `decimalComma`, which a box made another way must call itself |
| `guardClose` | `components/dialog.js` | Asks before a dialog with something unsaved closes. The router asks it too, for *Back* |
| `once` | `components/dom.js` | For a button that creates or deletes: a double click acts once |
| `untilSaved` | `api.js` | For forms that save at once, one save after the other: the browser asks before the page goes while one waits |

- A view with a draft has `beforeLeave()`, which the router calls, and `unsaved()`, which stops `Ctrl+Z`. The plan builder also has `undo()` and
  `redo()` for its draft.
- Messages (`toast`) go into the dialog on top, so that their buttons can be clicked.

## AI access

The user's view of this is [ai-access.md](ai-access.md). This part is about how it is built.

`mcp_server.py` is a small program that an AI app such as Claude Desktop starts itself. It talks to that app over standard
input and output, and to the planner over the same local API as the browser. It never opens the plan, the lock or a backup, and
a test checks that it doesn't import the modules that could. So the etag, the lock, frozen days, backups and undo apply
without a second copy of any rule.

It looks for the app on ports 8000 to 8019, or at `ALEX_PLANNER_URL`. If the app isn't running, it starts it without a browser
window.

**What stops an AI from doing harm by mistake**

| Guard | Where |
|---|---|
| A list of the routes the server may call. A test checks every path it builds against it | `ALLOWED`, `alex/mcp_server.py` |
| Its requests carry `X-Alex-Client`. The app then refuses any write but a batch, an undo and a push, and any read of raw activities or of the whole workspace | `alex/ai_access.py` |
| The user's choice: off, read only, read and write | `config.json`, per computer |
| Every change is previewed. Only the preview can be applied, and only while the plan hasn't changed | `alex/batch.py` |
| Days before today can't be changed | The same |
| A backup before every change; one undo for the whole change; an AI undoes only its own last change | The store |
| Activities come without place, title, notes, device or Garmin id | `alex/ai_activities.py` ([planned-vs-done.md](planned-vs-done.md#privacy)) |

The header is a label, not a password. These guards are against mistakes, including a web page or a PDF that tells the AI to
change the plan. They don't protect against a hostile program on the computer.

**A batch** is a list of up to 100 operations, run in order on a copy. Each sees what the ones before it did, and uses the code
of the screen that does the same thing. One that fails is listed as refused; by default, any refusal blocks the whole batch. A
new item can have a `ref` (`"$vo2"`) that later operations use. Limits: 1,000 changed objects, dates from today to two years
ahead, 5 previews kept for 15 minutes. The operations are listed in
[exchange/README.md](exchange/README.md).

An AI can't change the profile, zones, types, settings or athletes, log in, or unfreeze a day.

**Reading activities.** An AI may start one read of new activities from Garmin. It gets counts back. Garmin's own error texts are
replaced by fixed ones, because they can hold an account name or an id.

### Push

A push can't be undone and reaches a real watch, so it has more guards (`alex/ai_push.py`):

- its own setting, off by default, and only with *read and write*;
- today and the 27 days after, no more;
- never the first push of a plan: that one records the account and takes the first backup;
- refused while a session was moved or removed on Garmin since the last push, since a push would put it back;
- only a check the AI asked for, for 10 minutes, once;
- never a cleanup, a removal, a restore or a login.

The push itself is the same code as the Sync screen's button, so there is no second set of rules. A check or a push runs in its
own thread. The request waits at most 45 seconds for it, because AI apps often stop a tool after 60, and the AI asks for the
state afterwards. Closing the AI app doesn't stop a push.
