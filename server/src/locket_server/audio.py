"""PCM 音频工具。全项目统一使用 16kHz、16bit、单声道小端 PCM。"""

from __future__ import annotations

import io
import wave
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16000
SAMPLE_WIDTH = 2  # 字节
BYTES_PER_SECOND = SAMPLE_RATE * SAMPLE_WIDTH


def duration_s(pcm: bytes, sample_rate: int = SAMPLE_RATE) -> float:
    return len(pcm) / (sample_rate * SAMPLE_WIDTH)


def to_float32(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0


def from_float32(samples: np.ndarray) -> bytes:
    clipped = np.clip(samples, -1.0, 1.0)
    return (clipped * 32767.0).astype("<i2").tobytes()


def rms(pcm: bytes) -> float:
    """均方根能量,范围 0 到 1。"""
    if len(pcm) < SAMPLE_WIDTH:
        return 0.0
    samples = to_float32(pcm[: len(pcm) - len(pcm) % SAMPLE_WIDTH])
    return float(np.sqrt(np.mean(samples * samples)))


def wav_bytes(pcm: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(SAMPLE_WIDTH)
        w.setframerate(sample_rate)
        w.writeframes(pcm)
    return buf.getvalue()


def write_wav(path: Path, pcm: bytes, sample_rate: int = SAMPLE_RATE) -> None:
    path.write_bytes(wav_bytes(pcm, sample_rate))
