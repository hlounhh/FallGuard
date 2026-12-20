from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import sqlite3
import time
import uuid

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class Store:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        key_path = directory / "vault.key"
        if not key_path.exists():
            with key_path.open("xb") as file:
                file.write(AESGCM.generate_key(bit_length=256))
            key_path.chmod(0o600)
        self.cipher = AESGCM(key_path.read_bytes())
        self.db = sqlite3.connect(directory / "cameras.sqlite3")
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("""CREATE TABLE IF NOT EXISTS cameras (
            id TEXT PRIMARY KEY, account TEXT NOT NULL, serial TEXT NOT NULL,
            name TEXT NOT NULL, secret TEXT NOT NULL, created REAL NOT NULL,
            UNIQUE(account, serial))""")
        self.db.commit()

    def save(self, account: str, camera: dict) -> dict:
        existing = self.db.execute("SELECT id FROM cameras WHERE account=? AND serial=?",
                                   (account, camera["serial"])).fetchone()
        camera_id = existing["id"] if existing else str(uuid.uuid4())
        nonce = os.urandom(12)
        aad = f"fallguard-bridge:v1:{account}:{camera_id}".encode()
        secret = base64.b64encode(nonce + self.cipher.encrypt(
            nonce, json.dumps(camera, ensure_ascii=False).encode(), aad)).decode()
        self.db.execute("""INSERT INTO cameras VALUES(?,?,?,?,?,?)
            ON CONFLICT(account,serial) DO UPDATE SET name=excluded.name,secret=excluded.secret""",
                        (camera_id, account, camera["serial"], camera["name"], secret, time.time()))
        self.db.commit()
        return self.get(account, camera_id)

    def get(self, account: str, camera_id: str) -> dict:
        row = self.db.execute("SELECT * FROM cameras WHERE account=? AND id=?", (account, camera_id)).fetchone()
        if row is None:
            raise KeyError("camera_not_found")
        data = base64.b64decode(row["secret"])
        aad = f"fallguard-bridge:v1:{account}:{camera_id}".encode()
        camera = json.loads(self.cipher.decrypt(data[:12], data[12:], aad))
        return {**camera, "id": row["id"], "created": row["created"]}

    def list(self, account: str) -> list[dict]:
        return [self.get(account, row["id"]) for row in self.db.execute(
            "SELECT id FROM cameras WHERE account=? ORDER BY created", (account,)).fetchall()]

    def delete(self, account: str, camera_id: str) -> bool:
        count = self.db.execute("DELETE FROM cameras WHERE account=? AND id=?", (account, camera_id)).rowcount
        self.db.commit()
        return bool(count)

    def close(self) -> None:
        self.db.close()


def public(camera: dict) -> dict:
    return {key: camera[key] for key in ("id", "name", "serial", "created")}
