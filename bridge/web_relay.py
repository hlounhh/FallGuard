"""Outbound, account-authenticated camera transport for the standalone website."""
import asyncio
from contextlib import suppress
import json
import logging
import re
import struct
import time
from urllib.parse import quote

import aiohttp
from aiohttp import web
import imageio_ffmpeg

try:
    from . import app, xav
    from .rtsp import CameraError
    from .store import public
    from .web_mp4 import WarmMp4, preview_mp4
except ImportError:
    import app
    import xav
    from rtsp import CameraError
    from store import public
    from web_mp4 import WarmMp4, preview_mp4

ENDPOINT = "wss://fallguard.hlounh.workers.dev/api/bridge-agent"
ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
PREVIEW_PROFILES = {"low": (480, 6), "balanced": (640, 5), "high": (960, 4)}


async def frames(reader):
    buffer = bytearray()
    while chunk := await asyncio.wait_for(reader.read(32768), timeout=12):
        buffer.extend(chunk)
        while True:
            start = buffer.find(b"\xff\xd8")
            if start == -1:
                del buffer[:-1]
                break
            del buffer[:start]
            end = buffer.find(b"\xff\xd9", 2)
            if end == -1:
                break
            yield bytes(buffer[:end + 2])
            del buffer[:end + 2]
        if len(buffer) > 550000:
            buffer.clear()


async def preview_profile(service, socket, session, prefix, account, camera, port, subtype, quality, on_stable):
    if camera.get("transport") == "xav":
        async with xav.stream(port,camera,subtype) as reader:
            return await decode_preview(service,socket,session,prefix,account,camera,port,subtype,quality,on_stable,reader)
    return await decode_preview(service,socket,session,prefix,account,camera,port,subtype,quality,on_stable)


