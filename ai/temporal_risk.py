"""Dependency-light temporal fall risk and adaptive sampling policy.

This module sits *beside* the authoritative :class:`ai.fall_engine.FallEngine`:

* :class:`RiskAnalyzer` turns cheap per-frame boxes (and pose when it is
  available) into a short, conservative, uncalibrated risk score.  It never
  confirms a fall; it only prioritises the next expensive pose/verifier run.
* :class:`AdaptiveScheduler` spends a bounded budget: one primary frame rate,
  a pose cadence, and at most one alternated verifier model per cadence slot.

Design rules that matter for safety and for the pipeline:

* Classifier confidence is weak scheduling evidence only. It cannot vote a
  standing person into high risk or confirm a fall.
* A missing observation is never evidence.  Time is only credited from two
  actually observed samples.
* Histories reset after a gap longer than ``0.3 s``, a timestamp rollback, or
  a frame-shape change.
* Intermittent missing keypoints do *not* erase box history.  Pose is used
  when available and otherwise simply contributes nothing.
* A person who is already horizontal on their first observation is not
  confirmed as a fall.  High risk needs an observed upright -> down
  transition (descent, aspect flip, height compression, or pose angle).
* Multi-person association is conservative and unique.  Ambiguous crossings
  invalidate temporal evidence instead of guessing an identity swap.

The score is a heuristic in ``[0, 1]``.  It is intentionally not calibrated
and must not be presented as a medical probability.

Integration order (recommended and tested)::

    analyzer.observe_tracks(track_views, timestamp)   # optional FSM feedback
    risks = analyzer.update(observations, timestamp, frame_shape)
    plan = scheduler.plan(risks, timestamp, has_people=bool(observations))

``observe_tracks`` stores feedback matched by box; the following ``update``
applies it to the returned :class:`RiskView` values.  Feedback expires after
``FEEDBACK_TTL`` seconds, so a stale confirmed state cannot stick forever.
"""

from dataclasses import dataclass, field
import math
from typing import Iterable

from ai.fall_engine import CONFIRMED_FALL, NORMAL, SUSPECTED_FALL, UNOBSERVED
from ai.geometry_constants import (
    RISK_ASSOCIATION_MAX_DISTANCE,
    RISK_LYING_ASPECT,
    RISK_MIN_TORSO_FRACTION,
    RISK_POSE_HORIZONTAL_ANGLE,
    RISK_POSE_UPRIGHT_ANGLE,
    RISK_UPRIGHT_ASPECT,
)


LEVELS = ("normal", "suspected", "high", "recovery")
VERIFIERS = ("fall-finetuned-v1", "fall-finetuned-v2")

                                                                       
                                                                            
                              
MAX_HISTORY_GAP = 0.3
                                                                           
MOTION_WINDOW = 1.2
IDENTITY_RETENTION = 3.0

MIN_KEYPOINT_CONFIDENCE = 0.5
MIN_TORSO_FRACTION = RISK_MIN_TORSO_FRACTION
SUSPECT_SCORE = 0.40
HIGH_SCORE = 0.72
STATIC_LYING_SCORE = 0.20

                                  
SUSPICION_HOLD = 1.0
RECOVERY_SECONDS = 0.40
RECOVERY_CLEAR_SECONDS = 1.00
FEEDBACK_TTL = 0.35

ASSOCIATION_IOU_WEIGHT = 0.65
ASSOCIATION_MAX_DISTANCE = RISK_ASSOCIATION_MAX_DISTANCE
ASSOCIATION_MAX_AREA_RATIO = 4.0
ASSOCIATION_AMBIGUITY_MARGIN = 0.12
ASSOCIATION_MIN_IOU = 0.02
ASSOCIATION_MAX_NEAR_DISTANCE = 0.9


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _clamp(value, low=0.0, high=1.0):
    return max(low, min(high, value))


def _iou(a, b):
    intersection = max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(
        0.0, min(a[3], b[3]) - max(a[1], b[1]))
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[2] - b[0]) * (b[3] - b[1])
    union = area_a + area_b - intersection
    if union <= 0:
        return 0.0, float("inf")
    return intersection / union, max(area_a, area_b) / max(min(area_a, area_b), 1e-9)


def _box_score(a, b):
    """Association score for two boxes, or None when the pair is implausible."""
    overlap, area_ratio = _iou(a, b)
    height_a, height_b = a[3] - a[1], b[3] - b[1]
    scale = max(height_a, height_b, 1.0)
    distance = math.hypot((a[0] + a[2] - b[0] - b[2]) / 2,
                          (a[1] + a[3] - b[1] - b[3]) / 2) / scale
    if area_ratio > ASSOCIATION_MAX_AREA_RATIO:
        return None
    if distance > ASSOCIATION_MAX_DISTANCE:
        return None
    if overlap < ASSOCIATION_MIN_IOU and distance > ASSOCIATION_MAX_NEAR_DISTANCE:
        return None
    proximity = max(0.0, 1.0 - distance / ASSOCIATION_MAX_DISTANCE)
    return ASSOCIATION_IOU_WEIGHT * overlap + (1.0 - ASSOCIATION_IOU_WEIGHT) * proximity


