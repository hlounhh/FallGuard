"""Direct pose rules for the continuous GPU path, with an optional user delay.

Fall decisions are made from each fresh observation, independently of tracking.
Tracking only deduplicates alerts and holds their visual state until an observed
upright recovery. Missing/low-confidence pose data never manufactures a fall.
"""
from collections import deque
from dataclasses import dataclass, field
import math

from ai.fall_engine import CONFIRMED_FALL, NORMAL, UNOBSERVED, FallEvent
from ai.runtime_settings import DEFAULT_AI_SETTINGS
from ai.fall_confirmation import FallConfirmation
from ai.floor_context import FloorContext, feet_first_lying
from ai.partial_support import PartialFall, lower_body_support

KEYPOINT_CONFIDENCE = 0.35
RECOVERY_SECONDS = 0.4
REENTRY_ABSENCE_SECONDS = 1.0
REENTRY_RECOVERY_SECONDS = 0.12


def center(points, indices):
    valid = [points[i] for i in indices if i < len(points)
             and points[i][2] >= KEYPOINT_CONFIDENCE
             and all(math.isfinite(v) for v in points[i])]
    if not valid:
        return None
    return (sum(p[0] for p in valid)/len(valid), sum(p[1] for p in valid)/len(valid))


def straight_supporting_leg(points, height):
    """Averaging crossed/folded knees can manufacture a straight leg."""
    for hip_id, knee_id, ankle_id in ((11, 13, 15), (12, 14, 16)):
        hip, knee, ankle = (center(points, (i,)) for i in (hip_id, knee_id, ankle_id))
        if not hip or not knee or not ankle:
            continue
        upper = (knee[0]-hip[0], knee[1]-hip[1])
        lower = (ankle[0]-knee[0], ankle[1]-knee[1])
        product = math.hypot(*upper)*math.hypot(*lower)
        dy = ankle[1]-hip[1]
        if (product > max(4., height*height*.002)
                and sum(a*b for a, b in zip(upper, lower))/product >= .85
                and dy >= height*.45 and abs(ankle[0]-hip[0]) <= dy*.65):
            return True
    return False


def stacked_legs(points, height):
    """Two legs can project onto one another in a side view."""
    paired_joints = 0
    for left, right in ((11, 12), (13, 14), (15, 16)):
        first, second = center(points, (left,)), center(points, (right,))
        if first and second and math.dist(first, second) <= height * .20:
            paired_joints += 1
    return paired_joints >= 2


def diagonal_side_landing(points, shoulders, hips, height):
    """Use the leg from the same hip when the whole body projects diagonally."""
    dx = hips[0] - shoulders[0]
    if abs(dx) < height * .14 or abs(dx) < abs(hips[1] - shoulders[1]) * .75:
        return False
    direction = 1 if dx > 0 else -1
    for side in (0, 1):
        hip, knee, ankle = (center(points, (i + side,)) for i in (11, 13, 15))
        if not hip or not knee or not ankle:
            continue
        if (direction * (knee[0] - hip[0]) >= height * .12
                and direction * (ankle[0] - knee[0]) >= height * .08
                and direction * (ankle[0] - shoulders[0]) >= height * .54):
            return True
    return False


def partial_stacked_landing(observation, observed, match):
    """Continue an observed landing when only one leg has a reliable chain."""
    x1, y1, x2, y2 = observation.xyxy
    width, height = x2 - x1, y2 - y1
    points = observation.keypoints
    if (observed < .2 or match < .55 or width < height * 2.2 or len(points) != 17
            or center(points, (5, 6)) is not None):
        return False
    for near, far in (((11, 13, 15), (12, 14, 16)), ((12, 14, 16), (11, 13, 15))):
        chain = [points[index] for index in near]
        if any(confidence < .45 or not (x1 <= x <= x2 and y1 <= y <= y2)
               for x, y, confidence in chain):
            continue
        hip, knee, ankle = chain
        dx = ankle[0] - hip[0]
        if (abs(dx) < .32 * width or abs(ankle[1] - hip[1]) > .60 * height
                or not .15 < (knee[0] - hip[0]) / dx < .85):
            continue
        other_ankle = center(points, (far[2],))
        other_knee = center(points, (far[1],))
        if (other_ankle is None and other_knee
                and math.dist(other_knee, knee[:2]) <= height * .25):
            return True
    return False


