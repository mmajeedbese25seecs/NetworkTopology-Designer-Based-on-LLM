"""Automatic survey engine.

Once started, a survey runs by itself:
  * every few seconds it checks reachability and records a track point, so the
    path the surveyor walks is drawn green (online) or red (offline);
  * every `interval_s` seconds, or whenever the surveyor has moved more than
    `min_move_m` metres, it takes a full sample of every factor;
  * when connectivity is lost it keeps mapping the dead stretch with cheap
    offline samples, and when connectivity returns it measures immediately.

Point names, foot-traffic level and the measurement schedule are decided here,
in the backend. The user only starts and stops the survey.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Any, Optional

from agent.measure import haversine_m
from backend import db
from backend.config import get_config
from backend.ws import broadcast_threadsafe


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class LiveSource:
    """Real Wi-Fi of this laptop; position pushed by the browser (GPS)."""
    kind = "live"

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.pos: Optional[tuple[float, float]] = None
        self.pos_at = 0.0
        self.accuracy: Optional[float] = None

    def set_position(self, lat: float, lon: float, accuracy: float | None = None):
        self.pos = (lat, lon)
        self.pos_at = time.time()
        self.accuracy = accuracy

    def position(self):
        return self.pos

    def advance(self):
        return None

    def quick_online(self) -> bool:
        from agent.measure import quick_online
        return quick_online()

    def full_sample(self, point, progress=None):
        from agent.measure import measure_sample
        return measure_sample(
            point, progress=progress,
            download_bytes=int(self.cfg.get("download_bytes", 5_000_000)),
            upload_bytes=int(self.cfg.get("upload_bytes", 1_000_000)),
        )

    def offline_sample(self, point):
        from agent.measure import offline_sample
        return offline_sample(point)


class SimSource:
    """Simulated walk: the server moves the surveyor itself."""
    kind = "sim"

    def __init__(self, cfg: dict, lat: float, lon: float):
        from agent.simulator import SimWorld
        self.world = SimWorld(lat, lon, speed_mps=float(cfg.get("sim_step_m", 6.0)))
        self.pos = self.world.latlon()

    def set_position(self, *_a, **_k):
        pass  # the simulator owns the position

    def position(self):
        return self.pos

    def advance(self):
        self.pos = self.world.step()
        return self.pos

    def quick_online(self) -> bool:
        return self.world.online()

    def full_sample(self, point, progress=None):
        if progress:
            progress(100, "Sample complete")
        return self.world.sample(point)

    def offline_sample(self, point):
        return self.world.sample(point)


class AutoSurvey:
    def __init__(self, survey_id: int, source, interval_s: float, min_move_m: float,
                 tick_s: float, offline_record_m: float, max_minutes: float | None = None):
        self.survey_id = survey_id
        self.source = source
        self.interval_s = interval_s
        self.min_move_m = min_move_m
        self.tick_s = tick_s
        self.offline_record_m = offline_record_m
        self.max_minutes = max_minutes
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.lock = threading.Lock()
        self.state: dict[str, Any] = {
            "survey_id": survey_id,
            "mode": source.kind,
            "running": False,
            "phase": "starting",
            "message": "Starting",
            "online": None,
            "samples": 0,
            "offline_samples": 0,
            "offline_stretches": 0,
            "offline_seconds": 0,
            "distance_m": 0.0,
            "next_sample_in": None,
            "interval_s": interval_s,
            "last": None,
            "position": None,
            "started_at": _now(),
        }
        self._point_n = len(db.list_points(survey_id))

    # ---- public
    def start(self):
        self.state["running"] = True
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"survey-{self.survey_id}")
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread and self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=3)
        self.state["running"] = False
        self.state["phase"] = "stopped"
        self.state["message"] = "Survey stopped"
        self._emit_status()

    def snapshot(self) -> dict:
        with self.lock:
            return dict(self.state)

    # ---- internals
    def _set(self, **kw):
        with self.lock:
            self.state.update(kw)

    def _emit(self, payload: dict):
        broadcast_threadsafe(self.survey_id, {"survey_id": self.survey_id, **payload})

    def _emit_status(self):
        self._emit({"type": "status", "status": self.snapshot()})

    def _next_point(self) -> str:
        self._point_n += 1
        return f"P-{self._point_n:03d}"

    def _save(self, reading: dict, pos) -> dict:
        reading["lat"], reading["lon"] = pos
        rid = db.insert_reading(self.survey_id, reading)
        db.upsert_point(self.survey_id, reading["point"], pos[0], pos[1], reading.get("traffic") or "")
        out = {**reading, "id": rid}
        self._emit({"type": "reading", "id": rid, "reading": out})
        return out

    def _event(self, kind: str, message: str, pos):
        t = _now()
        lat, lon = (pos if pos else (None, None))
        db.add_event(self.survey_id, t, kind, message, lat, lon)
        self._emit({"type": "event", "event": {"time": t, "kind": kind, "message": message,
                                               "lat": lat, "lon": lon}})

    def _run(self):
        src = self.source
        last_full_t = 0.0
        last_full_pos = None
        last_track_pos = None
        last_offline_pos = None
        prev_online: Optional[bool] = None
        offline_since: Optional[float] = None
        started = time.time()
        waiting_logged = False

        while not self._stop.is_set():
            loop_t = time.time()
            if self.max_minutes and loop_t - started > self.max_minutes * 60:
                self._event("info", "Time limit reached, survey stopped", src.position())
                break
            world = getattr(src, "world", None)
            if world is not None and world.laps >= 1:
                self._event("info", "Simulated loop complete: survey finished", src.position())
                break
            pos = src.advance() or src.position()
            if pos is None:
                self._set(phase="waiting", message="Waiting for your location (allow location access, or tap the map once)")
                if not waiting_logged:
                    self._emit_status()
                    waiting_logged = True
                self._stop.wait(1.0)
                continue

            online = src.quick_online()
            if last_track_pos is not None:
                step = haversine_m(last_track_pos, pos)
                if step < 500:  # ignore GPS jumps
                    self.state["distance_m"] = round(self.state["distance_m"] + step, 1)
            if last_track_pos is None or haversine_m(last_track_pos, pos) >= 1.5 or prev_online != online:
                db.add_track(self.survey_id, _now(), pos[0], pos[1], online)
                self._emit({"type": "track", "lat": pos[0], "lon": pos[1], "online": online})
                last_track_pos = pos
            self._set(position={"lat": pos[0], "lon": pos[1]}, online=online)

            just_reconnected = False
            if prev_online is not None and online != prev_online:
                if not online:
                    offline_since = loop_t
                    self.state["offline_stretches"] += 1
                    self._event("offline", "Connectivity lost: mapping this stretch as a dead zone", pos)
                else:
                    secs = int(loop_t - (offline_since or loop_t))
                    self.state["offline_seconds"] += secs
                    offline_since = None
                    just_reconnected = True
                    self._event("online", f"Connectivity restored after {secs} s: measuring again", pos)
            elif prev_online is None and not online:
                offline_since = loop_t
                self.state["offline_stretches"] += 1
                self._event("offline", "Started with no connectivity: mapping a dead zone", pos)
            prev_online = online

            if online:
                moved = haversine_m(last_full_pos, pos) if last_full_pos else None
                due = (
                    last_full_pos is None
                    or just_reconnected
                    or loop_t - last_full_t >= self.interval_s
                    or (moved is not None and moved >= self.min_move_m)
                )
                if due:
                    point = self._next_point()
                    self._set(phase="measuring", message=f"Measuring {point}")
                    self._emit_status()

                    def progress(pct, msg, point=point):
                        self._set(message=f"{point}: {msg}", progress=pct)
                        self._emit({"type": "progress", "point": point, "pct": pct, "message": msg})

                    try:
                        reading = src.full_sample(point, progress=progress)
                    except Exception as e:  # keep the survey alive
                        self._event("error", f"Sample failed: {e}", pos)
                        reading = None
                    if reading:
                        saved = self._save(reading, pos)
                        if saved.get("online"):
                            self.state["samples"] += 1
                        else:
                            self.state["offline_samples"] += 1
                        self._set(last=saved)
                    last_full_t = time.time()
                    last_full_pos = pos
                    last_offline_pos = None
                phase, msg = "walking", "Walking: next sample is automatic"
            else:
                if last_offline_pos is None or haversine_m(last_offline_pos, pos) >= self.offline_record_m:
                    point = self._next_point()
                    try:
                        saved = self._save(src.offline_sample(point), pos)
                        self.state["offline_samples"] += 1
                        self._set(last=saved)
                    except Exception as e:
                        self._event("error", f"Offline sample failed: {e}", pos)
                    last_offline_pos = pos
                phase, msg = "offline", "No internet: tracing the dead zone until it comes back"

            remaining = max(0, int(self.interval_s - (time.time() - last_full_t))) if online else None
            off_now = int(time.time() - offline_since) if offline_since else 0
            self._set(phase=phase, message=msg, next_sample_in=remaining,
                      offline_now_s=off_now)
            self._emit_status()
            elapsed = time.time() - loop_t
            self._stop.wait(max(0.05, self.tick_s - elapsed))

        self.state["running"] = False
        self.state["phase"] = "stopped"
        db.set_survey_status(self.survey_id, "complete")
        self._emit_status()


_engines: dict[int, AutoSurvey] = {}
_reg_lock = threading.Lock()


def survey_cfg() -> dict:
    return {
        "interval_s": 30, "min_move_m": 10, "tick_s": 2.0, "offline_record_m": 8,
        "sim_interval_s": 4, "sim_tick_s": 0.6, "sim_step_m": 6.0,
        "download_bytes": 5_000_000, "upload_bytes": 1_000_000, "max_minutes": 180,
        **(get_config().get("survey") or {}),
    }


def _sim_anchor(survey_id: int):
    """Where this survey's simulated campus sits, so a resumed walk retraces the same loop."""
    for e in db.list_events(survey_id, include_hidden=True):
        if e["kind"] == "anchor" and e["lat"] is not None:
            return e["lat"], e["lon"]
    track = db.list_track(survey_id)
    if track:  # older surveys: undo the route's start offset from the first track point
        import math
        from agent.simulator import ROUTE
        x, y = ROUTE[0]
        lat = track[0]["lat"] - y / 111_320.0
        lon = track[0]["lon"] - x / (111_320.0 * math.cos(math.radians(lat)))
        return lat, lon
    return None


