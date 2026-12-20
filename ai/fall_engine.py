"""Conservative, geometric fall hypotheses, not medical diagnoses.

Call update once per inference result, with its source_received_at (not inference
completion time). Call mark_unobserved for a stale source/AI result. No clocks,
models, cameras, or third-party packages are used here. Geometry cannot establish
identity through crossings; ambiguous matches invalidate temporal evidence.
"""

from dataclasses import dataclass, field, fields, replace
import math
from typing import Iterable

from ai.kalman_filter import BoxKalman
from ai.occlusion_evidence import OcclusionEvidence
from ai.partial_landing import PartialLanding
from ai.point_filter import KeypointSmoother


NORMAL = "BINH THUONG"
SUSPECTED_FALL = "NGHI NGO"
CONFIRMED_FALL = "DA NGA"
UNOBSERVED = "MAT DAU"
Features = tuple[tuple[str, float | bool], ...]


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _probability(value):
    return _finite(value) and 0 <= value <= 1


@dataclass(frozen=True)
class PersonObservation:
    xyxy: tuple[float, float, float, float]
    confidence: float
    fallen_confidence: float = 0.0
    keypoints: tuple[tuple[float, float, float], ...] = ()
    posture_observed: bool = True
                                                                           
                                                                          
                                                                              
                                                       
    fallen_member_count: int = 0
                                                                          
                                                                             
                                                                                
    appearance: tuple[float, ...] = ()

    def __post_init__(self):
        if type(self.posture_observed) is not bool:
            raise ValueError("posture_observed must be boolean.")
        if type(self.fallen_member_count) is not int or self.fallen_member_count < 0:
            raise ValueError("fallen_member_count must be a nonnegative integer.")
        appearance = tuple(float(v) for v in self.appearance)
        if not all(_finite(v) for v in appearance):
            raise ValueError("appearance must contain finite floats.")
        object.__setattr__(self, "appearance", appearance)
        box = tuple(self.xyxy)
        points = tuple(tuple(point) for point in self.keypoints)
        if (len(box) != 4 or not all(_finite(v) for v in box)
                or box[2] <= box[0] or box[3] <= box[1]):
            raise ValueError("xyxy must be a finite, positive-area pixel box.")
        if not _probability(self.confidence) or not _probability(self.fallen_confidence):
            raise ValueError("Observation confidences must be in [0, 1].")
        if len(points) not in (0, 17) or any(
            len(p) != 3 or not all(_finite(v) for v in p) or not _probability(p[2])
            for p in points
        ):
            raise ValueError("keypoints must be empty or COCO17 (x, y, confidence).")
        object.__setattr__(self, "xyxy", box)
        object.__setattr__(self, "keypoints", points)


@dataclass(frozen=True)
class FallConfig:
    min_detection_confidence: float = 0.4
    min_tracking_confidence: float = 0.2
    min_keypoint_confidence: float = 0.5
    min_visible_keypoints: int = 8
    min_body_height: float = 32.0
    min_torso_fraction: float = 0.08
    fallen_label_threshold: float = 0.6
    fallen_label_reset_threshold: float = 0.3
    association_min_iou: float = 0.1
    association_max_distance: float = 0.9
    association_max_area_ratio: float = 4.0
    association_iou_weight: float = 0.65
    association_ambiguity_margin: float = 0.12
    furniture_max_rise: float = 0.22
                                                                             
                                                                             
                                                                             
                                                                             
    recall_first: bool = False
    association_use_kalman: bool = True
    association_kalman_max_velocity: float = 2.0
    max_track_gap: float = 1.0
                                                                             
                                                                            
                                                                               
    confirmed_retention_seconds: float = 3.0
    identity_retention_seconds: float = 3.0
    max_frame_gap: float = 0.3
    baseline_seconds: float = 0.5
    baseline_min_samples: int = 3
    baseline_max_angle: float = 25.0
    baseline_max_aspect: float = 0.8
    baseline_min_leg_extension: float = 0.35
    baseline_seated_max_aspect: float = 1.25
    baseline_max_position_change: float = 0.08
    baseline_max_angle_change: float = 10.0
    baseline_max_height_change: float = 0.15
    occlusion_grace_seconds: float = 0.7
    motion_window: float = 0.8
    min_drop: float = 0.28
    partial_min_drop: float = 0.18
    min_descent_speed: float = 0.65
    min_angle_change: float = 45.0
    min_angular_speed: float = 85.0
    post_min_angle: float = 55.0
    post_min_extension: float = 0.6
    alternate_min_angle: float = 35.0
    alternate_min_aspect: float = 1.25
    alternate_max_height_ratio: float = 0.65
    alternate_min_horizontal_extension: float = 0.6
    verify_seconds: float = 0.6
    verify_min_samples: int = 4
    suspicion_timeout: float = 2.5
    recovery_seconds: float = 0.6
    cooldown_seconds: float = 5.0
    down_seconds: float = 1.2
    down_min_aspect: float = 1.5
    keypoint_smoothing: bool = False
    smoothing_min_cutoff: float = 1.5
    smoothing_beta: float = 5.0
    smoothing_derivative_cutoff: float = 1.0
                                                                             
                                                                          
                                                                         
                                                                                 
                                                                             
                                                                            
                    
    label_min_members: int = 2
    label_min_frames: int = 3
    label_window_seconds: float = 1.2
                                                                            
                                                                           
                                                                              
    min_uncontrolled_acceleration: float = 2.5
    min_uncontrolled_residual: float = 0.2
                                                                            
                                                                             
                                                                               
    kalman_reference_fps: float = 10.0
                                                                          
                                                                             
                                                                        
    appearance_match_distance: float = 0.45
    association_appearance_weight: float = 0.15
                                                                             
                                                                              
                                                                           
                                                  
    ground_lying_ratio: float = 2.0

    def __post_init__(self):
        integers = {"min_visible_keypoints": (8, 17), "baseline_min_samples": (2, None),
                    "verify_min_samples": (2, None), "label_min_members": (1, None),
                    "label_min_frames": (1, None)}
        probabilities = {
            "min_detection_confidence", "min_tracking_confidence", "min_keypoint_confidence", "min_torso_fraction",
            "fallen_label_threshold", "fallen_label_reset_threshold", "association_min_iou",
            "association_iou_weight", "association_ambiguity_margin",
        }
        angles = {"baseline_max_angle", "baseline_max_angle_change", "min_angle_change", "post_min_angle", "alternate_min_angle"}
        for item in fields(self):
            name, value = item.name, getattr(self, item.name)
            if name in ("keypoint_smoothing", "association_use_kalman", "recall_first"):
                if type(value) is not bool:
                    raise ValueError(f"{name} must be boolean.")
                continue
            if name in integers:
                low, high = integers[name]
                if type(value) is not int or value < low or (high is not None and value > high):
                    raise ValueError(f"Invalid {name}.")
            elif not _finite(value) or value <= 0:
                                                                                 
                if name not in probabilities or not _probability(value):
                    raise ValueError(f"{name} must be finite and positive.")
            if name in probabilities and not _probability(value):
                raise ValueError(f"{name} must be in [0, 1].")
            if name in angles and not 0 < value < 90:
                raise ValueError(f"{name} must be in (0, 90) degrees.")
        if not (self.min_tracking_confidence <= self.min_detection_confidence
                and self.fallen_label_reset_threshold < self.fallen_label_threshold
                and self.max_frame_gap <= self.max_track_gap
                and self.max_frame_gap <= self.motion_window
                and self.max_frame_gap <= self.occlusion_grace_seconds
                and self.baseline_max_aspect <= self.baseline_seated_max_aspect
                and self.baseline_max_position_change < 1
                and self.baseline_max_height_change < 1
                and self.partial_min_drop <= self.min_drop
                and self.max_track_gap <= self.confirmed_retention_seconds
                and self.verify_seconds < self.suspicion_timeout
                and self.baseline_max_angle < self.post_min_angle
                and self.alternate_min_angle <= self.post_min_angle
                and self.association_max_area_ratio >= 1):
            raise ValueError("Inconsistent fall thresholds or time budgets.")


