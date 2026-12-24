#!/bin/bash
# Start The ALEX Planner (macOS; also works on Linux: bash start.command).
# First run: creates a private Python environment and installs the libraries (needs the internet, once).
# The environment lives OUTSIDE this folder (default: ~/Library/Application Support/ALEX Planner/venv) so a synced
# folder (OneDrive, iCloud) doesn't copy thousands of files. Set ALEX_PLANNER_VENV to put it somewhere else.
# Extra arguments are passed to app.py (for example --no-browser or --port 8123).
# If double-clicking does nothing, run once in Terminal:  chmod +x start.command
cd "$(dirname "$0")" || exit 1

if [ -n "$ALEX_PLANNER_VENV" ]; then
  VENV="$ALEX_PLANNER_VENV"
elif [ "$(uname)" = "Darwin" ]; then
  VENV="$HOME/Library/Application Support/ALEX Planner/venv"
else
  VENV="${XDG_DATA_HOME:-$HOME/.local/share}/alex-planner/venv"
fi
VPY="$VENV/bin/python"
STAMP="$VENV/requirements.installed.txt"

fail() {
  echo
  echo "$1"
  echo "The ALEX Planner did not start. Read the message above."
  read -r -p "Press Enter to close. " _
  exit 1
}

if [ ! -x "$VPY" ]; then
  PYCMD=""
  for c in python3.13 python3.12 python3 python; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" >/dev/null 2>&1; then
      PYCMD="$c"
      break
    fi
  done
  [ -n "$PYCMD" ] || fail "Python 3.12 or later was not found. Install it from https://www.python.org/downloads/ and run this again."
  echo "First run: creating the Python environment in"
  echo "  $VENV"
  "$PYCMD" -m venv "$VENV" || fail "Could not create the Python environment in $VENV"
fi

if ! cmp -s requirements.txt "$STAMP"; then
  echo "Installing the libraries. This needs the internet and takes a minute, once."
  "$VPY" -m pip install --disable-pip-version-check -r requirements.txt || fail "Could not install the libraries. Check the internet connection and try again."
  cp requirements.txt "$STAMP"
fi

"$VPY" app.py "$@" || fail "The app stopped with an error."
