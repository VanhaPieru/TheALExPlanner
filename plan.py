#!/usr/bin/env python3
"""The ALEX Planner's command line: checks, exports and Garmin previews on the app's workspace (workspace.json).

    python plan.py                              menu
    python plan.py check                        validate the plan and list the upcoming sessions, week by week
    python plan.py export [--out DIR]           write garmin_workouts.json and plan.ics (default: the data folder's exports/)
    python plan.py push --dry-run               show what would change on Garmin, change nothing
    python plan.py prune --dry-run              list plan workouts no session uses any more
    python plan.py remove --dry-run             show what removing the whole plan would change
    python plan.py remove --future-only --dry-run   the same, from today on only
    python plan.py garmin-backup [--out DIR]    save every workout in the Garmin account + calendar entries (read-only)

Options: --athlete NAME (whose plan and Garmin login; default: the athlete the app opens),
--folder PATH (a data folder; alone, it picks the athlete whose folder it is), --from YYYY-MM-DD, --to YYYY-MM-DD.

The workspace is only read, never written, and the app's lock is never taken, so this runs while the app is open.
push, prune and remove for real change Garmin and the workspace's links (undo, change log, lock): do them in the app
(Sync view). The old workbook tool was removed with the Excel import.
The dry runs and garmin-backup use the athlete's Garmin login the app saved (QoL-23, D-W245): the data folder and the
login always come from the same athlete, and a folder that is no athlete's on this PC gets no Garmin command (check and
export work on any folder). A login with the athlete's own password asks for it here; the Garmin password never is.
"""
import argparse
import datetime as dt
import getpass
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from alex import athletes  # noqa: E402
from alex import garmin_sync as GS  # noqa: E402
from alex import garmin_tools as GT  # noqa: E402
from alex import model as M  # noqa: E402
from alex.exports import ExportError, garmin_export, ics_stamp, ics_text, rendered_days  # noqa: E402
from alex.ops import OpsError  # noqa: E402
from alex.sports import counts_km  # noqa: E402
from alex.store import APP_DIR, EXPORTS_DIR, WORKSPACE_FILE, atomic_write, config_problem  # noqa: E402
from alex.validate import validate  # noqa: E402

COMMANDS = {
    "check": "validate the plan and list the upcoming sessions",
    "export": "write garmin_workouts.json and plan.ics",
    "push": "preview the Garmin changes (--dry-run; the real push is in the app)",
    "prune": "preview the deletion of unused plan workouts (--dry-run)",
    "remove": "preview the removal of the plan from Garmin (--dry-run; --future-only: from today on)",
    "garmin-backup": "save every workout in your Garmin account + calendar entries to a file; changes nothing",
}
APP_ONLY = ("Pushing, pruning and removing change Garmin and the workspace's links: do it in the app (Sync view).\n"
            "Preview the change here first with --dry-run, for example:  python plan.py push --dry-run")
NO_DATA_FOLDER = ("No ALEX Planner data folder yet. Start the app (Start ALEX Planner.bat, or python app.py), add an "
                  "athlete on its setup page, then run this again. Or give a folder with --folder PATH.")
NO_BACKUP_FOLDER = ("garmin-backup: the ALEX Planner app has no athlete set up yet, so there is no default place for "
                    "the backup.\nGarmin backups never go in the app folder. Give a folder outside it with --out, "
                    "for example:\n    python plan.py garmin-backup --out \"C:\\Users\\you\\Documents\\Garmin backups\"")
NOT_AN_ATHLETE = ("This folder isn't an athlete on this PC, so it has no Garmin login here: use --athlete NAME, or add "
                  "the folder in the app (the athlete menu, Add athlete…). check and export work on any folder.")


def today_date() -> dt.date:
    """Today (local). A function so the tests can fix the day."""
    return dt.date.today()


# ----------------------------------------------------------------------------- the athlete and the workspace (read only)
def athlete_of(a):
    """The athlete this command is for (QoL-23, user-guide.md#command-line): ``--athlete``, else the athlete whose
    folder ``--folder`` is, else (no ``--folder``) the athlete the app opens. None: a folder that is no athlete's, or no
    athlete yet."""
    problem = config_problem()
    if problem and not a.folder:
        sys.exit(problem[:1].upper() + problem[1:])
    lst = athletes.load()
    key = getattr(a, "athlete", None)
    if key:
        found = athletes.find(key, lst=lst)
        if found is None:
            names = ", ".join(x.name for x in lst.athletes) or "none yet"
            sys.exit(f"No athlete '{key}' on this PC (athletes: {names}).")
        if a.folder and not athletes.same_folder(a.folder, found.data_folder):
            sys.exit(f"--folder isn't {found.name}'s data folder: give one of them.")
        return found
    if a.folder:
        return athletes.by_folder(Path(a.folder).expanduser(), lst=lst)
    return lst.current_athlete() or (lst.athletes[0] if lst.athletes else None)


