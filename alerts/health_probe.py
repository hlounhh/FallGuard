"""One-shot read-only health probe for an external scheduler, not a supervisor."""

import math
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from alerts.monitoring_health import STATES, TERMINAL
from alerts.schema import SCHEMA_VERSION


def _valid_time(value):
    return (type(value) in (int, float) and math.isfinite(value) and value >= 0)


def probe_health(database, *, source_id, session_id=None, now=None, stale_after=5.0):
    now = time.time() if now is None else now
    if not _valid_time(now) or not _valid_time(stale_after) or stale_after <= 0:
        raise ValueError("Probe clock and stale threshold must be finite and valid.")
    path = Path(database).resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            raise sqlite3.DatabaseError("Unsupported health schema.")
        db.row_factory = sqlite3.Row
        rows = db.execute("""
            SELECT session_id, state, started_at, heartbeat_at, ended_at
            FROM monitoring_sessions WHERE source_id=? AND mode='live'
            ORDER BY started_at DESC, session_id DESC
        """, (source_id,)).fetchall()
    if not rows:
        return {"state": "NO_LIVE_SESSION", "healthy": False}
    for row in rows:
        if (row["state"] not in STATES
                or not _valid_time(row["started_at"])
                or not _valid_time(row["heartbeat_at"])
                or row["heartbeat_at"] < row["started_at"]
                or (row["state"] in TERMINAL
                    and (not _valid_time(row["ended_at"])
                         or row["ended_at"] != row["heartbeat_at"]))
                or (row["state"] not in TERMINAL and row["ended_at"] is not None)):
            return {"state": "INVALID_HEALTH_RECORD", "healthy": False}
    if session_id is not None:
        selected = next((row for row in rows if row["session_id"] == session_id), None)
        if selected is None:
            return {"state": "SESSION_NOT_FOUND", "healthy": False}
    else:
        selected = rows[0]
    fresh_active = [row for row in rows
                    if row["state"] not in TERMINAL
                    and 0 <= now - row["heartbeat_at"] <= stale_after]
    if len(fresh_active) > 1:
        return {"state": "MULTIPLE_ACTIVE_SESSIONS", "healthy": False}
    state = selected["state"]
    if state not in TERMINAL:
        age = now - selected["heartbeat_at"]
        if age < 0:
            state = "UNKNOWN_CLOCK"
        elif age > stale_after:
            state = "UNKNOWN_STALE"
    return {"state": state, "healthy": state == "ANALYZING"}
