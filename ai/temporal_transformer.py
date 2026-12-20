"""Temporal skeleton transformer: 3-layer pre-norm encoder over skeleton windows.

Advisory signal only. Given a normalized per-track skeleton window (32 frames,
17 COCO keypoints, (x, y, confidence) each, bbox-relative coordinates) the model
outputs action probabilities — ``falling`` / ``fallen`` / ``standing``. The fall
FSM keeps decision authority; `ai.temporal_gate` fuses these probabilities with
FSM geometry as a gatekeeper.

Two halves live here:

* ``SkeletonHistory`` — a pure-Python per-track ring buffer (stdlib only, safe
  to run inside the engine for every frame of every track).
* ``SkeletonTransformer`` — the numpy forward pass. numpy is imported lazily so
  the history buffer stays usable in dependency-free deployments; constructing
  the classifier without numpy raises a clear RuntimeError and the caller is
  expected to treat the transformer as unavailable (the FSM never depends on it).

The weight layout mirrors ``torch.nn`` names (``layers.i.self_attn.in_proj_weight``
...) so a torch training script can export its state_dict into the checkpoint
format without renaming. GELU uses the tanh approximation, matching
``torch.nn.functional.gelu(approximate="tanh")`` used at training time.
"""

import math
from collections import deque

from ai.geometry_constants import LYING_ASPECT, TRANSFORMER_UPRIGHT_ASPECT

try:
    import numpy as np
except ImportError:                                            
    np = None

SEQUENCE_LENGTH = 32
KEYPOINT_COUNT = 17
FEATURES = KEYPOINT_COUNT * 3
LABELS = ("falling", "fallen", "standing")
                                                                             
                                                                                
_LYING_ASPECT = LYING_ASPECT
_UPRIGHT_ASPECT = TRANSFORMER_UPRIGHT_ASPECT
_HORIZONTAL_WINDOW = 5


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def normalize_skeleton(keypoints, xyxy):
    """Normalize COCO17 keypoints to bbox-relative coordinates plus confidence.

    Returns a flat tuple of 51 floats. Coordinates land in ``[-0.5, 0.5]``
    relative to the box, so the model is resolution- and position-invariant.
    Degenerate boxes are clamped like everywhere else in this codebase: a
    one-pixel-high box must not divide by zero.
    """
    if len(keypoints) != KEYPOINT_COUNT:
        raise ValueError(f"expected {KEYPOINT_COUNT} keypoints, got {len(keypoints)}.")
    x1, y1, x2, y2 = (float(v) for v in xyxy)
    width = max(abs(x2 - x1), 1.0)
    height = max(abs(y2 - y1), 1.0)
    row = []
    for point in keypoints:
        if len(point) != 3:
            raise ValueError("each keypoint must be an (x, y, confidence) triple.")
        x, y, confidence = (float(v) for v in point)
        if not (_finite(x) and _finite(y) and _finite(confidence)):
            raise ValueError("keypoints must be finite.")
        row.append((x - x1) / width - 0.5)
        row.append((y - y1) / height - 0.5)
        row.append(confidence)
    return tuple(row)


