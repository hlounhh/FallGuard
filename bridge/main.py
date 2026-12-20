"""Pterodactyl entry point: python main.py. No Docker or root required."""
from __future__ import annotations

import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys


def bootstrap() -> None:
    root = Path(__file__).resolve().parent
    os.chdir(root)
    (root / "state").mkdir(exist_ok=True)
    status = root / "state" / "startup-status.json"
    status.write_text(json.dumps({"phase": "dependencies"}))
    packages = root / ".packages"
    sys.path.insert(0, str(packages))
    requirements = root / "requirements.txt"
    wanted = [line for line in requirements.read_text().splitlines() if line and not line.startswith("#")]
    missing = []
    for requirement in wanted:
        name, version = requirement.split("==")
        try:
            installed = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            installed = ""
        if installed != version:
            missing.append(requirement)
    if missing:
        print("Installing Bridge runtime dependencies...", flush=True)
        subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                        "--only-binary=:all:", "--target", str(packages), "--upgrade", *missing], check=True)
    status.write_text(json.dumps({"phase": "starting"}))


if __name__ == "__main__":
    try:
        bootstrap()
        from app import run
        run()
    except Exception as error:
        status = Path(__file__).resolve().parent / "state" / "startup-status.json"
        status.write_text(json.dumps({"phase": "failed", "error_type": type(error).__name__}))
        raise
