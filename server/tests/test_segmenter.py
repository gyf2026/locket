from datetime import UTC, datetime, timedelta

import numpy as np

from locket_server.audio import SAMPLE_RATE, duration_s, from_float32
from locket_server.segmenter import Segmenter, SegmenterConfig

T0 = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)


def silence(seconds: float) -> bytes:
    rng = np.random.default_rng(0)
    return from_float32(rng.normal(0, 0.001, int(SAMPLE_RATE * seconds)))


def speech(seconds: float) -> bytes:
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    return from_float32(0.2 * np.sin(2 * np.pi * 220 * t))


def feed_all(seg: Segmenter, pcm: bytes, start: datetime, chunk_s: float = 0.1) -> list:
    out = []
    step = int(SAMPLE_RATE * chunk_s) * 2
    for i in range(0, len(pcm), step):
        out += seg.feed(pcm[i : i + step], start + timedelta(seconds=i / 2 / SAMPLE_RATE))
    return out


def test_splits_on_pause() -> None:
    seg = Segmenter()
    audio = silence(1) + speech(2) + silence(1.5) + speech(1) + silence(1.5)
    out = feed_all(seg, audio, T0)
    assert len(out) == 2
    first, second = out
    # 起点包含少量前置缓冲,大约在 1 秒处
    assert abs((first.started_at - T0).total_seconds() - 1.0) < 0.35
    assert 2.0 <= duration_s(first.pcm) <= 3.2
    assert abs((second.started_at - T0).total_seconds() - 4.5) < 0.35


def test_short_pause_does_not_split() -> None:
    seg = Segmenter()
    out = feed_all(seg, speech(1) + silence(0.4) + speech(1) + silence(1.2), T0)
    assert len(out) == 1


def test_max_length_forces_split() -> None:
    seg = Segmenter(SegmenterConfig(max_s=5))
    out = feed_all(seg, speech(12) + silence(1.5), T0)
    assert len(out) == 3
    assert all(duration_s(s.pcm) <= 5.05 for s in out)


def test_silence_only_produces_nothing() -> None:
    seg = Segmenter()
    assert feed_all(seg, silence(5), T0) == []
    assert seg.flush() == []


def test_too_short_blip_dropped() -> None:
    seg = Segmenter()
    assert feed_all(seg, silence(1) + speech(0.1) + silence(1.5), T0) == []


def test_flush_emits_pending_speech() -> None:
    seg = Segmenter()
    assert feed_all(seg, speech(1.5), T0) == []
    out = seg.flush()
    assert len(out) == 1 and out[0].ended_at > out[0].started_at


def test_reset_discards_pending() -> None:
    seg = Segmenter()
    feed_all(seg, speech(1.5), T0)
    seg.reset()
    assert seg.flush() == []


def test_handles_odd_chunk_sizes() -> None:
    seg = Segmenter()
    audio = speech(1) + silence(1.5)
    out = []
    pos = 0
    for size in [1, 333, 7, 4096] * 200:
        if pos >= len(audio):
            break
        out += seg.feed(audio[pos : pos + size], T0 + timedelta(seconds=pos / 2 / SAMPLE_RATE))
        pos += size
    assert len(out) == 1


def test_quiet_background_ignored_speech_detected() -> None:
    rng = np.random.default_rng(1)
    hum = from_float32(rng.normal(0, 0.005, SAMPLE_RATE * 4))
    seg = Segmenter()
    assert feed_all(seg, hum, T0) == []
    out = feed_all(seg, speech(1) + hum, T0 + timedelta(seconds=4))
    assert len(out) == 1
