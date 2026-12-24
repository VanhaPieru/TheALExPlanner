#!/usr/bin/env python3
"""Start The ALEX Planner: serves the API and the front end on 127.0.0.1 and opens the browser.

    python app.py                       start (the launchers do this inside their own virtual environment)
    python app.py --no-browser          don't open the browser
    python app.py --port 8123           use this port (default: 8000, or the next free one)
    python app.py --athlete NAME        open this athlete for this run (not remembered)
    python app.py --data-folder PATH    open this data folder for this run: its athlete, or with Garmin off when the
                                        folder is no athlete's on this PC

First run: with no athlete yet the browser shows a small setup page that asks for your name and a data folder (outside
this app folder; nothing personal is kept here). The athletes (a name, a data folder, a Garmin login on this PC) are
kept per user (Windows: %APPDATA%\\ALEX Planner, macOS: ~/Library/Application Support/ALEX Planner;
ALEX_PLANNER_CONFIG_DIR overrides it); the app opens the last athlete you used.

The server only answers on 127.0.0.1. Starting the app a second time opens the browser on the running one instead.
Closing the window (or Ctrl+C) stops it and releases the workspace lock.
"""
from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import List, Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from alex import APP_NAME, __version__  # noqa: E402
# the single-instance check (shared with the MCP server, QoL-22, architecture.md#ai-access)
from alex.instance import DEFAULT_PORT, HOST, PORT_SPAN, is_alex, port_free, running_instance  # noqa: E402,F401


def pick_port(preferred: int = DEFAULT_PORT, span: int = PORT_SPAN) -> int:
    """The first free port from ``preferred``; one chosen by the OS when none of the ``span`` ports is free."""
    for port in range(preferred, preferred + span):
        if port_free(port):
            return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((HOST, 0))
        return s.getsockname()[1]


def open_browser_when_ready(url: str, port: int, wait: float = 15.0) -> None:
    def run() -> None:
        end = time.time() + wait
        while time.time() < end:
            if is_alex(port, timeout=0.5):
                webbrowser.open(url)
                return
            time.sleep(0.2)
    threading.Thread(target=run, name="open-browser", daemon=True).start()


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=f"Start {APP_NAME}.")
    ap.add_argument("--no-browser", action="store_true", help="don't open the browser")
    ap.add_argument("--port", type=int, help=f"port to use (default {DEFAULT_PORT}, or the next free one)")
    ap.add_argument("--data-folder", help="open this data folder for this run (not remembered); Garmin is off when "
                                          "the folder is no athlete's on this PC")
    ap.add_argument("--athlete", dest="athlete", metavar="NAME",
                    help="open this athlete (name or id) for this run (not remembered)")
    args = ap.parse_args(argv)
    if args.athlete and args.data_folder:
        print("Give --athlete or --data-folder, not both.", file=sys.stderr)
        return 2

    if args.port is None:
        other = running_instance()
        if other is not None:
            url = f"http://{HOST}:{other}/"
            print(f"{APP_NAME} is already running at {url}")
            if not args.no_browser:
                webbrowser.open(url)
            return 0
    elif not port_free(args.port):
        print(f"Port {args.port} is already in use.", file=sys.stderr)
        return 1

    try:
        import uvicorn
        from alex.api import create_app
        from alex.appstate import AppState
        from alex.store import StoreError, config_problem
    except ImportError as e:
        print(f"A library is missing ({e}). Start the app with the launcher, which installs what it needs.",
              file=sys.stderr)
        return 1

    from alex import athletes
    state = AppState()
    try:
        if args.athlete:
            a = athletes.find(args.athlete)
            if a is None:
                print(f"No athlete '{args.athlete}' on this PC. Add one in the app (the athlete menu).", file=sys.stderr)
                return 1
            if not a.folder.is_dir():
                print(f"{a.name}'s data folder isn't there: {a.data_folder}", file=sys.stderr)
                return 1
            state.open_athlete(a)
        elif args.data_folder:
            state.open_folder(args.data_folder)
        else:
            state.open_current()
    except StoreError as e:
        print(f"Can't use the data folder: {e.message}", file=sys.stderr)
        return 1
    state.start_heartbeat()

    port = args.port or pick_port()
    url = f"http://{HOST}:{port}/"
    print(f"{APP_NAME} {__version__} is running at {url}")
    if state.folder is None and state.missing is not None:
        print(f"{state.missing.name}'s data folder isn't there: {state.missing.data_folder}. The browser shows what to do.")
    elif state.folder is None:
        print("First run: the browser asks for your name and where to keep your data.")
    else:
        if state.athlete is not None:
            print(f"Athlete: {state.athlete.name}")
        else:
            print("This folder is no athlete's on this PC: Garmin is off for this run.")
        print(f"Data folder: {state.folder}")
        if state.read_only:
            print("The workspace is open on another PC: this window is read-only until you take it over.")
    problem = config_problem()
    if problem:
        print(problem[:1].upper() + problem[1:])
    print("Close this window (or press Ctrl+C) to stop.")
    if not args.no_browser:
        open_browser_when_ready(url, port)
    config = uvicorn.Config(create_app(state), host=HOST, port=port, log_level="warning", access_log=False)
    try:
        uvicorn.Server(config).run()
    except KeyboardInterrupt:
        # Ctrl+C: uvicorn has already shut down gracefully; Python 3.12 re-raises it.
        print("Stopped.")
    finally:
        state.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
