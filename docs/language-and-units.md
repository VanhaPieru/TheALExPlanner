# Language and units

How the app is translated, and how miles work. This is for someone who writes a text on a screen, adds a server message, or shows a
distance or a pace. English and French are complete, and tests keep them so.

## Strings

One flat JSON object per language: `web/i18n/en.json` and `web/i18n/fr.json`, UTF-8, no nesting. They have exactly the same keys. English
is the reference and the fallback.

**Keys**

- Lower case with underscores, in at least two parts: `sets.builder.skip_last`. First the area, then the part of the screen, then the
  element.
- Named by **meaning, not wording**: `sync.push.button`, not `sync.push_these_changes`. A new wording never renames a key.
- Shared words are in `common.*`. Use them unless a screen really needs another wording.
- A key is never also the start of another key. The plural rule needs that.

**Texts**

- Placeholders are `{name}`, lower case. No position numbers and no HTML.
- Whole sentences. Never build one from several keys: word order changes with the language.
- The screen formats numbers, dates, paces and distances before they go in (`Intl`, `web/units.js`). `{dist_unit}` and
  `{pace_unit}` are filled in by `t()` itself. A test refuses a literal "km" in a text.
- **Plurals:** `key.one` and `key.other`, picked by `Intl.PluralRules` from `{count}`. In French, 0 and 1 are both `one`.
- In HTML: `data-i18n` for the text of an element without children, `data-i18n-placeholder`, `data-i18n-aria` and `data-i18n-title` for
  those attributes.

**Stored words.** The data keeps its own tokens (`"% of rep"`, `"Warm-up"`, `"Lap button"`). A screen never shows one as it is: it
shows `enum.<name>.<slug>`. The slug is the token in lower case, with `%` as `pct` and any other sign as `_`, so `"% of rep"` is
`enum.recovery_by.pct_of_rep`.

**Never translated:** what the user wrote (names, notes, week labels), Garmin workout names and the `ALEX · ` prefix.

## API messages

Every message of the server that a user can see has a code, so the screen can say it in the user's language. It is written like this:

```python
from alex.messages import msg as _m

_m("ops.not_monday", "{date} isn't a Monday (weeks are Mon-Sun)", date=monday)
```

`msg` returns ordinary text, in English, that also carries `code` and `params`. The command line, the logs and an AI read the
English. The browser replaces it with `api.<code>` (`web/api-messages.js`), or keeps the English if it doesn't know the code.

| Where | In the JSON |
|---|---|
| An error | `{error, code, params, issues, detail}` |
| An issue | `{severity, where, message, code, params}` |
| A result with a message | `{message, code, params, …}` |
| Another text field | `{name, name_code, name_params}` (`messages.field`) |
| A list of texts | `{names: […], names_codes: […]}` (`messages.codes`) |
| A warning on a saved change | The headers `X-Alex-Warning` and `X-Alex-Warning-Code` |

**Rules**

- The code and the English are string literals in the call, so that a script can find them all. Every placeholder is given.
- A code is `<area>.<what>`, and has one text wherever it is used.
- A number stays a number in `params`: the screen formats it. A param can itself be a message.
- Never rebuild a message with an f-string or `.replace()`: that loses the code. Pass on a caught error with `messages.text_of(e)`.

**After adding or changing one:** `python dev/api_messages.py` lists what is missing, and `--write` updates `en.json`. Then add the
French by hand, or with `--fr FILE`.

**English only, on purpose:** what only an AI reads, the names of changes in the undo history and in backups, texts sent by Garmin
or Google themselves, the command line, and the API's documentation page.

## French

- **The language** is Settings › Appearance: *Automatic*, *English* or *Français*. Automatic follows the browser. It applies at once.
- It is a choice of this computer, stored in its `config.json` (`ui_language`), never in the plan. Switching it changes nothing in
  the plan, in an export, on Garmin or in Google Calendar.
- Dates and numbers use `Intl` with `fr-CA`: a decimal comma, a 24-hour clock. Weeks start as set in Settings, and a pace stays `m:ss`.
  The calendar library needs no language file.
- The setup page (`/setup`) follows the same choice.
- To add a language: a file with the same keys, its code in `web/i18n.js`, `alex/ui_language.py` and the Settings list.

## French words

One word per idea, everywhere. Add a new word here first.

