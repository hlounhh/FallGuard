"""Display budgets; these never select or resize the inference source."""
PROFILES = {'low': (480, 30, 55), 'balanced': (640, 30, 55), 'high': (960, 30, 45)}
BYTE_BUDGETS = {'low': 16*1024, 'balanced': 24*1024, 'high': 36*1024}


def render_preview(frame, tracks, settings, quality):
    from dataclasses import replace
    import cv2
    from ai.pose_overlay import draw_pose_overlay
    width, _, jpeg_quality = PROFILES[quality]
    height, source_width = frame.shape[:2]
    for factor in (1., .8, .64, .512):
        scale = min(1., width*factor/source_width)
        image = cv2.resize(frame, (round(source_width*scale), round(height*scale)), interpolation=cv2.INTER_LINEAR) if scale < 1 else frame
        poses = [replace(track, xyxy=tuple(v*scale for v in track.xyxy),
                         keypoints=tuple((x*scale,y*scale,c) for x,y,c in track.keypoints)) for track in tracks]
        canvas = draw_pose_overlay(image, poses, settings)
        for level in (jpeg_quality, min(jpeg_quality, 28)):
            ok, encoded = cv2.imencode('.jpg', canvas, [cv2.IMWRITE_JPEG_QUALITY,level])
            if not ok:
                raise ValueError('Preview encoding failed')
            if len(encoded) <= BYTE_BUDGETS[quality]:
                return encoded.tobytes(), canvas.shape[:2]
    return encoded.tobytes(), canvas.shape[:2]


def normalize_quality(value):
    if value not in PROFILES:
        raise ValueError('Invalid preview quality')
    return value
