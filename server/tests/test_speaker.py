from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from locket_server.asr import FakeASR, Transcript, Word
from locket_server.audio import SAMPLE_RATE, from_float32
from locket_server.ingest import Ingest
from locket_server.segmenter import AudioSegment
from locket_server.speaker import (
    ME,
    OTHER,
    EnrollError,
    FakeEmbedder,
    SpeakerLabeler,
    SpeakerClusters,
    WindowScore,
    enroll,
    add_voice_sample,
    save_voiceprint,
    score_windows,
    split_by_speaker,
    voiced_windows,
)
from locket_server.store import Store

T0 = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)
MY_HZ, OTHER_HZ = 220, 520


def tone(hz: float, seconds: float) -> bytes:
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    return from_float32(0.2 * np.sin(2 * np.pi * hz * t))


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


@pytest.fixture
def labeler(store: Store) -> SpeakerLabeler:
    emb = FakeEmbedder()
    save_voiceprint(store, enroll(tone(MY_HZ, 12), emb), emb.model_name)
    return SpeakerLabeler(store, emb, threshold=0.7)


def test_voiced_windows_skip_silence() -> None:
    pcm = tone(MY_HZ, 2) + bytes(SAMPLE_RATE * 2 * 3) + tone(MY_HZ, 2)
    windows = voiced_windows(pcm)
    assert windows and not any(s >= 2.0 and e <= 5.0 for s, e, _ in windows)  # 完全落在静音里的窗口被跳过
    assert len(voiced_windows(tone(MY_HZ, 1))) == 1
    assert voiced_windows(bytes(SAMPLE_RATE * 2)) == []


def test_enroll_requires_enough_speech() -> None:
    with pytest.raises(EnrollError, match="8"):
        enroll(tone(MY_HZ, 5) + bytes(SAMPLE_RATE * 2 * 10), FakeEmbedder())
    vp = enroll(tone(MY_HZ, 12), FakeEmbedder())
    assert abs(float(np.linalg.norm(vp)) - 1) < 1e-5


def test_scores_separate_me_and_other(labeler: SpeakerLabeler) -> None:
    vp = labeler.voiceprint()
    assert vp is not None
    mine = score_windows(tone(MY_HZ, 3), labeler.embedder, vp)
    theirs = score_windows(tone(OTHER_HZ, 3), labeler.embedder, vp)
    assert min(w.score for w in mine) > 0.9
    assert max(w.score for w in theirs) < 0.3


def test_split_by_speaker_with_words() -> None:
    scores = [WindowScore(0, 1.5, 0.9), WindowScore(1.5, 3.0, 0.2), WindowScore(3.0, 4.5, 0.85)]
    words = (
        Word(0.1, 0.6, "我"), Word(0.6, 1.2, "觉得"), Word(1.6, 2.2, "不"), Word(2.2, 2.9, "同意"),
        Word(3.1, 3.6, "那"), Word(3.6, 4.2, "好吧"),
    )  # fmt: skip
    utts = split_by_speaker(words, scores, 0.7)
    assert [(u.speaker, u.text) for u in utts] == [(ME, "我觉得"), (OTHER, "不同意"), (ME, "那好吧")]
    assert utts[1].start == 1.6 and utts[1].end == 2.9


def test_short_utterance_absorbed() -> None:
    scores = [WindowScore(0, 1.5, 0.9), WindowScore(1.5, 1.8, 0.1), WindowScore(1.8, 4.0, 0.9)]
    words = (Word(0, 1.4, "我说"), Word(1.55, 1.75, "嗯"), Word(1.9, 3.5, "继续说"))
    utts = split_by_speaker(words, scores, 0.7)
    assert [(u.speaker, u.text) for u in utts] == [(ME, "我说嗯继续说")]


def test_labeler_without_voiceprint(store: Store) -> None:
    lab = SpeakerLabeler(store, FakeEmbedder(), 0.7)
    assert lab.label(tone(MY_HZ, 2), Transcript("你好", "zh"))[0].speaker_label == "speaker:1"
    assert lab.label(tone(MY_HZ, 2) + tone(OTHER_HZ, 2), Transcript("多人", "zh")) is None
    assert lab.describe() == "on"


