"""Cloud relay v4: per-camera stores + WS per camera.

Pull frame moi camera tu Rust tee -> raw_by_cam[host]
WS /ws?camera=host&token  -> push raw, nhan annotated -> ann_by_cam[host]
GET /frame.jpg?camera=&token    -> raw per camera
GET /annotated.jpg?camera=...   -> annotated per camera
GET /status                     -> danh sach hosts + fps
"""
import asyncio
from collections import deque
from contextlib import suppress
import json
import os

os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")

import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import aiohttp
from aiohttp import web, WSMsgType
from ai.runtime_settings import DEFAULT_AI_SETTINGS
from utils.ai_settings_store import AISettingsStore
from alerts.evidence import save_incident_photo
from camera.gpu_snapshot import SnapshotRequests

RUST = "http://127.0.0.1:8080"
PORT = int(os.environ.get("RELAY_PORT") or 8082)
TOKEN = os.environ.get("RELAY_TOKEN") or "fg-relay-tris-2026"

raw_by_cam = {}
ann_by_cam = {}
ann_events = {}
stamps_by_cam = {}
ws_clients = 0
workers = {}
configured_cameras = []
DATA_ROOT = Path(os.environ.get("FG_DATA_ROOT") or Path(__file__).parent).resolve()
CONTROL_PATH = DATA_ROOT / "data/logs/gpu-control.json"
enabled = False
generation = 0
incident_store = None
event_subscribers = set()
settings_store = None
preview_quality = 'balanced'
direct_state_at = 0.
snapshot_requests = SnapshotRequests()


def write_direct_state(force=False):
    global direct_state_at
    now = time.time()
    if not force and now-direct_state_at < 1:
        return
    direct_state_at = now
    direct = [host for host,worker in workers.items() if enabled and worker.get('transport') == 'rtsp'
              and worker.get('source_seq',0) > 0 and now-worker.get('seen',0) < 10]
    active = [host for host in direct if now-ann_by_cam.get(host,{}).get('ts',0) < 3]
    path = DATA_ROOT/'data/logs/gpu-direct-state.json'
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary = path.with_suffix('.tmp')
    with suppress(OSError):
        temporary.write_text(json.dumps({'ts':now,'direct':direct,'active':active}))
        temporary.replace(path)


def settings_snapshot():
    return settings_store.snapshot() if settings_store else {**DEFAULT_AI_SETTINGS,'revision':0}


def settings_response():
    snapshot = settings_snapshot()
    fresh = [worker for worker in workers.values() if time.time()-worker.get('seen',0)<10]
    return {'settings':{key:snapshot[key] for key in DEFAULT_AI_SETTINGS},
            'revision':snapshot['revision'],'connected_workers':len(fresh),
            'applied':bool(fresh) and all(worker.get('settings') == snapshot for worker in fresh)}


async def ai_settings_handler(request):
    if not check_token(request):
        return web.Response(status=403)
    if request.method == 'GET':
        return web.json_response(settings_response())
    if settings_store is None:
        return web.Response(status=503,text='Chưa tải được cấu hình AI')
    try:
        previous = settings_snapshot()
        snapshot = settings_store.update(await request.json())
    except (ValueError,TypeError):
        return web.Response(status=422,text='Cấu hình AI không hợp lệ')
    except OSError:
        return web.Response(status=503,text='Không lưu được cài đặt AI')
    if snapshot != previous:
        ann_by_cam.clear()
    for worker in list(workers.values()):
        try:
            await worker['ws'].send_json({'type':'settings','settings':snapshot})
        except (ConnectionError,RuntimeError):
            pass
    publish_event({'type':'settings-changed','revision':snapshot['revision']})
    return web.json_response(settings_response())


def publish_event(event):
    for queue in tuple(event_subscribers):
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(event)


