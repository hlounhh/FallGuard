"""Durable local incidents; tracking recovery never resolves a human response task."""

import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

from ai.fall_engine import CONFIRMED_FALL, NORMAL, UNOBSERVED
from alerts.outbox import enqueue
from alerts.schema import initialize


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class IncidentStore:
    def __init__(self, path: Path, *, timeout=2.0):
        self._db = sqlite3.connect(path, timeout=timeout)
        try:
            self._db.execute("PRAGMA synchronous=FULL")
            self._db.execute("PRAGMA foreign_keys=ON")
            initialize(self._db)
            self._db.row_factory = sqlite3.Row
        except BaseException:
            self._db.close()
            raise

    def record(self, event, *, source_id: str, session_id: str):
        if not source_id or not session_id:
            raise ValueError("Incident source and session must be nonempty.")
        if event.event_id is None:
            return None
        key = (source_id, session_id, event.event_id)
        now = utc_now()
        with self._db:
            if event.state == CONFIRMED_FALL:
                incident_id = str(uuid.uuid4())
                cursor = self._db.execute("""
                    INSERT OR IGNORE INTO incidents
                    (id, source_id, session_id, event_id, track_id, source_timestamp,
                     created_at, updated_at, observation)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'fall_detected')
                """, [incident_id, *key, event.track_id, event.timestamp, now, now])
                if cursor.rowcount:
                    self._action(incident_id, "created", now)
                    enqueue(self._db, incident_id)
            elif event.state in (UNOBSERVED, NORMAL):
                row = self._db.execute("""
                    SELECT id, observation FROM incidents
                    WHERE source_id=? AND session_id=? AND event_id=?
                """, key).fetchone()
                observation = "unobserved" if event.state == UNOBSERVED else "recovery_observed"
                if row and row["observation"] != observation:
                    self._db.execute(
                        "UPDATE incidents SET observation=?, updated_at=? WHERE id=?",
                        (observation, now, row["id"]))
                    self._action(row["id"], observation, now)
            row = self._db.execute("""
                SELECT id FROM incidents WHERE source_id=? AND session_id=? AND event_id=?
            """, key).fetchone()
        return row["id"] if row else None

    def _action(self, incident_id, action, now):
        self._db.execute(
            "INSERT INTO incident_actions (incident_id, action, recorded_at) VALUES (?, ?, ?)",
            (incident_id, action, now))

    def open_incidents(self, source_id: str, *, session_id: str | None = None):
        query = "SELECT * FROM incidents WHERE source_id=? AND resolved_at IS NULL"
        values = [source_id]
        if session_id is not None:
            query += " AND session_id=?"
            values.append(session_id)
        return tuple(dict(row) for row in self._db.execute(
            query + " ORDER BY created_at, id", values))

    def acknowledge(self, incident_id: str):
        self._set_response(incident_id, "acknowledged_at", "acknowledged")

    def resolve(self, incident_id: str):
        self._set_response(incident_id, "resolved_at", "resolved")

    def _set_response(self, incident_id, column, action):
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            now = utc_now()
            row = self._db.execute("SELECT * FROM incidents WHERE id=?", (incident_id,)).fetchone()
            if row is None:
                raise ValueError("Unknown incident ID.")
            if row[column] is None:
                self._db.execute(
                    f"UPDATE incidents SET {column}=?, updated_at=? WHERE id=?",
                    (now, now, incident_id))
                self._action(incident_id, action, now)

    def close(self):
        self._db.close()