def test_labeler_without_words_uses_mean(labeler: SpeakerLabeler) -> None:
    utts = labeler.label(tone(OTHER_HZ, 2), Transcript("别人说的", "zh"))
    assert utts is not None and [(u.speaker, u.text) for u in utts] == [(OTHER, "别人说的")]


def test_anonymous_number_survives_turns_and_segments(store: Store) -> None:
    lab = SpeakerLabeler(store, FakeEmbedder(), 0.7)
    clusters = SpeakerClusters()
    words = (Word(0.15, 1.8, "甲"), Word(2.2, 3.85, "乙"), Word(4.2, 5.85, "再见"))
    pcm = tone(MY_HZ, 2) + tone(OTHER_HZ, 2) + tone(MY_HZ, 2)
    utterances = lab.label(pcm, Transcript("甲乙再见", "zh", words), clusters=clusters)
    assert utterances is not None
    assert [u.speaker_label for u in utterances] == ["speaker:1", "speaker:2", "speaker:1"]
    utterances = lab.label(tone(OTHER_HZ, 2), Transcript("乙", "zh", (Word(0.3, 1.6, "乙"),)), clusters=clusters)
    assert utterances is not None and utterances[0].speaker_label == "speaker:2"


def test_device_samples_are_selected_per_person(store: Store) -> None:
    embedder = FakeEmbedder()
    lab = SpeakerLabeler(store, embedder, 0.7)
    for hz, source in [(220, ""), (520, "pendant"), (650, "pendant"), (800, "other-device")]:
        add_voice_sample(store, enroll(tone(hz, 12), embedder), embedder.model_name, source=source)
    add_voice_sample(store, enroll(tone(340, 12), embedder), embedder.model_name, person="李明")
    assert lab.voiceprints("pendant").shape == (4, 32)
    for hz, source, expected in [(520, "pendant", ME), (650, "pendant", ME), (220, "pendant", ME),
                                 (220, "desk", ME), (800, "other-device", ME), (800, "pendant", ME), (800, "", ME)]:
        utts = lab.label(tone(hz, 2), Transcript("你好", "zh"), source=source)
        assert utts is not None and utts[0].speaker == expected
    utts = lab.label(tone(340, 2), Transcript("李明发言", "zh"), source="pendant")
    assert utts is not None and utts[0].speaker_label == "person:李明"


def test_labeler_ignores_mismatched_model(store: Store) -> None:
    save_voiceprint(store, np.ones(32, dtype=np.float32) / np.sqrt(32), "old-model")
    lab = SpeakerLabeler(store, FakeEmbedder(), 0.7)
    assert lab.voiceprint() is None


class WordASR(FakeASR):
    """按固定时间戳返回词,模拟 Whisper 的词级输出。"""

    def transcribe(self, pcm: bytes, sample_rate: int) -> Transcript:
        self.calls.append(len(pcm))
        words = (Word(0.2, 1.0, "下季度"), Word(1.0, 1.8, "预算"), Word(2.3, 3.0, "最多"), Word(3.0, 3.8, "五十万"))
        return Transcript("下季度预算最多五十万", "zh", words)


def test_pipeline_splits_utterances(store: Store, labeler: SpeakerLabeler) -> None:
    ingest = Ingest(store, WordASR(), labeler=labeler)
    src = store.ensure_source("desk", "device")
    pcm = tone(MY_HZ, 2) + tone(OTHER_HZ, 2)
    ingest.pipeline.submit(src, "desk", AudioSegment(pcm, T0, T0 + timedelta(seconds=4)))
    ingest.shutdown()
    items = store.recent(60, now=T0 + timedelta(minutes=1))
    assert [(i.speaker, i.text) for i in items] == [(ME, "下季度预算"), (OTHER, "最多五十万")]
    assert datetime.fromisoformat(items[1].at) == T0 + timedelta(seconds=2.3)
    assert len(list(store.audio_dir.iterdir())) == 1  # 拆开的句子共用一段录音


