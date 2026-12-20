"""Local camera + pretrained pose tracking for experimental sudden-fall detection."""

import argparse
import math
import os
from pathlib import Path
import sys
import time
import uuid

from config import ConfigError, load_settings
from camera.auto_camera import (
    CameraRecovery,
    SecondaryCameraManager,
    SwitchableReader,
    startup_discovery,
)

                                                                           
STATE_PANEL_LABELS = {
    "CONNECTING": "DANG KET NOI",
    "STREAMING": "DANG PHAT HINH",
    "RECONNECTING": "THU KET NOI LAI",
    "EOF": "KET THUC NGUON",
    "ERROR": "LOI NGUON",
    "STOPPED": "DA DUNG",
}


def _ensure_utf8_output():
                                                                               
                                                                          
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass


def parse_args():
    parser = argparse.ArgumentParser(description="IMOU camera — phát hiện nguy cơ ngã bằng --ai.")
    parser.add_argument("--ai", action="store_true", help="Bật pose + theo dõi chuyển động + bộ phát hiện ngã thử nghiệm.")
    parser.add_argument("--fall-config", help="Tệp JSON ghi đè ngưỡng FallConfig; chưa hiệu chỉnh trên dữ liệu thực.")
    parser.add_argument("--ai-fps", type=float, default=15, help="Nhịp AI bình thường (mặc định 15 — max-FPS profile).")
    parser.add_argument("--adaptive", action=argparse.BooleanOptionalAction, default=True,
                        help="Primary-first + lịch xác minh theo rủi ro (mặc định bật; --no-adaptive dùng pipeline cũ).")
    parser.add_argument("--risk-fps", type=float, default=20, help="Nhịp mục tiêu khi nghi ngờ (mặc định 20); không bảo đảm FPS thực.")
    parser.add_argument("--pose-interval", type=float, default=0.15, help="Chu kỳ pose bình thường, giây; tối đa 0.25.")
    parser.add_argument("--verify-interval", type=float, default=0.2, help="Khoảng cách giữa các lần gọi V1/V2 khi nghi ngờ.")
    parser.add_argument("--record-events", action=argparse.BooleanOptionalAction, default=False,
                        help="Bật lưu clip trước/sau sự kiện đã ngã (mặc định không lưu).")
    parser.add_argument("--recall-first", action=argparse.BooleanOptionalAction, default=None,
                        help="Ưu tiên không bỏ sót: mọi nghi ngờ ngã được cảnh báo ngay, kể cả ngã lên "
                             "giường/nệm/ghế/sofa hay đột ngột nằm xuống (mặc định bật; --no-recall-first "
                             "quay lại chế độ xác minh chặt, chặn cảnh báo trên bề mặt cao).")
    parser.add_argument("--event-dir", type=Path, default=Path("data/events"))
    parser.add_argument("--pre-event-seconds", type=float, default=4)
    parser.add_argument("--post-event-seconds", type=float, default=5)
    parser.add_argument("--ai-progress-timeout", type=float, default=30.,
                        help="Dừng nếu nguồn sẵn sàng nhưng AI không xuất mẫu mới trong N giây (mặc định 30).")
    parser.add_argument("--ai-size", type=int, choices=(320, 416, 512, 640), default=416)
    parser.add_argument("--ai-conf", type=float, default=0.4)
    parser.add_argument("--ai-threads", type=int, choices=range(1, 9), default=6,
                        help="Luồng suy luận (mặc định 6 cho CPU 8 nhân).")
    parser.add_argument("--ai-device", choices=("auto", "cpu", "gpu", "npu"), default="cpu",
                        help="Thiết bị suy luận (mặc định cpu: giữ nguyên hành vi và số đo benchmark hiện tại).")
    parser.add_argument("--pose-backend", choices=("yolo", "rtmpose", "onnx", "openvino"), default="openvino",
                        help="Pose backend (default: OpenVINO INT8).")
    parser.add_argument("--pose-model-dir", help="Export directory; defaults to the INT8 pose export for --ai-size.")
    parser.add_argument("--posture-backend", choices=("torch", "onnx", "openvino", "ensemble"), default="openvino",
                        help="Posture backend (default: OpenVINO INT8).")
    parser.add_argument("--posture-model-dir", help="Adaptive: bundle ensemble INT8; --no-adaptive: export của posture backend.")
    parser.add_argument("--smooth-keypoints", action=argparse.BooleanOptionalAction, default=None,
                        help="Enable per-track One Euro filtering; overrides the JSON config.")
    parser.add_argument("--appearance-reid", action="store_true",
                        help="⑨ Bật descriptor ngoại hình (re-ID nhẹ) cho phục hồi dormant "
                             "và tie-break giao cắt; tốn ~1.3ms/người mỗi frame pose.")
    parser.add_argument("--show-status", action=argparse.BooleanOptionalAction, default=True,
                        help="Hiện dòng trạng thái (giây / AI FPS / tình trạng) ở đáy video; "
                             "dùng --no-show-status để ẩn hoàn toàn.")
    parser.add_argument("--preview-out", type=Path, default=None,
                        help="Ghi frame đã annotate ra file JPEG (0.3s/lần) cho dashboard web; "
                             "dùng cùng --headless để chạy không cửa sổ.")
    parser.add_argument("--ground-calibration", type=Path, default=None,
                        help="⑩ File JSON hiệu chuẩn mặt sàn per-camera (homography); "
                             "bật nhánh foreshortening cho strict mode.")
    parser.add_argument("--motion-compensate", action="store_true",
                        help="Compensate global camera shift (PTZ/tracking cameras); untrusted motion downgrades CONFIRMED to SUSPECTED.")
    parser.add_argument("--posture-every", type=int, choices=range(1, 11), default=3,
                        help="Chỉ --no-adaptive: chạy HF mỗi N mẫu khi pose thấy người; 1 = mọi mẫu.")
    parser.add_argument("--posture-stable", type=float, help=argparse.SUPPRESS)
    parser.add_argument("--video", help="Dùng video cục bộ thay cho RTSP.")
    parser.add_argument("--stream", choices=("main", "sub"), help="Chọn luồng IMOU, ghi đè .env/biến môi trường.")
    parser.add_argument("--loop", action="store_true", help="Lặp video cục bộ.")
    parser.add_argument("--headless", action="store_true", help="Không mở cửa sổ; vẫn ghi CSV.")
    parser.add_argument("--duration", type=float, help="Dừng sau N giây, tính cả thời gian kết nối.")
    args = parser.parse_args()
    if not math.isfinite(args.ai_fps) or not 0 < args.ai_fps <= 60:
        parser.error("--ai-fps phải trong (0, 60].")
    if args.adaptive and args.ai_fps < 5:
        parser.error("Adaptive cần --ai-fps >= 5 để không đứt bằng chứng pose.")
    if (not math.isfinite(args.risk_fps) or not 0 < args.risk_fps <= 60
            or args.adaptive and args.risk_fps < args.ai_fps):
        parser.error("--risk-fps phải trong (0, 60] và >= --ai-fps khi adaptive bật.")
    if args.adaptive and args.posture_backend not in ("openvino", "ensemble"):
        parser.error("Adaptive dùng bundle ensemble OpenVINO; thêm --no-adaptive để chọn posture backend khác.")
    if not math.isfinite(args.pose_interval) or not 0 < args.pose_interval <= 0.25:
        parser.error("--pose-interval phải trong (0, 0.25] để giữ liên tục bằng chứng.")
    if not math.isfinite(args.verify_interval) or not 0.05 <= args.verify_interval <= 2:
        parser.error("--verify-interval phải trong [0.05, 2].")
    if any(not math.isfinite(v) or not 0 < v <= 30
           for v in (args.pre_event_seconds, args.post_event_seconds)):
        parser.error("Thời lượng clip trước/sau sự kiện phải trong (0, 30].")
    if not math.isfinite(args.ai_progress_timeout) or args.ai_progress_timeout <= 0:
        parser.error("--ai-progress-timeout phải là số hữu hạn > 0.")
    if not math.isfinite(args.ai_conf) or not 0 < args.ai_conf <= 1:
        parser.error("--ai-conf phải trong (0, 1].")
    if args.duration is not None and (not math.isfinite(args.duration) or args.duration <= 0):
        parser.error("--duration phải là số hữu hạn > 0.")
    if args.loop and not args.video:
        parser.error("--loop chỉ dùng cùng --video.")
    if args.stream and args.video:
        parser.error("--stream chỉ dùng với camera RTSP.")
    export_root = Path(__file__).resolve().parent / "models" / "accel"
    if args.pose_backend == "openvino" and args.pose_model_dir is None:
        args.pose_model_dir = str(export_root / f"pose-{args.ai_size}-int8" / "int8_openvino_model")
    if not args.adaptive and args.posture_backend == "openvino" and args.posture_model_dir is None:
        single = export_root / f"posture-{args.ai_size}-int8" / "int8_openvino_model"
        bundled = export_root / f"ensemble-{args.ai_size}-int8" / "baseline" / "int8_openvino_model"
        args.posture_model_dir = str(single if single.is_dir() else bundled)
    if (args.posture_backend == "ensemble" or args.adaptive) and args.posture_model_dir is None:
        args.posture_model_dir = str(export_root / f"ensemble-{args.ai_size}-int8")
    return args


