"""Tự dò camera (khi mất hình hoặc lúc khởi động) và chạy các camera phụ chỉ để hiển thị.

main.py dùng trực tiếp:
  * startup_discovery(settings)  -> dò ngay lúc khởi động nếu IP hiện tại chết
  * CameraRecovery               -> dò lại trong nền khi luồng chính mất hình
  * SecondaryCameraManager       -> các camera phụ chạy song song, hiện cột bên phải
  * SwitchableReader             -> reader của camera chính, đổi được nguồn giữa chừng

Không bao giờ in mật khẩu ra console.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import ipaddress
import os
import re
import sys
import threading
import time
from typing import Any
from urllib.parse import quote, urlsplit

from config import ROOT, Settings
from camera import discovery
from camera.rtsp_reader import LatestFrameReader

DEFAULT_ENV_PATH = ROOT / ".env"
MAX_SECONDARIES = 3
TILE_FRESH_SECONDS = 3.0

_IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")


                                                                               

def read_env(path: Path = DEFAULT_ENV_PATH) -> dict[str, str]:
    """Đọc .env thành dict; không đặt biến môi trường, không in giá trị."""
    from dotenv import dotenv_values

    if not path.is_file():
        return {}
    return {key: value for key, value in dotenv_values(path).items() if value is not None}


def merged_env(path: Path = DEFAULT_ENV_PATH) -> dict[str, str]:
    """Biến môi trường thắng .env, nhất quán với config.py."""
    return {**read_env(path), **{k: v for k, v in os.environ.items() if v}}


def parse_host_list(value: str) -> list[str]:
    """Danh sách host từ 'a, b;c' — giữ thứ tự, bỏ trùng."""
    hosts: list[str] = []
    for chunk in value.replace(";", ",").replace(" ", ",").split(","):
        host = chunk.strip()
        if host and host not in hosts:
            hosts.append(host)
    return hosts


def write_env(updates: dict[str, str], path: Path = DEFAULT_ENV_PATH) -> None:
    """Cập nhật vài khóa trong .env, giữ nguyên mọi dòng khác (kể cả mật khẩu)."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    pending = dict(updates)
    for index, line in enumerate(lines):
        stripped = line.strip()
        if "=" not in stripped or stripped.startswith("#"):
            continue
        key = stripped.split("=", 1)[0].strip()
        if key in pending:
            lines[index] = f"{key}={pending.pop(key)}"
    for key, value in pending.items():
        lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


                                                                               

def source_host(source: str) -> str:
    """Host của URL RTSP hoặc đường dẫn file (file -> chuỗi rỗng)."""
    if not source.lower().startswith(("rtsp://", "http://", "https://")):
        return ""
    return (urlsplit(source).hostname or "").strip()


def source_port(source: str) -> int:
    port = urlsplit(source).port
    return port if port is not None else 554


def host_source(
    host: str, port: int, user: str, password: str, *, channel: int = 1, subtype: int = 1
) -> str:
    """URL RTSP chuẩn Dahua/IMOU cho một host."""
    return (
        f"rtsp://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"
        f"/cam/realmonitor?channel={channel}&subtype={subtype}"
    )


def secondary_settings(settings: Settings, source: str) -> Settings:
    """Camera phụ: luồng phụ, timeout ngắn để không tranh CPU với camera chính."""
    return replace(
        settings,
        source=source,
        is_file=False,
        open_timeout_ms=min(settings.open_timeout_ms, 3000),
        read_timeout_ms=min(settings.read_timeout_ms, 2000),
        reconnect_seconds=max(settings.reconnect_seconds, 3.0),
    )


def secondary_specs(
    settings: Settings, hosts: list[str], creds: tuple[str, str, int]
) -> list[tuple[Settings, str]]:
    """(Settings, nhãn) cho từng camera phụ; caller phải loại host camera chính trước."""
    user, password, port = creds
    specs: list[tuple[Settings, str]] = []
    for index, host in enumerate(hosts[:MAX_SECONDARIES], 1):
        source = host_source(host, port, user, password, channel=1, subtype=1)
        specs.append((secondary_settings(settings, source), f"PHU-{index} {host}"))
    return specs


