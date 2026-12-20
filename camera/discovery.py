"""Tự dò camera RTSP/ONVIF trong mạng LAN, chỉ dùng thư viện chuẩn + OpenCV khi xác minh.

Không in thông tin đăng nhập ra console. Mọi URL xác minh chỉ tồn tại trong bộ nhớ.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import ipaddress
import re
import socket
import time
from urllib.parse import quote

RTSP_PORTS_DEFAULT = (554, 8554)
ONVIF_PORT = 8899
ONVIF_MULTICAST = ("239.255.255.250", 3702)
SCAN_TIMEOUT = 0.4
ONVIF_TIMEOUT = 2.0

                                                                          
                                                  
BRAND_PATHS: tuple[tuple[str, str], ...] = (
    ("Dahua/IMOU", "/cam/realmonitor?channel={channel}&subtype={subtype}"),
    ("Hikvision", "/Streaming/Channels/{channel}{subtype_plus1}"),
    ("TP-Link/VIGI", "/stream{channel}"),
    ("Reolink", "/h264Preview_0{channel}_{sub_or_main}"),
    ("Uniview/Tiandy", "/unicast/c{channel}/s{subtype_plus1}/live"),
)

                                                                             
                                                              
_WS_DISCOVERY_PROBE = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<SOAP-ENV:Envelope xmlns:SOAP-ENV="http://www.w3.org/2003/05/soap-envelope"'
    ' xmlns:dn="http://www.onvif.org/ver10/network/wsdl">'
    "<SOAP-ENV:Body><dn:Probe><dn:Types>dn:NetworkVideoTransmitter</dn:Types>"
    "<dn:Scopes /></dn:Probe></SOAP-ENV:Body></SOAP-ENV:Envelope>"
).encode("utf-8")

_IP_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")


@dataclass(frozen=True)
class CameraCandidate:
    host: str
    rtsp_port: int | None = None
    onvif_port: int | None = None
    brand: str | None = None
                                                                                        
    verified_url: str | None = field(default=None, repr=False)
    frames: int = 0
    width: int = 0
    height: int = 0
    fps: float = 0.0

    @property
    def verified(self) -> bool:
        return self.verified_url is not None and self.frames > 0


def local_network(prefix: int = 24) -> ipaddress.IPv4Network:
    """Mạng của card đang có đường mặc định; không gửi gói nào ra ngoài (UDP connect)."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        own_ip = probe.getsockname()[0]
    except OSError:
        own_ip = socket.gethostbyname(socket.gethostname())
    finally:
        probe.close()
    return ipaddress.ip_network(f"{own_ip}/{prefix}", strict=False)


def tcp_open(host: str, port: int, timeout: float = SCAN_TIMEOUT) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        try:
            return sock.connect_ex((host, port)) == 0
        except OSError:
            return False


def scan_rtsp_hosts(
    network: ipaddress.IPv4Network,
    ports: tuple[int, ...] = RTSP_PORTS_DEFAULT,
    timeout: float = SCAN_TIMEOUT,
    workers: int = 128,
) -> dict[str, int]:
    """Trả về {host: cổng RTSP đầu tiên mở} trong dải mạng."""
    hosts = [str(h) for h in network.hosts()]
    results: dict[str, int] = {}

    def check(item: tuple[str, int]) -> tuple[str, int] | None:
        host, port = item
        return (host, port) if tcp_open(host, port, timeout) else None

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for found in pool.map(check, ((h, p) for h in hosts for p in ports)):
            if found is None:
                continue
            host, port = found
            if host not in results or port < results[host]:
                results[host] = port
    return results


