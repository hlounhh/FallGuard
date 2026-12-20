"""Background CUDA pose worker for cloud_relay.py; no notebook cells required.

Run beside ai/ and the official YOLO26 pose and person-detector checkpoints.
FG_RELAY_URL and FG_RELAY_TOKEN configure the authenticated relay connection.
Fresh poses are checked directly; the user can optionally require verification time.
"""

import asyncio
from collections import deque
from dataclasses import asdict, replace
from functools import partial
import json
import logging
import os
from pathlib import Path
import time
import uuid

import aiohttp
import cv2
import numpy as np
import torch
from ultralytics import YOLO
from ultralytics.cfg import DEFAULT_CFG_DICT

from ai.fall_engine import PersonObservation
from ai.instant_fall import InstantFallEngine, pose_rule
from ai.pose_overlay import draw_pose_overlay, PoseOverlayTracker, preview_tracks, preview_tracks_when_ready
from ai.video_jobs import run_video_jobs
from ai.runtime_settings import DEFAULT_AI_SETTINGS, settings_from_wire
from ai.person_verifier import supported_pose, verify_people
from ai.preview_quality import PROFILES, normalize_quality, render_preview
from ai.rtsp_ingest import ingest
from ai.pose_input import prepare_pose_input
from ai.pose_recovery import PoseRecovery

log = logging.getLogger("fallguard.gpu")
RELAY = os.environ["FG_RELAY_URL"].rstrip("/")
TOKEN = os.environ["FG_RELAY_TOKEN"]
MODEL = Path(os.environ.get("FG_GPU_MODEL", "yolo26x-pose.pt"))
PERSON_MODEL = Path(os.environ.get("FG_GPU_PERSON_MODEL", str(MODEL.with_name("yolo26m.pt"))))
PRECISION = {"quantize": 16} if "quantize" in DEFAULT_CFG_DICT else {"half": True}


