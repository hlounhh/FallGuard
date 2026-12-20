"""Bounded rolling image buffer and background fall-event video writer.

The main loop calls :meth:`EventRecorder.observe` with the latest decoded frame
and :meth:`EventRecorder.trigger` with a confirmed ``FallEvent``.  On a camera
switch, :meth:`EventRecorder.reset` explicitly invalidates the previous source
even when dimensions and timestamps continue unchanged.  Sampling, JPEG
encoding, video writing and metadata persistence all happen on one background
worker thread.  ``observe`` only copies and enqueues a sampled frame into a
small bounded queue; it never opens a codec or touches a video file.

The ring stores JPEG bytes, not raw frames.  It is bounded by both source time
(``pre_seconds``) and bytes (``max_buffer_bytes``).  A full frame queue drops its
oldest item, while trigger/reset commands use a separate command queue so a
burst of frames cannot silently discard an event.

Only the worker imports OpenCV, unless a ``cv2``/``cv2_module`` or ``backend``
is injected.  ``close`` is bounded and returns ``False`` when the worker could
not be joined cleanly or when any encoding/writing error was observed.
``check_health`` raises :class:`EventRecorderError` so the main loop can stop
instead of losing recordings silently.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import operator
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable
import uuid

__all__ = ["EventRecorder", "EventRecorderError"]


class EventRecorderError(RuntimeError):
    """Raised when the recorder worker reports an unrecoverable problem."""

    def __init__(self, message: str, errors=()):
        super().__init__(message)
        self.errors = tuple(errors)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _jsonable(value):
    """Convert event fields to strict-JSON-safe values without importing numpy."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(item) for item in value]
    enum_value = getattr(value, "value", None)
    if enum_value is not None and enum_value is not value:
        return _jsonable(enum_value)
    return str(value)


def _safe_token(value, fallback: str) -> str:
    """Make an identifier safe for a filename on every supported platform."""
    if value is None:
        return fallback
                                                                             
                                                                          
    token = re.sub(r"[^A-Za-z0-9_-]+", "_", str(value)).strip("_-")
    return token[:40] or fallback


def _event_field(event, name: str, default=None):
    if isinstance(event, dict):
        return event.get(name, default)
    return getattr(event, name, default)


def _event_key(event_id, track_id, timestamp: float) -> str:
                                                                             
    if event_id is not None and event_id != "":
        return f"id:{event_id}"
    track = "none" if track_id is None else str(track_id)
    return f"track:{track}:{timestamp:.6f}"


def _unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    for index in range(1, 1000):
        candidate = path.with_name(f"{path.stem}_{index}{path.suffix}")
        if not candidate.exists():
            return candidate
    return path.with_name(f"{path.stem}_{uuid.uuid4().hex[:12]}{path.suffix}")


def _release_writer(writer) -> None:
    if writer is None:
        return
    release = getattr(writer, "release", None)
    if callable(release):
        release()


def _writer_is_open(writer) -> bool:
    is_opened = getattr(writer, "isOpened", None)
    if callable(is_opened):
        try:
            return bool(is_opened())
        except Exception:
            return True
    return True


