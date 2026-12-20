"""Cheap sampled scene quality assessment and explicit uncertainty metadata.

SAFETY & DESIGN BOUNDARIES:
1. Cheap sampled monitoring:
   Quality evaluation runs on a spatially downsampled grid (subsampled view) of
   the frame. Sampling uses strided grid slicing to maintain a lightweight,
   bounded footprint and avoid inference speed regressions.
   Uncertainty values are heuristic, uncalibrated scores in [0.0, 1.0], not
   calibrated probabilities or formal statistical error bounds.

2. Top-down / overhead camera handling:
   Standard 2D human pose estimation models (e.g. YOLOv8-pose, RTMPose trained on
   COCO) are trained almost exclusively on eye-level and slightly elevated horizontal
   views. Top-down / overhead ceiling views cause severe vertical foreshortening:
   the head and shoulders occlude the torso and limbs, and 2D skeletons collapse into
   compact projections where body tilt relative to the floor cannot be reliably measured.
   Crucially, this repository contains NO overhead or night-IR training dataset.
   Therefore, we DO NOT pretend that the pose model magically handles top-down views.
   We avoid unvalidated or unsupported visual classifiers that attempt to guess
   overhead perspective from textures without training data. Default viewpoint is
   explicitly marked 'unknown' (unverified/uncalibrated) when unset, and does not
   trigger extra pose calls or spurious degradation on its own. Viewpoint is configured
   explicitly when known, and uncertainty is exposed directly when measurable.

3. Low-light and achromatic / monochrome handling:
   Frames with near-zero color spread (B == G == R) are labeled as achromatic / monochrome
   appearance, NOT definitively confirmed IR mode (which could also be gray daylight,
   fog, or standard black-and-white streams). Saturated overexposure and blackout darkness
   are explicitly excluded from achromatic classification.
   Measurable luminance, contrast, and color-channel deviation are quantified
   and exposed as explicit heuristic uncertainty and status metadata.

4. Bounded computation and zero fall confirmation:
   Degraded quality metrics schedule fresh pose / rechecks within a strictly bounded
   cadence budget capped by the suspect_fps budget. Under no circumstances does a heuristic
   risk score or quality uncertainty confirm a fall. Pose keypoints are NEVER fabricated.
"""

from dataclasses import dataclass
import math

import numpy as np


DEFAULT_LOW_LIGHT_THRESHOLD = 35.0
DEFAULT_VERY_DARK_THRESHOLD = 15.0
DEFAULT_LOW_CONTRAST_THRESHOLD = 18.0
DEFAULT_IR_CHROMA_THRESHOLD = 4.0
DEFAULT_OVEREXPOSED_THRESHOLD = 240.0

SUPPORTED_VIEWPOINTS = ("unknown", "normal", "overhead", "top_down", "unverified")

LIMITATIONS_NOTE = (
    "Standard 2D COCO pose models suffer from severe foreshortening in top-down views "
    "and degraded confidence in low-light/IR. No overhead or night-vision training dataset "
    "is present in this repository. Heuristic risk scores must never confirm falls, "
    "and keypoints must never be fabricated."
)


def _finite(value: float) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


@dataclass(frozen=True)
class SceneQuality:
    """Deterministic snapshot of sampled scene quality and heuristic uncertainty."""

    brightness: float
    contrast: float
    chroma_spread: float
    is_low_light: bool
    is_very_dark: bool
    is_low_contrast: bool
    is_achromatic: bool
    is_monochrome: bool
    is_ir_mode: bool                                                          
    is_overexposed: bool
    viewpoint: str                                                     
    uncertainty: float                                              
    uncertainty_flags: tuple[str, ...]
    status: str
    degraded: bool
    limitations_note: str = LIMITATIONS_NOTE

    def asdict(self) -> dict:
        return {
            "brightness": round(float(self.brightness), 2),
            "contrast": round(float(self.contrast), 2),
            "chroma_spread": round(float(self.chroma_spread), 2),
            "is_low_light": bool(self.is_low_light),
            "is_very_dark": bool(self.is_very_dark),
            "is_low_contrast": bool(self.is_low_contrast),
            "is_achromatic": bool(self.is_achromatic),
            "is_monochrome": bool(self.is_monochrome),
            "is_ir_mode": bool(self.is_ir_mode),
            "is_overexposed": bool(self.is_overexposed),
            "viewpoint": str(self.viewpoint),
            "uncertainty": round(float(self.uncertainty), 4),
            "uncertainty_flags": list(self.uncertainty_flags),
            "status": str(self.status),
            "degraded": bool(self.degraded),
            "limitations_note": str(self.limitations_note),
        }


