"""Diagnostic client and localhost RTSP adapter; never prints camera passwords."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import suppress
import getpass
import json
import os
from pathlib import Path
import ssl

import aiohttp


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--server", required=True)
    parser.add_argument("--ca", type=Path, required=True)
    parser.add_argument("command", choices=["health", "diagnostics", "list", "add", "remove", "tunnel"])
    parser.add_argument("--serial")
    parser.add_argument("--name", default="Camera")
    parser.add_argument("--id")
    parser.add_argument("--port", type=int, default=18554)
    parser.add_argument("--auth-type", type=int, choices=[0, 1], default=0)
    parser.add_argument("--mode", choices=["auto", "direct", "relay"], default="auto")
    options = parser.parse_args()
    if not options.server.startswith("https://"):
        parser.error("TLS is required")
    tls = ssl.create_default_context(cafile=str(options.ca))
    session = os.environ.get("FG_SESSION", "")
    if options.command != "health" and not session:
        session = getpass.getpass("FallGuard session: ")
    headers = {"Authorization": "Bearer " + session} if session else {}
    base = options.server.rstrip("/")
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=tls), headers=headers,
                                     timeout=aiohttp.ClientTimeout(total=110), trust_env=False) as http:
        async def request(method, path, data=None):
            async with http.request(method, base + path, json=data, allow_redirects=False) as response:
                value = await response.json()
                if response.status >= 400:
                    raise RuntimeError(value.get("error", "bridge_unavailable"))
                return value

        if options.command in ("health", "diagnostics", "list"):
            path = {"health": "/health", "diagnostics": "/v1/diagnostics", "list": "/v1/cameras"}[options.command]
            print(json.dumps(await request("GET", path), ensure_ascii=True, indent=2))
        elif options.command == "add":
            if not options.serial:
                parser.error("--serial is required")
            camera = {"serial": options.serial, "name": options.name, "password": os.environ.get("FG_CAMERA_PASSWORD") or getpass.getpass("Camera password: "),
                      "auth_type": options.auth_type, "mode": options.mode}
            print(json.dumps(await request("POST", "/v1/cameras", camera), ensure_ascii=True, indent=2))
        elif options.command == "remove":
            if not options.id:
                parser.error("--id is required")
            print(json.dumps(await request("DELETE", "/v1/cameras/" + options.id)))
        else:
            if not options.id:
                parser.error("--id is required")
            await request("GET", "/v1/cameras/" + options.id + "/connection")
            clients = set()

            async def accept(reader, writer):
                clients.add(asyncio.current_task())
                tasks = []
                try:
                    url = base.replace("https://", "wss://", 1) + "/v1/cameras/" + options.id + "/tunnel"
                    async with http.ws_connect(url, heartbeat=20, max_msg_size=262144, compress=0) as ws:
                        async def send():
                            while data := await reader.read(65536):
                                await ws.send_bytes(data)

                        async def receive():
                            async for message in ws:
                                if message.type == aiohttp.WSMsgType.BINARY:
                                    writer.write(message.data)
                                    await writer.drain()

                        tasks = [asyncio.create_task(send()), asyncio.create_task(receive())]
                        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                except (aiohttp.ClientError, OSError):
                    print("Remote transport disconnected; reopen the player to reconnect.", flush=True)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    writer.close()
                    with suppress(OSError):
                        await writer.wait_closed()
                    clients.discard(asyncio.current_task())

            server = await asyncio.start_server(accept, "127.0.0.1", options.port)
            print(f"Local RTSP listener: 127.0.0.1:{options.port}; use camera credentials and RTSP over TCP.", flush=True)
            try:
                async with server:
                    await server.serve_forever()
            finally:
                for task in clients:
                    task.cancel()
                await asyncio.gather(*clients, return_exceptions=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except Exception as error:
        print("Bridge client failed:", type(error).__name__, str(error)[:120])
        raise SystemExit(1)
