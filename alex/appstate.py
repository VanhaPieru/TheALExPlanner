"""The running app's state (WP4): which data folder is open, its store and lock, the freeze pass, the heartbeat.

One ``AppState`` per server process (``alex.api.create_app`` keeps it in ``app.state.alex``; tests make their own with a
temporary config and data folder, and a fake clock). It owns what the HTTP layer must not decide:

- **Opening an athlete** (QoL-23, ``docs/architecture.md#athletes-and-logins``: app start, the athlete switch, first
run): an athlete
  is a name for one data folder plus that person's Garmin login on this PC (``alex.athletes``, kept in the per-user
  ``config.json``). Its folder is prepared (outside the app folder, ``backups/`` and ``exports/`` created); the
  previous folder's lock is released (``_detach``); the lock (``docs/architecture.md#the-lock``) is acquired when nobody
  else holds it, else the workspace opens read-only (every write answers 423) until the user takes over; the store is
  loaded, or kept unloaded when ``workspace.json`` is missing or corrupted (the backups list and restore still work
  then). ``garmin_tokens`` is the one resolver of the Garmin login (architecture.md#athletes-and-logins): the open
  athlete's, or none (Garmin off) for a folder that is no athlete's (``app.py --data-folder``). ``switch`` is the
  sequence of architecture.md#athletes-and-logins (D-W243).
- **The lock heartbeat**, every 60 s from a daemon thread (``start_heartbeat``; tests call ``heartbeat_once``): once
  another PC took the lock over, this instance's undo history is cleared and its writes are refused (423).
- **The freeze pass** (QoL-1, ``docs/architecture.md#frozen-past-days``): at open and at the first request after local
midnight,
  every unfrozen entry dated before today gets its snapshot and ``frozen`` through ``apply_change(origin="system")``;
  in the same change, the pace changes whose date has come are folded into the profile (QoL-16, D-W283).
- **The ``.ics`` auto-export** (D-W05): a post-change hook writes ``<data folder>/exports/plan.ics`` after every saved
  change while ``settings.ics_auto_export`` is on.
"""
from __future__ import annotations

import datetime as dt
import random
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Union

from alex import ai_push
from alex import athletes as A
from alex import exports
from alex import messages
from alex.messages import msg as _m
from alex.batch import Previews
from alex.freeze import fold_patches, pass_patches
from alex.store import (EXPORTS_DIR, HEARTBEAT_EVERY, WORKSPACE_FILE, ChangeConflictError, CorruptWorkspaceError,
                        LockStatus, Store, StoreError, WorkspaceLock, WorkspaceMissingError, atomic_write,
                        config_problem, prepare_data_folder)


