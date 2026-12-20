"""Run FallGuard's native pose pipeline for authenticated web viewers on CUDA."""
import asyncio
import base64
import io
import json
import math
import os
from pathlib import Path
import struct
import tempfile
import time

import aiohttp
import cv2
import numpy as np
from PIL import Image
import torch
from ultralytics import YOLO

                                                                              
os.environ.setdefault("FG_RELAY_URL", "http://127.0.0.1")
os.environ.setdefault("FG_RELAY_TOKEN", "")
from gpu_worker import CameraWorker
from ai.source_snapshot import encode_video_evidence

ENDPOINT = os.environ.get("FG_WEB_GPU_ENDPOINT", "wss://fallguard.hlounh.workers.dev/api/web-gpu-agent")
ROOT = Path(os.environ.get("FG_WEB_MODEL_DIR", "/marimo"))
STATUS_FILE = Path(os.environ["FG_WEB_GPU_STATUS_FILE"]) if os.environ.get("FG_WEB_GPU_STATUS_FILE") else None
VIDEO_LIMIT = 50 * 1024 * 1024
VIDEO_WINDOW = 2 * 1024 * 1024
VIDEO_DURATION = 600
VIDEO_FPS = 15
VIDEO_CAPTURE_OPTIONS = (
    "protocol_whitelist;file|"
    "format_whitelist;mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,ogg|"
    "enable_drefs;0|use_absolute_path;0|max_streams;8"
)


def write_status(phase, **extra):
    if STATUS_FILE is None:
        return
    STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = STATUS_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps({"phase": phase, "updated_at": time.time(), **extra}))
    temporary.replace(STATUS_FILE)


def analyze(worker, jpeg, captured):
    image = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("Invalid camera frame")
    return analyze_image(worker, image, captured)


def analyze_image(worker, image, captured):
    started = time.monotonic()
    _, _, _, events = worker.infer_frame(image, captured, False)
    height, width = image.shape[:2]
    settings = worker.settings
    tracks = []
    for track in worker.analysis_history[-1][1]:
        if not track.visible:
            continue
        tracks.append({
            "id": track.track_id,
            "box": track.xyxy if settings["overlay_bbox"] else None,
            "points": track.keypoints if settings["overlay_skeleton"] else [],
            "fall": track.state == "DA NGA",
            "confidence": track.confidence if settings["overlay_confidence"] else None,
        })
    return {"ok": True, "width": width, "height": height, "tracks": tracks,
            "falls": [event["event_id"] for event in events if event["state"] == "DA NGA"],
            "infer_ms": round((time.monotonic() - started) * 1000, 1)}


async def in_thread(function, *args):
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