def pose_rule(observation, *, curled_legs=True):
    """Return (fall reason, clearly upright). These are boolean geometric rules."""
    points = observation.keypoints
    if len(points) != 17:
        return None, False
    x1, y1, x2, y2 = observation.xyxy
    width, height = x2-x1, y2-y1
    shoulders = center(points, (5, 6))
    hips = center(points, (11, 12))
    ankles = center(points, (15, 16))
    if not shoulders or not hips:
        return None, False
    dx, dy = hips[0]-shoulders[0], hips[1]-shoulders[1]
    if feet_first_lying(observation):
        return "feet_first_lying", False
                                                                                
    if math.hypot(dx, dy) < max(6., height*0.08):
        return None, False
                                                                             
    standing_legs = bool(ankles and ankles[1]-hips[1] >= height*0.45
                         and abs(ankles[0]-hips[0]) <= (ankles[1]-hips[1])*0.65)
    projected_overlap = width >= height * 1.15 and stacked_legs(points, height)
    if (curled_legs or projected_overlap) and any(center(points, (i,)) for i in (13, 14)):
        standing_legs = straight_supporting_leg(points, height)
    upright = bool(dy >= height*0.15 and dy > abs(dx)*1.4
                   and (standing_legs or height > width*1.4))
    if upright or standing_legs:
        return None, upright
    horizontal_torso = abs(dx) >= abs(dy)
    horizontal_body = bool(ankles and abs(ankles[0]-shoulders[0]) >= abs(ankles[1]-shoulders[1]))
    if width >= height*1.15 and horizontal_torso:
        return "horizontal_torso", False
    if width >= height*1.5 and horizontal_body and (dy < height*.18 or abs(dx) >= dy*.55):
        return "horizontal_body", False
                                                                                  
    if width >= height*1.15 and shoulders[1] >= hips[1]-height*0.12:
        return "collapsed_pose", False
    if (width >= height * .95 and not straight_supporting_leg(points, height)
            and diagonal_side_landing(points, shoulders, hips, height)):
        return "diagonal_side_landing", False
    return None, False


def overlap(a, b):
    intersection = max(0., min(a[2], b[2])-max(a[0], b[0])) * max(0., min(a[3], b[3])-max(a[1], b[1]))
    union = (a[2]-a[0])*(a[3]-a[1]) + (b[2]-b[0])*(b[3]-b[1])-intersection
    return intersection/union if union > 0 else 0.


def foreshortened_landing(observation, shoulders, hips, reference, frame_height):
    """Use a previously observed floor when perspective hides the torso angle."""
    x1, y1, x2, y2 = observation.xyxy
    height = y2 - y1
    return (y2 >= frame_height * .985
            and x2 - x1 >= height * 1.25
            and height <= reference.height * .5
            and reference.foot[1] - shoulders[1] <= reference.height * .24
            and reference.foot[1] - hips[1] <= reference.height * .16)


def head_first_landing(observation, shoulders, hips):
    """Recognize a body aligned into the camera, with feet above the hips."""
    height = observation.xyxy[3] - observation.xyxy[1]
    ankles = center(observation.keypoints, (15, 16))
    if not ankles:
        return False
    torso_drop = shoulders[1] - hips[1]
    feet_rise = hips[1] - ankles[1]
    return ((torso_drop >= height * .18 and feet_rise >= height * .18)
            or (torso_drop >= height * .14 and feet_rise >= height * .32))


def inverted_folded_side(observation, shoulders, hips):
    height = observation.xyxy[3] - observation.xyxy[1]
    points = observation.keypoints
    if shoulders[1] - hips[1] < height * .15:
        return False
    for side in (0, 1):
        hip, knee, ankle = (center(points, (i + side,)) for i in (11, 13, 15))
        if not hip or not knee or not ankle or hip[1] - ankle[1] < height * .10:
            continue
        if knee[1] >= hip[1] - height * .04 or stacked_legs(points, height):
            return True
    return False


