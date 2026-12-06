"""多输入源重叠合并(需求 27):数据库 v5、Pipeline 合并、配置和管理后台开关。"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from locket_server.asr import FakeASR
from locket_server.audio import SAMPLE_RATE, from_float32
from locket_server.ingest import Ingest, Utterance
from locket_server.overlap import MergeConfig
from locket_server.segmenter import AudioSegment
from locket_server.store import SCHEMA_VERSION, Store

T0 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
SENTENCE = "明天下午三点和设计团队开会讨论吊坠的外壳"
NOISY = "明天下午三点,和设计团队开会,讨论掉坠的外壳。"
LONGER = "明天下午三点和设计团队开会讨论吊坠的外壳还有记得周五之前把演示视频剪好"


def pcm(seconds: float = 1.0) -> bytes:
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    return from_float32(0.2 * np.sin(2 * np.pi * 220 * t))


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


def make(store: Store, texts: list[str], merge: MergeConfig | None = MergeConfig()) -> Ingest:
    return Ingest(store, FakeASR(texts), merge=merge)


def submit(ingest: Ingest, source: str, at: datetime, seconds: float = 3.0, listener=None) -> None:  # noqa: ANN001
    sid = ingest.store.ensure_source(source, "device")
    ingest.pipeline.submit(sid, source, AudioSegment(pcm(), at, at + timedelta(seconds=seconds)), listener)


def rows(store: Store) -> list[tuple[str, str, list[str] | None]]:
    items = store.between(T0 - timedelta(hours=1), T0 + timedelta(hours=1))
    return [(i.source, i.text, i.heard_by) for i in items if i.kind == "segment"]


# ---- 数据库 v5 ----


def test_heard_by_roundtrip_and_overlap_query(store: Store) -> None:
    a, b = store.ensure_source("mic", "mic"), store.ensure_source("pendant", "device")
    s1 = store.add_segment(a, None, T0, T0 + timedelta(seconds=3), "zh", "第一句话在这里")
    store.add_segment(b, None, T0 + timedelta(seconds=30), T0 + timedelta(seconds=33), "zh", "很久以后的一句")
    found = store.overlapping_segments(T0 - timedelta(seconds=2), T0 + timedelta(seconds=5), exclude_source_id=b)
    assert [(f.id, f.source) for f in found] == [(s1, "mic")]
    assert store.overlapping_segments(T0 - timedelta(seconds=2), T0 + timedelta(seconds=5), exclude_source_id=a) == []
    store.merge_heard_by([s1], ["pendant", "phone,x"])
    store.merge_heard_by([s1], ["pendant"])  # 不重复
    assert store.get_items([f"s:{s1}"])[0].heard_by == ["pendant", "phone_x"]  # 名字里的逗号会被替换


def test_replace_segments_swaps_rows_and_audio(store: Store) -> None:
    ingest = make(store, [SENTENCE], merge=None)
    submit(ingest, "mic", T0)
    ingest.pipeline.drain()
    old = store.overlapping_segments(T0, T0 + timedelta(seconds=3), exclude_source_id=0)
    assert len(old) == 1 and old[0].audio_id is not None
    old_audio = store.audio_path(old[0].audio_id)
    assert old_audio is not None and old_audio.exists()
    pendant = store.ensure_source("pendant", "device")
    new_audio = store.add_audio(pendant, "new.wav", T0, 3.0)
    ids = store.replace_segments(
        [old[0].id], pendant, new_audio, [(T0, T0 + timedelta(seconds=3), LONGER, "me")], "zh", ["mic"]
    )
    assert len(ids) == 1
    assert [(i.source, i.text, i.speaker, i.heard_by) for i in store.get_items([f"s:{ids[0]}"])] == [("pendant", LONGER, "me", ["mic"])]
    assert [i.source for i in store.search(SENTENCE)] == ["pendant"]  # 旧行没有了,只剩新行
    assert not old_audio.exists()
    ingest.shutdown()


def test_migrates_v4_database(tmp_path: Path) -> None:
    db = tmp_path / "v4.sqlite3"
    s = Store(db, tmp_path / "audio")
    src = s.ensure_source("mic", "mic")
    s.add_segment(src, None, T0, T0 + timedelta(seconds=2), "zh", "旧版本留下的转写")
    s.close()
    conn = sqlite3.connect(db)
    conn.execute("ALTER TABLE segments DROP COLUMN heard_by")
    conn.execute("PRAGMA user_version = 4")
    conn.commit()
    conn.close()
    s = Store(db, tmp_path / "audio")
    assert s.search("旧版本留下的转写")[0].heard_by is None
    s.merge_heard_by([int(s.search("旧版本留下")[0].id[2:])], ["pendant"])
    s.close()
    assert sqlite3.connect(db).execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert list((tmp_path / "backups").glob(f"before-v{SCHEMA_VERSION}-*.sqlite3"))


# ---- Pipeline ----


def test_duplicate_from_second_source_is_merged(store: Store) -> None:
    ingest = make(store, [SENTENCE, NOISY])
    submit(ingest, "mic", T0)
    submit(ingest, "pendant", T0 + timedelta(seconds=0.5))
    ingest.pipeline.drain()
    assert rows(store) == [("mic", SENTENCE, ["pendant"])]
    assert ingest.pipeline.stats()["merged"] == 1
    assert len(list(store.audio_dir.iterdir())) == 1  # 重复那份的录音原件已删除
    ingest.shutdown()


def test_more_complete_copy_replaces_unsummarized_one(store: Store) -> None:
    ingest = make(store, [SENTENCE, LONGER])
    submit(ingest, "mic", T0)
    submit(ingest, "pendant", T0 + timedelta(seconds=0.5))
    ingest.pipeline.drain()
    assert rows(store) == [("pendant", LONGER, ["mic"])]
    assert len(list(store.audio_dir.iterdir())) == 1
    ingest.shutdown()


def test_summarized_text_is_not_replaced(store: Store) -> None:
    ingest = make(store, [SENTENCE, LONGER])
    submit(ingest, "mic", T0)
    ingest.pipeline.drain()
    store.set_job("summarize", datetime.now(UTC), str(store.stats()["segments"] + 100))  # 整理游标已经越过它
    submit(ingest, "pendant", T0 + timedelta(seconds=0.5))
    ingest.pipeline.drain()
    assert rows(store) == [("mic", SENTENCE, ["pendant"])]  # 保留已整理过的,不重复整理
    ingest.shutdown()


def test_split_copy_covering_two_pieces_replaces_both(store: Store) -> None:
    """一个来源切成两段,另一个来源是一整段:整段更完整,两段一起被替换。"""
    first, second = "明天下午三点和设计团队开会", "讨论吊坠的外壳还有预算问题"
    whole = first + second + "记得周五之前把演示视频剪好"  # 比两小段加起来更长
    ingest = make(store, [first, second, whole])
    submit(ingest, "mic", T0, 2.0)
    submit(ingest, "mic", T0 + timedelta(seconds=2.2), 2.0)
    submit(ingest, "pendant", T0 + timedelta(seconds=0.3), 4.0)
    ingest.pipeline.drain()
    assert rows(store) == [("pendant", whole, ["mic"])]
    ingest.shutdown()


@pytest.mark.parametrize(
    ("second_text", "offset_s", "second_source", "why"),
    [
        ("预算方面老王说要控制在五十万以内", 0.5, "pendant", "文字不同"),
        (NOISY, 60.0, "pendant", "时间不重叠"),
        (NOISY, 0.5, "mic", "同一个来源"),
    ],
)
def test_not_merged(store: Store, second_text: str, offset_s: float, second_source: str, why: str) -> None:
    ingest = make(store, [SENTENCE, second_text])
    submit(ingest, "mic", T0)
    submit(ingest, second_source, T0 + timedelta(seconds=offset_s))
    ingest.pipeline.drain()
    assert len(rows(store)) == 2, why
    assert ingest.pipeline.stats()["merged"] == 0
    ingest.shutdown()


def test_disabled_keeps_both(store: Store) -> None:
    for cfg in (None, MergeConfig(enabled=False)):
        s = Store(store.db_path.with_name(f"x{cfg is None}.sqlite3"), store.audio_dir.with_name(f"a{cfg is None}"))
        ingest = make(s, [SENTENCE, NOISY], merge=cfg)
        submit(ingest, "mic", T0)
        submit(ingest, "pendant", T0 + timedelta(seconds=0.5))
        ingest.pipeline.drain()
        assert len(rows(s)) == 2
        ingest.shutdown()
        s.close()


def test_listener_still_gets_dropped_duplicate(store: Store) -> None:
    """小智设备的唤醒词指令不受合并影响(需求 27.5)。"""
    got: list[list[Utterance]] = []
    ingest = make(store, [SENTENCE, "小智" + NOISY])
    submit(ingest, "mic", T0)
    ingest.pipeline.drain()
    submit(ingest, "xiaozhi-1", T0 + timedelta(seconds=0.5), listener=got.append)
    ingest.pipeline.drain()
    assert len(rows(store)) == 1
    assert len(got) == 1 and got[0][0].text == "小智" + NOISY
    ingest.shutdown()


def test_threshold_can_change_at_runtime(store: Store) -> None:
    a, b = "我们明天上午十点在三号会议室开会", "我们明天下午两点在四号会议室开会"
    ingest = make(store, [a, b], merge=MergeConfig(min_similarity=0.95))
    submit(ingest, "mic", T0)
    submit(ingest, "pendant", T0 + timedelta(seconds=0.5))
    ingest.pipeline.drain()
    assert len(rows(store)) == 2
    ingest.pipeline.merge = MergeConfig(min_similarity=0.6)
    ingest.pipeline.asr = FakeASR([a, b])
    submit(ingest, "mic", T0 + timedelta(minutes=5))
    submit(ingest, "pendant", T0 + timedelta(minutes=5, seconds=0.5))
    ingest.pipeline.drain()
    assert len(rows(store)) == 3
    ingest.shutdown()