def run() -> int:
    _ensure_utf8_output()
    args = parse_args()
    try:
        subtype = {"main": 0, "sub": 1}.get(args.stream)
        settings = load_settings(args.video, stream_subtype=subtype)
    except ConfigError as exc:
        print(f"Lỗi cấu hình: {exc}", file=sys.stderr)
        return 2

    try:
        import cv2
        import numpy as np
        from camera.rtsp_reader import LatestFrameReader, StreamState, sanitize_url
        from utils.metrics import FrameCounter, MetricsWriter, model_logs_to_file, setup_logging
        from utils.preview import compose_secondary_tiles, draw_status, fit_preview
        from alerts.incident_store import IncidentStore
        from alerts.monitoring_health import (
            FAULT_STAGES,
            MonitoringHealth,
            fault_code,
            pipeline_state,
        )
    except ImportError:
        print("Thiếu thư viện. Chạy: python -m pip install -r requirements.txt", file=sys.stderr)
        return 2

    reader = None
    ai_worker = None
    fall_writer = None
    fall_engine = None
    recorder = None
    secondary = None
    recovery = None
    last_ai_sequence = None
    track_source_shape = None
    metrics = None
    logger = None
    exit_code = 0
    stage = "logging_startup"
    try:
        from utils.pipeline_progress import InferenceProgress, InferenceStalled
        progress = InferenceProgress(timeout_seconds=args.ai_progress_timeout)
        logger = setup_logging(settings.log_dir)
        metrics = MetricsWriter(settings.log_dir)
        logger.info("Session started source_type=%s headless=%s", "file" if settings.is_file else "RTSP", args.headless)
        logger.check_health()
                                                                            
                                                                              
                                                                           
                                                               
        stage = "incident_startup"
        session_id = uuid.uuid4().hex[:8]
        incidents = None
        health = None
        open_incidents_cache = ()
        try:
            incidents = IncidentStore(settings.log_dir / "incidents.sqlite3")
            health = MonitoringHealth(incidents)
        except Exception as exc:
            incidents = None
            health = None
            logger.warning("Alert store unavailable (%s); continuing without incident persistence.",
                           type(exc).__name__)
        print("Cảnh báo ngã tại máy | Q/Esc hoặc Ctrl+C để dừng."
              if args.ai else "Xem video | Q/Esc hoặc Ctrl+C để dừng.")
        if not settings.is_file:
            from urllib.parse import parse_qs, urlsplit
            selected = parse_qs(urlsplit(settings.source).query).get("subtype", ["unknown"])[0]
                                                                        
            selection = {"0": "MAIN (subtype=0)", "1": "SUB (subtype=1)"}.get(selected, "CUSTOM")
            logger.info("Camera stream: %s", selection)
        counter = FrameCounter()
        last_stream_state = None
        detector = None
        if args.ai:
            stage = "ai_configuration"
            import json
            from ai.device import resolve_device
            from ai.fusion_detector import FusionDetector
            from ai.fall_engine import CONFIRMED_FALL, FallConfig, FallEngine, SUSPECTED_FALL
            from utils.fall_log import FallEventWriter
            config_values = {}
            if args.fall_config:
                config_values = json.loads(Path(args.fall_config).read_text(encoding="utf-8"))
                if not isinstance(config_values, dict):
                    raise ValueError("Fall config must be a JSON object.")
            config_values.setdefault("fallen_label_threshold", args.ai_conf)
            config_values.setdefault("fallen_label_reset_threshold", min(0.3, config_values["fallen_label_threshold"] / 2))
            if args.smooth_keypoints is not None:
                config_values["keypoint_smoothing"] = args.smooth_keypoints
            if args.recall_first is not None:
                config_values["recall_first"] = args.recall_first
                                                                                
                                                                              
            config_values.setdefault("recall_first", True)
                                                                         
                                                                          
                                                        
            ground_plane = None
            if args.ground_calibration:
                from ai.ground_plane import GroundPlane
                ground_plane = GroundPlane.from_dict(json.loads(
                    Path(args.ground_calibration).read_text(encoding="utf-8")))
                logger.info("Ground-plane calibration loaded from %s", args.ground_calibration)
            fall_engine = FallEngine(FallConfig(**config_values), ground_plane=ground_plane)
            recall_first = fall_engine.config.recall_first
            fall_writer = FallEventWriter(settings.log_dir)
            motion_compensated = args.motion_compensate
            if args.motion_compensate:
                from ai.camera_motion import CameraMotionEstimator, MotionCompensatedFallEngine
                fall_engine = MotionCompensatedFallEngine(
                    fall_engine, estimator=CameraMotionEstimator())
            logger.info("Loading pose and posture models (requested device=%s)", args.ai_device)
            stage = "model_loading"
            with model_logs_to_file(logger):
                if args.adaptive:
                    cv2.setNumThreads(1)
                    from ai.adaptive_detector import AdaptiveDetector
                    detector = AdaptiveDetector(
                        confidence=args.ai_conf, image_size=args.ai_size, threads=args.ai_threads,
                        pose_backend=args.pose_backend, pose_model_dir=args.pose_model_dir,
                        posture_model_dir=args.posture_model_dir, normal_fps=args.ai_fps,
                        suspect_fps=args.risk_fps, pose_interval=args.pose_interval,
                        verify_interval=args.verify_interval, recovery_fps=min(6, args.ai_fps),
                        device=args.ai_device, appearance=args.appearance_reid)
                else:
                    detector = FusionDetector(confidence=args.ai_conf, image_size=args.ai_size,
                                          threads=args.ai_threads, posture_every=args.posture_every,
                                          pose_backend=args.pose_backend, pose_model_dir=args.pose_model_dir,
                                          posture_backend=args.posture_backend, posture_model_dir=args.posture_model_dir, device=args.ai_device,
                                          appearance=args.appearance_reid)
            logger.info("AI device requested=%s resolved=%s", args.ai_device,
                        resolve_device(args.ai_device))
            if args.record_events:
                from utils.event_recorder import EventRecorder
                recorder = EventRecorder(args.event_dir, pre_seconds=args.pre_event_seconds,
                                         post_seconds=args.post_event_seconds)
            logger.info("Adaptive scheduling=%s; risk scores are heuristic, not calibrated probabilities", args.adaptive)
            logger.info("Recall-first=%s (alerts on suspicion, furniture falls included)", recall_first)
            logger.info("Inference pose_backend=%s posture_backend=%s posture_every=%s keypoint_smoothing=%s",
                        args.pose_backend, "selective-ensemble-openvino" if args.adaptive else args.posture_backend,
                        "adaptive" if args.adaptive else args.posture_every,
                        fall_engine.config.keypoint_smoothing)
            logger.info("Event log: %s", fall_writer.path)
            if recorder:
                logger.info("Local event clips: %s (pre=%gs post=%gs)",
                            args.event_dir, args.pre_event_seconds, args.post_event_seconds)
        stage = "pipeline_startup"
        analysis_time = 0.0
        offline = settings.is_file and args.ai
        recovery = None
        secondary = SecondaryCameraManager()
        recovery_warned = False
        next_recovery = 0.0
        if not settings.is_file:
            from camera.auto_camera import grace_seconds, merged_env
            print("Tự dò camera: kiểm tra kết nối tới camera hiện tại ...")
            settings, secondary_specs_found = startup_discovery(settings, allow_prompt=True)
            if secondary_specs_found:
                secondary.start(secondary_specs_found)
                print(f"Camera phụ: {len(secondary_specs_found)} luồng (chỉ hiển thị, không chạy AI).")
            recovery = CameraRecovery(
                settings,
                grace=grace_seconds(merged_env()),
                allow_prompt=False,
            )
        if offline:
            from camera.video_reader import VideoAnalysisReader
            reader = VideoAnalysisReader(settings, sample_fps=max(30, args.risk_fps) if args.adaptive else args.ai_fps,
                                         loop_video=args.loop)
            reader.start()
            logger.info("Video decode_sample_fps=%g; inference cadence=%s; playback follows inference speed",
                        reader.sample_fps, "adaptive" if args.adaptive else args.ai_fps)
        else:
            reader = SwitchableReader(settings, loop_video=args.loop)
            reader.start()
        if detector is not None:
            from ai.inference_worker import InferenceWorker, WorkerState
            from utils.ai_preview import draw_detections
            from utils.fall_preview import draw_tracks
            ai_worker = InferenceWorker(reader, detector, max_fps=1000 if offline else args.ai_fps,
                                        stale_seconds=settings.stale_seconds)
            ai_worker.start()
        if health is not None:
            try:
                health.start(sanitize_url(settings.source), session_id,
                             "video" if settings.is_file else "live")
            except Exception as exc:
                logger.warning("Health session start failed (%s); heartbeat disabled.",
                               type(exc).__name__)
        started = time.perf_counter()
        next_report = started
        window = "IMOU | Theo doi nga | Q / Esc de thoat" if args.ai else "IMOU | Giai doan 1 | Q / Esc de thoat"
        source_shape = None
        preview_base = None
        preview_sequence = None
        next_draw = 0.0
        next_preview = 0.0
        preview_height = max(240, round(settings.display_width * 9 / 16))
        stage = "preview_startup"
        if not args.headless:
                                                                                     
            cv2.namedWindow(window, cv2.WINDOW_NORMAL | cv2.WINDOW_FREERATIO)
            cv2.resizeWindow(window, settings.display_width, round(settings.display_width * 9 / 16))
        while True:
            stage = "logging_persistence"
            logger.check_health()
            if recorder:
                recorder.check_health()
            now = time.perf_counter()
            stage = "pipeline_snapshot"
            snapshot = reader.snapshot()
            ai_status = ai_worker.snapshot(snapshot) if ai_worker else None
            stalled = progress.stalled(snapshot, ai_status, now=now,
                                       stale_seconds=settings.stale_seconds, offline=offline) if ai_worker else False
            stage = "inference_progress"
            if stalled:
                raise InferenceStalled()
            if ai_status and ai_status.state == WorkerState.ERROR:
                if health is not None:
                    try:
                        health.record_fault(session_id, "inference_worker", "worker_error")
                    except Exception:
                        pass
                print("Lỗi luồng suy luận [inference_worker]. GIÁM SÁT ĐÃ DỪNG.", file=sys.stderr)
                exit_code = 1
                break
            ai_result = ai_status.result if ai_status else None
            if snapshot.state != last_stream_state:
                last_stream_state = snapshot.state
                stream_message = {
                    StreamState.CONNECTING: "Đang kết nối camera/nguồn video...",
                    StreamState.RECONNECTING: "Mất nguồn hình, đang thử kết nối lại...",
                    StreamState.STREAMING: "Đã nhận hình.",
                }.get(snapshot.state)
                if stream_message:
                    logger.info("Source state: %s", snapshot.state.value)
                    if snapshot.state == StreamState.RECONNECTING:
                        print(stream_message)
            stage = "fall_analysis"
            packet = snapshot.frame
            if recorder and packet is not None and snapshot.state == StreamState.STREAMING:
                recorder.observe(packet.image,
                                 packet.media_time_ms / 1000 if offline else packet.received_at,
                                 packet.sequence)
            if fall_engine is not None:
                events = ()
                if ai_result is not None and ai_result.source_sequence != last_ai_sequence:
                    last_ai_sequence = ai_result.source_sequence
                    new_analysis_time = ai_result.source_media_ms / 1000 if offline else ai_result.source_received_at
                    if offline and new_analysis_time < analysis_time:
                        fall_engine = FallEngine(fall_engine.config, ground_plane=ground_plane)
                        if motion_compensated:
                            fall_engine = MotionCompensatedFallEngine(fall_engine, estimator=CameraMotionEstimator())
                    analysis_time = new_analysis_time
                    frame = getattr(ai_result, "source_image", None)
                    if frame is None and packet is not None and packet.sequence == ai_result.source_sequence:
                        frame = packet.image
                    pose_observed = (getattr(ai_result, "metadata", None) or {}).get("pose_observed", True)
                                                                              
                                                                                   
                    if pose_observed:
                        events = fall_engine.update(ai_result.detections, analysis_time,
                                                ai_result.source_shape,
                                                **({"frame": frame} if motion_compensated else {}))
                        track_source_shape = ai_result.source_shape
                        if args.adaptive:
                            detector.feedback(fall_engine.snapshot(analysis_time), analysis_time)
                    if offline:
                        reader.acknowledge(ai_result.source_sequence)
                elif ai_result is None and not offline:
                    events = fall_engine.mark_unobserved(now, reason="camera_or_inference_unavailable")
                stage = "event_log"
                for event in events:
                    fall_writer.write(event)
                    if incidents is not None:
                        stage = "incident_persistence"
                        try:
                            incidents.record(event, source_id=sanitize_url(settings.source),
                                             session_id=session_id)
                        except Exception:
                            logger.warning("Incident persistence failed.", exc_info=False)
                    if event.state in (SUSPECTED_FALL, CONFIRMED_FALL):
                                                                                
                        print(f"[CANH BAO] {event.state} — track {event.track_id} "
                              f"tại {event.timestamp:.1f}s ({event.reason})", flush=True)
                    if recorder and (event.state == CONFIRMED_FALL
                                     or (recall_first and event.state == SUSPECTED_FALL)):
                        recorder.trigger(event)
            tracks = fall_engine.snapshot(analysis_time if offline else now) if fall_engine else ()
            age = max(0, now - packet.received_at) if packet else None
            fresh = (
                packet is not None
                and (offline or age <= settings.stale_seconds)
                and snapshot.state == StreamState.STREAMING
            )
            is_new = fresh and packet.sequence > counter.last_sequence
            if packet is not None and source_shape != packet.image.shape[:2]:
                source_shape = packet.image.shape[:2]
                preview_height = max(1, round(source_shape[0] * settings.display_width / source_shape[1]))
                logger.info("Decoded frame: %sx%s", source_shape[1], source_shape[0])
                if not args.headless:
                    cv2.resizeWindow(window, settings.display_width, preview_height)
            stage = "preview"
            if (not args.headless or args.preview_out) and now >= next_draw:
                next_draw = now + 1 / 30
                width = settings.display_width
                if fresh:
                    if preview_sequence != packet.sequence:
                        preview_base = cv2.resize(packet.image, (width, preview_height))
                        preview_sequence = packet.sequence
                    image = preview_base.copy()
                                                                                  
                    if (ai_result and ai_result.source_shape == tuple(packet.image.shape)
                            and ai_result.source_sequence <= packet.sequence):
                        draw_detections(image, ai_result, boxes=False, tracks=tracks)
                else:
                    image = np.zeros((preview_height, width, 3), dtype=np.uint8)
                labels = [STATE_PANEL_LABELS.get(snapshot.state.value, snapshot.state.value)
                          if not offline else ""]
                if offline:
                                                                                 
                    labels[0] += f"{analysis_time:.1f}s"
                elif not fresh:
                    labels[0] += " | MAT HINH"
                elif not offline and getattr(snapshot, "is_frozen", False):
                                                                              
                                                                   
                    labels[0] += " | HINH KHONG DOI (CHUA RO)"
                if ai_status:
                    labels[0] += f" | AI {ai_status.inference_fps:.1f} FPS"
                    if not tracks:
                        labels.append("KHONG CO NGUOI")
                    elif any(not track.visible for track in tracks):
                        labels.append("BI CHE")
                    elif any(not track.observation_quality for track in tracks):
                        labels.append("BANG CHUNG YEU")
                                                                           
                                                                             
                                                                        
                                                                         
                                                           
                banner_colors = None
                unacknowledged = [row for row in open_incidents_cache
                                  if row.get("acknowledged_at") is None]
                if unacknowledged:
                    latest = unacknowledged[0]
                                                                                
                    labels.insert(0, f"CANH BAO NGA CHUA XU LY: {len(unacknowledged)} "
                                     f"({latest['event_id']}) - NHAN A DE XAC NHAN")
                    banner_colors = [(0, 0, 255)] + [None] * (len(labels) - 1)
                draw_status(image, labels, colors=banner_colors)
                                                                  
                if (fresh and fall_engine is not None
                        and track_source_shape == tuple(packet.image.shape)):
                    draw_tracks(image, tracks, track_source_shape)
                if secondary is not None and len(secondary):
                    image = compose_secondary_tiles(image, secondary.tiles(), width)
                viewport = (-1, -1, -1, -1)
                if not args.headless:
                    viewport = cv2.getWindowImageRect(window)
                _, _, viewport_width, viewport_height = viewport
                if viewport_width > 0 and viewport_height > 0:
                    image = fit_preview(image, viewport_width, viewport_height)
                if args.preview_out is not None:
                    if now >= next_preview:
                        next_preview = now + 0.08
                        try:
                            tmp_path = args.preview_out.parent / (args.preview_out.stem + ".tmp.jpg")
                            if cv2.imwrite(str(tmp_path), image, [int(cv2.IMWRITE_JPEG_QUALITY), 75]):
                                for _ in range(25):
                                    try:
                                        os.replace(str(tmp_path), str(args.preview_out))
                                        break
                                    except PermissionError:
                                        time.sleep(0.02)
                        except Exception:
                            pass
                if not args.headless:
                    cv2.imshow(window, image)
                    if is_new:
                        counter.record(packet.sequence, time.perf_counter())
                    key = cv2.waitKey(1) & 0xFF
                    if key in (27, ord("q"), ord("Q")):
                        break
                    if key in (ord("a"), ord("A")) and incidents is not None:
                                                                                 
                                                                                  
                                                       
                        unacknowledged = [row for row in open_incidents_cache
                                          if row.get("acknowledged_at") is None]
                        if unacknowledged:
                            try:
                                incidents.acknowledge(unacknowledged[0]["id"])
                                print(f"Đã xác nhận cảnh báo {unacknowledged[0]['event_id']} "
                                      f"(còn {len(unacknowledged) - 1} chưa xử lý).")
                            except Exception:
                                logger.warning("Incident acknowledgement failed.", exc_info=False)
                    if cv2.getWindowProperty(window, cv2.WND_PROP_VISIBLE) < 1:
                        break
                elif is_new:
                    counter.record(packet.sequence, time.perf_counter())

            if now >= next_report:
                stage = "metrics_persistence"
                metrics.write(snapshot, counter, settings.stale_seconds, ai_status,
                              tracks if fall_engine else None)
                next_report = now + settings.metrics_interval_seconds
                if incidents is not None:
                    stage = "incident_persistence"
                    try:
                        open_incidents_cache = incidents.open_incidents(
                            sanitize_url(settings.source))
                    except Exception:
                        logger.warning("Incident query failed.", exc_info=False)
                if health is not None:
                    stage = "health_persistence"
                    try:
                        health.update(session_id, pipeline_state(
                            snapshot, ai_status, now=now,
                            stale_seconds=settings.stale_seconds, offline=offline))
                    except Exception:
                        logger.warning("Health heartbeat failed.", exc_info=False)
            if now >= next_recovery:
                next_recovery = now + 1.0
                if recovery is not None and fresh:
                    recovery.mark_fresh()
                outcome = recovery.poll() if recovery is not None else None
                if outcome is not None:
                    if ai_worker:
                        ai_worker.invalidate(lambda: reader.swap(outcome.main))
                    else:
                        reader.swap(outcome.main)
                    counter = FrameCounter()
                    preview_sequence = None
                    source_shape = None
                    if recorder:
                        recorder.reset()
                    if fall_engine is not None:
                        fall_engine = FallEngine(fall_engine.config, ground_plane=ground_plane)
                        if motion_compensated:
                            fall_engine = MotionCompensatedFallEngine(fall_engine, estimator=CameraMotionEstimator())
                        track_source_shape = None
                        last_ai_sequence = None
                    secondary.swap(list(outcome.secondaries))
                    settings = outcome.main
                    logger.info("Auto-discovery switched main camera to %s", outcome.host)
                    print(f"Đã chuyển camera chính sang {outcome.host}"
                          + (f" (+{len(outcome.secondaries)} camera phụ)" if outcome.secondaries else ""))
                    continue
                if recovery is not None and not fresh and recovery.should_trigger(now):
                    if recovery.begin_scan():
                        print("Mất hình quá lâu — đang quét LAN tìm camera khác...")
                elif recovery is not None and recovery.scanning():
                    if not recovery_warned:
                        print("Đang quét LAN để tìm camera thay thế...")
                        recovery_warned = True
            if snapshot.state in {StreamState.EOF, StreamState.ERROR}:
                logger.info("Source stopped: %s", snapshot.state.value)
                if snapshot.frames_received == 0 or snapshot.state == StreamState.ERROR:
                    print(f"Lỗi nguồn video: {snapshot.state.value}", file=sys.stderr)
                    exit_code = 1
                break
            if args.duration is not None and now - started >= args.duration:
                break
            time.sleep(0.005)
    except KeyboardInterrupt:
        if logger:
            logger.info("Session interrupted")
    except Exception as exc:
                                                                           
        error_type = type(exc).__name__
        if error_type == "InferenceStalled":
            print("AI không xuất mẫu mới trong thời hạn cấu hình; chưa có supervisor tự khởi động lại.", file=sys.stderr)
        print(f"Lỗi vận hành [{stage}] ({error_type}). GIÁM SÁT ĐÃ DỪNG. Kiểm tra thư viện, checkpoint model, quyền ghi log và codec. "
              "Thử bỏ --ai hoặc thêm --headless để tách lỗi AI/hiển thị.", file=sys.stderr)
        if logger:
            try:
                logger.error("Session failed stage=%s error_type=%s; raw exception omitted to protect credentials.",
                             stage, error_type)
            except Exception:
                pass
        if health is not None:
            try:
                if error_type == "InferenceStalled":
                    health.record_fault(session_id, "inference_progress", "inference_stalled")
                elif stage in FAULT_STAGES:
                    health.record_fault(session_id, stage, fault_code(exc))
            except Exception:
                pass
        exit_code = 1
    finally:
        if health is not None:
            try:
                health.update(session_id, "FAILED" if exit_code else "STOPPED")
            except Exception:
                pass
        from utils.cleanup import cleanup_resources
        actions = []
        if ai_worker:
            actions.append(("AI worker", lambda: ai_worker.stop(timeout=5)))
        if reader:
            actions.append(("video reader", reader.stop))
            if metrics:
                actions.append(("final metrics", lambda: metrics.write(
                    reader.snapshot(), counter, settings.stale_seconds,
                    ai_worker.snapshot() if ai_worker else None)))
        if recorder:
            actions.append(("event recorder", recorder.close))
        if metrics:
            actions.append(("metrics file", metrics.close))
        if secondary:
            actions.append(("secondary cameras", secondary.stop))
        if fall_writer:
            actions.append(("event journal", fall_writer.close))
        if incidents:
            actions.append(("incident store", incidents.close))
        if not args.headless:
            actions.append(("preview windows", cv2.destroyAllWindows))
        if not cleanup_resources(actions):
            exit_code = 1
        if logger:
            if not cleanup_resources((("session log", lambda: logger.info("Session cleanup exit_code=%d", exit_code)),
                                      ("session log file", logger.close))):
                exit_code = 1
    return exit_code


if __name__ == "__main__":
    raise SystemExit(run())