async def events_handler(request):
    if not check_token(request):
        return web.Response(status=403)
    response = web.StreamResponse(headers={"Content-Type": "text/event-stream",
                                          "Cache-Control": "no-store", "X-Accel-Buffering": "no"})
    await response.prepare(request)
    queue = asyncio.Queue(maxsize=32)
    event_subscribers.add(queue)
    try:
        await response.write(b": connected\n\n")
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=5)
                await response.write(("data: " + json.dumps(event) + "\n\n").encode())
            except asyncio.TimeoutError:
                await response.write(b": heartbeat\n\n")
    except (ConnectionError, RuntimeError):
        pass
    finally:
        event_subscribers.discard(queue)
    return response


def control_message():
    return {"type": "control", "enabled": enabled, "generation": generation,
            "settings":settings_snapshot(), "preview_quality": preview_quality}


async def control_handler(request):
    global enabled, generation
    if not check_token(request):
        return web.Response(status=403)
    payload = await request.json()
    if type(payload.get("enabled")) is not bool:
        return web.Response(status=400, text="enabled must be boolean")
    enabled = payload["enabled"]
    generation += 1
    CONTROL_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONTROL_PATH.write_text(json.dumps({"enabled": enabled}))
    ann_by_cam.clear()
    write_direct_state(force=True)
    for worker in list(workers.values()):
        try:
            await worker["ws"].send_json(control_message())
        except (ConnectionError, RuntimeError):
            pass
    return web.json_response(control_message())


def camera_hosts():
    hosts = set(raw_by_cam.keys())
    hosts.update(ann_by_cam.keys())
    return sorted(hosts)


async def pull_one(session, host, seqs):
    try:
        async with session.get(
            RUST + "/api/latest/" + host + "?token=" + TOKEN,
            headers={"If-None-Match": f'"raw-{seqs.get(host, 0)}"'}
        ) as r2:
            if r2.status != 200:
                return
            seq_hdr = r2.headers.get("X-Frame-Seq")
            seq = int(seq_hdr) if seq_hdr else (seqs.get(host, 0) + 1)
            if seq == seqs.get(host):
                return
            data = await r2.read()
            if len(data) < 512:
                return
            seqs[host] = seq
            store = raw_by_cam.setdefault(
                host, {"jpg": None, "seq": 0, "ts": 0.0})
            store["jpg"] = data
            store["seq"] = seq
            store["ts"] = time.time()
            stamps_by_cam.setdefault(host, []).append(time.time())
            stamps = stamps_by_cam[host]
            cutoff = time.time() - 5.0
            while stamps and stamps[0] < cutoff:
                stamps.pop(0)
    except Exception:
        await asyncio.sleep(0.2)


async def pull_task():
    global configured_cameras, preview_quality
    timeout = aiohttp.ClientTimeout(total=4)
    seqs = {}
    refresh_at, hosts, fps = 0., [], 10
    async with aiohttp.ClientSession(timeout=timeout,headers={"X-FallGuard-Relay":TOKEN}) as session:
        while True:
            started = time.monotonic()
            write_direct_state()
            try:
                if started >= refresh_at:
                    refresh_at = started + 2
                    async with session.get(RUST + "/api/cameras") as r:
                        cams = await r.json()
                    hosts = [c["host"] for c in cams]
                    configured_cameras = hosts
                    try:
                        preferences = json.loads((DATA_ROOT / 'data/logs/native-ui-settings.json').read_text(encoding='utf-8-sig'))
                        next_quality = preferences.get('quality', 'balanced')
                        fps = 30
                        if next_quality in ('low','balanced','high') and next_quality != preview_quality:
                            preview_quality = next_quality
                            for worker in list(workers.values()):
                                with suppress(ConnectionError, RuntimeError):
                                    await worker['ws'].send_json({'type':'preview-quality','quality':preview_quality})
                    except (OSError, ValueError):
                        fps = 10
                if enabled:
                    await asyncio.gather(*[pull_one(session, h, seqs) for h in hosts
                                          if workers.get(h,{}).get('transport') == 'jpeg'
                                          and time.time()-workers[h].get('seen',0)<10])
            except Exception as e:
                print("pull err:", type(e).__name__, flush=True)
            await asyncio.sleep(max(.01, 1 / fps - (time.monotonic() - started)))


