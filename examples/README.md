# Examples

`starter.alex.json` is a **share file** (format `alex-share`) with a ready-to-use library for running and one sample plan. Everything in it is original, and nothing in it is personal: every zone points at one of **your own** profile paces (easy, marathon, threshold, 10K...), so each session runs at your paces once you have entered them in Profile.

## What is in it

| | |
|---|---|
| **Zones** (10) | Recovery and Easy (heart-rate caps, 70 % and 78 % of max), Steady, Marathon pace, Half-marathon pace, Threshold, 10K pace, 5K pace, VO2max and Strides (paces relative to yours) |
| **Workout types** (8) | Easy, Easy + speed, Long run, Steady, Threshold, Intervals, Race pace, Race, each with a colour and the set kinds it proposes |
| **Sets** (6) | Strides, Hill sprints, Threshold blocks, VO2 intervals and Race distance (patterns: reps and lengths are set where they are used), and Race-pace blocks (3 × 2 km at 10K pace, a fixed set) |
| **Workouts** (8) | Easy run, Easy + strides, Long run, Long run with fast finish, Threshold, Intervals, Race-pace session, Race |
| **Plan** (1) | **10K in 8 weeks**: four runs a week (Tue, Thu, Sat, Sun), 273 km in all, anchored on the final race (week 8, Sunday), with a 5 km tune-up race in week 5 and a label for each week |

Weekly km of the plan: 29, 34, 37, 37, 28, 40, 36, 32.

`starter-bike.alex.json` is a second share file: nine example **rides** (endurance, long, recovery, tempo, sweet spot, threshold, VO2max, 30/30, over-unders) with their zones, as a % of your own FTP or LTHR. Import it once Bike is one of your sports; no plan comes with it.

`starter-swim.alex.json` is a third one: six example **swims** (technique, endurance, CSS 10×100, CSS 8×200, speed 12×50, and the test that gives your CSS) with their zones, as an effort or as seconds beside your own CSS. They name no pool: they are read in yours, and every length fits a 25 or a 50, in metres or in yards. Import it once Swim is one of your sports; no plan comes with it.

## How to import it

In the app, choose **Import share file…** and pick `examples/starter.alex.json`:

- on the **welcome page** the first time you start the app (*Start from → Examples* imports the whole file; *Empty* imports only its zones and workout types, so the builders have something to pick from);
- or later, from **Settings**, or from the headers of the **Workouts**, **Sets** and **Plans** screens.

The preview shows what will be added, anything that clashes with what you already have, and the plan's km per week at your paces. Nothing is written until you click Import, and one Undo takes the whole import back. Then open **Plans**, pick *10K in 8 weeks* and *Apply* it with your race date.

Your paces matter: enter them in **Profile** first (or on the welcome page's "Your paces" step), since the zones are built from them.

## Checking a file without the app

    python -m alex.exchange check examples/starter.alex.json

prints what the import would do and ends with `OK`, or lists the errors. The same command checks any share file, including one an AI made from a PDF: see `docs/exchange/README.md`.

## Making your own

Edit the file in a text editor, or build your own workouts and plans in the app and use **Share…** to export them. `docs/exchange/README.md` explains the format, with examples.
