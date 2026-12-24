"""WP2: alex/store.py — data folder, atomic save, backups (D-W19), migration hook, refusing a corrupted file,
the single apply_change write path with undo/redo (D-W02, architecture.md#one-write-path), frozen days
(architecture.md#frozen-past-days) and the lock-file primitives (D-W03, architecture.md#the-lock). All on temporary
folders."""
import copy
import datetime as dt
import json
import os
from pathlib import Path

import pytest

from alex import model as M
from alex import store as S
from alex.freeze import freeze_patches
from alex.store import (ChangeConflictError, CorruptWorkspaceError, FrozenEntryError, InvalidChangeError,
                        LockedError, NothingToUndoError, Store, StoreError, WorkspaceLock)
from conftest import wpd_data  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "workspace_wpd.json"


class Clock:
    def __init__(self, start=dt.datetime(2026, 11, 20, 14, 0, 0)):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, **kw):
        self.now += dt.timedelta(**kw)


@pytest.fixture
def data():
    """The tracked fixture (schema 3, never edited) at the current schema: the migrations 3 -> 5 change no data."""
    return M.migrate(json.loads(FIXTURE.read_text(encoding="utf-8")))[0]


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(tmp_path, data, clock):
    Store(tmp_path, clock=clock).create(data)
    return Store.open(tmp_path, clock=clock)


def entry(store, cid):
    return copy.deepcopy(next(e for e in store.data()["calendar"] if e["id"] == cid))


def edit(cid, store, **changes):
    e = entry(store, cid)
    e.update(changes)
    return {"label": f"Edit {cid}", "patches": [{"path": ["calendar", cid], "after": e}]}


def file_bytes(store):
    return store.path.read_bytes()


# ----------------------------------------------------------------------------- save / load
def test_create_writes_canonical_utf8_and_round_trips(tmp_path, data, store):
    raw = file_bytes(store)
    assert raw == M.dumps(M.load_workspace(data)).encode("utf-8") and not raw.startswith(b"\xef\xbb\xbf")
    assert "·" in raw.decode("utf-8")                     # characters kept, not \u escapes
    assert M.dump_workspace(store.workspace()) == M.canonical(M.dump_workspace(M.load_workspace(data)))
    other = tmp_path / "copy"
    copy = Store(other)
    copy.create(store.workspace())
    assert (other / "workspace.json").read_bytes() == raw
    assert store.etag == S.etag_of(raw, tmp_path) and len(store.etag) == 16
    assert copy.etag != store.etag                       # fix pack 2 R3: the same bytes in another folder, another etag
    assert (tmp_path / "backups").is_dir() and (tmp_path / "exports").is_dir()


def test_create_refuses_an_existing_file(store, data):
    with pytest.raises(ChangeConflictError):
        Store(store.folder).create(data)


def test_canonical_order_sorts_every_collection(data):
    shuffled = copy.deepcopy(data)
    for k in M.COLLECTIONS:
        if k in shuffled:                                   # exercises is left out of a file that has none
            shuffled[k] = list(reversed(shuffled[k]))
    assert M.dumps(shuffled) == M.dumps(data)
    cal = M.canonical(data)["calendar"]
    assert [(c["date"], c["id"]) for c in cal] == sorted((c["date"], c["id"]) for c in cal)


