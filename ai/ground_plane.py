"""Optional per-camera ground-plane calibration.

``GroundPlane`` estimates the image -> ground homography for one camera from
known point correspondences (image pixels to positions on the floor) using the
normalised direct linear transform (DLT). It is pure numpy/math, so calibration
runs without OpenCV and without any model download.

The engine uses :meth:`GroundPlane.ground_height_scale` to convert a pixel
body-height into calibrated ground units at a local image position, which is
how a foreshortened lying body (long ground extent, short pixel height) is told
apart from a truly upright one. Calibration is optional: when a camera has no
correspondences the engine simply skips these reads.

Conventions
-----------
* ``image_points`` are ``(x, y)`` pixel coordinates, origin top-left, y down.
* ``ground_points`` are ``(X, Y)`` on the floor in arbitrary calibrated units
  (e.g. metres), the same units returned by :meth:`GroundPlane.apply`.
"""

from __future__ import annotations

import math

import numpy as np

_MIN_PAIRS = 4
                                                                             
                                                                              
                                                                              
_DEGENERACY_REL_TOL = 1e-9
                                                                     
                                                        
_SINGULAR_REL_TOL = 1e-12
                                                                            
                                                                      
_HORIZON_REL_TOL = 1e-9


class GroundPlane:
    """Image -> ground homography estimated from point correspondences.

    Image point ``(x, y)`` maps to ground plane ``(X, Y)`` in arbitrary
    calibrated units (e.g. metres on the floor).
    """

    __slots__ = ("matrix",)

    def __init__(self, matrix):
        self.matrix = self._validate_matrix(matrix)

                                                                        
                  
                                                                        
    @classmethod
    def from_points(cls, image_points, ground_points):
        """Least-squares DLT homography from >= 4 non-degenerate pairs.

        Inputs are Hartley-normalised (centroid to origin, mean distance to
        ``sqrt(2)``) before the SVD solve for conditioning, then denormalised.
        Raises ``ValueError`` for fewer than four pairs, non-finite input, a
        degenerate/collinear configuration, or a singular result.
        """
        src = cls._as_points(image_points, "image_points")
        dst = cls._as_points(ground_points, "ground_points")
        if src.shape[0] != dst.shape[0]:
            raise ValueError("image_points and ground_points must have the same length")
        if src.shape[0] < _MIN_PAIRS:
            raise ValueError(
                f"at least {_MIN_PAIRS} point pairs are required, got {src.shape[0]}")
        src_norm, src_transform = cls._normalize(src)
        dst_norm, dst_transform = cls._normalize(dst)
        system = cls._design_matrix(src_norm, dst_norm)
                                                                          
                                                                            
                                                                     
        _, singular, vh = np.linalg.svd(system)
        if not np.all(np.isfinite(singular)) or singular[0] <= 0.0:
            raise ValueError("degenerate point configuration")
        if singular[-2] <= _DEGENERACY_REL_TOL * singular[0]:
            raise ValueError("degenerate/collinear point configuration")
        homography = vh[-1].reshape(3, 3)
                                                                                 
        homography = np.linalg.inv(dst_transform) @ homography @ src_transform
        if not np.all(np.isfinite(homography)):
            raise ValueError("homography solution is not finite")
        return cls(cls._canonical(homography))

    @classmethod
    def from_dict(cls, data):
        """Reconstruct from :meth:`as_dict` output with strict validation."""
        if not isinstance(data, dict):
            raise ValueError("ground-plane data must be a mapping")
        unknown = set(data) - {"matrix"}
        if unknown:
            raise ValueError(f"unexpected ground-plane keys: {sorted(unknown)}")
        if "matrix" not in data:
            raise ValueError("ground-plane data is missing 'matrix'")
        return cls(data["matrix"])

                                                                        
             
                                                                        
    def apply(self, x, y):
        """Map an image point to ground coordinates.

        Raises ``ValueError`` when the projective weight ``w`` is ~0, i.e. the
        point lies on the horizon and has no finite ground image.
        """
        x = float(x)
        y = float(y)
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError("image coordinates must be finite")
        (a, b, c), (d, e, f), (g, h, i) = self.matrix
        weight = g * x + h * y + i
        point_norm = math.sqrt(x * x + y * y + 1.0)
        row_norm = math.sqrt(g * g + h * h + i * i)
        if abs(weight) <= _HORIZON_REL_TOL * point_norm * row_norm:
            raise ValueError("image point lies on the horizon (projective weight ~ 0)")
        return ((a * x + b * y + c) / weight, (d * x + e * y + f) / weight)

    def ground_height_scale(self, x, y, image_height_px, reference_height_px):
        """Ground units represented by one pixel of body height at ``(x, y)``.

        Measures ``|apply(x, y) - apply(x, y + h)| / h`` with ``h`` set to
        ``reference_height_px`` clamped so the head sample stays in frame
        (``h <= image_height_px - y``). A foreshortened lying body (long ground
        extent, short pixel height) therefore reads a larger scale than a truly
        upright one at the same image position.
        """
        values = {
            "x": float(x),
            "y": float(y),
            "image_height_px": float(image_height_px),
            "reference_height_px": float(reference_height_px),
        }
        for name, value in values.items():
            if not math.isfinite(value):
                raise ValueError(f"{name} must be finite")
        if values["image_height_px"] <= 0.0:
            raise ValueError("image_height_px must be positive")
        if values["reference_height_px"] <= 0.0:
            raise ValueError("reference_height_px must be positive")
        x = values["x"]
        y = values["y"]
        span = min(values["reference_height_px"], values["image_height_px"] - y)
        if span <= 0.0:
            raise ValueError("image point is at or below the bottom of the frame")
        foot_x, foot_y = self.apply(x, y)
        head_x, head_y = self.apply(x, y + span)
        return math.hypot(head_x - foot_x, head_y - foot_y) / span

                                                                        
                   
                                                                        
    def as_dict(self):
        """JSON-serialisable form: ``{"matrix": [[...], [...], [...]]}``."""
        return {"matrix": [[float(v) for v in row] for row in self.matrix]}

                                                                        
                        
                                                                        
    @staticmethod
    def _validate_matrix(matrix):
        try:
            arr = np.asarray(matrix, dtype=float)
        except (TypeError, ValueError) as exc:
            raise ValueError("matrix must be a 3x3 array of finite numbers") from exc
        if arr.shape != (3, 3):
            raise ValueError("matrix must be 3x3")
        if not np.all(np.isfinite(arr)):
            raise ValueError("matrix entries must be finite")
        norm = float(np.sqrt(np.sum(arr * arr)))
        determinant = float(np.linalg.det(arr))
        if norm <= 0.0 or abs(determinant) <= _SINGULAR_REL_TOL * norm ** 3:
            raise ValueError("matrix is singular (near-zero determinant)")
        return tuple(tuple(float(v) for v in row) for row in arr)

    @staticmethod
    def _as_points(points, name):
        try:
            arr = np.asarray(points, dtype=float)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} must be a sequence of (x, y) pairs") from exc
        if arr.ndim != 2 or arr.shape[1] != 2 or arr.shape[0] == 0:
            raise ValueError(f"{name} must be an (n, 2) array with n >= 1")
        if not np.all(np.isfinite(arr)):
            raise ValueError(f"{name} contains non-finite values")
        return arr

    @staticmethod
    def _normalize(points):
        centroid = points.mean(axis=0)
        centered = points - centroid
        mean_distance = float(np.sqrt(np.sum(centered * centered, axis=1)).mean())
        if mean_distance <= 0.0:
            raise ValueError("degenerate point configuration (all points coincide)")
        scale = math.sqrt(2.0) / mean_distance
        transform = np.array(
            [[scale, 0.0, -scale * centroid[0]],
             [0.0, scale, -scale * centroid[1]],
             [0.0, 0.0, 1.0]])
        return centered * scale, transform

    @staticmethod
    def _design_matrix(src, dst):
        size = src.shape[0]
        x, y = src[:, 0], src[:, 1]
        big_x, big_y = dst[:, 0], dst[:, 1]
        zeros = np.zeros(size)
        ones = np.ones(size)
        rows_x = np.stack(
            [x, y, ones, zeros, zeros, zeros, -big_x * x, -big_x * y, -big_x], axis=1)
        rows_y = np.stack(
            [zeros, zeros, zeros, x, y, ones, -big_y * x, -big_y * y, -big_y], axis=1)
        system = np.empty((2 * size, 9))
        system[0::2] = rows_x
        system[1::2] = rows_y
        return system

    @staticmethod
    def _canonical(homography):
        """Unit-Frobenius, sign-stable 3x3 tuple for deterministic output."""
        arr = np.asarray(homography, dtype=float)
        norm = float(np.sqrt(np.sum(arr * arr)))
        arr = arr / norm
        flat = arr.reshape(-1)
        if flat[int(np.argmax(np.abs(flat)))] < 0.0:
            arr = -arr
        return tuple(tuple(float(v) for v in row) for row in arr)
