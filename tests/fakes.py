"""Fake in-memory Garmin account for tests. No login, no network. (QoL-21 G2: ``FakeGoogle``, at the end, is the fake
Google of the calendar sync.)

Moved from dev/test_sync.py (WP0). `install()` puts a stand-in `garminconnect` module in sys.modules so
the library's `Garmin` is FakeGarmin. State lives on the class (like the original), so several
FakeGarmin() instances share one account; call `reset()` for a clean account.

WP19b additions (they change nothing for the other tests):
- listings carry ``createdDate`` / ``updatedDate`` (``META``, set at upload / update; ``set_dates`` changes them) and the
  Garmin-managed markers of the payload (``set_managed`` adds one to a workout);
- ``fail_at(method, n, kind)`` makes the n-th call of a method (counted from now) raise: ``"429"`` (the library's
  GarminConnectTooManyRequestsError when installed) or ``"error"`` (a plain server error);
- ``DETAIL_IDS = True`` makes ``get_workout_by_id`` answer like Garmin (with ``workoutId``, ``ownerId``, dates, step ids),
  so a restore has something to strip; off by default.

QoL-18 B0 additions (planned-vs-done.md): completed activities in ``A`` (``add_activity``) and the read-only activity
calls the probe (``dev/garmin_probe.py``) makes, in minimal shapes with the library's documented field names
(``typed.py`` for a list row; the rest are guesses until the probe's output names Garmin's real fields). Every answer
holds a start position, as Garmin's may, so a test can check that no coordinate is kept or printed. All through
``_tick``, so ``fail_at`` gives a 429. ``ACTIVITY_CALLS`` records ``(method, kwargs)`` of the detail calls.

WP18a additions (sync.md#changes-on-garmin), what the user does on Garmin, never counted as app calls: ``move_item(sid,
date, new_id=False)`` (a drag in Garmin Connect; ``new_id`` re-creates the item under a new id, as Garmin might),
``remove_item``, ``remove_workout`` (its items go with it), ``copy_item`` (the same workout scheduled twice); and
``writes()``: the calls of ``WRITE_CALLS`` (every Garmin-changing call and the workout detail read) since ``CALLS`` was
cleared, which a pull check and apply must leave empty.

WP17 M3a additions (garmin-format.md#strength): a strength workout is stored as Garmin does (``as_garmin_stores``: every
key of a step, its ids, and an exercise Garmin doesn't know as ``""`` without an error, when ``KNOWN_EXERCISES`` is
set); ``UPLOAD_ANSWERS`` = True makes an upload answer with the whole workout, as Garmin does, instead of its id alone;
``add_strength_activity`` is a real-shaped strength activity. Runs are stored as sent, as before.
"""
import copy
import json
import sys
import types
from collections import Counter

_MANAGED = ("trainingPlanId", "atpPlanId", "adaptiveCoachingPlanId", "coachPlanId", "workoutSourceId", "workoutProvider")


#: Units of the 26 channels of a real-shaped details answer (QoL-18 B1).
RICH_UNITS = {"directTimestamp": "gmt", "sumElapsedDuration": "second", "sumMovingDuration": "second",
              "sumDistance": "meter", "directGradeAdjustedSpeed": "mps", "directRunCadence": "stepsPerMinute",
              "directDoubleCadence": "stepsPerMinute", "directFractionalCadence": "stepsPerMinute",
              "directCorrectedElevation": "meter", "directPower": "watt", "directAirTemperature": "celcius",
              "directVerticalSpeed": "mps", "directVerticalOscillation": "centimeter",
              "directGroundContactTime": "ms", "directStrideLength": "centimeter", "directVerticalRatio": "percent",
              "directBodyBattery": "dimensionless", "directPerformanceCondition": "dimensionless",
              "directStamina": "percent", "directPotentialStamina": "percent"}
#: The 26 channels of a run's details answer, in Garmin's order (invented values; the names are the probe's).
RICH_CHANNELS = ("directTimestamp", "sumElapsedDuration", "sumDuration", "sumMovingDuration", "sumDistance",
                 "directHeartRate", "directSpeed", "directGradeAdjustedSpeed", "directRunCadence", "directDoubleCadence",
                 "directFractionalCadence", "directElevation", "directCorrectedElevation", "directPower",
                 "directAirTemperature", "directLatitude", "directLongitude", "directVerticalSpeed",
                 "directVerticalOscillation", "directGroundContactTime", "directStrideLength", "directVerticalRatio",
                 "directBodyBattery", "directPerformanceCondition", "directStamina", "directPotentialStamina")
#: Words of identity the fake puts in real-shaped answers; none may reach the cache (QoL-18, planned-vs-done.md#privacy,
#: garmin-format.md#activities).
RICH_SECRETS = ("Pat Inventée", "pat.inventee", "Ville-Fictive", "Station Fictive Aéroport", "STN-FICT-4471",
                "00000000-aaaa-bbbb-cccc-111122223333", "example.invalid", "9988776655", "8877665544")


def as_garmin_stores(payload, known=None):
    """A strength workout as Garmin answers it (the fixtures of tests/fixtures/garmin/): each step with an id and every
    key, null when unset; a rest without an exercise; the exercise name ``""`` for a pair not in ``known``."""
    out = copy.deepcopy(payload)
    n = [0]

    def step(st, child):
        n[0] += 1
        st.update(stepId=n[0], stepOrder=n[0], childStepId=child, description=st.get("description"))
        if st["type"] == "RepeatGroupDTO":
            st.update(endCondition={"conditionTypeId": 7, "conditionTypeKey": "iterations", "displayOrder": 7,
                                    "displayable": False},
                      endConditionValue=float(st["numberOfIterations"]), smartRepeat=False,
                      skipLastRestStep=st.get("skipLastRestStep") or None)
            for c in st["workoutSteps"]:
                step(c, 1)
            return
        for k in ("targetValueOne", "targetValueTwo", "targetValueUnit", "zoneNumber", "secondaryTargetType",
                  "endConditionZone", "endConditionCompare", "preferredEndConditionUnit", "category", "exerciseName",
                  "weightValue", "weightUnit", "workoutProvider", "providerExerciseSourceId"):
            st.setdefault(k, None)
        if st.get("endConditionValue") is not None:
            st["endConditionValue"] = float(st["endConditionValue"])
        st["strokeType"] = {"strokeTypeId": 0, "strokeTypeKey": None, "displayOrder": 0}
        st["equipmentType"] = {"equipmentTypeId": 0, "equipmentTypeKey": None, "displayOrder": 0}
        if known is not None and st["exerciseName"] and (st["category"], st["exerciseName"]) not in known:
            st["exerciseName"] = ""
    for seg in out.get("workoutSegments") or []:
        for st in seg.get("workoutSteps") or []:
            step(st, None)
    return out


class FakeClient:
    """QoL-23: the library's inner client as far as the app uses it (python-garminconnect 0.3.19): token text in
    (``loads``) and out (``dumps``), and ``_persist_tokens`` that writes only when a file path was given, which the app
    never does (it replaces the method on the object). ``refresh()`` stands for the library's token refresh."""
    SEQ = [0]

    def __init__(self):
        self.di_token = self.di_refresh_token = self.di_client_id = None
        self._tokenstore_path = None
        self.persisted_to_path = 0

    def dumps(self):
        return json.dumps({"di_token": self.di_token, "di_refresh_token": self.di_refresh_token,
                           "di_client_id": self.di_client_id})

    def loads(self, text):
        data = json.loads(text)
        self.di_token, self.di_refresh_token = data.get("di_token"), data.get("di_refresh_token")
        self.di_client_id = data.get("di_client_id")
        if not self.di_token:
            raise _exc("GarminConnectAuthenticationError")("Missing tokens from dict load")

    def new_tokens(self):
        FakeClient.SEQ[0] += 1
        n = FakeClient.SEQ[0]
        self.di_token, self.di_refresh_token, self.di_client_id = f"access-{n}", f"refresh-SECRET-{n}", "fake-client"

    def _persist_tokens(self):           # the library's: a file only when a path was given
        if self._tokenstore_path:
            self.persisted_to_path += 1

    def refresh(self):
        self.new_tokens()
        self._persist_tokens()


