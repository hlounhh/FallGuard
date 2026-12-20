"""Only person boxes and COCO17 bones: no burned-in text or status labels."""
from dataclasses import dataclass
import asyncio
import math

import cv2
from ai.instant_fall import KEYPOINT_CONFIDENCE
from ai.fall_engine import CONFIRMED_FALL
from ai.runtime_settings import DEFAULT_AI_SETTINGS

SKELETON = ((0, 1), (0, 2), (1, 3), (2, 4), (5, 6), (5, 7), (7, 9),
            (6, 8), (8, 10), (5, 11), (6, 12), (11, 12),
            (11, 13), (13, 15), (12, 14), (14, 16))
FALL_COLOR = (0, 0, 255)
NORMAL_COLOR = (80, 200, 100)


@dataclass(frozen=True)
class OverlayPose:
    track_id: int
    xyxy: tuple
    keypoints: tuple
    state: str
    visible: bool
    event_id: str | None
    confidence: float
    observed_at: float


class PoseOverlayTracker:
    """Short, bounded display smoothing; never feeds the fall decision engine."""
    HOLD_SECONDS = .35
    JOINT_HOLD_SECONDS = .20
    SMOOTH_SECONDS = .08

    def __init__(self):
        self._poses = {}
        self._joint_times = {}
        self._timestamp = None
        self._context = None

    def update(self, tracks, timestamp, context):
        if context != self._context:
            self._poses.clear()
            self._joint_times.clear()
            self._timestamp = None
            self._context = context
        if self._timestamp is not None and timestamp <= self._timestamp:
            return tuple(self._poses.values())
        self._timestamp = timestamp
        self._poses = {key: pose for key, pose in self._poses.items()
                       if timestamp-pose.observed_at <= self.HOLD_SECONDS}
        self._joint_times = {key: value for key, value in self._joint_times.items() if key in self._poses}
        for track in tracks:
            if not track.visible:
                continue
            old = self._poses.get(track.track_id)
            alpha = 1.
            if old:
                alpha = 1.-math.exp(-(timestamp-old.observed_at)/self.SMOOTH_SECONDS)
                diagonal = max(1., math.hypot(track.xyxy[2]-track.xyxy[0], track.xyxy[3]-track.xyxy[1]))
                movement = math.hypot((track.xyxy[0]+track.xyxy[2]-old.xyxy[0]-old.xyxy[2])/2,
                                      (track.xyxy[1]+track.xyxy[3]-old.xyxy[1]-old.xyxy[3])/2)
                width_ratio = (track.xyxy[2]-track.xyxy[0])/max(1.,old.xyxy[2]-old.xyxy[0])
                height_ratio = (track.xyxy[3]-track.xyxy[1])/max(1.,old.xyxy[3]-old.xyxy[1])
                if movement > diagonal*.35 and .7 < width_ratio < 1.4 and .7 < height_ratio < 1.4:
                    alpha = max(.9, alpha)
            box = tuple(a+alpha*(b-a) for a,b in zip(old.xyxy,track.xyxy)) if old else track.xyxy
            joint_times = self._joint_times.get(track.track_id, [-math.inf]*len(track.keypoints))
            if len(joint_times) != len(track.keypoints):
                joint_times = [-math.inf]*len(track.keypoints)
            points = []
            for index, point in enumerate(track.keypoints):
                previous = old.keypoints[index] if old and index < len(old.keypoints) else None
                if point[2] >= KEYPOINT_CONFIDENCE:
                    joint_times[index] = timestamp
                    if previous and previous[2] >= KEYPOINT_CONFIDENCE:
                        point = (previous[0]+alpha*(point[0]-previous[0]),
                                 previous[1]+alpha*(point[1]-previous[1]),point[2])
                elif previous and timestamp-joint_times[index] <= self.JOINT_HOLD_SECONDS:
                    point = previous
                points.append(point)
            self._joint_times[track.track_id] = joint_times
            self._poses[track.track_id] = OverlayPose(track.track_id,box,tuple(points),track.state,
                True,track.event_id,track.confidence,timestamp)
        return tuple(self._poses.values())


def preview_tracks(history, timestamp, revision, generation, shape):
    """Pick a completed result for this frame, never a newer pose from the future."""
    for analysis in reversed(history):
        if (analysis[3] == revision and analysis[4] == generation and analysis[5] == shape
                and 0 <= timestamp-analysis[0] <= PoseOverlayTracker.HOLD_SECONDS):
            return tuple(track for track in analysis[1]
                         if 0 <= timestamp-track.observed_at <= PoseOverlayTracker.HOLD_SECONDS)
    return ()


async def preview_tracks_when_ready(history, ready, timestamp, revision, generation, shape,
                                    timeout=.04):
    """Bridge a decode burst with a short wait for fresh completed inference."""
    ready.clear()
    snapshot = tuple(history)
    tracks = preview_tracks(snapshot, timestamp, revision, generation, shape)
    if tracks:
        return tracks
    previous = next((row for row in reversed(snapshot)
                     if row[3] == revision and row[4] == generation and row[5] == shape
                     and row[0] <= timestamp), None)
    if previous is None or not previous[1]:
        return ()
    try:
        await asyncio.wait_for(ready.wait(), timeout=timeout)
    except TimeoutError:
        pass
    return preview_tracks(tuple(history), timestamp, revision, generation, shape)


def draw_pose_overlay(frame, tracks, settings=None):
    settings = DEFAULT_AI_SETTINGS if settings is None else settings
    canvas = frame.copy()
    height, width = canvas.shape[:2]
    for track in tracks:
        if not track.visible:
            continue
        color = FALL_COLOR if track.state == CONFIRMED_FALL else NORMAL_COLOR
        x1, y1, x2, y2 = map(round, track.xyxy)
        if settings['overlay_bbox']:
            cv2.rectangle(canvas, (x1, y1), (x2, y2), color, 3)
        if settings['overlay_confidence']:
            cv2.putText(canvas,f'{track.confidence:.0%}',(max(0,x1),max(14,y1-6)),
                        cv2.FONT_HERSHEY_SIMPLEX,0.5,color,1,cv2.LINE_AA)
        if not settings['overlay_skeleton']:
            continue
        points = track.keypoints
        visible = {i: (round(x), round(y)) for i, (x, y, confidence) in enumerate(points)
                   if confidence >= KEYPOINT_CONFIDENCE and 0 <= x < width and 0 <= y < height}
        for first, second in SKELETON:
            if first in visible and second in visible:
                cv2.line(canvas, visible[first], visible[second], color, 3, cv2.LINE_AA)
        for point in visible.values():
            cv2.circle(canvas, point, 4, color, -1, cv2.LINE_AA)
    return canvas
