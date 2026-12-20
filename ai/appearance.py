"""Appearance descriptor for person re-identification without model weights.

The adaptive pipeline calls :func:`embed_crop` once per detected person per pose
frame, so the whole descriptor is a pure ``numpy``/``cv2`` computation over the
crop pixels: convert the crop to HSV, cut it into four equal horizontal stripes
(head, torso, hips, legs), and keep a 16-bin ``H``, ``S`` and ``V`` histogram for
each stripe.  Every channel histogram is L1-normalized inside its own stripe, so
a short stripe with few pixels cannot outweigh a tall one.  Four stripes of three
channels of sixteen bins concatenate to a fixed ``EMBEDDING_DIM`` of 192 floats.

Binning goes through precomputed 256-entry lookup tables and a single
``np.bincount`` per channel over the whole crop, which keeps the call O(crop
pixels) with a small constant instead of one dispatch per stripe and channel.

Histograms are translation invariant, which is what lets the tracker match a
person who has moved between frames without retraining; the four-stripe layout is
the only vertical structure we keep, so a red-top/blue-trousers person is
deliberately *not* confused with the reversed ordering.  Same pixels always give
the same tuple: no randomness, no network, no model file.
"""

import cv2
import numpy as np

__all__ = ["EMBEDDING_DIM", "embed_crop", "appearance_distance"]

_STRIPES = 4                                      
_BINS = 16                                         
_HUE_RANGE = 180                                                          
_MIN_SIDE = 8                                                           

EMBEDDING_DIM = _STRIPES * 3 * _BINS                     

                                                                         
_HUE_LUT = np.minimum(np.arange(256, dtype=np.int64) * _BINS // _HUE_RANGE,
                      _BINS - 1).astype(np.uint8)
_SV_LUT = (np.arange(256, dtype=np.int64) // (256 // _BINS)).astype(np.uint8)


def embed_crop(image_bgr, xyxy):
    """Descriptor of one person crop; ``()`` when the crop is unusable.

    ``xyxy`` is clamped to the image bounds and normalized so a reversed box is
    accepted.  A clamped width or height below ``_MIN_SIDE`` pixels, a non-BGR
    array, or malformed coordinates all yield an empty tuple.  A valid crop
    always yields exactly ``EMBEDDING_DIM`` floats.
    """
    image = np.asarray(image_bgr)
    if image.ndim != 3 or image.shape[2] != 3:
                                                                          
        return ()
    height, width = image.shape[0], image.shape[1]

    try:
        x1, y1, x2, y2 = (float(value) for value in xyxy)
    except (TypeError, ValueError):
        return ()
    if not np.isfinite((x1, y1, x2, y2)).all():
        return ()

    left = int(np.clip(min(x1, x2), 0, width))
    right = int(np.clip(max(x1, x2), 0, width))
    top = int(np.clip(min(y1, y2), 0, height))
    bottom = int(np.clip(max(y1, y2), 0, height))
    if right - left < _MIN_SIDE or bottom - top < _MIN_SIDE:
        return ()

    crop = image[top:bottom, left:right]
    if crop.dtype != np.uint8:
        crop = np.clip(crop, 0, 255).astype(np.uint8)
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)

    rows = hsv.shape[0]
                                                                                 
    stripe = ((np.arange(rows, dtype=np.int64) * _STRIPES) // rows) * _BINS
    base = stripe.astype(np.uint8)[:, None]

    hist = np.empty((3, _STRIPES, _BINS), dtype=np.float64)
    for channel, table in enumerate((_HUE_LUT, _SV_LUT, _SV_LUT)):
                                                                       
        keys = (base + table[hsv[:, :, channel]]).ravel()
        hist[channel] = np.bincount(keys, minlength=_STRIPES * _BINS).reshape(_STRIPES, _BINS)

    hist = np.transpose(hist, (1, 0, 2))                                        
    totals = hist.sum(axis=2, keepdims=True)
    np.divide(hist, totals, out=hist, where=totals > 0.0)
    return tuple(hist.reshape(-1).tolist())


def appearance_distance(first, second):
    """Symmetric dissimilarity in ``[0, 2]`` (clamped ``1 - cosine``).

    Empty or all-zero vectors mean "unknown" and score a neutral ``1.0``, as
    does a length mismatch between descriptors of different dimensions.
    """
    if first is None or second is None:
        return 1.0
    if len(first) == 0 or len(second) == 0 or len(first) != len(second):
        return 1.0

    a = np.asarray(first, dtype=np.float64)
    b = np.asarray(second, dtype=np.float64)
    norm_a = float(np.linalg.norm(a))
    norm_b = float(np.linalg.norm(b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 1.0

    cosine = float(np.dot(a, b) / (norm_a * norm_b))
    cosine = min(1.0, max(-1.0, cosine))
    return min(2.0, max(0.0, 1.0 - cosine))
