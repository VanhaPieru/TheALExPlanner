# Using an AI with the app

An AI app on your computer, such as Claude Desktop or Claude Code, can read your plan and change it when you ask: "cut next week by 10 %",
"replace the tempo runs in January", "put this PDF plan on my calendar for my March race". This is what it can do and how to set it up.

It uses `mcp_server.py`, in the app's folder. MCP is the standard way for an AI app to use outside tools, so other AI apps that support it can work too;
Claude is the one it was made with. The program talks to the app like your browser does, on your computer only.

## What it can and can't do

| It can | It can't |
|---|---|
| Read the calendar, workouts, sets, plans, paces, zones and problems of the open athlete | Read another athlete's plan, your files or your backups |
| Prepare a change and show you the result | Change anything without showing it first, or apply something else than what it showed |
| Change sessions, workouts, sets and plans; apply or shift a plan; join sessions; import a share file | Change your profile, zones, types, settings, sports or athletes |
| Undo its own last change | Undo one of yours |
| Read new activities from Garmin into the app, and compare them with the plan | See a place, a GPS track, an activity's title, your notes, your watch or Garmin's ids |
| Push to Garmin, if you allow it | Push without that setting, or more than four weeks ahead. Log in, clean up, delete or restore on Garmin |
| | Change days before today, or use your Google calendar |

**Each change is one step.** It is backed up first, shows in the app as "Claude: …" with an *Undo* button, and `Ctrl+Z` takes it back
like any of yours.

Your AI app also asks before it uses a tool. Don't choose "Always allow" for `apply_changes` or `push_to_garmin` if you want to see each change first.

## Set it up

Start the app once with its launcher: that installs what is needed. Then open **Settings › AI access (Claude)**. It shows the
two entries below with the real paths of this computer, and a *Copy* button. Do it once per computer.

**Claude Desktop.** *Settings › Developer › Edit Config* opens a file. Add this entry beside the ones you have, save, and restart
Claude Desktop:

```json
{
  "mcpServers": {
    "alex-planner": {
      "command": "C:\\Users\\you\\AppData\\Local\\ALEX Planner\\venv\\Scripts\\python.exe",
      "args": ["C:\\path\\to\\alex-planner\\mcp_server.py"]
    }
  }
}
```

**Claude Code.** From any folder:

```
claude mcp add --scope user alex-planner -- "<python of the venv>" "<app folder>\mcp_server.py"
```

On a Mac, the Python is `~/Library/Application Support/ALEX Planner/venv/bin/python`.

## Use it

Just ask. The AI reads first, then shows what would change: sessions added, moved, changed and removed, the distance of each week
before and after, and any new problem. If you say yes, it applies exactly that. If the plan changed in between, it has to show you again.

- **The app doesn't have to be open.** The AI starts it in the background and gives you the address. The very first time, open
  the app yourself.
- **With the app open**, the change shows within half a minute, or when you click on the window. If you were typing just then, the app says
  that your edit wasn't saved.
- **When the plan is open on another computer**, the AI can read and prepare a change, not apply it.
- Distances are in km for the AI, whatever you use.
- A line of quick add works in a request too: "add `GA 10 + 6 strides` on Tuesday".

**Converting a plan** from a book, a PDF or a coach: the AI reads the guide in [exchange/README.md](exchange/README.md) by itself. Your own
answers to its questions can be kept in `ai-conversion.md` in your data folder. It reads that file and never writes it.

**Other sports**, once you have ticked them in *Profile › Sports*:

- **Strength:** it writes exercises as lines. A new exercise gets a Garmin one only when Garmin's list has that very name. The preview lists the
  exercises without one.
- **Swimming:** it uses your pool's unit and converts nothing. It can't change your CSS or your pool.
- **Joined sessions:** it joins a ride and a run only when you ask.

## Your activities

"Was Thursday's tempo too fast?" "How did November go against the plan?" The AI answers from the activities the app has read. For "how was
my latest run?" it first asks the app to read new ones from Garmin. That needs a saved login, and works in *Read only* too, because it changes nothing in
your training plan: it only adds activities and links them to sessions.

**You choose how much it sees**, in *Settings › AI access › Activity detail shared with AI*:

| | Level 2: training only (default) | Level 3: less detail |
|---|---|---|
| Distances, times, paces, heart rate, power, laps, weather | Yes | Yes |
| Dates | The date and the hour | Day numbers and the weekday |
| Names | The planned session's | None |
| Altitude | In metres | Compared with the start |

**Never, at any level:** a place, a track, an activity's title, your notes, your watch, Garmin's ids.

- **Heart rate is health data.** It leaves your computer through your AI app, under that app's privacy terms.
- With level 2, a very special climb on a known date could be matched to a public race. Level 3 makes that harder, but it isn't a guarantee: an AI that asks
  for a range of dates can work out the dates from the day numbers.
- **The plan itself is always readable**, with its dates, names and notes, whatever the level. The level is for completed activities only.

The exact fields are in [planned-vs-done.md](planned-vs-done.md#privacy).

## Let it push to Garmin

This is off until you tick *Claude can push to Garmin* in the same panel. It needs *Read and write*. Then ask: "push my plan to Garmin".

1. The app reads Garmin and lists what a push would change, from today to four weeks ahead. It is the same push as the button in Sync, with your
   settings.
2. The AI shows you the list and asks. **Read it before you say yes: `Ctrl+Z` can't undo a push.** To go back, undo the plan
   change and push again.
3. It sends exactly that list, once, within 10 minutes. If the plan changed since, nothing is sent.
4. It tells you when a day still has the old version on Garmin, or when Garmin couldn't give a workout for the backup.

It is refused for a plan that you never pushed yourself, and when a session was moved or removed on Garmin since the last push. Settle that in
*Sync › Changes on Garmin* first.

When another athlete on this computer uses the same Garmin account, the AI is told so, without a name.

## Turn it off

*Settings › AI access* has *Off*, *Read only* and *Read and write*. Read and write is the default, but nothing can use it until you do the
set-up above. The choice is for this computer. The privacy level is for the athlete.

It is also off while the app can't read its settings file on this computer. In a new list of athletes it stays off until you turn it on
([user guide](user-guide.md#athletes-and-a-second-pc)).

*Off* stops this connection. It isn't a lock: a program on your computer that wants to harm you doesn't have to ask the app.

How it is built and what guards it is in [architecture.md](architecture.md#ai-access). The operations an AI can use are in
[exchange/README.md](exchange/README.md).