def start(survey_id: int, mode: str = "live", lat: float | None = None, lon: float | None = None,
          interval_s: float | None = None) -> AutoSurvey:
    cfg = survey_cfg()
    with _reg_lock:
        old = _engines.get(survey_id)
        if old and old.state.get("running"):
            return old
        if mode == "sim":
            app = get_config().get("app") or {}
            anchor = _sim_anchor(survey_id)
            if anchor:
                lat, lon = anchor
            else:
                lat = lat if lat is not None else app.get("default_lat", 33.6428)
                lon = lon if lon is not None else app.get("default_lon", 72.9935)
                db.add_event(survey_id, _now(), "anchor", "Simulated campus anchor", lat, lon)
            src = SimSource(cfg, lat, lon)
            eng = AutoSurvey(survey_id, src,
                             interval_s=float(interval_s or cfg["sim_interval_s"]),
                             min_move_m=float(cfg["min_move_m"]) * 2,
                             tick_s=float(cfg["sim_tick_s"]),
                             offline_record_m=float(cfg["offline_record_m"]) * 2,
                             max_minutes=float(cfg.get("sim_max_minutes", 6)))
        else:
            src = LiveSource(cfg)
            if lat is not None and lon is not None:
                src.set_position(lat, lon)
            eng = AutoSurvey(survey_id, src,
                             interval_s=float(interval_s or cfg["interval_s"]),
                             min_move_m=float(cfg["min_move_m"]),
                             tick_s=float(cfg["tick_s"]),
                             offline_record_m=float(cfg["offline_record_m"]),
                             max_minutes=float(cfg["max_minutes"]))
        _engines[survey_id] = eng
    eng.start()
    return eng


def get(survey_id: int) -> AutoSurvey | None:
    return _engines.get(survey_id)


def stop(survey_id: int) -> dict | None:
    eng = _engines.get(survey_id)
    if not eng:
        return None
    eng.stop()
    db.set_survey_status(survey_id, "complete")
    return eng.snapshot()


def stop_all():
    for eng in list(_engines.values()):
        try:
            eng.stop()
        except Exception:
            pass