class _Cv2Backend:
    """Small adapter around OpenCV, created only on the recorder worker."""

    def __init__(self, module, *, jpeg_quality: int, max_width: int, writer_factory=None):
        self._cv2 = module
        self.jpeg_quality = jpeg_quality
        self.max_width = max_width
        self.writer_factory = writer_factory

    def prepare(self, image):
        cv2 = self._cv2
        shape = getattr(image, "shape", None)
        if shape is None or len(shape) < 2:
            raise ValueError("Frame has no image shape.")
        height, width = int(shape[0]), int(shape[1])
        if height <= 0 or width <= 0:
            raise ValueError("Frame dimensions must be positive.")
        channels = int(shape[2]) if len(shape) >= 3 else 1

        target_width, target_height = width, height
        if width > self.max_width:
            target_width = self.max_width
            target_height = max(2, round(height * target_width / width))
                                                          
        target_width = max(2, target_width - target_width % 2)
        target_height = max(2, target_height - target_height % 2)

        if channels == 1:
            image = cv2.cvtColor(image, getattr(cv2, "COLOR_GRAY2BGR", 8))
        elif channels == 4:
            image = cv2.cvtColor(image, getattr(cv2, "COLOR_BGRA2BGR", 1))
        elif channels != 3:
            raise ValueError("Only 1, 3 or 4 channel frames are supported.")

        if target_width != width or target_height != height:
            interpolation = (
                getattr(cv2, "INTER_AREA", 1)
                if target_width < width or target_height < height
                else getattr(cv2, "INTER_LINEAR", 1)
            )
            image = cv2.resize(
                image, (target_width, target_height), interpolation=interpolation
            )
        return image

    def encode(self, image) -> bytes:
        cv2 = self._cv2
        params = []
        quality = getattr(cv2, "IMWRITE_JPEG_QUALITY", None)
        if quality is not None:
            params = [int(quality), int(self.jpeg_quality)]
        result = cv2.imencode(".jpg", image, params) if params else cv2.imencode(".jpg", image)
        if isinstance(result, tuple) and len(result) >= 2:
            ok, encoded = result[0], result[1]
            if not ok:
                raise EventRecorderError("JPEG encoding failed.")
        else:
            encoded = result
        data = encoded.tobytes() if hasattr(encoded, "tobytes") else bytes(encoded)
        if not data:
            raise EventRecorderError("JPEG encoding returned no bytes.")
        return data

    def decode(self, data: bytes):
                                                                   
        import numpy as np

        cv2 = self._cv2
        flag = getattr(cv2, "IMREAD_COLOR", 1)
        image = None
        try:
            array = np.frombuffer(data, dtype=np.uint8)
            image = cv2.imdecode(array, flag)
        except Exception:
            image = None
        if image is None:
                                                              
            image = cv2.imdecode(data, flag)
        if image is None:
            raise EventRecorderError("JPEG decoding failed.")
        return image

    def open_writer(self, base_path: Path, fps: float, width: int, height: int):
        cv2 = self._cv2
        size = (int(width), int(height))
        if size[0] <= 0 or size[1] <= 0:
            raise ValueError("Video dimensions must be positive.")

        errors = []
        for codec, extension in (("MJPG", ".avi"), ("mp4v", ".mp4"), ("XVID", ".avi")):
            path = _unique_path(base_path.with_name(base_path.name + extension))
            writer = None
            if self.writer_factory is not None:
                try:
                    result = self.writer_factory(path, codec, float(fps), size)
                    writer, path, codec = self._normalise_factory_result(
                        result, path, codec
                    )
                except Exception as exc:
                    errors.append(f"{codec}: {type(exc).__name__}")
                    continue
            else:
                fourcc_fn = getattr(cv2, "VideoWriter_fourcc", None)
                if not callable(fourcc_fn):
                    errors.append("VideoWriter_fourcc unavailable")
                    continue
                try:
                    fourcc = fourcc_fn(*codec)
                    writer = cv2.VideoWriter(str(path), fourcc, float(fps), size)
                except Exception as exc:
                    errors.append(f"{codec}: {type(exc).__name__}")
                    continue

            if writer is None:
                errors.append(f"{codec}: unavailable")
                continue
            if not _writer_is_open(writer):
                _release_writer(writer)
                errors.append(f"{codec}: not opened")
                continue
            return writer, Path(path), str(codec)

        detail = ", ".join(errors) if errors else "no codecs"
        raise EventRecorderError(f"No usable video writer ({detail}).")

    @staticmethod
    def _normalise_factory_result(result, path: Path, codec: str):
        if isinstance(result, tuple):
            if len(result) >= 3:
                return result[0], Path(result[1]), str(result[2])
            if len(result) == 2:
                return result[0], Path(result[1]), codec
            if result:
                return result[0], path, codec
        return result, path, codec


@dataclass(slots=True, frozen=True)
class _QueuedFrame:
    image: Any
    timestamp: float
    sequence: int
    generation: int


@dataclass(slots=True, frozen=True)
class _EncodedFrame:
    jpeg: bytes
    timestamp: float
    sequence: int
    width: int
    height: int


@dataclass(slots=True, frozen=True)
class _Command:
    kind: str
    generation: int
    payload: Any = None


@dataclass(slots=True)
class _Clip:
    key: str
    event: Any
    event_id: Any
    track_id: Any
    event_timestamp: float
    post_end: float
    base_path: Path
    started_monotonic: float
    started_utc: str
    writer: Any = None
    video_path: Path | None = None
    codec: str | None = None
    width: int | None = None
    height: int | None = None
    frames: int = 0
    pre_frames: int = 0
    post_frames: int = 0
    source_frames: int = 0
    gap_duplicates: int = 0
    first_timestamp: float | None = None
    last_timestamp: float | None = None
    last_image: Any = None
    last_slot: int = -1
    capped: bool = False
    failed: bool = False
    finalized: bool = False