class CameraWorker:
    def __init__(self, host, model, model_lock, gpu, *, live=True, person_model=None):
        self.host, self.model, self.model_lock, self.gpu = host, model, model_lock, gpu
        if person_model is None:
            raise ValueError("A person verifier model is required")
        self.person_model = person_model
        self.live = live
        self.preview_quality = 'balanced'
        self.source_shape = (0, 0)
        self.source_seq = 0
        self.latest_source = None
        self.preview_frames = asyncio.Queue(maxsize=3)
        self.latest_analysis = None
        self.evidence_jpg = None
        self.preview_shape = (0, 0)
        self.inference_size = 1280 if live else 640
        self.detection_confidence = 0.4
        self.jpeg_quality = 90 if live else 80
        self.pending = asyncio.Queue(maxsize=1)
        self.enabled = False
        self.generation = -1
        self.fps = 0.0
        self.persons = 0
        self.state = "READY"
        self.result_times = deque()
        self.analysis_ready = asyncio.Event()
        self.settings = dict(DEFAULT_AI_SETTINGS)
        self.settings_revision = 0
        self.reset_engine()

    def reset_engine(self):
        self.engine = InstantFallEngine(self.settings['verify_seconds'],
                                        alert_on_lying=self.settings['alert_on_lying'])
        self.session_id = str(uuid.uuid4())
        self.result_times.clear()
        self.latest_analysis = None
        self.analysis_history = deque(maxlen=12)
        self.pose_debug = []
        self.pose_recovery = PoseRecovery()
        self.pose_recovery.MAX_REGIONS = 1
        self.overlay_tracker = PoseOverlayTracker()

    def settings_wire(self):
        return {**self.settings,'revision':self.settings_revision}

    def apply_settings(self,value):
        settings,revision = settings_from_wire(value)
        self.engine.set_verify_seconds(settings['verify_seconds'])
        self.engine.set_alert_on_lying(settings['alert_on_lying'])
        self.settings,self.settings_revision = settings,revision

    def infer(self, data, timestamp):
        frame = data if isinstance(data, np.ndarray) else cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
        return self.infer_frame(frame, timestamp)

    def infer_frame(self, frame, timestamp, render=True):
        if frame is None:
            raise ValueError("Invalid JPEG")
        inference_frame, inference_size, _ = prepare_pose_input(frame, self.inference_size)
        with torch.inference_mode():
            result = self.model.predict(inference_frame, device=0, imgsz=inference_size,
                                        conf=self.detection_confidence,
                                        verbose=False, max_det=20, **PRECISION)[0]
        observations = []
        if result.boxes is not None and result.keypoints is not None:
            for box, points in zip(result.boxes.data.cpu().tolist(),
                                   result.keypoints.data.cpu().tolist()):
                if len(points) == 17:
                    observations.append(PersonObservation(
                        tuple(box[:4]), box[4], keypoints=tuple(map(tuple, points)),
                        posture_observed=False))
        observations = [person for person in observations if supported_pose(person, frame.shape)]
        person_boxes = []
        if observations:
            with torch.inference_mode():
                people = self.person_model.predict(inference_frame, device=0, imgsz=inference_size,
                                                   conf=.25, classes=[0], verbose=False,
                                                   max_det=20, **PRECISION)[0]
            person_boxes = people.boxes.data.cpu().tolist()
            observations = verify_people(observations, person_boxes, frame.shape)
        def infer_recovery(bounds, rotation):
            x1,y1,x2,y2=bounds
            region=inference_frame[y1:y2,x1:x2]
            if rotation:
                region=cv2.rotate(region,cv2.ROTATE_90_CLOCKWISE if rotation==90 else cv2.ROTATE_90_COUNTERCLOCKWISE)
                                                                              
                                                                               
                                                                      
            with torch.inference_mode():
                result=self.model.predict(region,device=0,imgsz=640,rect=False,
                    conf=self.detection_confidence,verbose=False,max_det=5,**PRECISION)[0]
                people=self.person_model.predict(region,device=0,imgsz=640,rect=False,
                    conf=.25,classes=[0],verbose=False,max_det=5,**PRECISION)[0]
            proposals=[]
            if result.boxes is not None and result.keypoints is not None:
                for box,points in zip(result.boxes.data.cpu().tolist(),result.keypoints.data.cpu().tolist()):
                    if len(points)==17:
                        proposals.append(PersonObservation(tuple(box[:4]),box[4],
                            keypoints=tuple(map(tuple,points)),posture_observed=False))
            return proposals,people.boxes.data.cpu().tolist() if people.boxes is not None else []
        observations=self.pose_recovery.recover(observations,timestamp,frame.shape,infer_recovery,
                                                global_detections=person_boxes)

        events = self.engine.update(observations, timestamp, frame.shape)
        tracks = self.engine.snapshot(timestamp)
        self.pose_debug = [{"track_id":t.track_id,"state":t.state,"box":list(t.xyxy),
                           "keypoints":list(t.keypoints),"confidence":t.confidence,
                           "raw_rule":pose_rule(PersonObservation(t.xyxy,t.confidence,keypoints=t.keypoints))[0],
                           "floor_known":self.engine._tracks[t.track_id].floor_verified,
                           "observed_seconds":round(self.engine._tracks[t.track_id].confirmation.observed,3)}
                          for t in tracks if t.visible][:5]
        self.latest_analysis = (timestamp, tracks, dict(self.settings), self.settings_revision,
                                self.generation, frame.shape[:2])
        display_tracks = self.overlay_tracker.update(tracks, timestamp,
                            (self.settings_revision, self.generation, frame.shape[:2]))
        self.analysis_history.append((timestamp, display_tracks, None, self.settings_revision,
                                      self.generation, frame.shape[:2]))
        self.evidence_jpg = None
        if self.live and any(event.state == 'DA NGA' for event in events):
            canvas = draw_pose_overlay(frame, tracks, self.settings)
            ok, encoded = cv2.imencode('.jpg', canvas, [cv2.IMWRITE_JPEG_QUALITY,95])
            if not ok:
                raise ValueError('Evidence encoding failed')
            self.evidence_jpg = encoded.tobytes()
        jpg = None
        if render:
            jpeg_quality = self.jpeg_quality
            if self.live:
                width, _, jpeg_quality = PROFILES[self.preview_quality]
                height, source_width = frame.shape[:2]
                scale = min(1., width / source_width)
                if scale < 1:
                    frame = cv2.resize(frame, (round(source_width*scale), round(height*scale)), interpolation=cv2.INTER_AREA)
                    tracks = [replace(track, xyxy=tuple(v*scale for v in track.xyxy),
                                      keypoints=tuple((x*scale,y*scale,c) for x,y,c in track.keypoints)) for track in tracks]
            canvas = draw_pose_overlay(frame, tracks, self.settings)
            self.preview_shape = canvas.shape[:2]
            ok, encoded = cv2.imencode(".jpg", canvas, [cv2.IMWRITE_JPEG_QUALITY, jpeg_quality])
            if not ok:
                raise ValueError("JPEG encoding failed")
            jpg = encoded.tobytes()
        priority = {"DA NGA": 3, "NGHI NGO": 2, "MAT DAU": 1, "BINH THUONG": 0}
        state = max((t.state for t in tracks), key=lambda s: priority.get(s, 0), default="BINH THUONG")
        return jpg, len(observations), state, [asdict(e) for e in events]

    def source_wire(self):
        return {'transport':'rtsp','source_width':self.source_shape[1],
                'source_height':self.source_shape[0], 'source_seq':self.source_seq,
                'preview_width':self.preview_shape[1],'preview_height':self.preview_shape[0],
                'preview_quality':self.preview_quality}

    async def run(self, session):
        while True:
            try:
                await self.connect(session)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                                                                              
                log.warning("Camera %s reconnect: %s", self.host, type(exc).__name__)
            await asyncio.sleep(2)

    async def connect(self, session):
        self.reset_engine()
        while not self.pending.empty():
            self.pending.get_nowait()
        while not self.preview_frames.empty():
            self.preview_frames.get_nowait()
        url = RELAY.replace("https://", "wss://").replace("http://", "ws://") + "/ws"
        async with session.ws_connect(url, params={"token": TOKEN, "camera": self.host, "transport":"rtsp"},
                                      heartbeat=20, max_msg_size=16*1024*1024) as ws:
            send_lock = asyncio.Lock()
            from ai.preview_flow import PreviewFlow
            flow = PreviewFlow()
            receipt = 0

            async def send(payload, jpg=None):
                async with send_lock:
                    await ws.send_json(payload)
                    if jpg is not None:
                        await ws.send_bytes(jpg)

            await ws.send_json({"type": "hello", "preview_ack":True, "gpu": self.gpu, "model": MODEL.name,
                                "state": "READY", "session_id": self.session_id,
                                "settings":self.settings_wire(), **self.source_wire()})
            log.info("Camera %s connected on %s", self.host, self.gpu)

            async def receive():
                metadata = None
                async for message in ws:
                    if message.type == aiohttp.WSMsgType.TEXT:
                        payload = json.loads(message.data)
                        if payload.get('type') == 'preview-ack':
                            flow.acknowledge(payload.get('receipt'), time.monotonic())
                            continue
                        if payload.get('type') == 'clock':
                            await send({'type':'clock','sent_at':payload['sent_at'],'gpu_time':time.time()})
                        if payload.get("type") == "control":
                            self.preview_quality = normalize_quality(payload.get('preview_quality','balanced'))
                            self.enabled = payload["enabled"]
                            self.generation = payload["generation"]
                            self.state = "STARTING" if self.enabled else "READY"
                            self.fps = 0.0
                            metadata = None
                                                                                
                            async with self.model_lock:
                                if 'settings' in payload:
                                    self.apply_settings(payload['settings'])
                                self.reset_engine()
                            await send({'type':'settings-applied','settings':self.settings_wire()})
                            while not self.pending.empty():
                                self.pending.get_nowait()
                        elif payload.get('type') == 'preview-quality':
                            async with self.model_lock:
                                self.preview_quality = normalize_quality(payload['quality'])
                        elif payload.get('type') == 'settings':
                            async with self.model_lock:
                                self.apply_settings(payload['settings'])
                            await send({'type':'settings-applied','settings':self.settings_wire()})
                        elif payload.get('type') == 'snapshot':
                            from ai.source_snapshot import send_source_snapshot
                            await send_source_snapshot(self, payload, send)
                        elif payload.get("type") == "frame":
                            metadata = payload
                    elif message.type == aiohttp.WSMsgType.BINARY and metadata:
                        if self.pending.full():
                            self.pending.get_nowait()
                        self.pending.put_nowait((message.data, metadata, time.monotonic()))
                        metadata = None

            async def process():
                while True:
                    data, meta, received = await self.pending.get()
                    if not isinstance(data, np.ndarray):
                        continue
                    version = meta["generation"]
                    if not self.enabled or version != self.generation:
                        continue
                    async with self.model_lock:
                        if not self.enabled or version != self.generation:
                            continue
                                                                               
                                                                              
                        if not self.pending.empty():
                            latest, latest_meta, latest_received = self.pending.get_nowait()
                            if isinstance(latest, np.ndarray) and latest_meta["generation"] == version:
                                data, received = latest, latest_received
                        if time.monotonic()-received > .3:
                            continue
                        settings_revision = self.settings_revision
                        inference = asyncio.create_task(asyncio.to_thread(self.infer_frame, data, received, False))
                        try:
                            jpg, persons, state, events = await asyncio.shield(inference)
                        except asyncio.CancelledError:
                                                                                 
                                                                                
                            await inference
                            raise
                        evidence_jpg = self.evidence_jpg
                    self.analysis_ready.set()
                    if not self.enabled or version != self.generation or time.monotonic()-received > 3:
                        continue
                    now = time.monotonic()
                    self.result_times.append(now)
                    while len(self.result_times) > 2 and self.result_times[0] < now-2:
                        self.result_times.popleft()
                    span = now-self.result_times[0]
                    self.fps = round((len(self.result_times)-1)/span, 1) if span > 0 else 0.
                    self.persons, self.state = persons, state
                    await send({"type": "analysis", "generation": version,
                                        "settings_revision":settings_revision,
                                        "fps": self.fps, "persons": persons, "state": state,
                                        "events": events, "session_id": self.session_id,
                                        **self.source_wire()})
                    if evidence_jpg is not None:
                        await send({'type':'evidence','generation':version,
                                    'settings_revision':settings_revision,'session_id':self.session_id,
                                    'event_ids':[event['event_id'] for event in events if event['state']=='DA NGA']}, evidence_jpg)

            async def preview():
                nonlocal receipt
                last_seq = -1
                next_send = 0.
                while True:
                    source = await self.preview_frames.get()
                    while not self.preview_frames.empty():
                        source = self.preview_frames.get_nowait()
                    if not flow.allow(time.monotonic()):
                        continue
                    await asyncio.sleep(max(0.,next_send-time.monotonic()))
                    while not self.preview_frames.empty():
                        source = self.preview_frames.get_nowait()
                    started = time.monotonic()
                    if self.enabled and source is not None:
                        frame, version, seq, decoded = source
                        if seq != last_seq and version == self.generation and started-decoded < .15:
                            last_seq = seq
                            revision = self.settings_revision
                            tracks = await preview_tracks_when_ready(self.analysis_history, self.analysis_ready,
                                                    decoded, revision, version, frame.shape[:2])
                            jpg, shape = await asyncio.to_thread(render_preview, frame, tracks,
                                                                dict(self.settings), "low" if started < flow.reduced_until else self.preview_quality)
                            if (self.enabled and version == self.generation and revision == self.settings_revision
                                    and time.monotonic()-decoded < .2):
                                self.preview_shape = shape
                                receipt += 1
                                flow.sent(receipt, time.monotonic())
                                await send({'type':'preview','receipt':receipt,'generation':version,'settings_revision':revision,
                                            'decoded_at':time.time()-(time.monotonic()-decoded),
                                            'frame_seq':seq,'decode_to_send_ms':round((time.monotonic()-decoded)*1000,1),
                                            **self.source_wire()},jpg)
                                next_send = started+1/30

            async def heartbeat():
                while True:
                    await send({"type": "heartbeat", "state": self.state,
                                        "fps": self.fps, "persons": self.persons,
                                        "settings":self.settings_wire(), "pose_debug":self.pose_debug, **self.source_wire()})
                    await asyncio.sleep(2)

            tasks = [asyncio.create_task(f()) for f in (receive, process, preview, heartbeat)]
            tasks.append(asyncio.create_task(ingest(self, session, RELAY, TOKEN)))
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)


