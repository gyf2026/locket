"""30-second durable upload audio coalescing and richer continuation merge context."""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from locket_server.asr import FakeASR, Transcript
from locket_server.audio import BYTES_PER_SECOND, SAMPLE_RATE, SAMPLE_WIDTH, duration_s
from locket_server.ingest import Ingest, _stitch_pcm_clips, load_pcm
from locket_server.llm import FakeChatClient
from locket_server.store import Store
from locket_server.summarize import Summarizer

T0 = datetime(2026, 12, 20, 10, 0, 0, tzinfo=UTC)
SH = ZoneInfo("Asia/Shanghai")


def _tone(seconds: float, value: int) -> bytes:
    n = int(round(seconds * SAMPLE_RATE))
    return np.full(n, value, dtype="<i2").tobytes()


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "locket.sqlite3", tmp_path / "audio")
    yield s
    s.close()


def test_stitch_pcm_clips_trims_overlap_and_pads_gaps() -> None:
    c1 = (T0, T0 + timedelta(seconds=10.0), _tone(10.0, 100))
    c2 = (T0 + timedelta(seconds=9.8), T0 + timedelta(seconds=19.8), _tone(10.0, 200))
    c3 = (T0 + timedelta(seconds=20.3), T0 + timedelta(seconds=30.3), _tone(10.0, 300))
    start, end, pcm = _stitch_pcm_clips([c1, c2, c3])
    assert start == T0
    assert abs((end - start).total_seconds() - 30.3) < 0.001
    assert len(pcm) % SAMPLE_WIDTH == 0
    arr = np.frombuffer(pcm, dtype="<i2")
    assert arr[0] == 100
    assert arr[int(10.2 * SAMPLE_RATE)] == 200
    assert arr[int(20.0 * SAMPLE_RATE)] == 0  # silence pad for 0.5s gap
    assert arr[-1] == 300


def test_coalesces_three_overlapping_10s_clips_into_one_asr_call_and_keeps_receipts(store: Store) -> None:
    asr = FakeASR(["完整三十秒对话"])
    ingest = Ingest(store, asr)
    pipe = ingest.pipeline
    pipe.enable_upload_coalescing(target_s=29.0, max_s=35.0, idle_s=20.0, max_gap_s=2.0)

    # First two clips stay buffered (span ~19.8s < 29.0s).
    assert pipe.store_recording("xz", "a" * 24, _tone(10.0, 100), T0)
    assert pipe.store_recording("xz", "b" * 24, _tone(10.0, 200), T0 + timedelta(seconds=9.8))
    assert len(store.pending_upload_queue()) == 2
    assert asr.calls == []

    # Queued clips are protected from automatic purge_audio.
    assert store.purge_audio(T0 + timedelta(hours=48), max_age_hours=24) == 0
    assert len(store.pending_upload_queue()) == 2

    # Third clip pushes total span to 29.6s >= 29.0s -> auto-flushes as 1 stitched WAV & 1 ASR call.
    assert pipe.store_recording("xz", "c" * 24, _tone(10.0, 300), T0 + timedelta(seconds=19.6))
    assert pipe.drain(5.0)
    assert len(store.pending_upload_queue()) == 0
    assert len(asr.calls) == 1
    assert abs(asr.calls[0] / BYTES_PER_SECOND - 29.6) < 0.01

    segs = store.segments_after(0)
    assert len(segs) == 1 and segs[0].text == "完整三十秒对话"
    wavs = list(store.audio_dir.glob("*.wav"))
    assert len(wavs) == 1
    merged_pcm = load_pcm(wavs[0])
    assert abs(duration_s(merged_pcm) - 29.6) < 0.01

    # Receipts remain intact for retry idempotency and conflict detection after audio consolidation.
    assert pipe.store_recording("xz", "a" * 24, _tone(10.0, 100), T0) is False
    from locket_server.ingest import RecordingConflict
    with pytest.raises(RecordingConflict):
        pipe.store_recording("xz", "a" * 24, _tone(10.0, 999), T0)
    ingest.shutdown()