def credentials(
    env: dict[str, str] | None = None, *, path: Path = DEFAULT_ENV_PATH
) -> tuple[str, str, int, int, int] | None:
    """(user, password, port, channel, subtype); None nếu chưa có mật khẩu."""
    env = merged_env(path) if env is None else env
    password = (env.get("CAMERA_PASSWORD") or "").strip()
    if not password:
        return None
    user = (env.get("CAMERA_USER") or "admin").strip()
    try:
        port = int(env.get("CAMERA_PORT") or 554)
        channel = int(env.get("CAMERA_CHANNEL") or 1)
        subtype = int(env.get("CAMERA_SUBTYPE") or 1)
    except ValueError:
        port, channel, subtype = 554, 1, 1
    return user, password, port, channel, subtype


def scan_network(env: dict[str, str]) -> ipaddress.IPv4Network:
    hint = (env.get("CAMERA_SCAN_RANGE") or "").strip()
    if hint:
        return ipaddress.ip_network(hint, strict=False)
    return discovery.local_network()


def scan_enabled(env: dict[str, str]) -> bool:
    return (env.get("CAMERA_AUTO_SCAN") or "1").strip().lower() not in ("0", "false", "no", "off")


def max_secondaries(env: dict[str, str]) -> int:
    try:
        value = int(env.get("CAMERA_SECONDARY_MAX") or 2)
    except ValueError:
        value = 2
    return max(0, min(value, MAX_SECONDARIES))


def grace_seconds(env: dict[str, str]) -> float:
    try:
        return max(1.0, float(env.get("CAMERA_SCAN_GRACE") or 10))
    except ValueError:
        return 10.0


                                                                               

class SwitchableReader:
    """Bọc LatestFrameReader cho phép đổi nguồn giữa chừng mà không đổi tham chiếu."""

    def __init__(self, settings: Settings, *, loop_video: bool = False) -> None:
        self._settings = settings
        self._loop_video = loop_video
        self._reader = LatestFrameReader(settings, loop_video=loop_video)
        self._lock = threading.Lock()

    @property
    def settings(self) -> Settings:
        return self._settings

    def start(self) -> None:
        self._reader.start()

    def stop(self, timeout: float | None = 3.0) -> None:
        self._reader.stop(timeout=timeout)

    def snapshot(self):
        return self._reader.snapshot()

    def acknowledge(self, sequence) -> None:
        self._reader.acknowledge(sequence)

    def swap(self, settings: Settings) -> None:
        """Đổi sang nguồn mới; reader cũ được dừng trong thread riêng để không chặn vòng lặp."""
        with self._lock:
            old = self._reader
            self._reader = LatestFrameReader(settings, loop_video=self._loop_video)
            self._settings = settings
            self._reader.start()

        def _stop_old() -> None:
            try:
                old.stop(timeout=5.0)
            except Exception:
                pass

        threading.Thread(target=_stop_old, name="reader-swap", daemon=True).start()


                                                                                  

