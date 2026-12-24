"""Two athletes of one PC with the same Garmin account: a push names the other one before anything is deleted, and leaves
their workouts alone when they can be told apart (the fake Garmin, made-up people)."""
import json

import pytest

from fakes import FakeGarmin
from test_athletes_login import _push, ae, login  # noqa: F401

from alex import ai_push


def on_account():
    return {i: w["workoutName"] for i, w in FakeGarmin.W.items()}, {i: dict(c) for i, c in FakeGarmin.C.items()}


@pytest.fixture
def two(ae):  # noqa: F811
    """Both logged in to one account, Jamie's plan already sent; the other plan is open."""
    FakeGarmin.display_name = "one_account"
    f = ae.folder_b / "workspace.json"
    ws = json.loads(f.read_text(encoding="utf-8"))
    for e in ws["calendar"]:                                          # both start from one made-up plan: its links go
        e.pop("garmin", None)
    f.write_text(json.dumps(ws), encoding="utf-8")
    assert ae.switch(ae.b).status_code == 200
    assert login(ae)["ok"]
    d, r = _push(ae)
    assert r.status_code == 200 and not d["shared_with"], r.text      # the other plan sent nothing yet
    ae.jamies = on_account()
    ae.file_b = f
    assert ae.jamies[0] and ae.switch(ae.a).status_code == 200
    assert login(ae)["ok"]
    return ae


def preview(ae, action="push", **kw):  # noqa: F811
    r = ae.post("/api/garmin/dry-run", {"action": action, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def test_the_other_athletes_workouts_are_named_and_left_alone(two):
    was = two.file_b.read_bytes()
    for action, kw in (("push", {}), ("prune", {}), ("remove", {}), ("remove", {"future_only": False})):
        d = preview(two, action, **kw)
        assert [(o["name"], o["known"], o["code"]) for o in d["shared_with"]] == [("Jamie", True, "garmin_shared.left_alone")]
        assert "Jamie" in d["lines"][0]
        assert not {r.get("workout_id") for r in d["rows"]} & set(two.jamies[0]), action
    ai = ai_push.preview_answer(preview(two))
    assert "Another athlete" in ai["warning"] and "Jamie" not in json.dumps(ai)
    _d, r = _push(two)
    assert r.status_code == 200 and not r.json()["errors"]
    names, items = on_account()
    assert two.jamies[0].items() <= names.items() and two.jamies[1].items() <= items.items()
    assert len(names) == 2 * len(two.jamies[0])                       # each plan has its own, whatever the names
    assert preview(two)["nothing_to_do"]
    assert two.switch(two.b).status_code == 200                       # and the other way round
    d = preview(two)
    assert d["nothing_to_do"] and [o["name"] for o in d["shared_with"]] == ["Alex"]
    assert two.file_b.read_bytes() == was


def test_a_copy_of_the_same_plan_is_only_warned_about(two):
    """The other plan holds this one's links: which workout is whose can't be told, so the push works as before."""
    _d, r = _push(two)
    assert r.status_code == 200
    two.file_b.write_bytes((two.folder_a / "workspace.json").read_bytes())
    d = preview(two)
    assert [(o["name"], o["known"]) for o in d["shared_with"]] == [("Jamie", False)]
    assert "may change or delete" in d["shared_with"][0]["message"]
    assert {r["workout_id"] for r in d["rows"] if r["op"] == "delete"} == set(two.jamies[0])


@pytest.mark.parametrize("change,names", [("unreadable", ["Jamie"]), ("prefix", []), ("account", [])])
def test_who_is_warned_about(two, change, names):
    if change == "unreadable":
        two.file_b.write_text("{", encoding="utf-8")
    else:
        ws = json.loads(two.file_b.read_text(encoding="utf-8"))
        if change == "prefix":
            ws["settings"]["garmin_prefix"] = "JAMIE · "
        else:
            ws["garmin_sync"]["account"] = "another"
            two.tokens(two.b).account_file.write_text('{"display_name": "another"}', encoding="utf-8")
        two.file_b.write_text(json.dumps(ws), encoding="utf-8")
    d = preview(two)
    assert [o["name"] for o in d["shared_with"]] == names and not any(o["known"] for o in d["shared_with"])
