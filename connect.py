"""Connect the current Molab Pair session to FallGuard without notebook cells.

Run: python connect.py, then paste the complete Molab Pair instructions.
Uses the marimo Pair CLI for prompts with a notebook ID.
"""
from __future__ import annotations

import argparse
import base64
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import hashlib
import io
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys
import textwrap
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile

ROOT = Path(__file__).resolve().parent
APP = 'http://127.0.0.1:8080'
BUNDLE = ROOT / 'gpu/gpu-runtime.zip'
WEB_AGENT = ROOT / 'cloud/web_gpu_agent.py'
BUNDLE_SHA256 = '76c442768b0ffea20c8b50cae8c02ee20d92e92c46e1fa3f0ec4b097df1ef77f'
PAIR_URL = re.compile(r'https://sb-[a-z0-9]+\.sb\.molab\.run/?', re.I)
PAIR_TOKEN = re.compile(r'(?:--token\s+|\bMARIMO_TOKEN\s*=\s*)[\x60\x22\x27]*([A-Za-z0-9_-]{32,256})(?![A-Za-z0-9_-])')
PAIR_NOTEBOOK = re.compile(r'(?:^\s*Notebook:\s*|--notebook\s+)[\x60\x22\x27]*(nb-[A-Za-z0-9_-]{1,128})(?![A-Za-z0-9_-])', re.M)
TUNNEL_URL = re.compile(r'https://[a-z0-9-]+\.trycloudflare\.com')


class ConnectError(Exception):
    pass


class SessionEnded(ConnectError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


HTTP = urllib.request.build_opener(NoRedirect)


def relay_ca(url):
    base = read_env_values(ROOT).get('FG_BRIDGE_URL','').rstrip('/')
    path = ROOT/'bridge/bridge-ca.pem'
    if base and (url == base or url.startswith(base+'/')) and path.is_file():
        return path.read_text(encoding='ascii')
    return None


def request(url, *, headers=None, body=None, timeout=20):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={
        'User-Agent': 'FallGuard-GPU-Connect/1',
        **({'Content-Type': 'application/json'} if data is not None else {}),
        **(headers or {}),
    })
    try:
        certificate = relay_ca(url)
        opener = urllib.request.build_opener(NoRedirect,urllib.request.HTTPSHandler(
            context=ssl.create_default_context(cadata=certificate))) if certificate else HTTP
        return opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 410:
            raise SessionEnded('Phiên Molab đã kết thúc. Mở phiên mới rồi sao chép Pair.') from None
        raise ConnectError(f'Dịch vụ trả HTTP {exc.code}; không gửi lại token sang trang chuyển hướng.') from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ConnectError('Chưa kết nối được dịch vụ. Kiểm tra mạng và phiên đang chạy.') from None


def json_request(url, **kwargs):
    with request(url, **kwargs) as response:
        return json.load(response)


def dpapi(data: bytes, *, decrypt: bool) -> bytes:
    if os.name != 'nt':
        raise ConnectError('Tự đọc phiên FallGuard yêu cầu Windows; dùng --relay-url và FG_RELAY_TOKEN trên máy khác.')

    class Blob(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]

    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source, output = Blob(len(data), buffer), Blob()
    crypt = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    if decrypt:
        ok = crypt.CryptUnprotectData(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output))
    else:
        ok = crypt.CryptProtectData(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output))
    if not ok:
        raise ConnectError('Không giải mã được phiên thuộc người dùng Windows này.')
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        kernel.LocalFree(output.data)


def clipboard():
    if os.name != 'nt':
        return ''
    user, kernel = ctypes.WinDLL('user32'), ctypes.WinDLL('kernel32')
    user.GetClipboardData.argtypes = [wintypes.UINT]
    user.GetClipboardData.restype = ctypes.c_void_p
    kernel.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel.GlobalLock.restype = ctypes.c_void_p
    kernel.GlobalUnlock.argtypes = [ctypes.c_void_p]
    if not user.OpenClipboard(None):
        return ''
    try:
        handle = user.GetClipboardData(13)
        pointer = kernel.GlobalLock(handle) if handle else None
        try:
            return ctypes.wstring_at(pointer) if pointer else ''
        finally:
            if pointer:
                kernel.GlobalUnlock(handle)
    finally:
        user.CloseClipboard()


@dataclass(frozen=True)
class Pair:
    url: str
    token: str
    notebook: str | None = None


def parse_pair(text):
    text = text.replace('\\:', ':').replace('\\/', '/')
    urls, tokens = set(PAIR_URL.findall(text)), set(PAIR_TOKEN.findall(text))
    notebooks = set(PAIR_NOTEBOOK.findall(text))
    urls = {url.rstrip('/') for url in urls}
    if len(urls) != 1 or len(tokens) != 1:
        raise ConnectError('Cần đúng một URL và token trong nội dung Pair của Molab.')
    if len(notebooks) > 1:
        raise ConnectError('Nội dung Pair chỉ được chọn một notebook.')
    return Pair(urls.pop(), tokens.pop(), next(iter(notebooks), None))


