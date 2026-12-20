"""Verify current-frame pose proposals against independent person detections."""
import math
import statistics


BODY_EDGES = ((5, 6), (5, 7), (7, 9), (6, 8), (8, 10),
              (5, 11), (6, 12), (11, 12), (11, 13), (13, 15),
              (12, 14), (14, 16))
CORE_EDGES = ((5, 11), (6, 12), (11, 13), (13, 15), (12, 14), (14, 16))


def valid_box(box):
    return (len(box) >= 4 and all(math.isfinite(v) for v in box[:4])
            and box[2] > box[0] and box[3] > box[1])


def iou(first, second):
    intersection = (max(0., min(first[2], second[2]) - max(first[0], second[0]))
                    * max(0., min(first[3], second[3]) - max(first[1], second[1])))
    union = ((first[2] - first[0]) * (first[3] - first[1])
             + (second[2] - second[0]) * (second[3] - second[1]) - intersection)
    return intersection / union if union > 0 else 0.


def supported_pose(person, shape):
    """Accept partial bodies and lying people; face-only objects are insufficient."""
    box, points = person.xyxy, person.keypoints
    if (not valid_box(box) or len(points) != 17
            or not math.isfinite(person.confidence) or person.confidence < .4):
        return False
    diagonal = math.hypot(box[2] - box[0], box[3] - box[1])
    if diagonal < 12:
        return False
    height, width = shape[:2]
    margin_x, margin_y = (box[2] - box[0]) * .15, (box[3] - box[1]) * .15
    visible = {}
    for index, point in enumerate(points):
        if len(point) != 3 or not all(math.isfinite(v) for v in point):
            return False
        x, y, confidence = point
        if not 0 <= confidence <= 1:
            return False
        if (confidence >= .35 and 0 <= x < width and 0 <= y < height
                and box[0] - margin_x <= x <= box[2] + margin_x
                and box[1] - margin_y <= y <= box[3] + margin_y):
            visible[index] = (x, y)
    if len(visible) < 4:
        return False
    spread = math.hypot(max(p[0] for p in visible.values()) - min(p[0] for p in visible.values()),
                        max(p[1] for p in visible.values()) - min(p[1] for p in visible.values()))
    if spread < diagonal * .15:
        return False
    edges = {edge for edge in BODY_EDGES if all(i in visible for i in edge)
             and max(2., diagonal * .025) <= math.dist(visible[edge[0]], visible[edge[1]]) <= diagonal * .9}
    body = any(edge in edges for edge in CORE_EDGES)
    upper_body = (5, 6) in edges and any(edge in edges for edge in BODY_EDGES[1:5])
    return len(edges) >= 2 and (body or upper_body)


def same_body(first, second):
    """Suppress two near-identical skeleton proposals, not box overlap alone."""
    if iou(first.xyxy, second.xyxy) < .4:
        return False
    scale = min(math.hypot(p.xyxy[2]-p.xyxy[0], p.xyxy[3]-p.xyxy[1])
                for p in (first, second))
    distances = {i: math.dist(a[:2], b[:2])/scale
                 for i, (a, b) in enumerate(zip(first.keypoints, second.keypoints))
                 if min(a[2], b[2]) >= .35}
    body = [distance for i, distance in distances.items() if i >= 5]
    core = [distances[i] for i in (5, 6, 11, 12) if i in distances]
                                                                            
                                                                             
    lower = [distances[i] for i in (11, 12, 13, 14) if i in distances]
    if (len(lower) == 4 and max(lower) <= .04
            and statistics.median(lower) <= .03):
        return True
    if len(body) < 8 or len(core) < 4:
        return False
    return (statistics.median(body) <= .1 and statistics.median(core) <= .12
            and sum(distance <= .13 for distance in body) >= .8*len(body))


def verify_people(people, detections, shape):
    """One detector box confirms at most one supported pose from this same frame."""
    supported = [person for person in people if supported_pose(person, shape)]
    boxes = [box for box in detections if valid_box(box) and len(box) >= 5
             and math.isfinite(box[4]) and .25 <= box[4] <= 1]
    pairs = sorted(((iou(person.xyxy, box), i, j)
                    for i, person in enumerate(supported) for j, box in enumerate(boxes)), reverse=True)
    accepted, used = set(), set()
    for overlap, i, j in pairs:
        if overlap >= .3 and i not in accepted and j not in used:
            accepted.add(i)
            used.add(j)
    unique = []
    for i in sorted(accepted, key=lambda i: supported[i].confidence, reverse=True):
        if not any(same_body(supported[i], supported[j]) for j in unique):
            unique.append(i)
    return tuple(person for i, person in enumerate(supported) if i in unique)