def test_pipeline_labeler_failure_falls_back(store: Store) -> None:
    class Broken:
        def label(self, pcm: bytes, t: Transcript, **kwargs: object) -> None:
            raise RuntimeError("model missing")

        def describe(self) -> str:
            return "broken"

    ingest = Ingest(store, FakeASR(["照常入库"]), labeler=Broken())  # type: ignore[arg-type]
    src = store.ensure_source("desk", "device")
    ingest.pipeline.submit(src, "desk", AudioSegment(tone(MY_HZ, 1), T0, T0))
    ingest.shutdown()
    item = store.recent(60, now=T0 + timedelta(minutes=1))[0]
    assert item.text == "照常入库" and item.speaker is None


# --- CLI ---


def test_cli_voice_flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    import os
    import wave

    from locket_server import cli

    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.speaker.SherpaEmbedder.embed", lambda self, x: FakeEmbedder().embed(x))
    monkeypatch.setattr("locket_server.speaker.SherpaEmbedder.model_name", "fake", raising=False)

    def wav(name: str, pcm: bytes) -> str:
        path = tmp_path / name
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes(pcm)
        return str(path)

    def run(argv: list[str]) -> tuple[int, str]:
        with pytest.raises(SystemExit) as exc:
            cli.main(argv)
        out = capsys.readouterr()
        return int(exc.value.code or 0), out.out + out.err

    assert "未录入" in run(["voice", "status"])[1]
    assert run(["voice", "test", "--file", wav("t.wav", tone(MY_HZ, 3))])[0] == 2
    code, out = run(["voice", "enroll", "--file", wav("short.wav", tone(MY_HZ, 4))])
    assert code == 2 and "8" in out
    code, out = run(["voice", "enroll", "--file", wav("me.wav", tone(MY_HZ, 12))])
    assert code == 0, out
    code, out = run(["voice", "test", "--file", wav("me2.wav", tone(MY_HZ, 3))])
    assert "判断为:我" in out
    code, out = run(["voice", "test", "--file", wav("other.wav", tone(OTHER_HZ, 3))])
    assert "判断为:他人" in out
    assert "已删除" in run(["voice", "forget"])[1]


def test_ambiguous_voiceprints_do_not_assign_a_name(store: Store) -> None:
    embedder = FakeEmbedder()
    vector = enroll(tone(MY_HZ, 12), embedder)
    for person in ("me", "me", "小李"):
        add_voice_sample(store, vector, embedder.model_name, person=person)
    lab = SpeakerLabeler(store, embedder, 0.7)
    for words in [(), (Word(0.2, 1.8, "我负责"),)]:
        result = lab.label(tone(MY_HZ, 2), Transcript("我负责", "zh", words))
        assert result and result[0].speaker != ME
        assert not (result[0].speaker_label or "").startswith("person:")


def test_short_named_turn_is_not_absorbed(store: Store) -> None:
    embedder = FakeEmbedder()
    for hz, person in [(MY_HZ, ME), (OTHER_HZ, "小李")]:
        add_voice_sample(store, enroll(tone(hz, 12), embedder), embedder.model_name, person=person)
    lab = SpeakerLabeler(store, embedder, 0.7)
    words = (Word(0.1, 1.5, "谁负责"), Word(2.8, 3.1, "我来"))
    result = lab.label(tone(MY_HZ, 2) + tone(OTHER_HZ, 2), Transcript("谁负责我来", "zh", words))
    assert result and [(u.text, u.speaker_label) for u in result] == [("谁负责", None), ("我来", "person:小李")]


