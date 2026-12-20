"""Explicit local SQLite snapshots to new directories, never in-place restore."""

import json
import math
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from alerts.schema import (
    REQUIRED_COLUMNS,
    SCHEMA_VERSION,
    UnsupportedSchemaError,
    validate_constraints,
)


def _validate(db):
    if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
        raise UnsupportedSchemaError("Backup requires the supported versioned incident schema.")
    for table, columns in REQUIRED_COLUMNS.items():
        db.execute(f"SELECT {', '.join(columns.split())} FROM {table} LIMIT 0")
    validate_constraints(db)
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise sqlite3.DatabaseError("Backup database integrity check failed.")
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise sqlite3.DatabaseError("Backup database contains orphaned references.")


def backup_incidents(source, destination, *, timeout_seconds=30.0):
    """A COMPLETE directory denotes a verified copy, not a deployment restore.

    Failed copies remain for inspection without a success marker. Source is
    read-only; SQLite backup includes committed WAL data, unlike a raw file copy.
    Timeout covers backup steps, not all filesystem or integrity-check calls.
    """
    if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds) or timeout_seconds <= 0):
        raise ValueError("Backup timeout must be finite and positive.")
    source = Path(source).resolve()
    destination = Path(destination).absolute()
    if not source.is_file():
        raise FileNotFoundError("Source database does not exist.")
    if not destination.parent.is_dir():
        raise FileNotFoundError("Backup parent directory does not exist.")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as original:
        original.execute("PRAGMA trusted_schema=OFF")
        original.execute("BEGIN")
        _validate(original)
        destination.mkdir(exist_ok=False)
        path = destination / "incidents.sqlite3"
        with path.open("xb") as _:
            deadline = time.monotonic() + timeout_seconds

            def progress(status, remaining, total):
                if time.monotonic() >= deadline:
                    raise TimeoutError("Backup copy deadline exceeded.")

            with closing(sqlite3.connect(path, timeout=0.2)) as copy:
                copy.execute("PRAGMA synchronous=FULL")
                original.backup(copy, pages=128, progress=progress, sleep=0.05)
                copy.execute("PRAGMA trusted_schema=OFF")
                _validate(copy)
        with (destination / "manifest.json").open("x", encoding="utf-8") as marker:
            json.dump({"status": "verified_local_copy", "schema_version": SCHEMA_VERSION,
                       "database": "incidents.sqlite3", "in_place_restore": False}, marker)
            marker.flush()
            os.fsync(marker.fileno())
        (destination / "COMPLETE").mkdir()
        return path