def standing_recovery(observation, upright, *, reference=None, fall_hip_y=None):
    """Recognize a standing person after a fall."""
    points = observation.keypoints
    shoulders = center(points, (5, 6))
    hips = center(points, (11, 12))
    if not upright or not shoulders or not hips:
        return False
    x1, y1, x2, y2 = observation.xyxy
    width, height = x2 - x1, y2 - y1
    ankles = center(points, (15, 16))
    if ankles:
        leg_height = ankles[1] - hips[1]
        if leg_height < height * 0.30 or abs(ankles[0] - hips[0]) > leg_height * 0.85:
            return False
        knees = center(points, (13, 14))
        if not knees:
            return True
        return (straight_supporting_leg(points, height)
                or (height > width * 1.4 and knees[1] - hips[1] >= height * 0.12))
                                                                                 
    if height > width * 1.4:
        knees = center(points, (13, 14))
        if knees:
            knee_drop = knees[1] - hips[1]
            if knee_drop >= height * 0.18 and abs(knees[0] - hips[0]) <= knee_drop * 0.85:
                return True
    if reference is not None and (reference.foot[1] - hips[1]) >= reference.height * 0.32:
        return True
    torso_height = hips[1] - shoulders[1]
    if (fall_hip_y is not None and height > width * 1.25
            and fall_hip_y - hips[1] >= max(24., torso_height * 0.65)):
        return True
    return False


def seated_recovery(observation):
    """Recognize a seated torso with a reliable leg below the hips."""
    points = observation.keypoints
    shoulders = center(points, (5, 6))
    hips = center(points, (11, 12))
    height = observation.xyxy[3] - observation.xyxy[1]
    if not shoulders or not hips or height <= 0:
        return False
    torso_drop = hips[1] - shoulders[1]
    if torso_drop < height * .22 or torso_drop < abs(hips[0] - shoulders[0]) * 1.35:
        return False
    ankles = center(points, (15, 16))
    if ankles is not None:
        return ankles[1] >= hips[1] - height * .08
    knees = center(points, (13, 14))
    return knees is not None and knees[1] >= hips[1] - height * .04


def _track_retention(track):
    if not track.falling:
        return 1.
    if track.last_standing:
        return 1.
    if track.fall_xyxy is not None and overlap(track.xyxy, track.fall_xyxy) < 0.1:
        return 1.
    return 30.


class OcclusionConfirmation(FallConfirmation):
    GAP_LIMIT = .55


@dataclass
class _Track:
    track_id: int
    xyxy: tuple
    keypoints: tuple
    last_seen: float
    falling: bool = False
    event_id: str | None = None
    visible: bool = True
    confidence: float = 0.
    confirmation: FallConfirmation = field(default_factory=OcclusionConfirmation)
    recovery: FallConfirmation = field(default_factory=FallConfirmation)
    recovery_target: float = RECOVERY_SECONDS
    fall_xyxy: tuple | None = None
    fall_hip_y: float | None = None
    last_standing: bool = False
    partial_fall: PartialFall = field(default_factory=PartialFall)
    floor_verified: bool = False
    upright_samples: deque = field(default_factory=lambda: deque(maxlen=32))
    cropped_landing_box: tuple | None = None


@dataclass(frozen=True)
class InstantTrackView:
    track_id: int
    xyxy: tuple
    keypoints: tuple
    state: str
    visible: bool
    event_id: str | None
    confidence: float = 0.


