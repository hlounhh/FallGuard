"""Current-frame regional verification for a recently verified person."""
from collections import deque
import math

from ai.person_verifier import iou, supported_pose, verify_people


class RegionalPersonVerifier:
    MAX_AGE = .6
    MAX_REGIONS = 2
    CONTEXT = 1.25

    def __init__(self):
        self._history = deque(maxlen=384)
        self._shape = None
        self._timestamp = None
        self.boxes = []
        self.global_boxes = []
        self.regions = []

    @staticmethod
    def region(box, shape):
        height, width = shape[:2]
        cx, cy = (box[0]+box[2])/2, (box[1]+box[3])/2
        half_w = max(32., (box[2]-box[0])*RegionalPersonVerifier.CONTEXT/2)
        half_h = max(32., (box[3]-box[1])*RegionalPersonVerifier.CONTEXT/2)
        return (max(0, math.floor(cx-half_w)), max(0, math.floor(cy-half_h)),
                min(width, math.ceil(cx+half_w)), min(height, math.ceil(cy+half_h)))

    def verify(self, proposals, boxes, shape, timestamp, detect_region):
        self.boxes, self.global_boxes, self.regions = [], list(boxes), []
        if not math.isfinite(timestamp) or timestamp < 0:
            raise ValueError('Invalid verification timestamp')
        if self._timestamp is not None and timestamp <= self._timestamp:
            return ()
        if tuple(shape[:2]) != self._shape:
            self._history.clear()
            self._shape = tuple(shape[:2])
        self._timestamp = timestamp
        self._history = deque(((t, box) for t, box in self._history
                               if 0 <= timestamp-t <= self.MAX_AGE), maxlen=384)
        supported = [p for p in proposals if supported_pose(p, shape)]
        accepted = verify_people(supported, self.global_boxes, shape)
        accepted_ids = {id(p) for p in accepted}
        candidates = [p for p in supported if id(p) not in accepted_ids
                      and any(iou(p.xyxy, old) >= .2 for _, old in self._history)]
        combined = list(self.global_boxes)
        for person in sorted(candidates, key=lambda p: p.confidence, reverse=True)[:self.MAX_REGIONS]:
            region = self.region(person.xyxy, shape)
            x1, y1, x2, y2 = region
            local = list(detect_region(region))
            mapped = [[b[0]+x1, b[1]+y1, b[2]+x1, b[3]+y1, *b[4:]]
                      for b in local if len(b) >= 5]
            self.regions.append({'crop': region, 'local_boxes': local})
            combined.extend(mapped)
        accepted = verify_people(supported, combined, shape)
        self.boxes = combined
        self._history.extend((timestamp, p.xyxy) for p in accepted)
        return accepted