def check_token(request) -> bool:
    return request.query.get("token", "") == TOKEN


async def frame_handler(request):
    if not check_token(request):
        return web.Response(status=403, text="forbidden")
    cam = request.query.get("camera", "")
    store = raw_by_cam.get(cam)
    if not store or not store["jpg"]:
        return web.Response(status=503, text="no frame")
    return web.Response(body=store["jpg"], content_type="image/jpeg",
                        headers={"Cache-Control": "no-store", "X-Frame-Seq": str(store["seq"])})


async def snapshot_handler(request):
    if not check_token(request):
        return web.Response(status=403)
    camera = request.query.get('camera', '')
    if camera not in configured_cameras:
        return web.Response(status=404)
    worker = workers.get(camera)
    if not enabled or not worker or time.time()-worker.get('seen', 0) > 10:
        return web.Response(status=503)
    current = generation
    jpeg = await snapshot_requests.request(worker, current)
    if not jpeg or not enabled or current != generation or workers.get(camera) is not worker:
        return web.Response(status=503)
    return web.Response(body=jpeg, content_type='image/jpeg', headers={'Cache-Control': 'no-store'})


async def diagnostics_handler(request):
    if not check_token(request):
        return web.Response(status=403)
    camera = request.query.get('camera', '')
    if camera not in configured_cameras:
        return web.Response(status=404)
    return web.json_response({'camera':camera,'samples':list(workers.get(camera,{}).get('pose_history',()))},
                             headers={'Cache-Control':'no-store'})


async def ann_handler(request):
    if not check_token(request):
        return web.Response(status=403, text="forbidden")
    cam = request.query.get("camera", "")
    store = ann_by_cam.get(cam)
    if not enabled or not store or not store["jpg"] or time.time() - store["ts"] > 5:
        return web.Response(status=503, text="no annotated frame")
    tag = f'"ann-{store["seq"]}"'
    if request.headers.get('If-None-Match') == tag:
        changed = ann_events.setdefault(cam,asyncio.Event())
        changed.clear()
        try:
            await asyncio.wait_for(changed.wait(),timeout=.08)
        except TimeoutError:
            pass
        store = ann_by_cam.get(cam)
        if not enabled or not store or time.time()-store['ts']>5:
            return web.Response(status=503,text='no annotated frame')
        tag = f'"ann-{store["seq"]}"'
        if request.headers.get('If-None-Match') == tag:
            return web.Response(status=304, headers={'ETag': tag})
    return web.Response(body=store["jpg"], content_type="image/jpeg",
                        headers={"Cache-Control": "no-store",
                                 "X-Ann-Seq": str(store["seq"]), 'ETag': tag})


async def annotated_stream_handler(request):
    if not check_token(request):
        return web.Response(status=403)
    camera = request.query.get("camera", "")
    if camera not in configured_cameras:
        return web.Response(status=404)
    changed = ann_events.setdefault(camera, asyncio.Event())
    response = web.StreamResponse(headers={
        "Content-Type": "multipart/x-mixed-replace; boundary=fgframe",
        "Cache-Control": "no-store",
        "X-Accel-Buffering": "no",
    })
    await response.prepare(request)
    last_frame = None
    deadline = time.monotonic() + 10
    try:
        while enabled and camera in configured_cameras:
            changed.clear()
            store = ann_by_cam.get(camera)
            if store and store["jpg"] is not last_frame and time.time() - store["ts"] < 2:
                jpg = store["jpg"]
                header = f"--fgframe\r\nContent-Type: image/jpeg\r\nContent-Length: {len(jpg)}\r\n\r\n".encode()
                await asyncio.wait_for(response.write(header + jpg + b"\r\n"), timeout=1)
                last_frame = jpg
                deadline = time.monotonic() + 3
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                await asyncio.wait_for(changed.wait(), timeout=min(remaining, .5))
            except TimeoutError:
                pass
    except (ConnectionError, RuntimeError, TimeoutError):
        pass
    return response


