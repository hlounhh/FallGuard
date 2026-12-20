"""Local pipeline heartbeat, not a safety verdict or an independent watchdog."""

import math
import time

try:
    from utils.storage import StorageUnavailable
except ImportError:                                                   
    class StorageUnavailable(OSError):
        pass

from utils.pipeline_progress import InferenceStalled

SCHEMA = """
CREATE TABLE IF NOT EXISTS monitoring_sessions (
    session_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    mode TEXT NOT NULL CHECK(mode IN ('live', 'video')),
    state TEXT NOT NULL,
    started_at REAL NOT NULL,
    heartbeat_at REAL NOT NULL,
    ended_at REAL
);
CREATE TABLE IF NOT EXISTS monitoring_transitions (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES monitoring_sessions(session_id),
    state TEXT NOT NULL,
    recorded_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS monitoring_faults (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES monitoring_sessions(session_id),
    stage TEXT NOT NULL,
    error_code TEXT NOT NULL,
    recorded_at REAL NOT NULL
);
"""

STATES = frozenset({"STARTING", "ANALYZING", "SOURCE_UNAVAILABLE", "AI_UNAVAILABLE", "STOPPED", "FAILED"})
TERMINAL = frozenset({"STOPPED", "FAILED"})
FAULT_STAGES = frozenset({
    "storage", "source_lock", "logging_startup", "logging_persistence", "ai_configuration",
    "incident_startup", "model_loading", "pipeline_startup", "preview_startup",
    "pipeline_snapshot", "health_persistence", "inference_progress", "inference_worker",
    "fall_analysis", "incident_persistence", "preview", "metrics_persistence", "source", "cleanup",
})
FAULT_CODES = frozenset({
    "storage_unavailable", "inference_stalled", "database_error", "io_error",
    "configuration_error", "runtime_error", "worker_error", "source_error", "source_empty",
    "cleanup_incomplete", "unexpected_error",
})


def fault_code(exc):
    """Map exceptions to fixed codes, never persist messages or arbitrary class names."""
    import sqlite3
    for error_type, code in (
        (StorageUnavailable, "storage_unavailable"),
        (InferenceStalled, "inference_stalled"),
        (sqlite3.Error, "database_error"),
        (OSError, "io_error"),
        (ValueError, "configuration_error"),
        (RuntimeError, "runtime_error"),
    ):
        if isinstance(exc, error_type):
            return code
    return "unexpected_error"


def _time(value):
    value = time.time() if value is None else value
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0):
        raise ValueError("Heartbeat time must be finite and nonnegative.")
    return value


def pipeline_state(snapshot, ai_status, *, now, stale_seconds, offline=False):
    """ANALYZING means fresh pipeline output, not a visible person or no fall."""
    source_state = getattr(snapshot.state, "value", snapshot.state)
    frame = snapshot.frame
    if source_state != "STREAMING" or frame is None:
        return "SOURCE_UNAVAILABLE"
    if not offline and not (0 <= now - frame.received_at <= stale_seconds):
        return "SOURCE_UNAVAILABLE"
    if ai_status is None:
        return "AI_UNAVAILABLE"
    worker_state = getattr(ai_status.state, "value", ai_status.state)
    result = ai_status.result
    if worker_state not in ("WAITING", "RUNNING") or result is None:
        return "AI_UNAVAILABLE"
    output_time = result.completed_at if offline else result.source_received_at
    if not (0 <= now - output_time <= stale_seconds):
        return "AI_UNAVAILABLE"
    return "ANALYZING"


class MonitoringHealth:
    def __init__(self, store):
        self._db = store._db

    def start(self, source_id, session_id, mode, *, now=None):
        now = _time(now)
        if not source_id or not session_id or mode not in ("live", "video"):
            raise ValueError("A source, session and live/video mode are required.")
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            self._db.execute("""
                INSERT INTO monitoring_sessions
                (session_id, source_id, mode, state, started_at, heartbeat_at)
                VALUES (?, ?, ?, 'STARTING', ?, ?)
            """, (session_id, source_id, mode, now, now))
            self._transition(session_id, "STARTING", now)

    def update(self, session_id, state, *, now=None):
        now = _time(now)
        if state not in STATES:
            raise ValueError("Unknown monitoring state.")
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            row = self._db.execute(
                "SELECT state FROM monitoring_sessions WHERE session_id=?", (session_id,)).fetchone()
            if row is None:
                raise ValueError("Unknown monitoring session.")
            if row["state"] in TERMINAL:
                return False
            self._db.execute("""
                UPDATE monitoring_sessions SET state=?, heartbeat_at=?, ended_at=? WHERE session_id=?
            """, (state, now, now if state in TERMINAL else None, session_id))
            if state != row["state"]:
                self._transition(session_id, state, now)
            return True

    def record_fault(self, session_id, stage, error_code, *, now=None):
        now = _time(now)
        if stage not in FAULT_STAGES or error_code not in FAULT_CODES:
            raise ValueError("Unknown operational fault stage or code.")
        with self._db:
            self._db.execute("""
                INSERT INTO monitoring_faults (session_id, stage, error_code, recorded_at)
                VALUES (?, ?, ?, ?)
            """, (session_id, stage, error_code, now))

    def faults(self, source_id, *, limit=100):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("Fault query limit must be an integer from 1 to 1000.")
        return tuple(dict(row) for row in self._db.execute("""
            SELECT f.* FROM monitoring_faults AS f
            JOIN monitoring_sessions AS s ON s.session_id=f.session_id
            WHERE s.source_id=? ORDER BY f.id DESC LIMIT ?
        """, (source_id, limit)))

    def _transition(self, session_id, state, now):
        self._db.execute(
            "INSERT INTO monitoring_transitions (session_id, state, recorded_at) VALUES (?, ?, ?)",
            (session_id, state, now))

    def sessions(self, source_id, *, now=None, stale_after=5.0):
        now = _time(now)
        if (isinstance(stale_after, bool) or not math.isfinite(stale_after)
                or stale_after <= 0):
            raise ValueError("stale_after must be finite and positive.")
        rows = []
        for row in self._db.execute(
                "SELECT * FROM monitoring_sessions WHERE source_id=? ORDER BY started_at, session_id",
                (source_id,)):
            item = dict(row)
            age = now - row["heartbeat_at"]
            item["effective_state"] = row["state"]
            if row["state"] not in TERMINAL:
                if age < 0:
                    item["effective_state"] = "UNKNOWN_CLOCK"
                elif age > stale_after:
                    item["effective_state"] = "UNKNOWN_STALE"
            rows.append(item)
        return tuple(rows)