async def scan_video(socket, identifier, source, worker, model_lock):
    capture = cv2.VideoCapture()

    async def send(kind, **values):
        await socket.send_json({"type": kind, "id": identifier, **values})

    try:
        source.flush()
        if not await in_thread(capture.open, source.name, cv2.CAP_FFMPEG):
            raise ValueError("invalid")
        fps = capture.get(cv2.CAP_PROP_FPS)
        length = capture.get(cv2.CAP_PROP_FRAME_COUNT)
        if not math.isfinite(fps) or fps <= 0:
            raise ValueError("invalid")
        if length / fps > VIDEO_DURATION:
            raise ValueError("too_long")
        if capture.get(cv2.CAP_PROP_FRAME_WIDTH) * capture.get(cv2.CAP_PROP_FRAME_HEIGHT) > 4096 * 2160:
            raise ValueError("too_large")
        step = max(1, round(fps / VIDEO_FPS))
        batch = []
        encoded_size = 0
        index = 0
        duration = 0
        width = height = 0
        previous_stamp = -1

        def next_frame():
            for _ in range(step - 1 if index else 0):
                if not capture.grab():
                    return False, None
            return capture.read()

        while True:
            ok, image = await in_thread(next_frame)
            if not ok:
                break
            stamp = capture.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if not math.isfinite(stamp) or stamp <= previous_stamp:
                stamp = max(index / fps, previous_stamp + step / fps)
            previous_stamp = stamp
            if stamp >= VIDEO_DURATION or index >= VIDEO_DURATION * fps:
                raise ValueError("too_long")
            duration = max(duration, stamp + step / fps)
            original = image
            height, width = image.shape[:2]
            if max(width, height) > 960:
                scale = 960 / max(width, height)
                width, height = max(1, round(width * scale)), max(1, round(height * scale))
                image = cv2.resize(image, (width, height), interpolation=cv2.INTER_AREA)
            async with model_lock:
                result = await in_thread(analyze_image, worker, image, stamp)
            if result["falls"]:
                try:
                    jpeg = await in_thread(encode_video_evidence, original)
                except cv2.error:
                    jpeg = None
                await send("video-evidence", at=round(stamp,4), falls=result["falls"],
                           jpeg=base64.b64encode(jpeg).decode("ascii") if jpeg else None)
            for track in result["tracks"]:
                if track["box"]:
                    track["box"] = [round(value, 1) for value in track["box"]]
                track["points"] = [[round(x, 1), round(y, 1), round(c, 2)] for x, y, c in track["points"]]
            frame = [round(stamp, 4), result["tracks"], result["falls"]]
            size = len(json.dumps(frame))
            if batch and (encoded_size + size > 48000 or len(batch) >= 8):
                await send("video-frames", frames=batch, width=width, height=height)
                batch = []
                encoded_size = 0
            batch.append(frame)
            encoded_size += size
            index += step
        if index == 0:
            raise ValueError("invalid")
        if batch:
            await send("video-frames", frames=batch, width=width, height=height)
        await send("video-done", duration=round(duration, 4))
    except asyncio.CancelledError:
        raise
    except Exception as error:
        print("video analysis:", type(error).__name__, flush=True)
        reason = str(error) if isinstance(error, ValueError) and str(error) in ("too_long", "too_large", "invalid") else "processing"
        await send("video-error", reason=reason)
    finally:
        capture.release()
        source.close()


async def serve(socket, pose, people, device):
    cameras = {}
    latest = {}
    settings = {}
    test_videos = set()
    uploads = {}
    scans = {}
    model_lock = asyncio.Lock()
    signal = asyncio.Event()

    async def receive():
        async for message in socket:
            if message.type == aiohttp.WSMsgType.TEXT:
                data = json.loads(message.data)
                identifier = data.get("id", "")
                if data.get("type") == "open":
                    if identifier not in cameras and len(cameras) >= 128:
                        continue
                    worker = cameras.get(identifier)
                    if worker is None:
                        worker = CameraWorker(identifier, pose, model_lock, device,
                                              live=not data.get("video"), person_model=people)
                        worker.inference_size = 640
                        worker.generation = 0
                        cameras[identifier] = worker
                        if data.get("file"):
                            uploads[identifier] = tempfile.NamedTemporaryFile(suffix=".video")
                    if data.get("settings"):
                        settings[identifier] = data["settings"]
                    if data.get("video"):
                        test_videos.add(identifier)
                elif data.get("type") == "close":
                    cameras.pop(identifier, None)
                    latest.pop(identifier, None)
                    settings.pop(identifier, None)
                    test_videos.discard(identifier)
                    source = uploads.pop(identifier, None)
                    if source is not None:
                        source.close()
                                                                                     
                    if identifier in scans:
                        scans[identifier].cancel()
                elif data.get("type") == "video-end" and identifier in uploads:
                    source = uploads.pop(identifier)
                    if source.tell() != data.get("size"):
                        source.close()
                        await socket.send_json({"type":"video-error","id":identifier,"reason":"invalid"})
                        continue
                    worker = cameras[identifier]
                    current = settings.pop(identifier, None)
                    if current is not None:
                        worker.apply_settings({**current, "revision": worker.settings_revision + 1})
                    task = asyncio.create_task(scan_video(socket, identifier, source, worker, model_lock))
                    scans[identifier] = task
                    def finished(done, identifier=identifier):
                        scans.pop(identifier, None)
                        if not done.cancelled():
                            done.exception()
                    task.add_done_callback(finished)
            elif message.type == aiohttp.WSMsgType.BINARY and len(message.data) > 36:
                identifier = message.data[:36].decode("ascii")
                if identifier in uploads:
                    source = uploads[identifier]
                    start = source.tell()
                    if start + len(message.data) - 36 > VIDEO_LIMIT:
                        uploads.pop(identifier).close()
                        await socket.send_json({"type":"video-error","id":identifier,"reason":"invalid"})
                        continue
                    source.write(message.data[36:])
                    stop = source.tell()
                    if stop // VIDEO_WINDOW > start // VIDEO_WINDOW:
                        await socket.send_json({"type":"video-upload","id":identifier,"loaded":stop})
                elif identifier in cameras and identifier not in scans and len(message.data) > 44:
                    sequence = int.from_bytes(message.data[36:40], "big")
                    if identifier in test_videos:
                        if len(message.data) < 52:
                            continue
                        timestamp = struct.unpack_from(">d", message.data, 40)[0]
                        jpeg = message.data[48:]
                    else:
                        timestamp = time.monotonic()
                        jpeg = message.data[40:]
                    latest[identifier] = (sequence, jpeg, timestamp)
                    signal.set()

    async def infer():
        while True:
            await signal.wait()
            if not latest:
                signal.clear()
                continue
                                                                          
                                                                             
            identifier = next(iter(latest))
            sequence, jpeg, timestamp = latest.pop(identifier)
            worker = cameras.get(identifier)
            if worker is None:
                continue
            try:
                current = settings.pop(identifier,None)
                if current is not None:
                    worker.apply_settings({**current,"revision":worker.settings_revision+1})
                if identifier in test_videos:
                    with Image.open(io.BytesIO(jpeg), formats=["JPEG"]) as image:
                        if max(image.size) > 960:
                            raise ValueError("Oversize test frame")
                async with model_lock:
                    result = await in_thread(analyze, worker, jpeg, timestamp)
            except Exception as error:
                print("web inference:", type(error).__name__, flush=True)
                result = {"ok": False}
            if cameras.get(identifier) is worker:
                await socket.send_json({"type": "analysis", "id": identifier, "sequence": sequence, **result})

    tasks = [asyncio.create_task(receive()), asyncio.create_task(infer())]
    try:
        finished, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in finished:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        running_scans = list(scans.values())
        for task in running_scans:
            task.cancel()
        await asyncio.gather(*running_scans, return_exceptions=True)
        for source in uploads.values():
            source.close()