def _exc(name):
    return getattr(sys.modules.get("garminconnect"), name, RuntimeError)


class FakeGarmin:
    W, C, nid = {}, {}, [100]          # workouts {id: payload}, calendar {schedule id: item}
    META = {}                          # workout id -> {"createdDate", "updatedDate"} (WP19b)
    NOW = ["2026-10-01T08:00:00.0"]    # the date a new upload gets
    FAILS = {}                         # method -> (n-th call from the arming, kind)
    CALLS = Counter()                  # method -> calls since the last reset / fail_at
    DETAIL_IDS = False
    KNOWN_EXERCISES = None             # M3a: the (category, key) pairs Garmin knows; None: it knows them all
    UPLOAD_ANSWERS = False             # M3a: an upload answers the whole workout
    #: QoL-23: the Garmin account's display name the library loads at login (None: unknown, the account guard skips)
    display_name = None
    full_name = None
    LOGINS = []                        # how each login was made: "text" (token text), "path", "credentials"

    def __init__(self, *a, **k):
        self.client = FakeClient()
        self.password = k.get("password")
        self.return_on_mfa = bool(k.get("return_on_mfa"))

    def login(self, tokenstore=None):
        if tokenstore is None:
            type(self).LOGINS.append("credentials")
            self.client.new_tokens()
            if self.return_on_mfa:
                # Like the library (0.3.x): with return_on_mfa it returns right after the credential login, MFA or
                # not, before loading the profile, so the display name stays unknown until _load_profile_and_settings
                # (fix pack 2 R1).
                self.display_name = self.full_name = None
                return (None, None)
            return None
        if str(tokenstore).lstrip().startswith(("{", "[")):
            type(self).LOGINS.append("text")
            self.client.loads(tokenstore)
            return None
        type(self).LOGINS.append("path")

    def _load_profile_and_settings(self):
        """The library's profile load: the account's display name (the class's) from now on."""
        self.__dict__.pop("display_name", None)
        self.__dict__.pop("full_name", None)

    def resume_login(self, client_state, mfa_code):
        """The library's: finish a login waiting for its code, then load the profile."""
        self.client.new_tokens()
        self._load_profile_and_settings()
        return (None, None)

    @classmethod
    def reset(cls):
        cls.W.clear()
        cls.C.clear()
        cls.META.clear()
        cls.FAILS.clear()
        cls.CALLS.clear()
        cls.nid[0] = 100
        cls.NOW[0] = "2026-10-01T08:00:00.0"
        cls.ESTIMATES = {}
        cls.DETAIL_IDS = False
        cls.KNOWN_EXERCISES = None
        cls.UPLOAD_ANSWERS = False
        cls.display_name = None
        cls.full_name = None
        cls.LOGINS = []
        cls.A.clear()
        cls.aid[0] = 21000000000
        cls.ACTIVITY_CALLS = []

    # ------------------------------------------------------------------ WP19b helpers
    @classmethod
    def fail_at(cls, method, n=1, kind="429"):
        """The n-th call of ``method`` from now raises (``kind`` "429" or "error"); the calls before it work."""
        cls.CALLS[method] = 0
        cls.FAILS[method] = (n, kind)

    @classmethod
    def set_dates(cls, wid, created=None, updated=None):
        meta = cls.META.setdefault(wid, {})
        if created:
            meta["createdDate"] = created
        if updated:
            meta["updatedDate"] = updated

    @classmethod
    def set_managed(cls, wid, key="trainingPlanId", value=7):
        cls.W[wid][key] = value

    # ------------------------------------------------------------------ WP18a helpers (what the user does on Garmin)
    #: The calls that change Garmin, and the workout detail read: a pull check and its apply make none of them.
    WRITE_CALLS = ("upload_workout", "update_workout", "schedule_workout", "unschedule_workout", "delete_workout",
                   "get_workout_by_id")

    @classmethod
    def move_item(cls, sid, date, new_id=False):
        """The user drags a calendar item to ``date`` (ISO) in Garmin Connect or on the watch. ``new_id``: Garmin
        deletes and re-creates it under a new id. Not counted as an app call. Returns the item's id now."""
        item = cls.C.pop(sid)
        if new_id:
            cls.nid[0] += 1
            sid = cls.nid[0]
        cls.C[sid] = dict(item, id=sid, date=date)
        return sid

    @classmethod
    def remove_item(cls, sid):
        """The user removes a run from the Garmin calendar (the workout stays in the library). Not an app call."""
        del cls.C[sid]

    @classmethod
    def remove_workout(cls, wid):
        """The user deletes a workout in Garmin Connect (its calendar items go with it). Not an app call."""
        del cls.W[wid]
        cls.META.pop(wid, None)
        for k in [k for k, v in cls.C.items() if v["workoutId"] == wid]:
            del cls.C[k]

    @classmethod
    def copy_item(cls, sid, date):
        """The user schedules the same workout a second time on ``date``. Not an app call. Returns the new id."""
        cls.nid[0] += 1
        cls.C[cls.nid[0]] = dict(cls.C[sid], id=cls.nid[0], date=date)
        return cls.nid[0]

    @classmethod
    def writes(cls):
        """The calls of ``WRITE_CALLS`` made since the last reset (or ``CALLS.clear()``)."""
        return {k: cls.CALLS[k] for k in cls.WRITE_CALLS if cls.CALLS[k]}

    def _tick(self, method):
        type(self).CALLS[method] += 1
        armed = type(self).FAILS.get(method)
        if armed and type(self).CALLS[method] == armed[0]:
            del type(self).FAILS[method]
            if armed[1] == "429":
                exc = getattr(sys.modules.get("garminconnect"), "GarminConnectTooManyRequestsError", RuntimeError)
                raise exc("429 Client Error: Too Many Requests")
            raise RuntimeError("500 Server Error: fake failure")

    # ------------------------------------------------------------------ the python-garminconnect calls
    def get_workouts(self, start, limit):
        self._tick("get_workouts")
        out = []
        for i, w in list(self.W.items())[start:start + limit]:
            row = {"workoutName": w["workoutName"], "workoutId": i}
            row.update(self.META.get(i, {}))
            row.update({k: w[k] for k in _MANAGED if w.get(k)})
            out.append(row)
        return out

    def get_workout_by_id(self, i):
        self._tick("get_workout_by_id")
        if not self.DETAIL_IDS:
            return self.W[i]
        d = copy.deepcopy(self.W[i])
        d.update({"workoutId": i, "ownerId": 4242, "author": {"userProfilePk": 4242}, "shared": False,
                  "uploadTimestamp": "2026-10-01T08:00:00.0", "consumer": None, "consumerName": None})
        d.update(self.META.get(i, {}))
        n = [1]

        def ids(steps):
            for st in steps or []:
                st["stepId"] = 9000 + n[0]
                n[0] += 1
                ids(st.get("workoutSteps"))
        for seg in d.get("workoutSegments") or []:
            ids(seg.get("workoutSteps"))
        return d

    def _stored(self, p):
        if (p.get("sportType") or {}).get("sportTypeKey") == "strength_training":
            return as_garmin_stores(p, self.KNOWN_EXERCISES)
        return copy.deepcopy(p)

    def upload_workout(self, p):
        self._tick("upload_workout")
        self.nid[0] += 1
        self.W[self.nid[0]] = self._stored(p)
        self.META[self.nid[0]] = {"createdDate": self.NOW[0], "updatedDate": self.NOW[0]}
        if self.UPLOAD_ANSWERS:
            return {**copy.deepcopy(self.W[self.nid[0]]), "workoutId": self.nid[0]}
        return {"workoutId": self.nid[0]}

    def update_workout(self, i, p):
        self._tick("update_workout")
        self.W[i] = self._stored(p)
        self.META.setdefault(i, {})["updatedDate"] = self.NOW[0]

    def delete_workout(self, i):
        self._tick("delete_workout")
        del self.W[i]
        self.META.pop(i, None)
        for k in [k for k, v in self.C.items() if v["workoutId"] == i]:
            del self.C[k]

    def schedule_workout(self, i, d):
        self._tick("schedule_workout")
        self.nid[0] += 1
        self.C[self.nid[0]] = {"id": self.nid[0], "workoutId": i, "date": d, "title": self.W[i]["workoutName"], "itemType": "workout"}

    def unschedule_workout(self, sid):
        self._tick("unschedule_workout")
        del self.C[sid]

    # WP6b: Garmin's estimates (shapes as python-garminconnect 0.3.x returns them); tests set ESTIMATES
    ESTIMATES = {}

    def get_lactate_threshold(self, latest=True):
        return self.ESTIMATES.get("lt", {"speed_and_heart_rate": {}, "power": {}})

    def get_race_predictions(self):
        return self.ESTIMATES.get("predictions", {})

    def get_max_metrics(self, cdate):
        return self.ESTIMATES.get("max_metrics", [])

    def get_training_status(self, cdate):
        return self.ESTIMATES.get("training_status", {})

    def get_power_zones_for_sport(self, sport):
        """The cycling FTP and zone floors (WP17 M7; the key names of a real read, invented floors); ESTIMATES["power_zones"]."""
        self._tick("get_power_zones_for_sport")
        return copy.deepcopy(self.ESTIMATES.get("power_zones", {})) if sport.lower() == "cycling" else {}

    def get_scheduled_workouts(self, y, m):
        # Like Garmin's month view: whole Sunday-to-Saturday weeks plus about a week on each side, so the days
        # around a month boundary come back in both months' answers with the same item ids (seen on a real
        # account: the December view started on Nov 24).
        import datetime as dt
        self._tick("get_scheduled_workouts")
        first = dt.date(y, m, 1)
        last = (dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1))
        lo = (first - dt.timedelta(days=(first.weekday() + 1) % 7 + 7)).isoformat()
        hi = (last + dt.timedelta(days=(5 - last.weekday()) % 7 + 7)).isoformat()
        return {"calendarItems": [v for v in self.C.values() if lo <= v["date"][:10] <= hi]}

    # ------------------------------------------------------------------ QoL-18 B0: completed activities (read only)
    A = {}                             # activity id -> {"row", "summary", "laps", "steps", "weather", "zones", "series"}
    aid = [21000000000]
    ACTIVITY_CALLS = []
    #: The start of every fake activity (in the middle of an ocean); each answer carries it somewhere, as Garmin's may.
    START = (-61.50123, -123.56789)

    @classmethod
    def add_activity(cls, date, km, minutes, type="running", laps=None, series=None, weather=None, **extra):
        """A completed activity on ``date`` (ISO) starting 06:41:12: ``km`` and ``minutes`` give distance (m) and
        duration (s). ``laps`` (lap dicts), ``series`` ({channel key: [values]}, one sample a second by default) and
        ``weather`` replace the defaults; ``extra`` goes into the list row and the summary. Returns the id."""
        cls.aid[0] += 1
        i = cls.aid[0]
        lat, lon = cls.START
        dist, secs = round(km * 1000, 1), int(round(minutes * 60))
        start = f"{date} 06:41:12"
        row = {"activityId": i, "activityName": "Morning Run", "startTimeLocal": start, "startTimeGMT": f"{date} 11:41:12",
               "activityType": {"typeId": 1, "typeKey": type, "parentTypeId": 17}, "distance": dist,
               "duration": float(secs), "movingDuration": float(secs - 7), "elapsedDuration": float(secs + 31),
               "averageSpeed": round(dist / secs, 3), "averageHR": 148.0, "maxHR": 171.0,
               "startLatitude": lat, "startLongitude": lon}
        row.update(extra)
        summary = {"activityId": i, "activityName": row["activityName"],
                   "activityTypeDTO": {"typeId": 1, "typeKey": type},
                   "metadataDTO": {"hasSubsecondData": False, "hasPolyline": True, "deviceMetaDataDTO": {"deviceId": 3344556677}},
                   "summaryDTO": {"startTimeLocal": start, "distance": dist, "duration": float(secs),
                                  "averageHR": 148.0, "maxHR": 171.0, "startLatitude": lat, "startLongitude": lon}}
        summary.update(extra)
        if laps is None:
            n = max(1, int(km))
            laps = [{"lapIndex": k + 1, "startTimeGMT": f"{date}T11:{41 + k % 18:02d}:12.0", "distance": round(dist / n, 1),
                     "duration": round(secs / n, 1), "averageHR": 140.0 + k, "startLatitude": lat, "startLongitude": lon}
                    for k in range(n)]
        if series is None:
            series = {"sumDuration": [float(t) for t in range(secs)],
                      "directHeartRate": [120.0 + t % 50 for t in range(secs)],
                      "directSpeed": [round(dist / secs, 3)] * secs,
                      "directLatitude": [lat] * secs, "directLongitude": [lon] * secs,
                      "directElevation": [31.7] * secs}
        if weather is None:
            weather = {"temp": 39, "apparentTemp": 34, "relativeHumidity": 81, "windSpeed": 9, "windDirection": 250,
                       "weatherTypeDTO": {"weatherTypePk": 3, "desc": "Cloudy"}, "latitude": lat, "longitude": lon,
                       "weatherStationDTO": {"id": "STN-FICT-1", "name": "Zephyrie Airport"}}
        zones = [{"zoneNumber": z, "secsInZone": round(secs * w, 1), "zoneLowBoundary": 100 + 15 * z}
                 for z, w in enumerate((0.09, 0.36, 0.29, 0.19, 0.07), start=1)]
        cls.A[i] = {"row": row, "summary": summary, "laps": laps, "series": series, "weather": weather, "zones": zones}
        return i

    # ------------------------------------------------------------------ QoL-18 B1: real-shaped activities
    @classmethod
    def _rich(cls, date, kind, plan, without=(), workout_id=None, name="Morning Run", start="06:41:12",
              lat0=-61.50123, lon0=-123.56789):
        """A real-shaped completed activity (the field names of the B0 probe, Nov 23, 2026; invented values): a list row,
        ``get_activity`` with ``metadataDTO.associatedWorkoutId``, laps (with ``wktStepIndex`` / ``wktIndex`` /
        ``intensityType`` / ``directWorkoutComplianceScore`` when ``workout_id``), a details answer of the 26 channels
        (minus ``without``) INCLUDING ``directLatitude`` / ``directLongitude``, weather with a position and a station, HR
        zones; an empty step-details answer. ``plan``: [(intensity, metres, seconds)], one lap each, one sample a second."""
        cls.aid[0] += 1
        i = cls.aid[0]

        def pos(v):                                  # five decimals, the last never 0, so a number is as long as it looks
            r = round(v, 5)
            return round(r + 0.00001, 5) if round(r * 100000) % 10 == 0 else r

        secs = sum(p[2] for p in plan)
        dist = float(sum(p[1] for p in plan))
        t0 = f"{date} {start}"
        gmt = f"{date} 11:{start[3:]}"
        laps, cols, t, d = [], {c: [] for c in RICH_CHANNELS}, 0, 0.0
        base_ts = 1700000000000 + 86400000 * (i % 400)
        for k, (inten, metres, dur) in enumerate(plan):
            v = metres / dur
            laps.append({
                "lapIndex": k + 1, "messageIndex": k, "startTimeGMT": f"{date}T11:{41 + t // 60 % 18:02d}:{t % 60:02d}.0",
                "startLatitude": pos(lat0 + 0.00031 * k), "startLongitude": pos(lon0 - 0.00027 * k),
                "endLatitude": pos(lat0 + 0.00031 * (k + 1) + 0.00001),
                "endLongitude": pos(lon0 - 0.00027 * (k + 1) - 0.00001),
                "distance": float(metres), "duration": float(dur), "movingDuration": float(dur - 1),
                "elapsedDuration": float(dur), "elevationGain": 2.5 + k, "elevationLoss": 2.0 + k,
                "minElevation": 30.2, "maxElevation": 33.8, "averageSpeed": round(v, 4),
                "averageMovingSpeed": round(v + 0.01, 4), "maxSpeed": round(v + 0.4, 4), "calories": 40.0 + k,
                "averageHR": 128.0 + 6 * k, "maxHR": 136.0 + 6 * k, "averageRunCadence": 166.0 + k,
                "maxRunCadence": 178.0, "strideLength": 101.5 + k, "groundContactTime": 241.5, "verticalOscillation": 8.1,
                "verticalRatio": 7.9, "intensityType": "ACTIVE", "lengthDTOs": [], "connectIQMeasurement": []})
            if workout_id:
                laps[-1].update({"wktStepIndex": k, "wktIndex": 0, "intensityType": inten.upper(),
                                 "directWorkoutComplianceScore": 80 + 3 * k % 20})
            for s in range(dur):
                step = {
                    "directTimestamp": base_ts + 1000 * t, "sumElapsedDuration": float(t), "sumDuration": float(t),
                    "sumMovingDuration": float(t), "sumDistance": round(d, 2), "directHeartRate": 118.0 + 6 * k + s % 5,
                    "directSpeed": round(v + 0.003 * (s % 7), 3),
                    "directGradeAdjustedSpeed": round(v + 0.02 + 0.002 * (s % 5), 3),
                    "directRunCadence": 164.0 + k + s % 3, "directDoubleCadence": 164.0 + k + s % 3,
                    "directFractionalCadence": 0.5, "directElevation": round(31.4 + 0.013 * t % 2.5, 2),
                    "directCorrectedElevation": round(31.2 + 0.011 * t % 2.4, 2), "directPower": 230.0 + k * 9 + s % 6,
                    "directAirTemperature": 3.5, "directLatitude": pos(lat0 + 0.000007 * t + 0.00001),
                    "directLongitude": pos(lon0 - 0.000009 * t - 0.00001), "directVerticalSpeed": 0.1,
                    "directVerticalOscillation": 8.1, "directGroundContactTime": 241.0 + s % 4,
                    "directStrideLength": 101.0, "directVerticalRatio": 7.9, "directBodyBattery": 71.0 - t // 600,
                    "directPerformanceCondition": 2.0, "directStamina": 98.0 - t // 100, "directPotentialStamina": 97.0}
                for c in RICH_CHANNELS:
                    cols[c].append(step[c])
                t += 1
                d += v
        cols = {c: col for c, col in cols.items() if c not in without}
        tid = 1 if kind == "running" else 2
        row = {"activityId": i, "activityName": name, "startTimeLocal": t0, "startTimeGMT": gmt,
               "activityType": {"typeId": tid, "typeKey": kind, "parentTypeId": 17, "isHidden": False,
                                "trimmable": True, "restricted": False},
               "eventType": {"typeId": 9, "typeKey": "uncategorized", "sortOrder": 10},
               "distance": dist, "duration": float(secs), "movingDuration": float(secs - 9),
               "elapsedDuration": float(secs + 12), "elevationGain": 41.0, "elevationLoss": 39.0, "minElevation": 30.2,
               "maxElevation": 62.8, "averageSpeed": round(dist / secs, 4), "maxSpeed": 5.4,
               "startLatitude": lat0, "startLongitude": lon0, "hasPolyline": True, "hasImages": False,
               "ownerId": 9988776655, "ownerDisplayName": "pat.inventee", "ownerFullName": "Pat Inventée",
               "ownerProfileImageUrlSmall": "https://example.invalid/p/small.png", "calories": 612.0,
               "averageHR": 149.0, "maxHR": 176.0, "averageRunningCadenceInStepsPerMinute": 168.2,
               "maxRunningCadenceInStepsPerMinute": 181.0, "steps": 6900,
               "userRoles": ["SCOPE_GOLF_API_READ", "ROLE_CONNECTUSER"], "privacy": {"typeId": 2, "typeKey": "private"},
               "aerobicTrainingEffect": 3.4, "anaerobicTrainingEffect": 1.1, "activityTrainingLoad": 142.3,
               "deviceId": 3344556677, "locationName": "Ville-Fictive", "lapCount": len(plan),
               "trainingEffectLabel": "TEMPO", "avgPower": 241.0, "maxPower": 402.0, "normPower": 246.0,
               "workoutId": workout_id, "vO2MaxValue": 52.0}
        summary = {
            "activityId": i, "activityUUID": {"uuid": "00000000-aaaa-bbbb-cccc-111122223333"}, "activityName": name,
            "userProfileId": 8877665544, "activityTypeDTO": {"typeId": tid, "typeKey": kind, "parentTypeId": 17},
            "eventTypeDTO": {"typeId": 9, "typeKey": "uncategorized"},
            "metadataDTO": {"isOriginal": True, "lapCount": len(plan), "hasPolyline": True, "hasChartData": True,
                            "hasSplits": True, "hasSubsecondData": False, "associatedWorkoutId": workout_id,
                            "calendarEventInfo": None, "activityImages": [{"url": "https://example.invalid/i/1.jpg"}],
                            "userInfoDto": {"userProfilePk": 8877665544, "displayname": "pat.inventee",
                                            "fullname": "Pat Inventée",
                                            "profileImageUrlLarge": "https://example.invalid/p/large.png"},
                            "deviceMetaDataDTO": {"deviceId": "3344556677", "deviceTypePk": 12345}},
            "locationName": "Ville-Fictive",
            "summaryDTO": {
                "startTimeLocal": t0.replace(" ", "T") + ".0", "startTimeGMT": gmt.replace(" ", "T") + ".0",
                "startLatitude": lat0, "startLongitude": lon0, "endLatitude": pos(lat0 + 0.0123),
                "endLongitude": pos(lon0 - 0.0101), "distance": dist, "duration": float(secs),
                "movingDuration": float(secs - 9), "elapsedDuration": float(secs + 12), "elevationGain": 41.0,
                "elevationLoss": 39.0, "minElevation": 30.2, "maxElevation": 62.8, "averageSpeed": round(dist / secs, 4),
                "averageMovingSpeed": round(dist / (secs - 9), 4), "maxSpeed": 5.4, "calories": 612.0, "bmrCalories": 71.0,
                "averageHR": 149.0, "maxHR": 176.0, "minHR": 98.0, "averageRunCadence": 168.2, "maxRunCadence": 181.0,
                "strideLength": 102.4, "trainingEffect": 3.4, "anaerobicTrainingEffect": 1.1,
                "activityTrainingLoad": 142.3, "aerobicTrainingEffectMessage": "IMPROVING_TEMPO_4",
                "directWorkoutComplianceScore": 87 if workout_id else None, "directWorkoutFeel": 75 if workout_id else 50,
                "directWorkoutRpe": 60, "directPerformanceCondition": 2, "beginPotentialStamina": 99,
                "endPotentialStamina": 61, "minAvailableStamina": 44, "avgGradeAdjustedSpeed": 3.52,
                "recoveryHeartRate": 31, "moderateIntensityMinutes": 20, "vigorousIntensityMinutes": 8, "steps": 6900},
            "splitSummaries": [{"splitType": "INTERVAL_ACTIVE", "noOfSplits": 3, "distance": 3000.0, "duration": 720.0,
                                "averageSpeed": 4.17, "averageHR": 168.0, "maxHR": 176.0, "totalAscent": 4.0,
                                "startLatitude": lat0, "mapThumbnailUrl": "https://example.invalid/m/1.png"}]}
        weather = {"issueDate": f"{date}T11:00:00.0", "temp": 39, "apparentTemp": 34, "dewPoint": 31,
                   "relativeHumidity": 81, "windDirection": 250, "windDirectionCompassPoint": "wsw", "windSpeed": 9,
                   "windGust": 16, "latitude": -61.47112, "longitude": -123.74201,
                   "weatherStationDTO": {"id": "STN-FICT-4471", "name": "Station Fictive Aéroport",
                                         "timezone": "America/Toronto"},
                   "weatherTypeDTO": {"weatherTypePk": 3, "desc": "Cloudy", "image": "https://example.invalid/w/3.png"}}
        zones = [{"zoneNumber": z, "secsInZone": round(secs * w, 1), "zoneLowBoundary": 100 + 15 * z}
                 for z, w in enumerate((0.09, 0.36, 0.29, 0.19, 0.07), start=1)]
        cls.A[i] = {"row": row, "summary": summary, "laps": laps, "series": cols, "weather": weather, "zones": zones,
                    "real_shape": True}
        return i

    #: A structured run: warm-up, three intervals each followed by a recovery, cool-down (8 laps, 25 min).
    STRUCTURED_PLAN = [("warmup", 1500, 480), ("interval", 600, 140), ("recovery", 250, 90), ("interval", 600, 140),
                       ("recovery", 250, 90), ("interval", 600, 140), ("recovery", 250, 90), ("cooldown", 1000, 330)]

    @classmethod
    def add_structured_run(cls, date, workout_id=1000000777, **kw):
        """A run done from a pushed Garmin workout: ``workoutId`` on the list row, ``metadataDTO.associatedWorkoutId`` on
        the activity, laps with ``wktStepIndex``; 26 channels."""
        return cls._rich(date, "running", cls.STRUCTURED_PLAN, workout_id=workout_id, **kw)

    @classmethod
    def add_free_run(cls, date, **kw):
        """An unstructured run (two laps, no workout link, 24 channels: no power, no air temperature)."""
        kw.setdefault("without", ("directPower", "directAirTemperature"))
        kw.setdefault("name", "Easy Run")
        kw.setdefault("start", "17:05:30")
        return cls._rich(date, "running", [("active", 2100, 600), ("active", 2000, 600)], **kw)

    @classmethod
    def add_other_activity(cls, date, **kw):
        """A ride: not a run, no run channels."""
        kw.setdefault("without", ("directRunCadence", "directDoubleCadence", "directFractionalCadence",
                                  "directGradeAdjustedSpeed", "directVerticalOscillation", "directGroundContactTime",
                                  "directStrideLength", "directVerticalRatio"))
        kw.setdefault("name", "Lunch Ride")
        kw.setdefault("start", "12:10:00")
        return cls._rich(date, "cycling", [("active", 9000, 1500)], **kw)

    @classmethod
    def add_ride(cls, date, km=35.0, minutes=75, type="road_biking", power=187.0, **kw):
        """A done ride with an average power in its full details (``averagePower``; None = no power meter). The key names
        are those the app already reads; the values are invented."""
        kw.setdefault("without", ("directRunCadence", "directDoubleCadence", "directFractionalCadence",
                                  "directGradeAdjustedSpeed", "directVerticalOscillation", "directGroundContactTime",
                                  "directStrideLength", "directVerticalRatio"))
        kw.setdefault("name", "Morning Ride")
        i = cls._rich(date, type, [("active", km * 1000, minutes * 60)], **kw)
        a = cls.A[i]
        if power is None:
            for k in ("avgPower", "maxPower", "normPower"):
                a["row"].pop(k)
        else:
            a["row"]["avgPower"] = a["summary"]["summaryDTO"]["averagePower"] = power
        return i

    #: Channels a strength activity has none of.
    RUN_ONLY = ("sumDistance", "directSpeed", "directGradeAdjustedSpeed", "directRunCadence", "directDoubleCadence",
                "directFractionalCadence", "directElevation", "directCorrectedElevation", "directLatitude",
                "directLongitude", "directVerticalSpeed", "directVerticalOscillation", "directGroundContactTime",
                "directStrideLength", "directVerticalRatio", "directPower")

    @classmethod
    def add_strength_activity(cls, date, minutes=24, sets=14, total_sets=28, reps=132, **kw):
        """A strength activity (the field names of a read list row, Dec 21, 2026; invented values): filed under fitness
        equipment, no distance and no position, the sets and reps on the list row, and no workout id even when it was done
        from a pushed workout. ``total_sets`` counts the rests as well."""
        kw.setdefault("name", "Strength")
        kw.setdefault("start", "17:30:00")
        i = cls._rich(date, "strength_training", [("active", 1, minutes * 60)], without=cls.RUN_ONLY, **kw)
        a = cls.A[i]
        a["row"].update({
            "activityType": {"typeId": 13, "typeKey": "strength_training", "parentTypeId": 29, "isHidden": False,
                             "trimmable": False, "restricted": False},
            "distance": 0.0, "averageSpeed": 0.0, "maxSpeed": None, "elevationGain": None, "elevationLoss": None,
            "startLatitude": None, "startLongitude": None, "hasPolyline": False, "averageHR": 104.0, "maxHR": 139.0,
            "totalSets": total_sets, "activeSets": sets, "totalReps": reps,
            "summarizedExerciseSets": [{"category": "SQUAT", "subCategory": "SQUAT", "reps": reps, "volume": 0.0,
                                        "duration": 1000.0 * 60 * minutes, "sets": sets}]})
        a["row"].pop("workoutId")
        a["summary"]["activityTypeDTO"] = {"typeId": 13, "typeKey": "strength_training", "parentTypeId": 29}
        a["summary"]["summaryDTO"].update({"distance": 0.0, "averageHR": 104.0, "maxHR": 139.0,
                                           "totalSets": total_sets, "activeSets": sets, "totalExerciseReps": reps})
        return i

    def _act(self, method, activity_id, **kw):
        self._tick(method)
        type(self).ACTIVITY_CALLS.append((method, kw))
        return self.A[int(activity_id)]

    def get_activities(self, start=0, limit=20, activitytype=None, activitysubtype=None):
        self._tick("get_activities")
        rows = sorted((a["row"] for a in self.A.values()), key=lambda r: r["startTimeLocal"], reverse=True)
        return copy.deepcopy(rows[start:start + limit])

    def get_activities_by_date(self, startdate, enddate=None, activitytype=None, sortorder=None):
        self._tick("get_activities_by_date")
        rows = [a["row"] for a in self.A.values()
                if startdate <= a["row"]["startTimeLocal"][:10] <= (enddate or "9999-12-31")]
        return copy.deepcopy(sorted(rows, key=lambda r: r["startTimeLocal"], reverse=(sortorder != "asc")))

    def get_activity(self, activity_id):
        return copy.deepcopy(self._act("get_activity", activity_id)["summary"])

    def get_activity_laps(self, activity_id):
        return {"activityId": int(activity_id), "lapDTOs": copy.deepcopy(self._act("get_activity_laps", activity_id)["laps"])}

    def get_activity_step_details(self, activity_id):
        a = self._act("get_activity_step_details", activity_id)
        if a.get("real_shape"):                     # the probe's finding: empty, even for a structured run
            return {"activityId": int(activity_id), "message": "No step details", "stepDetails": []}
        return {"activityId": int(activity_id),
                "stepDetails": [{"stepIndex": k, "distance": lap["distance"], "duration": lap["duration"]}
                                for k, lap in enumerate(a["laps"])]}

    def get_activity_splits(self, activity_id):
        return {"activityId": int(activity_id), "lapDTOs": copy.deepcopy(self._act("get_activity_splits", activity_id)["laps"])}

    def get_activity_typed_splits(self, activity_id):
        a = self._act("get_activity_typed_splits", activity_id)
        return {"activityId": int(activity_id), "splits": [{"type": "RWD_RUN", "distance": a["row"]["distance"]}]}

    def get_activity_split_summaries(self, activity_id):
        a = self._act("get_activity_split_summaries", activity_id)
        return {"activityId": int(activity_id), "splitSummaries": [{"splitType": "RWD_RUN", "noOfSplits": 1,
                                                                    "distance": a["row"]["distance"]}]}

    def get_activity_exercise_sets(self, activity_id):
        """The sets of a strength activity (WP17 M7: the key names of a real read, no value of it): what a test puts under
        ``sets``, else none."""
        return {"activityId": int(activity_id),
                "exerciseSets": copy.deepcopy(self._act("get_activity_exercise_sets", activity_id).get("sets"))}

    def get_activity_weather(self, activity_id):
        return copy.deepcopy(self._act("get_activity_weather", activity_id)["weather"])

    def get_activity_hr_in_timezones(self, activity_id):
        return copy.deepcopy(self._act("get_activity_hr_in_timezones", activity_id)["zones"])

    def get_activity_details(self, activity_id, maxchart=2000, maxpoly=4000):
        """Descriptors + positional metrics, as ``activity_details.py`` reads them; at most ``maxchart`` samples (evenly
        spaced); a polyline only when ``maxpoly`` > 0 (the probe and the app ask for none)."""
        a = self._act("get_activity_details", activity_id, maxchart=maxchart, maxpoly=maxpoly)
        keys = list(a["series"])
        n = len(a["series"][keys[0]]) if keys else 0
        idx = list(range(n)) if n <= maxchart else [round(k * (n - 1) / (maxchart - 1)) for k in range(maxchart)]
        units = {"sumDuration": "second", "directHeartRate": "bpm", "directSpeed": "mps", "directLatitude": "dd",
                 "directLongitude": "dd", "directElevation": "meter", **RICH_UNITS}
        out = {"activityId": int(activity_id), "measurementCount": len(keys), "metricsCount": len(idx),
               "metricDescriptors": [{"metricsIndex": k, "key": key, "unit": {"id": 40 + k, "key": units.get(key, "unit"),
                                                                              "factor": 1.0}}
                                     for k, key in enumerate(keys)],
               "activityDetailMetrics": [{"metrics": [a["series"][key][t] for key in keys]} for t in idx],
               "geoPolylineDTO": None}
        if maxpoly > 0:
            lat, lon = self.START
            out["geoPolylineDTO"] = {"polyline": [{"lat": lat, "lon": lon}], "startPoint": {"lat": lat, "lon": lon}}
        return out


def install():
    """Register the fake as the `garminconnect` module (idempotent). Returns FakeGarmin."""
    mod = types.ModuleType("garminconnect")
    mod.Garmin = FakeGarmin
    for n in ("GarminConnectAuthenticationError", "GarminConnectTooManyRequestsError"):
        setattr(mod, n, type(n, (Exception,), {}))
    sys.modules["garminconnect"] = mod
    return FakeGarmin


# ============================================================================= Google (QoL-21 G2)
class FakeResponse:
    """What ``alex/google_cal.py`` reads of a ``requests.Response``: ``status_code``, ``json()``, ``text``,
    ``headers``."""

    def __init__(self, status_code, data=None, headers=None):
        self.status_code = status_code
        self._data = data
        self.headers = dict(headers or {})

    def json(self):
        if self._data is None:
            raise ValueError("no JSON body")
        return copy.deepcopy(self._data)

    @property
    def text(self):
        return "" if self._data is None else json.dumps(self._data)


def _gerr(code, reason, message=""):
    """A Calendar API error body."""
    return {"error": {"code": code, "message": message or reason,
                      "errors": [{"reason": reason, "message": message or reason}]}}


def _b64url_json(o):
    import base64
    return base64.urlsafe_b64encode(json.dumps(o).encode()).rstrip(b"=").decode()


class FakeGoogle:
    """An in-memory Google (OAuth endpoints and Calendar API v3, as far as the app uses them), given to
    ``google_cal.Client(session=…)`` / ``handle_callback(session=…)`` or installed with ``google_cal.set_transport``
    (``install_google()``). No network, ever. State lives on the instance.

    - **OAuth:** ``client_file()`` is the Desktop client JSON to "download"; ``authorize(auth_url, account=, scopes=,
      deny=)`` plays the user at Google's consent screen and returns the callback's query (``code``, ``state``);
      ``/token`` checks the client, the redirect URI and the PKCE S256 verifier (a code is used once), and refreshes
      (``invalid_grant`` once a refresh token is revoked or ``expire_refresh()`` was called); ``/revoke``.
      ``expire_access()`` makes every access token answer 401; ``drop_scope()`` makes them answer 403
      ``insufficientPermissions``.
    - **Calendar:** ``calendars`` insert / get / patch / delete (a calendar is its account's only: another account's
      token gets 404); ``events`` list (``timeMin`` on the event's end, ``timeMax`` on its start,
      ``privateExtendedProperty`` ``key=value``, ``showDeleted``, paged by ``page_size``), get (a cancelled one too), insert
      (409 on an existing id, cancelled ones too), update (``If-Match`` → 412; brings a cancelled event back with
      ``status: confirmed``), delete (→ ``cancelled``; 410 when already cancelled, 404 when unknown).
      Events are kept and answered **as Google writes them** (``_as_google``): times in the calendar's zone
      (``time_zone``, America/Toronto unless the app sends one) with ``timeZone``, ``transparency`` left out when
      ``opaque``, trailing line ends trimmed, Google's own extra fields added.
    - **Faults:** ``fail_at(method, n=1, kind)``: the n-th call of ``method`` counted from now (``"token"``,
      ``"revoke"``, ``"calendars.get"``, ``"events.list"``…) answers ``"429"``, ``"403rate"`` (userRateLimitExceeded),
      ``"401"``, ``"500"`` or raises ``"offline"`` (``requests.ConnectionError``).
    - **What people do in Google** (never counted as app calls): ``user_edit(event_id, **fields)``,
      ``user_delete(event_id)``, ``user_add(**body)``.
    - ``CALLS``: a Counter of the app's calls by method; ``LOG``: ``(method, path)`` in order.
    """

    CLIENT_ID = "123-fake.apps.googleusercontent.com"
    CLIENT_SECRET = "GOCSPX-fake-client-SECRET"
    SCOPE = "https://www.googleapis.com/auth/calendar.app.created"

    def __init__(self, account="runner@example.com"):
        self.account = account
        self.calendars = {}            # id -> {"id", "summary", "description", "timeZone", "etag", "owner", "events"}
        self.codes = {}                # code -> what the consent screen granted
        self.refresh_tokens = {}       # token -> {account, scope, revoked}
        self.access_tokens = {}        # token -> {account, scope}
        self.revoked = []
        self.CALLS = Counter()
        self.LOG = []
        self.page_size = 2500
        self.time_zone = "America/Toronto"   # a new calendar's zone when the app sends none (the account's default)
        self._fails = []               # [method, call number, kind]
        self._n = 0

    # ------------------------------------------------------------------ the user's side
    def client_file(self, client_id=None, client_secret=None):
        return {"installed": {"client_id": client_id or self.CLIENT_ID, "project_id": "fake-project",
                              "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                              "token_uri": "https://oauth2.googleapis.com/token",
                              "client_secret": client_secret or self.CLIENT_SECRET,
                              "redirect_uris": ["http://localhost"]}}

    def authorize(self, auth_url, account=None, scopes=None, deny=False):
        """The user at the consent screen: returns the callback query Google would send to the redirect URI."""
        import urllib.parse
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(auth_url).query))
        if deny:
            return {"error": "access_denied", "state": q.get("state", "")}
        granted = q.get("scope", "").split() if scopes is None else list(scopes)
        self._n += 1
        code = f"4/fake-code-{self._n}"
        self.codes[code] = {"challenge": q.get("code_challenge"), "method": q.get("code_challenge_method"),
                            "redirect_uri": q.get("redirect_uri"), "client_id": q.get("client_id"),
                            "scope": " ".join(granted), "account": account or self.account,
                            "offline": q.get("access_type") == "offline"}
        return {"code": code, "state": q.get("state", ""), "scope": " ".join(granted)}

    def expire_refresh(self):
        for v in self.refresh_tokens.values():
            v["revoked"] = True

    def expire_access(self):
        self.access_tokens.clear()

    def drop_scope(self):
        for v in self.access_tokens.values():
            v["scope"] = "openid email"

    def fail_at(self, method, n=1, kind="429"):
        self._fails.append([method, self.CALLS[method] + n, kind])

    def _cal_for(self, calendar_id):
        if calendar_id is None:
            assert len(self.calendars) == 1, "say which calendar"
            calendar_id = next(iter(self.calendars))
        return self.calendars[calendar_id]

    def user_edit(self, event_id, calendar_id=None, **fields):
        cal = self._cal_for(calendar_id)
        ev = cal["events"][event_id]
        ev.update(copy.deepcopy(fields))
        self._as_google(ev, cal)
        self._touch(ev)
        return copy.deepcopy(ev)

    def user_delete(self, event_id, calendar_id=None):
        ev = self._cal_for(calendar_id)["events"][event_id]
        ev["status"] = "cancelled"
        self._touch(ev)

    def user_add(self, calendar_id=None, **body):
        cal = self._cal_for(calendar_id)
        self._n += 1
        ev = copy.deepcopy(body)
        ev.setdefault("id", f"user{self._n:05d}")
        ev.setdefault("status", "confirmed")
        self._as_google(ev, cal)
        self._touch(ev)
        cal["events"][ev["id"]] = ev
        return copy.deepcopy(ev)

    def events(self, calendar_id=None, deleted=False):
        cal = self._cal_for(calendar_id)
        return {k: copy.deepcopy(v) for k, v in cal["events"].items() if deleted or v.get("status") != "cancelled"}

    def _touch(self, obj):
        self._n += 1
        obj["etag"] = f'"{self._n}"'
        obj["updated"] = f"2026-10-22T09:30:{self._n % 60:02d}.000Z"

    # ------------------------------------------------------------------ the transport
    def request(self, method, url, params=None, data=None, json=None, headers=None, timeout=None, **kw):
        import urllib.parse
        parts = urllib.parse.urlsplit(url)
        path = urllib.parse.unquote(parts.path)
        name = self._name(method, parts.netloc, path)
        self.CALLS[name] += 1
        self.LOG.append((method, path))
        for f in list(self._fails):
            if f[0] == name and f[1] == self.CALLS[name]:
                self._fails.remove(f)
                return self._fault(f[2])
        if name == "token":
            return self._token(dict(data or {}))
        if name == "revoke":
            return self._revoke(dict(data or {}))
        token = (headers or {}).get("Authorization", "")
        token = token[len("Bearer "):] if token.startswith("Bearer ") else ""
        who = self.access_tokens.get(token)
        if who is None:
            return FakeResponse(401, _gerr(401, "authError", "Invalid Credentials"))
        if self.SCOPE not in who["scope"].split():
            return FakeResponse(403, _gerr(403, "insufficientPermissions"))
        return self._calendar(name, path, dict(params or {}), json, dict(headers or {}), who["account"])

    @staticmethod
    def _name(method, host, path):
        if host == "oauth2.googleapis.com":
            return {"/token": "token", "/revoke": "revoke"}.get(path, "oauth?")
        assert host == "www.googleapis.com" and path.startswith("/calendar/v3/"), (host, path)
        seg = path[len("/calendar/v3/"):].split("/")
        if seg == ["calendars"]:
            return "calendars.insert"
        if len(seg) == 2:
            return {"GET": "calendars.get", "PATCH": "calendars.patch", "DELETE": "calendars.delete"}[method]
        if len(seg) == 3:
            return {"GET": "events.list", "POST": "events.insert"}[method]
        return {"GET": "events.get", "PUT": "events.update", "DELETE": "events.delete",
                "PATCH": "events.patch"}[method]

    @staticmethod
    def _fault(kind):
        if kind == "offline":
            import requests
            raise requests.ConnectionError("fake: no network")
        if kind == "429":
            return FakeResponse(429, _gerr(429, "rateLimitExceeded"))
        if kind == "403rate":
            return FakeResponse(403, _gerr(403, "userRateLimitExceeded"))
        if kind == "401":
            return FakeResponse(401, _gerr(401, "authError", "Invalid Credentials"))
        return FakeResponse(500, _gerr(500, "backendError"))

    def _new_access(self, account, scope):
        self._n += 1
        tok = f"ya29.fake-access-{self._n}"
        self.access_tokens[tok] = {"account": account, "scope": scope}
        return tok

    def _token(self, d):
        import base64
        import hashlib
        if d.get("client_id") != self.CLIENT_ID or d.get("client_secret") != self.CLIENT_SECRET:
            return FakeResponse(401, {"error": "invalid_client"})
        if d.get("grant_type") == "authorization_code":
            c = self.codes.pop(d.get("code"), None)
            if c is None or c["client_id"] != d["client_id"]:
                return FakeResponse(400, {"error": "invalid_grant"})
            if c["redirect_uri"] != d.get("redirect_uri"):
                return FakeResponse(400, {"error": "redirect_uri_mismatch"})
            v = d.get("code_verifier") or ""
            want = base64.urlsafe_b64encode(hashlib.sha256(v.encode("ascii")).digest()).rstrip(b"=").decode()
            if c["method"] != "S256" or not (43 <= len(v) <= 128) or want != c["challenge"]:
                return FakeResponse(400, {"error": "invalid_grant", "error_description": "PKCE"})
            out = {"access_token": self._new_access(c["account"], c["scope"]), "expires_in": 3599,
                   "token_type": "Bearer", "scope": c["scope"]}
            if c["offline"]:
                self._n += 1
                rt = f"1//fake-refresh-{self._n}-SECRET"
                self.refresh_tokens[rt] = {"account": c["account"], "scope": c["scope"], "revoked": False}
                out["refresh_token"] = rt
            if "openid" in c["scope"].split():
                out["id_token"] = ".".join((_b64url_json({"alg": "RS256"}),
                                            _b64url_json({"email": c["account"], "aud": self.CLIENT_ID}), "fake-sig"))
            return FakeResponse(200, out)
        if d.get("grant_type") == "refresh_token":
            r = self.refresh_tokens.get(d.get("refresh_token"))
            if r is None or r["revoked"]:
                return FakeResponse(400, {"error": "invalid_grant",
                                          "error_description": "Token has been expired or revoked."})
            return FakeResponse(200, {"access_token": self._new_access(r["account"], r["scope"]),
                                      "expires_in": 3599, "token_type": "Bearer", "scope": r["scope"]})
        return FakeResponse(400, {"error": "unsupported_grant_type"})

    def _revoke(self, d):
        t = d.get("token")
        r = self.refresh_tokens.get(t)
        if r is None or r["revoked"]:
            return FakeResponse(400, {"error": "invalid_token"})
        r["revoked"] = True
        self.revoked.append(t)
        return FakeResponse(200, {})

    @staticmethod
    def _when(value):
        import datetime as dt
        value = value or {}
        if value.get("dateTime"):
            return dt.datetime.fromisoformat(value["dateTime"].replace("Z", "+00:00")).astimezone(dt.timezone.utc)
        if value.get("date"):
            return dt.datetime.fromisoformat(value["date"]).replace(tzinfo=dt.timezone.utc)
        return dt.datetime.min.replace(tzinfo=dt.timezone.utc)

    def _zone(self, cal):
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(cal.get("timeZone") or "UTC")
        except Exception:                                    # no tz database: times stay as sent
            return None

    def _as_google(self, ev, cal):
        """An event as Google keeps and answers it (review m5), not as the app sent it: timed ``start`` / ``end`` in
        the calendar's zone with its ``timeZone``, ``transparency`` left out when it is ``opaque``, the description's
        trailing line ends trimmed, and the fields Google adds (``kind``, ``htmlLink``, ``iCalUID``, ``creator``,
        ``organizer``, ``created``, ``sequence``, ``eventType``)."""
        import datetime as dt
        zone = self._zone(cal)
        for k in ("start", "end"):
            v = ev.get(k)
            if isinstance(v, dict) and v.get("dateTime") and zone is not None:
                t = dt.datetime.fromisoformat(v["dateTime"].replace("Z", "+00:00"))
                if t.tzinfo is None:
                    t = t.replace(tzinfo=zone)
                ev[k] = {"dateTime": t.astimezone(zone).isoformat(timespec="seconds"), "timeZone": cal["timeZone"]}
        if ev.get("transparency") == "opaque":
            del ev["transparency"]
        if isinstance(ev.get("description"), str):
            ev["description"] = ev["description"].rstrip("\n")
        ev.setdefault("kind", "calendar#event")
        ev.setdefault("htmlLink", f"https://www.google.com/calendar/event?eid={ev['id']}")
        ev.setdefault("iCalUID", f"{ev['id']}@google.com")
        ev.setdefault("creator", {"email": cal["owner"]})
        ev.setdefault("organizer", {"email": cal["id"], "displayName": cal.get("summary", ""), "self": True})
        ev.setdefault("created", "2026-10-22T09:30:00.000Z")
        ev.setdefault("sequence", 0)
        ev.setdefault("eventType", "default")
        return ev

    def _calendar(self, name, path, params, body, headers, account):
        seg = path[len("/calendar/v3/"):].split("/")
        body = body or {}
        if name == "calendars.insert":
            self._n += 1
            cid = f"fake{self._n:04d}@group.calendar.google.com"
            cal = {"id": cid, "summary": body.get("summary", ""), "description": body.get("description", ""),
                   "timeZone": body.get("timeZone") or self.time_zone, "owner": account, "events": {}}
            self._touch(cal)
            self.calendars[cid] = cal
            return FakeResponse(200, self._cal_view(cal))
        cal = self.calendars.get(seg[1])
        if cal is None or cal["owner"] != account:
            return FakeResponse(404, _gerr(404, "notFound", "Not Found"))
        if name == "calendars.get":
            return FakeResponse(200, self._cal_view(cal))
        if name == "calendars.patch":
            for k in ("summary", "description", "timeZone"):
                if k in body:
                    cal[k] = body[k]
            self._touch(cal)
            return FakeResponse(200, self._cal_view(cal))
        if name == "calendars.delete":
            del self.calendars[cal["id"]]
            return FakeResponse(204)
        evs = cal["events"]
        if name == "events.list":
            show_deleted = str(params.get("showDeleted", "false")).lower() == "true"
            rows = [e for e in evs.values() if show_deleted or e.get("status") != "cancelled"]
            if params.get("timeMin"):
                t = self._when({"dateTime": params["timeMin"]})
                rows = [e for e in rows if self._when(e.get("end")) > t]
            if params.get("timeMax"):
                t = self._when({"dateTime": params["timeMax"]})
                rows = [e for e in rows if self._when(e.get("start")) < t]
            if params.get("privateExtendedProperty"):
                k, _, v = str(params["privateExtendedProperty"]).partition("=")
                rows = [e for e in rows
                        if ((e.get("extendedProperties") or {}).get("private") or {}).get(k) == v]
            rows.sort(key=lambda e: (self._when(e.get("start")), e["id"]))
            size = min(int(params.get("maxResults", 250)), self.page_size)
            start = int(params.get("pageToken", 0) or 0)
            out = {"kind": "calendar#events", "items": copy.deepcopy(rows[start:start + size])}
            if start + size < len(rows):
                out["nextPageToken"] = str(start + size)
            return FakeResponse(200, out)
        if name == "events.insert":
            ev = copy.deepcopy(body)
            if not ev.get("id"):
                self._n += 1
                ev["id"] = f"gen{self._n:05d}"
            if ev["id"] in evs:                                   # also a cancelled one
                return FakeResponse(409, _gerr(409, "duplicate", "The requested identifier already exists."))
            ev.setdefault("status", "confirmed")
            self._as_google(ev, cal)
            self._touch(ev)
            evs[ev["id"]] = ev
            return FakeResponse(200, copy.deepcopy(ev))
        eid = seg[3]
        ev = evs.get(eid)
        if ev is None:
            return FakeResponse(404, _gerr(404, "notFound", "Not Found"))
        if name == "events.get":
            return FakeResponse(200, copy.deepcopy(ev))
        if name == "events.update":
            if headers.get("If-Match") and headers["If-Match"] != ev["etag"]:
                return FakeResponse(412, _gerr(412, "conditionNotMet", "Precondition Failed"))
            new = copy.deepcopy(body)
            new["id"] = eid
            new.setdefault("status", "confirmed")
            self._as_google(new, cal)
            self._touch(new)
            evs[eid] = new
            return FakeResponse(200, copy.deepcopy(new))
        if name == "events.delete":
            if ev.get("status") == "cancelled":
                return FakeResponse(410, _gerr(410, "deleted", "Resource has been deleted"))
            ev["status"] = "cancelled"
            self._touch(ev)
            return FakeResponse(204)
        return FakeResponse(400, _gerr(400, "badRequest"))

    @staticmethod
    def _cal_view(cal):
        return {"kind": "calendar#calendar", "id": cal["id"], "etag": cal["etag"], "summary": cal["summary"],
                "description": cal["description"], "timeZone": cal["timeZone"]}


def install_google(account="runner@example.com"):
    """A new FakeGoogle as the transport of every ``alex.google_cal`` call. ``google_cal.set_transport(None)`` and
    ``google_cal.reset()`` undo it (the ``fake_google`` fixture of the Google tests does both)."""
    from alex import google_cal
    fake = FakeGoogle(account)
    google_cal.reset()
    google_cal.set_transport(fake)
    return fake
