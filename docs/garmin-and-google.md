# Garmin and Google Calendar

How to connect the app to your Garmin account and to a Google calendar, what each button does there, and what to do when it fails. How
it works inside is in [sync.md](sync.md).

- [Log in](#log-in)
- [Send the plan](#send-the-plan)
- [Changes on Garmin](#changes-on-garmin)
- [Read activities](#read-activities)
- [Garmin account tools](#garmin-account-tools)
- [Google calendar](#google-calendar)
- [What is stored where](#what-is-stored-where)
- [Not tried yet on a watch](#not-tried-yet-on-a-watch)
- [When it fails](#when-it-fails)

> ALEX Planner isn't made, endorsed or supported by Garmin. Garmin has no public interface for what it does, so it uses the same
> private one as Garmin Connect's website, through the open-source `python-garminconnect` library. It can stop working at any time,
> and you use it with your own account at your own risk. Garmin and Garmin Connect are trademarks of Garmin Ltd. or its subsidiaries;
> Google Calendar is a trademark of Google LLC.

**Nothing is sent, read or changed in either account until you ask for it,** with a button or through an AI that you
[allowed to](ai-access.md). Every write starts with a check that lists what would change.

## Log in

In **Sync**, *Log in to Garmin…* asks for your Garmin email, password and code. The password and the code are used once and never
stored. What is stored is the login that Garmin gives back: for this athlete, on this computer, encrypted.

Log in rarely. Garmin limits the number of logins, and a saved one lasts a long time.

**A password for the saved login** is optional, and isn't your Garmin password. With it, the app asks once each time it is started, before the
first Garmin action. Without it, anyone who uses your computer account can use that Garmin login in the app. If you forget
it, log in to Garmin again. A computer without a password store needs one.

## Send the plan

In **Sync › Plan → Garmin**:

1. **Choose what to do.**

   | Action | Does |
   |---|---|
   | Push the plan to Garmin | Uploads new and changed workouts, and makes Garmin's calendar match the plan |
   | Prune unused ALEX workouts | Deletes the app's workouts that no session uses any more. A session changed since the last push keeps its workout until the next one |
   | Take the plan off Garmin | Removes the sessions from a date on, and the workouts nothing else uses |
   | Delete every ALEX workout | Deletes all of the app's workouts, past days too. It asks for confirmation |

2. **Choose the dates**, four weeks by default. Past days are never sent.
3. **Start the check.** It reads Garmin and lists each workout and day that would change. Nothing is changed yet.
4. **Click the button under the list**, "Send 12 changes to Garmin" for example.

**The app touches its own workouts only:** those whose name starts with your prefix (`ALEX · `). Everything else in your account is left alone.
Don't start the name of your own workouts with it.

- *Back up Garmin first*, on by default, saves every workout and calendar entry to `garmin-backups/` before the first change of a day.
- *Clean up past workouts* deletes the app's workouts that have been off the calendar for some days.
- A changed workout is updated where it is. If a past day uses it, that day keeps the old one.
- When a day gets another workout, the new one goes on Garmin before the old one leaves. If that fails, the day keeps the old one and the
  app says so.
- Calendar entries show in Garmin Connect at once. The watch gets them at its next sync.

**The right account.** The first push records which Garmin account the plan went to. With another account later, the check says so and
sends nothing.

**Two athletes with one Garmin account.** The check names the other athlete, and leaves alone the workouts that their plan is linked to. Give one of
you another prefix in *Settings*, and the workouts of the two never mix.

## Changes on Garmin

If you move or delete a session in Garmin Connect, the next push would put it back. To keep your change, open **Sync ›
Changes on Garmin** first and click *Check Garmin for changes*.

Each row is a session that you moved or removed there: take Garmin's, or keep the plan's. *Apply* changes the plan as one undo. Garmin is
never written here. What you kept goes back to its day at the next push.

A push that would undo such a change says so, with a link to this tab.

## Read activities

*Read activities* gets what you did, to compare it with the plan. It only reads. No GPS position is kept. See
[planned-vs-done.md](planned-vs-done.md#what-is-read-and-kept).

## Garmin account tools

**Sync › Garmin account** works on your whole Garmin library of workouts, not only the app's. It never touches activities.

- *Read my Garmin account* lists every workout, with where it came from and when it is planned. Filters find old ones.
- **Back up** all of them, or those you tick.
- **Delete** the ones you tick. The list shows which are planned. Over 10, you type a phrase. A backup of exactly those is made first.
- **Restore** workouts from a backup, with their future days if you want. If it stops in the middle, run it again: it adds only what is
  missing.

Workouts that come from Garmin's own coaching are hidden until you ask for them, and are never restored.

The same from a terminal: `python -m alex.garmin_tools backup`, `list`, `delete` and `restore`. `delete` and `restore` only show what they
would do, unless you add `--execute`.

## Google calendar

The app can put your sessions in a Google calendar of its own, that you share with whoever you like. It can't see or change
your other calendars.

Each session is an event, with its duration in the title ("Tempo 10 km · ~55 min") and its steps in the text. Give it a time in the day
editor, or set one for each weekday. Without one, it is an all-day event. The steps carry their targets, so someone who
sees the calendar sees your training paces and heart rates. What you did is never sent.

**Set it up once**, in about ten minutes. *Settings › Google calendar › Set up…* has the links:

1. In Google Cloud, create a project and turn on the Google Calendar API.
2. Set up the consent screen: type *External*, with the scope `calendar.app.created`. **Publish it** ("In production"). In "Testing", the login
   ends every 7 days.
3. Create a client of type *Desktop app* and download its file. **Keep a private copy**, and don't share it.
4. Give the file to the app, then *Connect to Google*. Google says that it hasn't verified this app. That is expected: it is your own
   project. Leave the calendar permission ticked.
5. *Create the calendar*, then share it from Google Calendar itself (*Settings and sharing*).

**After that**, *Sync › Plan → Google calendar › Check what will change* lists the events to add, move, change and remove, and *Update Google
calendar* does it. An event you edited in Google goes back to what the plan says. Days before today are left alone.

- **On a second computer**, use the same client file. A calendar can only be seen through the Google project that made it.
- **Not checked yet, step by step, on a real Google account.** If something differs from what is written here, say so in an issue.
- *Disconnect* forgets the login and leaves the calendar. *Remove the calendar* deletes it.

## What is stored where

| What | Where | Leaves the computer |
|---|---|---|
| Your plan | The data folder you chose | Only if you put that folder in the cloud |
| Garmin backups, activities read from Garmin | The data folder | The same |
| The Garmin login | Your computer account's settings: `%APPDATA%\ALEX Planner`, or `~/Library/Application Support/ALEX Planner`. Encrypted | To Garmin only |
| The Google login and client file | The same place. The login is encrypted | To Google only |
| The key for both | Windows Credential Manager or macOS Keychain | Never |
| Garmin's exercise list, for strength | The same place. Downloaded from Garmin's website without your login, when strength is first used and again after 30 days | Nothing of yours is sent |
| The number of the latest version | The same place. Asked from GitHub once a day, unless you switch it off in Settings | Nothing of yours is sent. GitHub sees your internet address |
| Which computer has the plan open | `workspace.lock` in the data folder, with the computer's and the user's name | Only if you put that folder in the cloud |
| Your Garmin password | Nowhere | To Garmin, once |

No server is involved other than Garmin's and Google's, and GitHub's for the number of the latest version. If you connect an AI, what it reads goes to that AI's
company: see [Using an AI](ai-access.md). The app has no account and collects nothing.

## Not tried yet on a watch

Running workouts are in real use. For **strength, bike, swim and multisport**, the app has not yet sent a workout to a real Garmin
account or watch. Their format was compared with workouts made on Garmin's website.

If you try one, send a single session first, look at it in Garmin Connect, then on the watch. The open questions are in
[garmin-format.md](garmin-format.md#not-verified-on-a-device).

## When it fails

| It says, or does | What to do |
|---|---|
| Too many requests (429) | Wait at least 15 minutes. The app never tries again by itself |
| Can't reach Garmin | Check your internet connection and try again. Your login is still good |
| The login is no longer valid | *Log in again…* |
| Another Garmin account | Log in with the right one. If you really changed accounts, *Use this account from now on* |
| Another Garmin operation is running | Wait for it, or cancel it |
| A push stopped in the middle | Start the check again: it lists what is left |
| A day still has the old version | Push again. The old one stays until the new one is there |
| Garmin couldn't give the content of a workout for the backup | Nothing was changed. Try again later. If it goes on, delete that workout in Garmin Connect |
| The list is out of date | The plan or Garmin changed since the check. Start it again |
| A session isn't sent, with a reason | The others are. Fix that one in the calendar |
| Nothing works since today | Garmin may have changed something. Look for a new version of the app (*Settings › New versions*) or of `python-garminconnect` |
| Google: the calendar isn't there any more | Check that this computer has the same client file as the first one, before you create a new calendar |
| Google's answer never came when you created the calendar | Look in Google Calendar. If the calendar is there, delete it, then create it again |
| Google asks to connect every week | Your project is still in "Testing". Publish it |

Your plan is never at risk from a failed push: it is in your data folder, and the app only copies it to Garmin.
