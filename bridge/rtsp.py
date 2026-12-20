from __future__ import annotations

import asyncio
import base64
import hashlib
import re
import secrets


class CameraError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def authorization(challenge: str, method: str, uri: str, username: str, password: str) -> str:
    if challenge.lower().startswith("basic "):
        return "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
    if not challenge.lower().startswith("digest "):
        raise CameraError("unsupported_device_auth")
    values = {m[0].lower(): (m[1] or m[2]) for m in re.findall(
        r'(\w+)\s*=\s*(?:"([^"]*)"|([^,\s]+))', challenge[7:])}
    realm, nonce = values.get("realm", ""), values.get("nonce", "")
    algorithm = values.get("algorithm", "MD5").upper()
    if not nonce or algorithm not in ("MD5", "MD5-SESS", "SHA-256", "SHA-256-SESS"):
        raise CameraError("unsupported_device_auth")
    def digest(value):
        return hashlib.new("sha256" if algorithm.startswith("SHA-256") else "md5", value.encode()).hexdigest()
    quote = lambda value: '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    cnonce, nc = secrets.token_hex(16), "00000001"
    ha1 = digest(f"{username}:{realm}:{password}")
    if algorithm.endswith("-SESS"):
        ha1 = digest(f"{ha1}:{nonce}:{cnonce}")
    ha2 = digest(f"{method}:{uri}")
    qops = [q.strip() for q in values.get("qop", "").split(",") if q.strip()]
    if qops and "auth" not in qops:
        raise CameraError("unsupported_device_auth")
    response = digest(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}" if qops else f"{ha1}:{nonce}:{ha2}")
    fields = {"username": username, "realm": realm, "nonce": nonce, "uri": uri, "response": response}
    result = "Digest " + ", ".join(f"{key}={quote(value)}" for key, value in fields.items())
    result += f", algorithm={algorithm}"
    if qops:
        result += f", qop=auth, nc={nc}, cnonce={quote(cnonce)}"
    elif algorithm.endswith("-SESS"):
        result += f", cnonce={quote(cnonce)}"
    if values.get("opaque"):
        result += ", opaque=" + quote(values["opaque"])
    return result


async def response(reader: asyncio.StreamReader) -> tuple[int, dict, bytes]:
    head = await reader.readuntil(b"\r\n\r\n")
    if len(head) > 32768:
        raise CameraError("invalid_rtsp_response")
    lines = head.decode("latin1").split("\r\n")
    if not lines[0].startswith("RTSP/1.0 "):
        raise CameraError("invalid_rtsp_response")
    headers = dict(line.split(":", 1) for line in lines[1:] if ":" in line)
    headers = {k.lower().strip(): v.strip() for k, v in headers.items()}
    size = int(headers.get("content-length", 0))
    if not 0 <= size <= 524288:
        raise CameraError("invalid_rtsp_response")
    return int(lines[0].split()[1]), headers, await reader.readexactly(size)


async def verify(port: int, camera: dict) -> None:
    uri = "rtsp://127.0.0.1/cam/realmonitor?channel=1&subtype=1"
    reader, writer = await asyncio.open_connection("127.0.0.1", port, limit=32768)
    try:
        async with asyncio.timeout(18):
            auth = ""
            for seq in (1, 2):
                request = f"DESCRIBE {uri} RTSP/1.0\r\nCSeq: {seq}\r\nAccept: application/sdp\r\nUser-Agent: FallGuard/1\r\n"
                if auth:
                    request += f"Authorization: {auth}\r\n"
                writer.write((request + "\r\n").encode())
                await writer.drain()
                code, headers, sdp = await response(reader)
                if code == 200:
                    if b"m=video" not in sdp:
                        raise CameraError("no_video_stream")
                    return
                if code == 401 and seq == 1:
                    auth = authorization(headers.get("www-authenticate", ""), "DESCRIBE", uri, "admin", camera["password"])
                    continue
                raise CameraError("device_password_rejected" if code in (401, 403) else "rtsp_unavailable")
            raise CameraError("device_password_rejected")
    finally:
        writer.close()
        await writer.wait_closed()
