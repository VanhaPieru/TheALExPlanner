"""CONTRIBUTING.md#house-rules: the core modules are sport-agnostic and pure (grep tests on their code, comments and
docstrings left out). alex/engine.py and alex/validate.py name no running constant, never switch on a sport name and do
no I/O; alex/plans.py, profile.py and freeze.py do no I/O and use no running vocabulary; the core names no sport in its
strings and the export and plan modules read no clock (the caller passes it). One file for the three copies these guards
had (WP1, WP2, WP3 and the phase 1 fix pack, items 18 and 19)."""
import ast
import re
from pathlib import Path

import pytest

ALEX = Path(__file__).resolve().parent.parent / "alex"

# Running-specific vocabulary that must stay in alex/sports/run.py (case-sensitive substrings of code, not comments).
ENGINE_FORBIDDEN = [
    "running", "Running", "strides", "Strides", "Hill sprints", "hill sprint", "VO2", "Tempo", "Jog", "jog",
    "/km", "pace.zone", "heart.rate", "no.target", "sportTypeId", "warmup", "cooldown", "lap.button",
    "hrr", "lthr", "zone_mode", "Warm-up", "Cool-down", "1000 /", "6:40", "until lap",
    "marathon", "Progression stage", "(no ", "(edited)", "profile.run", "SPEED", "Hill",
]
VALIDATE_FORBIDDEN = [
    "running", "Running", "strides", "Strides", "Hill sprints", "hill sprint", "VO2", "Tempo", "Jog", "jog", "/km",
    "pace.zone", "heart.rate", "no.target", "sportTypeId", "warmup", "cooldown", "lap.button", "hrr",
    "zone_mode", "Warm-up", "Cool-down", "6:40", "marathon", "profile.run", "2:30", "10:00", "run.paces",
]
PURE_RUNNING = ["Strides", "Hill sprints", "VO2", "Tempo", "hrr", "lthr", "/km", "profile.run", "Warm-up", "pace.zone"]
NO_IO = ["open(", "Path(", "print(", "input(", "requests", "garminconnect", "write_text", "read_text"]
NO_IO_MODULES = {"engine.py": NO_IO, "validate.py": NO_IO + ["os.", "sys."],
                 "plans.py": NO_IO + ["os.", "shutil"], "profile.py": NO_IO + ["os.", "shutil"],
                 "freeze.py": NO_IO + ["os.", "shutil"], "event_text.py": NO_IO + ["os.", "shutil"],   # QoL-21
                 "multisport.py": NO_IO + ["os.", "shutil"], "multisport_ops.py": NO_IO + ["os.", "shutil"],
                 "multisport_garmin.py": NO_IO + ["os.", "shutil"], "race_day.py": NO_IO + ["os.", "shutil"]}   # WP17 M8
SPORT_SWITCH = re.compile(r"""(sport|\.key)\s*(==|!=|in)\s*[\(\["']""")
RUN_LITERAL = re.compile(r"""["']run["']""")


def _docstring_lines(tree):
    lines = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr) and isinstance(
                getattr(body[0], "value", None), ast.Constant) and isinstance(body[0].value.value, str):
            lines.update(range(body[0].lineno, body[0].end_lineno + 1))
    return lines


def code(name):
    """alex/<name>'s code without its comments and docstrings."""
    src = (ALEX / name).read_text(encoding="utf-8")
    doc = _docstring_lines(ast.parse(src))
    return "\n".join("" if i in doc or line.lstrip().startswith("#") else re.sub(r"\s#.*$", "", line)
                     for i, line in enumerate(src.splitlines(), start=1))


# ----------------------------------------------------------------------------- the engine and the validator (WP1, WP3)
@pytest.mark.parametrize("name, forbidden", [("engine.py", ENGINE_FORBIDDEN), ("validate.py", VALIDATE_FORBIDDEN)])
def test_no_running_constant_and_never_a_switch_on_a_sport_name(name, forbidden):
    text = code(name)
    found = [t for t in forbidden if t in text]
    assert not found, f"running-specific tokens in alex/{name}: {found}"
    assert not SPORT_SWITCH.search(text), f"alex/{name} compares a sport name"
    assert not RUN_LITERAL.search(text), f"alex/{name} names the run sport"


@pytest.mark.parametrize("name", sorted(NO_IO_MODULES))
def test_pure_modules_do_no_io(name):
    text = code(name)
    found = [t for t in NO_IO_MODULES[name] if t in text]
    assert not found, f"I/O in alex/{name}: {found}"


# ----------------------------------------------------------------------------- plans, profile, freeze (WP2)
@pytest.mark.parametrize("name", ["plans.py", "profile.py", "freeze.py"])
def test_pure_modules_name_no_sport(name):
    text = code(name)
    assert not [t for t in PURE_RUNNING if t in text], f"running vocabulary in alex/{name}"
    assert not RUN_LITERAL.search(text.replace('sport: str = "run"', "")), f"sport name in alex/{name}"


# ----------------------------------------------------------------------------- the rest of the core (WP17 M1a)
@pytest.mark.parametrize("name", ["api.py", "exchange.py", "garmin_tools.py", "fitness.py", "matching.py",
                                  "multisport.py", "multisport_ops.py", "multisport_garmin.py", "race_day.py",
                                  "quick_add.py"])
def test_the_rest_of_the_core_names_no_sport(name):
    """A sport comes from the item, from the enabled sports, or from ``DEFAULT_SPORTS``: never by name."""
    text = code(name)
    assert not RUN_LITERAL.search(text), f"alex/{name} names the run sport"
    assert not re.search(r"""\bsport(_key)?\s*(==|!=|in)\s*[\(\["']""", text), f"alex/{name} compares a sport name"
    assert "profile.run" not in text or name == "fitness.py", f"alex/{name} reads the run profile"


# ----------------------------------------------------------------------------- phase 1 fix pack, items 18 and 19
def test_the_core_names_no_sport_and_pure_modules_read_no_clock():
    for name in ("model.py", "plans.py", "ops.py", "exports.py", "freeze.py", "validate.py", "engine.py",
                 "event_text.py", "multisport.py", "multisport_ops.py", "multisport_garmin.py", "race_day.py"):
        src = (ALEX / name).read_text(encoding="utf-8")
        tree = ast.parse(src)
        strings = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        docs = {n.body[0].value.value for n in ast.walk(tree) if getattr(n, "body", None) and isinstance(n.body, list)
                and isinstance(n.body[0], ast.Expr) and isinstance(getattr(n.body[0], "value", None), ast.Constant)}
        assert "run" not in [s for s in strings if s not in docs], f"alex/{name} names the run sport"
    for name in ("exports.py", "ics.py", "event_text.py", "freeze.py", "plans.py"):
        text = (ALEX / name).read_text(encoding="utf-8")
        assert not re.search(r"\b(datetime|dt)\.(datetime\.)?(now|today|utcnow)\(|\bdate\.today\(|time\.time\(", text), name
