"""Atomic local schema adoption; never downgrade or repair unknown databases."""

import sqlite3

from alerts.monitoring_health import SCHEMA as HEALTH_SCHEMA
from alerts.outbox import SCHEMA as OUTBOX_SCHEMA, enqueue

SCHEMA_VERSION = 1

INCIDENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    track_id INTEGER NOT NULL,
    source_timestamp REAL NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    observation TEXT NOT NULL,
    acknowledged_at TEXT,
    resolved_at TEXT,
    UNIQUE(source_id, session_id, event_id)
);
CREATE TABLE IF NOT EXISTS incident_actions (
    id INTEGER PRIMARY KEY,
    incident_id TEXT NOT NULL REFERENCES incidents(id),
    action TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
"""

REQUIRED_COLUMNS = {
    "incidents": "id source_id session_id event_id track_id source_timestamp "
                 "created_at updated_at observation acknowledged_at resolved_at",
    "incident_actions": "id incident_id action recorded_at",
    "notification_outbox": "id incident_id route status attempts available_at "
                           "lease_token lease_until last_error_code",
    "monitoring_sessions": "session_id source_id mode state started_at heartbeat_at ended_at",
    "monitoring_transitions": "id session_id state recorded_at",
    "monitoring_faults": "id session_id stage error_code recorded_at",
}

PRIMARY_KEYS = {
    "incidents": ("id",),
    "incident_actions": ("id",),
    "notification_outbox": ("id",),
    "monitoring_sessions": ("session_id",),
    "monitoring_transitions": ("id",),
    "monitoring_faults": ("id",),
}

UNIQUE_KEYS = {
    "incidents": ("source_id", "session_id", "event_id"),
    "notification_outbox": ("incident_id", "route"),
}

FOREIGN_KEYS = {
    "incident_actions": ("incident_id", "incidents", "id"),
    "notification_outbox": ("incident_id", "incidents", "id"),
    "monitoring_transitions": ("session_id", "monitoring_sessions", "session_id"),
    "monitoring_faults": ("session_id", "monitoring_sessions", "session_id"),
}


class UnsupportedSchemaError(sqlite3.DatabaseError):
    pass


def validate_constraints(db):
    for table, expected in PRIMARY_KEYS.items():
        columns = db.execute(f"PRAGMA table_info({table})").fetchall()
        actual = tuple(row[1] for row in sorted(columns, key=lambda row: row[5]) if row[5])
        if actual != expected:
            raise UnsupportedSchemaError("Incident database primary key mismatch.")
    for table, expected in UNIQUE_KEYS.items():
        valid = False
        for index in db.execute(f"PRAGMA index_list({table})").fetchall():
            if not index[2] or index[4]:
                continue
            keys = db.execute(
                "SELECT name, coll FROM pragma_index_xinfo(?) WHERE key=1 ORDER BY seqno",
                (index[1],),
            ).fetchall()
            if (tuple(row[0] for row in keys) == expected
                    and all(row[1] == "BINARY" for row in keys)):
                valid = True
        if not valid:
            raise UnsupportedSchemaError("Incident database unique key mismatch.")
    for table, (column, parent, target) in FOREIGN_KEYS.items():
        keys = db.execute(f"PRAGMA foreign_key_list({table})").fetchall()
        relevant = [row for row in keys if row[3] == column]
        if (len(relevant) != 1
                or relevant[0][1] != 0
                or tuple(relevant[0][2:7]) != (parent, column, target, "NO ACTION", "NO ACTION")
                or sum(row[0] == relevant[0][0] for row in keys) != 1):
            raise UnsupportedSchemaError("Incident database foreign key mismatch.")


def initialize(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, SCHEMA_VERSION):
            raise UnsupportedSchemaError("Unsupported incident database schema version.")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if tables - {"sqlite_sequence"} and "incidents" not in tables:
            raise UnsupportedSchemaError("Database is not a recognized incident store.")
        if version == 0:
            statement = ""
            for line in (INCIDENT_SCHEMA + OUTBOX_SCHEMA + HEALTH_SCHEMA).splitlines(keepends=True):
                statement += line
                if sqlite3.complete_statement(statement):
                    db.execute(statement)
                    statement = ""
            if statement.strip():
                raise sqlite3.DatabaseError("Incomplete local schema definition.")
        for table, columns in REQUIRED_COLUMNS.items():
            db.execute(f"SELECT {', '.join(columns.split())} FROM {table} LIMIT 0")
        validate_constraints(db)
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise UnsupportedSchemaError("Incident database contains orphaned references.")
        for row in db.execute("""
            SELECT id FROM incidents WHERE resolved_at IS NULL
            AND NOT EXISTS (SELECT 1 FROM notification_outbox WHERE incident_id=incidents.id)
        """).fetchall():
            enqueue(db, row[0])
        if version == 0:
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
