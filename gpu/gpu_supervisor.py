"""GPU child process launched via the marimo-pair scratchpad, never a notebook cell."""
import importlib.util
import importlib.metadata
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


def status(base, phase, **extra):
    target = base / 'status.json'
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps({'phase': phase, 'updated_at': time.time(), **extra}))
    temporary.replace(target)


def owns_worker(cmdline, environment, token):
    args = cmdline.split(b'\x00')
    return (any(arg == b'gpu_worker.py' or arg.endswith(b'/gpu_worker.py') for arg in args)
            and ('FG_RELAY_TOKEN=' + token).encode() in environment.split(b'\x00'))


def main(base):
    import fcntl
                                                                                     
    lock = (base / 'supervisor.lock').open('a')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return
    (base / 'supervisor.pid').write_text(str(os.getpid()))
    config = json.loads((base / 'config.json').read_text())
    release = base / 'releases' / config['digest']
    child = None

    def stop(*_):
        if child and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=15)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        import torch
        if not torch.cuda.is_available():
            raise RuntimeError('CUDA unavailable')
        missing = [name for name in ('aiohttp', 'cv2', 'ultralytics', 'numpy') if importlib.util.find_spec(name) is None]
        if 'ultralytics' not in missing:
            version = importlib.metadata.version('ultralytics').split('.')
            if tuple(int(v) for v in version[:2]) < (8, 4):
                missing.append('ultralytics')
        if missing:
            status(base, 'installing-worker-dependencies')
            packages = {'aiohttp': 'aiohttp>=3.11,<4', 'cv2': 'opencv-python-headless>=4.10,<5',
                        'ultralytics': 'ultralytics>=8.4,<9', 'numpy': 'numpy>=1.26,<3'}
                                                                                             
            with (base / 'dependencies.log').open('ab') as log:
                subprocess.run([sys.executable, '-m', 'pip', 'install', *(packages[n] for n in missing)],
                               stdout=log, stderr=subprocess.STDOUT, check=True, timeout=300)
        status(base, 'restoring-verified-models')
        spec = importlib.util.spec_from_file_location('fg_restore_models', release / 'restore_gpu_models.py')
        models = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(models)
        models.restore(Path('/marimo'))
                                                                                         
        env = os.environ.copy()
        env.update(FG_RELAY_URL=config['relay'], FG_RELAY_TOKEN=config['token'],
                   FG_GPU_MODEL='/marimo/yolo26x-pose.pt', FG_GPU_PERSON_MODEL='/marimo/yolo26m.pt',
                   PYTHONPATH=str(release), OMP_NUM_THREADS='2', OPENBLAS_NUM_THREADS='2')
        if config.get('relay_ca'):
            certificate = base/'relay-ca.pem'
            certificate.write_text(config['relay_ca'])
            env['FG_RELAY_CA_FILE'] = str(certificate)
        with (base / 'preflight.log').open('ab') as log:
            subprocess.run([sys.executable, '-c', 'import gpu_worker'], cwd=release, env=env,
                           stdout=log, stderr=subprocess.STDOUT, check=True, timeout=60)
                                                                            
        retired = []
        for proc in Path('/proc').iterdir():
            if not proc.name.isdigit():
                continue
            try:
                if not owns_worker((proc / 'cmdline').read_bytes(), (proc / 'environ').read_bytes(), config['token']):
                    continue
                os.kill(int(proc.name), signal.SIGTERM)
                retired.append(proc)
            except (FileNotFoundError, PermissionError, ProcessLookupError):
                continue
        deadline = time.monotonic() + 15
                                                                                               
        for proc in retired:
            while proc.exists():
                try:
                    if (proc / 'stat').read_text().split(') ', 1)[1].startswith('Z'):
                        break
                except FileNotFoundError:
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError('Previous GPU worker did not stop')
                time.sleep(.2)
        with (base / 'worker.log').open('ab') as log:
            child = subprocess.Popen([sys.executable, '-u', str(release / 'gpu_worker.py')],
                                     cwd=release, env=env, stdout=log, stderr=subprocess.STDOUT)
        (base / 'worker.pid').write_text(str(child.pid))
        status(base, 'worker-running', pid=child.pid, gpu=torch.cuda.get_device_name(0))
        current = config
        while child.poll() is None:
            time.sleep(3)
            updated = json.loads((base / 'config.json').read_text())
            if updated != current:
                                                                                                  
                child.terminate()
                child.wait(timeout=15)
                return main_after_unlock(base, lock)
        status(base, 'error', reason='Worker exited; xem worker.log trên GPU', exit_code=child.returncode)
    except Exception as exc:
        status(base, 'error', reason=type(exc).__name__ + '; xem supervisor.log trên GPU')
                                                                                 
        raise


def main_after_unlock(base, lock):
    import fcntl
    fcntl.flock(lock, fcntl.LOCK_UN)
    lock.close()
    config = json.loads((base / 'config.json').read_text())
    supervisor = base / 'releases' / config['digest'] / 'gpu_supervisor.py'
    os.execv(sys.executable, [sys.executable, '-u', str(supervisor), str(base)])


if __name__ == '__main__':
    main(Path(sys.argv[1]))
