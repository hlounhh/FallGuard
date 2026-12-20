"""Fetch an immutable research dependency; never execute a moving branch."""
from __future__ import annotations

import hashlib
import importlib
from pathlib import Path
import sys
import urllib.request

COMMIT = "2e5617002637671b478ff6df82f7d615c58f6a40"
FILES = {
    "imou_dhp2p.py": "d9f979b94b2d97d85b1371ffbb9ebed0878d71646652b28271e805071362b99a",
    "imou_wsse.py": "287548d832331456289b4ffbc9338f689d5b6fe3b750c37bcfbbfc0f70657291",
}


def load(directory: Path):
    directory.mkdir(parents=True, exist_ok=True)
    for name, expected in FILES.items():
        path = directory / name
        if not path.exists():
            request = urllib.request.Request(
                f"https://raw.githubusercontent.com/home-assistant-plugins/imou-life/{COMMIT}/scripts/{name}",
                headers={"User-Agent": "FallGuard-Bridge/1"})
            with urllib.request.urlopen(request, timeout=30) as response:
                data = response.read(131073)
            if hashlib.sha256(data).hexdigest() != expected:
                raise RuntimeError("upstream_hash_mismatch")
            temporary = path.with_suffix(".download")
            temporary.write_bytes(data)
            temporary.replace(path)
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise RuntimeError("upstream_hash_mismatch")
    sys.path.insert(0, str(directory))
    module = importlib.import_module("imou_dhp2p")
    from cryptography.hazmat.decrepit.ciphers import modes
    importlib.import_module("imou_wsse").modes = modes
    return module