class InstantFallEngine:
    def __init__(self,verify_seconds=DEFAULT_AI_SETTINGS['verify_seconds'], *, alert_on_lying=False):
        self._tracks = {}
        self._next_id = 1
        self._event_number = 0
        self._timestamp = None
        self._shape = None
        self._floor = FloorContext()
        self.verify_seconds = 0.
        self.set_verify_seconds(verify_seconds)
        self.alert_on_lying = False
        self.set_alert_on_lying(alert_on_lying)

    def set_alert_on_lying(self, value):
        if type(value) is not bool:
            raise ValueError('Lying alert must be boolean')
        if value != self.alert_on_lying:
            for track in self._tracks.values():
                track.confirmation.reset()
        self.alert_on_lying = value

    def set_verify_seconds(self,value):
        if type(value) not in (int,float) or not math.isfinite(value) or not 0 <= value <= 2.5:
            raise ValueError('Invalid verification time')
        if value != self.verify_seconds:
            for track in self._tracks.values():
                track.confirmation.reset()
        self.verify_seconds = float(value)

    def update(self, observations, timestamp, frame_shape):
        if not math.isfinite(timestamp) or timestamp < 0:
            raise ValueError("Invalid observation timestamp")
        shape = tuple(frame_shape)
        if self._timestamp is not None and timestamp <= self._timestamp:
            return ()
        if self._shape and shape != self._shape:
            self._tracks.clear()
            self._floor = FloorContext()
        self._timestamp, self._shape = timestamp, shape
        events = []
        kept_tracks = {}
        for key, value in self._tracks.items():
            if timestamp - value.last_seen <= _track_retention(value):
                kept_tracks[key] = value
            elif value.falling:
                events.append(FallEvent(value.track_id, value.event_id, NORMAL, timestamp, "upright_recovery"))
        self._tracks = kept_tracks
        self._floor.prune(self._tracks)
        unmatched = set(self._tracks)
        for track in self._tracks.values():
            track.visible = False
        for observation in observations:
            if observation.confidence < 0.4:
                continue
                                                                          
            matches = [(overlap(observation.xyxy, self._tracks[key].xyxy), key) for key in unmatched]
            match = max(matches, default=(0., None))
            if match[0] >= 0.1:
                track = self._tracks[match[1]]
                unmatched.remove(track.track_id)
            else:
                track = _Track(self._next_id, observation.xyxy, observation.keypoints, timestamp)
                self._tracks[track.track_id] = track
                self._next_id += 1
            gap = timestamp - track.last_seen
            if track.confirmation.since is not None and (
                    gap > .55 or (gap > .30 and track.confirmation.positive)
                    or (not track.confirmation.positive and match[0] < .40)):
                track.confirmation.reset()
            if gap > 0.3:
                track.recovery.reset()
                track.recovery_target = RECOVERY_SECONDS
            track.xyxy, track.keypoints = observation.xyxy, observation.keypoints
            track.confidence = observation.confidence
            track.last_seen, track.visible = timestamp, True
            self._floor.observe(observation, timestamp, track.track_id)
            reference = self._floor.reference(observation, timestamp)
            track.floor_verified = bool(reference)
            partial_landing = track.partial_fall.observe(observation, timestamp, gap)
            reason, upright = pose_rule(observation, curled_legs=track.floor_verified or self.alert_on_lying)
            immediate_lying = self.alert_on_lying and reason is not None
            hips = center(observation.keypoints, (11, 12))
            shoulders = center(observation.keypoints, (5, 6))
            height = observation.xyxy[3] - observation.xyxy[1]
            while track.upright_samples and timestamp - track.upright_samples[0][0] > .65:
                track.upright_samples.popleft()
            if upright and hips and shoulders:
                track.upright_samples.append((timestamp, hips[1], shoulders[1], height))
                track.cropped_landing_box = None
            floor_veto = bool(reference and hips and not track.falling and not immediate_lying
                              and (reference.foot[1]-hips[1])/reference.height > .20)
            if floor_veto and reason in ("feet_first_lying", "horizontal_torso"):
                                                                                             
                ankles = [center(observation.keypoints, (i,)) for i in (15, 16)]
                if all(ankles):
                    near = max(ankles, key=lambda pt: pt[1])
                    depth = near[1] - hips[1]
                    if (depth > .16*reference.height
                            and abs(reference.foot[1]-near[1]) <= .18*reference.height
                            and abs(near[0]-reference.foot[0]) <= .55*reference.height
                            and (reason == "feet_first_lying" or (
                                observation.xyxy[2]-observation.xyxy[0] >= 2.2*height
                                and abs(ankles[0][1]-ankles[1][1]) >= .35*height
                                and abs(shoulders[1]-hips[1]) <= .16*height))):
                        floor_veto = False
            if floor_veto:
                reason = None
            elif hips and shoulders and not upright and not reason:
                                                                             
                                                                             
                                                                               
                if (reference and shoulders[1] >= hips[1]-height*.12
                        and height < reference.height*.85
                        and math.hypot(hips[0]-shoulders[0], hips[1]-shoulders[1]) >= max(6., height*.08)):
                    reason = 'collapsed_near_observed_floor'
                elif reference and foreshortened_landing(observation, shoulders, hips, reference, shape[0]):
                    reason = 'foreshortened_near_observed_floor'
                elif head_first_landing(observation, shoulders, hips):
                    reason = 'head_first_landing'
                elif inverted_folded_side(observation, shoulders, hips):
                    reason = 'inverted_folded_side'
            x1, _, x2, bottom = observation.xyxy
            cropped_horizontal = (bottom >= shape[0] * .985 and x2 - x1 >= height * 1.15
                                  and not upright and not floor_veto)
            if cropped_horizontal and reason and hips and shoulders and any(
                    min(hips[1] - old_hip, shoulders[1] - old_shoulder) >= old_height * .27
                    for _, old_hip, old_shoulder, old_height in track.upright_samples):
                track.cropped_landing_box = observation.xyxy
            if track.cropped_landing_box:
                if not cropped_horizontal or overlap(track.cropped_landing_box, observation.xyxy) < .35:
                    track.cropped_landing_box = None
                elif (not reason and hips and shoulders and x2 - x1 >= height * 1.35
                      and not straight_supporting_leg(observation.keypoints, height)):
                    reason = 'cropped_landing_after_drop'
            if partial_landing and not upright and not floor_veto and not reason:
                reason = "partial_slow_landing"
            if (not reason and not upright and not floor_veto and not track.falling
                    and lower_body_support(observation, track.confirmation.observed, match[0])):
                reason = "partial_horizontal_continuation"
            if (not reason and not upright and not floor_veto and not track.falling
                    and partial_stacked_landing(observation, track.confirmation.observed, match[0])):
                reason = "partial_stacked_landing"
            if reason and not track.falling:
                confirmed = track.confirmation.update(timestamp, True, self.verify_seconds)
                if immediate_lying or confirmed:
                    self._event_number += 1
                    track.falling = True
                    track.confirmation.reset()
                    track.recovery.reset()
                    track.recovery_target = RECOVERY_SECONDS
                    track.fall_xyxy = track.xyxy
                    track.fall_hip_y = hips[1] if hips else None
                    track.last_standing = False
                    track.event_id = f"instant-{self._event_number:06d}"
                    events.append(FallEvent(track.track_id, track.event_id, CONFIRMED_FALL, timestamp,
                                            'lying_posture' if immediate_lying else reason))
            if track.falling:
                if reason:
                    track.recovery.reset()
                    track.recovery_target = RECOVERY_SECONDS
                    track.fall_xyxy = track.xyxy
                    if hips:
                        track.fall_hip_y = hips[1]
                    track.last_standing = False
                else:
                    is_standing = standing_recovery(
                        observation, upright, reference=reference, fall_hip_y=track.fall_hip_y
                    )
                                                                                        
                    is_seated = not is_standing and seated_recovery(observation)
                    track.last_standing = is_standing
                    if gap > REENTRY_ABSENCE_SECONDS and is_standing:
                        track.recovery_target = min(track.recovery_target, REENTRY_RECOVERY_SECONDS)
                    if track.recovery.update(timestamp, is_standing or is_seated, track.recovery_target):
                        track.falling = False
                        track.recovery.reset()
                        track.recovery_target = RECOVERY_SECONDS
                        track.fall_xyxy = None
                        track.fall_hip_y = None
                        track.last_standing = False
                        events.append(FallEvent(track.track_id, track.event_id, NORMAL, timestamp, "upright_recovery"))
                    elif track.recovery.since is None:
                        track.recovery_target = RECOVERY_SECONDS
            if not reason:
                track.confirmation.update(timestamp, False, self.verify_seconds, clear=upright or floor_veto or not track.floor_verified)
        for track_id in unmatched:
            track = self._tracks[track_id]
            track.confirmation.update(timestamp, False, self.verify_seconds, clear=track.confirmation.observed < .2 and not track.floor_verified)
            if track.falling:
                track.recovery.update(timestamp, False, track.recovery_target)
        return tuple(events)

    def snapshot(self, timestamp):
        return tuple(InstantTrackView(
            track.track_id, track.xyxy, track.keypoints,
            (CONFIRMED_FALL if track.falling else NORMAL)
            if track.visible and timestamp-track.last_seen <= 0.3 else UNOBSERVED,
            track.visible and timestamp-track.last_seen <= 0.3, track.event_id, track.confidence)
            for track in self._tracks.values())