def sample_bgr_stats(image: np.ndarray, max_sample_dim: int = 32) -> tuple[float, float, float]:
    """Extract spatial luminance, contrast, and chroma spread from a frame.

    Uses strided subsampling to evaluate a representative grid (up to ~32x32 pixels)
    with bounded, lightweight computation.
    """
    if not isinstance(image, np.ndarray) or image.size == 0:
        raise ValueError("image must be a non-empty numpy array.")
    if image.ndim not in (2, 3):
        raise ValueError("image must have 2 or 3 dimensions.")

    h, w = image.shape[:2]
    step_y = max(1, h // max_sample_dim)
    step_x = max(1, w // max_sample_dim)
    sample = image[::step_y, ::step_x]

    if sample.ndim == 2 or (sample.ndim == 3 and sample.shape[2] == 1):
        gray = sample.astype(np.float32).squeeze()
        brightness = float(np.mean(gray))
        contrast = float(np.std(gray))
        chroma_spread = 0.0
        return brightness, contrast, chroma_spread

    b = sample[..., 0].astype(np.float32)
    g = sample[..., 1].astype(np.float32)
    r = sample[..., 2].astype(np.float32)

                                     
    gray = 0.114 * b + 0.587 * g + 0.299 * r
    brightness = float(np.mean(gray))
    contrast = float(np.std(gray))

                                                                                             
    diff_bg = np.abs(b - g)
    diff_gr = np.abs(g - r)
    diff_rb = np.abs(r - b)
    chroma_spread = float(np.mean(diff_bg + diff_gr + diff_rb) / 3.0)

    return brightness, contrast, chroma_spread


def evaluate_scene_quality(
    brightness: float,
    contrast: float,
    chroma_spread: float,
    viewpoint: str = "unknown",
    *,
    low_light_threshold: float = DEFAULT_LOW_LIGHT_THRESHOLD,
    very_dark_threshold: float = DEFAULT_VERY_DARK_THRESHOLD,
    low_contrast_threshold: float = DEFAULT_LOW_CONTRAST_THRESHOLD,
    ir_chroma_threshold: float = DEFAULT_IR_CHROMA_THRESHOLD,
    overexposed_threshold: float = DEFAULT_OVEREXPOSED_THRESHOLD,
) -> SceneQuality:
    """Evaluate measurable degradation indicators and compute an explicit heuristic uncertainty score."""
    if not _finite(brightness) or not _finite(contrast) or not _finite(chroma_spread):
        raise ValueError("Brightness, contrast, and chroma_spread must be finite numbers.")
    if viewpoint not in SUPPORTED_VIEWPOINTS:
        raise ValueError(f"Unsupported viewpoint {viewpoint!r}. Must be one of {SUPPORTED_VIEWPOINTS}.")

    is_very_dark = brightness < very_dark_threshold
    is_overexposed = brightness > overexposed_threshold
    is_low_light = brightness < low_light_threshold and not is_very_dark
    is_low_contrast = contrast < low_contrast_threshold

                                         
                                                                                                 
                                                                                                      
                                                                                                          
    is_achromatic = (
        chroma_spread < ir_chroma_threshold
        and not is_very_dark
        and not is_overexposed
    )
    is_monochrome = is_achromatic
    is_ir_mode = False                                                           
    is_overhead = viewpoint in ("overhead", "top_down")
    is_unverified_viewpoint = viewpoint in ("unknown", "unverified")

    flags: list[str] = []
    if is_very_dark:
        flags.append("very_dark")
        flags.append("low_light")
    elif is_low_light:
        flags.append("low_light")
    if is_low_contrast:
        flags.append("low_contrast")
    if is_achromatic:
        flags.append("achromatic")
        flags.append("monochrome")
        flags.append("ir_candidate")
    if is_overexposed:
        flags.append("overexposed")
    if is_overhead:
        flags.append("overhead_view")
    if is_unverified_viewpoint:
        flags.append("unverified_viewpoint")

                                                              
                                                                           
                                                               
    dark_penalty = 0.0
    if is_very_dark:
        dark_penalty = 0.60 + 0.40 * max(0.0, 1.0 - brightness / max(1e-3, very_dark_threshold))
    elif is_low_light:
        span = max(1e-3, low_light_threshold - very_dark_threshold)
        dark_penalty = 0.35 * max(0.0, 1.0 - (brightness - very_dark_threshold) / span)

    contrast_penalty = 0.0
    if is_low_contrast:
        contrast_penalty = 0.25 * max(0.0, 1.0 - contrast / max(1e-3, low_contrast_threshold))

    achromatic_penalty = 0.20 if is_achromatic else 0.0
    overexposure_penalty = 0.35 if is_overexposed else 0.0
    overhead_penalty = 0.45 if is_overhead else 0.0
                                                                                                             
    raw_uncertainty = dark_penalty + contrast_penalty + achromatic_penalty + overexposure_penalty + overhead_penalty
    uncertainty = min(1.0, max(0.0, raw_uncertainty))

                                                                                                       
    if is_very_dark:
        status = "very_dark"
    elif is_overexposed:
        status = "overexposed"
    elif is_overhead and (is_low_light or is_achromatic or is_low_contrast):
        status = "overhead_degraded"
    elif is_overhead:
        status = "overhead"
    elif is_achromatic and is_low_light:
        status = "achromatic_low_light"
    elif is_achromatic:
        status = "achromatic"
    elif is_low_light:
        status = "low_light"
    elif is_low_contrast:
        status = "low_contrast"
    else:
        status = "good"

                                                                                                        
    degraded = bool(is_very_dark or is_low_light or is_low_contrast or is_achromatic or is_overexposed or is_overhead)

    return SceneQuality(
        brightness=brightness,
        contrast=contrast,
        chroma_spread=chroma_spread,
        is_low_light=is_low_light or is_very_dark,
        is_very_dark=is_very_dark,
        is_low_contrast=is_low_contrast,
        is_achromatic=is_achromatic,
        is_monochrome=is_monochrome,
        is_ir_mode=is_ir_mode,
        is_overexposed=is_overexposed,
        viewpoint=viewpoint,
        uncertainty=uncertainty,
        uncertainty_flags=tuple(flags),
        status=status,
        degraded=degraded,
    )


class SceneQualityMonitor:
    """Lightweight sampled scene quality monitor for adaptive detection.

    Assesses video frames deterministically using fast subsampled pixel operations.
    Maintains explicit metadata without running unsupported viewpoint classifiers.
    """

    def __init__(
        self,
        *,
        low_light_threshold: float = DEFAULT_LOW_LIGHT_THRESHOLD,
        very_dark_threshold: float = DEFAULT_VERY_DARK_THRESHOLD,
        low_contrast_threshold: float = DEFAULT_LOW_CONTRAST_THRESHOLD,
        ir_chroma_threshold: float = DEFAULT_IR_CHROMA_THRESHOLD,
        overexposed_threshold: float = DEFAULT_OVEREXPOSED_THRESHOLD,
        viewpoint: str = "unknown",
        max_sample_dim: int = 32,
        sample_interval: float = 0.0,
    ):
        if viewpoint not in SUPPORTED_VIEWPOINTS:
            raise ValueError(f"Unsupported viewpoint {viewpoint!r}. Must be one of {SUPPORTED_VIEWPOINTS}.")
        self.low_light_threshold = float(low_light_threshold)
        self.very_dark_threshold = float(very_dark_threshold)
        self.low_contrast_threshold = float(low_contrast_threshold)
        self.ir_chroma_threshold = float(ir_chroma_threshold)
        self.overexposed_threshold = float(overexposed_threshold)
        self._viewpoint = str(viewpoint)
        self.max_sample_dim = int(max_sample_dim)
        self.sample_interval = float(sample_interval)
        self._cached_quality: SceneQuality | None = None
        self._last_evaluated_at: float | None = None

    @property
    def viewpoint(self) -> str:
        return self._viewpoint

    @viewpoint.setter
    def viewpoint(self, value: str):
        if value not in SUPPORTED_VIEWPOINTS:
            raise ValueError(f"Unsupported viewpoint {value!r}. Must be one of {SUPPORTED_VIEWPOINTS}.")
        self._viewpoint = str(value)
        self._cached_quality = None

    def reset(self):
        """Reset internal sampling cache without altering configuration."""
        self._cached_quality = None
        self._last_evaluated_at = None

    def analyze(self, image: np.ndarray, timestamp: float | None = None) -> SceneQuality:
        """Analyze frame quality with optional temporal caching if sample_interval > 0."""
        if (
            self._cached_quality is not None
            and self.sample_interval > 0.0
            and timestamp is not None
            and self._last_evaluated_at is not None
            and 0.0 <= timestamp - self._last_evaluated_at < self.sample_interval
        ):
            return self._cached_quality

        brightness, contrast, chroma_spread = sample_bgr_stats(image, self.max_sample_dim)
        quality = evaluate_scene_quality(
            brightness,
            contrast,
            chroma_spread,
            viewpoint=self._viewpoint,
            low_light_threshold=self.low_light_threshold,
            very_dark_threshold=self.very_dark_threshold,
            low_contrast_threshold=self.low_contrast_threshold,
            ir_chroma_threshold=self.ir_chroma_threshold,
            overexposed_threshold=self.overexposed_threshold,
        )
        self._cached_quality = quality
        if timestamp is not None:
            self._last_evaluated_at = timestamp
        return quality