def test_gap_splits_runs_and_idle_or_force_flushes_partial_run(store: Store) -> None:
    asr = FakeASR(["第一段", "第二段"])
    ingest = Ingest(store, asr)
    pipe = ingest.pipeline
    pipe.enable_upload_coalescing(target_s=30.0, max_s=35.0, idle_s=20.0, max_gap_s=2.0)

    # First clip at T0, second clip 10s later (> max_gap_s=2s) -> first run flushes immediately.
    assert pipe.store_recording("xz", "1" * 24, _tone(5.0, 100), T0)
    assert pipe.store_recording("xz", "2" * 24, _tone(5.0, 200), T0 + timedelta(seconds=15.0))
    assert pipe.drain(5.0)
    assert len(asr.calls) == 1
    assert len(store.pending_upload_queue()) == 1

    # Before idle_s elapses, second clip stays queued.
    now_early = datetime.fromisoformat(store.pending_upload_queue()[0]["queued_at"]) + timedelta(seconds=5)
    assert pipe.flush_upload_queue(force=False, now=now_early) == 0
    # After idle_s elapses, second clip flushes without WAV rewrite.
    now_idle = now_early + timedelta(seconds=20)
    assert pipe.flush_upload_queue(force=False, now=now_idle) == 1
    assert pipe.drain(5.0)
    assert len(asr.calls) == 2
    assert [s.text for s in store.segments_after(0)] == ["第一段", "第二段"]
    ingest.shutdown()


def test_crash_recovery_voice_only_bypass_and_asr_failure_on_merged_audio(store: Store) -> None:
    # Persist a deferred clip directly as if the server crashed before flushing.
    src_id = store.ensure_source("xz", "device")
    from locket_server.audio import write_wav
    write_wav(store.audio_dir / "pending.wav", _tone(4.0, 150))
    store.save_recording(
        src_id, "d" * 24, "dg", "pending.wav", T0, 4.0, None, (),
        voice_source="xz", defer_transcription=True,
    )
    assert len(store.pending_upload_queue()) == 1

    # ASR failure marks transcription_failures on the merged audio_id.
    asr_fail = FakeASR(fail=True)
    ingest = Ingest(store, asr_fail)
    pipe = ingest.pipeline
    pipe.enable_upload_coalescing(target_s=30.0, idle_s=20.0)
    assert pipe.flush_upload_queue(force=True) == 1
    assert pipe.drain(5.0)
    failed = pipe.failed_transcriptions()
    assert len(failed) == 1 and failed[0]["stage"] == "recognition"

    # Dedicated voice_only capture bypasses coalescing completely.
    store.start_voice_capture("xz", T0, T0 + timedelta(minutes=2))
    pipe.asr = FakeASR(["不应转写"])
    assert pipe.store_recording("xz", "e" * 24, _tone(5.0, 220), T0 + timedelta(seconds=10))
    assert len(store.pending_upload_queue()) == 0
    assert pipe.asr.calls == []
    ingest.shutdown()


def test_continuation_context_includes_more_than_four_corrected_tail_segments(store: Store) -> None:
    src = store.ensure_source("desk", "device")
    seg_ids = []
    for i in range(8):
        at = T0 - timedelta(minutes=40) + timedelta(seconds=i * 10)
        seg_ids.append(store.add_segment(src, None, at, at + timedelta(seconds=5), "zh", f"原始句{i + 1}", speaker="me"))
    with store._tx() as c:
        c.execute("INSERT INTO ctx_transcript_readings(segment_id, reading) VALUES (?, ?)", (seg_ids[0], "校对后第一句"))

    chat = FakeChatClient([
        json.dumps({"title": "长对话", "summary": "讨论了方案细节。"}, ensure_ascii=False),
        json.dumps({"continuation": "merge", "title": "长对话续", "summary": "合并后的完整摘要。"}, ensure_ascii=False),
    ])
    summarizer = Summarizer(store, chat, SH)
    assert summarizer.run_summary(T0 - timedelta(minutes=30)) == 1

    # Add a follow-up turn to trigger continuation merge context.
    store.add_segment(src, None, T0 - timedelta(minutes=10), T0 - timedelta(minutes=9), "zh", "补充一句结论", speaker="other")
    assert summarizer.run_summary(T0) == 1
    user_msg = chat.requests[1]["messages"][1]["content"]
    assert "校对后第一句" in user_msg
    assert "原始句1" not in user_msg
    for i in range(2, 9):
        assert f"原始句{i}" in user_msg