| English | French |
|---|---|
| Workout (in the library) | entraînement |
| Session (on a date) | séance |
| Set | série; main set: série principale |
| Block, step, repeat | bloc, étape, répétition |
| Plan, week, weekend | plan, semaine, fin de semaine |
| Frozen | figée |
| Planned, done, missed | prévu, réalisé, manquée |
| Activity; extra run | activité; sortie supplémentaire |
| Easy run, long run | sortie facile, sortie longue |
| General aerobic (GA) | aérobie générale (AG) |
| Pace; race pace | allure; allure de course |
| Warm-up, cool-down, recovery | échauffement, retour au calme, récupération |
| Interval, tempo, threshold | intervalle, tempo, seuil |
| Hills, strides | côtes, accélérations |
| Fill | remplissage |
| Lap button | bouton Lap (as on the watch) |
| HR, max HR, HR reserve | FC, FC max, réserve de FC (LTHR stays) |
| Time, duration | temps, durée |
| Run, bike, swim, strength | course à pied, vélo, natation, musculation |
| Power, cadence (rpm) | puissance, cadence (tr/min) |
| Pool, length, yard | piscine, longueur, verge (the unit stays "yd") |
| Line, round, send-off | ligne, tour, départ |
| Open water, choice, IM | eau libre, au choix, 4 nages |
| Kick, pull, drill | battements, bras, éducatif |
| Kickboard, fins, paddles, pull buoy, snorkel | planche, palmes, plaquettes, pull-buoy, tuba |
| CSS | CSS, spelled out once: vitesse critique de nage |
| Get faster, get slower (swim) | de plus en plus vite, de plus en plus lent (never "dégressif") |
| Load, sets, other sets | charge, séries, autres séries |
| Brick | enchaînement |
| Join with, separate | joindre avec, séparer |
| Sync, push, check for changes | Synchro, envoyer à Garmin, vérifier les changements |
| Undo, redo | annuler, rétablir |
| Settings, profile, library | paramètres, profil, bibliothèque |
| Folder, backup, share file | dossier, copie de sauvegarde, fichier de partage |
| Email | courriel |
| Google calendar | agenda Google (the app's own screen is "Calendrier") |
| Max HR seen, held peak | FC max observée, pic soutenu |
| Sensor spike (*Not real*) | pic suspect du capteur (*Suspect*) |
| Predict race times, range, goal | prédire les temps de course, fourchette, objectif |
| Time trial | contre-la-montre |

## Typed numbers

- A decimal comma and a decimal point both work in every number box, whatever the browser's language. The box shows a point.
- **With the app in French**, a comma is always a decimal sign: `42,195` is 42.195.
- **With the app in English**, `1,000` and `42,195` are refused, because they can mean two numbers. The message says what to type. That goes for
  one to three digits, a comma and three digits. `0,125` is fine.
- A pasted text with a comma that isn't one plain number, such as `1,000.5`, isn't put in the box, and a message says so.

## Units

**Everything stored or computed is metric. Miles are a way to show and to type.** 1 mi = 1.609344 km.

| Always metric | Follows the setting |
|---|---|
| `workspace.json`, backups, share files | What the screens show and what the user types |
| The engine's arithmetic, the API's numbers | Text written by the server: summaries, messages, `.ics` |
| Garmin's numbers: metres and metres per second | Garmin's text: the distance in a name, the notes of a progression |

The two modules that convert are `web/units.js` and `alex/units.py`. A view passes km and gets km back.

**Showing miles**

| What | How | Example |
|---|---|---|
| A session | 1 decimal | 9.978 km → 6.2 mi |
| A total | No decimals | 49.9 km → 31 mi |
| A short distance in a step | 2 decimals | 0.402 km → 0.25 mi |
| A value in a field | Up to 2 decimals | 10 km → 6.21 |
| A pace | m:ss a mile | 6:10 /km → 9:55 /mi |
| A tolerance or an offset | Seconds a mile | 5 s/km → 8 s |
| A rep's length | As it was typed, never converted | "5×1000 m" for everyone, "2×1 mi" too |
| A recovery by distance | Metric for everyone | "Recovery 200 m" |
| A frozen day | Numbers convert; its stored text stays | |

**Typing miles**

- A distance is stored in km to 3 decimals: 6.2 mi is 9.978 km, and shows as 6.2 again.
- A pace is stored per km with tenths of a second, so 9:56 /mi comes back as 9:56.
- **A field that wasn't edited returns the value it was given.** Opening and saving a 10 km session never makes it 9.995 km.
- A pace tolerance keeps its number when its unit changes between % and seconds: 5 % becomes 5 seconds, per km or per mile.
- In quick add, a bare number is in the user's unit. A written unit always wins: `GA 10k`, `GA 6mi`.
- A race result is picked from standard races, or typed in km or miles.

**Other sports.** Swimming ignores this setting. A pool is in metres or yards, and paces are per 100 of the pool
([sports/swim.md](sports/swim.md#pools)). A bike's average speed is in km/h or mph.

**The setting** is `settings.units` in the workspace, so each athlete has their own. It can't be a choice of the computer: Garmin names
and exports depend on it. Changing it shows first how many sessions get a new text, and offers round values for the fill settings.
It is one undo. Only sessions with a distance in their name or with a progression need a new push.

## Names with a distance

A workout's name pattern can hold `{dist}`: the distance **with its unit**. The default is `{name}{extras} · {dist}`.

- In km: "GA · 10 km". In miles, up to 2 decimals: "GA · 6.21 mi". One decimal would give two different workouts the same name, and
  a name must be unique on Garmin.
- `{km}` is still the bare number in km, in both modes. A pattern the user typed is never rewritten without asking: switching units
  lists the patterns that end in `· {km} km` and offers to change them.
- Screens that show the distance on its own take it off the name with one helper, `stripDistance` in `web/units.js`.
