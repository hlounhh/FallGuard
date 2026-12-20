from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import logging
import os
from pathlib import Path
import re
import ssl
import time
import traceback

import aiohttp
from aiohttp import web

try:
    from .auth import Identity, bearer
    from .engine import Engine
    from .rtsp import CameraError, verify
    from .store import Store, public
    from . import upstream, xav
    from .native_relay import NativeRelays
except ImportError:
    from auth import Identity, bearer
    from engine import Engine
    from rtsp import CameraError, verify
    from store import Store, public
    import upstream
    import xav
    from native_relay import NativeRelays

SERVICE = web.AppKey("service", object)
ALLOW_TEST_HTTP = web.AppKey("allow_test_http", bool)
ACCOUNT = web.RequestKey("account", str)
REGISTER_RTSP_PROBE_SECONDS = 8
REGISTER_RTSP_PROFILE_SECONDS = 25
REGISTER_XAV_PROFILE_SECONDS = 30


def log_failure(tag, error):
    frames = traceback.extract_tb(error.__traceback__)[-5:]
    where = " > ".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in frames)
    logging.error("%s type=%s where=%s", tag, type(error).__name__, where)


def camera_input(value: object) -> dict:
    if not isinstance(value, dict) or set(value) - {"serial", "password", "name", "auth_type", "mode"}:
        raise CameraError("invalid_camera")
    serial = value.get("serial", "")
    password = value.get("password", "")
    name = value.get("name", "Camera")
    auth_type = value.get("auth_type", 0)
    mode = value.get("mode", "auto")
    if (not isinstance(serial, str) or not re.fullmatch(r"[A-Za-z0-9]{8,32}", serial)
            or not isinstance(password, str) or not 1 <= len(password) <= 256
            or any(ord(c) < 32 for c in password)
            or not isinstance(name, str) or not name.strip() or len(name) > 100
            or isinstance(auth_type, bool) or auth_type not in (0, 1)
            or mode not in ("auto", "direct", "relay")):
        raise CameraError("invalid_camera")
    return {"serial": serial.upper(), "password": password, "name": name.strip(), "auth_type": auth_type, "mode": mode}


class Service:
    def __init__(self, store, engine, identity):
        self.store, self.engine, self.identity = store, engine, identity
        self.streams: dict[tuple[str, str], int] = {}
        self.registering: set[str] = set()
        self.attempts: dict[str, list[float]] = {}
        self.started = time.monotonic()
        self.validation_interval = 10
        self.xav_streams = {}
        self.shared_rtsp = False
        self.native_relays = NativeRelays(self)


@web.middleware
async def guard(request, handler):
    try:
        if request.path != "/health":
            if not request.secure and not request.app.get(ALLOW_TEST_HTTP, False):
                raise web.HTTPForbidden(text='{"error":"tls_required"}', content_type="application/json")
            if request.headers.get("Origin"):
                                                                                                 
                raise web.HTTPForbidden(text='{"error":"backend_only"}', content_type="application/json")
            if not request.path.startswith('/v1/native/'):
                request[ACCOUNT] = await request.app[SERVICE].identity.account(bearer(request))
        response = await handler(request)
    except CameraError as error:
        status = 400 if error.code.startswith("invalid_") else 422
        if error.code in ("bridge_at_capacity", "too_many_attempts"):
            status = 429
        response = web.json_response({"error": error.code}, status=status)
    except KeyError:
        response = web.json_response({"error": "camera_not_found"}, status=404)
    except web.HTTPException as error:
        response = web.json_response({"error": {401: "unauthorized", 403: "forbidden", 413: "body_too_large"}.get(error.status, "request_rejected")}, status=error.status)
    except (TimeoutError, OSError):
        response = web.json_response({"error": "transport_unavailable"}, status=503)
    except Exception as error:
        log_failure("bridge_request_failed", error)
        response = web.json_response({"error": "bridge_unavailable"}, status=503)
    if not response.prepared:
        response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                 "Referrer-Policy": "no-referrer"})
    return response


async def health(request):
    service = request.app[SERVICE]
    return web.json_response({"service": "fallguard-imou-bridge", "version": 1, "ok": True,
                              "transport_revision": getattr(service.engine, 'REVISION', None),
                              "uptime_seconds": int(time.monotonic() - service.started)})


def account_cameras(store, account, *, prefer_web=False):
    raw = account.removeprefix("web:")
    order = (f"web:{raw}", raw) if prefer_web else (raw, f"web:{raw}")
    cameras = store.list(order[0])
    serials = {camera["serial"] for camera in cameras}
    cameras.extend(camera for camera in store.list(order[1]) if camera["serial"] not in serials)
    return cameras


def resolve_camera(store, account, camera_id, *, prefer_web=False):
    raw = account.removeprefix("web:")
    order = (f"web:{raw}", raw) if prefer_web else (raw, f"web:{raw}")
    try:
        return order[0], store.get(order[0], camera_id)
    except KeyError:
        return order[1], store.get(order[1], camera_id)