@dataclass(frozen=True)
class FallEvent:
    track_id: int
    event_id: str | None
    state: str
    timestamp: float
    reason: str
    features: Features = ()


@dataclass(frozen=True)
class TrackView:
    track_id: int
    xyxy: tuple[float, float, float, float]
    state: str
    observation_quality: bool
    event_id: str | None = None
    features: Features = ()
    visible: bool = False
    observation_age: float = 0.0
    fall_detected: bool = False


@dataclass(frozen=True)
class _Sample:
    timestamp: float
    height: float
    torso_y: float
    angle: float
    aspect: float
    extension: float
    horizontal_extension: float
    leg_extension: float
    lower_body: bool
    raised_legs: bool
    hip_y: float
    torso_x: float
    bottom_y: float


@dataclass
class _Track:
    track_id: int
    xyxy: tuple[float, float, float, float]
    last_seen: float
    state: str = NORMAL
    phase: str = NORMAL                                                   
    quality: bool = False
    visible: bool = True
    keypoints: tuple[tuple[float, float, float], ...] = ()
    keypoint_filter: KeypointSmoother | None = field(default=None, repr=False)
    event_id: str | None = None
    suspected_at: float | None = None
    label_latched: bool = False
                                                                         
                                                                    
    label_hits: list[tuple[float, float]] = field(default_factory=list)
                                                                           
                                                                             
    motion_evidence: dict[str, float] = field(default_factory=dict)
                                                                           
    appearance: tuple[float, ...] = ()
                                                                 
    ground_length: float | None = None
    baseline: _Sample | None = None
    baseline_seen_at: float | None = None
    baseline_candidate: _Sample | None = None
    baseline_samples: int = 0
    motion_samples: list[_Sample] = field(default_factory=list)
    upright_since: float | None = None
    upright_samples: int = 0
    motion_height: float | None = None
    descent_base: _Sample | None = None
    down_since: float | None = None
    down_samples: int = 0
    down_latched: bool = False
    verify_since: float | None = None
    verify_samples: int = 0
    recovered_since: float | None = None
    cooldown_until: float | None = None
    features: dict[str, float | bool] = field(default_factory=dict)
    occlusion: OcclusionEvidence = field(default_factory=OcclusionEvidence)
    partial: PartialLanding = field(default_factory=PartialLanding)
                                                                            
                                                                              
    floor_y: float | None = None
    floor_height: float | None = None
    kalman: BoxKalman | None = field(default=None, repr=False)
    kalman_predicted: tuple[float, float, float, float] | None = field(
        default=None, repr=False)
                                                                              
                                                                      
    kalman_at: float | None = field(default=None, repr=False)
    identity_uncertain: bool = False                                                 


def _iou(a, b):
    intersection = max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(
        0.0, min(a[3], b[3]) - max(a[1], b[1]))
    area_a, area_b = (a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1])
    return intersection / (area_a + area_b - intersection), max(area_a, area_b) / min(area_a, area_b)


