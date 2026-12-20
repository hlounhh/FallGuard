"""Track IDs and observation status, not medical or guaranteed safety labels."""

from functools import lru_cache

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from ai.fall_engine import CONFIRMED_FALL, NORMAL, SUSPECTED_FALL, UNOBSERVED


TRACK_LABELS = {
    NORMAL: "Bình thường",
    SUSPECTED_FALL: "Nghi ngờ",
    CONFIRMED_FALL: "Đã ngã",
    UNOBSERVED: "Mất dấu",
}


@lru_cache(maxsize=1)
def _label_font():
    for name in ("arial.ttf", "Arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"):
        try:
            return ImageFont.truetype(name, 16)
        except OSError:
            continue
    return None


@lru_cache(maxsize=128)
def _status_label(track_id, state):
    font = _label_font()
    if font is None:
        text = f"#{track_id} {state.capitalize()}"
        face = cv2.FONT_HERSHEY_SIMPLEX
        (width, height), baseline = cv2.getTextSize(text, face, 0.5, 1)
        label = np.full((height + baseline + 6, width + 12, 3), 20, dtype=np.uint8)
        cv2.putText(label, text, (6, height + 3), face, 0.5, (240, 240, 240), 1, cv2.LINE_AA)
        return label

    text = f"#{track_id} {TRACK_LABELS[state]}"
    left, top, right, bottom = font.getbbox(text)
    label = Image.new("RGB", (right - left + 12, bottom - top + 6), (20, 20, 20))
    ImageDraw.Draw(label).text((6 - left, 3 - top), text, font=font, fill=(240, 240, 240))
    return np.asarray(label)


def draw_tracks(image, tracks, source_shape, *, show_labels=True):
    height, width = source_shape[:2]
    sx, sy = image.shape[1] / width, image.shape[0] / height
    for track in tracks:
                                                                             
                                                                              
                                                                
        if not getattr(track, "fall_detected", track.state == CONFIRMED_FALL) and not (
                getattr(track, "visible", False) and getattr(track, "observation_quality", False)):
            continue
        x1, y1, x2, y2 = track.xyxy
        fall_detected = getattr(track, "fall_detected", track.state == CONFIRMED_FALL)
                                                                                
                                                                         
        suspected = track.state == SUSPECTED_FALL
        visible = getattr(track, "visible", track.state != UNOBSERVED)
        color = ((0, 0, 255) if fall_detected else (0, 165, 255) if suspected
                 else (240, 240, 240) if visible else (0, 190, 255))
        start, end = (round(x1 * sx), round(y1 * sy)), (round(x2 * sx), round(y2 * sy))
        if visible or fall_detected:
            cv2.rectangle(image, start, end, color, 3 if fall_detected else 2)
        else:
            for a, b in ((start, (end[0], start[1])), ((end[0], start[1]), end),
                         (end, (start[0], end[1])), ((start[0], end[1]), start)):
                length = max(abs(b[0] - a[0]), abs(b[1] - a[1]))
                for offset in range(0, length, 14):
                    p = tuple(round(a[i] + (b[i] - a[i]) * offset / max(1, length)) for i in (0, 1))
                    q = tuple(round(a[i] + (b[i] - a[i]) * min(offset + 7, length) / max(1, length)) for i in (0, 1))
                    cv2.line(image, p, q, color, 1)
        quality = getattr(track, "observation_quality", track.state != UNOBSERVED)
                                                                            
                                                                            
                                                                        
                                                                               
        state = CONFIRMED_FALL if fall_detected else track.state
        if state not in TRACK_LABELS or (not fall_detected and not (visible and quality)):
            state = UNOBSERVED
        if not show_labels:
            continue
        label = _status_label(track.track_id, state)[:image.shape[0], :image.shape[1]]
        label_height, label_width = label.shape[:2]
        x = max(0, min(start[0], image.shape[1] - label_width))
        y = end[1] + 4
        if y + label_height > image.shape[0]:
            y = start[1] - label_height - 4
        y = max(0, min(y, image.shape[0] - label_height))
        image[y:y + label_height, x:x + label_width] = label
