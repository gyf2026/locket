"""Opus 编解码(基于 PyAV 自带的 libopus)。小智设备上传 16kHz、60ms 帧,下发 TTS 用 24kHz、60ms 帧。"""

from __future__ import annotations

import numpy as np

from .audio import SAMPLE_RATE

TTS_RATE = 24000
FRAME_MS = 60


class OpusDecoder:
    """把一个个原始 Opus 包解码成 16kHz 单声道 16 位 PCM。libopus 解码输出 48kHz,这里重采样。"""

    def __init__(self, input_rate: int = SAMPLE_RATE) -> None:
        import av

        self._av = av
        self._ctx = av.CodecContext.create("libopus", "r")
        self._ctx.sample_rate = input_rate
        self._ctx.layout = "mono"
        self._resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)

    def decode(self, packet: bytes) -> bytes:
        if not packet:
            return b""
        try:
            frames = self._ctx.decode(self._av.Packet(packet))
        except self._av.error.InvalidDataError:
            return b""  # 坏包丢掉,不影响后续
        out: list[bytes] = []
        for frame in frames:
            for f in self._resampler.resample(frame):
                out.append(f.to_ndarray().astype("<i2").tobytes())
        return b"".join(out)


def resample(samples: np.ndarray, from_rate: int, to_rate: int) -> np.ndarray:
    """float32 单声道重采样。"""
    if from_rate == to_rate or samples.size == 0:
        return samples.astype(np.float32)
    import av

    frame = av.AudioFrame.from_ndarray(samples.astype(np.float32).reshape(1, -1), format="flt", layout="mono")
    frame.sample_rate = from_rate
    resampler = av.AudioResampler(format="flt", layout="mono", rate=to_rate)
    parts = [f.to_ndarray().reshape(-1) for f in resampler.resample(frame)]
    parts += [f.to_ndarray().reshape(-1) for f in resampler.resample(None)]
    return np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)


def encode_opus(samples: np.ndarray, sample_rate: int, rate: int = TTS_RATE, frame_ms: int = FRAME_MS) -> list[bytes]:
    """float32 音频 -> 原始 Opus 包列表(每包 frame_ms 毫秒),末尾不足一帧时补静音。"""
    import av

    pcm = resample(np.asarray(samples, dtype=np.float32), sample_rate, rate)
    n = rate * frame_ms // 1000
    if pcm.size % n:
        pcm = np.concatenate([pcm, np.zeros(n - pcm.size % n, dtype=np.float32)])
    pcm16 = (np.clip(pcm, -1.0, 1.0) * 32767).astype("<i2")
    ctx = av.CodecContext.create("libopus", "w")
    ctx.sample_rate = rate
    ctx.layout = "mono"
    ctx.format = "s16"
    ctx.bit_rate = 32000
    ctx.options = {"frame_duration": str(frame_ms), "application": "voip"}
    ctx.open()
    packets: list[bytes] = []
    for i in range(0, pcm16.size, n):
        frame = av.AudioFrame.from_ndarray(pcm16[i : i + n].reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate = rate
        frame.pts = i
        packets += [bytes(p) for p in ctx.encode(frame)]
    packets += [bytes(p) for p in ctx.encode(None)]
    return packets
