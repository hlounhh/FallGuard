"""Chạy main.py sau khi tự dò lại camera trong LAN.

Luồng:
  1. Đọc .env, kiểm tra CAMERA_HOST cũ còn đáp ứng cổng RTSP không.
  2. Còn  -> giữ nguyên IP, chạy thẳng main.py.
     Chết -> quét LAN (ONVIF + cổng 554), xác minh bằng chính thông tin đăng nhập .env,
             cập nhật CAMERA_HOST trong .env rồi mới chạy.
  Không bao giờ in mật khẩu. Cú pháp: python run_auto.py [tùy chọn] -- [tùy chọn của main.py]
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from camera.discovery import CameraCandidate, discover, local_network, rtsp_url, tcp_open

from dotenv import dotenv_values


def _ensure_utf8_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except (AttributeError, OSError):
            pass


def parse_args():
    parser = argparse.ArgumentParser(
        description="Tự dò camera rồi chạy main.py; xem python main.py --help cho tùy chọn AI.")
    parser.add_argument("--force-scan", action="store_true",
                        help="Bỏ qua kiểm tra IP cũ, luôn quét LAN.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Chỉ dò và in kết quả; không sửa .env, không chạy main.py.")
    parser.add_argument("--no-run", action="store_true",
                        help="Cập nhật .env xong thì dừng, không chạy main.py.")
    parser.add_argument("--range", help="Dải CIDR, ví dụ 192.168.1.0/24; mặc định /24 của card mạng.")
    parser.add_argument("--port", type=int, default=554, help="Cổng RTSP cần kiểm tra IP cũ (mặc định 554).")
    parser.add_argument("--pick", type=int, help="Chọn camera theo số thứ tự khi dò thấy nhiều thiết bị.")
    parser.add_argument("--timeout", type=float, default=1.5, help="Chờ IP cũ tối đa bao nhiêu giây.")
    return parser.parse_known_args()


def update_env_host(env_path: Path, new_host: str) -> bool:
    """Ghi lại CAMERA_HOST trong .env, giữ nguyên dòng khác. Trả về True nếu có thay đổi."""
    lines = env_path.read_text(encoding="utf-8").splitlines()
    changed = False
    for index, line in enumerate(lines):
        if line.strip().startswith("CAMERA_HOST="):
            if line.split("=", 1)[1].strip() != new_host:
                lines[index] = f"CAMERA_HOST={new_host}"
                changed = True
            break
    else:
        lines.append(f"CAMERA_HOST={new_host}")
        changed = True
    if changed:
        env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return changed


def choose_camera(verified: list[CameraCandidate], pick: int | None) -> CameraCandidate | None:
    if not verified:
        return None
    if pick is not None:
        if 1 <= pick <= len(verified):
            return verified[pick - 1]
        print(f" --pick {pick} vượt quá số camera tìm được ({len(verified)}).", file=sys.stderr)
        return None
    if len(verified) == 1 or not sys.stdin.isatty():
        return verified[0]
    print("Tìm thấy nhiều camera xác minh được:")
    for index, cand in enumerate(verified, 1):
        brand = f" [{cand.brand}]" if cand.brand else ""
        print(f"  [{index}] {cand.host}:{cand.rtsp_port}{brand} "
              f"{cand.width}x{cand.height}@{cand.fps:.1f}")
    try:
        answer = input(f"Chọn camera [1-{len(verified)}, mặc định 1]: ").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    index = int(answer) if answer.isdigit() and 1 <= int(answer) <= len(verified) else 1
    return verified[index - 1]


def run() -> int:
    _ensure_utf8_output()
    args, passthrough = parse_args()
    env_path = ROOT / ".env"

    env = dotenv_values(env_path) if env_path.is_file() else {}
    host = (env.get("CAMERA_HOST") or "").strip()
    user = (env.get("CAMERA_USER") or "admin").strip()
    password = (env.get("CAMERA_PASSWORD") or "").strip()
    try:
        channel = int(env.get("CAMERA_CHANNEL") or 1)
        subtype = int(env.get("CAMERA_SUBTYPE") or 1)
    except ValueError:
        channel, subtype = 1, 1
    transport = (env.get("RTSP_TRANSPORT") or "tcp").strip().lower()

    old_alive = False
    if host and not args.force_scan:
        print(f"Kiểm tra IP cũ {host}:{args.port} ...")
        old_alive = tcp_open(host, args.port, timeout=args.timeout)
        if old_alive:
            print(f"  Còn kết nối được — giữ nguyên {host}.")

    if not old_alive:
        if not host:
            print("Chưa có CAMERA_HOST trong .env — quét LAN.")
        else:
            print(f"  IP cũ {host} không phản hồi — quét LAN.")
        if not password:
            print("Lỗi: cần CAMERA_PASSWORD trong .env để xác minh camera. "
                  "Hoặc dùng --video để chạy offline.", file=sys.stderr)
            return 2
        network = __import__("ipaddress").ip_network(args.range, strict=False) if args.range else local_network()
        print(f"Quét dải {network} (ONVIF + cổng RTSP) ...")
        report = discover((user, password, channel, subtype), network=network, transport=transport)
        print(f"  ONVIF trả lời: {report.onvif_found} thiết bị; "
              f"cổng RTSP mở: {len(report.candidates)}; xác minh được hình: {len(report.verified)}.")
        for index, cand in enumerate(report.candidates, 1):
            onvif = f" ONVIF:{cand.onvif_port}" if cand.onvif_port else ""
            brand = f" [{cand.brand}]" if cand.brand else ""
            if cand.verified:
                print(f"  [{index}] {cand.host}:{cand.rtsp_port}{onvif}{brand} — RTSP OK "
                      f"{cand.width}x{cand.height}@{cand.fps:.1f}")
            else:
                print(f"  [{index}] {cand.host}:{cand.rtsp_port}{onvif} — cổng mở, sai đăng nhập/đường dẫn.")
        chosen = choose_camera(report.verified, args.pick)
        if chosen is None:
            if report.candidates:
                print("Không xác minh được luồng nào bằng thông tin đăng nhập trong .env. "
                      "Kiểm tra lại CAMERA_USER/CAMERA_PASSWORD rồi chạy lại.", file=sys.stderr)
            else:
                print("Không thấy thiết bị nào mở cổng RTSP trong dải này. "
                      "Kiểm tra camera có cắm vào cùng mạng không, hoặc dùng --range.", file=sys.stderr)
            return 3
        if not args.dry_run and update_env_host(env_path, chosen.host):
            print(f"  Đã cập nhật .env: CAMERA_HOST {host or '(trống)'} -> {chosen.host}")
        host = chosen.host

    if args.dry_run:
        print(" --dry-run: dừng ở đây, không chạy main.py.")
        return 0
    if args.no_run:
        print(" --no-run: đã cập nhật .env, không chạy main.py.")
        return 0

    preview_url = rtsp_url(host, args.port, user, "•••", channel, subtype).replace("•••", "***")
    print(f"Chạy main.py với camera {host}:{args.port} — {preview_url.split('@')[1]}")
    command = [sys.executable, str(ROOT / "main.py"), *passthrough]
    try:
        return subprocess.call(command, cwd=ROOT)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(run())