def onvif_devices(timeout: float = ONVIF_TIMEOUT) -> list[tuple[str, int]]:
    """WS-Discovery đa táng; không nhận được reply chỉ có nghĩa là không thấy, không phải không có camera."""
    replies: list[tuple[str, int]] = []
    seen: set[str] = set()
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.settimeout(timeout)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            try:
                ttl = sock.getsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL)
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 4)
            except OSError:
                ttl = None
            try:
                sock.bind(("", ONVIF_PORT))                                              
            except OSError:
                sock.bind(("", 0))
            sock.sendto(_WS_DISCOVERY_PROBE, ONVIF_MULTICAST)
            deadline = time.perf_counter() + timeout
            while True:
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    break
                sock.settimeout(remaining)
                try:
                    data, _ = sock.recvfrom(65535)
                except (socket.timeout, ConnectionResetError, OSError):
                    break
                for ip in _IP_RE.findall(data.decode("utf-8", "replace")):
                    if ip in seen:
                        continue
                    seen.add(ip)
                    replies.append((ip, ONVIF_PORT))
        finally:
            sock.close()
    except OSError:
        return []
    return replies


def rtsp_url(
    host: str, port: int, user: str, password: str, channel: int = 1, subtype: int = 1
) -> str:
    """Đường dẫn Dahua/IMOU, nhất quán với config.py."""
    return (
        f"rtsp://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"
        f"/cam/realmonitor?channel={channel}&subtype={subtype}"
    )


def brand_urls(
    host: str, port: int, user: str, password: str, channel: int = 1, subtype: int = 1
) -> list[tuple[str, str]]:
    """Danh sách (hãng, URL) theo các đường dẫn chuẩn; giữ thứ tự BRAND_PATHS."""
    urls: list[tuple[str, str]] = []
    for brand, path in BRAND_PATHS:
        filled = (
            path
            .replace("{channel}", str(channel))
            .replace("{subtype}", str(subtype))
            .replace("{subtype_plus1}", str(subtype + 1))
            .replace("{sub_or_main}", "sub" if subtype else "main")
        )
        urls.append((
            brand,
            f"rtsp://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}{filled}",
        ))
    return urls


def verify_rtsp(url: str, *, transport: str = "tcp", open_timeout_ms: int = 2500,
                read_timeout_ms: int = 2000, frames: int = 3) -> CameraCandidate | None:
    """Mở luồng bằng OpenCV, đọc vài khung hình. Trả về None nếu không phát được hình."""
    import os

    previous_options = os.environ.get("OPENCV_FFMPEG_CAPTURE_OPTIONS")
    os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = f"rtsp_transport;{transport}"
    try:
        import cv2

        cv2.setLogLevel(0)
        capture = cv2.VideoCapture(
            url,
            cv2.CAP_FFMPEG,
            [
                cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, int(open_timeout_ms),
                cv2.CAP_PROP_READ_TIMEOUT_MSEC, int(read_timeout_ms),
            ],
        )
        try:
            if not capture.isOpened():
                return None
            read = 0
            width = height = 0
            fps = 0.0
            while read < frames:
                ok, image = capture.read()
                if not ok or image is None:
                    break
                width, height = image.shape[1], image.shape[0]
                fps = float(capture.get(cv2.CAP_PROP_FPS))
                read += 1
            if read == 0:
                return None
            host = urlsplit_host(url)
            return CameraCandidate(
                host=host, rtsp_port=urlsplit_port(url), verified_url=url,
                frames=read, width=width, height=height, fps=fps,
            )
        finally:
            capture.release()
    except Exception:
        return None
    finally:
        if previous_options is None:
            os.environ.pop("OPENCV_FFMPEG_CAPTURE_OPTIONS", None)
        else:
            os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = previous_options


def urlsplit_host(url: str) -> str:
    from urllib.parse import urlsplit

    return urlsplit(url).hostname or ""


def urlsplit_port(url: str) -> int:
    from urllib.parse import urlsplit

    port = urlsplit(url).port
    return port if port is not None else 554


@dataclass
class DiscoveryReport:
    candidates: list[CameraCandidate] = field(default_factory=list)
    scanned_network: str | None = None
    onvif_found: int = 0

    @property
    def verified(self) -> list[CameraCandidate]:
        return [c for c in self.candidates if c.verified]