@dataclass(frozen=True)
class RiskView:
    """One person's heuristic risk for the current observation.

    ``score`` is an uncalibrated heuristic in ``[0, 1]``.  ``level`` is one of
    ``normal``, ``suspected``, ``high`` or ``recovery``.  ``visible`` is True
    when this view came from a fresh observation; the analyzer never emits a
    missing observation as evidence.
    """

    track_id: int
    score: float
    level: str
    reason: str
    visible: bool

    def __post_init__(self):
        if type(self.track_id) is not int or self.track_id <= 0:
            raise ValueError("track_id must be a positive integer.")
        if not _finite(self.score) or not 0.0 <= self.score <= 1.0:
            raise ValueError("score must be a finite heuristic in [0, 1].")
        if self.level not in LEVELS:
            raise ValueError(f"unknown risk level {self.level!r}.")
        if not isinstance(self.reason, str) or not self.reason:
            raise ValueError("reason must be a nonempty string.")
        if type(self.visible) is not bool:
            raise ValueError("visible must be boolean.")


@dataclass(frozen=True)
class SchedulePlan:
    """Bounded work for the next pipeline frame.

    ``fps`` is the primary cadence, ``run_pose`` asks for a fresh pose frame,
    ``verifier`` is at most one model name (never both), and ``level`` is the
    aggregate risk level that produced this plan.
    """

    fps: float
    run_pose: bool
    verifier: str | None
    level: str

    def __post_init__(self):
        if not _finite(self.fps) or self.fps <= 0:
            raise ValueError("fps must be finite and positive.")
        if type(self.run_pose) is not bool:
            raise ValueError("run_pose must be boolean.")
        if self.verifier not in (None, *VERIFIERS):
            raise ValueError(f"unknown verifier {self.verifier!r}.")
        if self.level not in LEVELS:
            raise ValueError(f"unknown schedule level {self.level!r}.")


@dataclass
class _Sample:
    timestamp: float
    box: tuple
    height: float
    width: float
    aspect: float
    center_x: float
    center_y: float
    bottom_y: float
    angle: float | None = None
    extension: float | None = None
    lower_body: bool = False
    pose_upright: bool = False
    pose_horizontal: bool = False

    @property
    def upright(self):
        box_upright = self.aspect <= RISK_UPRIGHT_ASPECT
        return box_upright and not self.pose_horizontal and (
            self.angle is None or self.angle <= 35.0)

    @property
    def lying(self):
        return self.aspect >= RISK_LYING_ASPECT or self.pose_horizontal


@dataclass
class _Track:
    track_id: int
    box: tuple
    first_seen: float
    last_seen: float
    samples: list = field(default_factory=list)
    upright_ref: _Sample | None = None
    level: str = "normal"
    score: float = 0.0
    reason: str = "standing_stable"
    visible: bool = True
    suspected_since: float | None = None
    high_since: float | None = None
    signature_at: float | None = None
    recovered_since: float | None = None
    fsm_state: str | None = None
    fsm_at: float | None = None


def _level_rank(level):
    return {"normal": 0, "recovery": 1, "suspected": 2, "high": 3}[level]


def _max_level(levels):
    return max(levels, key=_level_rank, default="normal")