def test_uploaded_turns_keep_numbers_per_device_and_session(store: Store) -> None:
    from locket_server.summarize import Summarizer
    ingest = Ingest(store, FakeASR("甲乙丙丁戊"), labeler=SpeakerLabeler(store, FakeEmbedder(), 0.7))
    for offset, source, hz in [(0, "a", MY_HZ), (3, "a", OTHER_HZ), (6, "a", MY_HZ),
                               (9, "b", OTHER_HZ), (90, "a", OTHER_HZ)]:
        ingest.pipeline.store_recording(source, str(offset), tone(hz, 2), T0 + timedelta(seconds=offset))
    ingest.shutdown()
    items = store.recent(120, now=T0 + timedelta(seconds=120))
    assert [i.speaker_label for i in items] == ["speaker:1", "speaker:2", "speaker:1", "speaker:1", "speaker:1"]
    prompt = Summarizer(store, None, UTC)._format_segments(store.segments_after(0, for_summary=True))
    assert "说话人1] 甲" in prompt and "说话人2] 乙" in prompt


def test_history_only_matches_retained_anonymous_audio(store: Store) -> None:
    from locket_server.audio import write_wav
    from locket_server.timeutil import utcnow
    from locket_server.voice_history import match_batch

    source = store.ensure_source("desk", "device")
    now = utcnow() - timedelta(minutes=10)
    ids = {}
    for name in ("known", "manual", "missing", "expired", "kept", "mixed", "other", "match"):
        start = now - timedelta(days=2 if name in ("expired", "kept") else 0)
        aid = store.add_audio(source, name, start, 4)
        if name == "kept":
            store.set_keep(aid, True)
        if name != "missing":
            pcm = tone(OTHER_HZ if name == "other" else MY_HZ, 2)
            pcm += tone(OTHER_HZ if name in ("other", "mixed") else MY_HZ, 2)
            write_wav(store.audio_dir / name, pcm)
        ids[name] = store.add_segment(source, aid, start, start + timedelta(seconds=4), "zh", name,
                                      OTHER, "person:Lee" if name == "known" else "speaker:1")
    store.set_segment_speaker([f"s:{ids['manual']}"], "Kim")
    emb = FakeEmbedder()
    labeler = SpeakerLabeler(store, emb, 0.7)
    add_voice_sample(store, enroll(tone(MY_HZ, 12), emb), emb.model_name, person="Alex", source="phone")
    for _ in range(5):
        match_batch(labeler, 24, limit=2)
    assert store.get_job("voice_history") is None
    for name, sid in ids.items():
        label, confirmed = store._query("SELECT speaker_label,speaker_confirmed FROM segments WHERE id=?", (sid,))[0]
        assert label == {"kept": "person:Alex", "match": "person:Alex", "manual": "person:Kim",
                         "known": "person:Lee"}.get(name, "speaker:1"), name
        assert bool(confirmed) == (name == "manual")


def test_history_refreshes_one_linked_summary_after_enrollment(store: Store) -> None:
    from zoneinfo import ZoneInfo

    from locket_server.audio import write_wav
    from locket_server.llm import FakeChatClient
    from locket_server.summarize import Summarizer
    from locket_server.timeutil import utcnow
    from locket_server.voice_history import match_batch

    now = utcnow()
    start = now - timedelta(minutes=20)
    source = store.ensure_source("desk", "device")
    aid = store.add_audio(source, "clip.wav", start, 4)
    write_wav(store.audio_dir / "clip.wav", tone(MY_HZ, 4))
    store.add_segment(source, aid, start, start + timedelta(seconds=4), "zh", "我来准备报价单", None, "speaker:1")
    chat = FakeChatClient(['{"summary":"准备报价单"}', '{"summary":"小李准备报价单"}'])
    runner = Summarizer(store, chat, ZoneInfo("Asia/Shanghai"))
    assert runner.run_summary(now) == 1
    original, = store.memories()
    emb = FakeEmbedder()
    add_voice_sample(store, enroll(tone(MY_HZ, 12), emb), emb.model_name, person="小李")
    assert match_batch(SpeakerLabeler(store, emb, 0.7), 24)
    assert store.summary_refresh_count() == 1
    assert runner.run_summary(now) == 1
    updated, = store.memories()
    assert updated.id == original.id and "小李" in updated.text
    assert "小李" in chat.requests[-1]["messages"][1]["content"]
    assert store.summary_refresh_count() == 0