class FallEngine:
    """Single-consumer tracker/FSM. All durations are seconds in input time.

    Events describe transitions only (no per-frame standing/sitting logs). A high
    fallen label emits SUSPECTED_FALL only when usable pose shows a non-upright,
    non-seated geometry — a label on a pose-less or verifiably upright box never
    suspects alone. Without pose, UNOBSERVED also reports unavailable verification.
    Missing torso/ambiguous identity clears continuity. One visible leg can supply
    lower-body geometry. A separate curled-landing path permits hidden legs only
    after measured rapid fall motion, deep torso descent and sustained compact
    bilateral-torso observations. A persistent horizontal pose alone raises an
    inspection hypothesis without proving a fall occurred.
    A separate bounded occlusion path requires observed shoulder descent and repeated
    reliable down poses; missing time never contributes to its verification budget.
    Visibility is separate from verification quality. Weak detections cannot seed
    motion. An existing partial candidate can use them only with many confident
    landmarks and a continuous identity. Dormant IDs require unique strong box
    and landmark overlap to return; dormant recovery never restores temporal
    evidence. Confirmed or crossing-ambiguous identities are not resurrected.
    A per-track constant-velocity Kalman filter (SORT cadence) extrapolates each
    box one frame ahead; the prediction is a rescue-only association hint for a
    fast fall the measured box can no longer reach — it never loosens a gate
    and never contributes FSM evidence.
    Stable standing or seated poses can supply a frozen pre-motion reference.
    Short occlusions retain only previously measured fall evidence; verification
    restarts after a conservative association and fresh torso observations.
    Every confirmation also requires the down body to rest at the track's own
    floor line (EMA feet level from upright observations): a body resting
    clearly above it — on a bed, bench or table — is furniture contact and is
    never confirmed as a fall. Without upright history the check is silent.
    A partial-landing path can instead verify visible extended legs or repeated
    low poses corroborated by image labels after measured descent. It compares
    the same landmarks across frames and does not require floor contact.
    With ``recall_first`` the operator chooses coverage over precision: the
    furniture-contact veto is disabled (falls onto beds, mattresses, sofas and
    chairs alert like floor falls), a strong fallen label suspects even without
    usable pose, a slumped/seated body with a fallen label alerts, and an
    unverified suspicion stays latched until an observed upright recovery or
    the identity leaving the scene — no suspicion-timeout dismissal. Missing data cannot dismiss an event. Seated-origin accuracy is not calibrated.

    CONFIRMED_FALL is an algorithmic hypothesis. It stays latched while the
    person remains down and cannot repeatedly confirm the same fall; it clears
    only after the cooldown has elapsed and a sustained upright pose is observed.
    """

    def __init__(self, config: FallConfig | None = None, *, ground_plane=None):
        self.config = config if config is not None else FallConfig()
        if not isinstance(self.config, FallConfig):
            raise TypeError("config must be FallConfig.")
        if ground_plane is not None:
            from ai.ground_plane import GroundPlane
            if not isinstance(ground_plane, GroundPlane):
                raise TypeError("ground_plane must be a GroundPlane instance.")
        self.ground_plane = ground_plane
        self._tracks: dict[int, _Track] = {}
        self._dormant: dict[int, _Track] = {}
        self._timestamp: float | None = None                                   
        self._unobserved_timestamp: float | None = None                                
        self._shape: tuple[int, ...] | None = None
                                                    
        self._next_track = 1
        self._next_event = 1

    @staticmethod
    def _time(timestamp):
        if not _finite(timestamp) or timestamp < 0:
            raise ValueError("timestamp must be finite and nonnegative.")

    def _advance(self, timestamp):
        self._time(timestamp)
        if self._timestamp is not None:
            if timestamp == self._timestamp:
                return False
            if timestamp < self._timestamp:
                self._tracks.clear()
                self._dormant.clear()
                self._shape = None
                self._unobserved_timestamp = None
        self._timestamp = timestamp
        return True

    def update(self, observations: Iterable[PersonObservation], timestamp: float,
               frame_shape: tuple[int, ...]) -> tuple[FallEvent, ...]:
        """Consume one processed frame (height, width[, channels]). Duplicates are no-ops."""
        shape = tuple(frame_shape)
        if len(shape) not in (2, 3) or any(type(v) is not int or v <= 0 for v in shape):
            raise ValueError("frame_shape must contain positive integer dimensions.")
        observations = tuple(observations)
        if any(not isinstance(o, PersonObservation) for o in observations):
            raise TypeError("observations must contain PersonObservation values.")
        if not self._advance(timestamp):
            return ()
        if self._shape is not None and self._shape != shape:
            self._tracks.clear()
            self._dormant.clear()
        self._shape = shape
        c = self.config
        height, width = shape[:2]
        observations = tuple(o for o in observations if o.confidence >= c.min_tracking_confidence
                             and o.xyxy[2] > 0 and o.xyxy[3] > 0
                             and o.xyxy[0] < width and o.xyxy[1] < height)
        events: list[FallEvent] = []
        if self._unobserved_timestamp is not None and timestamp <= self._unobserved_timestamp:
                                                                               
                                                                        
            for track in self._tracks.values():
                self._missing(track, timestamp, "result_predates_stale_mark", events)
            return tuple(events)
        for track in tuple(self._tracks.values()):
            if not track.identity_uncertain and timestamp - track.last_seen > c.max_frame_gap:
                self._missing(track, timestamp, "observation_gap", events)
                                                                            
                                                                           
                                                                             
                                                                              
                                                               
            retention = (c.confirmed_retention_seconds
                         if track.phase == CONFIRMED_FALL and c.recall_first
                         else c.max_track_gap)
            if timestamp - track.last_seen > retention:
                track.occlusion.clear()
                track.partial.clear()
                self._tracks.pop(track.track_id)
                if not track.identity_uncertain and track.phase == NORMAL:
                    self._dormant[track.track_id] = track
        self._dormant = {i: t for i, t in self._dormant.items()
                         if timestamp - t.last_seen <= c.identity_retention_seconds}
                                                                               
                                                                              
                                                                           
                                                                              
                                                                  
        for track in self._tracks.values():
            if track.kalman is not None and not track.identity_uncertain:
                elapsed = (timestamp - track.kalman_at
                           if track.kalman_at is not None else 0.0)
                step = min(max(elapsed, 0.0), c.max_frame_gap) * c.kalman_reference_fps
                track.kalman_at = timestamp
                if step > 0:
                    track.kalman_predicted = track.kalman.predict(dt=step)
                else:
                                                                             
                                                                     
                    track.kalman_predicted = track.kalman.box
            else:
                track.kalman_predicted = None
        matches, eligible, ambiguous = self._associate(observations)
        matched_tracks = set(matches.values())
                                                                           
                                                                            
                                                                             
                                                                            
                                                                        
        if not observations and len(self._tracks) > 1:
            live = list(self._tracks.values())
            for i, first in enumerate(live):
                for second in live[i + 1:]:
                    x1, y1, x2, y2 = first.xyxy
                    a1, b1, a2, b2 = second.xyxy
                    scale = max(y2 - y1, b2 - b1, 1.0)
                    horizontal_gap = max(0.0, max(x1, a1) - min(x2, a2))
                    vertical_gap = max(0.0, max(y1, b1) - min(y2, b2))
                    if horizontal_gap <= .4 * scale and vertical_gap <= .4 * scale:
                        ambiguous.update((first.track_id, second.track_id))
        for track in self._tracks.values():
            if track.track_id not in matched_tracks and not track.identity_uncertain:
                reason = "ambiguous_association" if track.track_id in ambiguous else "not_matched"
                self._missing(track, timestamp, reason, events)
        if ambiguous:
                                                                            
                                                                            
            for index, observation in enumerate(observations):
                if index not in matches:
                    box = observation.xyxy
                    for track_id in ambiguous:
                        track = self._tracks[track_id]
                        x1, y1, x2, y2 = track.xyxy
                        scale = max(y2 - y1, box[3] - box[1], 1.0)
                        dx = max(0.0, max(x1, box[0]) - min(x2, box[2]))
                        dy = max(0.0, max(y1, box[1]) - min(y2, box[3]))
                        if dx <= .4 * scale and dy <= .4 * scale:
                            eligible.add(index)
                            break
        unmatched = [i for i, o in enumerate(observations)
                     if i not in matches and i not in eligible
                     and o.confidence >= c.min_detection_confidence]
        recovered = self._recover_identities(observations, unmatched)
        for index, observation in enumerate(observations):
            track_id = matches.get(index)
            if track_id is None:
                if index in eligible or observation.confidence < c.min_detection_confidence:
                    continue
                track_id = recovered.get(index)
                if track_id is not None:
                    revived = self._dormant.pop(track_id)
                                                                              
                                                                           
                                                                    
                    revived.kalman = None
                    revived.kalman_predicted = None
                    self._clear_continuity(revived)
                    revived.occlusion.clear()
                    revived.partial.clear()
                    if revived.phase == SUSPECTED_FALL:
                        revived.phase = NORMAL
                        revived.state = NORMAL
                        revived.event_id = None
                        revived.suspected_at = None
                    self._tracks[track_id] = revived
                else:
                    track_id = self._next_track
                    self._next_track += 1
                    self._tracks[track_id] = _Track(track_id, observation.xyxy, timestamp)
            self._observe(self._tracks[track_id], observation, timestamp, events)
        return tuple(events)

    def mark_unobserved(self, timestamp: float, reason: str = "source_stale") -> tuple[FallEvent, ...]:
        """Invalidate continuity using watchdog time, separate from source time.

        A result already in flight may subsequently have an older source timestamp.
        It must not look like a source-clock rollback or inherit pre-stale motion.
        Only update advances the consumed source watermark. Duplicate/backward
        watchdog marks are no-ops; an actual backward update still resets tracks.
        """
        if not isinstance(reason, str) or not reason:
            raise ValueError("reason must be a nonempty string.")
        self._time(timestamp)
        if ((self._timestamp is not None and timestamp <= self._timestamp)
                or (self._unobserved_timestamp is not None
                    and timestamp <= self._unobserved_timestamp)):
            return ()
        self._unobserved_timestamp = timestamp
        events: list[FallEvent] = []
        for track in tuple(self._tracks.values()):
                                                                             
                                                                        
                                                              
            track.identity_uncertain = True
            track.occlusion.clear()
            track.partial.clear()
            self._missing(track, timestamp, reason, events)
            if timestamp - track.last_seen > self.config.max_track_gap:
                self._tracks.pop(track.track_id)
                if not track.identity_uncertain and track.phase == NORMAL:
                    self._dormant[track.track_id] = track
        self._dormant = {i: t for i, t in self._dormant.items()
                          if timestamp - t.last_seen <= self.config.identity_retention_seconds}
        return tuple(events)

    def snapshot(self, timestamp: float) -> tuple[TrackView, ...]:
        """Read-only view; age can hide quality, but cannot advance the FSM or timers.

        Use mark_unobserved to commit staleness and emit its transition. A snapshot
        alone never manufactures verification time or resets input time.
        """
        self._time(timestamp)
        views = []
        for t in self._tracks.values():
            age = timestamp - t.last_seen
                                                                              
                                                                              
                                                                       
                                            
            if t.phase == CONFIRMED_FALL and self.config.recall_first:
                fresh_limit = self.config.confirmed_retention_seconds
            elif t.phase in (SUSPECTED_FALL, CONFIRMED_FALL):
                fresh_limit = self.config.max_frame_gap * 2
            else:
                fresh_limit = self.config.max_frame_gap
            views.append(TrackView(
                t.track_id, t.xyxy,
                t.state if age <= fresh_limit else UNOBSERVED,
                t.quality and age <= self.config.max_frame_gap,
                t.event_id, tuple(sorted(t.features.items())),
                t.visible and age <= self.config.max_frame_gap,
                max(0.0, age),
                t.phase == CONFIRMED_FALL and not t.identity_uncertain,
            ))
        return tuple(views)

    def _recover_identities(self, observations, indices):
        from ai.appearance import appearance_distance
        candidates = []
        for index in indices:
            obs = observations[index]
                                                                              
                                                                          
                                                                        
                                                                         
                                                                              
            if not obs.keypoints and not obs.appearance:
                continue
            box = obs.xyxy
            obs_sample = self._sample(obs, 0.0)
            obs_upright = obs_sample is not None and self._upright(obs_sample)
            obs_down = obs_sample is not None and (
                obs_sample.angle >= self.config.alternate_min_angle
                or obs_sample.aspect >= self.config.down_min_aspect
            )
            for track in self._dormant.values():
                if track.phase == CONFIRMED_FALL or track.identity_uncertain:
                    continue
                overlap, ratio = _iou(track.xyxy, box)
                if overlap < 0.5 or ratio > 2:
                    continue
                                                                            
                                                                          
                                                                           
                                                                             
                                            
                anchor = self._anchor_distance(track, obs)
                appearance_hit = (
                    obs.appearance and track.appearance
                    and appearance_distance(track.appearance, obs.appearance)
                    <= self.config.appearance_match_distance)
                if anchor is None or anchor > 0.30:
                    if not appearance_hit:
                        continue
                                                                           
                                                                           
                track_down = (track.down_latched
                              or (track.features.get("torso_angle", 0) >= self.config.alternate_min_angle))
                if track_down and obs_upright:
                    continue
                                                                                              
                if track.phase == NORMAL and not track_down and obs_down and not obs_upright:
                    continue
                candidates.append((index, track.track_id))
        return {i: t for i, t in candidates
                if sum(j == i for j, _ in candidates) == 1
                and sum(u == t for _, u in candidates) == 1}

    def _anchor_distance(self, track, observation):
        points = observation.keypoints
        if not points or not track.keypoints:
            return None
        pairs = [(a, b) for i, (a, b) in enumerate(zip(track.keypoints, points))
                 if i <= 12 and min(a[2], b[2]) >= self.config.min_keypoint_confidence]
        if len(pairs) < 3:
            return None
        distances = sorted(math.dist(a[:2], b[:2]) for a, b in pairs)
        scale = max(track.xyxy[3] - track.xyxy[1], observation.xyxy[3] - observation.xyxy[1])
        return distances[len(distances) // 2] / scale

    def _pair_score(self, track, a, observation, c):
        """Association score of one observation against the reference box ``a``.

        ``a`` is normally the last measured box; the Kalman rescue passes the
        predicted box. Returns None when the pair fails the same geometric
        gates a measured box must pass — prediction never loosens a threshold,
        it only closes the distance a fast fall opened.
        """
        b = observation.xyxy
        overlap, area_ratio = _iou(a, b)
        distance = math.hypot((a[0] + a[2] - b[0] - b[2]) / 2,
                              (a[1] + a[3] - b[1] - b[3]) / 2) / max(a[3] - a[1], b[3] - b[1])
        anchor = self._anchor_distance(track, observation)
        partial_match = anchor is not None and anchor <= 0.25 and overlap >= c.association_min_iou
        if observation.confidence < c.min_detection_confidence and overlap < 0.3 and not partial_match:
            return None
        if not partial_match and (area_ratio > c.association_max_area_ratio or (
            overlap < c.association_min_iou and distance > c.association_max_distance
        )):
            return None

                                                                                         
                                                                                                     
        if len(self._tracks) > 1 or len(self._dormant) > 0:
            track_down = (track.phase == CONFIRMED_FALL or track.down_latched)
            obs_sample = self._sample(observation, 0.0)
            obs_upright = obs_sample is not None and self._upright(obs_sample)
            if track_down and obs_upright:
                return None

        proximity = max(0.0, 1 - distance / c.association_max_distance)
        score = c.association_iou_weight * overlap + (1 - c.association_iou_weight) * proximity
        if partial_match:
            score = max(score, 0.5 + 0.5 * (1 - anchor / 0.25))
        return score

    def _associate(self, observations):
        c = self.config
        rows: dict[int, list[tuple[float, int]]] = {}
        columns: dict[int, list[tuple[float, int]]] = {}
        is_multi = len(self._tracks) > 1 or len(observations) > 1
        for track in self._tracks.values():
            if track.identity_uncertain:
                continue
            predicted = track.kalman_predicted if c.association_use_kalman else None
            for index, observation in enumerate(observations):
                                                                              
                                                                                
                                                                             
                score = self._pair_score(track, track.xyxy, observation, c)
                if score is None and predicted is not None:
                    score = self._pair_score(track, predicted, observation, c)
                if score is None:
                    continue
                                                                                   
                                                         
                if is_multi:
                    anchor = self._anchor_distance(track, observation)
                    if anchor is not None:
                        landmark_sim = max(0.0, 1.0 - anchor / 0.60)
                        score = 0.70 * score + 0.30 * landmark_sim
                                                                               
                                                                              
                                                                               
                    if track.appearance and observation.appearance:
                        from ai.appearance import appearance_distance
                        appearance_sim = max(0.0, 1.0 - appearance_distance(
                            track.appearance, observation.appearance))
                        weight = c.association_appearance_weight
                        score = (1 - weight) * score + weight * appearance_sim
                rows.setdefault(track.track_id, []).append((score, index))
                columns.setdefault(index, []).append((score, track.track_id))
        for values in (*rows.values(), *columns.values()):
            values.sort(reverse=True)
        ambiguous_tracks = {key for key, values in rows.items() if len(values) > 1
                            and values[0][0] - values[1][0] <= c.association_ambiguity_margin}
        ambiguous_observations = {key for key, values in columns.items() if len(values) > 1
                                  and values[0][0] - values[1][0] <= c.association_ambiguity_margin}

                                                                                        
        for track_id, values in rows.items():
            if len(values) > 1 and track_id not in ambiguous_tracks:
                idx0, idx1 = values[0][1], values[1][1]
                overlap, _ = _iou(observations[idx0].xyxy, observations[idx1].xyxy)
                if overlap >= 0.15 and values[0][0] - values[1][0] <= 0.25:
                    ambiguous_tracks.add(track_id)

                                                                                       
        blocked_observations = ambiguous_observations | {
            index for track_id in ambiguous_tracks for _, index in rows[track_id]
        }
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

                                                           
        if len(matches) >= 2:
            matched_pairs = [(track_id, index) for index, track_id in matches.items()]
            crossed_tracks = set()
            for i, (t1_id, idx1) in enumerate(matched_pairs):
                t1 = self._tracks[t1_id]
                o1 = observations[idx1]
                for t2_id, idx2 in matched_pairs[i + 1:]:
                    t2 = self._tracks[t2_id]
                    o2 = observations[idx2]
                                                                                    
                    t_gap = min(abs(t1.xyxy[2] - t2.xyxy[0]), abs(t2.xyxy[2] - t1.xyxy[0]))
                    scale = max(t1.xyxy[3] - t1.xyxy[1], t2.xyxy[3] - t2.xyxy[1], 1.0)
                    if t_gap > 1.5 * scale:
                        continue
                    t_dx = (t1.xyxy[0] + t1.xyxy[2]) - (t2.xyxy[0] + t2.xyxy[2])
                    o_dx = (o1.xyxy[0] + o1.xyxy[2]) - (o2.xyxy[0] + o2.xyxy[2])
                    if t_dx * o_dx < 0:
                                                                            
                                                                            
                                                                            
                        crossed_tracks.add(t1_id)
                        crossed_tracks.add(t2_id)
            if crossed_tracks:
                ambiguous_tracks.update(crossed_tracks)
                matches = {idx: tid for idx, tid in matches.items() if tid not in crossed_tracks}

        return matches, set(columns), ambiguous_tracks

    def _emit(self, track, timestamp, reason, events, state=None):
        events.append(FallEvent(track.track_id, track.event_id, state or track.state,
                                timestamp, reason, tuple(sorted(track.features.items()))))

    def _clear_continuity(self, track):
        track.keypoint_filter = None
        track.baseline = None
        track.baseline_seen_at = None
        track.baseline_candidate = None
        track.baseline_samples = 0
        track.motion_samples.clear()
        track.upright_since = None
        track.upright_samples = 0
        track.motion_height = None
        track.descent_base = None
        track.verify_since = None
        track.verify_samples = 0
        track.recovered_since = None
        track.down_since = None
        track.down_samples = 0
                                                                             
                                                                              
                                                                             
                                                                              
                                                                            

    def _dismiss(self, track, timestamp, reason, events):
        track.occlusion.clear()
        track.partial.clear()
        track.phase = NORMAL
        if track.state != UNOBSERVED:
            track.state = NORMAL
        self._emit(track, timestamp, reason, events, NORMAL)
        track.event_id = None
        track.suspected_at = None
        track.motion_height = None
        track.descent_base = None
        track.verify_since = None
        track.verify_samples = 0
        track.label_hits.clear()
        track.motion_evidence.clear()
        track.ground_length = None

    def _timeout(self, track, timestamp, events):
        if self.config.recall_first:
                                                                            
                                                                        
                                                                         
                                                                          
                                                                        
            return
        if (track.phase == SUSPECTED_FALL and track.quality
                and track.suspected_at is not None
                and timestamp - track.suspected_at >= self.config.suspicion_timeout):
            self._dismiss(track, timestamp, "suspicion_timeout", events)

    def _missing(self, track, timestamp, reason, events):
        self._clear_continuity(track)
        if reason == "ambiguous_association":
                                                                            
                                                                             
                                                                          
            track.identity_uncertain = True
            track.occlusion.clear()
            track.partial.clear()
            if track.phase == SUSPECTED_FALL:
                track.phase = NORMAL
                track.event_id = None
                track.suspected_at = None
        if reason in ("not_matched", "observation_gap", "weak_detection"):
            track.partial.interrupt(timestamp, self.config)
        elif reason not in ("pose_unreliable", "lower_body_unreliable"):
            track.partial.clear()
        if reason not in ("not_matched", "pose_unreliable", "lower_body_unreliable", "observation_gap"):
            track.occlusion.clear()
        else:
            track.occlusion.interrupt(timestamp, self.config)
        track.quality = False
        track.visible = reason in ("pose_unreliable", "lower_body_unreliable", "weak_detection")
        track.features["pose_reliable"] = False
        if track.state != UNOBSERVED:
            track.state = UNOBSERVED
            self._emit(track, timestamp, reason, events)

    def _sample(self, observation, timestamp):
        c, points = self.config, observation.keypoints
        box = observation.xyxy
        height = box[3] - box[1]
        if height < c.min_body_height or not points:
            return None
        torso_sides = [(s, h) for s, h in ((5, 11), (6, 12))
                       if min(points[s][2], points[h][2]) >= c.min_keypoint_confidence]
        if not torso_sides:
            return None
        visible_legs = [ankle for knee, ankle in ((13, 15), (14, 16))
                        if points[knee][2] >= c.min_keypoint_confidence
                        and points[ankle][2] >= c.min_keypoint_confidence]
        lower_body = (len(torso_sides) == 2 and bool(visible_legs)
                      and sum(p[2] >= c.min_keypoint_confidence for p in points) >= c.min_visible_keypoints)
        shoulder = tuple(sum(points[s][i] for s, _ in torso_sides) / len(torso_sides) for i in (0, 1))
        hip = tuple(sum(points[h][i] for _, h in torso_sides) / len(torso_sides) for i in (0, 1))
        ankle = tuple(sum(points[j][i] for j in visible_legs) / len(visible_legs)
                      for i in (0, 1)) if visible_legs else hip
        torso = math.hypot(hip[0] - shoulder[0], hip[1] - shoulder[1])
        if torso < c.min_torso_fraction * height:
            return None
        angle = math.degrees(math.atan2(abs(hip[0] - shoulder[0]), abs(hip[1] - shoulder[1])))
        return _Sample(timestamp, height, (hip[1] + shoulder[1]) / 2, angle,
                       (box[2] - box[0]) / height,
                       math.dist(shoulder, ankle), abs(shoulder[0] - ankle[0]),
                       (ankle[1] - hip[1]) / height, lower_body,
                       lower_body and all(points[i][2] >= c.min_keypoint_confidence for i in (13, 14, 15, 16))
                       and max(points[i][1] for i in (13, 14, 15, 16)) < hip[1], hip[1],
                       (hip[0] + shoulder[0]) / 2, box[3])

    def _upright(self, sample):
        c = self.config
        return (sample.lower_body and sample.angle <= c.baseline_max_angle and sample.aspect <= c.baseline_max_aspect
                and sample.leg_extension >= c.baseline_min_leg_extension)

    def _elevated_above_floor(self, track, sample):
        """True when the down body rests clearly above the track's own floor
        line — furniture contact (bed, bench, table) rather than a floor fall.
        The reference is the person's EMA feet level while upright, so no
        camera calibration is needed; without an upright history this is
        silent and behaves exactly as before."""
        if sample is None or track.floor_y is None:
            return False
        reference = max(track.floor_height or 0.0,
                         track.baseline.height if track.baseline is not None else 0.0,
                         sample.height, 1.0)
        if track.floor_y - sample.bottom_y >= self.config.furniture_max_rise * reference:
            return True
                                                                          
                                                                           
                                                                             
                                                                         
        points = track.keypoints
        c = self.config
        body = (5, 6, 11, 12, 13, 14)
        if (len(points) != 17
                or any(points[i][2] < c.min_keypoint_confidence for i in body)):
            return False
        extended_across = any(
            min(points[s][2], points[a][2]) >= c.min_keypoint_confidence
            and abs(points[a][0] - points[s][0]) >= .35 * reference
            and math.degrees(math.atan2(abs(points[a][0] - points[s][0]),
                                        abs(points[a][1] - points[s][1]))) >= c.min_angle_change
            for s, a in ((5, 15), (6, 16)))
        if sample.angle < c.alternate_min_angle and not extended_across:
            return False
        torso_bottom = max(points[i][1] for i in (5, 6, 11, 12))
        knees = max(points[i][1] for i in (13, 14))
        shin_drops = [
            (points[a][1] - points[k][1]) / max(math.dist(points[a][:2], points[k][:2]), 1.)
            for k, a in ((13, 15), (14, 16))
            if points[a][2] >= c.min_keypoint_confidence]
                                                                         
                                                                            
                                                                       
        sloped_shins = len(shin_drops) == 2 and min(shin_drops) >= .25
        knee_fraction = .6 if sloped_shins else 1.
                                                                          
                                                                         
                                                                              
        support_bottom = max(points[i][1] for i in (11, 12)) if sloped_shins else torso_bottom
        return (track.floor_y - support_bottom >= c.furniture_max_rise * reference
                and track.floor_y - knees >= knee_fraction * c.furniture_max_rise * reference)

    def _reference_pose(self, sample):
        c = self.config
        return (sample.lower_body and sample.angle <= c.baseline_max_angle
                and sample.aspect <= c.baseline_seated_max_aspect and not sample.raised_legs)

    def _stable_reference(self, sample, reference):
        c = self.config
        return (self._reference_pose(sample)
                and self._upright(sample) == self._upright(reference)
                and math.hypot(sample.torso_x - reference.torso_x,
                               sample.torso_y - reference.torso_y) / reference.height <= c.baseline_max_position_change
                and abs(sample.hip_y - reference.hip_y) / reference.height <= c.baseline_max_position_change
                and abs(sample.angle - reference.angle) <= c.baseline_max_angle_change
                and abs(sample.height / reference.height - 1) <= c.baseline_max_height_change)

    def _update_baseline(self, track, sample):
        c = self.config
        if self._upright(sample):
            track.baseline_candidate = None
            track.baseline_samples = 0
            if track.upright_since is None:
                track.upright_since = sample.timestamp
            track.upright_samples += 1
                                                                              
                                                                       
            track.floor_y = (sample.bottom_y if track.floor_y is None
                              else 0.75 * track.floor_y + 0.25 * sample.bottom_y)
            track.floor_height = sample.height
            if ((track.baseline is None or not self._upright(track.baseline))
                    and sample.timestamp - track.upright_since + 1e-9 >= c.baseline_seconds
                    and track.upright_samples >= c.baseline_min_samples):
                track.baseline = sample
                track.baseline_seen_at = None
            return
        track.upright_since = None
        track.upright_samples = 0
        if track.baseline is not None:
            if self._stable_reference(sample, track.baseline):
                track.baseline_seen_at = sample.timestamp
                return
            seen_at = track.baseline_seen_at if track.baseline_seen_at is not None else track.baseline.timestamp
            if sample.timestamp - seen_at <= c.motion_window:
                track.baseline_candidate = None
                track.baseline_samples = 0
                return
            track.baseline = None
            track.baseline_seen_at = None
        if (track.phase != NORMAL or track.descent_base is not None
                or not self._reference_pose(sample)):
            track.baseline_candidate = None
            track.baseline_samples = 0
            return
        reference = track.baseline_candidate
        if reference is None or not self._stable_reference(sample, reference):
            track.baseline_candidate = sample
            track.baseline_samples = 1
            return
        track.baseline_samples += 1
        if (sample.timestamp - reference.timestamp + 1e-9 >= c.baseline_seconds
                and track.baseline_samples >= c.baseline_min_samples):
            track.baseline = reference
            track.baseline_seen_at = sample.timestamp
            track.baseline_candidate = None
            track.baseline_samples = 0

    def _ground_metrics(self, track, observation, sample):
        """⑩ advisory ground-plane metrics; never gates or confirms alone.

        Projects the body's pixel height through the per-camera homography so a
        body lying ALONG the camera axis (foreshortened: small pixel aspect,
        torso may read near-upright) still shows a long ground extent compared
        with its own upright baseline."""
        plane = self.ground_plane
        x = (observation.xyxy[0] + observation.xyxy[2]) / 2
        y = observation.xyxy[3]
        try:
            ground_x, ground_y = plane.apply(x, y)
            image_height = self._shape[0] if self._shape else 0
            if image_height <= 0:
                return
            scale = plane.ground_height_scale(x, y, image_height, max(sample.height, 1.0))
            projected = sample.height * scale
        except ValueError:
                                                                             
            return
        track.motion_evidence["ground_projected_length"] = projected
        track.features["ground_x"] = ground_x
        track.features["ground_y"] = ground_y
        track.features["ground_projected_length"] = projected
        if self._upright(sample) and track.quality:
                                                                                 
            track.ground_length = (projected if track.ground_length is None
                                   else 0.8 * track.ground_length + 0.2 * projected)
        if track.ground_length:
            track.features["ground_length_ratio"] = projected / track.ground_length

    def _post(self, sample, height):
        c = self.config
        extended = sample.extension / height >= c.post_min_extension
        tilted = sample.angle >= c.post_min_angle
        alternate = (sample.angle >= c.alternate_min_angle and sample.aspect >= c.alternate_min_aspect
                     and sample.height / height <= c.alternate_max_height_ratio
                     and sample.horizontal_extension / height >= c.alternate_min_horizontal_extension)
        compressed = (sample.aspect >= c.down_min_aspect
                      and sample.height / height <= c.alternate_max_height_ratio)
        inverted = sample.raised_legs and sample.height / height <= c.alternate_max_height_ratio
        return sample.lower_body and (inverted or (tilted and compressed) or extended and (tilted or alternate)), alternate

    def _motion(self, track, sample):
        c = self.config
        descent = track.descent_base
        if descent is not None:
            if sample.timestamp - descent.timestamp > c.suspicion_timeout:
                track.descent_base = None
            elif (sample.torso_y - descent.torso_y) / descent.height >= c.min_drop:
                if self._post(sample, descent.height)[0]:
                    track.features["sequential_descent_landing"] = True
                    track.motion_height = descent.height
                    return True
        track.motion_samples.append(sample)
        track.motion_samples[:] = [p for p in track.motion_samples
                                   if sample.timestamp - p.timestamp <= c.motion_window + 1e-9]
        base = track.baseline
        if base is None:
            return False
        standing = self._upright(base)
        if standing:
            candidates = [p for p in track.motion_samples if self._upright(p)]
        else:
            candidates = [p for p in track.motion_samples if self._stable_reference(p, base)]
        if candidates:
            if standing:
                base = track.baseline = candidates[0]
            else:
                                                                           
                base = replace(candidates[0], height=base.height)
        elif not standing:
            return False
        dt = sample.timestamp - base.timestamp
        if dt <= 0 or dt > c.motion_window + 1e-9:
            return False
        drop = (sample.torso_y - base.torso_y) / base.height
        turn = sample.angle - base.angle
        post, alternate = self._post(sample, base.height)
                                                                            
                                                                             
                                                                             
        speed_samples = [(b.timestamp,
                          (b.torso_y - a.torso_y) / base.height / (b.timestamp - a.timestamp))
                         for a, b in zip(track.motion_samples, track.motion_samples[1:])
                         if a.timestamp >= base.timestamp
                         and 0.05 <= b.timestamp - a.timestamp <= c.max_frame_gap]
        speed = max([drop / dt, *(v for _, v in speed_samples)])
                                                                          
                                                                            
        accelerations = [(v2 - v1) / (t2 - t1)
                         for (t1, v1), (t2, v2) in zip(speed_samples, speed_samples[1:])
                         if t2 > t1]
        acceleration_peak = max((abs(a) for a in accelerations), default=0.0)
        track.motion_evidence["acceleration_peak"] = acceleration_peak
        track.features.update(drop=drop, descent_speed=speed,
                              angle_change=turn, angular_speed=turn / dt,
                              body_extension=sample.extension / base.height,
                              post_fall_geometry=post,
                              acceleration_peak=acceleration_peak,
                              motion_residual=track.motion_evidence.get("motion_residual", 0.0))
        if (track.descent_base is None and sample.lower_body
                and drop >= c.min_drop and speed >= c.min_descent_speed):
            track.descent_base = base
        rapid_turn = turn >= c.min_angle_change and turn / dt >= c.min_angular_speed
                                                                               
                                                                                    
        return drop >= c.min_drop and speed >= c.min_descent_speed and (rapid_turn or (post and alternate))

    def _suspect(self, track, timestamp, reason, events):
        track.event_id = f"fall-{self._next_event}"
        self._next_event += 1
        track.suspected_at = timestamp
                                                                              
                                                                        
        track.recovered_since = None
        track.state = track.phase = SUSPECTED_FALL
        self._emit(track, timestamp, reason, events)

    def _observe(self, track, observation, timestamp, events):
        c = self.config
        if track.identity_uncertain:
            raise RuntimeError("Ambiguous identity must not receive fall observations.")
        previous_state = track.state
        track.xyxy, track.last_seen = observation.xyxy, timestamp
        track.keypoints = observation.keypoints
        track.visible = True
        if track.kalman is None:
            track.kalman = BoxKalman(
                max_velocity=c.association_kalman_max_velocity).initiate(observation.xyxy)
            track.kalman_at = timestamp
        else:
            track.kalman.update(observation.xyxy)
        if observation.appearance:
                                                                          
                                                                       
            track.appearance = observation.appearance
        if c.keypoint_smoothing and observation.keypoints:
            if track.keypoint_filter is None:
                track.keypoint_filter = KeypointSmoother(
                    scale=max(observation.xyxy[2] - observation.xyxy[0],
                              observation.xyxy[3] - observation.xyxy[1]),
                    min_cutoff=c.smoothing_min_cutoff, beta=c.smoothing_beta,
                    derivative_cutoff=c.smoothing_derivative_cutoff)
            observation = replace(observation, keypoints=track.keypoint_filter.filter(
                observation.keypoints, timestamp, min_confidence=c.min_keypoint_confidence))
        else:
            track.keypoint_filter = None
        sample = self._sample(observation, timestamp)
        partial_fall = track.partial.observe(observation, timestamp, c)
        if track.phase == CONFIRMED_FALL:
            track.partial.clear()
        elif (partial_fall and track.motion_height is None
              and track.occlusion.motion_landing is None
              and (c.recall_first or not self._elevated_above_floor(track, sample))):
            track.quality = sample is not None and sample.lower_body
            track.features = dict(track.partial.features)
            track.features.update(pose_reliable=track.quality,
                                  lower_body_reliable=track.quality,
                                  rapid_fall_motion_observed=True)
            if track.phase == NORMAL:
                self._suspect(track, timestamp, "visible_descent_before_partial_landing", events)
            track.state = track.phase = CONFIRMED_FALL
            track.cooldown_until = timestamp + c.cooldown_seconds
            self._emit(track, timestamp, "partial_landing_confirmed", events)
            track.partial.clear()
            track.occlusion.clear()
            self._clear_continuity(track)
            return
        if observation.confidence < c.min_detection_confidence:
            self._missing(track, timestamp, "weak_detection", events)
            return
        track.quality = sample is not None
        track.features = {"pose_reliable": track.quality,
                          "fallen_confidence": observation.fallen_confidence,
                          "fallen_member_count": observation.fallen_member_count}
        label_now = observation.fallen_confidence >= c.fallen_label_threshold
                                                                                
                                                                              
                                                                             
        label_episode = label_now and not track.label_latched
                                                                           
                                                                              
        track.label_hits[:] = [hit for hit in track.label_hits
                               if timestamp - hit[0] <= c.label_window_seconds]
        if observation.posture_observed and observation.fallen_confidence <= c.fallen_label_reset_threshold:
            track.label_latched = False
            track.label_hits.clear()
        elif label_now:
            track.label_hits.append((timestamp, observation.fallen_confidence))
            if not c.recall_first:
                track.label_latched = True
                                                                              
                                                                            
                                                                  
        if track.kalman_predicted is not None:
            predicted = track.kalman_predicted
            predicted_height = max(predicted[3] - predicted[1], 1.0)
            residual = math.hypot(
                (observation.xyxy[0] + observation.xyxy[2]) / 2 - (predicted[0] + predicted[2]) / 2,
                (observation.xyxy[1] + observation.xyxy[3]) / 2 - (predicted[1] + predicted[3]) / 2,
            ) / predicted_height
            track.motion_evidence["motion_residual"] = residual
        else:
            track.motion_evidence.setdefault("motion_residual", 0.0)
        if self.ground_plane is not None and sample is not None:
            self._ground_metrics(track, observation, sample)
        seated_geometry = (sample is not None and sample.lower_body
                           and sample.angle <= c.baseline_max_angle
                           and sample.aspect <= c.baseline_max_aspect
                           and not self._upright(sample))
                                                                              
                                                                           
                                                                             
                                                                            
                                        
                                                                           
                                                                             
                                                                             
                                                                             
        if c.recall_first:
                                                                            
                                                                             
                                                                              
                                                     
            label_geometry = sample is None or not self._upright(sample)
        else:
            label_geometry = (sample is not None and not self._upright(sample)
                               and not seated_geometry
                               and sample.aspect >= c.alternate_min_aspect
                               and not self._elevated_above_floor(track, sample))
                                                                              
                                                                               
                                                                              
                                                                           
                                                                     
        label_supported = (
            observation.fallen_member_count >= c.label_min_members
            or len(track.label_hits) >= c.label_min_frames
            or track.motion_evidence.get("acceleration_peak", 0.0) >= c.min_uncontrolled_acceleration
            or track.motion_evidence.get("motion_residual", 0.0) >= c.min_uncontrolled_residual)
        if track.phase == NORMAL and label_now and label_geometry:
            if not c.recall_first:
                if label_episode:
                    self._suspect(track, timestamp, "fallen_label", events)
            elif not track.label_latched and label_supported:
                track.label_latched = True
                self._suspect(track, timestamp, "fallen_label", events)
        landing = track.occlusion.motion_landing
        post_fall = sample is not None and landing is not None and self._post(sample, landing[1])[0]
        occluded_fall = track.occlusion.observe(
            observation, timestamp, sample, sample is not None and self._upright(sample), c,
            post_fall=post_fall)
        if (occluded_fall and track.phase != CONFIRMED_FALL
                and (c.recall_first or not self._elevated_above_floor(track, sample))):
            if track.phase == NORMAL:
                self._suspect(track, timestamp, "observed_descent_before_occlusion", events)
            track.state = track.phase = CONFIRMED_FALL
            track.cooldown_until = timestamp + c.cooldown_seconds
            reason = track.occlusion.confirmation_reason or "occlusion_fall_confirmed"
            if reason in ("curled_landing_confirmed", "observed_landing_confirmed"):
                track.features["landing_observed_seconds"] = track.occlusion.observed_curled
                if reason == "curled_landing_confirmed":
                    track.features["curled_landing_observed_seconds"] = track.occlusion.observed_curled
                track.features["rapid_fall_motion_observed"] = True
                track.features["lower_body_reliable"] = sample.lower_body
                track.features["torso_angle"] = sample.angle
                track.features["aspect"] = sample.aspect
            else:
                track.features["occlusion_observed_seconds"] = track.occlusion.observed_down
            self._emit(track, timestamp, reason, events)
            track.occlusion.clear()
            self._clear_continuity(track)
            return
        if sample is None:
            self._missing(track, timestamp, "pose_unreliable", events)
            return
                                                                               
        track.state = track.phase
        track.features.update(torso_angle=sample.angle, aspect=sample.aspect,
                              lower_body_reliable=sample.lower_body)
        if not sample.lower_body:
            track.quality = False
            track.features["pose_reliable"] = False
            track.baseline = None
            track.baseline_seen_at = None
            track.baseline_candidate = None
            track.baseline_samples = 0
            track.motion_samples.clear()
            track.motion_height = None
            track.descent_base = None
            track.upright_since = None
            track.upright_samples = 0
        upright = self._upright(sample)
                                                                             
                                                                          
                                                                            
                                                                         
                                                                             
                                                                        
                                                     
        label_lying = (c.recall_first
                       and observation.fallen_confidence >= c.fallen_label_threshold
                       and not upright)
        label_lying_verified = (label_lying
                                and observation.fallen_member_count >= c.label_min_members)
        down = ((sample.angle >= c.post_min_angle and sample.aspect >= c.down_min_aspect)
                or label_lying)
        if down:
            if track.down_since is None:
                track.down_since = timestamp
            track.down_samples += 1
            if (timestamp - track.down_since >= c.down_seconds
                    and track.down_samples >= c.verify_min_samples):
                if track.phase == NORMAL and not track.down_latched:
                    self._suspect(track, timestamp, "persistent_low_pose", events)
                track.down_latched = True
        else:
            track.down_since = None
            track.down_samples = 0
        if upright:
            track.down_latched = False
            if track.recovered_since is None:
                track.recovered_since = timestamp
            if timestamp - track.recovered_since >= c.recovery_seconds:
                track.descent_base = None
        else:
            track.recovered_since = None
        if track.phase == CONFIRMED_FALL:
            if (timestamp >= track.cooldown_until and track.recovered_since is not None
                    and timestamp - track.recovered_since >= c.recovery_seconds
                    and (not c.recall_first or not track.label_hits)):
                                                                             
                                                                              
                                                                             
                self._dismiss(track, timestamp, "recovered_after_fall", events)
                self._clear_continuity(track)
            return
        motion = self._motion(track, sample)
        if motion:
            base = track.descent_base or track.baseline
            if base is not None:
                track.occlusion.arm_landing(base, timestamp)
            if track.phase == NORMAL:
                self._suspect(track, timestamp, "rapid_descent_and_geometry", events)
            if track.motion_height is None:
                track.motion_height = track.baseline.height
        if track.phase == SUSPECTED_FALL:
            if not sample.lower_body and not label_lying:
                track.baseline = None
                track.verify_since = None
                track.verify_samples = 0
                track.motion_height = None
                track.descent_base = None
                track.state = UNOBSERVED
                track.quality = False
                track.features["pose_reliable"] = False
                if previous_state != UNOBSERVED:
                    self._emit(track, timestamp, "lower_body_unreliable", events)
                track.features["verification_unavailable"] = True
                return
            post = track.motion_height is not None and self._post(sample, track.motion_height)[0]
                                                                              
                                                                          
                                                                            
                                                                         
            ground_lying = (
                self.ground_plane is not None and track.motion_height is not None
                and track.ground_length
                and track.features.get("ground_length_ratio", 0.0) >= c.ground_lying_ratio)
                                                                         
                                                                           
                                                                            
                                                                         
                                                         
            post = post or ground_lying or label_lying_verified
            if post:
                if track.verify_since is None:
                    track.verify_since = timestamp
                track.verify_samples += 1
                if (timestamp - track.verify_since >= c.verify_seconds
                        and track.verify_samples >= c.verify_min_samples
                        and (c.recall_first or not self._elevated_above_floor(track, sample))):
                    track.state = track.phase = CONFIRMED_FALL
                    track.cooldown_until = timestamp + c.cooldown_seconds
                    track.features["verified_seconds"] = timestamp - track.verify_since
                    self._emit(track, timestamp, "algorithmic_fall_confirmed", events)
                    self._clear_continuity(track)
                    return
            else:
                track.verify_since = None
                track.verify_samples = 0
                                                                            
                                                                                  
                if upright:
                    track.motion_height = None
            if (upright and track.recovered_since is not None
                    and timestamp - track.recovered_since >= c.recovery_seconds
                    and (not c.recall_first or not track.label_hits)):
                                                                             
                                                                             
                                                                            
                                                                          
                self._dismiss(track, timestamp, "upright_recovery", events)
        if not down:
            self._timeout(track, timestamp, events)
        self._update_baseline(track, sample)