class SecondaryCameraManager:
    """Chạy nhiều LatestFrameReader song song, mỗi camera một ô nhỏ trong preview."""

    def __init__(self) -> None:
        self._readers: list[LatestFrameReader] = []
        self._labels: list[str] = []
        self._stamps: list[list[float]] = []

    def start(self, specs: list[tuple[Settings, str]]) -> None:
        self.stop()
        for settings, label in specs[:MAX_SECONDARIES]:
            reader = LatestFrameReader(settings)
            reader.start()
            self._readers.append(reader)
            self._labels.append(label)
            self._stamps.append([])

    def swap(self, specs: list[tuple[Settings, str]]) -> None:
        self.start(specs)

    def stop(self, timeout: float | None = 3.0) -> None:
        for reader in self._readers:
            try:
                reader.stop(timeout=timeout)
            except Exception:
                pass
        self._readers.clear()
        self._labels.clear()
        self._stamps.clear()

    def __len__(self) -> int:
        return len(self._readers)

    def tiles(self) -> list[tuple[Any, str]]:
        """[(ảnh hoặc None, nhãn)] cho từng camera phụ, đúng thứ tự khi start."""
        now = time.perf_counter()
        tiles: list[tuple[Any, str]] = []
        for index, reader in enumerate(self._readers):
            packet = reader.snapshot().frame
            if packet is not None:
                stamps = self._stamps[index]
                stamps.append(packet.received_at)
                cutoff = now - 4.0
                while stamps and stamps[0] < cutoff:
                    stamps.pop(0)
            fresh = packet is not None and (now - packet.received_at) <= TILE_FRESH_SECONDS
            if not fresh:
                tiles.append((None, f"{self._labels[index]} MAT HINH"))
                continue
            stamps = self._stamps[index]
            span = stamps[-1] - stamps[0] if len(stamps) > 1 else 0.0
            fps = (len(stamps) - 1) / span if span > 0.5 else 0.0
            tiles.append((packet.image, f"{self._labels[index]} {fps:.0f}fps"))
        return tiles


def startup_secondaries(
    settings: Settings, *, env_path: Path = DEFAULT_ENV_PATH, limit: int | None = None
) -> list[tuple[Settings, str]]:
    """Camera phụ liệt kê sẵn trong .env (CAMERA_SECONDARY)."""
    env = merged_env(env_path)
    hosts = parse_host_list(env.get("CAMERA_SECONDARY") or "")
    main_host = source_host(settings.source)
    hosts = [host for host in hosts if host != main_host]
    if limit is not None:
        hosts = hosts[:limit]
    creds = credentials(env)
    if not hosts or creds is None:
        return []
    user, password, port = creds[0], creds[1], creds[2]
    return secondary_specs(settings, hosts, (user, password, port))


                                                                            

def _ask_text(prompt: str, default: str) -> str:
    try:
        answer = input(f"  {prompt}: ").strip()
    except (EOFError, KeyboardInterrupt):
        answer = ""
    return answer or default


def _ask_index(prompt: str, limit: int, default: int) -> int:
    answer = _ask_text(f"{prompt} [1-{limit}, mặc định {default}]", "")
    return int(answer) if answer.isdigit() and 1 <= int(answer) <= limit else default


@dataclass(frozen=True)
class Choice:
    main: discovery.CameraCandidate
    extras: tuple[str, ...]


def choose_camera(
    verified: list[discovery.CameraCandidate],
    *,
    allow_prompt: bool = True,
    max_extra: int = 2,
    limit: set[str] | None = None,
) -> Choice:
    """Chọn camera chính + camera phụ. Không tương tác được thì chọn theo thứ tự ưu tiên."""
    pool = [cand for cand in verified if limit is None or cand.host in limit] or verified
    interactive = allow_prompt and sys.stdin is not None and sys.stdin.isatty()
    if len(pool) == 1 or not interactive:
        chosen = pool[0]
        extras = tuple(c.host for c in pool if c.host != chosen.host)[:max_extra]
        return Choice(chosen, extras)

    print("  Camera tìm thấy:")
    for index, cand in enumerate(pool, 1):
        brand = f" [{cand.brand}]" if cand.brand else ""
        print(f"    ({index}) {cand.host}:{cand.rtsp_port}{brand} "
              f"{cand.width}x{cand.height}@{cand.fps:.1f}")
    chosen = pool[_ask_index("Camera CHÍNH", len(pool), 1) - 1]
    remaining = [cand for cand in pool if cand.host != chosen.host]
    if not remaining or max_extra == 0:
        return Choice(chosen, ())

    print(f"  Còn {len(remaining)} camera có thể chạy song song (chỉ hiển thị, không chạy AI).")
    answer = _ask_text(
        f"Camera PHỤ: số thứ tự cách nhau dấu phẩy, 'a' = lấy tối đa {max_extra}, "
        f"Enter = không", "")
    picked: list[str] = []
    if answer.strip().lower() == "a":
        picked = [cand.host for cand in remaining[:max_extra]]
    elif answer.strip():
        for token in answer.replace(";", ",").split(","):
            token = token.strip()
            if token.isdigit() and 1 <= int(token) <= len(pool):
                host = pool[int(token) - 1].host
                if host != chosen.host and host not in picked:
                    picked.append(host)
    return Choice(chosen, tuple(picked[:max_extra]))


                                                                               