class SkeletonHistory:
    """Per-track ring buffer of normalized skeletons plus coarse motion stats.

    ``maxlen`` frames are kept per track ID; ``sequence`` right-pads short
    histories so a track observed for only a few frames can still be scored —
    the transformer's padding mask removes the synthetic rows from attention
    and pooling.
    """

    def __init__(self, sequence_length: int = SEQUENCE_LENGTH):
        if type(sequence_length) is not int or sequence_length <= 0:
            raise ValueError("sequence_length must be a positive integer.")
        self.sequence_length = sequence_length
        self._items: dict[int, deque] = {}
        self._centers: dict[int, deque] = {}
        self._heights: dict[int, deque] = {}
        self._aspects: dict[int, deque] = {}

    def observe(self, track_id, keypoints, xyxy):
        """Fold one observed frame of a tracked person into the buffer."""
        if not isinstance(track_id, int) or isinstance(track_id, bool):
            raise ValueError("track_id must be an integer.")
        x1, y1, x2, y2 = (float(v) for v in xyxy)
        width, height = max(abs(x2 - x1), 1.0), max(abs(y2 - y1), 1.0)
        row = normalize_skeleton(keypoints, xyxy)
        self._items.setdefault(track_id, deque(maxlen=self.sequence_length)).append(row)
        self._centers.setdefault(track_id, deque(maxlen=self.sequence_length)).append(
            ((x1 + x2) / 2.0, (y1 + y2) / 2.0))
        self._heights.setdefault(track_id, deque(maxlen=self.sequence_length)).append(height)
        self._aspects.setdefault(track_id, deque(maxlen=self.sequence_length)).append(width / height)

    def sequence(self, track_id):
        """Return ``(window, valid)``: a padded (T, 51) window and its real length.

        Padded rows are zeros; ``valid`` is the number of real frames. Raises
        KeyError for an unknown track so callers never score a ghost.
        """
        items = self._items[track_id]
        window = [list(row) for row in items]
        valid = len(window)
        if valid > self.sequence_length:
            window = window[-self.sequence_length:]
            valid = self.sequence_length
        while len(window) < self.sequence_length:
            window.append([0.0] * FEATURES)
        return window, valid

    def motion(self, track_id):
        """Mean center displacement over recent frames, in body heights.

        Resolution-independent speed estimate: a person sliding one body height
        per frame reads ``1.0`` whether the camera sees them at 100 or 400 px.
        """
        centers, heights = self._centers.get(track_id), self._heights.get(track_id)
        if not centers or len(centers) < 2:
            return 0.0
        distances = [math.dist(previous, current) / max((hp + hc) / 2.0, 1.0)
                     for previous, current, hp, hc in zip(centers, list(centers)[1:],
                                                          heights, list(heights)[1:])]
        recent = distances[-8:]
        return sum(recent) / len(recent)

    def sudden_horizontal_transition(self, track_id):
        """True when the body flipped from upright to lying within the window."""
        aspects = self._aspects.get(track_id)
        if not aspects or len(aspects) < 2:
            return False
        aspects = list(aspects)
        if aspects[-1] <= _LYING_ASPECT:
            return False
        return any(value < _UPRIGHT_ASPECT for value in aspects[-_HORIZONTAL_WINDOW:-1])

    def prune(self, active_ids):
        """Drop buffers of tracks the engine no longer tracks."""
        active = set(active_ids)
        for mapping in (self._items, self._centers, self._heights, self._aspects):
            for track_id in [key for key in mapping if key not in active]:
                del mapping[track_id]

    def forget(self, track_id):
        """Drop one track's buffers (identity continuity was broken)."""
        for mapping in (self._items, self._centers, self._heights, self._aspects):
            mapping.pop(track_id, None)


def _require_numpy():
    if np is None:
        raise RuntimeError(
            "the temporal transformer requires numpy; "
            "treat the transformer as unavailable and let the FSM decide alone.")
    return np


def _gelu(x):
                                                                                   
    return 0.5 * x * (1.0 + np.tanh(math.sqrt(2.0 / math.pi) * (x + 0.044715 * x ** 3)))


def _layer_norm(x, weight, bias, eps=1e-5):
    mean = x.mean(axis=-1, keepdims=True)
    centered = x - mean
    variance = (centered ** 2).mean(axis=-1, keepdims=True)
    return centered / np.sqrt(variance + eps) * weight + bias


def _softmax(x, axis=-1):
    shifted = x - x.max(axis=axis, keepdims=True)
    exponent = np.exp(shifted)
    return exponent / exponent.sum(axis=axis, keepdims=True)