def prompt_pair():
    """Read a whole pasted prompt; never execute any pasted shell/instruction text."""
    print('Dán toàn bộ hướng dẫn Pair từ Molab:', flush=True)
    if not sys.stdin.isatty():
        return parse_pair(sys.stdin.read())
    if os.name == 'nt':
        import msvcrt
        print('(Ctrl+V hoặc chuột phải để dán; tự nhận sau khi dán xong. Ctrl+C để thoát.)', flush=True)
        characters, last_input, parsed = [], None, None
        while True:
            if msvcrt.kbhit():
                char = msvcrt.getwch()
                if char in ('\x00', '\xe0'):
                    msvcrt.getwch()                                        
                    continue
                if char in ('\x03', '\x1a'):
                    raise KeyboardInterrupt
                if char == '\x16':
                                                                                      
                    characters.extend(clipboard())
                elif char == '\b':
                    if characters:
                        characters.pop()
                else:
                    characters.append(char)
                last_input = time.monotonic()
                                                                                      
                parsed = None
            elif last_input is not None and time.monotonic() - last_input >= .6:
                try:
                    parsed = parse_pair(''.join(characters))
                except ConnectError:
                    pass
                if parsed is not None:
                    print('Đã nhận URL và token.', flush=True)
                    return parsed
                time.sleep(.05)
            else:
                time.sleep(.02)
    print('Dán xong, nhập KETNOI trên một dòng riêng:', flush=True)
    lines = []
    while True:
        try:
            line = input()
        except EOFError:
            break
        if line.strip() == 'KETNOI':
            break
        lines.append(line)
    return parse_pair('\n'.join(lines))


def select_pair(args, cache):
    if args.pair_file:
        return parse_pair(args.pair_file.read_text(encoding='utf-8-sig'))
    if args.url:
        token = os.environ.get('MARIMO_TOKEN', '')
        if not token:
            raise ConnectError('Thiếu MARIMO_TOKEN trong môi trường.')
        return parse_pair(f'{args.url} --token {token}')
    if getattr(args, 'clipboard', False):
        return parse_pair(clipboard())
    if getattr(args, 'reuse_saved', False) and cache.exists() and os.name == 'nt':
        try:
            return parse_pair(dpapi(cache.read_bytes(), decrypt=True).decode())
        except (ConnectError, UnicodeError):
            pass
    if args.once:
        raise ConnectError('Dùng --clipboard, --pair-file hoặc --reuse-saved khi chạy không tương tác.')
    return prompt_pair()


class Marimo:
    """Execute on the selected notebook, with legacy support for older Pair blocks."""

    def __init__(self, pair, file=None):
        self.pair, self.file = pair, file

    def execute(self, code):
        if self.pair.notebook:
            return self.execute_cli(code)
        headers = {'Authorization': f'Bearer {self.pair.token}'}
        sessions = json_request(self.pair.url + '/api/sessions', headers=headers)
        matches = [key for key, value in sessions.items() if not self.file or
                   self.file in (value.get('path'), value.get('filename'))]
        if len(matches) != 1:
            raise ConnectError('Mở một notebook đang chạy; nếu có nhiều notebook, chọn bằng --file.')
        headers['Marimo-Session-Id'] = matches[0]
        event, data, output = '', [], []
        with request(self.pair.url + '/api/kernel/execute', headers=headers,
                     body={'code': code}, timeout=60) as response:
            for raw in response:
                line = raw.decode('utf-8').rstrip('\r\n')
                if line.startswith('event:'):
                    event = line[6:].strip()
                elif line.startswith('data:'):
                    data.append(line[5:].lstrip())
                elif not line and data:
                    try:
                        payload = json.loads('\n'.join(data))
                    except ValueError:
                        raise ConnectError('Phản hồi marimo không hợp lệ.') from None
                    data = []
                    if event == 'stdout':
                        output.append(payload.get('data', ''))
                    elif event == 'done':
                        if payload.get('success') is not True:
                                                                                                  
                            raise ConnectError('Lệnh GPU thất bại. Xem log cục bộ trên GPU, không gửi token trong chat.')
                        rendered = payload.get('output') or {}
                        if isinstance(rendered, dict) and isinstance(rendered.get('data'), str):
                            output.append(rendered['data'])
                        return ''.join(output)
        raise ConnectError('Luồng marimo kết thúc trước khi lệnh hoàn tất; chưa xác nhận thành công.')

    def execute_cli(self, code):
        command = ['uvx', 'marimo@latest', 'pair', 'execute', '--url', self.pair.url,
                   '--notebook', self.pair.notebook, '--file', '-']
        env = {**os.environ, 'MARIMO_TOKEN': self.pair.token, 'PYTHONIOENCODING': 'utf-8'}
        try:
            result = subprocess.run(command, input=code, env=env, encoding='utf-8',
                                    capture_output=True, timeout=90)
        except FileNotFoundError:
            raise ConnectError('Chưa tìm thấy uvx. Cần cài uv để nối notebook Molab.') from None
        except subprocess.TimeoutExpired:
            raise ConnectError('Molab phản hồi quá lâu; chưa xác nhận kết nối.') from None
        if result.returncode:
            if re.search(r'\b410\b', result.stderr):
                raise SessionEnded('Phiên Molab đã kết thúc. Mở phiên mới rồi sao chép Pair.')
            if re.search(r'\b(?:401|403)\b', result.stderr):
                raise ConnectError('Molab từ chối token của phiên Pair này.')
            raise ConnectError('Lệnh Molab không hoàn tất. Kiểm tra notebook và phiên Pair đang mở.')
        try:
            payload = json.loads(result.stdout)
        except ValueError:
            raise ConnectError('Phản hồi marimo không hợp lệ.') from None
        if payload.get('success') is not True or (payload.get('notebook') or {}).get('id') != self.pair.notebook:
            raise ConnectError('Chưa xác nhận lệnh đã chạy trên đúng notebook Molab.')
        output = payload.get('stdout') or ''
        rendered = payload.get('output')
        if isinstance(rendered, dict) and isinstance(rendered.get('data'), str):
            output += rendered['data']
        return output

    def inspect(self):
                                                                           
        self.execute('import marimo._code_mode as cm; help(cm)')