def test_speaker_model_presets_and_segmentation_path(tmp_path: Path) -> None:
    from locket_server.speaker import (
        SEGMENTATION_LOCAL_NAME,
        SPEAKER_MODELS,
        segmentation_model_path,
        speaker_model_id_for_url,
        speaker_model_preset,
    )

    assert len(SPEAKER_MODELS) >= 4
    camp = speaker_model_preset("campplus")
    assert camp is not None and camp.recommended is True
    assert speaker_model_id_for_url(camp.url) == "campplus"
    eres = speaker_model_preset("eres2netv2")
    assert eres is not None and speaker_model_id_for_url(eres.url) == "eres2netv2"
    assert speaker_model_id_for_url("https://example.com/custom.onnx") == "custom"
    seg_path = segmentation_model_path(
        tmp_path,
        "https://hf-mirror.com/csukuangfj/sherpa-onnx-pyannote-segmentation-3-0/resolve/main/model.onnx",
    )
    assert seg_path == tmp_path / "speaker" / SEGMENTATION_LOCAL_NAME


def test_labeler_uses_diarizer_and_falls_back_on_error(store: Store) -> None:
    from locket_server.speaker import DiarizedSegment

    emb = FakeEmbedder()
    add_voice_sample(store, enroll(tone(MY_HZ, 12), emb), emb.model_name)

    class StubDiarizer:
        def __init__(self, segments: list[DiarizedSegment], *, fail: bool = False) -> None:
            self._segments = segments
            self._fail = fail
            self.available = True
            self.calls = 0

        def diarize(self, pcm: bytes) -> list[DiarizedSegment]:
            self.calls += 1
            if self._fail:
                raise RuntimeError("boom")
            return list(self._segments)

        def release(self) -> None:
            pass

    pcm = tone(MY_HZ, 1.5) + tone(OTHER_HZ, 1.5)
    words = (Word(0.1, 0.7, "你好"), Word(0.8, 1.3, "我是我"), Word(1.7, 2.8, "我是对方"))
    diarizer = StubDiarizer([DiarizedSegment(0.0, 1.5, 0), DiarizedSegment(1.5, 3.0, 1)])
    lab = SpeakerLabeler(store, emb, 0.7, diarizer=diarizer)
    assert lab.describe() == "on:diarization"
    utts = lab.label(pcm, Transcript("你好我是我我是对方", "zh", words))
    assert diarizer.calls == 1
    assert utts is not None and [(u.speaker, u.text) for u in utts] == [(ME, "你好我是我"), (OTHER, "我是对方")]

    # Without word timestamps, mixed diarized turns must return None.
    assert lab.label(pcm, Transcript("混在一起", "zh")) is None

    # Failing diarizer falls back cleanly to sliding-window path.
    broken = StubDiarizer([], fail=True)
    lab_fallback = SpeakerLabeler(store, emb, 0.7, diarizer=broken)
    utts_fb = lab_fallback.label(tone(MY_HZ, 2), Transcript("单人发言", "zh"))
    assert broken.calls == 1
    assert utts_fb is not None and utts_fb[0].speaker == ME


def test_normalize_speech_audio_quiet_silence_and_loud() -> None:
    from locket_server.speaker import _normalize_speech_audio

    quiet = (0.005 * np.sqrt(2) * np.sin(2 * np.pi * 220 * np.arange(SAMPLE_RATE) / SAMPLE_RATE)).astype(np.float32)
    boosted = _normalize_speech_audio(quiet)
    boosted_rms = float(np.sqrt(np.mean(boosted * boosted)))
    assert 0.045 <= boosted_rms <= 0.085
    assert float(np.max(np.abs(boosted))) <= 0.91

    silence = np.full(SAMPLE_RATE, 0.0002, dtype=np.float32)
    assert np.array_equal(_normalize_speech_audio(silence), silence)

    loud = np.full(SAMPLE_RATE, 0.15, dtype=np.float32)
    assert np.array_equal(_normalize_speech_audio(loud), loud)


