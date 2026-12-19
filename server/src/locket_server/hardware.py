"""Lightweight, on-demand host hardware probe for local ASR adaptation."""

from __future__ import annotations

import ctypes
import os
import platform
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .asr_models import ModelInfo

_CACHE: dict[str, Any] | None = None


def _detect_ram_gb() -> float:
    try:
        if sys.platform == "linux":
            pages = os.sysconf("SC_PHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            return round((pages * page_size) / (1024**3), 1)
        if sys.platform == "darwin":
            out = subprocess.check_output(
                ["sysctl", "-n", "hw.memsize"], timeout=1.5, text=True, stderr=subprocess.DEVNULL
            )
            return round(int(out.strip()) / (1024**3), 1)
        if sys.platform == "win32":
            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MemoryStatusEx()
            stat.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
                return round(stat.ullTotalPhys / (1024**3), 1)
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return 0.0
    return 0.0


def _detect_nvidia_gpu() -> tuple[str, float]:
    nvsmi = shutil.which("nvidia-smi")
    if not nvsmi:
        return "", 0.0
    try:
        out = subprocess.check_output(
            [nvsmi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            timeout=1.5,
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return "", 0.0
    best_name, best_mb = "", 0.0
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 2:
            try:
                mb = float(parts[1])
            except ValueError:
                continue
            if mb >= best_mb:
                best_name, best_mb = parts[0], mb
    return best_name, round(best_mb / 1024.0, 1) if best_mb > 0 else 0.0


def _detect_ctranslate2_cuda() -> bool:
    try:
        import ctranslate2

        return int(ctranslate2.get_cuda_device_count()) > 0
    except Exception:  # noqa: BLE001 - optional dependency or missing CUDA runtime
        return False


def _detect_ort_providers() -> list[str]:
    try:
        import onnxruntime as ort

        return [str(p) for p in ort.get_available_providers()]
    except Exception:  # noqa: BLE001 - optional dependency
        return []


def detect_hardware(*, refresh: bool = False) -> dict[str, Any]:
    """Probe CPU, RAM, and GPU acceleration capabilities once on demand."""
    global _CACHE
    if _CACHE is not None and not refresh:
        return dict(_CACHE)
    arch = platform.machine()
    apple_silicon = sys.platform == "darwin" and arch.lower() in {"arm64", "aarch64"}
    ctranslate2_cuda = _detect_ctranslate2_cuda()
    ort_providers = _detect_ort_providers()
    ort_cuda = "CUDAExecutionProvider" in ort_providers
    gpu_name, gpu_vram_gb = _detect_nvidia_gpu()
    if not gpu_name and apple_silicon:
        gpu_name, gpu_vram_gb = "Apple Silicon", 0.0
    info: dict[str, Any] = {
        "platform": sys.platform,
        "arch": arch,
        "cpu_cores": os.cpu_count() or 1,
        "ram_gb": _detect_ram_gb(),
        "apple_silicon": apple_silicon,
        "ctranslate2_cuda": ctranslate2_cuda,
        "ort_providers": ort_providers,
        "ort_cuda": ort_cuda,
        "gpu_name": gpu_name,
        "gpu_vram_gb": gpu_vram_gb,
        "cuda_available": bool(ctranslate2_cuda or ort_cuda),
    }
    _CACHE = info
    return dict(info)


def recommended_cpu_threads(hw: dict[str, Any] | None = None) -> int:
    data = hw if hw is not None else detect_hardware()
    cores = int(data.get("cpu_cores") or 2)
    return min(4, max(1, cores // 2))


def evaluate_asr_fit(info: ModelInfo, hw: dict[str, Any]) -> dict[str, Any]:
    """Evaluate how well a local ASR model fits the current host hardware."""
    ram_gb = float(hw.get("ram_gb") or 0.0)
    gpu_name = str(hw.get("gpu_name") or "")
    gpu_vram_gb = float(hw.get("gpu_vram_gb") or 0.0)
    runtime_cuda = bool(hw.get("ort_cuda") if info.runtime == "sherpa" else hw.get("ctranslate2_cuda"))
    any_cuda = bool(hw.get("cuda_available"))

    if info.gpu_recommended:
        if runtime_cuda and (gpu_vram_gb == 0 or gpu_vram_gb >= info.recommended_vram_gb):
            label = f"{gpu_name} ({gpu_vram_gb:g} GB)" if gpu_name and gpu_vram_gb else (gpu_name or "CUDA GPU")
            return {
                "fit": "good",
                "target_device": "cuda",
                "notice": f"已检测到 {label}，启用时将自动使用 CUDA 加速。",
            }
        if runtime_cuda and 0 < gpu_vram_gb < info.recommended_vram_gb:
            return {
                "fit": "slow",
                "target_device": "cuda",
                "notice": (
                    f"检测到 {gpu_name or 'GPU'} 显存约 {gpu_vram_gb:g} GB（推荐 ≥ {info.recommended_vram_gb} GB），"
                    "将自动降精度（int8_float16）或在显存不足时回退 CPU。"
                ),
            }
        if 0 < ram_gb < info.min_ram_gb:
            return {
                "fit": "heavy",
                "target_device": "cpu",
                "notice": (
                    f"未检测到可用 CUDA GPU，且系统内存约 {ram_gb:g} GB（低于建议 {info.min_ram_gb} GB），"
                    "纯 CPU 运行可能较慢或内存吃紧。"
                ),
            }
        return {
            "fit": "slow",
            "target_device": "cpu",
            "notice": "未检测到可用 CUDA GPU，启用时将自动回退 CPU 推理（速度较慢，建议优先使用推荐模型）。",
        }

    target_device = "cuda" if runtime_cuda or (info.runtime == "whisper" and any_cuda and bool(hw.get("ctranslate2_cuda"))) else "cpu"
    if 0 < ram_gb < info.min_ram_gb:
        return {
            "fit": "slow",
            "target_device": target_device,
            "notice": f"系统内存约 {ram_gb:g} GB（低于建议 {info.min_ram_gb} GB），运行可能偏慢。",
        }
    if target_device == "cuda":
        label = f"{gpu_name} ({gpu_vram_gb:g} GB)" if gpu_name and gpu_vram_gb else (gpu_name or "CUDA GPU")
        return {
            "fit": "good",
            "target_device": "cuda",
            "notice": f"已检测到 {label}，启用时将自动使用 CUDA 加速。",
        }
    return {
        "fit": "good",
        "target_device": "cpu",
        "notice": "当前主机 CPU 可流畅运行。",
    }