def app_identity(root):
    session_file = root / 'data/logs/native-user-session.bin'
    if not session_file.exists():
        raise ConnectError('Mở FallGuard và đăng nhập Access Key trước khi kết nối GPU.')
    session = dpapi(session_file.read_bytes(), decrypt=True).decode()
    headers = {'Authorization': f'Bearer {session}', 'X-FallGuard-Client': 'native'}
    try:
        account = json_request(APP + '/api/auth/session', headers=headers)
    except ConnectError:
        raise ConnectError('FallGuard chưa chạy hoặc phiên đăng nhập hết hạn. Mở app và đăng nhập trước.') from None
    account_id = str(uuid.UUID(account['account_id']))
    owner_file = root / 'data/logs/identity-owner.json'
    owner = json.loads(owner_file.read_text()) if owner_file.exists() else {}
    data_root = root if owner.get('account_id') == account_id else root / 'data/accounts' / account_id
    identity = data_root / 'data/logs/gpu-identity.bin'
    port, token = json.loads(dpapi(identity.read_bytes(), decrypt=True))
    if not isinstance(port, int) or not 1024 <= port <= 65535 or len(token) != 43:
        raise ConnectError('Relay tài khoản không hợp lệ.')
    return account_id, port, token, headers


def relay_status(url, token):
    return json_request(url + '/status?' + urllib.parse.urlencode({'token': token}))


def check_relay_url(url):
    p = urllib.parse.urlsplit(url)
    if p.scheme != 'https' or not p.hostname or p.username or p.password or p.query or p.fragment or p.path not in ('', '/'):
        raise ConnectError('Relay public phải là URL HTTPS, không chứa thông tin đăng nhập hay query.')
    return url.rstrip('/')


def hidden_process(command, **kwargs):
    if os.name == 'nt':
        kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
    else:
        kwargs['start_new_session'] = True
    return subprocess.Popen(command, stdin=subprocess.DEVNULL, **kwargs)


def relay_ready(url, token, client=None):
    try:
        relay_status(url, token)
        return
    except ConnectError as local_error:
        try:
            socket.getaddrinfo(urllib.parse.urlsplit(url).hostname, 443)
        except socket.gaierror:
            if client is None:
                raise ConnectError('Máy Windows chưa phân giải được tên miền relay.') from None
        else:
            raise local_error
    code = textwrap.dedent('''
        import aiohttp, ssl
        context = ssl.create_default_context(cadata=CA_DATA)
        if CA_DATA:
            context.verify_flags &= ~ssl.VERIFY_X509_STRICT
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=context),timeout=aiohttp.ClientTimeout(total=5)) as session:
            async with session.get(RELAY_STATUS, params=RELAY_AUTH, allow_redirects=False) as response:
                if response.status == 200 and isinstance((await response.json()).get("cameras"), list):
                    print("FG_RELAY_READY")
    ''').replace('RELAY_STATUS', repr(url + '/status')).replace('RELAY_AUTH', repr({'token': token})).replace('CA_DATA',repr(relay_ca(url)))
    if 'FG_RELAY_READY' not in client.execute(code).splitlines():
        raise ConnectError('GPU chưa truy cập được relay.')


