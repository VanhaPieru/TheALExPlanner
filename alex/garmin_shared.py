"""Another athlete of this PC whose Garmin login is the same account (local files only: never a Garmin call, never a change
in the other athlete's folder).

Both plans send workouts whose names start the same way, so a push would take the other plan's for its own old ones.
What the other plan is linked to is left alone, and the preview names the athlete. When that can't be told (their plan
can't be read, or it is a copy of this one and holds the same links), nothing is held back and the preview says so."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set

from alex import garmin_login as GL
from alex import messages
from alex import model as M
from alex.messages import msg as _m

WORKSPACE = "workspace.json"                          # store.WORKSPACE_FILE


@dataclass(frozen=True)
class Other:
    name: str
    known: bool                                           # its workouts are told apart from this plan's
    workouts: Set[int] = field(default_factory=set)       # the ids its sessions are linked to

    def public(self) -> Dict[str, Any]:
        text = (_m("garmin_shared.left_alone", "{name}, another athlete on this PC, uses this Garmin account too. The "
                   "workouts {name}'s plan is linked to are left alone. Check the list below before you go on.",
                   name=self.name) if self.known else
                _m("garmin_shared.not_known", "{name}, another athlete on this PC, uses this Garmin account too, and the app "
                   "can't tell {name}'s workouts from yours: this may change or delete them. Check the list below before you "
                   "go on.", name=self.name))
        return {"name": self.name, "known": self.known, "message": text, **messages.payload(text)}


def _dict(x: Any) -> Dict[str, Any]:
    return x if isinstance(x, dict) else {}


def others(tokens: Optional[GL.Tokens], account: Optional[str], prefix: str, own: Iterable[int]) -> List[Other]:
    """The other athletes who send, or may send, workouts named like this plan's (``prefix``) to the Garmin ``account``.
    ``own``: the workouts this plan is linked to."""
    if tokens is None or not tokens.encrypted or not account:
        return []
    from alex import athletes
    cfg = tokens.folder.parent.parent                     # <config>/garmin/<id>
    lst, mine, out = athletes.load(cfg), set(own), []
    for a in lst.athletes:
        if a.id == tokens.athlete_id:
            continue
        login = GL.read_account(GL.Tokens(athletes.token_folder(cfg, a.id), a.id, a.name))
        try:
            ws = json.loads((a.folder / WORKSPACE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            ws = None
        if not isinstance(ws, dict):
            if login == account:
                out.append(Other(a.name, False))
            continue
        sync = _dict(ws.get("garmin_sync"))
        if account not in (login, sync.get("account")):
            continue
        theirs = _dict(ws.get("settings")).get("garmin_prefix", M.Settings().garmin_prefix) or ""
        if not (theirs.startswith(prefix) or prefix.startswith(theirs)):
            continue                                      # names that start differently never meet
        cal = ws.get("calendar")
        ids = {_dict(_dict(e).get("garmin")).get("workout_id") for e in (cal if isinstance(cal, list) else [])}
        ids = {i for i in ids if isinstance(i, int) and i}
        if ids & mine:
            out.append(Other(a.name, False))
        elif ids or sync.get("last_push"):
            out.append(Other(a.name, True, ids))
    return out