async def main():
    cv2.setNumThreads(1)
    torch.set_num_threads(2)
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA is unavailable; refusing CPU fallback")
    if not MODEL.is_file():
        raise FileNotFoundError(MODEL)
    if not PERSON_MODEL.is_file():
        raise FileNotFoundError(PERSON_MODEL)
    gpu = torch.cuda.get_device_name(0)
    log.info("Loading %s on %s", MODEL.name, gpu)
    model = YOLO(str(MODEL), task="pose")
    person_model = YOLO(str(PERSON_MODEL), task="detect")
    if model.task != "pose" or person_model.task != "detect" or person_model.names.get(0) != "person":
        raise RuntimeError("Expected COCO pose and person-detector models")
    await asyncio.to_thread(model.predict, np.zeros((640, 640, 3), dtype=np.uint8),
                            device=0, verbose=False, **PRECISION)
    await asyncio.to_thread(person_model.predict, np.zeros((640, 640, 3), dtype=np.uint8),
                            device=0, classes=[0], verbose=False, **PRECISION)
    model_lock = asyncio.Lock()
    workers = {}
    video_jobs = asyncio.create_task(run_video_jobs(
        model,model_lock,gpu,partial(CameraWorker,live=False,person_model=person_model),RELAY,TOKEN))
    import ssl
    context = ssl.create_default_context(cafile=os.environ.get('FG_RELAY_CA_FILE'))
    if os.environ.get('FG_RELAY_CA_FILE'):
                                                                             
                                                                      
        context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=context),timeout=aiohttp.ClientTimeout(total=20)) as session:
        try:
            while True:
                try:
                    async with session.get(RELAY + "/status", params={"token": TOKEN}) as response:
                        response.raise_for_status()
                        status = await response.json()
                    hosts = {c["camera"] for c in status["cameras"]}
                    for host in list(workers):
                        if host not in hosts:
                            workers.pop(host).cancel()
                    for host in hosts:
                        if host not in workers:
                            worker = CameraWorker(host, model, model_lock, gpu, person_model=person_model)
                            workers[host] = asyncio.create_task(worker.run(session))
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    log.warning("Relay unavailable; retrying")
                await asyncio.sleep(3)
        finally:
            video_jobs.cancel()
            for task in workers.values():
                task.cancel()
            await asyncio.gather(video_jobs,*workers.values(), return_exceptions=True)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(main())
