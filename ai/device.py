"""Resolve AI compute devices: OpenVINO (CPU/GPU/NPU) and ONNX Runtime providers.

This module centralises device selection for the local fall-detection pipeline.
The application default is ``cpu`` (``main.py --ai-device cpu``) so that, with no
flag, every backend compiles, lists providers and places tensors exactly as
before; benchmark numbers stay comparable across machines and to the recordings
in ``docs/ensemble-openvino.md``.

``resolve_device`` maps a user request -- ``"auto"``, ``"cpu"``, ``"gpu"`` or
``"npu"`` (case-insensitive) -- onto a concrete, OpenVINO-style device name
(``"CPU"``, ``"GPU"``, ``"NPU"``):

* ``"auto"`` prefers OpenVINO ``"GPU"``, then ``"NPU"``, then ``"CPU"``.
* ``"cpu"`` always returns ``"CPU"``.
* ``"gpu"`` / ``"npu"`` return the matching name when the installed runtimes
  advertise it, otherwise they fall back to ``"CPU"``.

It NEVER raises because hardware is missing: an unavailable request prints a
short note and resolves to ``"CPU"``. It never invents CUDA/DirectML support the
installed runtime does not advertise: GPU availability is decided from BOTH the
OpenVINO ``Core().available_devices`` list AND the ONNX Runtime execution
providers (``onnx_providers()``), checking ``CUDAExecutionProvider`` and
``DmlExecutionProvider``.

Probe results (OpenVINO devices, ONNX providers) are cached once per process.

HONESTY NOTE: GPU/NPU INT8 calibration and numerical parity for the exported
OpenVINO/ONNX bundles have NOT been measured in this repository. Selecting a
GPU/NPU device changes where inference runs, not whether the model was exported
or calibrated for it -- treat GPU/NPU results as unverified until benchmarked
the way ``docs/ensemble-openvino.md`` records the CPU numbers.
"""

from __future__ import annotations

import functools

_VALID_REQUESTS = frozenset({"auto", "cpu", "gpu", "npu"})
                                                                              
_GPU_PROVIDERS = ("CUDAExecutionProvider", "DmlExecutionProvider")


@functools.lru_cache(maxsize=1)
def _openvino_devices() -> tuple[str, ...]:
    """OpenVINO available device names; empty tuple when OpenVINO is missing."""
    try:
        import openvino as ov

        return tuple(str(name) for name in ov.Core().available_devices)
    except Exception:
        return ()


@functools.lru_cache(maxsize=1)
def onnx_providers() -> tuple[str, ...]:
    """Execution providers advertised by the installed ONNX Runtime.

    Returns an empty tuple when ONNX Runtime is not installed, so callers can
    treat ``"CUDAExecutionProvider" in onnx_providers()`` as an honest check.
    """
    try:
        import onnxruntime as ort

        return tuple(str(name) for name in ort.get_available_providers())
    except Exception:
        return ()


def _has_device(devices: tuple[str, ...], prefix: str) -> bool:
    """Match a canonical device against enumerated names such as ``GPU.0``."""
    return any(name == prefix or name.split(".")[0] == prefix for name in devices)


def _gpu_available() -> bool:
    """A GPU is usable only when a real runtime advertises one."""
    return _has_device(_openvino_devices(), "GPU") or bool(
        set(_GPU_PROVIDERS) & set(onnx_providers())
    )


def resolve_device(request: str | None = None) -> str:
    """Resolve a device request to an OpenVINO-style device name.

    ``None`` is treated as ``"auto"``. Invalid requests raise ``ValueError``;
    unavailable-but-valid requests fall back to ``"CPU"`` without raising.
    """
    if request is None:
        request = "auto"
    if not isinstance(request, str):
        raise ValueError("AI device request must be a string.")
    text = request.strip().lower()
    if text not in _VALID_REQUESTS:
        raise ValueError(f"Không hỗ trợ thiết bị AI: {request!r}.")

    if text == "cpu":
        return "CPU"
    if text == "auto":
        if _gpu_available():
            return "GPU"
        if _has_device(_openvino_devices(), "NPU"):
            return "NPU"
        return "CPU"
    if text == "gpu":
        if _gpu_available():
            return "GPU"
        print("[ai-device] GPU không khả dụng trên runtime hiện tại; dùng CPU.")
        return "CPU"
                   
    if _has_device(_openvino_devices(), "NPU"):
        return "NPU"
    print("[ai-device] NPU không khả dụng trên runtime hiện tại; dùng CPU.")
    return "CPU"


def openvino_target(available_devices, request: str | None = None) -> str:
    """Concrete OpenVINO target for ``request``; guards a GPU-only resolution.

    ``resolve_device`` may report ``"GPU"`` because an ONNX Runtime provider
    (CUDA/DirectML) exists even when OpenVINO itself has no GPU. This helper
    re-checks the OpenVINO device list actually handed to ``compile_model`` and
    degrades to ``"CPU"`` (with a note) instead of letting OpenVINO raise.
    """
    resolved = resolve_device(request)
    if resolved == "CPU":
        return "CPU"
    if _has_device(tuple(str(name) for name in available_devices), resolved):
        return resolved
    print(f"[ai-device] {resolved} không có trong OpenVINO; dùng CPU.")
    return "CPU"


def torch_device(request: str | None = None) -> str:
    """Map a request onto a torch device string (``"cpu"`` or ``"cuda"``).

    Torch only understands ``"cpu"``/``"cuda"``; the OpenVINO names
    (``"GPU"``/``"NPU"``) and ``"auto"`` do NOT apply. Anything other than an
    explicit ``"cuda"`` stays on ``"cpu"`` (with a note), and ``"cuda"`` is
    honoured only when the installed torch advertises CUDA.
    """
    if request is None or (isinstance(request, str) and request.strip().lower() in ("", "cpu")):
        return "cpu"
    if not isinstance(request, str):
        raise ValueError("AI device request must be a string.")
    text = request.strip().lower()
    if text == "cuda":
        try:
            import torch

            if torch.cuda.is_available():
                return "cuda"
        except Exception:
            pass
        print("[ai-device] CUDA không khả dụng cho torch; dùng CPU.")
        return "cpu"
    print(f"[ai-device] Yêu cầu {request!r} không áp dụng cho torch; dùng CPU.")
    return "cpu"