def discover(
    creds: tuple[str, str, int, int] | None = None,
    *,
    network: ipaddress.IPv4Network | None = None,
    ports: tuple[int, ...] = RTSP_PORTS_DEFAULT,
    transport: str = "tcp",
    use_onvif: bool = True,
    open_timeout_ms: int = 2500,
) -> DiscoveryReport:
    """Quét LAN, ưu tiên IP tìm thấy qua ONVIF, xác minh RTSP bằng thông tin đăng nhập.

    creds là (user, password, channel, subtype); None chỉ liệt kê cổng mở, không xác minh.
    """
    report = DiscoveryReport()
    if network is None:
        network = local_network()
    report.scanned_network = str(network)

    onvif_list: list[tuple[str, int]] = []
    if use_onvif:
        onvif_list = onvif_devices()
    report.onvif_found = len(onvif_list)

    hosts = scan_rtsp_hosts(network, ports=ports)
    for onvif_host, _ in onvif_list:
        hosts.setdefault(onvif_host, 554)

    if creds is None:
        for host, port in sorted(hosts.items()):
            report.candidates.append(CameraCandidate(host=host, rtsp_port=port))
        return report

    user, password, channel, subtype = creds
                                                                                             
    onvif_ports = dict(onvif_list)
                                                 
    for host, port in sorted(hosts.items(), key=lambda item: (0 if item[0] in onvif_ports else 1, item[0])):
        onvif_port = onvif_ports.get(host)
        matched: CameraCandidate | None = None
        last_error: str | None = None
        for brand, url in brand_urls(host, port, user, password, channel, subtype):
            verified = verify_rtsp(url, transport=transport, open_timeout_ms=open_timeout_ms)
            if verified is not None:
                matched = CameraCandidate(
                    host=host, rtsp_port=port, onvif_port=onvif_port,
                    verified_url=url, frames=verified.frames,
                    width=verified.width, height=verified.height, fps=verified.fps,
                    brand=brand,
                )
                break
        if matched is not None:
            report.candidates.append(matched)
        else:
                                                                                  
            report.candidates.append(CameraCandidate(host=host, rtsp_port=port,
                                                     onvif_port=onvif_port, brand=None))
    return report


def _main() -> int:
    import argparse
    import sys

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass

    parser = argparse.ArgumentParser(description="Dò camera RTSP/ONVIF trong mạng LAN.")
    parser.add_argument("--range", help="Dải CIDR, ví dụ 192.168.1.0/24; mặc định là /24 của card mạng hiện tại.")
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", default="", help="Mật khẩu RTSP; nếu trống chỉ quét cổng, không xác minh.")
    parser.add_argument("--channel", type=int, default=1)
    parser.add_argument("--subtype", type=int, default=1)
    parser.add_argument("--transport", choices=("tcp", "udp"), default="tcp")
    parser.add_argument("--timeout", type=float, default=SCAN_TIMEOUT, help="Timeout mỗi kết nối TCP (giây).")
    parser.add_argument("--no-onvif", action="store_true", help="Bỏ qua dò ONVIF qua UDP multicast.")
    args = parser.parse_args()

    network = ipaddress.ip_network(args.range, strict=False) if args.range else local_network()
    print(f"Dò dải {network} (ONVIF {'bật' if not args.no_onvif else 'tắt'})...")
    creds = (args.user, args.password, args.channel, args.subtype) if args.password else None
    report = discover(creds, network=network, transport=args.transport, use_onvif=not args.no_onvif)

    if not report.candidates:
        print("Không thấy thiết bị nào mở cổng RTSP trong dải này.")
        return 1
    for index, cand in enumerate(report.candidates, 1):
        onvif = f" ONVIF:{cand.onvif_port}" if cand.onvif_port else ""
        brand = f" [{cand.brand}]" if cand.brand else ""
        if cand.verified:
            print(f"[{index}] {cand.host}:{cand.rtsp_port}{onvif}{brand} — RTSP OK "
                  f"{cand.width}x{cand.height}@{cand.fps:.1f}, {cand.frames} khung đọc được.")
        else:
            print(f"[{index}] {cand.host}:{cand.rtsp_port}{onvif} — cổng mở nhưng chưa xác minh được luồng.")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