# ----------------------------------------------------------------------------- corrupted files
@pytest.mark.parametrize("bad", [
    b"{\"schema\": 1, \"settings\": ",                                     # truncated JSON
    b"\xff\xfe garbage",                                                   # not UTF-8
    b"[1, 2, 3]",                                                          # not an object
])
def test_corrupted_file_is_refused_and_backups_remain(store, bad, clock):
    store.apply_change(edit("c_q1w2e3", store, km=9))                      # first save: a periodic backup
    backups = [b.name for b in store.list_backups()]
    assert len(backups) == 1
    store.path.write_bytes(bad)
    with pytest.raises(CorruptWorkspaceError) as e:
        Store(store.folder).load()
    assert e.value.backup == backups[0] and e.value.status == 500
    assert store.path.read_bytes() == bad, "the corrupted file is left as it is"
    assert [b.name for b in store.list_backups()] == backups
    # restoring the good backup works; the bad file is kept as a "before restore" backup
    clock.advance(minutes=1)
    fresh = Store(store.folder, clock=clock)
    fresh.restore_backup(backups[0])
    assert Store.open(store.folder).workspace().calendar[2].km == 8
    reasons = [b.reason for b in fresh.list_backups()]
    assert reasons[0] == "before restore" and fresh.latest_good_backup() == backups[0]


def test_structurally_wrong_file_is_refused(store, data):
    bad = copy.deepcopy(data)
    bad["calendar"][0]["colour"] = "red"
    store.path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(CorruptWorkspaceError, match="unknown key"):
        Store(store.folder).load()


def test_newer_schema_is_refused(store, data):
    store.apply_change(edit("c_q1w2e3", store, km=9))                      # a good backup exists
    assert store.latest_good_backup()
    newer = dict(data, schema=M.SCHEMA_VERSION + 1)
    store.path.write_text(json.dumps(newer), encoding="utf-8")
    before = file_bytes(store)
    with pytest.raises(CorruptWorkspaceError, match="newer version") as e:
        Store(store.folder).load()
    # D-W281: say what to do (update the app), and never send the user to an older backup: it would lose data
    msg = e.value.message
    assert f"schema {M.SCHEMA_VERSION + 1}; this version reads {M.SCHEMA_VERSION}" in msg and "Update the app" in msg
    assert e.value.backup is None and "Settings → Backups" not in msg
    assert file_bytes(store) == before


def test_a_schema_3_file_is_backed_up_and_migrated_to_9(tmp_path, clock):
    """D-W281: the tracked schema-3 fixture opens through MIGRATIONS[3] to [8]: a backup of the original first, then
    the file is saved as schema 9 with nothing else changed; opening it again migrates nothing."""
    original = FIXTURE.read_bytes()
    (tmp_path / "workspace.json").write_bytes(original)
    s = Store.open(tmp_path, clock=clock)
    assert s.workspace().schema == 9
    saved = file_bytes(s)
    as_3 = M.dumps(M.load_workspace(json.loads(original)))                 # the canonical schema-3 file
    assert saved.decode("utf-8") == as_3.replace('"schema": 3,', '"schema": 9,', 1)
    (b,) = s.list_backups()
    assert b.reason == "schema migration to schema 9" and (tmp_path / "backups" / b.name).read_bytes() == original
    again = Store.open(tmp_path, clock=clock)                              # idempotent: no second migration
    assert [x.name for x in again.list_backups()] == [b.name] and file_bytes(again) == saved


def test_save_never_overwrites_a_file_changed_on_disk(store):
    store.path.write_bytes(b"not json any more")
    with pytest.raises(ChangeConflictError) as e:
        store.apply_change(edit("c_q1w2e3", store, km=9))
    assert e.value.status == 409 and e.value.detail["changed_on_disk"]
    assert store.path.read_bytes() == b"not json any more"