async def cameras(request):
    service, account = request.app[SERVICE], request[ACCOUNT]
    if request.method == "GET":
        return web.json_response({"cameras": [public(camera) for camera in account_cameras(service.store, account)]})
    try:
        value = await request.json()
    except (ValueError, aiohttp.ContentTypeError):
        raise CameraError("invalid_camera") from None
    return web.json_response({"camera": await register_camera(service, account, value), "verified": True}, status=201)


async def register_camera(service, account, value):
    camera = camera_input(value)
    now = time.monotonic()
    attempts = [at for at in service.attempts.get(account, []) if now - at < 600]
    if account in service.registering or len(attempts) >= 5:
        raise CameraError("too_many_attempts")
    existing = service.store.list(account)
    known = next((c for c in existing if c["serial"] == camera["serial"]), None)
    if len(existing) >= 16 and known is None:
        raise CameraError("bridge_at_capacity")
    if len(service.attempts) >= 4096:
        service.attempts = {key: times for key, times in service.attempts.items() if times and now - times[-1] < 600}
    service.attempts[account] = [*attempts, now]
    service.registering.add(account)
    try:
                                                                                          
        transport_account = account.removeprefix("web:")
        if known is None:
            other = transport_account if account.startswith("web:") else f"web:{transport_account}"
            known = next((c for c in service.store.list(other) if c["serial"] == camera["serial"]), None)
        profiles = [("rtsp", camera["auth_type"]), ("rtsp", 1-camera["auth_type"]), ("xav", 1)]
        if known is not None:
            preferred = (known.get("transport", "rtsp"), known["auth_type"])
            if preferred in profiles:
                profiles.remove(preferred)
                profiles.insert(0, preferred)
        for transport, auth_type in profiles:
            candidate = {**camera, "auth_type": auth_type, "handshake_seconds": 12}
            if transport == "xav":
                candidate["transport"] = transport
                if known is not None and known.get("tls_fingerprint"):
                    candidate["tls_fingerprint"] = known["tls_fingerprint"]
            budget = REGISTER_XAV_PROFILE_SECONDS if transport == "xav" else REGISTER_RTSP_PROFILE_SECONDS
            try:
                async with asyncio.timeout(budget):
                    for attempt in range(2):
                        async with service.engine.acquire(transport_account, candidate) as port:
                            try:
                                if transport == "xav":
                                    await xav.verify(port, candidate)
                                else:
                                    async with asyncio.timeout(REGISTER_RTSP_PROBE_SECONDS):
                                        await verify(port, candidate)
                                break
                            except asyncio.IncompleteReadError:
                                await service.engine.invalidate(transport_account, candidate, port)
                                if attempt:
                                    raise CameraError("p2p_unavailable") from None
                camera = candidate
                break
            except (CameraError, TimeoutError, OSError) as error:
                if isinstance(error, CameraError) and error.code in ("device_password_rejected", "bridge_at_capacity"):
                    raise
        else:
            raise CameraError("p2p_unavailable") from None
        saved = service.store.save(account, camera)
        return public(saved)
    finally:
        service.registering.discard(account)


def native_camera(store, account, camera_id):
    return resolve_camera(store, account, camera_id, prefer_web=False)


async def remove(request):
    service, account, camera_id = request.app[SERVICE], request[ACCOUNT], request.match_info["id"]
    owner, _ = native_camera(service.store, account, camera_id)
    if not service.store.delete(owner, camera_id):
        raise KeyError("camera_not_found")
    return web.json_response({"ok": True})


async def rename(request):
    service, account, camera_id = request.app[SERVICE], request[ACCOUNT], request.match_info["id"]
    owner, camera = native_camera(service.store, account, camera_id)
    try:
        value = await request.json()
    except ValueError:
        raise CameraError("invalid_camera") from None
    return web.json_response({"camera": rename_camera(service, owner, camera, value)})


def rename_camera(service, account, camera, value):
    if not isinstance(value, dict) or set(value) != {"name"}:
        raise CameraError("invalid_camera")
    name = value["name"]
    if not isinstance(name, str) or not name.strip() or len(name) > 100:
        raise CameraError("invalid_camera")
    camera["name"] = name.strip()
    return public(service.store.save(account, camera))


async def connection(request):
                                                                                         
    _, camera = native_camera(request.app[SERVICE].store, request[ACCOUNT], request.match_info["id"])
    if camera.get("transport") == "xav" or request.app[SERVICE].shared_rtsp:
        return web.json_response({"username":"","password":"","path":"/live.ts","protocol":"http"})
    return web.json_response({"username": "admin", "password": camera["password"],
                             "path": "/cam/realmonitor?channel=1&subtype=0"})


async def tunnel(request):
    service, account, camera_id = request.app[SERVICE], request[ACCOUNT], request.match_info["id"]
    return await stream_camera(request, account, camera_id, bearer(request))