def _run_scan(env: dict[str, str], *, allow_prompt: bool) -> discovery.DiscoveryReport | None:
    creds = credentials(env)
    if creds is None:
        print("  [tự dò camera] thiếu CAMERA_PASSWORD trong .env — không xác minh được thiết bị.",
              file=sys.stderr)
        return None
    user, password, port, channel, subtype = creds
    transport = (env.get("RTSP_TRANSPORT") or "tcp").strip().lower()
    if transport not in ("tcp", "udp"):
        transport = "tcp"
    use_onvif = (env.get("CAMERA_SCAN_ONVIF") or "1").strip().lower() not in ("0", "false", "no", "off")
    network = scan_network(env)
    print(f"  [tự dò camera] quét {network} (ONVIF {'bật' if use_onvif else 'tắt'}) ...")
    report = discovery.discover(
        (user, password, channel, subtype), network=network, transport=transport, use_onvif=use_onvif
    )
    print(f"  [tự dò camera] ONVIF: {report.onvif_found} thiết bị; "
          f"cổng RTSP mở: {len(report.candidates)}; xác minh được hình: {len(report.verified)}")
    for index, cand in enumerate(report.candidates, 1):
        brand = f" [{cand.brand}]" if cand.brand else ""
        if cand.verified:
            print(f"    ({index}) {cand.host}:{cand.rtsp_port}{brand} — RTSP OK "
                  f"{cand.width}x{cand.height}@{cand.fps:.1f}")
        else:
            print(f"    ({index}) {cand.host}:{cand.rtsp_port} — cổng mở, sai đăng nhập/đường dẫn.")
    return report


def _apply_choice(
    settings: Settings, env: dict[str, str], report: discovery.DiscoveryReport,
    *, allow_prompt: bool, env_path: Path,
) -> tuple[Settings, list[tuple[Settings, str]]] | None:
    creds = credentials(env)
    if creds is None:
        return None
    user, password, port = creds[0], creds[1], creds[2]
    max_extra = max_secondaries(env)
    legit = {cand.host for cand in report.candidates}
    choice = choose_camera(report.verified, allow_prompt=allow_prompt, max_extra=max_extra,
                           limit=legit)
    new_main = replace(settings, source=choice.main.verified_url or settings.source, is_file=False)
    extras = [host for host in choice.extras if host != choice.main.host][:max_extra]
    specs = secondary_specs(new_main, extras, (user, password, port))
    try:
        write_env({"CAMERA_HOST": choice.main.host, "CAMERA_SECONDARY": ",".join(extras)}, env_path)
        print(f"  [tự dò camera] đã lưu .env: CAMERA_HOST={choice.main.host}"
              + (f", CAMERA_SECONDARY={','.join(extras)}" if extras else ""))
    except OSError as exc:
        print(f"  [tự dò camera] không ghi được .env ({exc}); dùng cấu hình mới cho phiên này.",
              file=sys.stderr)
    brand = f" [{choice.main.brand}]" if choice.main.brand else ""
    print(f"  [tự dò camera] camera chính: {choice.main.host}:{choice.main.rtsp_port}{brand}"
          + (f"; camera phụ: {', '.join(extras)}" if extras else ""))
    return new_main, specs