class EventRecorder:
    """Record confirmed falls with a small pre-roll and a bounded post-roll.

    Public methods are safe to call from the main loop.  Only ``close`` waits
    for the worker, and even that wait is bounded by ``shutdown_timeout``.
    """

    _METRIC_DEFAULTS = {
        "frames_observed": 0,
        "frames_sampled": 0,
        "frames_skipped_duplicate": 0,
        "frames_skipped_sampling": 0,
        "frames_dropped_queue": 0,
        "frames_dropped_generation": 0,
        "frames_encoded": 0,
        "encode_errors": 0,
        "buffer_frames": 0,
        "buffer_bytes": 0,
        "triggers_received": 0,
        "triggers_accepted": 0,
        "triggers_duplicate": 0,
        "triggers_stale": 0,
        "triggers_rejected_full": 0,
        "triggers_rejected_closed": 0,
        "clips_started": 0,
        "clips_completed": 0,
        "clips_truncated": 0,
        "clips_failed": 0,
        "clips_superseded": 0,
        "frames_written": 0,
        "gap_duplicates": 0,
        "metadata_written": 0,
        "writer_errors": 0,
        "metadata_errors": 0,
        "worker_errors": 0,
        "resets": 0,
        "active_clips": 0,
    }

    def __init__(
        self,
        output_dir,
        *,
        pre_seconds: float = 4.0,
        post_seconds: float = 5.0,
        fps: float = 10.0,
        max_width: int = 960,
        max_buffer_bytes: int = 32 * 1024 * 1024,
        jpeg_quality: int = 80,
        queue_size: int = 4,
        max_active_events: int = 4,
        max_pending_commands: int = 64,
        shutdown_timeout: float = 3.0,
        max_seen_events: int = 4096,
        cv2_module=None,
        cv2=None,
        backend=None,
        clock: Callable[[], float] | None = None,
        writer_factory=None,
        on_error: Callable[[BaseException], None] | None = None,
        error_callback: Callable[[BaseException], None] | None = None,
    ):
        if cv2_module is not None and cv2 is not None:
            raise ValueError("Pass only one of cv2_module or cv2.")
        if pre_seconds < 0 or not math.isfinite(float(pre_seconds)):
            raise ValueError("pre_seconds must be finite and non-negative.")
        if post_seconds < 0 or not math.isfinite(float(post_seconds)):
            raise ValueError("post_seconds must be finite and non-negative.")
        if fps <= 0 or not math.isfinite(float(fps)):
            raise ValueError("fps must be finite and positive.")
        if int(max_width) < 2:
            raise ValueError("max_width must be at least 2 pixels.")
        if int(max_buffer_bytes) < 1:
            raise ValueError("max_buffer_bytes must be positive.")
        if not 1 <= int(jpeg_quality) <= 100:
            raise ValueError("jpeg_quality must be in [1, 100].")
        if int(queue_size) < 1:
            raise ValueError("queue_size must be at least 1.")
        if int(max_active_events) < 1:
            raise ValueError("max_active_events must be at least 1.")
        if int(max_pending_commands) < 1:
            raise ValueError("max_pending_commands must be at least 1.")
        if shutdown_timeout <= 0 or not math.isfinite(float(shutdown_timeout)):
            raise ValueError("shutdown_timeout must be finite and positive.")
        if int(max_seen_events) < 1:
            raise ValueError("max_seen_events must be at least 1.")

        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.pre_seconds = float(pre_seconds)
        self.post_seconds = float(post_seconds)
        self.fps = float(fps)
        self.max_width = int(max_width)
        self.max_buffer_bytes = int(max_buffer_bytes)
        self.jpeg_quality = int(jpeg_quality)
        self.queue_size = int(queue_size)
        self.max_active_events = int(max_active_events)
        self.max_pending_commands = int(max_pending_commands)
        self.shutdown_timeout = float(shutdown_timeout)
        self.max_seen_events = int(max_seen_events)

        self._sample_interval = 1.0 / self.fps
        self._cv2_module = cv2 if cv2 is not None else cv2_module
        self._backend = backend
        self._writer_factory = writer_factory
        if clock is None:
            self._clock = time.monotonic
        elif callable(clock):
            self._clock = clock
        else:
            self._clock = getattr(clock, "monotonic", time.monotonic)
        callback = on_error if on_error is not None else error_callback
        self._on_error = callback

        self._observe_lock = threading.Lock()
        self._condition = threading.Condition()
        self._metrics_lock = threading.Lock()
        self._error_lock = threading.Lock()
                                                                             
                                                              
        self._close_lock = threading.RLock()

        self._frames: deque[_QueuedFrame] = deque()
        self._commands: deque[_Command] = deque()
        self._buffer: deque[_EncodedFrame] = deque()
        self._buffer_bytes = 0
        self._latest_timestamp: float | None = None
        self._active: dict[str, _Clip] = {}

        self._generation = 0
        self._last_timestamp: float | None = None
        self._last_sequence: int | None = None
        self._last_shape: tuple[int, ...] | None = None

        self._seen_event_keys: dict[str, None] = {}
        self._seen_event_order: deque[str] = deque()
        self._worker_seen_keys: dict[str, None] = {}
        self._worker_seen_order: deque[str] = deque()

        self._metrics = dict(self._METRIC_DEFAULTS)
        self._errors: list[str] = []
        self._error_count = 0
        self._max_error_records = 64
        self._error_notified = False
        self._closing = False
        self._closed = False
        self._done = False
        self._close_result: bool | None = None

        self._thread = threading.Thread(
            target=self._run, name="event-recorder", daemon=True
        )
        self._thread.start()

                                                                               
    def observe(self, image, timestamp: float, sequence: int) -> bool:
        """Queue one sampled latest frame without blocking on encoding.

        Returns ``True`` when the frame was enqueued.  Duplicate sequences,
        frames inside the sampling interval, invalid frames and calls after
        ``close`` return ``False``.  A timestamp rollback or image-shape change
        resets the buffer and truncates active clips so two sources are never
        blended.
        """
        if image is None:
            return False
        try:
            shape = tuple(int(value) for value in image.shape)
            timestamp = float(timestamp)
        except (AttributeError, TypeError, ValueError):
            return False
        if len(shape) < 2 or shape[0] <= 0 or shape[1] <= 0:
            return False
        if not math.isfinite(timestamp):
            return False
        try:
            sequence = operator.index(sequence)
        except TypeError:
            return False

        self._count("frames_observed")
        with self._observe_lock:
            if self._closed:
                return False

            reset_reason = None
            if self._last_shape is not None and shape != self._last_shape:
                reset_reason = "image_shape_change"
            elif (
                self._last_timestamp is not None
                and timestamp < self._last_timestamp - 1e-9
            ):
                reset_reason = "timestamp_rollback"
            if reset_reason is not None:
                self._reset_locked(reset_reason)

            if self._last_sequence is not None and sequence <= self._last_sequence:
                self._count("frames_skipped_duplicate")
                return False
            if (
                self._last_timestamp is not None
                and timestamp - self._last_timestamp < self._sample_interval - 1e-9
            ):
                self._count("frames_skipped_sampling")
                return False

            try:
                copied = image.copy()
            except Exception:
                return False
            if copied is None:
                return False

            dropped = 0
            with self._condition:
                if self._closing:
                    return False
                while len(self._frames) >= self.queue_size:
                    self._frames.popleft()
                    dropped += 1
                self._frames.append(
                    _QueuedFrame(copied, timestamp, sequence, self._generation)
                )
                self._condition.notify()

            self._last_timestamp = timestamp
            self._last_sequence = sequence
            self._last_shape = shape
            if dropped:
                self._count("frames_dropped_queue", dropped)
            self._count("frames_sampled")
            return True

    def reset(self, reason: str = "explicit_reset") -> bool:
        """Enqueue a non-droppable source reset before the next observation.

        Camera auto-switch can keep the same frame dimensions and monotonic
        timestamps, so shape/clock checks cannot detect it.  Calling ``reset``
        truncates every active clip, clears the rolling JPEG buffer, and clears
        event-ID deduplication so a new ``FallEngine`` may reuse ``fall-1``.
        The reset is appended to the ordered command queue (never the dropping
        frame queue), so old-camera pre-roll cannot leak into a new clip.
        """
        reason = str(reason or "explicit_reset")
        with self._observe_lock:
            if self._closed:
                return False
            self._reset_locked(reason)
            return True

    def trigger(self, event) -> bool:
        """Queue a confirmed ``FallEvent`` (or equivalent object/dict).

        The event timestamp is interpreted in the same source-time domain as
        ``observe``.  Duplicate event IDs return ``False`` and create only one
        clip.  A full command queue rejects the trigger explicitly and records
        a health error rather than dropping it inside the frame queue.
        """
        if event is None:
            return False
        try:
            timestamp = float(_event_field(event, "timestamp"))
        except (TypeError, ValueError):
            raise ValueError("Event timestamp must be finite.") from None
        if not math.isfinite(timestamp):
            raise ValueError("Event timestamp must be finite.")
        event_id = _event_field(event, "event_id", None)
        track_id = _event_field(event, "track_id", None)
        key = _event_key(event_id, track_id, timestamp)

        self._count("triggers_received")
        overflow = False
        with self._observe_lock:
            if self._closed:
                self._count("triggers_rejected_closed")
                return False
            if key in self._seen_event_keys:
                self._count("triggers_duplicate")
                return False

            with self._condition:
                if self._closing:
                    self._count("triggers_rejected_closed")
                    return False
                if len(self._commands) >= self.max_pending_commands:
                    overflow = True
                else:
                    self._remember_seen_locked(key)
                    payload = {
                        "key": key,
                        "event": dict(event) if isinstance(event, dict) else event,
                        "event_id": event_id,
                        "track_id": track_id,
                        "timestamp": timestamp,
                    }
                    self._commands.append(
                        _Command("trigger", self._generation, payload)
                    )
                    self._condition.notify()

            if overflow:
                self._count("triggers_rejected_full")
            else:
                self._count("triggers_accepted")

        if overflow:
                                                                               
                                                                    
            self._record_error(
                EventRecorderError(
                    "Trigger command queue is full; event was not queued."
                ),
                context="trigger_overflow",
            )
            return False
        return True

    def close(self, timeout: float | None = None) -> bool:
        """Stop the worker and finalize active clips; always bounded."""
        with self._close_lock:
            with self._observe_lock:
                if self._closed:
                    return True if self._close_result is None else self._close_result
                self._closed = True

            with self._condition:
                self._closing = True
                self._condition.notify_all()

            wait = self.shutdown_timeout if timeout is None else float(timeout)
            if wait < 0:
                wait = 0.0
            thread = self._thread
            joined = True
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=wait)
                joined = not thread.is_alive()
            if not joined:
                self._record_error(
                    EventRecorderError(f"Shutdown timed out after {wait:.1f}s."),
                    context="shutdown",
                )

            with self._error_lock:
                ok = self._error_count == 0
            ok = ok and joined
            self._close_result = ok
            return ok

    def check_health(self) -> None:
        """Raise when the worker reported any error; never silently lose clips."""
        with self._error_lock:
            count = self._error_count
            errors = tuple(self._errors)
        if count:
            first = errors[0] if errors else "unknown recorder error"
            raise EventRecorderError(
                f"Event recorder failed ({count} error(s)): {first}", errors
            )

    def metrics(self) -> dict[str, Any]:
        """Return a snapshot of recorder counters and bounded-queue sizes."""
        with self._condition:
            queue_depth = len(self._frames)
            command_depth = len(self._commands)
        with self._observe_lock:
            last_timestamp = self._last_timestamp
            generation = self._generation
            closed = self._closed
        with self._metrics_lock:
            data = dict(self._metrics)
        data.update(
            {
                "queue_depth": queue_depth,
                "queue_capacity": self.queue_size,
                "command_depth": command_depth,
                "command_capacity": self.max_pending_commands,
                "buffer_limit_bytes": self.max_buffer_bytes,
                "buffer_limit_seconds": self.pre_seconds,
                "active_limit": self.max_active_events,
                "last_timestamp": last_timestamp,
                "generation": generation,
                "closed": closed,
            }
        )
        return data

    @property
    def stats(self) -> dict[str, Any]:
        return self.metrics()

    @property
    def error(self) -> str | None:
        with self._error_lock:
            return self._errors[0] if self._errors else None

    @property
    def errors(self) -> tuple[str, ...]:
        with self._error_lock:
            return tuple(self._errors)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
        return False

                                                                               
    def _now(self) -> float:
        try:
            return float(self._clock())
        except Exception:
            return time.monotonic()

    def _count(self, key: str, amount: int = 1) -> None:
        if not amount:
            return
        with self._metrics_lock:
            self._metrics[key] = self._metrics.get(key, 0) + amount

    def _set_metric(self, key: str, value) -> None:
        with self._metrics_lock:
            self._metrics[key] = value

    def _record_error(self, exc: BaseException, *, context: str, counter: str | None = None) -> None:
        text = str(exc)
        message = f"{context}: {type(exc).__name__}"
        if text:
            message += f": {text}"
        with self._error_lock:
            self._error_count += 1
            if len(self._errors) < self._max_error_records:
                self._errors.append(message)
            notify = not self._error_notified
            if notify:
                self._error_notified = True
        if counter is not None:
            self._count(counter)
        if notify and self._on_error is not None:
            try:
                self._on_error(exc)
            except Exception:
                                                                          
                pass

    def _remember_seen_locked(self, key: str) -> None:
        self._seen_event_keys[key] = None
        self._seen_event_order.append(key)
        while len(self._seen_event_order) > self.max_seen_events:
            oldest = self._seen_event_order.popleft()
            self._seen_event_keys.pop(oldest, None)

    def _remember_worker_key(self, key: str) -> None:
        self._worker_seen_keys[key] = None
        self._worker_seen_order.append(key)
        while len(self._worker_seen_order) > self.max_seen_events:
            oldest = self._worker_seen_order.popleft()
            self._worker_seen_keys.pop(oldest, None)

    def _reset_locked(self, reason: str) -> None:
        """Invalidate queued frames/clips after a source discontinuity."""
        self._generation += 1
        generation = self._generation
        self._last_timestamp = None
        self._last_sequence = None
        self._last_shape = None
        self._seen_event_keys.clear()
        self._seen_event_order.clear()

        dropped = 0
        stale_triggers = 0
        with self._condition:
            dropped = len(self._frames)
            self._frames.clear()
            kept: deque[_Command] = deque()
            for command in self._commands:
                if command.kind == "trigger" and command.generation < generation:
                    stale_triggers += 1
                else:
                    kept.append(command)
            self._commands = kept
            self._commands.append(_Command("reset", generation, reason))
            self._condition.notify_all()

        self._count("resets")
        if dropped:
            self._count("frames_dropped_queue", dropped)
        if stale_triggers:
            self._count("triggers_stale", stale_triggers)

                                                                             
    def _run(self) -> None:
        try:
            self._backend = self._resolve_backend()
            while True:
                with self._condition:
                    if not self._commands and not self._frames:
                        if self._closing:
                            break
                        self._condition.wait(timeout=0.25)
                        continue
                    command = (
                        self._commands.popleft() if self._commands else None
                    )
                    frame = None if command is not None else self._frames.popleft()

                if command is not None:
                    self._handle_command(command)
                else:
                    self._handle_frame(frame)
                self._finalize_due()
        except BaseException as exc:                                                
            self._record_error(exc, context="worker", counter="worker_errors")
        finally:
            try:
                self._shutdown_clips()
            except BaseException as exc:                
                self._record_error(exc, context="shutdown")
            with self._condition:
                self._done = True
                self._condition.notify_all()

    def _resolve_backend(self):
        if self._backend is not None:
            return self._backend
        module = self._cv2_module
        if module is None:
            import cv2 as module                                      
        return _Cv2Backend(
            module,
            jpeg_quality=self.jpeg_quality,
            max_width=self.max_width,
            writer_factory=self._writer_factory,
        )

    def _handle_command(self, command: _Command) -> None:
        if command.kind == "reset":
            self._apply_reset(command.generation, command.payload)
            return
        if command.kind != "trigger":
            return
        if command.generation != self._generation:
            self._count("triggers_stale")
            return
        payload = command.payload
        self._drain_before_trigger(float(payload["timestamp"]))
        self._start_clip(payload)

    def _apply_reset(self, generation: int, reason: str) -> None:
        if generation < self._generation:
            return
        self._generation = generation
        for clip in list(self._active.values()):
            self._finalize_clip(
                clip, truncated=True, reason=f"source_reset:{reason}"
            )
        self._active.clear()
        self._buffer.clear()
        self._buffer_bytes = 0
        self._latest_timestamp = None
        self._worker_seen_keys.clear()
        self._worker_seen_order.clear()

        dropped = 0
        stale_triggers = 0
        with self._condition:
            kept: deque[_QueuedFrame] = deque()
            for frame in self._frames:
                if frame.generation >= generation:
                    kept.append(frame)
                else:
                    dropped += 1
            self._frames = kept

            commands: deque[_Command] = deque()
            for command in self._commands:
                if command.kind == "trigger" and command.generation < generation:
                    stale_triggers += 1
                else:
                    commands.append(command)
            self._commands = commands

        self._set_metric("buffer_frames", 0)
        self._set_metric("buffer_bytes", 0)
        self._set_metric("active_clips", 0)
        if dropped:
            self._count("frames_dropped_generation", dropped)
        if stale_triggers:
            self._count("triggers_stale", stale_triggers)

    def _drain_before_trigger(self, event_timestamp: float) -> None:
        pending: list[_QueuedFrame] = []
        dropped = 0
        with self._condition:
            while self._frames:
                frame = self._frames[0]
                if frame.generation < self._generation:
                    self._frames.popleft()
                    dropped += 1
                    continue
                if frame.generation > self._generation:
                    break
                if frame.timestamp <= event_timestamp + 1e-9:
                    pending.append(self._frames.popleft())
                else:
                    break
        if dropped:
            self._count("frames_dropped_generation", dropped)
        for frame in pending:
            self._handle_frame(frame)

    def _handle_frame(self, frame: _QueuedFrame) -> None:
        if frame.generation != self._generation:
            self._count("frames_dropped_generation")
            return
        try:
            prepared = self._backend.prepare(frame.image)
            jpeg = self._backend.encode(prepared)
            height = int(prepared.shape[0])
            width = int(prepared.shape[1])
        except Exception as exc:
            self._record_error(exc, context="encode", counter="encode_errors")
            return

        encoded = _EncodedFrame(
            jpeg, frame.timestamp, frame.sequence, width, height
        )
        self._append_buffer(encoded)
        self._latest_timestamp = frame.timestamp

        for clip in list(self._active.values()):
            if clip.failed:
                continue
            if frame.timestamp > clip.post_end + 1e-9:
                continue
            if frame.timestamp <= clip.event_timestamp + 1e-9:
                continue
            if (
                clip.last_timestamp is not None
                and frame.timestamp <= clip.last_timestamp + 1e-9
            ):
                continue
            if not self._write_image(clip, prepared, frame.timestamp, is_pre=False):
                self._finalize_clip(
                    clip, truncated=True, reason="writer_error"
                )

        self._count("frames_encoded")

    def _append_buffer(self, encoded: _EncodedFrame) -> None:
        self._buffer.append(encoded)
        self._buffer_bytes += len(encoded.jpeg)

        horizon = (
            encoded.timestamp - self.pre_seconds - self._sample_interval
        )
        while self._buffer and self._buffer[0].timestamp < horizon:
            old = self._buffer.popleft()
            self._buffer_bytes -= len(old.jpeg)
        while (
            self._buffer_bytes > self.max_buffer_bytes
            and len(self._buffer) > 1
        ):
            old = self._buffer.popleft()
            self._buffer_bytes -= len(old.jpeg)
        if self._buffer_bytes > self.max_buffer_bytes:
                                                                                 
            old = self._buffer.pop()
            self._buffer_bytes -= len(old.jpeg)

        self._set_metric("buffer_frames", len(self._buffer))
        self._set_metric("buffer_bytes", self._buffer_bytes)

    def _start_clip(self, payload) -> None:
        key = str(payload["key"])
        if key in self._worker_seen_keys:
            self._count("triggers_duplicate")
            return
        if len(self._active) >= self.max_active_events:
            oldest = min(
                self._active.values(), key=lambda clip: clip.started_monotonic
            )
            self._finalize_clip(oldest, truncated=True, reason="active_limit")
            self._count("clips_superseded")

        self._remember_worker_key(key)
        event = payload["event"]
        event_id = payload.get("event_id")
        track_id = payload.get("track_id")
        event_timestamp = float(payload["timestamp"])
        post_end = event_timestamp + self.post_seconds

        clip = _Clip(
            key=key,
            event=event,
            event_id=event_id,
            track_id=track_id,
            event_timestamp=event_timestamp,
            post_end=post_end,
            base_path=self._new_base_path(event_id, track_id),
            started_monotonic=self._now(),
            started_utc=_utc_now(),
        )
        self._count("clips_started")

        ring = list(self._buffer)
        pre = [
            frame
            for frame in ring
            if event_timestamp - self.pre_seconds - 1e-9
            <= frame.timestamp
            <= event_timestamp + 1e-9
        ]
        post = [
            frame
            for frame in ring
            if event_timestamp + 1e-9 < frame.timestamp
            <= post_end + 1e-9
        ]
        initial = pre + post

        if initial:
            first = initial[0]
            if not self._open_clip_writer(clip, first.width, first.height):
                self._finalize_clip(
                    clip, truncated=True, reason="writer_open_failed"
                )
                return
            for encoded in initial:
                is_pre = encoded.timestamp <= event_timestamp + 1e-9
                if not self._write_encoded(clip, encoded, is_pre=is_pre):
                    break
            if clip.failed:
                self._finalize_clip(
                    clip, truncated=True, reason="writer_error"
                )
                return

        self._active[key] = clip
        self._set_metric("active_clips", len(self._active))

    def _open_clip_writer(self, clip: _Clip, width: int, height: int) -> bool:
        if clip.writer is not None:
            return True
        try:
            writer, path, codec = self._backend.open_writer(
                clip.base_path, self.fps, width, height
            )
        except Exception as exc:
            clip.failed = True
            self._record_error(
                exc, context="open_writer", counter="writer_errors"
            )
            return False
        clip.writer = writer
        clip.video_path = Path(path)
        clip.codec = str(codec)
        clip.width = int(width)
        clip.height = int(height)
        return True

    def _write_encoded(self, clip: _Clip, encoded: _EncodedFrame, *, is_pre: bool) -> bool:
        if clip.failed:
            return False
        if clip.writer is None and not self._open_clip_writer(
            clip, encoded.width, encoded.height
        ):
            return False
        try:
            image = self._backend.decode(encoded.jpeg)
        except Exception as exc:
            clip.failed = True
            self._record_error(exc, context="decode", counter="encode_errors")
            return False
        return self._write_image(clip, image, encoded.timestamp, is_pre=is_pre)

    def _max_clip_frames(self) -> int:
        """Hard bound on CFR duplication for one clip."""
        return max(
            1,
            int(math.ceil((self.pre_seconds + self.post_seconds) * self.fps)) + 2,
        )

    def _write_frame_direct(
        self, clip: _Clip, image, *, is_pre: bool, duplicate: bool
    ) -> bool:
        if image is None:
            clip.failed = True
            return False
        try:
            clip.writer.write(image)
        except Exception as exc:
            clip.failed = True
            self._record_error(exc, context="write", counter="writer_errors")
            return False

        clip.frames += 1
        if is_pre:
            clip.pre_frames += 1
        else:
            clip.post_frames += 1
        if duplicate:
            clip.gap_duplicates += 1
            self._count("gap_duplicates")
        else:
            clip.source_frames += 1
        self._count("frames_written")
        return True

    def _write_image(self, clip: _Clip, image, timestamp: float, *, is_pre: bool) -> bool:
        """Write one source frame on a CFR grid, duplicating across gaps.

        Duplication is bounded by ``(pre_seconds + post_seconds) * fps`` so a
        pathological timestamp jump cannot spin the worker or create a runaway
        clip.  Duplicates keep the previous image, which is the least misleading
        representation of an observed source gap.
        """
        if clip.failed:
            return False
        if clip.writer is None:
            try:
                height = int(image.shape[0])
                width = int(image.shape[1])
            except (AttributeError, TypeError, ValueError):
                clip.failed = True
                return False
            if not self._open_clip_writer(clip, width, height):
                return False

        max_frames = self._max_clip_frames()
        if clip.first_timestamp is None:
            if clip.frames >= max_frames:
                clip.capped = True
                return True
            if not self._write_frame_direct(
                clip, image, is_pre=is_pre, duplicate=False
            ):
                return False
            clip.first_timestamp = timestamp
            clip.last_timestamp = timestamp
            clip.last_image = image
            clip.last_slot = 0
            return True

        slot = int(
            math.floor((timestamp - clip.first_timestamp) * self.fps + 0.5)
        )
        if slot <= clip.last_slot:
                                                                           
                                                                      
            return True

        duplicates = slot - clip.last_slot - 1
        if duplicates > 0:
            remaining = max_frames - clip.frames - 1
            if remaining < duplicates:
                duplicates = max(0, remaining)
                clip.capped = True
            for _ in range(duplicates):
                if not self._write_frame_direct(
                    clip, clip.last_image, is_pre=is_pre, duplicate=True
                ):
                    return False

        if clip.frames >= max_frames:
            clip.capped = True
            return True
        if not self._write_frame_direct(
            clip, image, is_pre=is_pre, duplicate=False
        ):
            return False
        clip.last_slot = slot
        clip.last_timestamp = timestamp
        clip.last_image = image
        return True

    def _fill_clip_to(self, clip: _Clip, target_timestamp: float) -> None:
        """Hold the last image across a gap up to the post deadline."""
        if (
            clip.failed
            or clip.first_timestamp is None
            or clip.last_image is None
        ):
            return
        target_slot = int(
            math.floor((target_timestamp - clip.first_timestamp) * self.fps + 0.5)
        )
        duplicates = target_slot - clip.last_slot
        if duplicates <= 0:
            return
        max_frames = self._max_clip_frames()
        remaining = max_frames - clip.frames
        if duplicates > remaining:
            duplicates = max(0, remaining)
            clip.capped = True
        for _ in range(duplicates):
            if not self._write_frame_direct(
                clip, clip.last_image, is_pre=False, duplicate=True
            ):
                return
        clip.last_slot += duplicates

    def _finalize_due(self) -> None:
        latest = self._latest_timestamp
        if latest is None:
            return
        tolerance = max(0.25, 2.0 / self.fps)
        for clip in list(self._active.values()):
            if latest < clip.post_end - 1e-9:
                continue
                                                                         
                                                                            
                                                                    
            self._fill_clip_to(clip, clip.post_end)
            if clip.failed:
                truncated, reason = True, "writer_error"
            elif clip.frames == 0:
                truncated, reason = True, "no_frames"
            elif clip.capped:
                truncated, reason = True, "frame_cap"
            elif (
                clip.last_timestamp is None
                or clip.last_timestamp < clip.post_end - tolerance
            ):
                truncated, reason = True, "post_window_missing"
            else:
                truncated, reason = False, "post_deadline"
            self._finalize_clip(clip, truncated=truncated, reason=reason)

    def _shutdown_clips(self) -> None:
        for clip in list(self._active.values()):
            self._finalize_clip(clip, truncated=True, reason="shutdown")
        self._active.clear()
        self._buffer.clear()
        self._buffer_bytes = 0
        self._set_metric("active_clips", 0)
        self._set_metric("buffer_frames", 0)
        self._set_metric("buffer_bytes", 0)

    def _new_base_path(self, event_id, track_id) -> Path:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        track = _safe_token(track_id, "track")
        event = _safe_token(event_id, "event")
        name = f"event_{stamp}_track-{track}_{event}_{uuid.uuid4().hex[:12]}"
        return self.output_dir / name

    def _finalize_clip(self, clip: _Clip, *, truncated: bool, reason: str) -> None:
        if clip.finalized:
            return
        clip.finalized = True
        self._active.pop(clip.key, None)

        if clip.writer is not None:
            try:
                clip.writer.release()
            except Exception as exc:
                truncated = True
                reason = "writer_release_failed"
                self._record_error(
                    exc, context="release_writer", counter="writer_errors"
                )
            finally:
                clip.writer = None

        if clip.failed:
            truncated = True
            if reason not in ("writer_error", "writer_open_failed"):
                reason = "writer_error"
        if clip.capped:
            truncated = True
            if reason == "post_deadline":
                reason = "frame_cap"
        if clip.frames == 0:
            truncated = True
            if reason in ("post_deadline", ""):
                reason = "no_frames"

        metadata = self._metadata(clip, truncated=truncated, reason=reason)
        try:
            self._write_metadata(clip, metadata)
        except Exception as exc:
            self._record_error(exc, context="metadata", counter="metadata_errors")

        if truncated:
            self._count("clips_truncated")
        else:
            self._count("clips_completed")
        if clip.failed:
            self._count("clips_failed")
        self._set_metric("active_clips", len(self._active))

    def _metadata(self, clip: _Clip, *, truncated: bool, reason: str) -> dict:
        event = clip.event
        event_data = {
            "event_id": _jsonable(clip.event_id),
            "track_id": _jsonable(clip.track_id),
            "timestamp": clip.event_timestamp,
            "state": _jsonable(_event_field(event, "state", None)),
            "reason": _jsonable(_event_field(event, "reason", None)),
            "features": _jsonable(_event_field(event, "features", ())),
        }
        source_span = None
        if clip.first_timestamp is not None and clip.last_timestamp is not None:
            source_span = max(0.0, clip.last_timestamp - clip.first_timestamp)
                                                                          
                                                                       
        encoded_duration = clip.frames / self.fps if self.fps else 0.0
        video = {
            "path": str(clip.video_path) if clip.video_path is not None else None,
            "filename": clip.video_path.name if clip.video_path is not None else None,
            "codec": clip.codec,
            "fps": self.fps,
            "width": clip.width,
            "height": clip.height,
            "frames": clip.frames,
                                                                            
            "duration_seconds": encoded_duration,
            "encoded_duration_seconds": encoded_duration,
            "source_span_seconds": source_span,
        }
        source = {
            "event_timestamp": clip.event_timestamp,
            "first_timestamp": clip.first_timestamp,
            "last_timestamp": clip.last_timestamp,
            "span_seconds": source_span,
            "post_deadline": clip.post_end,
            "pre_seconds": self.pre_seconds,
            "post_seconds": self.post_seconds,
            "fps": self.fps,
            "width": clip.width,
            "height": clip.height,
        }
        status = {
            "truncated": bool(truncated),
            "reason": reason,
            "started_utc": clip.started_utc,
            "finished_utc": _utc_now(),
        }
        return {
            "schema_version": 1,
            "event_id": _jsonable(clip.event_id),
            "track_id": _jsonable(clip.track_id),
            "event_timestamp": clip.event_timestamp,
            "source_timestamp": clip.event_timestamp,
            "source_span_seconds": source_span,
            "encoded_duration_seconds": encoded_duration,
            "truncated": bool(truncated),
            "event": event_data,
            "source": source,
            "timestamps": {
                "event": clip.event_timestamp,
                "first": clip.first_timestamp,
                "last": clip.last_timestamp,
                "post_deadline": clip.post_end,
            },
            "video": video,
            "status": status,
            "counts": {
                "pre_frames": clip.pre_frames,
                "post_frames": clip.post_frames,
                "total_frames": clip.frames,
            },
        }

    def _write_metadata(self, clip: _Clip, metadata: dict) -> Path:
        path = clip.base_path.with_suffix(".json")
        for _ in range(3):
            candidate = _unique_path(path)
            try:
                with candidate.open("x", encoding="utf-8") as file:
                    json.dump(
                        metadata,
                        file,
                        ensure_ascii=False,
                        allow_nan=False,
                        indent=2,
                    )
                    file.write("\n")
                self._count("metadata_written")
                return candidate
            except FileExistsError:
                continue
        raise EventRecorderError("Could not create a unique metadata filename.")