async def status_handler(request):
    if not check_token(request):
        return web.Response(status=403, text="forbidden")
    now = time.time()
    cams = []
    for cam in configured_cameras:
        r_store = raw_by_cam.get(cam, {})
        a_store = ann_by_cam.get(cam, {})
        stamps = stamps_by_cam.get(cam, [])
        span = (stamps[-1] - stamps[0]) if len(stamps) > 1 else 0.0
        fps = (len(stamps) - 1) / span if span > 0.5 else 0.0
        worker = workers.get(cam, {})
        connected = bool(worker) and now - worker.get("seen", 0) < 10
        active = enabled and connected and now - a_store.get("ts", 0) < 5
        cams.append({
            "camera": cam,
            "raw_seq": r_store.get("seq", 0),
            "raw_age": round(now - r_store.get("ts", 0), 2),
            "raw_fps": round(fps, 1),
            "ann_seq": a_store.get("seq", 0),
            "ann_age": round(now - a_store.get("ts", 0), 2),
            "connected": connected,
            "active": active,
            "fps": worker.get("fps", 0) if active else 0,
            "persons": worker.get("persons", 0) if active else 0,
            "state": worker.get("state", "OFFLINE") if connected else "OFFLINE",
            "gpu": worker.get("gpu", ""),
            "model": worker.get("model", ""),
            "settings_revision":worker.get('settings',{}).get('revision',-1),
            'decode_to_relay_ms':worker.get('decode_to_relay_ms'),
            'clock_uncertainty_ms':round(worker.get('clock_rtt',0)*500,1) if 'clock_rtt' in worker else None,
            **{key:worker.get(key) for key in ('transport','source_width','source_height','source_seq',
                                               'preview_width','preview_height','preview_quality')},
        })
    body = json.dumps({"ws_clients": ws_clients, "enabled": enabled,
                       "generation": generation,
                       "active": any(c["active"] for c in cams),
                       "connected": any(c["connected"] for c in cams),
                       "cameras": cams})
    return web.Response(body=body, content_type="application/json")


