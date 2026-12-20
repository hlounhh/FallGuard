"""Rebuild the pinned GPU transport bundle without deploying paused audit code."""
import ast
import hashlib
import io
import json
from pathlib import Path
import re
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def build(root=ROOT):
    production = root / 'gpu/runtime'
    expected = json.loads((production.parent / 'runtime-files.json').read_text())
    files, pending = {}, ['gpu_worker.py']
    while pending:
        name = pending.pop()
        if name in files:
            continue
        source = production / name if name in expected else root / name
        data = source.read_bytes()
        if name in expected and hashlib.sha256(data).hexdigest() != expected[name]:
            raise ValueError(f'Approved production source has changed: {name}')
        files[name] = data
        for node in ast.walk(ast.parse(data)):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith('ai.'):
                pending.append(node.module.replace('.', '/') + '.py')
    files['ai/__init__.py'] = b'"""Pinned production GPU runtime."""\n'
    files['restore_gpu_models.py'] = (root / 'gpu/restore_gpu_models.py').read_text(
        encoding='utf-8').encode('utf-8')
    files['gpu_supervisor.py'] = (root / 'gpu/gpu_supervisor.py').read_bytes()
    if ('ai/floor_context.py' in files and 'ai/floor_context.py' not in expected
            or any('regional_verifier' in name for name in files)):
        raise ValueError('Paused audit candidates must not enter the production bundle')
    for name, data in files.items():
        compile(data, name, 'exec')
    manifest = {'description': 'Production runtime with lying-alert feature. Paused audit candidates excluded.',
                'files': {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())}}
    files['manifest.json'] = json.dumps(manifest, indent=2).encode()
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(files.items()):
            info = zipfile.ZipInfo(name, (2026, 11, 20, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100600 << 16
            archive.writestr(info, data)
    data = output.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    (root / 'gpu/gpu-runtime.zip').write_bytes(data)
    entrypoint = root / 'connect.py'
    entrypoint.write_text(re.sub(r"BUNDLE_SHA256 = '[^']+'", f"BUNDLE_SHA256 = '{digest}'",
                                entrypoint.read_text(encoding='utf-8')), encoding='utf-8')
    return digest, len(data)


if __name__ == '__main__':
    digest, length = build()
    print(f'Pinned GPU bundle: {length} bytes; SHA256 {digest}')