class RiskAnalyzer:
    """Conservative multi-person box/pose risk tracker.

    Call :meth:`update` once per primary frame.  The analyzer keeps its own
    stable track ids; it does not reuse the FSM's ids.  ``observe_tracks`` is
    optional feedback: boxes are matched conservatively, a confirmed FSM track
    becomes ``recovery`` (so the scheduler keeps a fast recovery cadence), and
    a suspected FSM track boosts the local score to at least ``suspected``.
    """

    def __init__(self, *, max_history_gap=MAX_HISTORY_GAP,
                 motion_window=MOTION_WINDOW,
                 min_keypoint_confidence=MIN_KEYPOINT_CONFIDENCE,
                 feedback_ttl=FEEDBACK_TTL):
        if not _finite(max_history_gap) or max_history_gap <= 0:
            raise ValueError("max_history_gap must be finite and positive.")
        if not _finite(motion_window) or motion_window <= 0:
            raise ValueError("motion_window must be finite and positive.")
        if not _finite(min_keypoint_confidence) or not 0.0 <= min_keypoint_confidence <= 1.0:
            raise ValueError("min_keypoint_confidence must be in [0, 1].")
        if not _finite(feedback_ttl) or feedback_ttl <= 0:
            raise ValueError("feedback_ttl must be finite and positive.")
        self.max_history_gap = max_history_gap
        self.motion_window = motion_window
        self.min_keypoint_confidence = min_keypoint_confidence
        self.feedback_ttl = feedback_ttl
        self._tracks: dict[int, _Track] = {}
        self._timestamp: float | None = None
        self._frame_shape: tuple[int, ...] | None = None
        self._next_track = 1
                                                                               
                                                                             
                           
        self._pending_feedback: list[tuple[float, tuple, str | None, bool]] = []

    @staticmethod
    def _time(timestamp):
        if not _finite(timestamp) or timestamp < 0:
            raise ValueError("timestamp must be finite and nonnegative.")

    @staticmethod
    def _validate_shape(frame_shape):
        shape = tuple(frame_shape)
        if len(shape) not in (2, 3) or any(type(v) is not int or v <= 0 for v in shape):
            raise ValueError("frame_shape must contain positive integer dimensions.")
        return shape

    @staticmethod
    def _observation_box(observation):
        try:
            box = tuple(observation.xyxy)
        except AttributeError as error:
            raise TypeError("observations must expose an xyxy box.") from error
        if (len(box) != 4 or not all(_finite(v) for v in box)
                or box[2] <= box[0] or box[3] <= box[1]):
            raise ValueError("observation xyxy must be a finite, positive-area pixel box.")
        return box

    def _reset_all(self):
        self._tracks.clear()
        self._pending_feedback.clear()
        self._frame_shape = None

    def _clear_history(self, track):
        """Drop temporal evidence, never the identity or FSM feedback."""
        track.samples.clear()
        track.upright_ref = None
        track.level = "normal"
        track.score = 0.0
        track.reason = "history_reset"
        track.suspected_since = None
        track.high_since = None
        track.signature_at = None
        track.recovered_since = None

    def update(self, observations: Iterable, timestamp: float,
               frame_shape: tuple[int, ...]) -> tuple[RiskView, ...]:
        """Consume one primary frame and return one visible view per person.

        Missing observations are not returned and never add evidence.  A
        duplicate timestamp is a no-op.  A rollback or a frame-shape change
        clears every history before the new frame is associated.
        """
        shape = self._validate_shape(frame_shape)
        observations = tuple(observations)
        boxes = tuple(self._observation_box(observation) for observation in observations)
        self._time(timestamp)
        if self._timestamp is not None:
            if timestamp < self._timestamp:
                self._reset_all()
            elif timestamp == self._timestamp and (
                    self._frame_shape is None or self._frame_shape == shape):
                return ()
        self._timestamp = timestamp
        if self._frame_shape is not None and self._frame_shape != shape:
            self._tracks.clear()
            self._pending_feedback.clear()
        self._frame_shape = shape

        for track in tuple(self._tracks.values()):
            if timestamp - track.last_seen > self.max_history_gap + 1e-9:
                self._clear_history(track)
            if timestamp - track.last_seen > IDENTITY_RETENTION:
                self._tracks.pop(track.track_id, None)

        matches, ambiguous_observations, ambiguous_tracks = self._associate(boxes)
        for track_id in ambiguous_tracks:
            track = self._tracks.get(track_id)
            if track is not None:
                                                                                  
                self._clear_history(track)
                track.visible = False
        matched_tracks = set(matches.values())
        for track in self._tracks.values():
            if track.track_id not in matched_tracks:
                track.visible = False
                if timestamp - track.last_seen > self.max_history_gap + 1e-9:
                    self._clear_history(track)

        observed = []
        for index, observation in enumerate(observations):
            track_id = matches.get(index)
            if track_id is None:
                if index in ambiguous_observations:
                    continue
                track_id = self._next_track
                self._next_track += 1
                track = _Track(track_id, boxes[index], timestamp, timestamp)
                self._tracks[track_id] = track
            else:
                track = self._tracks[track_id]
            self._observe(track, observation, boxes[index], timestamp)
            observed.append(track_id)
        self._apply_pending_feedback(timestamp)
        return tuple(self._view(self._tracks[track_id]) for track_id in observed)

    def observe_tracks(self, tracks: Iterable, timestamp: float) -> None:
        """Apply optional authoritative FSM feedback, matched by box.

        Call this immediately before :meth:`update` with the same timestamp.
        The feedback is stored on the matching internal track and the next
        ``update`` returns it in the corresponding :class:`RiskView`.  A
        confirmed FSM track maps to ``recovery``; a suspected one boosts the
        local level to at least ``suspected``.  Feedback older than
        ``feedback_ttl`` is ignored.
        """
        self._time(timestamp)
        views = tuple(tracks)
        if not views:
            return
        self._expire_pending_feedback(timestamp)
        internal = list(self._tracks.values())
        if not internal:
            for view in views:
                self._remember_pending_feedback(view, timestamp)
            return
        candidates = []
        for view_index, view in enumerate(views):
            try:
                box = tuple(view.xyxy)
            except AttributeError:
                continue
            if len(box) != 4 or not all(_finite(v) for v in box):
                continue
            for track in internal:
                score = _box_score(track.box, box)
                if score is not None:
                    candidates.append((score, view_index, track.track_id))
        if not candidates:
            for view in views:
                self._remember_pending_feedback(view, timestamp)
            return
        rows: dict[int, list[tuple[float, int]]] = {}
        columns: dict[int, list[tuple[float, int]]] = {}
        for score, view_index, track_id in candidates:
            rows.setdefault(view_index, []).append((score, track_id))
            columns.setdefault(track_id, []).append((score, view_index))
        for values in (*rows.values(), *columns.values()):
            values.sort(reverse=True)
        ambiguous_views = {key for key, values in rows.items() if len(values) > 1
                           and values[0][0] - values[1][0] <= ASSOCIATION_AMBIGUITY_MARGIN}
        ambiguous_tracks = {key for key, values in columns.items() if len(values) > 1
                            and values[0][0] - values[1][0] <= ASSOCIATION_AMBIGUITY_MARGIN}
        blocked_views = ambiguous_views | {
            view_index for track_id in ambiguous_tracks for _, view_index in columns[track_id]}
        ambiguous_tracks.update(track_id for view_index in ambiguous_views
                                for _, track_id in rows[view_index])
        matched = {}
        used = set()
        for score, view_index, track_id in sorted(candidates, reverse=True):
            if (view_index in blocked_views or track_id in ambiguous_tracks
                    or view_index in matched or track_id in used):
                continue
            matched[view_index] = track_id
            used.add(track_id)
        for view_index, track_id in matched.items():
            self._apply_feedback(self._tracks[track_id], views[view_index], timestamp)
        for view_index, view in enumerate(views):
            if view_index not in matched and view_index not in blocked_views:
                self._remember_pending_feedback(view, timestamp)

    def _expire_pending_feedback(self, timestamp):
        self._pending_feedback[:] = [
            item for item in self._pending_feedback
            if 0.0 <= timestamp - item[0] <= self.feedback_ttl + 1e-9]

    def _remember_pending_feedback(self, view, timestamp):
        try:
            box = tuple(view.xyxy)
        except AttributeError:
            return
        if len(box) != 4 or not all(_finite(v) for v in box):
            return
        state = getattr(view, "state", None)
        fall_detected = bool(getattr(view, "fall_detected", False))
        if not fall_detected and state not in (CONFIRMED_FALL, SUSPECTED_FALL, NORMAL):
            return
        self._pending_feedback.append((timestamp, box, state, fall_detected))

    def _apply_pending_feedback(self, timestamp):
        self._expire_pending_feedback(timestamp)
        if not self._pending_feedback or not self._tracks:
            return
        internal = list(self._tracks.values())
        candidates = []
        for item_index, (_, box, _, _) in enumerate(self._pending_feedback):
            for track in internal:
                score = _box_score(track.box, box)
                if score is not None:
                    candidates.append((score, item_index, track.track_id))
        if not candidates:
            return
        rows: dict[int, list[tuple[float, int]]] = {}
        columns: dict[int, list[tuple[float, int]]] = {}
        for score, item_index, track_id in candidates:
            rows.setdefault(item_index, []).append((score, track_id))
            columns.setdefault(track_id, []).append((score, item_index))
        for values in (*rows.values(), *columns.values()):
            values.sort(reverse=True)
        ambiguous_items = {key for key, values in rows.items() if len(values) > 1
                           and values[0][0] - values[1][0] <= ASSOCIATION_AMBIGUITY_MARGIN}
        ambiguous_tracks = {key for key, values in columns.items() if len(values) > 1
                            and values[0][0] - values[1][0] <= ASSOCIATION_AMBIGUITY_MARGIN}
        blocked_items = ambiguous_items | {
            item_index for track_id in ambiguous_tracks for _, item_index in columns[track_id]}
        ambiguous_tracks.update(track_id for item_index in ambiguous_items
                                for _, track_id in rows[item_index])
        matched = {}
        used = set()
        for score, item_index, track_id in sorted(candidates, reverse=True):
            if (item_index in blocked_items or track_id in ambiguous_tracks
                    or item_index in matched or track_id in used):
                continue
            matched[item_index] = track_id
            used.add(track_id)
        if not matched:
            return
        for item_index, track_id in matched.items():
            _, _, state, fall_detected = self._pending_feedback[item_index]
            self._apply_feedback_state(self._tracks[track_id], state,
                                       fall_detected, timestamp)
        self._pending_feedback[:] = [
            item for index, item in enumerate(self._pending_feedback)
            if index not in matched]

    def _apply_feedback(self, track, view, timestamp):
        self._apply_feedback_state(
            track, getattr(view, "state", None),
            bool(getattr(view, "fall_detected", False)), timestamp)

    def _apply_feedback_state(self, track, state, fall_detected, timestamp):
        if fall_detected or state == CONFIRMED_FALL:
            track.fsm_state = "confirmed"
            track.fsm_at = timestamp
            track.level = "recovery"
            track.score = max(track.score, 0.65)
            track.reason = "fsm_confirmed_recovery"
            track.recovered_since = track.recovered_since or timestamp
        elif state == SUSPECTED_FALL:
            track.fsm_state = "suspected"
            track.fsm_at = timestamp
            if track.level != "high":
                track.level = "suspected"
                track.score = max(track.score, 0.55)
                if track.reason in ("standing_stable", "no_fall_signature",
                                    "static_horizontal_pose", "history_reset"):
                    track.reason = "fsm_suspected"
        elif state == NORMAL:
            track.fsm_state = None
            track.fsm_at = None
            if track.level == "recovery":
                track.level = "normal"
                track.score = 0.05
                track.reason = "fsm_recovered"
                                                                         
                                                                               

    def _apply_fsm_ttl(self, track, timestamp):
        if track.fsm_at is None:
            return
        if timestamp - track.fsm_at > self.feedback_ttl + 1e-9:
            track.fsm_state = None
            track.fsm_at = None
            return
        if track.fsm_state == "confirmed":
            track.level = "recovery"
            track.score = max(track.score, 0.65)
            track.reason = "fsm_confirmed_recovery"
        elif track.fsm_state == "suspected" and track.level != "high":
            track.level = "suspected"
            track.score = max(track.score, 0.55)
            if track.reason in ("standing_stable", "no_fall_signature",
                                "static_horizontal_pose", "history_reset"):
                track.reason = "fsm_suspected"

    def _associate(self, boxes):
        rows: dict[int, list[tuple[float, int]]] = {}
        columns: dict[int, list[tuple[float, int]]] = {}
        for track in self._tracks.values():
            for index, box in enumerate(boxes):
                score = _box_score(track.box, box)
                if score is None:
                    continue
                rows.setdefault(track.track_id, []).append((score, index))
                columns.setdefault(index, []).append((score, track.track_id))
        for values in (*rows.values(), *columns.values()):
            values.sort(reverse=True)
        ambiguous_tracks = {key for key, values in rows.items() if len(values) > 1
                            and values[0][0] - values[1][0] <= ASSOCIATION_AMBIGUITY_MARGIN}
        ambiguous_observations = {key for key, values in columns.items() if len(values) > 1
                                  and values[0][0] - values[1][0] <= ASSOCIATION_AMBIGUITY_MARGIN}
        blocked_observations = ambiguous_observations | {
            index for track_id in ambiguous_tracks for _, index in rows[track_id]}
        ambiguous_tracks.update(track_id for index in ambiguous_observations
                                for _, track_id in columns[index])
        pairs = sorted(((score, track_id, index) for track_id, values in rows.items()
                        for score, index in values), reverse=True)
        matches, used = {}, set()
        for _, track_id, index in pairs:
            if (track_id in ambiguous_tracks or index in blocked_observations
                    or track_id in used or index in matches):
                continue
            matches[index] = track_id
            used.add(track_id)
        return matches, ambiguous_observations, ambiguous_tracks

    def _sample(self, observation, box, timestamp):
        height = box[3] - box[1]
        width = box[2] - box[0]
        angle = extension = None
        lower_body = False
        pose_upright = pose_horizontal = False
        points = tuple(getattr(observation, "keypoints", ()) or ())
        if getattr(observation, "posture_observed", True) and len(points) == 17:
            threshold = self.min_keypoint_confidence
            sides = [(shoulder, hip) for shoulder, hip in ((5, 11), (6, 12))
                     if min(points[shoulder][2], points[hip][2]) >= threshold]
            if sides:
                shoulder = tuple(sum(points[s][i] for s, _ in sides) / len(sides)
                                 for i in (0, 1))
                hip = tuple(sum(points[h][i] for _, h in sides) / len(sides)
                            for i in (0, 1))
                torso = math.hypot(hip[0] - shoulder[0], hip[1] - shoulder[1])
                if torso >= MIN_TORSO_FRACTION * height:
                    angle = math.degrees(math.atan2(abs(hip[0] - shoulder[0]),
                                                    abs(hip[1] - shoulder[1])))
                    legs = [ankle for knee, ankle in ((13, 15), (14, 16))
                            if points[knee][2] >= threshold and points[ankle][2] >= threshold]
                    if legs:
                        ankle = tuple(sum(points[j][i] for j in legs) / len(legs)
                                      for i in (0, 1))
                        extension = math.dist(shoulder, ankle) / max(height, 1.0)
                        visible = sum(point[2] >= threshold for point in points)
                        lower_body = len(sides) == 2 and visible >= 8
                    pose_upright = angle <= RISK_POSE_UPRIGHT_ANGLE and (extension is None or extension >= 0.35)
                    pose_horizontal = angle >= RISK_POSE_HORIZONTAL_ANGLE and (extension is None or extension >= 0.25)
        return _Sample(
            timestamp, box, height, width, width / max(height, 1.0),
            (box[0] + box[2]) / 2, (box[1] + box[3]) / 2, box[3],
            angle, extension, lower_body, pose_upright, pose_horizontal)

    def _transition(self, track, sample, timestamp):
        """Score an observed upright -> non-upright transition, if any."""
        reference = track.upright_ref
        if reference is None or reference is sample:
            return None
        dt = timestamp - reference.timestamp
        if dt <= 0 or dt > self.motion_window:
            return None
        height = max(reference.height, 1.0)
        descent = (sample.center_y - reference.center_y) / height
        speed = descent / dt
        compression = 1.0 - sample.height / height
        aspect_ratio = sample.aspect / max(reference.aspect, 1e-6)
        aspect_flip = (reference.aspect <= 0.95 and sample.aspect >= 1.20
                       and aspect_ratio >= 1.35)
        angle_change = None
        if sample.angle is not None and reference.angle is not None:
            angle_change = sample.angle - reference.angle
        pose_horizontal = sample.pose_horizontal and (
            reference.angle is None or angle_change is None
            or angle_change >= 20.0 or sample.angle >= 55.0)
                                                                                
                                                                         
                                                                       
        if (sample.pose_upright and not aspect_flip
                and compression < 0.25 and descent < 0.10):
            return None
        rapid = descent >= 0.12 and speed >= 0.35
        very_rapid = descent >= 0.35 and speed >= 1.00
        strong_geometry = (aspect_flip or pose_horizontal
                           or (sample.lying and rapid)
                           or (compression >= 0.35 and speed >= 0.80))
        high = ((rapid and (aspect_flip or pose_horizontal))
                or (aspect_flip and (rapid or pose_horizontal or compression >= 0.25))
                or (pose_horizontal and (rapid or compression >= 0.20))
                or (rapid and compression >= 0.30 and speed >= 0.80)
                or (very_rapid and (compression >= 0.15 or descent >= 0.45)))
        geometry = aspect_flip or pose_horizontal or compression >= 0.15 or sample.lying
        pose_rotation = pose_horizontal and (
            angle_change is None or angle_change >= 30.0 or sample.angle >= 65.0)
        suspected = (rapid
                     or (compression >= 0.12 and speed >= 0.30)
                     or (geometry and (descent >= 0.08 or speed >= 0.35))
                     or (aspect_flip and dt <= 0.8)
                     or pose_rotation)
        if not high and not suspected:
            return None
        score = 0.0
        score += min(0.25, max(descent, 0.0) / 0.50 * 0.25)
        score += min(0.20, max(speed, 0.0) / 2.00 * 0.20)
        if aspect_flip:
            score += 0.25
        if pose_horizontal:
            score += 0.20
        if compression >= 0.25:
            score += 0.10
        if sample.lying:
            score += 0.10
        if rapid:
            score += 0.10
        score = _clamp(score)
        if high:
            score = max(score, HIGH_SCORE)
            reason = "fall_pose_transition" if pose_horizontal else "fall_transition"
        else:
            score = max(score, SUSPECT_SCORE)
            reason = "rapid_descent"
        return {"high": high, "suspected": suspected, "score": score, "reason": reason}

    def _observe(self, track, observation, box, timestamp):
        sample = self._sample(observation, box, timestamp)
                                                                            
                                                                              
                                                                 
        early_descent = False
        if not sample.pose_upright:
            for previous in track.samples:
                dt = timestamp - previous.timestamp
                if not .15 <= dt <= .6:
                    continue
                drop = (sample.center_y - previous.center_y) / max(previous.height, 1.)
                compression = 1 - sample.height / max(previous.height, 1.)
                if ((drop >= .10 and drop / dt >= .6)
                        or (compression >= .15 and drop >= .06)):
                    early_descent = True
                    break
        track.box = box
        track.last_seen = timestamp
        track.visible = True
        track.samples.append(sample)
        track.samples[:] = [item for item in track.samples
                            if timestamp - item.timestamp <= self.motion_window + 1e-9]
        if sample.upright:
            track.upright_ref = sample
        elif track.upright_ref is not None and (
                timestamp - track.upright_ref.timestamp > self.motion_window + 1e-9):
            track.upright_ref = None
        self._evaluate(track, sample, timestamp)
        weak_label = (getattr(observation, "posture_observed", True)
                      and getattr(observation, "fallen_confidence", 0.) >= .4
                      and not sample.pose_upright)
        if track.level == "normal" and (early_descent or weak_label):
            track.level = "suspected"
            track.score = SUSPECT_SCORE
            track.reason = "early_box_descent" if early_descent else "classifier_verify"
            track.suspected_since = timestamp
        self._apply_fsm_ttl(track, timestamp)

    def _evaluate(self, track, sample, timestamp):
        if sample.upright:
            track.upright_ref = sample
            if track.level in ("high", "suspected"):
                if track.recovered_since is None:
                    track.recovered_since = timestamp
                elapsed = timestamp - track.recovered_since
                if elapsed >= RECOVERY_SECONDS:
                    if track.level == "high":
                        track.level = "recovery"
                        track.score = 0.35
                        track.reason = "upright_recovery"
                    else:
                        track.level = "normal"
                        track.score = 0.05
                        track.reason = "upright_recovery_cleared"
                    track.signature_at = None
                    track.suspected_since = None
                elif track.level == "high":
                    track.score = max(track.score, HIGH_SCORE)
                    track.reason = "fall_hold"
                else:
                    track.score = max(track.score, SUSPECT_SCORE)
                    track.reason = "risk_hold"
            elif track.level == "recovery":
                if track.recovered_since is None:
                    track.recovered_since = timestamp
                if timestamp - track.recovered_since >= RECOVERY_CLEAR_SECONDS:
                    track.level = "normal"
                    track.score = 0.05
                    track.reason = "recovered"
                else:
                    track.score = 0.30
                    track.reason = "upright_recovery"
            else:
                track.level = "normal"
                track.score = 0.05
                track.reason = "standing_stable"
                track.suspected_since = None
                track.signature_at = None
            return

        track.recovered_since = None
        event = self._transition(track, sample, timestamp)
        if event is not None and event["high"]:
            track.level = "high"
            track.score = event["score"]
            track.reason = event["reason"]
            track.signature_at = timestamp
            track.high_since = timestamp
            track.suspected_since = None
            return
        if track.level == "high" and track.signature_at is not None:
                                                                            
                                                                              
                                                                        
            track.score = max(track.score, HIGH_SCORE)
            track.reason = "fall_hold"
            return
        if event is not None and event["suspected"]:
            if track.level != "high":
                track.level = "suspected"
                track.score = event["score"]
                track.reason = event["reason"]
                if track.suspected_since is None:
                    track.suspected_since = timestamp
            return
        if track.level == "suspected":
            if (track.suspected_since is not None
                    and timestamp - track.suspected_since <= SUSPICION_HOLD + 1e-9):
                track.score = max(track.score, SUSPECT_SCORE)
                track.reason = "risk_hold"
                return
            track.level = "normal"
            track.score = 0.10
            track.reason = "suspicion_timeout"
            track.suspected_since = None
            return
        if sample.lying:
                                                                            
                                                                            
                                  
            track.level = "normal"
            track.score = STATIC_LYING_SCORE
            track.reason = "static_horizontal_pose"
        else:
            track.level = "normal"
            track.score = 0.10
            track.reason = "no_fall_signature"

    def refine(self, observations: Iterable, timestamp: float,
               frame_shape: tuple[int, ...]) -> tuple[RiskView, ...]:
        """Add fresh fused pose at an already-consumed timestamp.

        The primary boxes may arrive before the pose/refinement model.  Calling
        ``refine`` with the *same* timestamp replaces that track's existing
        sample in place: it never appends a second sample and never credits the
        same interval twice.  Matched tracks are re-evaluated with pose and the
        returned views already include any pending FSM feedback.  A later
        timestamp safely falls through to :meth:`update`; a rollback or shape
        change clears history first.
        """
        shape = self._validate_shape(frame_shape)
        observations = tuple(observations)
        boxes = tuple(self._observation_box(observation) for observation in observations)
        self._time(timestamp)
        if self._timestamp is None:
            return self.update(observations, timestamp, shape)
        if timestamp < self._timestamp or (
                self._frame_shape is not None and self._frame_shape != shape):
            self._reset_all()
            self._timestamp = None
            return self.update(observations, timestamp, shape)
        if timestamp > self._timestamp:
            return self.update(observations, timestamp, shape)

        matches, ambiguous_observations, ambiguous_tracks = self._associate(boxes)
        for track_id in ambiguous_tracks:
            self._clear_history(self._tracks[track_id])
        self._apply_pending_feedback(timestamp)
        views = []
        for index, observation in enumerate(observations):
            track_id = matches.get(index)
            if track_id is None:
                if index in ambiguous_observations or not getattr(observation, "keypoints", ()):
                    continue
                track_id = self._next_track
                self._next_track += 1
                track = _Track(track_id, boxes[index], timestamp, timestamp)
                self._tracks[track_id] = track
                self._observe(track, observation, boxes[index], timestamp)
                self._apply_pending_feedback(timestamp)
                views.append(self._view(track))
                continue
            track = self._tracks[track_id]
            if not track.samples or track.samples[-1].timestamp != timestamp:
                                                                              
                                                                              
                self._observe(track, observation, boxes[index], timestamp)
                self._apply_pending_feedback(timestamp)
                views.append(self._view(track))
                continue
            refined = self._sample(observation, boxes[index], timestamp)
                                                                              
            if refined.angle is None and not refined.pose_horizontal:
                continue
            track.samples[-1] = refined
            track.box = boxes[index]
            track.last_seen = timestamp
            self._refresh_upright_ref(track)
            if refined.upright and track.high_since == timestamp:
                                                                               
                                                                        
                track.level = "normal"
                track.score = 0.05
                track.reason = "pose_refined_upright"
                track.high_since = None
                track.signature_at = None
                track.suspected_since = None
                track.recovered_since = None
            elif (refined.upright and track.level == "suspected"
                  and track.suspected_since == timestamp):
                track.level = "normal"
                track.score = 0.05
                track.reason = "pose_refined_upright"
                track.suspected_since = None
            else:
                self._evaluate(track, refined, timestamp)
            self._apply_fsm_ttl(track, timestamp)
            track.visible = True
            views.append(self._view(track))
        return tuple(views)

    def _refresh_upright_ref(self, track):
        track.upright_ref = None
        for sample in reversed(track.samples):
            if sample.upright:
                track.upright_ref = sample
                return

    @staticmethod
    def _view(track):
        return RiskView(track.track_id, round(_clamp(track.score), 6),
                        track.level, track.reason, bool(track.visible))


