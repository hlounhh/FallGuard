"""Restore the exact official GPU checkpoints without adding notebook cells."""
import argparse
import hashlib
from pathlib import Path
import urllib.request


CHECKPOINTS = {
    'yolo26x-pose.pt': '08ed9e01d22a6f248b04f2f9992016aca9a32250b9ab57057d886a09d026700d',
    'yolo26m.pt': '401cea9ab23ad19246ff7744859816bc599f350e93c9dd30367b6f0a0745d0b7',
}
BASE = 'https://github.com/ultralytics/assets/releases/download/v8.4.0/'


def digest(path):
    with path.open('rb') as file:
        return hashlib.file_digest(file, 'sha256').hexdigest()


def restore(directory):
    directory.mkdir(parents=True, exist_ok=True)
    import sys
    if sys.platform == "win32":
        return _restore_locked(directory)
    import fcntl
    with (directory / ".fallguard-weights.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _restore_locked(directory)


def _restore_locked(directory):
    for name, expected in CHECKPOINTS.items():
        target = directory / name
        if not target.exists() or digest(target) != expected:
            import tempfile
            with tempfile.NamedTemporaryFile(dir=directory, suffix='.pt.partial', delete=False) as temp:
                temporary = Path(temp.name)
            try:
                request = urllib.request.Request(BASE + name, headers={'User-Agent': 'FallGuard/1'})
                with urllib.request.urlopen(request, timeout=120) as response, temporary.open('wb') as output:
                    while chunk := response.read(4 * 1024 * 1024):
                        output.write(chunk)
                if digest(temporary) != expected:
                    raise RuntimeError(f'Checkpoint checksum mismatch: {name}')
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
        print(f'{name}: SHA256 verified', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, default=Path(__file__).resolve().parents[1])
    restore(parser.parse_args().directory)