class SkeletonTransformer:
    """Numpy forward pass of the 3-layer pre-norm skeleton encoder."""

    def __init__(self, checkpoint_path, labels=None):
        np = _require_numpy()
        with np.load(checkpoint_path, allow_pickle=False) as data:
            self.labels = tuple(str(v) for v in data["labels"])
            self.sequence_length = int(data["sequence_length"])
            self.input_dim = int(data["input_dim"])
            self._weights = {key: np.asarray(data[key], dtype=np.float64)
                             for key in data.files if key not in
                             ("labels", "sequence_length", "input_dim")}
        if labels is not None and tuple(labels) != self.labels:
            raise ValueError(
                f"checkpoint labels {self.labels!r} do not match expected {tuple(labels)!r}.")
        if self.input_dim != FEATURES:
            raise ValueError(f"checkpoint input_dim {self.input_dim} != {FEATURES}.")
        if self.sequence_length <= 0:
            raise ValueError("checkpoint sequence_length must be positive.")
        for key in ("projection.weight", "position", "final_norm.weight", "head.weight"):
            if key not in self._weights:
                raise ValueError(f"checkpoint is missing {key}.")

    def _layer(self, index):
        prefix = f"layers.{index}."
        weights = self._weights
        missing = [key for key in (f"{prefix}norm1.weight", f"{prefix}norm1.bias",
                                   f"{prefix}self_attn.in_proj_weight",
                                   f"{prefix}self_attn.in_proj_bias",
                                   f"{prefix}self_attn.out_proj.weight",
                                   f"{prefix}self_attn.out_proj.bias",
                                   f"{prefix}norm2.weight", f"{prefix}norm2.bias",
                                   f"{prefix}linear1.weight", f"{prefix}linear1.bias",
                                   f"{prefix}linear2.weight", f"{prefix}linear2.bias")
                   if key not in weights]
        if missing:
            raise ValueError(f"checkpoint layer {index} is missing {missing[0]}.")
        return weights

    def _attention(self, x, weights, prefix, pad_mask):
        dim = x.shape[-1]
        heads = int(weights.get("heads", np.array(4)))
        if dim % heads:
            raise ValueError("model_dim must be divisible by the head count.")
        head_dim = dim // heads
        in_proj = weights[f"{prefix}self_attn.in_proj_weight"]
        in_bias = weights[f"{prefix}self_attn.in_proj_bias"]
        q = x @ in_proj[:dim].T + in_bias[:dim]
        k = x @ in_proj[dim:2 * dim].T + in_bias[dim:2 * dim]
        v = x @ in_proj[2 * dim:].T + in_bias[2 * dim:]

        def split(tensor):
            return tensor.reshape(tensor.shape[0], heads, head_dim).transpose(1, 0, 2)

        q, k, v = split(q), split(k), split(v)
        scores = q @ k.transpose(0, 2, 1) / math.sqrt(head_dim)
        if pad_mask is not None:
                                                                     
            scores[:, :, pad_mask] = -np.inf
        context = _softmax(scores, axis=-1) @ v
        context = context.transpose(1, 0, 2).reshape(x.shape[0], dim)
        out_w = weights[f"{prefix}self_attn.out_proj.weight"]
        out_b = weights[f"{prefix}self_attn.out_proj.bias"]
        return context @ out_w.T + out_b

    def _encode(self, window, valid):
        np = _require_numpy()
        inputs = np.asarray(window, dtype=np.float64)
        if inputs.shape != (self.sequence_length, self.input_dim):
            raise ValueError(
                f"window must have shape ({self.sequence_length}, {self.input_dim}).")
        if not 1 <= valid <= self.sequence_length:
            raise ValueError("valid must be within [1, sequence_length].")
        pad_mask = np.zeros(self.sequence_length, dtype=bool)
        pad_mask[valid:] = True
        weights = self._weights
        hidden = inputs @ weights["projection.weight"].T + weights["projection.bias"]
        hidden = hidden + weights["position"][:self.sequence_length]
        layers = weights.get("layers", np.array(3))
        for index in range(int(layers)):
            prefix = f"layers.{index}."
            layer = self._layer(index)
            attended = self._attention(
                _layer_norm(hidden, layer[f"{prefix}norm1.weight"], layer[f"{prefix}norm1.bias"]),
                weights, prefix, pad_mask)
            hidden = hidden + attended
            normalized = _layer_norm(hidden, layer[f"{prefix}norm2.weight"],
                                     layer[f"{prefix}norm2.bias"])
            fed = _gelu(normalized @ layer[f"{prefix}linear1.weight"].T
                        + layer[f"{prefix}linear1.bias"])
            hidden = hidden + fed @ layer[f"{prefix}linear2.weight"].T \
                + layer[f"{prefix}linear2.bias"]
        valid_rows = hidden[~pad_mask]
        pooled = valid_rows.mean(axis=0)
        pooled = _layer_norm(pooled, weights["final_norm.weight"], weights["final_norm.bias"])
        return weights["head.weight"] @ pooled + weights["head.bias"]

    def predict_window(self, window, valid):
        """Action probabilities for one padded window of ``valid`` real frames."""
        logits = self._encode(window, valid)
        np = _require_numpy()
        values = _softmax(logits)
        return {label: float(value) for label, value in zip(self.labels, values)}

    def predict(self, history, track_id):
        """Score a track straight from its ``SkeletonHistory`` buffer."""
        window, valid = history.sequence(track_id)
        return self.predict_window(window, valid)


def save_checkpoint(path, weights, labels=LABELS, sequence_length=SEQUENCE_LENGTH,
                    input_dim=FEATURES, layers=3, heads=4):
    """Write a training-produced weight dict into the inference checkpoint format.

    Float arrays are stored as float16 — the ~150k-parameter model lands under
    the ~300 KB budget while inference upcasts to float64 for stability.
    """
    np = _require_numpy()
    payload = {"labels": np.array(tuple(labels)),
               "sequence_length": np.array(int(sequence_length)),
               "input_dim": np.array(int(input_dim)),
               "layers": np.array(int(layers)),
               "heads": np.array(int(heads))}
    for key, value in weights.items():
        payload[key] = np.asarray(value, dtype=np.float64).astype(np.float16)
    np.savez_compressed(path, **payload)