class AppState:
    def __init__(self, *, cfg_dir: Optional[Union[str, Path]] = None, clock: Optional[Callable[[], dt.datetime]] = None,
                 rng: Optional[random.Random] = None, host: Optional[str] = None, session: Optional[str] = None):
        self.cfg_dir = Path(cfg_dir) if cfg_dir is not None else None
        self.clock = clock or dt.datetime.now
        self.rng: random.Random = rng or random.SystemRandom()
        self.host, self.session = host, session
        self.folder: Optional[Path] = None
        self.athlete: Optional[A.Athlete] = None     # the open athlete (None: no folder, or a folder no athlete has)
        self.missing: Optional[A.Athlete] = None     # app start: the current athlete whose folder isn't there
        self.store: Optional[Store] = None
        self.lock: Optional[WorkspaceLock] = None
        self.load_error: Optional[StoreError] = None
        self.export_error: Optional[str] = None      # the last .ics auto-export failure (D-W74)
        self._frozen_day: Optional[dt.date] = None
        self._had_lock = False
        self._beat: Optional[threading.Thread] = None
        self._stop = threading.Event()
        #: One write request at a time: a handler reads the workspace, decides (a free id, a free day) and writes, and
        #: the requests run in a thread pool. (A plain Lock: FastAPI may release it from another worker thread.)
        self.write_lock = threading.Lock()
        #: Fix pack 2 m2: the open folder's lock object and whether we hold it change together, never while the 60 s
        #: heartbeat refreshes it (a beat on the old folder's lock after a switch released it left an orphan lock there;
        #: a failed beat on it marked the new folder's lock as not ours, so it was never released).
        self._lock_guard = threading.Lock()
        #: QoL-22 (D-W273): the batch previews that can still be applied (memory only; another athlete clears them)
        self.batch_previews = Previews()
        #: WP17: how Garmin's exercise list is fetched (``alex.garmin_exercises.Fetch``; None = over HTTPS). Tests give a
        #: made-up list.
        self.exercise_fetch: Optional[Any] = None
        #: How the update check asks GitHub (``alex.updates.Fetch``; None = over HTTPS). Tests give a made-up answer.
        self.update_fetch: Optional[Any] = None
        #: QoL-22 (D-W280): the ``act_N`` ids of the recent activity list answers (``ai_activities.ActivityIds``, made on
        #: first use; memory only; an athlete switch forgets them) and the times of the recent ``get_activity`` answers
        #: (at most 10 a minute)
        self.ai_activity_ids: Optional[Any] = None
        self.ai_activity_calls: List[float] = []
        #: D-W380: Claude's push to Garmin: its job, its last check, its last push (memory only, cleared at a switch)
        self.ai_push = ai_push.AiPush()

    # ------------------------------------------------------------------ the data folder
    def today(self) -> dt.date:
        return self.clock().date()

    def athletes(self) -> A.AthleteList:
        return A.load(self.cfg_dir)

    def open_current(self) -> bool:
        """App start: open the current athlete (``config.json``). False when there is none yet (first run: the setup
        page makes the first one) or its folder isn't there (D-W41: missing = not chosen, nothing is created;
        ``missing`` names it for the setup page)."""
        lst = self.athletes()
        a = lst.current_athlete() or (lst.athletes[0] if lst.athletes else None)
        if a is None:
            return False
        if not a.folder.is_dir():
            self.missing = a
            return False
        self.open_athlete(a)
        return True

    def open_athlete(self, a: A.Athlete) -> Path:
        """Open this athlete's data folder (``StoreError`` when it can't be used: the open one stays open)."""
        folder = self.open_folder(a.data_folder)
        self.athlete = a
        self.missing = None
        return folder

    def open_folder(self, folder: Union[str, Path], *, remember: bool = False) -> Path:
        """Prepare ``folder`` (a folder inside the app folder is refused), take its lock when free and load its
        workspace (``StoreError`` when the folder can't be used; the folder open before stays open then). The athlete
        whose folder it is opens with it; a folder that is no athlete's opens with Garmin off (``app.py --data-folder``,
        D-W245). Nothing is remembered (``remember`` is ignored: the athlete list is the only memory, D-W241)."""
        folder = prepare_data_folder(folder)
        # The new folder is locked and loaded before it replaces the open one, so a read that arrives during a switch
        # sees one folder or the other, never none (QoL-23); then the old folder's lock is released.
        lock = WorkspaceLock(folder, session=self.session, host=self.host, clock=self.clock)
        had_lock = lock.acquire().state == "ours"
        try:
            # No store validator: the API doesn't return the issues of a save (that would add ~0.1 s to every edit);
            # GET /api/validate checks the whole workspace on demand (the UI's issues badge, QoL-5).
            store = Store(folder, lock=lock, hooks=[self._ics_hook], clock=self.clock)
            load_error = None
            if store.exists():
                try:
                    store.load()
                except CorruptWorkspaceError as e:
                    load_error = e
        except BaseException:
            # Fix pack 2 m1: the folder can't be opened (e.g. its workspace.json can't be read at all): the open one
            # stays open, and the lock just taken goes, rather than blocking that folder for 10 minutes.
            if had_lock:
                try:
                    lock.release()
                except OSError:
                    pass
            raise
        with self._lock_guard:
            old_lock, old_had, old_folder = self.lock, self._had_lock, self.folder
            self.athlete = A.by_folder(folder, self.cfg_dir)
            self.folder, self.lock, self.store, self.load_error, self._had_lock = (folder, lock, store, load_error,
                                                                                   had_lock)
            self._frozen_day = None
            self.ai_push.clear()
            self.batch_previews.clear()                   # a preview is for the athlete it was made for
            if self.ai_activity_ids is not None:          # so are the activity ids an AI was given (the counter goes
                self.ai_activity_ids.forget()             # on: an old id never names the new athlete's activity, R11)
            if old_lock is not None and old_had and not (old_folder is not None and A.same_folder(old_folder, folder)):
                try:
                    old_lock.release()
                except OSError:
                    pass
        self.tick()
        return folder

    def _detach(self) -> None:
        with self._lock_guard:
            if self.lock is not None and self._had_lock:
                try:
                    self.lock.release()
                except OSError:
                    pass
            self.folder = self.store = self.lock = None
            self.athlete = None
            self.load_error = None
            self._had_lock = False

    # ------------------------------------------------------------------ athletes (QoL-23)
    def garmin_tokens(self):
        """The Garmin login to use (architecture.md#athletes-and-logins): ``ALEX_GARMIN_TOKENSTORE`` (development), else
        the open athlete's ``<config>/garmin/<id>/``, else None (Garmin off: no athlete open)."""
        return A.tokens_for(self.athlete, self.cfg_dir)

    def switch(self, athlete_id: str, if_match: Optional[str]) -> Optional[str]:
        """architecture.md#athletes-and-logins (D-W243), called under ``write_lock``. Refusals happen before anything
        changes: unknown id 404; a missing folder 422 ``folder_missing``; a stale or missing ``If-Match`` 409 (a
        read-only window may switch, Q3); a Garmin operation running 409 ``busy`` (``garmin_sync._busy`` is held to the
        end, so no Garmin call starts mid-switch). Then the new folder is opened (the old lock released), and only once
        it opened is every in-memory Garmin thing forgotten (a failed open changes nothing, fix pack 2 m1). Returns a
        warning when ``config.json`` couldn't record the new current athlete (the switch stands for this run)."""
        from alex import activities_read, garmin_library, garmin_sync, google_cal, google_sync
        lst = self.athletes()
        a = A.require(lst, athlete_id)
        if self.athlete is not None and self.athlete.id == a.id and self.store is not None:
            return None
        if not a.folder.is_dir():
            raise A.AthleteError(_m("appstate.folder_missing", "{name}'s folder isn't there: {path}", name=a.name,
                                    path=a.data_folder), 422,
                                 detail={"athlete": "folder_missing", "path": a.data_folder})
        store = self.store
        if store is not None and store.loaded and (if_match is None or not store.etag_matches(if_match)):
            raise ChangeConflictError(_m("appstate.switch_needs_etag", "a workspace is open: switching athletes needs "
                                         "its etag in If-Match"),
                                      detail={"etag": store.etag})
        if not garmin_sync._busy.acquire(blocking=False):
            raise garmin_sync.error("busy", _m("appstate.garmin_busy_switch", "A Garmin operation is running: wait for it "
                                               "to finish, then switch."))
        try:
            self.open_athlete(a)                      # first: a folder that can't be opened leaves everything as it was
            garmin_sync.reset()                       # (fix pack 2 m1); _busy is held, so no Garmin call sees the gap
            garmin_library.reset()
            activities_read.reset()
            google_cal.reset()                        # QoL-21 (sync.md#login): waiting logins and access tokens
            google_sync.reset()                       # and the Google previews of the athlete left
        finally:
            garmin_sync._busy.release()
        try:
            A.set_current(a.id, self.cfg_dir)
        except (OSError, StoreError) as e:
            return _m("appstate.switch_not_remembered", "the switch to {name} couldn't be remembered for the next start "
                      "({why})", name=a.name, why=messages.text_of(e))
        return None

    def athlete_row(self, a: A.Athlete, lst: Optional[A.AthleteList] = None) -> Dict[str, Any]:
        """``GET /api/athletes``' row: reads the folder's lock file (never takes it) and the login file's header."""
        from alex import garmin_login as GL, garmin_sync
        current = self.athlete is not None and self.athlete.id == a.id
        folder = a.folder
        exists = folder.is_dir()
        lock: Dict[str, Any] = {"state": "none", "host": None, "since": None}
        if current and self.lock is not None:
            st = self.lock.status()
        elif exists:
            st = WorkspaceLock(folder, session=f"probe-{self.session or ''}", host=self.host, clock=self.clock).status()
        else:
            st = None
        if st is not None:
            lock = {"state": st.state, "host": (st.holder.host or None) if st.holder else None,
                    "since": (st.holder.opened_at or None) if st.holder else None}
        tokens = A.tokens_for(a, self.cfg_dir, lst)
        return {"id": a.id, "name": a.name, "color": a.color, "data_folder": a.data_folder, "exists": exists,
                "has_workspace": exists and (folder / WORKSPACE_FILE).is_file(), "current": current, "lock": lock,
                "garmin": {"login": garmin_sync.login_state(tokens),
                           "password": bool(tokens is not None and tokens.encrypted
                                            and GL.file_mode(tokens) == "password"),
                           "account": GL.read_account(tokens)}}

    def close(self) -> None:
        """Clean shutdown: stop the heartbeat, remove our lock."""
        self.stop_heartbeat()
        self._detach()

    def require_folder(self) -> Store:
        if self.store is None:
            raise WorkspaceMissingError(_m("appstate.no_data_folder", "no data folder chosen yet"),
                                        detail={"setup": "data_folder"})
        return self.store

    def require_store(self) -> Store:
        """The loaded workspace's store, or the error that says what is missing (404 setup, 500 corrupted)."""
        store = self.require_folder()
        if not store.loaded:
            if self.load_error is not None:
                raise self.load_error
            raise WorkspaceMissingError(_m("appstate.no_workspace", "the data folder has no workspace yet"),
                                        detail={"setup": "workspace"})
        return store

    def created(self) -> None:
        """Called after the workspace was replaced outside ``apply_change``: the first ``workspace.json`` (an import or
        an empty start), a restore or a reload. Runs the freeze pass and the ``.ics`` auto-export (D-W74)."""
        self._frozen_day = None
        self.load_error = None
        self.tick()
        self.auto_export()

    # ------------------------------------------------------------------ lock
    def lock_status(self) -> LockStatus:
        if self.lock is None:
            raise WorkspaceMissingError(_m("appstate.no_data_folder", "no data folder chosen yet"),
                                        detail={"setup": "data_folder"})
        return self.store.lock_status()

    @property
    def read_only(self) -> bool:
        store = self.store
        return store is not None and store.lock is not None and store.lock_status().state != "ours"

    def take_over(self) -> LockStatus:
        """Read the file again (the other PC's last save wins), then write our lock. Works on a corrupted workspace
        too, so a backup can be restored."""
        store = self.require_folder()
        if store.exists():
            try:
                store.reload()
                self.load_error = None
            except CorruptWorkspaceError as e:
                self.load_error = e
        with self._lock_guard:
            self.lock.take_over()
            self._had_lock = True
        self._frozen_day = None
        self.tick()
        return self.lock.status()

    def heartbeat_once(self) -> bool:
        """Refresh our lock. False once another instance holds it: this instance turns read-only and forgets its undo
        history (*Take over*, architecture.md#the-lock). Under ``_lock_guard``, so a switch never lands inside a beat
        (m2)."""
        with self._lock_guard:
            lock, store = self.lock, self.store
            if lock is None:
                return False
            if store is not None:
                store.lock_status()                 # a lock file that disappeared is written again
            ok = lock.heartbeat()
            if not ok and self._had_lock:
                self._had_lock = False
                if store is not None:
                    store.clear_history()
            return ok

    def start_heartbeat(self, every: Optional[float] = None) -> None:
        if self._beat is not None:
            return
        interval = every if every is not None else HEARTBEAT_EVERY.total_seconds()
        self._stop.clear()

        def loop() -> None:
            while not self._stop.wait(interval):
                try:
                    self.heartbeat_once()
                except Exception:               # a failed beat is tried again next time
                    pass
        self._beat = threading.Thread(target=loop, name="alex-heartbeat", daemon=True)
        self._beat.start()

    def stop_heartbeat(self) -> None:
        self._stop.set()
        self._beat = None

    # ------------------------------------------------------------------ the freeze pass (QoL-1)
    def tick(self) -> None:
        """At open and on the first call after local midnight: freeze the days before today. Skipped while the
        workspace is read-only or not loaded; failures are retried on the next call."""
        store = self.store
        if store is None or not store.loaded:
            return
        today = self.today()
        if self._frozen_day == today or self.read_only:
            return
        try:
            with store.hold():             # an edit saved at this moment comes before the reading or after the writing
                ws = store.workspace()
                patches = pass_patches(ws, today, self.clock())   # each day with the profile of its date (QoL-16)
                folded = fold_patches(ws, today)                   # then the pace changes whose date came (D-W283)
                if patches or folded:
                    label = "Freeze past days" if patches else "Pace change takes effect"
                    store.apply_change({"label": label, "patches": patches + folded}, origin="system")
            self._frozen_day = today
        except StoreError:
            pass

    # ------------------------------------------------------------------ the .ics auto-export (D-W05)
    def _ics_hook(self, store: Store, _result: Any) -> None:
        self.auto_export(store)

    def auto_export(self, store: Optional[Store] = None) -> Optional[str]:
        """Write ``exports/plan.ics`` while ``settings.ics_auto_export`` is on: after every saved change (store hook),
        and after a restore, a reload or a new workspace (D-W74). A failure never undoes anything: it is kept in
        ``export_error`` (shown as a warning issue by ``GET /api/validate`` and as the ``X-Alex-Warning`` header of
        the write) until an export succeeds. Returns the error text, or None."""
        store = store or self.store
        if store is None or not store.loaded or self.read_only:        # read-only: the other PC writes it
            return None
        try:
            ws = store.workspace()
            if ws.settings.ics_auto_export:
                text = exports.ics_text(ws, exports.ics_stamp(dt.datetime.now(dt.timezone.utc)))
                atomic_write(store.folder / EXPORTS_DIR / "plan.ics", text.encode("utf-8"))
            self.export_error = None
        except Exception as e:              # an unbuildable day, a locked file: reported, never raised
            self.export_error = _m("appstate.ics_export_failed", "the .ics auto-export failed: {why}",
                                   why=messages.text_of(e))
        return self.export_error

    # ------------------------------------------------------------------ for the setup page
    def setup_status(self) -> Dict[str, Any]:
        store = self.store
        lst = self.athletes()
        a, miss = self.athlete, self.missing

        def brief(x: A.Athlete) -> Dict[str, Any]:
            return {"id": x.id, "name": x.name, "color": x.color}
        return {"data_folder": str(self.folder) if self.folder else (miss.data_folder if miss else None),
                "needs_data_folder": store is None,
                "has_workspace": bool(store is not None and store.loaded),
                "needs_workspace": bool(store is not None and not store.loaded and self.load_error is None),
                "read_only": self.read_only,
                **messages.field("config_error", config_problem(self.cfg_dir)),
                **messages.field("load_error", self.load_error.message if self.load_error is not None else None),
                "athlete": brief(a) if a is not None else None,
                "athletes_count": len(lst.athletes),
                "missing_athlete": dict(brief(miss), data_folder=miss.data_folder) if miss is not None and a is None
                else None,
                "athletes": [{"id": x.id, "name": x.name, "color": x.color, "data_folder": x.data_folder,
                              "exists": x.folder.is_dir(), "current": a is not None and a.id == x.id}
                             for x in lst.athletes]}
