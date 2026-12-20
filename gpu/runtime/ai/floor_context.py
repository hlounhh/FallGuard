"""Local floor references learned only from observed, straight standing legs.

These references distinguish an elevated recline from a floor landing. They
are geometric context, not observations of a missing person or fall evidence.
"""
from collections import deque
from dataclasses import dataclass
import math
import statistics


def point(points, index):
    if index >= len(points):
        return None
    x, y, confidence = points[index]
    return (x, y) if confidence >= .35 and all(math.isfinite(v) for v in (x, y, confidence)) else None


def midpoint(points, first, second):
    values = [p for i in (first, second) if (p := point(points, i)) is not None]
    return tuple(sum(p[i] for p in values)/len(values) for i in (0, 1)) if values else None


def feet_first_lying(observation):
    """Look for a foreshortened torso and two extended legs diverging toward the lens."""
    points = observation.keypoints
    x1, y1, x2, y2 = observation.xyxy
    h = y2 - y1
    if h <= 0 or x2 - x1 < .78*h or len(points) != 17:
        return False
    for i in (5, 6, 11, 12, 13, 14, 15, 16):
        if not point(points, i) or points[i][2] < .55:
            return False
        x, y = points[i][:2]
        if not (x1 <= x <= x2 and y1 <= y <= y2):
            return False
    shoulders, hips = midpoint(points, 5, 6), midpoint(points, 11, 12)
    if not .035*h <= hips[1]-shoulders[1] <= .17*h:
        return False
    if abs(hips[0]-shoulders[0]) > .16*h or abs(points[15][0]-points[16][0]) < .34*h:
        return False
    lengths = []
    for i in (11, 12):
        hip, knee, ankle = (points[j][:2] for j in (i, i+2, i+4))
        if (ankle[1]-hip[1] < .23*h or knee[1]-hip[1] < .075*h
                or ankle[1]-knee[1] < .1*h or y2-ankle[1] > .24*h):
            return False
        if math.dist(hip, ankle) < .97*(math.dist(hip, knee)+math.dist(knee, ankle)):
            return False
        lengths.append(math.dist(hip, ankle))
                                                                          
    return (midpoint(points, 15, 16)[1] - hips[1] >= .30*h
            and math.dist(shoulders, hips) < .39 * sum(lengths)/2)


def straight_standing(observation):
    points = observation.keypoints
    shoulders, hips, ankles = (midpoint(points, *pair) for pair in ((5, 6), (11, 12), (15, 16)))
    height = observation.xyxy[3]-observation.xyxy[1]
    if not shoulders or not hips or not ankles or height <= 0:
        return False
    if (hips[1]-shoulders[1] < height*.18 or hips[1]-shoulders[1] <= abs(hips[0]-shoulders[0])*1.4
            or ankles[1]-hips[1] < height*.35):
        return False
                                                                            
                                                                   
    valid_legs = 0
    for indices in ((11, 13, 15), (12, 14, 16)):
        hip, knee, ankle = (point(points, i) for i in indices)
        if not hip or not knee or not ankle:
            continue
        upper = (hip[0]-knee[0], hip[1]-knee[1])
        lower = (ankle[0]-knee[0], ankle[1]-knee[1])
        product = math.hypot(*upper)*math.hypot(*lower)
        if product <= 4 or sum(a*b for a, b in zip(upper, lower))/product > -.8:
            return False
        valid_legs += 1
    return valid_legs > 0


@dataclass(frozen=True)
class FloorReference:
    box: tuple
    foot: tuple
    height: float
    timestamp: float


class FloorContext:
    def __init__(self):
        self._samples = {}
        self._references = deque(maxlen=128)

    def observe(self, observation, timestamp, track_id):
        if not straight_standing(observation):
            self._samples.pop(track_id, None)
            return
        samples = self._samples.setdefault(track_id, deque(maxlen=24))
        if samples and timestamp-samples[-1][0] > .3:
            samples.clear()
        samples.append((timestamp, observation))
        while samples and timestamp-samples[0][0] > .6:
            samples.popleft()
        if len(samples) < 3 or timestamp-samples[0][0] < .2:
            return
        if self._references and timestamp-self._references[-1].timestamp < .2:
            return
                                                                             
                                                                               
                                                                   
        feet = [(midpoint(o.keypoints, 15, 16)[0],
                 max(midpoint(o.keypoints, 15, 16)[1],
                     o.xyxy[3]-(o.xyxy[3]-o.xyxy[1])*.015)) for _, o in samples]
        self._references.append(FloorReference(tuple(observation.xyxy),
            tuple(statistics.median(p[i] for p in feet) for i in (0, 1)),
            statistics.median(o.xyxy[3]-o.xyxy[1] for _, o in samples), timestamp))

    def reference(self, observation, timestamp):
        hips = midpoint(observation.keypoints, 11, 12)
        if not hips:
            return None
        self._references = deque((r for r in self._references if timestamp-r.timestamp <= 120), maxlen=128)
        x1, y1, x2, y2 = observation.xyxy
        diagonal = math.hypot(x2-x1, y2-y1)
        candidates = []
        for ref in self._references:
                                                                             
                                                                             
            if not .4*ref.height <= diagonal <= 1.8*ref.height:
                continue
            if abs(hips[0]-ref.foot[0]) > ref.height*.65:
                continue
            a, b, c, d = ref.box
            intersection = max(0., min(x2, c)-max(x1, a))*max(0., min(y2, d)-max(y1, b))
            if intersection < min((x2-x1)*(y2-y1), (c-a)*(d-b))*.2:
                continue
            candidates.append(ref)
                                                                             
                                                                         
                                                                               
        return min(candidates, key=lambda r:(abs(hips[0]-r.foot[0])/r.height,
                                             -r.timestamp), default=None)

    def prune(self, track_ids):
        self._samples = {key: value for key, value in self._samples.items() if key in track_ids}
