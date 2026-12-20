"""Fall evidence when the pose model can only see the legs."""
import math


def lower_body_support(observation, prior_seconds, overlap):
    if prior_seconds < .2 or overlap < .50:
        return False
    x1, y1, x2, y2 = observation.xyxy
    width, height = x2-x1, y2-y1
    points = observation.keypoints
    if height <= 0 or width < 2.2*height or len(points) != 17:
        return False
    if any(points[i][2] >= .35 for i in (5, 6)):
        return False
    direction = 0
    for indices in ((11, 13, 15), (12, 14, 16)):
        hip, knee, ankle = (points[i] for i in indices)
        for x, y, c in (hip, knee, ankle):
            if not (math.isfinite(c) and .45 <= c <= 1 and x1 <= x <= x2 and y1 <= y <= y2):
                return False
        dx = ankle[0]-hip[0]
        if abs(dx) < .32*width or abs(ankle[1]-hip[1]) > .45*height:
            return False
        if not .15 < (knee[0]-hip[0])/dx < .85 or dx*direction < 0:
            return False
        direction = dx
    return True


class PartialFall:
    """Track a descent from planted legs to a low, sideways landing."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.standing_since = None
        self.anchor = None

    def observe(self, observation, timestamp, gap):
        if gap > .35:
            self.reset()
        points = observation.keypoints
        if len(points) != 17 or any(points[i][2] >= .35 for i in (5, 6)):
            self.reset()
            return False
        x1, y1, x2, y2 = observation.xyxy
        legs = []
        for indices in ((11, 13, 15), (12, 14, 16)):
            joints = [points[i] for i in indices]
            if all(.55 <= c <= 1 and x1 <= x <= x2 and y1 <= y <= y2
                   for x, y, c in joints):
                legs.append(tuple((x, y) for x, y, _ in joints))
        if not legs:
            self.standing_since = None
            return False

                                                                                  
        planted = []
        for hip, knee, foot in legs:
            length = math.dist(hip, foot)
            if (length >= 24 and foot[1] - hip[1] >= .90*length
                    and knee[1] - hip[1] >= .26*length
                    and foot[1] - knee[1] >= .26*length
                    and length >= .98*(math.dist(hip, knee) + math.dist(knee, foot))):
                planted.append((length, hip[1], foot[1]))
        if planted:
            if self.standing_since is None:
                self.standing_since = timestamp
            if timestamp - self.standing_since >= .25:
                scale, hip_y, floor_y = max(planted)
                self.anchor = timestamp, scale, hip_y, floor_y
            return False
        self.standing_since = None
        if self.anchor is None:
            return False
        before, scale, hip_y, floor_y = self.anchor
        if timestamp - before > 8:
            self.anchor = None
            return False

        for hip, knee, foot in legs:
            span = foot[0] - hip[0]
            if (hip[1] - hip_y >= .62*scale
                    and abs(floor_y - hip[1]) <= .25*scale
                    and abs(floor_y - foot[1]) <= .22*scale
                    and abs(foot[1] - hip[1]) <= .26*scale
                    and abs(span) >= .52*scale
                    and .20 <= (knee[0] - hip[0])/span <= .80
                    and abs(knee[1] - floor_y) <= .29*scale):
                return True
        return False