def test_failed_write_leaves_the_file_intact(store, monkeypatch):
    before = file_bytes(store)

    def boom(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(S.os, "replace", boom)
    with pytest.raises(OSError):
        store.apply_change(edit("c_q1w2e3", store, km=9), backup="test")
    monkeypatch.undo()
    assert file_bytes(store) == before
    assert not [p for p in store.folder.rglob("*.tmp")], "temp files cleaned up"


# ----------------------------------------------------------------------------- migration hook
def test_migration_hook_backs_up_migrates_and_saves(store, monkeypatch):
    cur = M.SCHEMA_VERSION

    def to_next(d):
        d["settings"]["workspace_name"] += " (migrated)"
        return d
    monkeypatch.setattr(M, "SCHEMA_VERSION", cur + 1)
    monkeypatch.setitem(M.MIGRATIONS, cur, to_next)
    original = file_bytes(store)
    s = Store.open(store.folder)
    assert s.workspace().schema == cur + 1 and s.workspace().settings.workspace_name.endswith(" (migrated)")
    assert json.loads(file_bytes(s))["schema"] == cur + 1
    b = s.list_backups()[0]
    assert b.reason == f"schema migration to schema {cur + 1}"
    assert (store.folder / "backups" / b.name).read_bytes() == original


def test_missing_migration_is_refused(store, monkeypatch):
    cur = M.SCHEMA_VERSION
    monkeypatch.setattr(M, "SCHEMA_VERSION", cur + 2)
    monkeypatch.setitem(M.MIGRATIONS, cur, lambda d: d)
    with pytest.raises(CorruptWorkspaceError, match=f"no migration from schema {cur + 1}"):
        Store(store.folder).load()


# ----------------------------------------------------------------------------- apply_change / undo / redo
def test_apply_undo_redo_are_byte_identical(store):
    before, etag0 = file_bytes(store), store.etag
    res = store.apply_change(edit("c_q1w2e3", store, km=9.5, note="Windy"))
    after = file_bytes(store)
    assert res.saved and res.change_id and res.etag == store.etag != etag0
    assert res.touched == [["calendar", "c_q1w2e3"]] and after != before
    store.undo()
    assert file_bytes(store) == before and store.etag == etag0
    store.redo()
    assert file_bytes(store) == after
    with pytest.raises(NothingToUndoError):
        store.redo()


def test_every_kind_of_patch_undoes(store):
    before = file_bytes(store)
    d = store.data()
    new_set = dict(d["sets"][0], id="set_copy", name="Copy")
    prof = copy.deepcopy(d["profile"])
    prof["run"]["paces"]["vo2"] = "4:11"
    op = {"label": "Mixed", "patches": [
        {"path": ["sets", "set_copy"], "after": new_set},                         # create
        {"path": ["calendar", "c_z9y8x7"], "after": None},                       # delete
        {"path": ["profile"], "after": prof},                                     # singleton
        {"path": ["calendar_weeks", "2027-01-04"], "after": {"week_start": "2027-01-04", "label": "Snow", "phase": None}},
        {"path": ["zones", "jog"], "after": dict(next(t for t in d["zones"] if t["key"] == "jog"), name="Easy jog")},
    ]}
    res = store.apply_change(op)
    assert len(res.touched) == 5
    ws = store.workspace()
    assert "set_copy" in {s.id for s in ws.sets} and "c_z9y8x7" not in {c.id for c in ws.calendar}
    store.undo()
    assert file_bytes(store) == before


def test_composite_op_of_40_entries_undoes_in_one_call(store):
    before = file_bytes(store)
    base = entry(store, "c_q1w2e3")
    patches = []
    for i in range(40):
        e = dict(copy.deepcopy(base), id=f"c_bulk{i:04d}", date=(dt.date(2027, 1, 1) + dt.timedelta(days=i)).isoformat())
        patches.append({"path": ["calendar", e["id"]], "after": e})
    res = store.apply_change({"label": "Apply plan", "patches": patches})
    assert res.backup is not None and store.list_backups()[0].reason == "bulk change"
    assert len(store.workspace().calendar) == 45
    store.undo()
    assert file_bytes(store) == before


def test_fifty_one_ops_only_fifty_undo(store):
    first = None
    for i in range(51):
        store.apply_change(edit("c_q1w2e3", store, km=10 + i))
        if i == 0:
            first = file_bytes(store)
    for _ in range(50):
        store.undo()
    with pytest.raises(NothingToUndoError):
        store.undo()
    assert file_bytes(store) == first


def test_no_op_is_not_saved_or_recorded(store):
    before, mtime = file_bytes(store), os.stat(store.path).st_mtime_ns
    res = store.apply_change(edit("c_q1w2e3", store))
    assert res.change_id is None and not res.saved and not store.can_undo()
    assert file_bytes(store) == before and os.stat(store.path).st_mtime_ns == mtime


def test_before_is_filled_in_by_the_store(store):
    op = edit("c_q1w2e3", store, km=12)
    op["patches"][0]["before"] = {"id": "c_q1w2e3", "nonsense": True}         # the caller's 'before' is ignored
    store.apply_change(op)
    store.undo()
    assert store.workspace().calendar[2].km == 8


@pytest.mark.parametrize("patch, msg", [
    ({"path": ["calendar", "c_q1w2e3"], "after": {"id": "c_q1w2e3", "colour": 1}}, "unknown key"),
    ({"path": ["calendar", "c_other"], "after": None, "x": 1}, None),               # deleting nothing is a no-op
    ({"path": ["calendars", "c_q1w2e3"], "after": None}, "unknown path"),
    ({"path": ["settings", "x"], "after": {}}, "replaced as a whole"),
    ({"path": ["settings"], "after": None}, "can't be deleted"),
])
def test_structural_errors_refuse_the_change(store, patch, msg):
    before = file_bytes(store)
    op = {"label": "Bad", "patches": [patch]}
    if msg is None:
        assert store.apply_change(op).change_id is None
    else:
        with pytest.raises(InvalidChangeError, match=msg):
            store.apply_change(op)
    assert file_bytes(store) == before


def test_path_and_id_must_agree(store):
    e = entry(store, "c_q1w2e3")
    with pytest.raises(InvalidChangeError, match="doesn't match its path"):
        store.apply_change({"label": "x", "patches": [{"path": ["calendar", "c_elsewhere"], "after": e}]})


def test_stale_etag_is_refused(store):
    etag = store.etag
    store.apply_change(edit("c_q1w2e3", store, km=9), if_match=f'"{etag}"')
    with pytest.raises(ChangeConflictError, match="stale etag"):
        store.apply_change(edit("c_q1w2e3", store, km=10), if_match=etag)


def test_changed_on_disk_needs_a_reload(store, data):
    store.apply_change(edit("c_q1w2e3", store, km=9))
    other = copy.deepcopy(data)
    other["settings"]["workspace_name"] = "Edited on the laptop"
    store.path.write_text(M.dumps(other), encoding="utf-8")
    assert store.changed_on_disk()
    with pytest.raises(ChangeConflictError, match="changed on disk"):
        store.apply_change(edit("c_q1w2e3", store, km=10))
    store.reload()
    assert not store.can_undo() and store.workspace().settings.workspace_name == "Edited on the laptop"
    store.apply_change(edit("c_q1w2e3", store, km=10))


def test_touched_but_same_content_is_not_a_change(store):
    st = os.stat(store.path)
    os.utime(store.path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    assert not store.changed_on_disk()


def test_system_changes_are_saved_not_undoable(store):
    store.apply_change(edit("c_q1w2e3", store, km=9))
    e = entry(store, "c_7f3a9c01")
    e["garmin"]["pushed_hash"] = "12345678"
    res = store.apply_change({"label": "Push links", "patches": [{"path": ["calendar", e["id"]], "after": e}]},
                             origin="system")
    assert res.saved
    assert [c["label"] for c in store.changes()] == ["Edit c_q1w2e3", "Push links"]
    store.undo()                                                            # undoes the user edit, not the push
    assert store.workspace().calendar[2].km == 8
    assert entry(store, "c_7f3a9c01")["garmin"]["pushed_hash"] == "12345678"
    with pytest.raises(NothingToUndoError):
        store.undo()


# ----------------------------------------------------------------------------- frozen days (architecture.md)
def test_frozen_entry_refuses_workout_changes_and_deletion(store):
    with pytest.raises(FrozenEntryError) as e:
        store.apply_change(edit("c_3k9x2m", store, km=12))
    assert e.value.status == 409 and e.value.issues[0]["where"]["id"] == "c_3k9x2m"
    with pytest.raises(FrozenEntryError):
        store.apply_change({"label": "Delete", "patches": [{"path": ["calendar", "c_3k9x2m"], "after": None}]})
    with pytest.raises(FrozenEntryError):
        store.apply_change(edit("c_3k9x2m", store, date="2026-11-02"))
    res = store.apply_change(edit("c_3k9x2m", store, note="Felt great", strength="A", week="W", phase="P"))
    assert res.saved and entry(store, "c_3k9x2m")["note"] == "Felt great"


def test_user_patches_never_change_system_fields(store):
    e = entry(store, "c_7f3a9c01")
    e["garmin"] = None
    e["actual"] = {"activity_id": 1}
    e["frozen"] = True
    e["km"] = 12
    store.apply_change({"label": "x", "patches": [{"path": ["calendar", e["id"]], "after": e}]})
    now = entry(store, "c_7f3a9c01")
    assert now["km"] == 12 and now["garmin"]["workout_id"] == 1000000002 and now["actual"] is None
    assert now["frozen"] is False


def test_unfreeze_edit_undo(store):
    """architecture.md#frozen-past-days: Unfreeze -> edit -> undo -> still unfrozen and original."""
    store.apply_change(dict(edit("c_3k9x2m", store, frozen=False, frozen_snapshot=None), unfreeze=True))
    e = entry(store, "c_3k9x2m")
    assert e["frozen"] is False and "frozen_snapshot" not in e and e["garmin"] is not None
    unfrozen = file_bytes(store)
    store.apply_change(edit("c_3k9x2m", store, km=12))
    store.undo()
    assert file_bytes(store) == unfrozen


def test_undo_never_resets_frozen_or_garmin(store, clock):
    store.apply_change(edit("c_7f3a9c01", store, km=12))
    ws = store.workspace()
    patches = freeze_patches(ws, dt.date(2026, 11, 24), clock())             # midnight passed: 11-23 freezes
    assert [p["path"][1] for p in patches] == ["c_7f3a9c01"]
    store.apply_change({"label": "Freeze pass", "patches": patches}, origin="system")
    with pytest.raises(FrozenEntryError):                                    # undoing an edit of a now frozen day
        store.undo()
    e = entry(store, "c_7f3a9c01")
    assert e["frozen"] and e["frozen_snapshot"]["hash"] == "deadbeef" and e["km"] == 12


def test_freeze_snapshot_from_the_engine_when_never_pushed(store, clock):
    patches = freeze_patches(store.workspace(), dt.date(2026, 12, 6), clock())
    frozen = {p["path"][1]: p["after"] for p in patches}
    assert set(frozen) == {"c_7f3a9c01", "c_q1w2e3", "c_l0c4lb01"}
    snap = frozen["c_l0c4lb01"]["frozen_snapshot"]
    assert snap["name"].startswith("ALEX · ") and snap["km"] == 12 and len(snap["hash"]) == 8 and snap["steps"]
    assert snap["frozen_at"] == "2026-11-20T14:00:00"


# ----------------------------------------------------------------------------- backups (D-W19)
def test_backup_policy(store, clock):
    store.apply_change(edit("c_q1w2e3", store, km=9))
    assert [b.reason for b in store.list_backups()] == ["periodic"]
    clock.advance(minutes=5)
    assert store.apply_change(edit("c_q1w2e3", store, km=10)).backup is None
    clock.advance(minutes=5)
    assert store.apply_change(edit("c_q1w2e3", store, km=11)).backup is not None
    clock.advance(seconds=1)
    res = store.apply_change(edit("c_q1w2e3", store, km=12), backup="apply plan")     # risky: always
    assert res.backup and [b.reason for b in store.list_backups()] == ["apply plan", "periodic", "periodic"]
    # each backup holds the file as it was before that save
    assert json.loads((store.backup_dir / res.backup).read_text(encoding="utf-8"))["calendar"][2]["km"] == 11


def test_fifty_backups_are_kept(store, clock):
    for i in range(55):
        clock.advance(seconds=1)
        store.backup(f"test {i}")
    bs = store.list_backups()
    assert len(bs) == 50 and bs[0].reason == "test 54" and bs[-1].reason == "test 5"
    assert len(list(store.backup_dir.glob("workspace-*.json"))) == 50
    assert len(json.loads((store.backup_dir / "index.json").read_text(encoding="utf-8"))) == 50


def test_same_second_backups_get_distinct_names(store):
    a, b = store.backup("one"), store.backup("two")
    assert a != b and [x.reason for x in store.list_backups()] == ["two", "one"]


def test_restore_backs_up_first_and_clears_undo(store):
    name = store.backup("before edits")
    store.apply_change(edit("c_q1w2e3", store, km=9))
    res = store.restore_backup(name)
    assert res.backup and store.workspace().calendar[2].km == 8 and not store.can_undo()
    with pytest.raises(StoreError):
        store.restore_backup("workspace-nope.json")


# ----------------------------------------------------------------------------- hooks
def test_validator_and_hooks_never_block_saving(tmp_path, data, clock):
    Store(tmp_path, clock=clock).create(data)
    seen = []

    def validator(ws):
        return [M.Issue(severity="warning", where=M.IssueWhere(kind="calendar", id="c_q1w2e3"), message="hm")]

    def bad_hook(st, res):
        raise RuntimeError("no disk")
    s = Store.open(tmp_path, clock=clock, validator=validator, hooks=[lambda st, res: seen.append(res.change_id), bad_hook])
    res = s.apply_change(edit("c_q1w2e3", s, km=9))
    assert res.saved and seen == [res.change_id]
    assert res.issues[0]["message"] == "hm" and "no disk" in res.issues[1]["message"]


# ----------------------------------------------------------------------------- lock file (architecture.md#the-lock)
def lock(folder, clock, name, host, pid, alive=True):
    return WorkspaceLock(folder, session=name, host=host, user="u", pid=pid, clock=clock, pid_alive=lambda p: alive)


def test_lock_acquire_held_stale_take_over_release(store, clock):
    folder = store.folder
    a = lock(folder, clock, "aaaa1111", "PC-A", 111)
    b = lock(folder, clock, "bbbb2222", "PC-B", 222)
    assert a.status().state == "free"
    assert a.acquire().state == "ours" and a.is_ours()
    info = json.loads((folder / "workspace.lock").read_text(encoding="utf-8"))
    assert info["host"] == "PC-A" and info["session"] == "aaaa1111" and info["heartbeat_at"] == "2026-11-20T14:00:00"
    st = b.acquire()                                                     # held: nothing written
    assert st.state == "held" and st.holder.host == "PC-A" and a.is_ours()
    clock.advance(minutes=5)
    assert a.heartbeat() and json.loads((folder / "workspace.lock").read_text(encoding="utf-8"))["heartbeat_at"] == "2026-11-20T14:05:00"
    clock.advance(minutes=11)                                            # no heartbeat for 11 minutes: stale
    st = b.acquire()
    assert st.state == "stale" and not st.silent and a.is_ours()         # stale elsewhere: the user decides
    b.take_over()
    assert b.is_ours() and not a.is_ours() and a.heartbeat() is False    # A notices at its next heartbeat
    assert a.release() is False and (folder / "workspace.lock").exists()
    assert b.release() is True and not (folder / "workspace.lock").exists()


def test_same_host_dead_process_is_taken_silently(store, clock):
    lock(store.folder, clock, "old00000", "PC-A", 111).acquire()
    c = lock(store.folder, clock, "new00000", "PC-A", 333, alive=False)
    st = c.status()
    assert st.state == "stale" and st.silent
    assert c.acquire().state == "ours"


def test_unreadable_lock_is_stale(store, clock):
    (store.folder / "workspace.lock").write_text("{garbled", encoding="utf-8")
    st = lock(store.folder, clock, "x0000000", "PC-A", 1).status()
    assert st.state == "stale" and not st.silent


def test_writes_need_the_lock(tmp_path, data, clock):
    a = lock(tmp_path, clock, "aaaa1111", "PC-A", 111)
    b = lock(tmp_path, clock, "bbbb2222", "PC-B", 222)
    a.acquire()
    Store(tmp_path, clock=clock, lock=a).create(data)
    sa = Store.open(tmp_path, clock=clock, lock=a)
    sb = Store.open(tmp_path, clock=clock, lock=b)                       # read-only elsewhere: reading works
    assert sb.workspace().calendar
    with pytest.raises(LockedError) as e:
        sb.apply_change(edit("c_q1w2e3", sb, km=9))
    assert e.value.status == 423 and e.value.detail["holder"]["host"] == "PC-A"
    sa.apply_change(edit("c_q1w2e3", sa, km=9))
    b.take_over()
    with pytest.raises(LockedError):                                     # undo after the take-over answers 423
        sa.undo()


def test_conflict_copies_are_listed(store):
    for n in ("workspace-LAPTOP-X.json", "workspace (1).json", "notes.json"):
        (store.folder / n).write_text("{}", encoding="utf-8")
    assert store.conflict_copies() == ["workspace (1).json", "workspace-LAPTOP-X.json"]


# ----------------------------------------------------------------------------- data folder selection
def test_the_current_athletes_folder_is_remembered_per_user(tmp_path):
    from alex import athletes                       # QoL-23: config.json keeps athletes, not a remembered folder
    cfg = tmp_path / "config"
    assert athletes.load(cfg).current_athlete() is None
    folder = S.prepare_data_folder(tmp_path / "My data")
    assert (folder / "backups").is_dir() and (folder / "exports").is_dir()
    athletes.add("Alex", folder, cfg_dir=cfg)
    assert athletes.load(cfg).current_athlete().folder == folder
    assert "data_folder" not in json.loads((cfg / "config.json").read_text(encoding="utf-8"))


def test_data_folder_refuses_the_app_folder(tmp_path):
    with pytest.raises(StoreError, match="outside the app folder"):
        S.prepare_data_folder(S.APP_DIR / "data")
    with pytest.raises(StoreError, match="absolute"):
        S.prepare_data_folder("relative/folder")


def test_config_dir_per_platform(tmp_path):
    home = tmp_path
    assert S.config_dir({"APPDATA": str(tmp_path / "Roaming")}, "win32", home) == tmp_path / "Roaming" / "ALEX Planner"
    assert S.config_dir({}, "darwin", home) == home / "Library" / "Application Support" / "ALEX Planner"
    assert S.config_dir({}, "linux", home) == home / ".config" / "alex-planner"
    assert S.config_dir({"ALEX_PLANNER_CONFIG_DIR": str(tmp_path / "x")}, "linux", home) == tmp_path / "x"
    assert not str(S.config_dir()).startswith(str(S.APP_DIR))


# ----------------------------------------------------------------------------- phase 1 fix pack (Oct 28, 2026), item 16: heartbeat vs take-over
def test_a_take_over_that_lands_during_a_heartbeat_wins(tmp_path):
    from alex.store import WorkspaceLock
    a = WorkspaceLock(tmp_path, session="a", host="PC-A", pid=1, pid_alive=lambda p: True)
    b = WorkspaceLock(tmp_path, session="b", host="PC-B", pid=2, pid_alive=lambda p: True)
    assert a.acquire().state == "ours"
    real = a._write

    def write_then_take_over():                    # B's take-over replaces the file right after A's heartbeat write
        info = real()
        b.take_over()
        return info
    a._write = write_then_take_over
    assert a.heartbeat() is False and b.is_ours()


# ----------------------------------------------------------------------------- phase 1 fix pack 2 (Oct 29, 2026): a patch never unfreezes
WPD_PAST = "c_3k9x2m"           # 2026-11-01, frozen, pushed


def test_a_patch_carrying_frozen_false_never_unfreezes_in_the_store(tmp_path):
    clock = lambda: dt.datetime(2026, 11, 20, 14, 0, 0)              # noqa: E731
    store = Store(tmp_path, clock=clock)
    store.create(wpd_data())
    store = Store.open(tmp_path, clock=clock)
    e = next(x for x in store.data()["calendar"] if x["id"] == WPD_PAST)
    assert e["frozen"] is True

    def op(**kw):
        return dict({"label": "x", "patches": [{"path": ["calendar", WPD_PAST], "after": {**e, "frozen": False,
                                                                                       "frozen_snapshot": None, "note": "n"}}]}, **kw)
    store.apply_change(op())
    now = next(x for x in store.data()["calendar"] if x["id"] == WPD_PAST)
    assert now["frozen"] is True and now["frozen_snapshot"] == e["frozen_snapshot"] and now["note"] == "n"
    before = store.path.read_bytes()
    store.apply_change(op(unfreeze=True))                             # only the explicit op unfreezes
    now = next(x for x in store.data()["calendar"] if x["id"] == WPD_PAST)
    assert now["frozen"] is False and "frozen_snapshot" not in now
    store.undo()                                                      # undoing it refreezes (D-W39 amendment)
    now = next(x for x in store.data()["calendar"] if x["id"] == WPD_PAST)
    assert now["frozen"] is True and now["frozen_snapshot"] == e["frozen_snapshot"]
    store.redo()
    assert next(x for x in store.data()["calendar"] if x["id"] == WPD_PAST)["frozen"] is False
    assert before != store.path.read_bytes()


# ----------------------------------------------------------------------------- dates that don't exist
@pytest.mark.parametrize("spoil", [
    lambda d: d["calendar"][0].update(date="2026-02-30"),
    lambda d: d["calendar"][0].update(date="soon"),
    lambda d: d["plan_instances"][0].update(anchor_date="2027-02-29"),
    lambda d: d["plan_instances"][0].update(removed="2026-13-01"),
    lambda d: d.update(calendar_weeks=[{"week_start": "2026-11-31", "label": "x"}]),
    lambda d: d["profile"].update(history=[{"from": "2026-04-31", "run": {"paces": {"lt": "4:30"}}}]),
])
def test_a_date_that_doesnt_exist_is_a_file_that_cant_be_read(store, data, clock, spoil):
    """Written by hand or by another tool: the app opens, says where it is, and offers the last good backup."""
    from alex.appstate import AppState
    store.apply_change(edit("c_q1w2e3", store, km=9))
    good = store.latest_good_backup()
    bad = copy.deepcopy(data)
    spoil(bad)
    store.path.write_text(json.dumps(bad), encoding="utf-8")
    before = file_bytes(store)
    with pytest.raises(CorruptWorkspaceError, match="no such date") as e:
        Store(store.folder).load()
    assert e.value.backup == good and file_bytes(store) == before
    state = AppState(cfg_dir=store.folder.parent / "cfg", clock=clock, session="other")
    state.open_folder(store.folder)
    assert state.load_error is not None and good in state.load_error.message
    state.close()


def test_a_text_that_looks_like_a_date_is_a_text(store, data):
    data["calendar"][0]["note"] = "2026-02-30"
    store.path.write_text(json.dumps(data), encoding="utf-8")
    assert Store(store.folder).load().calendar[0].note == "2026-02-30"