def data_folder(arg=None, athlete=None) -> Path:
    """``--folder``, else the athlete's data folder (the per-user config, read only)."""
    folder = Path(arg).expanduser() if arg else (athlete.folder if athlete is not None else None)
    if folder is None or not folder.is_dir():
        sys.exit(NO_DATA_FOLDER)
    return folder


def garmin_client(athlete):
    """The athlete's saved Garmin login (asks for the athlete's own password when the login has one); stops when the
    folder is no athlete's. ``ALEX_GARMIN_TOKENSTORE`` (development) wins, as in the app."""
    tokens = athletes.tokens_for(athlete)
    if tokens is None:
        sys.exit(NOT_AN_ATHLETE)
    print(GT.athlete_line(athlete, tokens))
    try:
        GS.cli_client(tokens, ask=getpass.getpass, say=print)
    except OpsError as e:
        print(e.message)
        return tokens, False
    return tokens, True


def load_workspace(folder: Path) -> M.Workspace:
    """Parse ``workspace.json`` in memory. Nothing is written: no migration is saved, no lock is taken, no backup made."""
    path = folder / WORKSPACE_FILE
    if not path.is_file():
        sys.exit(f"No workspace in {folder}: the app hasn't saved a plan there yet. Open the app with this folder "
                 "and finish its setup page (create the workspace), then run this again.")
    try:
        ws, _data, _steps = M.parse_workspace(path.read_bytes())
    except (ValueError, OSError) as e:
        sys.exit(f"{path} can't be read ({e}). Nothing was changed. Restore a good copy from the app's Settings → Backups.")
    return ws


def _iso(d):
    return d.isoformat() if d else None


# ----------------------------------------------------------------------------- check
def cmd_check(ws: M.Workspace, a) -> int:
    start = a.start or today_date()
    issues = validate(ws)
    errors = [i for i in issues if i.severity == "error"]
    for i in issues:
        where = i.where
        target = f" {where.id}" if where and where.id else ""
        print(f"{i.severity}: {where.kind if where else 'plan'}{target}: {i.message}")
    try:
        days = rendered_days(ws, start=start, end=a.end)
    except ExportError as e:
        print("Some sessions can't be built:")
        for p in e.problems:
            print("  " + p)
        return 1
    prefix = ws.settings.garmin_prefix
    week = None
    for d, _payload, _version, frozen in days:
        monday = d.date - dt.timedelta(days=d.date.weekday())
        if monday != week:
            week = monday
            print(f"\nWeek of {monday:%a %d %b %Y}")
        name = d.name[len(prefix):] if prefix and d.name.startswith(prefix) else d.name
        print(f"  {d.date:%a %Y-%m-%d}  {name}{'  [frozen]' if frozen else ''}")
        print(f"      {d.summary}")
    km = sum(float(d.km) for d, *_ in days if counts_km(d.sport.key))
    if errors:
        print(f"\n{len(errors)} error(s): fix them in the app (Issues list) before exporting or pushing.")
        return 1
    print(f"\nOK: {len(days)} sessions from {start}, {km:.0f} km, {len(issues)} warning(s).")
    return 0


