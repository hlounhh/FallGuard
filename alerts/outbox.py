"""Local delivery queue primitives. No provider, network call or delivery worker."""

import math
import time
import uuid

SCHEMA = """
CREATE TABLE IF NOT EXISTS notification_outbox (
    id TEXT PRIMARY KEY,
    incident_id TEXT NOT NULL REFERENCES incidents(id),
    route TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('blocked', 'pending', 'leased', 'sent', 'dead')),
    attempts INTEGER NOT NULL DEFAULT 0,
    available_at REAL NOT NULL,
    lease_token TEXT,
    lease_until REAL,
    last_error_code TEXT,
    UNIQUE(incident_id, route)
);
CREATE INDEX IF NOT EXISTS notification_due ON notification_outbox(status, available_at);
"""


def enqueue(db, incident_id):
    """Called inside the incident transaction; unconfigured work cannot be claimed."""
    db.execute("""
        INSERT OR IGNORE INTO notification_outbox
        (id, incident_id, route, status, available_at)
        VALUES (?, ?, 'unconfigured', 'blocked', 0)
    """, (str(uuid.uuid4()), incident_id))


def _time(value):
    value = time.time() if value is None else value
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0):
        raise ValueError("Queue time must be finite and nonnegative.")
    return value


def _deadline(now, seconds, maximum):
    if (isinstance(seconds, bool) or not isinstance(seconds, (int, float))
            or not math.isfinite(seconds) or not 0 < seconds <= maximum):
        raise ValueError("Queue delay must be finite, positive and within its limit.")
    deadline = now + seconds
    if not math.isfinite(deadline) or deadline <= now:
        raise ValueError("Queue deadline must be finite and later than now.")
    return deadline


class NotificationOutbox:
    def __init__(self, store):
        self._db = store._db

    def counts(self):
        return {row[0]: row[1]
                for row in self._db.execute("SELECT status, COUNT(*) FROM notification_outbox GROUP BY status")}

    def claim(self, route, *, now=None, lease_seconds=300, max_attempts=5):
        now = _time(now)
        if not route or route == "unconfigured":
            raise ValueError("A configured provider route is required.")
        lease_until = _deadline(now, lease_seconds, 300)
        if type(max_attempts) is not int or not 1 <= max_attempts <= 100:
            raise ValueError("max_attempts must be in [1, 100].")
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            self._db.execute("""
                UPDATE notification_outbox SET status='dead', lease_token=NULL, lease_until=NULL,
                    last_error_code='attempt_limit'
                WHERE route=? AND attempts>=? AND
                    (status='pending' OR (status='leased' AND lease_until<=?))
            """, (route, max_attempts, now))
            row = self._db.execute("""
                SELECT * FROM notification_outbox
                WHERE route=? AND attempts<? AND
                    ((status='pending' AND available_at<=?) OR (status='leased' AND lease_until<=?))
                ORDER BY available_at, id LIMIT 1
            """, (route, max_attempts, now, now)).fetchone()
            if row is None:
                return None
            token = str(uuid.uuid4())
            self._db.execute("""
                UPDATE notification_outbox SET status='leased', attempts=attempts+1,
                    lease_token=?, lease_until=? WHERE id=?
            """, (token, lease_until, row["id"]))
            return dict(self._db.execute(
                "SELECT * FROM notification_outbox WHERE id=?", (row["id"],)).fetchone())

    def finish(self, job_id, token, delivered, *, now=None, error_code=None, retry_seconds=60):
        now = _time(now)
        if type(delivered) is not bool:
            raise ValueError("delivered must be boolean.")
        if error_code in ("provider_error", "timeout", "rate_limited", "unavailable"):
            raise ValueError("Use a sanitized queue error code, not raw provider errors.")
        available_at = _deadline(now, retry_seconds, 86400)
        with self._db:
            cursor = self._db.execute("""
                UPDATE notification_outbox SET status=?, available_at=?, lease_token=NULL,
                    lease_until=NULL, last_error_code=?
                WHERE id=? AND status='leased' AND lease_token=? AND lease_until>?
            """, ("sent" if delivered else "pending", available_at,
                  None if delivered else error_code, job_id, token, now))
            return cursor.rowcount == 1