def public_relay(port, token, state, explicit=None, client=None):
    local = relay_status(f'http://127.0.0.1:{port}', token)
    if not isinstance(local.get('cameras'), list):
        raise ConnectError('Relay không phản hồi đúng giao thức FallGuard.')
    saved = state / 'tunnel.json'
    if explicit:
        url = check_relay_url(explicit)
        relay_ready(url, token, client)
        return url
    bridge = read_env_values(ROOT).get('FG_BRIDGE_URL','').rstrip('/')
    session_path = ROOT/'data/logs/native-user-session.bin'
    bridge_host = urllib.parse.urlsplit(bridge).hostname
    bridge_is_public = bridge_host and bridge_host not in {'localhost', '127.0.0.1', '::1'}
    if bridge_is_public and session_path.exists() and os.name == 'nt' and re.fullmatch(r'[0-9a-f-]{36}',state.name):
        account = str(uuid.UUID(state.name))
        url = bridge+'/v1/native/'+account
        status_path = state/'native-transport.json'
        reusable = False
        if status_path.exists():
            prior = json.loads(status_path.read_text())
            if prior.get('port') == port and prior.get('bridge') == bridge:
                try:
                    relay_ready(url,token,client)
                    reusable = True
                except ConnectError:
                    pass
        if not reusable:
            environment = os.environ.copy()
            environment.update(FG_NATIVE_SESSION=dpapi(session_path.read_bytes(),decrypt=True).decode(),FG_NATIVE_RELAY_TOKEN=token)
            status_path.unlink(missing_ok=True)
            with (state/'native-transport.log').open('ab') as log:
                process = hidden_process([sys.executable,'-B','-m','camera.native_tunnel',bridge,str(port),str(status_path)],
                    cwd=ROOT,env=environment,stdout=log,stderr=subprocess.STDOUT)
            deadline = time.monotonic()+25
            while time.monotonic()<deadline:
                if process.poll() is not None: raise ConnectError('Bridge chưa chấp nhận kết nối app.')
                if status_path.exists() and json.loads(status_path.read_text()).get('ready'):
                    relay_ready(url,token,client)
                    print('Đã nối relay app qua Bridge.',flush=True)
                    return url
                time.sleep(.5)
            raise ConnectError('Bridge chưa sẵn sàng cho app sau 25 giây.')
        return url
    if saved.exists():
        previous = json.loads(saved.read_text())
        if previous.get('port') == port:
            try:
                url = check_relay_url(previous['url'])
                relay_ready(url, token, client)
                return url
            except ConnectError:
                pass
    exe = ROOT / ('cloudflared.exe' if os.name == 'nt' else 'cloudflared')
    if not exe.exists():
        raise ConnectError('Thiếu cloudflared; cài connector hoặc truyền --relay-url đã có.')
    log_path = state / f'tunnel-{uuid.uuid4().hex[:8]}.log'
    print('Đang mở tunnel cho relay tài khoản…', flush=True)
    with log_path.open('wb') as log:
        child = hidden_process([str(exe), 'tunnel', '--url', f'http://127.0.0.1:{port}',
                                '--no-autoupdate'], stdout=log, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            log_contents = log_path.read_text(errors='replace')
            if child.poll() is not None:
                if 'provisioning failed with status 429' in log_contents:
                    raise ConnectError('Cloudflare từ chối cấp Quick Tunnel (HTTP 429). Thử lại sau hoặc dùng --relay-url với tunnel đã có.')
                raise ConnectError('cloudflared dừng trước khi tunnel sẵn sàng.')
            matches = TUNNEL_URL.findall(log_contents)
            if matches and 'Registered tunnel connection' in log_contents:
                url = matches[-1]
                try:
                    relay_ready(url, token, client)
                    saved.write_text(json.dumps({'url': url, 'port': port, 'pid': child.pid}), encoding='utf-8')
                    return url
                except ConnectError:
                    pass
            time.sleep(1)
        raise ConnectError('Tunnel chưa sẵn sàng sau 60 giây.')
    except BaseException:
        child.terminate()
        child.wait(timeout=10)
        raise


def runtime_bundle():
    data = BUNDLE.read_bytes()
    if hashlib.sha256(data).hexdigest() != BUNDLE_SHA256:
        raise ConnectError('Gói GPU không khớp SHA256; không tự triển khai bản thử nghiệm.')
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in archive.namelist():
            if name.endswith('.py'):
                compile(archive.read(name), name, 'exec')
    return data


def read_env_values(root):
    values = {}
    env_file = root / '.env'
    if env_file.exists():
        for line in env_file.read_text(encoding='utf-8').splitlines():
            if '=' in line and not line.lstrip().startswith('#'):
                key, value = line.split('=', 1)
                values[key.strip()] = value.strip().strip('"').strip("'")
    for key in ('FALLGUARD_HUB_URL', 'FALLGUARD_HUB_TOKEN'):
        if os.environ.get(key):
            values[key] = os.environ[key].strip()
    return values


def web_hub_config(root):
    values = read_env_values(root)
    hub_url = values.get('FALLGUARD_HUB_URL', '').rstrip('/')
    hub_token = values.get('FALLGUARD_HUB_TOKEN', '')
    if not (hub_url.startswith('https://') or hub_url.startswith('http://127.0.0.1')) or not hub_token:
        raise ConnectError('Thiếu FALLGUARD_HUB_URL hoặc FALLGUARD_HUB_TOKEN trong .env để nối GPU web.')
    web_token = hashlib.sha256(('fallguard:web-gpu:v1:' + hub_token).encode('utf-8')).hexdigest()
    endpoint = hub_url.replace('https://', 'wss://').replace('http://', 'ws://') + '/api/web-gpu-agent'
    return hub_url, hub_token, endpoint, web_token


def web_agent_source():
    if not WEB_AGENT.is_file():
        raise ConnectError('Thiếu cloud/web_gpu_agent.py để kết nối GPU cho web.')
    data = WEB_AGENT.read_bytes()
    compile(data.decode('utf-8'), 'web_gpu_agent.py', 'exec')
    return data


def deploy(client, relay, token, account_id):
    archive = runtime_bundle()
    payload = base64.b64encode(archive).decode()
    config = {'relay': relay, 'token': token, 'account_id': account_id, 'relay_ca':relay_ca(relay),
              'digest': BUNDLE_SHA256}
    script = '''
        import base64, hashlib, io, json, os, subprocess, sys, zipfile
        from pathlib import Path
        config = json.loads(CONFIG_JSON)
        data = base64.b64decode(PAYLOAD)
        if hashlib.sha256(data).hexdigest() != config['digest']:
            raise RuntimeError('GPU bundle checksum mismatch')
        import torch
        if not torch.cuda.is_available():
            raise RuntimeError('CUDA unavailable; refusing CPU fallback')
        base = Path('/marimo/fg-connect') / config['account_id']
        release = base / 'releases' / config['digest']
        release.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for name in archive.namelist():
                target = (release / name).resolve()
                if not target.is_relative_to(release.resolve()):
                    raise ValueError('Invalid bundle entry')
                if not name.endswith('/'):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(archive.read(name))
        config_path = base / 'config.json'
        os.umask(0o077)
        temporary_config = config_path.with_suffix('.tmp')
        temporary_config.write_text(json.dumps(config))
        temporary_config.chmod(0o600)
        temporary_config.replace(config_path)
        pid_file = base / 'supervisor.pid'
        reused = False
        if pid_file.exists():
            pid = int(pid_file.read_text())
            cmdline = Path('/proc') / str(pid) / 'cmdline'
            args = cmdline.read_bytes().split(bytes([0])) if cmdline.exists() else []
            reused = (str(base).encode() in args and
                      any(arg.endswith(b'/gpu_supervisor.py') for arg in args))
        if not reused:
            with (base / 'supervisor.log').open('ab') as log:
                process = subprocess.Popen([sys.executable, '-u', str(release / 'gpu_supervisor.py'), str(base)],
                                           cwd=release, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            if not pid_file.exists():
                pid_file.write_text(str(process.pid))
        print('FG_CONNECT:' + json.dumps({'started': True, 'reused': reused, 'gpu': torch.cuda.get_device_name(0)}))
    '''
    script = textwrap.dedent(script).replace('CONFIG_JSON', repr(json.dumps(config))).replace('PAYLOAD', repr(payload))
    result = client.execute(script)
    if 'FG_CONNECT:' not in result:
        raise ConnectError('GPU chưa xác nhận khởi động; chưa công bố kết nối thành công.')
    print('GPU đã nhận runtime. Đang kiểm tra model và kết nối…', flush=True)


def remote_progress(client, account_id):
    code = f'''from pathlib import Path
import json
p = Path('/marimo/fg-connect') / {account_id!r} / 'status.json'
print('FG_STATUS:' + (p.read_text() if p.exists() else '{{"phase":"starting"}}'))'''
    output = client.execute(code)
    for line in output.splitlines():
        if line.startswith('FG_STATUS:'):
            return json.loads(line[len('FG_STATUS:'):])
    raise ConnectError('GPU không trả trạng thái khởi động.')


def deploy_web(client, endpoint, web_token):
    archive = runtime_bundle()
    agent = web_agent_source()
    source = base64.b64encode(agent).decode()
    bundle_b64 = base64.b64encode(archive).decode()
    release_id = hashlib.sha256(archive + agent).hexdigest()
    release = f'/marimo/fg-connect/web/releases/{release_id}'
    config = {'endpoint': endpoint, 'token': web_token, 'digest': BUNDLE_SHA256, 'release': release}
    launcher = textwrap.dedent('''
        import importlib.metadata, importlib.util, json, os, subprocess, sys, time
        from pathlib import Path

        base = Path(sys.argv[1])
        config = json.loads((base / 'config.json').read_text())
        release = Path(config['release'])
        status_file = base / 'status.json'

        def write_status(phase, **extra):
            tmp = status_file.with_suffix('.tmp')
            tmp.write_text(json.dumps({'phase': phase, 'updated_at': time.time(), **extra}))
            tmp.replace(status_file)

        try:
            import torch
            if not torch.cuda.is_available():
                raise RuntimeError('CUDA unavailable')
            missing = [n for n in ('aiohttp', 'cv2', 'ultralytics', 'numpy') if importlib.util.find_spec(n) is None]
            if 'ultralytics' not in missing:
                ver = importlib.metadata.version('ultralytics').split('.')
                if tuple(int(v) for v in ver[:2]) < (8, 4):
                    missing.append('ultralytics')
            if missing:
                write_status('installing-worker-dependencies')
                pkgs = {'aiohttp': 'aiohttp>=3.11,<4', 'cv2': 'opencv-python-headless>=4.10,<5',
                        'ultralytics': 'ultralytics>=8.4,<9', 'numpy': 'numpy>=1.26,<3'}
                with (base / 'dependencies.log').open('ab') as log:
                    subprocess.run([sys.executable, '-m', 'pip', 'install', *(pkgs[n] for n in missing)],
                                   stdout=log, stderr=subprocess.STDOUT, check=True, timeout=300)
            write_status('restoring-verified-models')
            spec = importlib.util.spec_from_file_location('fg_restore_models', release / 'restore_gpu_models.py')
            models = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(models)
            models.restore(Path('/marimo'))
            env = os.environ.copy()
            env.update(
                FG_WEB_GPU_ENDPOINT=config['endpoint'],
                FG_WEB_GPU_TOKEN=config['token'],
                FG_WEB_MODEL_DIR='/marimo',
                FG_WEB_GPU_STATUS_FILE=str(status_file),
                PYTHONPATH=str(release),
                OMP_NUM_THREADS='2',
                OPENBLAS_NUM_THREADS='2',
            )
            os.chdir(release)
            os.execve(sys.executable, [sys.executable, '-u', str(release / 'web_gpu_agent.py')], env)
        except Exception as exc:
            write_status('error', reason=type(exc).__name__ + '; xem web-gpu-agent.log trên GPU')
            raise
    ''').strip()
    script = '''
        import base64, hashlib, io, json, os, signal, subprocess, sys, time, zipfile
        from pathlib import Path
        config = json.loads(CONFIG_JSON)
        bundle = base64.b64decode(BUNDLE_B64)
        if hashlib.sha256(bundle).hexdigest() != config['digest']:
            raise RuntimeError('GPU bundle checksum mismatch')
        import torch
        if not torch.cuda.is_available():
            raise RuntimeError('CUDA unavailable; refusing CPU fallback')
        base = Path('/marimo/fg-connect/web')
        base.mkdir(parents=True, exist_ok=True)
        release = Path(config['release'])
        release.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
            for name in archive.namelist():
                target = (release / name).resolve()
                if not target.is_relative_to(release.resolve()):
                    raise ValueError('Invalid bundle entry')
                if not name.endswith('/'):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(archive.read(name))
        agent_path = release / 'web_gpu_agent.py'
        agent_path.write_bytes(base64.b64decode(SOURCE_B64))
        launcher_path = base / 'launch_web_gpu.py'
        launcher_path.write_text(LAUNCHER_CODE)
        config_path = base / 'config.json'
        os.umask(0o077)
        tmp_cfg = config_path.with_suffix('.tmp')
        tmp_cfg.write_text(json.dumps(config))
        tmp_cfg.chmod(0o600)
        tmp_cfg.replace(config_path)
        status_file = base / 'status.json'
        existing_status = {}
        if status_file.exists():
            try:
                existing_status = json.loads(status_file.read_text())
            except ValueError:
                existing_status = {}
        reused = False
        pid_out = None
        running = []
        for proc in Path('/proc').iterdir():
            if not proc.name.isdigit():
                continue
            try:
                args = (proc / 'cmdline').read_bytes().split(bytes([0]))
                if not any(arg.startswith(str(base).encode() + b'/') and
                           arg.endswith((b'/web_gpu_agent.py', b'/launch_web_gpu.py')) for arg in args):
                    continue
                env_items = dict(item.split(b'=', 1) for item in (proc / 'environ').read_bytes().split(bytes([0])) if b'=' in item)
                same = (
                    env_items.get(b'PYTHONPATH', b'').decode('utf-8', 'ignore') == config['release']
                    and env_items.get(b'FG_WEB_GPU_ENDPOINT', b'').decode('utf-8', 'ignore') == config['endpoint']
                    and env_items.get(b'FG_WEB_GPU_TOKEN', b'').decode('utf-8', 'ignore') == config['token']
                )
                if same and existing_status.get('phase') == 'connected' and not reused:
                    reused = True
                    pid_out = int(proc.name)
                else:
                    os.kill(int(proc.name), signal.SIGTERM)
                    running.append(proc)
            except (FileNotFoundError, PermissionError, ProcessLookupError):
                continue
        deadline = time.monotonic() + 10
        for proc in running:
            while proc.exists() and time.monotonic() < deadline:
                try:
                    if (proc / 'stat').read_text().split(') ', 1)[1].startswith('Z'):
                        break
                except FileNotFoundError:
                    break
                time.sleep(0.2)
        if not reused:
            status_file.unlink(missing_ok=True)
            with (base / 'web-gpu-agent.log').open('ab') as log:
                process = subprocess.Popen(
                    [sys.executable, '-u', str(launcher_path), str(base)],
                    cwd=base,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            pid_out = process.pid
        (base / 'web-gpu-agent.pid').write_text(str(pid_out))
        print('FG_WEB_CONNECT:' + json.dumps({'started': True, 'reused': reused, 'pid': pid_out}))
    '''
    script = (textwrap.dedent(script)
              .replace('CONFIG_JSON', repr(json.dumps(config)))
              .replace('BUNDLE_B64', repr(bundle_b64))
              .replace('SOURCE_B64', repr(source))
              .replace('LAUNCHER_CODE', repr(launcher)))
    result = client.execute(script)
    if 'FG_WEB_CONNECT:' not in result:
        raise ConnectError('GPU web agent chưa xác nhận khởi động.')
    print('Đang kết nối GPU với website FallGuard…', flush=True)


def remote_web_progress(client):
    code = '''from pathlib import Path
import json
p = Path('/marimo/fg-connect/web/status.json')
print('FG_WEB_STATUS:' + (p.read_text() if p.exists() else '{"phase":"starting"}'))'''
    output = client.execute(code)
    for line in output.splitlines():
        if line.startswith('FG_WEB_STATUS:'):
            return json.loads(line[len('FG_WEB_STATUS:'):])
    raise ConnectError('GPU web agent không trả trạng thái.')


def verify_web_connection(client, hub_url, hub_token, timeout):
    deadline = time.monotonic() + min(timeout, 300)
    last_phase = None
    headers = {'Authorization': f'Bearer {hub_token}'}
    while time.monotonic() < deadline:
        progress = remote_web_progress(client)
        phase = progress.get('phase', 'starting')
        if phase != last_phase:
            print('GPU Web: ' + phase, flush=True)
            last_phase = phase
        if phase == 'error':
            raise ConnectError('GPU web không kết nối được: ' + progress.get('reason', 'xem web-gpu-agent.log trên GPU'))
        worker = json_request(hub_url + '/api/web-gpu-status', headers=headers)
        if phase == 'connected' and worker.get('connected') is True:
            return worker
        time.sleep(2)
    raise ConnectError('Hết thời gian chờ GPU web kết nối tới website FallGuard.')


def enable_app_ai(headers):
    json_request(APP + '/api/cloud-toggle', headers=headers, body={'enabled': True})
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        status = json_request(APP + '/api/cloud-status', headers=headers)
        if status.get('enabled') is True and (not status.get('cameras') or status.get('active') is True):
            return status
        if status.get('enabled') is True:
            time.sleep(1)
        else:
            break
    return json_request(APP + '/api/cloud-status', headers=headers)


def verify_connection(relay, token, client, account_id, timeout):
    deadline, last_phase = time.monotonic() + timeout, None
    while time.monotonic() < deadline:
        state = relay_status(relay, token)
        progress = remote_progress(client, account_id)
        phase = progress.get('phase', 'starting')
        if phase != last_phase:
            print('GPU: ' + phase, flush=True)
            last_phase = phase
        if phase == 'error':
            raise ConnectError('GPU không khởi động được: ' + progress.get('reason', 'xem supervisor.log trên GPU'))
        connected = state.get('connected') is True
                                                                                          
        if phase == 'worker-running' and connected and (
            not state.get('enabled') or state.get('active') is True or not state.get('cameras')
        ):
            if not state.get('cameras'):
                print('GPU đã sẵn sàng. Thêm camera trong FallGuard để bắt đầu nhận hình.', flush=True)
            return state
        time.sleep(3)
    raise ConnectError('Hết thời gian chờ hình GPU. Worker vẫn chạy; chưa xác nhận AI online.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pair-file', type=Path, help='File chứa nội dung Pair vừa sao chép')
    parser.add_argument('--url', help='URL Molab; token đọc từ MARIMO_TOKEN')
    parser.add_argument('--file', help='Chọn notebook khi mở nhiều notebook')
    parser.add_argument('--clipboard', action='store_true', help='Đọc toàn bộ Pair từ clipboard')
    parser.add_argument('--reuse-saved', action='store_true', help='Dùng lại phiên đã lưu bằng Windows DPAPI')
    parser.add_argument('--relay-url', help='Dùng tunnel HTTPS có sẵn')
    parser.add_argument('--once', action='store_true', help='Không chờ clipboard nếu chưa có Pair')
    parser.add_argument('--timeout', type=int, default=600, help='Thời gian tải model/kiểm tra GPU')
    parser.add_argument('--no-web', action='store_true', help='Chỉ nối app Windows, bỏ qua GPU web')
    parser.add_argument('--no-auto-ai', action='store_true', help='Giữ nguyên nút Bật/Dừng AI thay vì tự bật')
    args = parser.parse_args(argv)
    runtime_bundle()                                                
    web_cfg = None if args.no_web else web_hub_config(ROOT)
    if not args.no_web:
        web_agent_source()
    app_error = None
    try:
        identity = app_identity(ROOT)
    except ConnectError as exc:
        if args.no_web:
            raise
        identity = None
        app_error = str(exc)
    if identity is not None:
        account_id, port, token, headers = identity
        state = ROOT / 'data/logs/gpu-connect' / account_id
    else:
        account_id = port = token = headers = None
        state = ROOT / 'data/logs/gpu-connect/web-only'
    state.mkdir(parents=True, exist_ok=True)
    cache = state / 'pair.bin'
    pair = select_pair(args, cache)
    client = Marimo(pair, args.file)
    while True:
        try:
            client.inspect()
            break
        except SessionEnded:
            if args.once or args.url or args.pair_file:
                raise
            print('Phiên cũ đã kết thúc. Dán hướng dẫn Pair của phiên mới nhé.', flush=True)
            pair = prompt_pair()
            client = Marimo(pair, args.file)
    client.execute('import marimo as mo; mo.status.toast("FallGuard đã tới! Đang nối GPU cho web & app 🚀")')
    if os.name == 'nt':
        temporary = cache.with_suffix('.tmp')
        notebook = f'\nNotebook: {pair.notebook}' if pair.notebook else ''
        temporary.write_bytes(dpapi(f'{pair.url} --token {pair.token}{notebook}'.encode(), decrypt=False))
        temporary.replace(cache)
    app = {}
    relay = None
    if identity is not None:
        try:
            relay = public_relay(port, token, state, args.relay_url, client)
            deploy(client, relay, token, account_id)
            verified = verify_connection(f'http://127.0.0.1:{port}', token, client, account_id, args.timeout)
            app = (json_request(APP + '/api/cloud-status', headers=headers)
                   if args.no_auto_ai else enable_app_ai(headers))
            if verified.get('connected') and not app.get('connected'):
                raise ConnectError('GPU kết nối relay nhưng app chưa nhận trạng thái; kiểm tra tài khoản đang mở.')
        except (ConnectError, OSError) as exc:
            if web_cfg is None:
                raise
            app_error = str(exc) if isinstance(exc, ConnectError) else type(exc).__name__
            print(f'Windows: {app_error} Đang tiếp tục nối GPU cho web.', flush=True)
    web_connected = False
    if web_cfg is not None:
        hub_url, hub_token, web_endpoint, web_token = web_cfg
        deploy_web(client, web_endpoint, web_token)
        web_state = verify_web_connection(client, hub_url, hub_token, args.timeout)
        web_connected = bool(web_state.get('connected'))
    report = {'notebook_url': pair.url, 'relay_url': relay, 'account_id': account_id,
              'runtime_sha256': BUNDLE_SHA256, 'connected': app.get('connected', False),
              'active': app.get('active', False), 'enabled': app.get('enabled', False),
              'web_connected': web_connected, 'checked_at': time.time()}
    (state / 'connection.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    if web_connected:
        print('Đã nối GPU cho website FallGuard.', flush=True)
    if app_error:
        print(f'Windows chưa kết nối GPU: {app_error}', flush=True)
        return int(identity is not None)
    print('Đã nối GPU cho FallGuard Windows.', flush=True)
    return 0


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print('\nĐã dừng kết nối tự động.')
        raise SystemExit(130)
    except (ConnectError, OSError, ValueError, KeyError) as exc:
                                                                                          
        print(str(exc) if isinstance(exc, ConnectError) else f'Không hoàn tất: {type(exc).__name__}.', file=sys.stderr)
        raise SystemExit(1)