RISK_HOLD_SECONDS = 0.60
NEW_TRACK_GAP = 1.00
MAX_POSE_GAP = 0.30
RECOVERY_MAX_POSE_GAP = 0.20


class AdaptiveScheduler:
    """Bounded pose/verifier cadence driven by the analyzer's risk views.

    One plan can request at most one verifier model.  Verifier calls alternate
    ``fall-finetuned-v1`` / ``fall-finetuned-v2`` and obey ``verify_interval``.
    Pose runs immediately for a new primary track or a high-risk view, and
    otherwise follows ``pose_interval`` with an anticipation rule so a visible
    normal person never has a pose gap above ``0.3 s``.  Recovery uses a
    ``0.20 s`` ceiling (at least 5 Hz), keeping the FSM's fresh-pose input
    inside its ``0.3 s`` maximum gap even when the primary cadence is 6 fps.
    With no primary people, pose still runs periodically to rescue baseline
    blind spots.
    """

    def __init__(self, normal_fps=10, suspect_fps=15, pose_interval=0.2,
                 verify_interval=0.2, recovery_fps=6):
        for name, value in (("normal_fps", normal_fps), ("suspect_fps", suspect_fps),
                            ("pose_interval", pose_interval),
                            ("verify_interval", verify_interval),
                            ("recovery_fps", recovery_fps)):
            if not _finite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive.")
        self.normal_fps = float(normal_fps)
        self.suspect_fps = float(suspect_fps)
        self.pose_interval = float(pose_interval)
        self.verify_interval = float(verify_interval)
        self.recovery_fps = float(recovery_fps)
        self._reset_state()

    def _reset_state(self):
        self._last_pose_at = None
        self._last_verify_at = None
        self._verifier_index = 0
        self._seen_at = {}
        self._held = {}
        self._last_timestamp = None
        self._initialized = False

    @staticmethod
    def _time(timestamp):
        if not _finite(timestamp) or timestamp < 0:
            raise ValueError("timestamp must be finite and nonnegative.")

    def _pose_due(self, timestamp, fps, max_gap):
        if self._last_pose_at is None:
            return True
        elapsed = timestamp - self._last_pose_at
        if elapsed < 0:
            return True
        if elapsed >= self.pose_interval - 1e-9:
            return True
                                                                              
                                              
        return elapsed + 1.0 / fps > max_gap - 1e-9

    def _verify_due(self, timestamp):
        return (self._last_verify_at is None
                or timestamp - self._last_verify_at >= self.verify_interval - 1e-9)

    def plan(self, risks: Iterable[RiskView], timestamp: float, *,
             has_people: bool = True) -> SchedulePlan:
        """Return the bounded work for this frame."""
        self._time(timestamp)
        if type(has_people) is not bool:
            raise ValueError("has_people must be boolean.")
        risks = tuple(risks)
        for risk in risks:
            if risk.level not in LEVELS:
                raise ValueError(f"unknown risk level {risk.level!r}.")
        if self._last_timestamp is not None and timestamp < self._last_timestamp:
            self._reset_state()
        self._last_timestamp = timestamp

        self._seen_at = {track_id: seen for track_id, seen in self._seen_at.items()
                         if timestamp - seen <= 10.0 and timestamp >= seen}
        new_track = False
        for risk in risks:
            last_seen = self._seen_at.get(risk.track_id)
            if (last_seen is None or timestamp - last_seen > NEW_TRACK_GAP
                    or timestamp < last_seen):
                new_track = True
            self._seen_at[risk.track_id] = timestamp

        for risk in risks:
            if risk.level != "normal":
                self._held[risk.track_id] = (risk.level, timestamp)
        self._held = {track_id: item for track_id, item in self._held.items()
                      if timestamp - item[1] <= RISK_HOLD_SECONDS + 1e-9}
        levels = [risk.level for risk in risks] + [level for level, _ in self._held.values()]
        level = _max_level(levels)
        if not risks and not self._held:
            level = "normal"
        has_recovery = "recovery" in levels
        visible = any(bool(getattr(risk, "visible", False)) for risk in risks)
        first_plan = not self._initialized
        self._initialized = True

        if level in ("high", "suspected"):
            fps = self.suspect_fps
        elif level == "recovery":
            fps = max(self.recovery_fps, 5.0)
        else:
            fps = self.normal_fps

        run_pose = False
        duplicate_time = self._last_pose_at == timestamp
        if not duplicate_time and (new_track or level == "high"):
            run_pose = True
        elif (level in ("suspected", "recovery") or visible or first_plan
              or not has_people):
            max_gap = RECOVERY_MAX_POSE_GAP if has_recovery else MAX_POSE_GAP
            run_pose = self._pose_due(timestamp, fps, max_gap)
        if run_pose:
            self._last_pose_at = timestamp

        verifier = None
        if has_people and level in ("suspected", "high") and self._verify_due(timestamp):
            verifier = VERIFIERS[self._verifier_index % len(VERIFIERS)]
            self._verifier_index += 1
            self._last_verify_at = timestamp

        return SchedulePlan(round(fps, 6), run_pose, verifier, level)
