"""我的多份声音样本(需求 11.6):迁移、取最高相似度、样本管理。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import numpy as np
import pytest

from locket_server.audio import SAMPLE_RATE, from_float32
from locket_server.speaker import FakeEmbedder, SpeakerLabeler, add_voice_sample, enroll, score_windows
from locket_server.store import Store


def tone(hz: float, seconds: float) -> bytes:
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    return from_float32(0.3 * np.sin(2 * np.pi * hz * t))


@pytest.fixture
def store(tmp_path: Path):  # noqa: ANN201
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


def test_old_single_voiceprint_is_migrated(tmp_path: Path) -> None:
    db = tmp_path / "db.sqlite3"
    s = Store(db, tmp_path / "audio")
    s.close()
    con = sqlite3.connect(db)
    con.execute("DELETE FROM voice_samples")
    vec = np.ones(4, dtype=np.float32).tobytes()
    con.execute("INSERT INTO voiceprints(name, vector, dim, model, created_at) VALUES ('me', ?, 4, 'fake', '2026-11-25T00:00:00+00:00')", (vec,))
    con.commit(); con.close()
    s = Store(db, tmp_path / "audio")
    samples = s.voice_samples("me")
    assert len(samples) == 1 and samples[0].label == "最初录入" and samples[0].created_at.startswith("2026-11-25")
    assert s.get_voiceprint("me") is not None
    s.close()
    s = Store(db, tmp_path / "audio")  # 再打开不会重复迁移
    assert len(s.voice_samples("me")) == 1
    s.close()


def test_best_of_several_samples(store: Store) -> None:
    emb = FakeEmbedder()
    add_voice_sample(store, enroll(tone(300, 12), emb), emb.model_name, "平时")
    labeler = SpeakerLabeler(store, emb, threshold=0.7)
    hoarse = tone(500, 3)  # 「嗓子哑」时的声音
    assert np.mean([w.score for w in score_windows(hoarse, emb, labeler.voiceprints())]) < 0.7
    add_voice_sample(store, enroll(tone(500, 12), emb), emb.model_name, "嗓子哑")
    assert np.mean([w.score for w in score_windows(hoarse, emb, labeler.voiceprints())]) > 0.9
    assert np.mean([w.score for w in score_windows(tone(300, 3), emb, labeler.voiceprints())]) > 0.9
    assert np.mean([w.score for w in score_windows(tone(800, 3), emb, labeler.voiceprints())]) < 0.7  # 别人仍是他人


def test_sample_management(store: Store) -> None:
    emb = FakeEmbedder()
    a = add_voice_sample(store, enroll(tone(300, 12), emb), emb.model_name, "平时")
    b = add_voice_sample(store, enroll(tone(500, 12), emb), emb.model_name, "")
    assert [x.id for x in store.voice_samples("me")] == [a, b]
    assert store.delete_voice_sample(a) and not store.delete_voice_sample(a)
    assert [x.label for x in store.voice_samples("me")] == [""]
    assert store.delete_voiceprint("me") and store.get_voiceprint("me") is None


def test_samples_from_another_model_are_ignored(store: Store) -> None:
    emb = FakeEmbedder()
    store.add_voice_sample("me", np.ones(32, dtype=np.float32).tobytes(), 32, "other-model", "")
    assert SpeakerLabeler(store, emb, 0.7).voiceprints() is None