# ----------------------------------------------------------------------------- export
def cmd_export(ws: M.Workspace, a, folder: Path) -> int:
    out = Path(a.out).expanduser().resolve() if a.out else folder / EXPORTS_DIR
    try:
        data = garmin_export(ws, dt.datetime.now())
        ics = ics_text(ws, ics_stamp(dt.datetime.now(dt.timezone.utc)))
    except ExportError as e:
        print("The export is refused; these days can't be built:")
        for p in e.problems:
            print("  " + p)
        return 1
    out.mkdir(parents=True, exist_ok=True)
    json_path, ics_path = out / "garmin_workouts.json", out / "plan.ics"
    atomic_write(json_path, (json.dumps(data, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))
    atomic_write(ics_path, ics.encode("utf-8"))
    events = sum(1 for line in ics.splitlines() if line == "BEGIN:VEVENT")
    print(f"Wrote {json_path} ({len(data['workouts'])} workouts, {len(data['schedule'])} dates)")
    print(f"Wrote {ics_path} ({events} events)")
    return 0


# ----------------------------------------------------------------------------- Garmin previews (read only)
def cmd_dry_run(ws: M.Workspace, folder: Path, a, athlete=None) -> int:
    """push / prune / remove --dry-run: alex.garmin_sync.dry_run reads Garmin and prints what the app would do."""
    tokens, ok = garmin_client(athlete)
    if not ok:
        return 1
    try:
        res = GS.dry_run(ws, today_date(), folder, action=a.command, frm=_iso(a.start), to=_iso(a.end),
                         future_only=bool(a.future_only), tokens=tokens)
    except OpsError as e:
        print(e.message)
        for i in e.issues:
            print("  " + i.get("message", ""))
        return 1
    for line in res["lines"]:
        print(line)
    print("Dry run: nothing was changed on Garmin or in the workspace.")
    return 0


# ----------------------------------------------------------------------------- garmin-backup
def backup_folder(out=None, data=None):
    """Where ``garmin-backup`` writes (Garmin backups never live in the app folder): ``--out`` when given, else
    ``garmin-backups/`` in the athlete's data folder, else None."""
    if out:
        folder = Path(out).expanduser().resolve()
        try:
            folder.relative_to(APP_DIR.resolve())
        except ValueError:
            return folder
        sys.exit(f"garmin-backup: {folder} is inside the app folder. Garmin backups never go there: "
                 "choose a folder outside it with --out.")
    return Path(data).expanduser() / "garmin-backups" if data else None


def cmd_garmin_backup(a) -> int:
    """A read-only backup of the athlete's whole Garmin account (alex.garmin_tools.backup, as the app's)."""
    athlete = athlete_of(a)
    base = Path(a.folder).expanduser() if a.folder else (athlete.folder if athlete is not None else None)
    folder = backup_folder(a.out, base)
    if folder is None:
        sys.exit(NO_BACKUP_FOLDER)
    tokens, ok = garmin_client(athlete)            # a folder no athlete has: stops (NOT_AN_ATHLETE)
    if not ok:
        return 1
    print(f"Backup folder: {folder}")
    prefix = GT.DEFAULT_PREFIX
    if base is not None and (base / WORKSPACE_FILE).is_file():
        try:
            prefix = load_workspace(base).settings.garmin_prefix or prefix
        except SystemExit:
            pass
    try:
        path = GT.backup(GS.client(tokens), folder, prefix=prefix, start=a.start, end=a.end, progress=print,
                         reason="manual")
    except GT.BackupError as e:
        print(f"Error: {e}")
        return 1
    print(f"Saved {path}")
    print(GT.summarise(path))
    print("Nothing was changed on Garmin.")
    return 0


# ----------------------------------------------------------------------------- CLI
MENU = [("check", []), ("export", []), ("push", ["--dry-run"]), ("prune", ["--dry-run"]),
        ("remove", ["--future-only", "--dry-run"]), ("garmin-backup", [])]


def menu():
    print("\nALEX Planner command line. What do you want to do?\n")
    for i, (c, extra) in enumerate(MENU, 1):
        label = " ".join([c] + extra)
        desc = {"push --dry-run": "preview the changes on Garmin, change nothing",
                "prune --dry-run": "list plan workouts no session uses",
                "remove --future-only --dry-run": "preview removing the plan from Garmin from today on"}.get(label, COMMANDS[c])
        print(f"  {i}  {label:<34} {desc}")
    print("  q  quit\n")
    while True:
        ans = input("Choice: ").strip().lower()
        if ans in ("q", "quit", ""):
            return None
        if ans.isdigit() and 1 <= int(ans) <= len(MENU):
            c, extra = MENU[int(ans) - 1]
            return [c] + extra
        print("  Type a number from the list, or q.")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=list(COMMANDS), help="check, export, push, prune, remove or garmin-backup")
    ap.add_argument("--athlete", dest="athlete", metavar="NAME",
                    help="the athlete (name or id) whose plan and Garmin login to use (default: the one the app opens)")
    ap.add_argument("--folder", help="a data folder (default: the athlete's); alone, it picks the athlete whose folder "
                                     "it is")
    ap.add_argument("--from", dest="start", type=dt.date.fromisoformat,
                    help="first date (check; push, prune and remove default to today)")
    ap.add_argument("--to", dest="end", type=dt.date.fromisoformat, help="last date")
    ap.add_argument("--dry-run", action="store_true", help="push, prune, remove: show the changes, change nothing")
    ap.add_argument("--future-only", action="store_true", help="remove: from today (or --from) on only")
    ap.add_argument("--out", help="export or garmin-backup: the folder to write to")
    return ap


def run(a) -> int:
    if a.command == "garmin-backup":
        return cmd_garmin_backup(a)
    if a.command in ("push", "prune", "remove") and not a.dry_run:
        print(APP_ONLY)
        return 2
    athlete = athlete_of(a)
    folder = data_folder(a.folder, athlete)
    ws = load_workspace(folder)
    if a.command == "check":
        return cmd_check(ws, a)
    if a.command == "export":
        return cmd_export(ws, a, folder)
    return cmd_dry_run(ws, folder, a, athlete)


def _printable_output() -> None:
    """The plan's names use ≤, · and ×: a console or a redirected output that isn't UTF-8 (Windows' cp1252 when the
    output goes to a file or a pipe) shows '?' for those characters instead of stopping the command."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


def main(argv=None) -> int:
    _printable_output()
    argv = list(sys.argv[1:] if argv is None else argv)
    from_menu = not argv
    if from_menu:
        choice = menu()
        if not choice:
            return 0
        argv = choice
    try:
        return run(build_parser().parse_args(argv))
    finally:
        if from_menu:
            input("\nPress Enter to close.")


if __name__ == "__main__":
    sys.exit(main())