def test_labeler_matches_quiet_far_field_audio_via_adaptive_windows(store: Store) -> None:
    emb = FakeEmbedder()
    add_voice_sample(store, enroll(tone(MY_HZ, 12), emb), emb.model_name)
    lab = SpeakerLabeler(store, emb, 0.7)
    quiet_pcm = (160 * np.sin(2 * np.pi * MY_HZ * np.arange(3 * SAMPLE_RATE) / SAMPLE_RATE)).astype("<i2").tobytes()
    # Peak amplitude ~0.0049, RMS ~0.0035 (below MIN_WINDOW_RMS=0.008).
    utts = lab.label(quiet_pcm, Transcript("远场小声说话", "zh"))
    assert utts is not None and utts[0].speaker == ME


def test_speaker_clusters_evicts_lru_after_max_speakers() -> None:
    from locket_server.speaker import MAX_ANONYMOUS_SPEAKERS

    clusters = SpeakerClusters()
    assigned: list[int | None] = []
    for i in range(MAX_ANONYMOUS_SPEAKERS + 3):
        vec = np.zeros(MAX_ANONYMOUS_SPEAKERS + 3, dtype=np.float32)
        vec[i] = 1.0
        assigned.append(clusters.assign(vec))
    assert all(slot is not None for slot in assigned)
    assert len(clusters.centers) == MAX_ANONYMOUS_SPEAKERS
    # Newly evicted slots get fresh speaker numbers beyond MAX_ANONYMOUS_SPEAKERS.
    last_label = clusters.label(assigned[-1])  # type: ignore[arg-type]
    assert int(last_label.split(":")[1]) > MAX_ANONYMOUS_SPEAKERS


def test_continuity_requires_agreement_and_current_enrollment(store: Store) -> None:
    emb = FakeEmbedder()
    lab = SpeakerLabeler(store, emb, 0.7, {"desk": 0.55})
    add_voice_sample(store, np.array([1, 0, 0], dtype=np.float32), emb.model_name)
    samples = store.voice_samples()
    tracks = SpeakerClusters()
    # Two different near-threshold turns, whose normalized mean clears 0.55.
    x = np.sqrt(1 - 0.53**2 - 0.32**2)
    a = np.array([[0.53, x, 0.32]])
    b = np.array([[0.53, x, -0.32]])
    assert lab._match_turns([0], a, samples, tracks, "desk") == {0: 0}
    assert lab._match_turns([1], b, samples, tracks, "desk") == {1: ME}
    assert lab._match_turns([2], b, [], tracks, "desk") == {2: 0}
    assert lab._match_turns([3], a, samples, tracks, "other") == {3: 0}


def test_simultaneous_voices_reserve_tracks_and_names(store: Store) -> None:
    emb = FakeEmbedder()
    lab = SpeakerLabeler(store, emb, 0.7)
    add_voice_sample(store, np.array([1, 0], dtype=np.float32), emb.model_name)
    tracks = SpeakerClusters()
    tracks.assign(np.array([1.0, 0.0]))
    vectors = np.array([[0.8, 0.6], [1.0, 0.0]])
    matches = lab._match_turns([7, 8], vectors, store.voice_samples(), tracks, "desk")
    assert matches == {7: 1, 8: ME}
    assert len(tracks.centers) == 2


def test_diarized_continuity_is_not_applied_to_overlapping_windows() -> None:
    a, b = np.array([1.0, 0.0]), np.array([0.6, 0.8])
    tracks = SpeakerClusters()
    assert tracks.assign(a) == 0
    assert tracks.assign(b, reserved=set()) == 0
    windows = SpeakerClusters()
    assert windows.assign(a) == 0
    assert windows.assign(b) == 1


