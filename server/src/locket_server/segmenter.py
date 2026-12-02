"""按语音停顿切分 PCM。能量 VAD,噪声底自适应。纯逻辑,不做任何 IO。"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta

from .audio import BYTES_PER_SECOND, rms


CLOCK_TOLERANCE_S = 0.001  # 数据块时间与按样本推算的时间相差不超过这个值,视为首尾相接


@dataclass(frozen=True)
class SegmenterConfig:
    frame_ms: int = 30
    silence_s: float = 0.8  # 静音超过这个时长就切段
    max_s: float = 30.0  # 单段最长
    min_speech_s: float = 0.3  # 有声部分短于这个时长的片段丢弃
    pre_roll_s: float = 0.2  # 语音开始前保留的音频,避免吞掉首字
    abs_threshold: float = 0.008  # 约 -42 dBFS,低于此一律视为静音
    noise_factor: float = 3.0  # 能量超过噪声底的倍数才算语音
    noise_alpha: float = 0.05  # 噪声底的平滑系数
    onset_frames: int = 3  # 连续多少帧有声才算语音开始,过滤咔嗒声

    @property
    def frame_bytes(self) -> int:
        return BYTES_PER_SECOND * self.frame_ms // 1000

    @property
    def frame_s(self) -> float:
        return self.frame_ms / 1000


@dataclass(frozen=True)
class AudioSegment:
    pcm: bytes
    started_at: datetime
    ended_at: datetime


class Segmenter:
    def __init__(self, cfg: SegmenterConfig | None = None) -> None:
        self.cfg = cfg or SegmenterConfig()
        self._leftover = b""
        self._noise: float | None = None
        self._pre: deque[tuple[bytes, datetime]] = deque(maxlen=self._pre_roll_frames())
        self._onset: list[tuple[bytes, datetime]] = []
        self._frames: list[bytes] = []
        self._start: datetime | None = None
        self._end: datetime | None = None
        self._voiced_s = 0.0
        self._silence_s = 0.0
        # 时钟:相邻数据块首尾相接时按样本数计时,只在时间跳变时重新对齐。
        # 这样分段的时间不受网络把音频切成多大的块影响(属性测试发现过 1 微秒的差异)。
        self._anchor: datetime | None = None
        self._anchor_byte = 0  # _anchor 对应的字节位置
        self._consumed = 0  # 已经切成帧的字节数

    def _pre_roll_frames(self) -> int:
        return max(1, round(self.cfg.pre_roll_s / self.cfg.frame_s))

    @property
    def in_speech(self) -> bool:
        return self._start is not None

    def feed(self, pcm: bytes, at: datetime) -> list[AudioSegment]:
        """输入一段 PCM 及其起始时间,返回已完成的分段。"""
        chunk_byte = self._consumed + len(self._leftover)
        if self._anchor is None or abs((at - self._time_at(chunk_byte)).total_seconds()) > CLOCK_TOLERANCE_S:
            self._anchor, self._anchor_byte = at, chunk_byte
        data = self._leftover + pcm
        size = self.cfg.frame_bytes
        out: list[AudioSegment] = []
        usable = len(data) - len(data) % size
        for i in range(0, usable, size):
            out += self._frame(data[i : i + size], self._time_at(self._consumed + i))
        self._consumed += usable
        self._leftover = data[usable:]
        return out

    def _time_at(self, byte: int) -> datetime:
        assert self._anchor is not None
        return self._anchor + timedelta(microseconds=round((byte - self._anchor_byte) * 1_000_000 / BYTES_PER_SECOND))

    def flush(self) -> list[AudioSegment]:
        """输入结束时调用,输出还没结束的分段。"""
        out = self._finish() if self.in_speech else []
        self.reset()
        return out

    def reset(self) -> None:
        """丢弃正在积累的音频,例如进入静音时。"""
        self._leftover = b""
        self._anchor = None
        self._pre.clear()
        self._onset.clear()
        self._clear_segment()

    def _clear_segment(self) -> None:
        self._frames = []
        self._start = None
        self._end = None
        self._voiced_s = 0.0
        self._silence_s = 0.0

    def _is_voiced(self, frame: bytes) -> bool:
        # 噪声底只在非语音帧上更新。持续的大噪声会被当成语音送去识别,
        # 由 ASR 的无语音判断过滤掉;这里只负责低成本地挡住安静时段。
        energy = rms(frame)
        floor = self._noise if self._noise is not None else self.cfg.abs_threshold / self.cfg.noise_factor
        voiced = energy >= self.cfg.abs_threshold and energy >= floor * self.cfg.noise_factor
        if not voiced:
            a = self.cfg.noise_alpha
            self._noise = energy if self._noise is None else (1 - a) * self._noise + a * energy
        return voiced

    def _frame(self, frame: bytes, at: datetime) -> list[AudioSegment]:
        voiced = self._is_voiced(frame)
        if not self.in_speech:
            return self._idle_frame(frame, at, voiced)
        return self._speech_frame(frame, at, voiced)

    def _idle_frame(self, frame: bytes, at: datetime, voiced: bool) -> list[AudioSegment]:
        if not voiced:
            self._pre.extend(self._onset)
            self._onset.clear()
            self._pre.append((frame, at))
            return []
        self._onset.append((frame, at))
        if len(self._onset) < self.cfg.onset_frames:
            return []
        lead = list(self._pre) + self._onset
        self._start = lead[0][1]
        self._frames = [f for f, _ in lead]
        self._end = at + timedelta(seconds=self.cfg.frame_s)
        self._voiced_s = len(self._onset) * self.cfg.frame_s
        self._pre.clear()
        self._onset.clear()
        return []

    def _speech_frame(self, frame: bytes, at: datetime, voiced: bool) -> list[AudioSegment]:
        self._frames.append(frame)
        self._end = at + timedelta(seconds=self.cfg.frame_s)
        if voiced:
            self._voiced_s += self.cfg.frame_s
            self._silence_s = 0.0
        else:
            self._silence_s += self.cfg.frame_s
        if self._silence_s >= self.cfg.silence_s:
            out = self._finish()
            self._clear_segment()
            return out
        if len(self._frames) * self.cfg.frame_s >= self.cfg.max_s - 1e-9:
            out = self._finish()
            end = self._end
            self._clear_segment()
            # 长段切开后继续处于语音中,下一段从下一帧开始
            self._start = end
            self._end = end
            return out
        return []

    def _finish(self) -> list[AudioSegment]:
        if self._start is None or self._end is None or not self._frames:
            return []
        if self._voiced_s < self.cfg.min_speech_s:
            return []
        return [AudioSegment(b"".join(self._frames), self._start, self._end)]