def startup_discovery(
    settings: Settings,
    *,
    env_path: Path = DEFAULT_ENV_PATH,
    allow_prompt: bool = True,
    probe_timeout: float = 1.2,
) -> tuple[Settings, list[tuple[Settings, str]]]:
    """Nếu nguồn hiện tại không kết nối được thì dò LAN ngay trước khi chạy AI.

    Trả về (settings chính, danh sách camera phụ). Lỗi dò không làm app dừng:
    khi đó trả nguyên cấu hình cũ và để CameraRecovery thử lại trong lúc chạy.
    """
    env = merged_env(env_path)
    secondaries = startup_secondaries(settings, env_path=env_path)
    if settings.is_file or not scan_enabled(env):
        return settings, secondaries

    host = source_host(settings.source)
    if not host:
        return settings, secondaries
    print(f"  [tự dò camera] kiểm tra camera hiện tại {host}:{source_port(settings.source)} ...")
    if discovery.tcp_open(host, source_port(settings.source), timeout=probe_timeout):
        print("  [tự dò camera] camera hiện tại còn kết nối được.")
        return settings, secondaries

    print("  [tự dò camera] không kết nối được camera hiện tại — quét LAN.")
    report = _run_scan(env, allow_prompt=allow_prompt)
    if report is None or not report.verified:
        print("  [tự dò camera] không tìm được camera thay thế; vẫn chạy và sẽ thử lại sau.",
              file=sys.stderr)
        return settings, secondaries
    applied = _apply_choice(settings, env, report, allow_prompt=allow_prompt, env_path=env_path)
    if applied is None:
        return settings, secondaries
    return applied


                                                                                 

@dataclass(frozen=True)
class RecoveryOutcome:
    main: Settings
    secondaries: tuple[tuple[Settings, str], ...]
    host: str


class CameraRecovery:
    """Mất hình quá grace_seconds -> quét LAN trong nền -> main.py nhận kết quả qua poll()."""

    def __init__(
        self,
        settings: Settings,
        *,
        grace: float | None = None,
        cooldown_seconds: float = 90.0,
        max_extra: int | None = None,
        env_path: Path = DEFAULT_ENV_PATH,
        allow_prompt: bool = False,
    ) -> None:
        env = merged_env(env_path)
        self.settings = settings
        self.grace_seconds = grace if grace is not None else grace_seconds(env)
        self.cooldown_seconds = cooldown_seconds
        self.max_extra = max_extra if max_extra is not None else max_secondaries(env)
        self.env_path = env_path
        self.allow_prompt = allow_prompt
        self._last_fresh = time.perf_counter()
        self._last_scan = -cooldown_seconds
        self._thread: threading.Thread | None = None
        self._outcome: RecoveryOutcome | None = None
        self._lock = threading.Lock()

    def mark_fresh(self) -> None:
        self._last_fresh = time.perf_counter()

    def should_trigger(self, now: float | None = None) -> bool:
        now = time.perf_counter() if now is None else now
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            return (now - self._last_fresh >= self.grace_seconds
                    and now - self._last_scan >= self.cooldown_seconds)

    def begin_scan(self) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._last_scan = time.perf_counter()
            self._thread = threading.Thread(target=self._worker, name="camera-recovery", daemon=True)
            self._thread.start()
            return True

    def poll(self) -> RecoveryOutcome | None:
        with self._lock:
            outcome, self._outcome = self._outcome, None
            return outcome

    def scanning(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def _worker(self) -> None:
        try:
            outcome = self._rescan()
        except Exception as exc:                                
            print(f"  [tự dò camera] lỗi: {type(exc).__name__}: {exc}", file=sys.stderr)
            outcome = None
        if outcome is not None:
            with self._lock:
                self._outcome = outcome
            self._last_fresh = time.perf_counter()

    def _rescan(self) -> RecoveryOutcome | None:
        env = merged_env(self.env_path)
        if not scan_enabled(env):
            return None
        report = _run_scan(env, allow_prompt=self.allow_prompt)
        if report is None or not report.verified:
            print("  [tự dò camera] không xác minh được luồng nào — giữ camera cũ, sẽ thử lại.",
                  file=sys.stderr)
            return None
        applied = _apply_choice(self.settings, env, report, allow_prompt=self.allow_prompt,
                                env_path=self.env_path)
        if applied is None:
            return None
        new_main, specs = applied
        return RecoveryOutcome(main=new_main, secondaries=tuple(specs),
                               host=source_host(new_main.source))
