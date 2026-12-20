"""Single-owner capture worker with a one-frame mailbox (no frame queue)."""

from collections import deque
from dataclasses import dataclass
from enum import Enum
import logging
import math
import re
import threading
import time
from typing import Any, Callable

from config import Settings

logger = logging.getLogger(__name__)


class StreamState(str, Enum):
    CONNECTING = "CONNECTING"
    STREAMING = "STREAMING"
    RECONNECTING = "RECONNECTING"
    EOF = "EOF"
    ERROR = "ERROR"
    STOPPED = "STOPPED"


@dataclass(frozen=True)
class FramePacket:
                                                                            
    image: Any
    sequence: int
    received_at: float                                                           
    read_ms: float
    media_time_ms: float | None
    is_repeated: bool = False                                                         


@dataclass(frozen=True)
class StreamSnapshot:
    state: StreamState
    frame: FramePacket | None
    frames_received: int
    connection_attempts: int
    read_fps: float
    error: str | None
    is_frozen: bool = False                                                    


def sanitize_url(text: str | None) -> str:
    """Mask credentials in RTSP URLs or text (e.g. rtsp://user:pass@host -> rtsp://user:***@host)."""
    if not text:
        return ""
    s = str(text)

    def _repl(match: re.Match) -> str:
        scheme = match.group(1)
        userinfo = match.group(2)
        rest = match.group(3)
        if ":" in userinfo:
            user = userinfo.split(":", 1)[0]
            return f"{scheme}{user}:***@{rest}"
        return f"{scheme}***@{rest}"

    return re.sub(r'(rtsp[s]?://)([^/\s@]+)@([^\s/?#]+)', _repl, s)


def is_frame_valid(image: Any) -> bool:
    """Check if decoded frame is a valid non-empty image array without expensive processing."""
    if image is None:
        return False
    if not hasattr(image, "shape") or not hasattr(image, "dtype") or not hasattr(image, "size"):
        return False
    if image.size == 0:
        return False
    if image.ndim not in (2, 3):
        return False
    if image.shape[0] < 2 or image.shape[1] < 2:
        return False
    if image.ndim == 3 and image.shape[2] not in (1, 3, 4):
        return False
    if not hasattr(image.dtype, "kind") or image.dtype.kind not in ("u", "i", "f"):
        return False
    return True