async def stream_camera(request, account, camera_id, session, control=None):
    service = request.app[SERVICE]
    owner, camera = native_camera(service.store, account, camera_id)
    transport_account = owner.removeprefix("web:")
    key = transport_account, camera_id
    if service.streams.get(key, 0) >= 3:
        raise CameraError("bridge_at_capacity")
    service.streams[key] = service.streams.get(key, 0) + 1
    try:
        if service.shared_rtsp and camera.get("transport") != "xav":
            return await xav.tunnel(request, service, owner, camera_id, camera, session, control)
        if camera.get("transport") == "xav":
            if control is not None:
                raise web.HTTPBadRequest()
            return await xav.tunnel(request, service, owner, camera_id, camera, session)
        async with service.engine.acquire(transport_account, camera) as port:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            ws = web.WebSocketResponse(heartbeat=20, max_msg_size=262144, compress=False)
            try:
                if request.transport is None or request.transport.is_closing():
                    raise ConnectionResetError()
                await ws.prepare(request)

                async def outgoing():
                    first = True
                    while True:
                        try:
                            data = await asyncio.wait_for(reader.read(65536),timeout=15 if first else 8)
                        except TimeoutError:
                            await service.engine.invalidate(transport_account,camera,port)
                            return
                        if not data:
                            if first:
                                await service.engine.invalidate(transport_account,camera,port)
                            return
                        first = False
                        await ws.send_bytes(data)

                async def incoming():
                    async for message in ws:
                        if message.type == aiohttp.WSMsgType.BINARY:
                            writer.write(message.data)
                            await writer.drain()
                        elif message.type == aiohttp.WSMsgType.TEXT:
                            await ws.close(code=1003, message=b"binary_only")
                            break

                async def validate_session():
                    while True:
                        await asyncio.sleep(service.validation_interval)
                        try:
                            if await service.identity.account(session, fresh=True) != transport_account:
                                raise web.HTTPUnauthorized()
                            service.store.get(owner, camera_id)
                        except (web.HTTPException, KeyError):
                            await ws.close(code=1008, message=b"session_ended")
                            return

                tasks = [asyncio.create_task(fn()) for fn in (outgoing, incoming, validate_session)]
                try:
                    if control is not None:
                        tasks.append(asyncio.create_task(control.receive()))
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
            finally:
                writer.close()
                with suppress(OSError, TimeoutError):
                    await asyncio.wait_for(writer.wait_closed(), timeout=2)
                if ws.prepared:
                    await ws.close()
            return ws
    finally:
        service.streams[key] -= 1
        if not service.streams[key]:
            service.streams.pop(key)


async def diagnostics(request):
    return web.json_response(await request.app[SERVICE].engine.probe())


def create_app(service, *, allow_test_http=False):
    app = web.Application(middlewares=[guard], client_max_size=16384)
    app[SERVICE] = service
    app[ALLOW_TEST_HTTP] = allow_test_http
    app.router.add_get("/health", health)
    app.router.add_get("/v1/diagnostics", diagnostics)
    app.router.add_get("/v1/cameras", cameras)
    app.router.add_post("/v1/cameras", cameras)
    app.router.add_delete("/v1/cameras/{id}", remove)
    app.router.add_patch("/v1/cameras/{id}", rename)
    app.router.add_get("/v1/cameras/{id}/connection", connection)
    app.router.add_get("/v1/cameras/{id}/tunnel", tunnel)
    async def native_agent(request):
        return await service.native_relays.agent(request,request[ACCOUNT])
    async def native_channel(request):
        return await service.native_relays.channel(request,request[ACCOUNT])
    app.router.add_get('/v1/native-agent',native_agent)
    app.router.add_get('/v1/native-channels/{id}',native_channel)
    app.router.add_route('*','/v1/native/{owner}/{tail:.*}',service.native_relays.forward)
    return app


async def application(state: Path):
    config = json.loads((state / "config.json").read_text())
    module = await asyncio.to_thread(upstream.load, state / "upstream")
    client = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15), trust_env=False)
    store = Store(state)
    engine = Engine(module, max_tunnels=int(config.get("max_tunnels", 8)))
    service = Service(store, engine, Identity(config["identity_url"], client))
    service.shared_rtsp = config.get("shared_rtsp", True) is True
    app = create_app(service)

    async def lifetime(app):
        async def sweep():
            while True:
                await asyncio.sleep(15)
                await engine.sweep()
        tasks = [asyncio.create_task(sweep())]
        if (state / "web-relay.json").is_file():
            try:
                from .web_relay import connect as relay_connect
            except ImportError:
                from web_relay import connect as relay_connect
            tasks.append(asyncio.create_task(relay_connect(state, service, client)))
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.gather(*(stream.close() for stream in service.xav_streams.values()), return_exceptions=True)
            await service.native_relays.close()
            await engine.close()
            store.close()
            await client.close()
    app.cleanup_ctx.append(lifetime)
    async def started(app):
        (state / "startup-status.json").write_text(json.dumps({"phase": "running", "version": 1}))
    app.on_startup.append(started)
    return app


def run():
    state = Path(os.environ.get("FG_BRIDGE_STATE", "state"))
    port = int(os.environ.get("SERVER_PORT") or os.environ.get("PORT") or "8206")
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(state / "server.crt", state / "server.key")
    print(f"FallGuard Bridge: TLS port {port}; account authentication enabled", flush=True)
    web.run_app(application(state), host="0.0.0.0", port=port, ssl_context=tls,
                access_log=None, print=None, shutdown_timeout=10)
