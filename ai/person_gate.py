"""Short-lived human evidence gate, separate from fall confirmation.

Posture boxes alone cannot establish a person. A new identity needs repeated
confident, spatially non-degenerate torso/landmark observations. Once admitted,
partial fresh poses remain usable through short occlusions and curled falls;
missing time and cached keypoints never become observations.

Label-evidence passthrough: a detection whose pose has degraded (curled fall,
infrared night, close occlusion) so that it fails BOTH seed and partial quality
may still continue an ALREADY admitted identity when it carries a strong fallen
label. Such a detection can never establish a new identity and never moves an
existing one; it only rides along a candidate that was already admitted.
"""

from dataclasses import dataclass
import math

from ai.fusion_detector import box_iou


def _positive_finite(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value > 0)


def _unit_interval(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and 0.0 <= value <= 1.0)


@dataclass
class _Candidate:
    box: tuple
    first: float
    last: float
    last_seed: float
    hits: int = 1
    admitted: bool = False


class PersonGate:
    def __init__(self, *, min_diagonal=20.0, min_fallen_diagonal=12.0,
                 fallen_evidence_floor=0.6):
        if not _positive_finite(min_diagonal):
            raise ValueError("min_diagonal must be a finite positive number.")
        if not _positive_finite(min_fallen_diagonal):
            raise ValueError("min_fallen_diagonal must be a finite positive number.")
        if not _unit_interval(fallen_evidence_floor):
            raise ValueError("fallen_evidence_floor must be in [0, 1].")
        if min_fallen_diagonal >= min_diagonal:
            raise ValueError("min_fallen_diagonal must be smaller than min_diagonal.")
        self.min_diagonal = float(min_diagonal)
        self.min_fallen_diagonal = float(min_fallen_diagonal)
        self.fallen_evidence_floor = float(fallen_evidence_floor)
        self._candidates = []
        self._timestamp = None
        self._shape = None
                                                              
        self.last_rejections = []
        self.last_label_passthrough = 0

    @staticmethod
    def seed_quality(person, min_diagonal=20.0):
        points = person.keypoints
        if person.confidence < .5 or len(points) != 17:
            return False
        visible = [p for p in points if p[2] >= .5]
        if len(visible) < 8 or any(points[i][2] < .5 for i in (5, 6, 11, 12)):
            return False
        x1, y1, x2, y2 = person.xyxy
        diagonal = math.hypot(x2 - x1, y2 - y1)
        if diagonal < min_diagonal:
            return False
        shoulders = tuple((points[5][j] + points[6][j]) / 2 for j in (0, 1))
        hips = tuple((points[11][j] + points[12][j]) / 2 for j in (0, 1))
        torso = math.dist(shoulders, hips)
        shoulder_width = math.dist(points[5][:2], points[6][:2])
        hip_width = math.dist(points[11][:2], points[12][:2])
        if shoulder_width < 0.04 * diagonal or hip_width < 0.02 * diagonal:
            return False
        spread = math.hypot(max(p[0] for p in visible) - min(p[0] for p in visible),
                            max(p[1] for p in visible) - min(p[1] for p in visible))
        inside = sum(x1 - .1 * (x2 - x1) <= p[0] <= x2 + .1 * (x2 - x1)
                     and y1 - .1 * (y2 - y1) <= p[1] <= y2 + .1 * (y2 - y1)
                     for p in visible)
        return (.08 * diagonal <= torso <= .8 * diagonal
                and spread >= .25 * diagonal and inside >= .8 * len(visible))

    @staticmethod
    def partial_quality(person, min_diagonal=20.0):
        """Fresh anatomical support, not just any box that overlaps a person."""
        points = person.keypoints
        if person.confidence < .3 or len(points) != 17:
            return False
        if sum(p[2] >= .75 for p in points) < 6:
            return False
        x1, y1, x2, y2 = person.xyxy
        diagonal = math.hypot(x2 - x1, y2 - y1)
        if diagonal < min_diagonal:
            return False
        visible = [p for p in points if p[2] >= .5]
        if len(visible) < 4:
            return False
        spread = math.hypot(max(p[0] for p in visible) - min(p[0] for p in visible),
                            max(p[1] for p in visible) - min(p[1] for p in visible))
        if spread < .18 * diagonal:
            return False
        inside = sum(x1 - .15 * (x2 - x1) <= p[0] <= x2 + .15 * (x2 - x1)
                     and y1 - .15 * (y2 - y1) <= p[1] <= y2 + .15 * (y2 - y1)
                     for p in visible)
        if inside < .75 * len(visible):
            return False
                                               
                                                                                        
        has_torso = any(min(points[s][2], points[h][2]) >= .5
                        and math.dist(points[s][:2], points[h][:2]) >= max(5.0, .05 * diagonal)
                        for s, h in ((5, 11), (6, 12)))
        has_shoulders = (min(points[5][2], points[6][2]) >= .5
                         and math.dist(points[5][:2], points[6][:2]) >= max(5.0, .04 * diagonal)
                         and sum(points[i][2] >= .5 for i in (0, 1, 2, 3, 4, 7, 8, 9, 10)) >= 2)
        return has_torso or has_shoulders

    def filter(self, people, timestamp, shape):
        shape = tuple(shape)
        if (self._timestamp is not None and timestamp < self._timestamp
                or self._shape is not None and shape != self._shape):
            self._candidates.clear()
        self._timestamp, self._shape = timestamp, shape
        self.last_rejections = []
        self.last_label_passthrough = 0

                                                                                 
                                                                               
        self._candidates = [
            c for c in self._candidates
            if (timestamp - c.last <= 1.2 if c.admitted else timestamp - c.last <= 0.7)
        ]

        people = tuple(people)
        qualities = [self.seed_quality(p, self.min_diagonal) if p.keypoints else False
                     for p in people]
        partials = [self.partial_quality(p, self.min_diagonal) if p.keypoints else False
                    for p in people]
                                                                                  
                                                                            
        label_evidence = [
            (p.fallen_confidence >= self.fallen_evidence_floor
             and math.hypot(p.xyxy[2] - p.xyxy[0], p.xyxy[3] - p.xyxy[1])
             >= self.min_fallen_diagonal)
            for p in people
        ]

        pairs = []
        for index, person in enumerate(people):
            is_seed = qualities[index]
            is_partial = partials[index]
            is_label = label_evidence[index] and not (is_seed or is_partial)
            if not (is_seed or is_partial or is_label):
                continue
            if not person.keypoints and not is_label:
                continue
            p_box = person.xyxy
            p_diag = math.hypot(p_box[2] - p_box[0], p_box[3] - p_box[1])
            p_center = ((p_box[0] + p_box[2]) / 2, (p_box[1] + p_box[3]) / 2)

            for candidate_index, candidate in enumerate(self._candidates):
                dt = timestamp - candidate.last
                c_box = candidate.box
                c_diag = math.hypot(c_box[2] - c_box[0], c_box[3] - c_box[1])
                c_center = ((c_box[0] + c_box[2]) / 2, (c_box[1] + c_box[3]) / 2)
                overlap = box_iou(p_box, c_box)
                dist_centers = math.dist(p_center, c_center)
                ref_diag = max(p_diag, c_diag, 1.0)

                if not (is_seed or is_partial):
                                                                                   
                                                                                
                                                             
                    if (candidate.admitted and dt <= 1.2
                            and (overlap >= 0.25 or dist_centers <= 0.30 * ref_diag)):
                        pairs.append((max(overlap, 0.25), index, candidate_index))
                    continue

                c_h = c_box[3] - c_box[1]
                c_w = c_box[2] - c_box[0]
                c_aspect = c_w / max(c_h, 1.0)
                p_h = p_box[3] - p_box[1]
                p_w = p_box[2] - p_box[0]
                p_aspect = p_w / max(p_h, 1.0)
                is_posture_change = (
                    abs(p_aspect - c_aspect) >= 0.35
                    or p_h / max(c_h, 1.0) <= 0.75
                    or c_h / max(p_h, 1.0) <= 0.75
                )

                if dt <= 0.7:
                                      
                    if overlap >= 0.35:
                        pairs.append((overlap, index, candidate_index))
                    elif overlap >= 0.25:
                                                                                           
                                                                                                
                                                                                        
                                                                                      
                        if is_posture_change or (
                            dist_centers <= 0.30 * ref_diag
                            and not (c_aspect <= 0.8 and p_aspect <= 0.8 and dist_centers > 0.18 * ref_diag)
                        ):
                            pairs.append((overlap, index, candidate_index))
                elif candidate.admitted and dt <= 1.2:
                                                                                          
                    if is_seed:
                        if overlap >= 0.20 or dist_centers <= 0.75 * ref_diag:
                            pairs.append((max(overlap, 0.25), index, candidate_index))

                                                                                  
        rows, columns = {}, {}
        for overlap, index, candidate_index in pairs:
            rows.setdefault(index, []).append(overlap)
            columns.setdefault(candidate_index, []).append(overlap)
        ambiguous_rows = {i for i, v in rows.items() if len(v) > 1 and sorted(v)[-1] - sorted(v)[-2] < .12}
        ambiguous_columns = {i for i, v in columns.items() if len(v) > 1 and sorted(v)[-1] - sorted(v)[-2] < .12}

                                                                          
                                                                                 
        crossing_candidates = set()
        for c1_i, c1 in enumerate(self._candidates):
            for c2_i, c2 in enumerate(self._candidates):
                if c1_i < c2_i and box_iou(c1.box, c2.box) >= 0.15:
                    crossing_candidates.add(c1_i)
                    crossing_candidates.add(c2_i)

        for idx, v in rows.items():
            if len(v) > 1 and idx not in ambiguous_rows:
                cand_indices = [c_i for _, p_i, c_i in pairs if p_i == idx]
                if any(c_i in crossing_candidates for c_i in cand_indices):
                    if sorted(v)[-1] - sorted(v)[-2] < 0.20:
                        ambiguous_rows.add(idx)

        ambiguous_people = ambiguous_rows | {
            index for _, index, candidate_index in pairs if candidate_index in ambiguous_columns}
        matches, used = {}, set()
        for _, index, candidate_index in sorted(pairs, reverse=True):
            if (index not in matches and candidate_index not in used
                    and index not in ambiguous_rows and candidate_index not in ambiguous_columns
                    and index not in ambiguous_people):
                matches[index] = candidate_index
                used.add(candidate_index)

        accepted = []
        for index, person in enumerate(people):
            quality = qualities[index]
            partial = partials[index]
            has_keypoints = bool(person.keypoints)
            label_only = label_evidence[index] and not (quality or partial)

            if index in ambiguous_people:
                self.last_rejections.append((index, "ambiguous"))
                continue
            if not has_keypoints and not label_only:
                self.last_rejections.append((index, "box_only"))
                continue
            if not (quality or partial or label_evidence[index]):
                diagonal = math.hypot(person.xyxy[2] - person.xyxy[0],
                                      person.xyxy[3] - person.xyxy[1])
                self.last_rejections.append(
                    (index, "small_box" if diagonal < self.min_diagonal
                     else "low_quality_no_match"))
                continue

            candidate_index = matches.get(index)
            if candidate_index is None:
                if not quality:
                                                                                   
                                                                              
                    self.last_rejections.append(
                        (index, "box_only" if not has_keypoints else "low_quality_no_match"))
                    continue
                candidate = _Candidate(person.xyxy, timestamp, timestamp, timestamp)
                self._candidates.append(candidate)
            else:
                candidate = self._candidates[candidate_index]
                if quality or partial:
                    was_admitted = candidate.admitted
                    if timestamp - candidate.last_seed > .3 and not candidate.admitted:
                        candidate.first, candidate.hits = timestamp, 0
                    if quality and timestamp > candidate.last_seed:
                        candidate.hits += 1
                    if quality:
                        candidate.last_seed = timestamp
                    if quality or candidate.admitted and partial:
                        candidate.box, candidate.last = person.xyxy, timestamp
                                                                        
                    if was_admitted and quality:
                        candidate.hits = max(candidate.hits, 2)
                        candidate.admitted = True

            if quality and candidate.hits >= 2 and timestamp - candidate.first >= .08:
                candidate.admitted = True
            if quality or partial:
                if candidate.admitted:
                    accepted.append(person)
                else:
                    self.last_rejections.append((index, "not_admitted"))
            elif candidate.admitted and label_only:
                                                                     
                accepted.append(person)
                self.last_label_passthrough += 1
            else:
                self.last_rejections.append((index, "not_admitted"))
        return tuple(accepted)
