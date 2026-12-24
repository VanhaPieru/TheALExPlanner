"""Save the screenshots of the web UI for a look at the layout (never part of a normal test run).

    python dev/screenshots.py <folder>            the screenshot-only flows (pytest marker "screenshots")
    python dev/screenshots.py <folder> --all      also every browser test that saves a screenshot on the way

The browser tests run on the same throw-away data as in the test suite (tests/conftest.py); nothing touches your data
folder or Garmin. Needs Playwright and its Chromium, like the browser tests.
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(argv):
    if not argv or argv[0].startswith("-"):
        print(__doc__)
        return 2
    out = Path(argv[0]).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, ALEX_SCREENSHOTS=str(out))
    marker = "slow" if "--all" in argv[1:] else "screenshots"
    cmd = [sys.executable, "-m", "pytest", "-q", "-m", marker, str(ROOT / "tests")]
    code = subprocess.call(cmd, cwd=ROOT, env=env)
    print(f"Screenshots in {out}")
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
