"""Immutable incident JPEGs, scoped to the relay's account data directory."""
import os
import uuid
from pathlib import Path


def save_incident_photo(root: Path, incident_id: str, jpeg: bytes) -> bool:
    identifier = str(uuid.UUID(incident_id))
    if identifier != incident_id or not (4 <= len(jpeg) <= 8 * 1024 * 1024):
        return False
    if not jpeg.startswith(b"\xff\xd8") or not jpeg.endswith(b"\xff\xd9"):
        return False
    root = Path(root).resolve()
    directory = root / "data/events/zalo"
    if directory.resolve() != directory:
        return False
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{identifier}.jpg"
    if target.is_symlink():
        return False
    if target.exists():
        return True
    temporary = directory / f"{identifier}.{uuid.uuid4().hex}.tmp"
    try:
        with temporary.open("xb") as output:
            output.write(jpeg)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return True