def compute_frame_fingerprint(image: Any) -> int:
    """Compute a lightweight O(1) strided fingerprint of the frame for frozen stream detection.

    Avoids expensive per-frame diffs or full-frame hashes.
    """
    try:
        step_y = max(1, image.shape[0] // 16)
        step_x = max(1, image.shape[1] // 16)
        sample = image[::step_y, ::step_x]
        return hash((image.shape, bytes(sample)))
    except Exception:
        return 0


def open_capture(settings: Settings):
                                                                               
    import cv2

    if hasattr(cv2, "setLogLevel"):
        cv2.setLogLevel(0)
    if settings.is_file:
        return cv2.VideoCapture(settings.source, cv2.CAP_FFMPEG)
    return cv2.VideoCapture(
        settings.source,
        cv2.CAP_FFMPEG,
        [
            cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, settings.open_timeout_ms,
            cv2.CAP_PROP_READ_TIMEOUT_MSEC, settings.read_timeout_ms,
        ],
    )


class LatestFrameReader:
    """Only the worker opens/reads/releases capture, avoiding release/read races.

    Consumers may skip frames. Sequence numbers expose these skips. Local files
    are paced at their nominal FPS, but arrival timestamps still use wall time.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        loop_video: bool = False,
        capture_factory: Callable = open_capture,
        clock: Callable[[], float] = time.perf_counter,
        max_frozen_seconds: float | None = 30.0,
        max_consecutive_malformed: int = 10,
        max_read_failures: int = 3,
        max_reconnect_seconds: float = 30.0,
    ):
        self.settings = settings
        self.loop_video = loop_video
        self._factory = capture_factory
        self._clock = clock
        self.max_frozen_seconds = max_frozen_seconds
                                                                              
                                                                              
                                                                                
                                                                            
                                                                              
        self._enable_frozen_check = not settings.is_file and (
            max_frozen_seconds is not None and max_frozen_seconds > 0
        )
        self.max_consecutive_malformed = max(1, max_consecutive_malformed)
        self.max_read_failures = max(1, max_read_failures)
        self.max_reconnect_seconds = max(self.settings.reconnect_seconds, max_reconnect_seconds)

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._state = StreamState.STOPPED
        self._frame: FramePacket | None = None
        self._count = 0
        self._attempts = 0
        self._error: str | None = None
        self._is_frozen = False
        self._arrivals: deque[float] = deque(maxlen=600)

    @property
    def sanitized_source(self) -> str:
        return sanitize_url(self.settings.source)

    def acknowledge(self, sequence: int) -> None:
        """Mailbox reader acknowledgment (no-op; mailbox does not buffer frames)."""
        pass

    def start(self):
        if self._thread is not None:
            raise RuntimeError("Reader chỉ được start một lần.")
        self._set_state(StreamState.CONNECTING)
        self._thread = threading.Thread(target=self._run, name="camera-reader", daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: float | None = None) -> bool:
        self._stop.set()
        if self._thread is not None and self._thread.ident is not None:
            if timeout is None:
                timeout = (self.settings.open_timeout_ms + self.settings.read_timeout_ms) / 1000 + 2
            self._thread.join(timeout)
            if self._thread.is_alive():
                logger.warning("Capture worker chưa dừng: backend có thể không tôn trọng timeout.")
                return False
        return True

    def snapshot(self) -> StreamSnapshot:
        now = self._clock()
        with self._lock:
            self._prune(now)
            fps = 0.0
            if len(self._arrivals) >= 2:
                span = self._arrivals[-1] - self._arrivals[0]
                if span > 0:
                    fps = (len(self._arrivals) - 1) / span
            return StreamSnapshot(
                self._state,
                self._frame,
                self._count,
                self._attempts,
                fps,
                self._error,
                self._is_frozen,
            )

    def _prune(self, now: float):
        while self._arrivals and now - self._arrivals[0] > 2.0:
            self._arrivals.popleft()

    def _set_state(self, state: StreamState, error: str | None = None):
        sanitized_error = sanitize_url(error) if error else None
                                                              
        clean_reason = re.sub(r'rtsp[s]?://[^\s]+', '[url]', sanitized_error) if sanitized_error else None
        with self._lock:
            changed = (self._state, self._error) != (state, sanitized_error)
            self._state = state
            self._error = sanitized_error
            if state != StreamState.STREAMING:
                self._frame = None
                self._arrivals.clear()
                self._is_frozen = False
        if changed:
            logger.info("Camera state=%s%s", state.value, f" reason={clean_reason}" if clean_reason else "")

    def _run(self):
        import cv2

        attempt_failures = 0
        try:
            while not self._stop.is_set():
                capture = None
                terminal = False
                try:
                    with self._lock:
                        self._attempts += 1
                    self._set_state(StreamState.CONNECTING)
                    capture = self._factory(self.settings)
                    if not capture.isOpened():
                        raise RuntimeError("open failed")

                    file_fps = 0.0
                    if self.settings.is_file:
                        try:
                            val = capture.get(cv2.CAP_PROP_FPS)
                            file_fps = float(val) if val is not None else 0.0
                        except Exception:
                            file_fps = 0.0
                        if not math.isfinite(file_fps) or not 0 < file_fps <= 240:
                            file_fps = 25.0
                            logger.warning("Video thiếu FPS hợp lệ; dùng nhịp phát 25 FPS.")

                    deadline = self._clock()
                    consecutive_read_failures = 0
                    consecutive_malformed = 0
                    frozen_since = None
                    frozen_pts_stalled = False
                    last_frame_image = None
                    last_media_ms = None

                    while not self._stop.is_set():
                        if self.settings.is_file and self._stop.wait(max(0.0, deadline - self._clock())):
                            break

                        started = self._clock()
                        ok, image = capture.read()
                        received = self._clock()
                        read_duration = max(0.0, received - started)

                        if not ok:
                            if self.settings.is_file:
                                if not self.loop_video:
                                    self._set_state(StreamState.EOF, "Hết video hoặc không đọc được khung hình.")
                                    terminal = True
                                else:
                                    self._set_state(StreamState.RECONNECTING, "Phát lại video.")
                                break
                            else:
                                consecutive_read_failures += 1
                                frozen_pts_stalled = False
                                if consecutive_read_failures >= self.max_read_failures:
                                    self._set_state(
                                        StreamState.RECONNECTING,
                                        "Mất tín hiệu luồng hình (read failed); sẽ thử lại."
                                    )
                                    attempt_failures += 1
                                    break
                                                             
                                if self._stop.wait(min(0.05, self.settings.read_timeout_ms / 1000 / 3)):
                                    break
                                continue

                        if not is_frame_valid(image):
                            if self.settings.is_file:
                                if not self.loop_video:
                                    self._set_state(StreamState.EOF, "Hết video hoặc không đọc được khung hình.")
                                    terminal = True
                                else:
                                    self._set_state(StreamState.RECONNECTING, "Phát lại video.")
                                break
                            else:
                                consecutive_malformed += 1
                                frozen_pts_stalled = False
                                if consecutive_malformed >= self.max_consecutive_malformed:
                                    self._set_state(
                                        StreamState.RECONNECTING,
                                        "Khung hình bị lỗi liên tục (malformed frames); sẽ thử lại."
                                    )
                                    attempt_failures += 1
                                    break
                                                                                               
                                continue

                                                           
                        consecutive_read_failures = 0
                        consecutive_malformed = 0

                                                    
                        media_ms = None
                        if self.settings.is_file:
                            try:
                                val = capture.get(cv2.CAP_PROP_POS_MSEC)
                                if val is not None:
                                    value = float(val)
                                    if math.isfinite(value) and value >= 0:
                                        media_ms = value
                            except Exception:
                                media_ms = None
                                                                                            
                            deadline = max(deadline + 1 / file_fps, received)
                        else:
                            try:
                                val = capture.get(cv2.CAP_PROP_POS_MSEC)
                                if val is not None:
                                    value = float(val)
                                    if math.isfinite(value) and value > 0:
                                        media_ms = value
                            except Exception:
                                media_ms = None

                                                                             
                                                                            
                                                                             
                                                                               
                        import numpy as np
                        is_repeated = (last_frame_image is not None
                                       and bool(np.array_equal(image, last_frame_image)))
                        if is_repeated:
                            with self._lock:
                                self._is_frozen = True
                            if frozen_since is None:
                                frozen_since = received
                                frozen_pts_stalled = (media_ms is not None
                                                      and last_media_ms is not None
                                                      and media_ms == last_media_ms)
                            else:
                                frozen_pts_stalled &= (media_ms is not None
                                                       and last_media_ms is not None
                                                       and media_ms == last_media_ms)
                            if (self._enable_frozen_check and self.max_frozen_seconds is not None
                                    and frozen_since is not None):
                                duration_exceeded = (received - frozen_since) >= self.max_frozen_seconds
                                                                          
                                                                                
                                                                           
                                if duration_exceeded and frozen_pts_stalled:
                                    self._set_state(
                                        StreamState.RECONNECTING,
                                        f"Luồng hình bị đóng băng (frozen > {self.max_frozen_seconds:.1f}s); sẽ kết nối lại."
                                    )
                                    attempt_failures += 1
                                    break
                        else:
                                                                                
                            last_frame_image = image.copy()
                            frozen_since = None
                            frozen_pts_stalled = False
                            with self._lock:
                                self._is_frozen = False

                                                                            
                                                                           
                                                                             
                        last_media_ms = media_ms

                                                                                  
                        attempt_failures = 0

                        with self._lock:
                            self._count += 1
                            self._frame = FramePacket(
                                image, self._count, received, read_duration * 1000, media_ms, is_repeated
                            )
                            self._state = StreamState.STREAMING
                            self._error = None
                            self._arrivals.append(received)
                            self._prune(received)

                except Exception:
                                                                                                      
                    state = StreamState.ERROR if self.settings.is_file else StreamState.RECONNECTING
                    self._set_state(state, "Không mở/đọc được nguồn; kiểm tra mạng, cấu hình hoặc codec.")
                    terminal = self.settings.is_file
                    attempt_failures += 1
                finally:
                    if capture is not None:
                        try:
                            capture.release()
                        except Exception:
                            logger.warning("Không giải phóng được capture backend.")

                if terminal:
                    return

                if self._stop.is_set():
                    break

                                                        
                backoff = min(
                    self.settings.reconnect_seconds * (1.5 ** min(max(0, attempt_failures - 1), 8)),
                    self.max_reconnect_seconds
                )
                if self._stop.wait(backoff):
                    break
        finally:
            if self._stop.is_set():
                self._set_state(StreamState.STOPPED)
