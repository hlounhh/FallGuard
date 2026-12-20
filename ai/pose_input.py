"""Bounded low-light preprocessing; original source/evidence pixels stay untouched."""
import cv2
import numpy as np

LOW_LIGHT_MEAN = 35.0
SHADOW_LUT = np.interp(np.arange(256), [0, 12, 32, 64, 128, 180, 255],
                       [0, 29, 65, 99, 142, 180, 255]).round().astype(np.uint8)
GAMMA_LUT = np.round(255 * (np.arange(256) / 255) ** .6).astype(np.uint8)


def prepare_pose_input(frame, requested_size):
    """Return (inference pixels, model size, mode), without changing confidence gates.

    The luminance threshold follows the existing scene-quality low-light bound.
    A small dark source uses 960: upscaling it to 1280/1920 caused verified
    detection dropouts in the original URFD RGB probe. For mixed lighting the curve leaves highlights above 180 unchanged.
    """
    if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8
            or frame.ndim != 3 or frame.shape[2] != 3 or min(frame.shape[:2]) == 0):
        raise ValueError('Expected a nonempty uint8 BGR source frame')
    if type(requested_size) is not int or requested_size <= 0:
        raise ValueError('Invalid inference size')
    height, width = frame.shape[:2]
    sampled = frame[::max(1, height//64), ::max(1, width//64)]
    luma = cv2.cvtColor(sampled, cv2.COLOR_BGR2GRAY)
    if float(luma.mean()) >= LOW_LIGHT_MEAN:
                                                                     
        if np.mean(luma < 52) >= .12 and np.mean(luma >= 110) >= .08:
            return cv2.LUT(frame, SHADOW_LUT), requested_size, 'mixed-light'
        return frame, requested_size, 'original'
    size = min(requested_size, 960) if max(height, width) <= 960 else requested_size
    return cv2.LUT(frame, GAMMA_LUT), size, 'low-light-gamma'