async def ws_handler(request):
    global ws_clients
    if not check_token(request):
        return web.Response(status=403, text="forbidden")
    cam = request.query.get("camera", "")
    if not cam:
        return web.Response(status=400, text="thieu camera")
    ws = web.WebSocketResponse(max_msg_size=16 * 1024 * 1024, heartbeat=25.0)
    await ws.prepare(request)
    ws_clients += 1
    worker = {"ws": ws, "seen": time.time(), "state": "CONNECTING",
              "transport": request.query.get('transport','jpeg')}
    previous = workers.get(cam)
    workers[cam] = worker
    if previous:
        await previous["ws"].close()
    await ws.send_json(control_message())
    print("WS [%s] connected (%d)" % (cam, ws_clients), flush=True)

    async def push_raw():
        last_seq = 0
        clock_at = time.time()
        while not ws.closed:
            if worker.get('transport') == 'rtsp' and time.time()-clock_at >= 2:
                clock_at = time.time()
                await ws.send_json({'type':'clock','sent_at':clock_at})
            store = raw_by_cam.get(cam)
            if worker.get('transport') != 'rtsp' and enabled and store and store["jpg"] and store["seq"] != last_seq and time.time() - store["ts"] < 3:
                last_seq = store["seq"]
                await ws.send_json({"type": "frame", "seq": last_seq,
                                    "generation": generation, "captured_at": store["ts"]})
                await ws.send_bytes(store["jpg"])
            await asyncio.sleep(0.01)

    async def recv_ann():
        result_generation = -1
        result_settings_revision = -1
        pending_photos = set()
        completed_photos = set()
        evidence_ids = {}
        binary_type = None
        selected_photos = set()
        async for msg in ws:
            worker["seen"] = time.time()
            if msg.type == WSMsgType.TEXT:
                payload = json.loads(msg.data)
                if payload.get('type') in ('hello','heartbeat','settings-applied') and isinstance(payload.get('settings'),dict):
                    worker['settings'] = payload['settings']
                kind = payload.get('type')
                if kind == 'heartbeat' and isinstance(payload.get('pose_debug'),list):
                    history=worker.setdefault('pose_history',deque(maxlen=20))
                    history.append({'at':time.time(),'source_seq':payload.get('source_seq'),
                                    'poses':payload['pose_debug'][:5]})
                if kind == 'clock':
                    now = time.time()
                    sent = payload.get('sent_at',0)
                    rtt = now-sent
                    if 0 <= rtt < worker.get('clock_rtt',10):
                        worker['clock_rtt'] = rtt
                        worker['clock_offset'] = (now+sent)/2-payload['gpu_time']
                if kind in ("hello", "heartbeat", "result", "analysis", "preview"):
                    for key in ("state", "fps", "persons", "gpu", "model", 'transport', 'source_width',
                                'source_height','source_seq','preview_width','preview_height','preview_quality'):
                        if key in payload:
                            worker[key] = payload[key]
                if kind == 'snapshot-unavailable':
                    snapshot_requests.deliver(worker, payload, None, generation)
                if kind in ('result','analysis','preview','evidence','snapshot'):
                    binary_type = kind if kind != 'analysis' else None
                    selected_photos = set()
                    pending_photos.clear()
                    result_generation = payload.get("generation", -1)
                    result_settings_revision = payload.get('settings_revision',0)
                    if kind == 'evidence':
                        selected_photos = {evidence_ids.get((payload.get('session_id'),event_id))
                                           for event_id in payload.get('event_ids',[])} - {None}
                                                                              
                                                                              
                    if enabled and result_generation == generation:
                        for event in payload.get("events", []):
                            incident_id = incident_store.record(SimpleNamespace(**event), source_id=cam,
                                                                session_id=payload["session_id"])
                            if event["state"] == "DA NGA" and incident_id:
                                if len(evidence_ids) >= 256:
                                    evidence_ids.clear()
                                evidence_ids[(payload['session_id'],event['event_id'])] = incident_id
                                if incident_id not in completed_photos:
                                    pending_photos.add(incident_id)
                                publish_event({"type": "incident", "incident": {
                                    "id": incident_id, "event_id": event["event_id"], "camera": cam,
                                    "observation": "fall_detected", "source_timestamp": event["timestamp"],
                                    "created_at": datetime.now(timezone.utc).isoformat(),
                                    "acknowledged_at": None, "resolved_at": None}})
            elif (msg.type == WSMsgType.BINARY and binary_type and enabled and result_generation == generation
                  and (binary_type in ('snapshot', 'evidence') or result_settings_revision == settings_snapshot()['revision'])):
                if binary_type == 'snapshot':
                    snapshot_requests.deliver(worker, payload, msg.data, generation)
                    binary_type = None
                    continue
                if binary_type in ('result','preview'):
                    store = ann_by_cam.setdefault(cam, {"jpg": None, "seq": 0, "ts": 0.0})
                    store["jpg"] = msg.data
                    store["seq"] += 1
                    store["ts"] = time.time()
                    ann_events.setdefault(cam,asyncio.Event()).set()
                    if binary_type == 'preview' and 'clock_offset' in worker and isinstance(payload.get('decoded_at'),(int,float)):
                        worker['decode_to_relay_ms'] = round((time.time()-payload['decoded_at']-worker['clock_offset'])*1000,1)
                for incident_id in (selected_photos if binary_type == 'evidence' else pending_photos if binary_type == 'result' else ()):
                    try:
                        if await asyncio.to_thread(save_incident_photo, DATA_ROOT, incident_id, msg.data):
                            if len(completed_photos) >= 256:
                                completed_photos.clear()
                            completed_photos.add(incident_id)
                    except (OSError, ValueError):
                        print("Incident photo could not be saved", flush=True)
                pending_photos.clear()
                binary_type = None
            elif msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING,
                              WSMsgType.ERROR, WSMsgType.CLOSED):
                break

    tasks = [asyncio.create_task(push_raw()), asyncio.create_task(recv_ann())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    except Exception as e:
        print("WS [%s] loop err:" % cam, type(e).__name__, flush=True)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if workers.get(cam) is worker:
            workers.pop(cam, None)
        ws_clients -= 1
    print("WS [%s] disconnected (%d)" % (cam, ws_clients), flush=True)
    return ws


async def files_handler(request):
    if not check_token(request):
        return web.Response(status=403, text="forbidden")
    name = request.match_info.get("name", "")
    allowed = {
        "fall_engine.py",
        "kalman_filter.py",
        "occlusion_evidence.py",
        "partial_landing.py",
        "point_filter.py",
        "appearance.py",
        "ground_plane.py",
        "geometry_constants.py",
    }
    if name not in allowed:
        return web.Response(status=404, text="not found")
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ai", name)
    if not os.path.exists(p):
        return web.Response(status=404, text="file missing")
    with open(p, "rb") as f:
        data = f.read()
    return web.Response(body=data, content_type="text/plain; charset=utf-8")


async def audit_asset_handler(request):
    """Opt-in, read-only transfer of the ten development fixtures to the GPU."""
    if not check_token(request):
        return web.Response(status=403, text='forbidden')
    name = request.match_info['name']
    if name not in {'video.mp4', *(f'video{i}.mp4' for i in range(2,11))}:
        raise web.HTTPNotFound()
    root = request.app['audit_assets']
    source = (root/name).resolve()
    if source.parent != root or not source.is_file():
        raise web.HTTPNotFound()
    return web.FileResponse(source, headers={'Cache-Control':'no-store'})


async def on_start(app):
    global enabled, incident_store, settings_store
    from alerts.incident_store import IncidentStore
    try:
        enabled = bool(json.loads(CONTROL_PATH.read_text()).get("enabled", False))
    except (OSError, ValueError):
        enabled = False
                                                                           
    incident_store = IncidentStore(DATA_ROOT / "data/logs/gpu-incidents.sqlite3")
    settings_store = AISettingsStore(DATA_ROOT / 'data/logs/ai-settings.json')
    app["puller"] = asyncio.create_task(pull_task())


async def on_cleanup(app):
    app["puller"].cancel()
    await asyncio.gather(app["puller"], return_exceptions=True)
    for worker in list(workers.values()):
        await worker["ws"].close()
    if incident_store:
        incident_store.close()


def main() -> None:
    print("relay: GPU control + per-camera worker telemetry", flush=True)
    app = web.Application(client_max_size=2 * 1024 * 1024)
    if audit_assets := os.environ.get('FG_GPU_AUDIT_ASSET_DIR'):
        app['audit_assets'] = Path(audit_assets).resolve()
        app.router.add_get('/audit-assets/{name}', audit_asset_handler)
    from camera.gpu_transport import SourceTransport
    source = SourceTransport(RUST, TOKEN, lambda:configured_cameras, lambda:enabled)
    app.cleanup_ctx.append(source.start)
    app.router.add_get('/source', source.describe)
    app.router.add_get('/rtsp', source.tunnel)
    app.router.add_get("/frame.jpg", frame_handler)
    app.router.add_get('/snapshot.jpg', snapshot_handler)
    app.router.add_get('/diagnostics', diagnostics_handler)
    app.router.add_get("/annotated.jpg", ann_handler)
    app.router.add_get("/annotated.mjpeg", annotated_stream_handler)
    app.router.add_get("/status", status_handler)
    app.router.add_get("/events", events_handler)
    app.router.add_get('/ai-settings',ai_settings_handler)
    app.router.add_put('/ai-settings',ai_settings_handler)
    app.router.add_post("/control", control_handler)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/files/{name}", files_handler)
    from utils.video_routes import register_video_routes
    register_video_routes(app, DATA_ROOT, TOKEN, publish_event, settings_snapshot)
    app.on_startup.append(on_start)
    app.on_cleanup.append(on_cleanup)
    web.run_app(app, host="127.0.0.1", port=PORT, print=None)


if __name__ == "__main__":
    main()