async def decode_preview(service, socket, session, prefix, account, camera, port, subtype, quality, on_stable, xav_reader=None, input_format="dhav"):
    loop = asyncio.get_running_loop()
    width, jpeg_quality = PREVIEW_PROFILES.get(quality, PREVIEW_PROFILES["balanced"])
    password = quote(camera["password"], safe="")
    uri = f"rtsp://admin:{password}@127.0.0.1:{port}/cam/realmonitor?channel=1&subtype={subtype}"
    input_options = (["-analyzeduration","100000","-probesize","262144","-threads","1",
                      "-f",input_format,"-i","pipe:0"] if xav_reader is not None else
                     ["-rtsp_transport","tcp","-timeout","8000000","-fflags","+nobuffer+discardcorrupt",
                      "-flags","+low_delay","-max_delay","0","-reorder_queue_size","0",
                      "-analyzeduration","100000","-probesize","262144",
                      "-threads","2","-thread_type","slice","-i",uri])
    filters = f"scale='min({width},iw)':-2:flags=bilinear"
    if xav_reader is not None:
                                                                             
                                                                            
        filters += ",settb=1/30,setpts=N"
    ffmpeg = await asyncio.create_subprocess_exec(
        imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-loglevel", "error",
        *input_options, "-map", "0:v:0", "-an",
        "-filter_threads", "1", "-vf", filters,
        *(["-enc_time_base","1:30"] if xav_reader is not None else []),
        "-fps_mode", "passthrough",
        "-threads", "1", "-c:v", "mjpeg", "-q:v", str(jpeg_quality), "-flush_packets", "1", "-f", "image2pipe", "pipe:1",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE if xav_reader is not None else asyncio.subprocess.DEVNULL,
        stdin=asyncio.subprocess.PIPE if xav_reader is not None else asyncio.subprocess.DEVNULL,
    )
    async def copy_input():
        try:
            while chunk := await xav_reader.read(65536):
                ffmpeg.stdin.write(chunk)
                await ffmpeg.stdin.drain()
        finally:
            ffmpeg.stdin.close()
    feeder = asyncio.create_task(xav.feed(xav_reader,ffmpeg.stdin) if input_format == "dhav" else copy_input()) if xav_reader is not None else None
    diagnostic = bytearray()
    async def read_errors():
        while chunk := await ffmpeg.stderr.read(1024):
            diagnostic.extend(chunk)
            del diagnostic[:-1024]
    errors = asyncio.create_task(read_errors()) if xav_reader is not None else None
    arrival = asyncio.Event()
    latest = None
    finished = False

    async def receive_frames():
        nonlocal finished, latest
        try:
            stream = frames(ffmpeg.stdout)
            window_start = None
            try:
                while True:
                    startup_seconds = 26 if input_format == "mpegts" else 9
                    frame = await asyncio.wait_for(anext(stream), timeout=startup_seconds if window_start is None else 4)
                    now = loop.time()
                    if window_start is None:
                        window_start = now
                    latest = (now, time.time_ns() // 1_000_000, frame)
                    arrival.set()
            finally:
                await stream.aclose()
        except (StopAsyncIteration, OSError, TimeoutError):
            pass
        finally:
            finished = True
            arrival.set()

    receiver = asyncio.create_task(receive_frames())
    confirmed_at = loop.time()
    validation = None
    stable_since = confirmed_at
    sent = 0

    async def validate():
        if await service.identity.account(session, fresh=True) != account.removeprefix("web:"):
            raise web.HTTPUnauthorized()
        service.store.get(account, camera["id"])

    try:
        while latest is not None or not finished:
            if latest is None:
                arrival.clear()
                await arrival.wait()
                continue
            elapsed = loop.time() - confirmed_at
            if session is not None and validation is None and elapsed >= max(0,service.validation_interval - 3):
                validation = asyncio.create_task(validate())
            if validation is not None and (validation.done() or elapsed >= service.validation_interval):
                await validation
                validation = None
                confirmed_at = loop.time()
            captured, timestamp, frame = latest
            latest = None
            if loop.time() - captured > .25:
                continue
            await asyncio.wait_for(socket.send_bytes(prefix + b"FGT1" + struct.pack(">d", timestamp) + frame), timeout=3)
            sent += 1
            if sent >= 12 and stable_since is not None and loop.time() - stable_since >= 2:
                on_stable()
                stable_since = None
    finally:
        if feeder is not None:
            feeder.cancel()
            await asyncio.gather(feeder,return_exceptions=True)
        if validation is not None:
            validation.cancel()
            await asyncio.gather(validation, return_exceptions=True)
        receiver.cancel()
        await asyncio.gather(receiver, return_exceptions=True)
        if ffmpeg.returncode is None:
            with suppress(ProcessLookupError):
                ffmpeg.kill()
        if errors is not None:
            await asyncio.gather(ffmpeg.stdout.read(),errors)
            await ffmpeg.wait()
            feeder_error = (type(feeder.exception()).__name__ if feeder is not None and feeder.done() and not feeder.cancelled() and feeder.exception() else 'none')
            receiver_error = (type(receiver.exception()).__name__ if receiver.done() and not receiver.cancelled() and receiver.exception() else 'none')
            if diagnostic or feeder_error != 'none' or receiver_error != 'none':
                logging.warning('xav_preview_end frames=%d exit=%s input=%s output=%s detail=%s',sent,ffmpeg.returncode,feeder_error,receiver_error,diagnostic.decode(errors='replace').strip())
        else:
            await ffmpeg.communicate()


async def preview_shared(service, socket, command, owner, camera, analysis, warm):
                                                                              
    account = owner.removeprefix("web:")
    key = ("shared", owner, camera["id"], service.engine.key(account, camera))
    stream = warm.get(key)
    if not stream or stream.task.done() or stream.task.cancelling():
        for existing, value in tuple(warm.items()):
            if value.task.done() or len(warm) >= service.engine.max_tunnels and not value.active:
                value.task.cancel()
                warm.pop(existing, None)
        if len(warm) >= service.engine.max_tunnels:
            raise CameraError("bridge_at_capacity")

        async def produce(output):
            prefix = output.group.encode("ascii")
            if camera.get("transport") == "xav":
                retry = .35

                def recovered():
                    nonlocal retry
                    retry = .35

                                                                                                
                while True:
                    try:
                        async with xav.shared_mpegts(service, owner, camera) as reader:
                            await decode_preview(service, output, None, prefix, owner, camera, 0, 0,
                                                 "balanced", recovered, reader, "mpegts")
                    except (OSError, TimeoutError):
                        pass
                    except CameraError as error:
                        if error.code != "p2p_unavailable":
                            raise
                    await asyncio.sleep(retry)
                    retry = min(2.5, retry*2)
            if getattr(service, "shared_rtsp", False):
                while True:
                    async with xav.shared_mpegts(service, owner, camera) as reader:
                        await preview_mp4(output, prefix, camera, 0, frames, output, lambda: None, reader)
                    had_video = bool(output.latest_at)
                    await output.reset_media()
                    if not had_video:
                        async with xav.shared_mpegts(service, owner, camera) as reader:
                            await decode_preview(service, output, None, prefix, owner, camera, 0, 0,
                                                 "balanced", lambda: None, reader, "mpegts")
                    await asyncio.sleep(.3)
                                                                             
                                                                   
            last_retry = float("-inf")
            while True:
                async with service.engine.acquire(account, camera) as port:
                    await preview_mp4(output, prefix, camera, port, frames, output, lambda: None)
                    had_video = bool(output.latest_at)
                    await output.reset_media()
                    now = time.monotonic()
                    if had_video and now - last_retry >= 12:
                        last_retry = now
                        await service.engine.invalidate(account, camera, port)
                        continue
                    break
            async with service.engine.acquire(account, camera) as port:
                for subtype in (0, 1):
                    await decode_preview(service, output, None, prefix, owner, camera, port, subtype,
                                         "balanced", lambda: None)
                await service.engine.invalidate(account, camera, port)

        stream = warm[key] = WarmMp4(socket, analysis, produce, shared=True)

    async def validate():
        session_account = await service.identity.account(command["session"], fresh=True)
        if session_account != account:
            raise web.HTTPUnauthorized()
        service.store.get(owner, camera["id"])

    await stream.attach(command["id"], validate, max(1, service.validation_interval-3),
                        jpeg=command.get("format") != "mp4", monitor=command.get("monitor") is True)
    raise CameraError("p2p_unavailable")


async def preview(service, socket, command, account, camera, preferred, analysis, warm):
    session = command["session"]
    prefix = command["id"].encode("ascii")
    if camera.get("transport") == "xav":
        async with xav.shared_mpegts(service,account,camera) as reader:
            await decode_preview(service,socket,session,prefix,account,camera,0,0,
                                 command.get("quality"),lambda:None,reader,"mpegts")
        raise CameraError("p2p_unavailable")
    if getattr(service, "shared_rtsp", False):
        async with xav.shared_mpegts(service, account, camera) as reader:
            if command.get("format") == "mp4":
                async def validate():
                    while True:
                        await asyncio.sleep(service.validation_interval)
                        if await service.identity.account(session, fresh=True) != account.removeprefix("web:"):
                            raise web.HTTPUnauthorized()
                        service.store.get(account, camera["id"])
                tasks = [asyncio.create_task(validate()), asyncio.create_task(
                    preview_mp4(socket, prefix, camera, 0, frames, analysis, lambda: None, reader))]
                try:
                    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        task.result()
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
            else:
                await decode_preview(service, socket, session, prefix, account, camera, 0, 0,
                                     command.get("quality"), lambda: None, reader, "mpegts")
        raise CameraError("p2p_unavailable")
    transport_account = account.removeprefix("web:")
    key = service.engine.key(transport_account, camera)
    first_mode, first_subtype = preferred.get(key, (camera["mode"],0))
    modes = (first_mode, "direct" if first_mode == "auto" else "auto") if camera["mode"] == "auto" else (camera["mode"],)
    compressed = command.get("format") == "mp4" and camera.get("transport") != "xav"
    async def validate():
        if await service.identity.account(session, fresh=True) != account.removeprefix("web:"):
            raise web.HTTPUnauthorized()
        service.store.get(account, camera["id"])

    for mode in modes:
        device = {**camera, "mode":mode, "handshake_seconds":18}
        subtype_order = (first_subtype, 1-first_subtype) if mode == first_mode else (0,1)
        try:
            async with service.engine.acquire(transport_account, device) as port:
                for subtype in subtype_order:
                    def remember():
                        if len(preferred) >= 256:
                            preferred.clear()
                        preferred[key] = (mode,subtype)
                    if compressed and subtype == 0:
                        warm_key = (service.engine.key(transport_account,device), camera["id"])
                        stream = warm.get(warm_key)
                        if not stream or stream.task.done() or stream.task.cancelling():
                            for cache_key, entry in tuple(warm.items()):
                                if entry.task.done() or len(warm) >= 4 and not entry.active:
                                    entry.task.cancel()
                                    warm.pop(cache_key,None)

                            async def produce(output):
                                async with service.engine.acquire(transport_account, device) as retained_port:
                                    await preview_mp4(output,prefix,device,retained_port,frames,output,remember)

                            stream = warm[warm_key] = WarmMp4(socket,analysis,produce)
                        await stream.attach(command["id"],validate,max(1,service.validation_interval-3))
                        await socket.send_json({"type":"mp4-reset","id":command["id"]})
                        compressed = False
                    await preview_profile(service, socket, session, prefix, account, device, port, subtype,
                                          command.get("quality"), remember)
                await service.engine.invalidate(transport_account, device, port)
        except CameraError as error:
            if error.code != "p2p_unavailable":
                raise
    raise CameraError("p2p_unavailable")


async def command_result(service, socket, command, preferred, analysis, warm):
    request_id, action = command["id"], command.get("action")
    try:
        raw_account = await service.identity.account(command.get("session") or "")
        account = "web:" + raw_account
        value = command.get("value")
        if action == "list":
            result = {"cameras": [public(camera) for camera in app.account_cameras(service.store, raw_account, prefer_web=True)]}
        elif action == "add":
            result = {"camera": await app.register_camera(service, account, value)}
        elif action in {"view", "rename", "delete"}:
            camera_id = command.get("camera") or ""
            if not isinstance(camera_id, str) or not ID.fullmatch(camera_id):
                raise KeyError("camera_not_found")
            owner, camera = app.resolve_camera(service.store, raw_account, camera_id, prefer_web=True)
            if action == "view":
                await socket.send_json({"type":"source","id":request_id,"name":camera["name"]})
                if command.get("shared") is True:
                    await preview_shared(service, socket, command, owner, camera, analysis, warm)
                else:
                    await preview(service, socket, command, owner, camera, preferred, analysis, warm)
                return
            if action == "rename":
                result = {"camera": app.rename_camera(service, owner, camera, value)}
            else:
                result = {"ok": service.store.delete(owner, camera_id)}
        else:
            raise CameraError("invalid_command")
        await socket.send_json({"id": request_id, "ok": True, "value": result})
        return
    except CameraError as error:
        code = error.code
    except KeyError:
        code = "camera_not_found"
    except web.HTTPUnauthorized:
        code = "unauthorized"
    except (OSError, TimeoutError):
        code = "transport_unavailable"
    except Exception as error:
        app.log_failure("web_relay_command_failed", error)
        code = "bridge_unavailable"
    if not socket.closed:
        await socket.send_json({"id": request_id, "ok": False, "end": action == "view", "error": code})


async def receive(service, socket):
    tasks = {}
    preferred = {}
    analysis = set()
    warm = {}
    try:
        async for message in socket:
            if message.type != aiohttp.WSMsgType.TEXT:
                continue
            try:
                command = json.loads(message.data)
                request_id = command.get("id")
                if not isinstance(request_id, str) or not ID.fullmatch(request_id):
                    continue
            except (ValueError, AttributeError):
                continue
            if command.get("action") == "stop":
                if request_id in tasks:
                    tasks[request_id][1].cancel()
                continue
            action = command.get("action")
            if action == "mp4:sync":
                for stream in warm.values():
                    if request_id in stream.active:
                        with suppress(TimeoutError):
                            await asyncio.wait_for(stream.resync(request_id),timeout=3)
                        break
                continue
            if action in ("analysis:on", "analysis:off") and request_id in tasks:
                if action == "analysis:on":
                    analysis.add(request_id)
                else:
                    analysis.discard(request_id)
                continue
            if request_id in tasks:
                continue
            shared_view = action == "view" and command.get("shared") is True
            if len(tasks) >= 160 or (not shared_view and action == "view"
                                     and sum(kind == "view" for kind, _ in tasks.values()) >= 4):
                await socket.send_json({"id": request_id, "ok": False, "end": action == "view", "error": "bridge_at_capacity"})
                continue
            task = asyncio.create_task(command_result(service, socket, command, preferred, analysis, warm))
            tasks[request_id] = (action, task)

            def done(result, key=request_id):
                tasks.pop(key, None)
                analysis.discard(key)
                if not result.cancelled():
                    result.exception()

            task.add_done_callback(done)
    finally:
        running = [task for _, task in tasks.values()] + [entry.task for entry in warm.values()]
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)


async def connect(state, service, client):
    token = json.loads((state / "web-relay.json").read_text(encoding="utf-8"))["token"]
    if not re.fullmatch(r"[a-f0-9]{64}", token):
        raise ValueError("invalid_web_relay_token")
    delay = 2
    while True:
        try:
            async with client.ws_connect(ENDPOINT, headers={"Authorization": "Bearer " + token, "X-FG-Bridge-Protocol": "2",
                                                          "X-FG-Shared-Streams": "1"},
                                         heartbeat=25, max_msg_size=16384) as socket:
                print("FallGuard web camera relay connected", flush=True)
                delay = 2
                await receive(service, socket)
        except (aiohttp.ClientError, OSError, TimeoutError) as error:
            logging.warning("web_relay_retry type=%s", type(error).__name__)
        await asyncio.sleep(delay)
        delay = min(30, delay * 2)