async def main():
    try:
        if not torch.cuda.is_available():
            raise RuntimeError("CUDA is unavailable")
        os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = VIDEO_CAPTURE_OPTIONS
        os.environ["OPENCV_FFMPEG_THREADS"] = "2"
        cv2.setNumThreads(1)
        device = torch.cuda.get_device_name(0)
        write_status("loading-models", gpu=device)
        pose = YOLO(str(ROOT / "yolo26x-pose.pt"), task="pose")
        people = YOLO(str(ROOT / "yolo26m.pt"), task="detect")
        blank = np.zeros((384, 640, 3), dtype=np.uint8)
        for model in (pose, people):
            model.predict(blank, device=0, imgsz=640, verbose=False)
        print("CUDA ready:", device, flush=True)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as http:
            while True:
                try:
                    write_status("connecting", gpu=device)
                    headers = {"Authorization": "Bearer " + os.environ["FG_WEB_GPU_TOKEN"],
                               "X-FG-Video-File": "1", "X-FG-Video-Evidence": "1"}
                    async with http.ws_connect(ENDPOINT,headers=headers,heartbeat=25,max_msg_size=600004) as socket:
                        write_status("connected", gpu=device, pid=os.getpid())
                        print("Web GPU connected", flush=True)
                        await serve(socket,pose,people,device)
                except (aiohttp.ClientError, OSError, TimeoutError) as error:
                    if isinstance(error, aiohttp.WSServerHandshakeError) and getattr(error, "status", None) in (401, 403):
                        write_status("error", gpu=device, reason=f"HTTP {error.status}")
                    else:
                        write_status("reconnecting", gpu=device, reason=type(error).__name__)
                    print("Web GPU reconnect:", type(error).__name__, flush=True)
                await asyncio.sleep(4)
    except Exception as error:
        write_status("error", reason=type(error).__name__)
        raise


if __name__ == "__main__":
    asyncio.run(main())
