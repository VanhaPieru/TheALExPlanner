# Sending the plan out: Garmin and Google

How the app writes to Garmin Connect and to a Google calendar, what it reads back, and the rules that keep both safe. For
someone changing that code. How to use it is in [Garmin and Google](garmin-and-google.md); the JSON itself is in
[Garmin's format](garmin-format.md).

Contents: [Rules for both](#rules-for-both) · [What a push stores](#what-a-push-stores) · [Push](#push) ·
[Changes on Garmin](#changes-on-garmin) · [Account backup, delete and restore](#account-backup-delete-and-restore) ·
[Google calendar](#google-calendar) · [Google facts and sources](#google-facts-and-sources)

| Code | Holds |
|---|---|
| `alex/garmin_sync.py` | login, push, prune, remove, the automatic backup |
| `alex/garmin_shared.py` | another athlete of this computer with the same Garmin account |
| `alex/garmin_pull.py` | changes made on Garmin |
| `alex/garmin_tools.py`, `alex/garmin_library.py` | account backup, library, delete, restore; the first has a command line |
| `alex/activities_read.py` | completed activities, see [planned vs done](planned-vs-done.md) |
| `alex/garmin_login.py`, `alex/secret_file.py` | encrypted logins |
| `alex/google_cal.py`, `alex/google_sync.py` | Google login and calls; what to change |

## Rules for both

1. **Look first, then do exactly that, once.** Every action that changes Garmin or Google is a preview, then a run of that
   preview by its id. An id works once, for 30 minutes; the last 8 are kept. The run is refused (409 `stale`) when the plan
   changed in a way that matters since.
2. **One operation at a time.** Everything that talks to Garmin shares one lock (`_busy`); a second one gets 409 `busy`. Google
   has its own lock, so the two can run side by side.
3. **0.5 s after every Garmin call.** A 429 stops at once and is never retried by the app. Google gets one retry after 2 s when
   it answers with a rate limit.
4. **Never by itself.** No login, push, check, read or sync starts without a click or a command.
5. **The open athlete's login only.** Before anything is changed, the account is compared with the one the plan was sent to
   (`garmin_sync.account`, `google_calendar.account`). Another account is refused until the user says to use it from now on.
6. **What the app writes about itself is a system change:** saved, not undoable. Undo never touches Garmin or Google; the next
   sync brings them back in line with the plan.
7. **Past days are never sent, changed or removed** as part of the plan. Today is an ordinary day.
8. The words on screen don't say "dry run" or "pull". The code and the API do.
9. **An error is named by its cause** (`error_kind` in `alex/garmin.py`). The library calls any failure at login an
   "authentication" error. The app looks at what caused it: no answer is "Can't reach Garmin", a 429 is a limit, and the login is
   still good in both cases.

`GET /api/progress` tells the step and the count of a running operation.

## What a push stores

Each session a push schedules or confirms gets a `garmin` link:

```jsonc
"garmin": {
  "workout_id": 1234567890,
  "calendar_item_id": 987654321,        // null when Garmin gave none
  "pushed_hash": "a1b2c3d4",            // the version
  "pushed_at": "2027-03-01T08:12:00",
  "pushed_snapshot": {"date": "2027-03-04", "name": "ALEX · VO2 5×1000 m · 13 km", "type": "vo2max",
                      "quality": true, "duration_s": 4260, "est_km": 13, "steps": []}
}
```

- **The version** is the first 8 characters of a SHA-1 of the whole payload. The same version is in the workout's description on
  Garmin, as `[ALEX:a1b2c3d4]`. A change that doesn't reach the payload (a note, a start time, a color) gives no new version.
- **The snapshot** is what the watch had. A past day shows it (see [frozen past days](architecture.md#frozen-past-days)) and
  planned vs done compares with it, unless the day was corrected after *Unfreeze*.
- **"Not on Garmin yet"** is worked out from the link without calling Garmin: no link, another version, another date or another
  name.
- For every sport, the snapshot also keeps what the steps don't give back: the summary, description, type, quality, time estimate,
  km and lines. A link made by an older version lacks them. The freeze pass adds them while the library still builds the same
  version.
- The legs of a [joined session](sports/multisport.md) each have their own link, with the version and name of the whole beside
  their own (`multi_hash`, `multi_name`).
- The prefix (`ALEX · `) and the tag (`ALEX`) are settings.

## Push

A push covers the days from today to the end of the range chosen on screen.

**Which Garmin workout a session means.** The one it is linked to by id. Otherwise a workout of the same name: the one other
sessions link to, else the one with the right version, else the first. Only workouts whose name starts with the prefix are ever
looked at.

**What the preview works out**

| Row | When |
|---|---|
| New | Garmin has no such workout |
| Changed | the version differs: the workout is updated in place |
| New, and the old one stays | the version differs **and past calendar days use the workout**. Future days get a new workout, the past keeps the old one |
| New, same name | the paces change on a date: one workout per period |
| Add, Remove | calendar items to schedule or to take off |
| Delete | workouts with the prefix that no session uses |
| Clean up | with the setting on: workouts with the prefix that had no calendar day for the grace days (7 unless changed) |
| Kept | a workout that Delete or Clean up would take, but past days use it, or a session outside the push's dates is still linked to it |
| Left out | sessions that can't be sent, with the reason |

**Left out, or a stop.** A run or a ride that can't be built, or two of them with one name and different content, stops the whole
push until it is fixed. A strength, swim or multisport session is left out alone, and what Garmin already has for it isn't
touched. A session that stays in the app by nature (open water) is only counted.

**The run**, in this order:

1. The backup, when one is due.
2. Updates, then new workouts. After a strength workout, the app reads what Garmin kept and reports an exercise it dropped.
3. New items on the calendar, then the old ones off it. A push that stops in between leaves a day with both versions, never an
   empty day.
4. Deletes.
5. The links, in one system change, for what was really done.

An error on one workout is reported and the others go on. A 429 or a lost login stops the run. What was done keeps its links, so
the next preview shows what is left.

**When a new version can't be uploaded or scheduled,** the old workout and its day stay on Garmin. The message names the day, and
the next push finishes, without duplicates. An upload that Garmin answers without a workout id counts as an error.

**The automatic backup.** The first change made from a data folder always takes a full backup of the Garmin account first. After
that, a push that changes something takes one a day while *Back up Garmin first* is on. A failed backup stops the push, and nothing
changes on Garmin.

- A 429 or a lost login during the backup fails it.
- A workout that the push updates or deletes must be in it with its steps. If Garmin can't give one, the backup fails and the message
  names the workout. A backup already taken that day doesn't count when it lacks one of them.
- Any other workout that Garmin can't give is listed as unreadable, and the push goes on. One may be missing, or one in ten. With
  more, or when the only workout is missing, the backup doesn't count as the first or as the day's, and the next push takes another.

**Two athletes with one Garmin account.** Their workouts can't be told apart by name when their prefixes start the same way. So the
app reads the plans of the other athletes of this computer, and changes nothing there. When one of them uses the same account, the
preview names that athlete, and the workouts their plan is linked to are neither changed nor deleted. When the two plans hold the
same links (a copied folder), or the other one can't be read, nothing is held back and the preview says so.

**A change made on Garmin.** The preview can see that a push would undo a move or a removal made on Garmin. It says so and
points to *Changes on Garmin*. It never blocks, except a push asked for by Claude, which is refused.

**Remove and prune.** *Prune* deletes the prefixed workouts no session uses. It keeps the one of a session that changed since its
push, because the next push replaces it. *Remove* takes the plan off Garmin, from today on or all of it. Both follow the same
preview and run.

## Changes on Garmin

Reads the Garmin calendar and lists the pushed sessions that were moved or removed there. It never writes to Garmin: applying
changes the plan, and Garmin follows at the next push.

**What is read.** From a week ago to four weeks ahead, or further when sessions were pushed further. Whole months, plus a month
after, so that a session moved a few weeks later is found. At most 400 days. One call per 100 workouts and one per month. Steps
aren't compared: an edit made on Garmin isn't seen.

**How a session is found** (`classify`):

1. By its calendar item.
2. Else by its workout: an item on the pushed date first, then the nearest dates.
3. Else it is removed.

When several sessions of one workout lost their items and the pairing is a guess, the row proposes *Keep*.

| Found | Proposed |
|---|---|
| Moved | *Move*, to Garmin's day |
| Moved here and on Garmin | *Keep* |
| Moved onto a past day | *Move*: it becomes history there, as the watch had it |
| A missed past session moved to today or later | *Move*: it leaves the history |
| Removed from the calendar, with or without its workout | *Remove* |
| The plan's final race; a removed session that was done; one that would lose its done activity by moving | *Keep* |
| Joined sessions whose legs went to different days | *Keep* |

Past days, copies ("on Garmin twice") and prefixed items no session links to are listed for information. The next push removes the
last two.

**Two guards.** Another account: no rows at all. Nothing found, or a month that should hold at least two pushed sessions and is
empty: every removal is proposed as *Keep*, with the question whether this is the right account.

**Applying**, in this order:

1. A backup of the plan.
2. A system change that makes every link in the check true to Garmin, for accepted rows and others. A removed session's link is
   cleared.
3. One undoable change with the accepted moves and removals. A move is the same as a drag on the calendar.

The links come first so that an undo leaves them true: the session goes back to its day, its link still says where Garmin has it,
and it shows as not on Garmin yet. After an accepted move, a push has nothing to do.

A row the screen didn't answer counts as *Keep*. There is no command line and no access for an AI.

## Account backup, delete and restore

These work on the whole Garmin library, not only on the plan's workouts. **Never on activities.**

**Reading.** *Read my Garmin account* writes `garmin-cache/library.json` in the data folder: every workout's name and dates, and
the calendar for a range (a year each way unless changed, at most 3 years). Filters work on that copy. A workout's steps are read
one at a time, on request.

**Garmin's own workouts** (from a coach or an adaptive plan) are recognised by a marker on the workout or on a calendar item. They
are hidden until asked for, must be ticked one by one to be deleted, and are never restored.

**Backups** are JSON files in the data folder's `garmin-backups/`:

| Name | Holds | Kept |
|---|---|---|
| `garmin-backup-YYYYMMDD-HHMMSS.json` | everything: workouts with their steps, and the calendar | the 30 newest, and the first one |
| `…-selected.json`, `…-alex.json` | chosen workouts; the prefixed ones | the 30 newest |
| `…-delete.json` | what a delete was about to remove | always |

Only a full one counts as the day's backup. One written to another folder is never removed.

**Delete**

- Takes an explicit list of ids, at most 2000. The server never turns a filter into a delete.
- The preview reads each workout again. It shows past and future calendar days, linked sessions, and what is skipped and why.
- Over 10 workouts, the phrase `DELETE <n>` must be typed.
- A backup of exactly those workouts comes first. When the newest full backup holds them unchanged, it is copied from there.
- One by one, in the preview's order; the first error stops, and the answer says what was deleted and what wasn't. Garmin removes
  the calendar days with the workout.
- The links of the open plan's sessions to deleted workouts are cleared. Those sessions count as not on Garmin.

**Restore**

- Takes chosen workouts of a backup file, never Garmin's own.
- Uploads the saved workout without its ids, owner, dates and sharing fields, then schedules it: future days, all, or none.
- A workout the account already has, with the same name and steps, isn't uploaded again. Only its missing days are put back. So a
  restore that stopped is finished by running it again.
- Writes nothing in the plan. The next push finds the workout by name.

**Command line:** `python -m alex.garmin_tools`, with `backup`, `list`, `delete` and `restore`. The last two only show what they
would do unless `--execute` is given. It never writes a plan.

## Google calendar

The app creates one calendar, writes the sessions to it, and touches nothing else. The user shares that calendar from Google
Calendar itself.

### Login

- The permission asked for is `calendar.app.created` (plus `openid email`, to show which account is connected). It lets the app
  make calendars and manage only those. It can't see other calendars and can't share.
- Each user brings their own "Desktop app" client from Google Cloud. The app keeps `client_id` and `client_secret`, and always
  uses Google's own addresses, whatever the file says.
- OAuth with PKCE (S256), a one-time `state` valid for 10 minutes, and a redirect to the app's own port on 127.0.0.1. Switching
  athletes cancels a login in progress.
- The refresh token is encrypted in the per-user config folder, per athlete. Access tokens stay in memory.
- A login Google no longer accepts is revoked and forgotten. The user connects again.

### Events

| Field | Value |
|---|---|
| `id` | SHA-1 of `session:<session id>` or `week:<monday>`. The same session always has the same event, so a move updates it and a retry can't double it |
| Title | the session's name without the prefix, `+ strength` when it has that label, then `· ~55 min` (to 5 minutes) |
| Text | the description, the steps one per line, strength lines, the week; the session's note only if asked for |
| Time | timed, or all day |
| Busy | timed events are busy, all-day ones free. No reminder |
| Private properties | `alex`, `alex_kind`, `alex_sid` or `alex_week`, `alex_hash` (what the app wrote) |

- **The start time** is the session's own `start`, else the setting for afternoon sessions, else the weekday's. A second session
  under the same default starts when the first ends. A session with its own start at or before that default pushes the others
  back. Without a time, an all-day event.
- Joined sessions are one event, with the gaps between legs in its length.
- A week's note is one all-day event for the week, when that option is on.
- **Never in an event:** what was done, the profile, anything from Garmin.
- `alex/event_text.py` writes titles, texts and times for the `.ics` file too.

### Comparing and applying

The preview makes three calls: the calendar, the app's own events, and a count of events made by others. The range is today to the
last session.

| Case | Row |
|---|---|
| In the plan, not on Google | Add |
| On Google, no longer in the plan | Remove |
| The plan changed since the event was written | Move or Change |
| The event was edited in Google | Edited in Google: put back |
| Made by someone else on that calendar | counted, never touched |
| Before today | never listed |

- New events first, then updates (with `If-Match`), then deletes. An event that changed since the preview stops the run.
- Google keeps a deleted event for a while. When its id is needed again, it is brought back. An event that is really there is never
  overwritten.
- When a past event holds a session's id, the session gets a second id (`session:<id>:2`), and history stays.
- `synced_hash` in the plan is a digest per day of what was sent. The *out of date* mark compares it without calling Google.

### Life of the calendar

- When Google's answer to *Create the calendar* never comes, or has no id, the calendar may exist. The app says to look in Google
  Calendar first and to delete it if it is there, because a second try would make a second one. For any other lost answer, it says
  that Google may have made the change or not. Trying that again is safe: an event keeps its id.
- *Disconnect* revokes and forgets the login. The calendar stays on Google as it is.
- *Remove the calendar* deletes it on Google, after a question that names it and counts its events.
- A calendar that can't be found may have been made with another client file: a permission reaches only calendars made through the
  same Google Cloud project. So a second PC uses the same client file.
- Restoring a backup of the plan keeps the current link to the calendar.
- An AI has no access to `/api/google/*`.

## Google facts and sources

- A project in "Testing" gets refresh tokens that end after 7 days. "In production", unverified, they last; the user sees "Google
  hasn't verified this app" once. A personal project under 100 users needs no verification.
- An event id may use the letters a to v and the digits, 5 to 1024 characters.
- The default quota is 600 requests a minute per user. The app sends one at a time and doesn't use batches or sync tokens: a
  season is a few hundred events.
- The app uses plain `requests`. Google's own library is large and in maintenance.

Pages read: [scopes](https://developers.google.com/workspace/calendar/api/auth),
[OAuth for desktop apps](https://developers.google.com/identity/protocols/oauth2/native-app),
[refresh token expiry](https://developers.google.com/identity/protocols/oauth2),
[when verification isn't needed](https://support.google.com/cloud/answer/13464323),
[events.insert](https://developers.google.com/workspace/calendar/api/v3/reference/events/insert),
[events.list](https://developers.google.com/workspace/calendar/api/v3/reference/events/list),
[extended properties](https://developers.google.com/workspace/calendar/api/guides/extended-properties),
[quotas](https://developers.google.com/workspace/calendar/api/guides/quota).