def test_word_at_turn_edge_ignores_untranscribed_background(store: Store) -> None:
    from locket_server.speaker import DiarizedSegment

    class Turns:
        available = True

        def diarize(self, pcm: bytes) -> list[DiarizedSegment]:
            return [DiarizedSegment(0, 5, 0), DiarizedSegment(5.5, 7, 1)]

        def release(self) -> None:
            pass

    lab = SpeakerLabeler(store, FakeEmbedder(), 0.7, diarizer=Turns())
    tracks = SpeakerClusters()
    pcm = tone(MY_HZ, 5.5) + tone(OTHER_HZ, 1.5)
    transcript = Transcript("甲乙", "zh", (Word(0, 2, "甲"), Word(5.1, 5.1, "乙")))
    turns = lab.label(pcm, transcript, clusters=tracks)
    assert turns and [(u.text, u.speaker_label) for u in turns] == [("甲乙", "speaker:1")]
    assert len(tracks.centers) == 1
    lab.label(pcm, transcript, source="different", clusters=tracks)
    assert len(tracks.centers) == 1 and tracks.label(0) == "speaker:2"


def test_simultaneous_near_tie_does_not_guess_a_name(store: Store) -> None:
    emb = FakeEmbedder()
    lab = SpeakerLabeler(store, emb, 0.7)
    add_voice_sample(store, np.array([1, 0], dtype=np.float32), emb.model_name)
    vectors = np.array([[0.8, 0.6], [0.8, -0.6]])
    matches = lab._match_turns([7, 8], vectors, store.voice_samples(), SpeakerClusters(), "desk")
    assert matches == {7: 0, 8: 1}


def test_punctuation_cannot_create_or_update_speaker_tracks(store: Store) -> None:
    tracks = SpeakerClusters()
    lab = SpeakerLabeler(store, FakeEmbedder(), 0.7)
    for text in (".", "。", "……", " ， "):
        assert lab.label(tone(MY_HZ, 2), Transcript(text, "zh", (Word(0, 0.1, text),)), clusters=tracks) is None
    assert not tracks.centers and not tracks.numbers


def test_punctuation_keeps_text_without_claiming_a_background_voice(store: Store) -> None:
    from locket_server.speaker import DiarizedSegment

    class Turns:
        available = True

        def diarize(self, pcm: bytes) -> list[DiarizedSegment]:
            return [DiarizedSegment(0, 2, 0), DiarizedSegment(2, 4, 1)]

        def release(self) -> None:
            pass

    lab = SpeakerLabeler(store, FakeEmbedder(), 0.7, diarizer=Turns())
    tracks = SpeakerClusters()
    words = (Word(0, 0, "“"), Word(0.2, 1.8, "你好"), Word(3.8, 3.9, "。"), Word(3.9, 4, "”"))
    turns = lab.label(tone(MY_HZ, 2) + tone(OTHER_HZ, 2), Transcript("“你好。”", "zh", words), clusters=tracks)
    assert turns and [(u.start, u.end, u.text, u.speaker_label) for u in turns] == [(0.2, 1.8, "“你好。”", "speaker:1")]
    assert len(tracks.centers) == 1


@pytest.mark.parametrize("middle", [ME, 1])
def test_short_returning_voice_uses_acoustics_not_neighbor_name(middle: str | int) -> None:
    from locket_server.speaker import DiarizedSegment

    turns = [DiarizedSegment(0, 2, 0), DiarizedSegment(2, 4, 1), DiarizedSegment(4, 4.8, 2)]
    aligned = [(Word(s.start, s.end, "词"), s.speaker) for s in turns]
    vectors = np.array([[1, 0, 0], [0, 1, 0], [0.6, 0, 0.8]])
    for anchor, established, expected in [(0, set(), 0), (0, {2}, 2), (ME, set(), 2)]:
        labels = {0: anchor, 1: middle, 2: 2}
        SpeakerLabeler._reconcile_short_turns(aligned, turns, [0, 1, 2], vectors, labels, established)
        assert labels[2] == expected
    labels = {0: 0, 1: middle, 2: 2}
    overlap = [*turns, DiarizedSegment(4, 4.5, 0)]
    SpeakerLabeler._reconcile_short_turns(aligned, overlap, [0, 1, 2], vectors, labels, set())
    assert labels[2] == 2
    vectors[2] = [0.6, 0.58, 0.55]
    SpeakerLabeler._reconcile_short_turns(aligned, turns, [0, 1, 2], vectors, labels, set())
    assert labels[2] == 2
