import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from locket_server.store import SCHEMA_VERSION, Store, normalize_tags

T0 = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


def add_conv(store: Store, text: str, topics: list[str], people: list[str], at: datetime = T0) -> int:
    src = store.ensure_source("locket", "system")
    return store.add_memory(
        src,
        "conversation",
        text,
        created_at=at,
        covers_from=at,
        covers_to=at + timedelta(minutes=20),
        title="标题:" + text[:4],
        details={"decisions": ["定了"], "my_todos": ["做事"]},
        tags={"topic": topics, "person": people, "keyword": ["kw"]},
    )


def test_speaker_stored_and_returned(store: Store) -> None:
    src = store.ensure_source("desk", "device")
    store.add_segment(src, None, T0, T0, "zh", "我说的", speaker="me")
    store.add_segment(src, None, T0, T0, "zh", "别人说的", speaker="other")
    store.add_segment(src, None, T0, T0, "zh", "没标注的")
    speakers = {i.text: i.speaker for i in store.recent(10, now=T0 + timedelta(minutes=1))}
    assert speakers == {"我说的": "me", "别人说的": "other", "没标注的": None}
    assert store.segments_after(0)[0].speaker == "me"
    with pytest.raises(sqlite3.IntegrityError):
        store.add_segment(src, None, T0, T0, "zh", "x", speaker="alice")
    assert store.speaker_counts(T0 - timedelta(hours=1), T0 + timedelta(hours=1)) == {
        "me": 1, "other": 1, "unknown": 1
    }  # fmt: skip


def test_conversation_with_details_and_tags(store: Store) -> None:
    mid = add_conv(store, "和老王讨论预算", ["预算", "Locket"], ["老王"])
    item = store.get_items([f"m:{mid}"])[0]
    assert item.kind == "conversation" and item.title == "标题:和老王讨"
    assert item.details == {"decisions": ["定了"], "my_todos": ["做事"]}
    assert item.tags == {"topic": ["预算", "Locket"], "person": ["老王"], "keyword": ["kw"]}
    assert "tags" in item.to_dict()


def test_filter_by_topic_and_person_case_insensitive(store: Store) -> None:
    add_conv(store, "第一场", ["Locket"], ["老王"])
    add_conv(store, "第二场", ["预算"], ["Alice"], at=T0 + timedelta(hours=1))
    src = store.ensure_source("desk", "device")
    store.add_segment(src, None, T0, T0, "zh", "Locket 原始转写")
    assert [i.text for i in store.search(topic="locket")] == ["第一场"]
    assert [i.text for i in store.search(person="alice")] == ["第二场"]
    assert [i.text for i in store.search("第二", topic="预算")] == ["第二场"]
    assert [i.text for i in store.search("第一", topic="预算")] == []  # 关键词和标签同时满足
    assert store.search(topic="不存在") == []


def test_filter_by_kind_without_query(store: Store) -> None:
    add_conv(store, "交谈", ["t"], [])
    src = store.ensure_source("locket", "system")
    store.add_memory(src, "summary", "摘要", created_at=T0)
    assert [i.kind for i in store.search(kinds=["conversation"])] == ["conversation"]
    assert {i.kind for i in store.search(kinds=["conversation", "summary"])} == {"conversation", "summary"}
    assert store.search("") == []


def test_tag_counts(store: Store) -> None:
    add_conv(store, "一", ["预算", "Locket"], ["老王"])
    add_conv(store, "二", ["预算"], [], at=T0 + timedelta(days=1))
    topics = store.tag_counts("topic")
    assert topics[0] == {"value": "预算", "count": 2, "last": (T0 + timedelta(days=1)).isoformat(timespec="milliseconds")}
    assert [t["value"] for t in store.tag_counts("topic", since=T0 + timedelta(hours=1))] == ["预算"]


def test_tags_removed_with_memory(store: Store) -> None:
    mid = add_conv(store, "要删", ["临时"], [])
    store.delete([f"m:{mid}"])
    assert store.tag_counts("topic") == []


def test_normalize_tags() -> None:
    raw = {"topic": [" 预算 ", "预算", "#Locket", "locket", "", "x" * 60], "person": ["老王"], "bogus": ["y"]}
    tags = normalize_tags(raw)
    assert ("topic", "预算") in tags and ("topic", "Locket") in tags
    assert sum(1 for t, v in tags if t == "topic") == 3
    assert all(len(v) <= 40 for _, v in tags)
    assert not any(t == "bogus" for t, _ in tags)


def test_voiceprint_crud(store: Store) -> None:
    assert store.get_voiceprint("me") is None
    store.set_voiceprint("me", b"\x00" * 16, 4, "campplus")
    store.set_voiceprint("me", b"\x01" * 16, 4, "campplus")
    vec, dim, model, _ = store.get_voiceprint("me") or (b"", 0, "", "")
    assert vec == b"\x01" * 16 and dim == 4
    assert store.delete_voiceprint("me") is True
    assert store.get_voiceprint("me") is None


# --- v1 迁移 ---

V1 = """
CREATE TABLE sources (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN ('device','mic','file','agent','system')));
CREATE TABLE audio (id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id), path TEXT NOT NULL,
    started_at TEXT NOT NULL, duration_s REAL NOT NULL, keep INTEGER NOT NULL DEFAULT 0);
CREATE TABLE segments (id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id),
    audio_id INTEGER REFERENCES audio(id) ON DELETE SET NULL, started_at TEXT NOT NULL, ended_at TEXT NOT NULL,
    language TEXT, text TEXT NOT NULL);
CREATE VIRTUAL TABLE segments_fts USING fts5(text, content='segments', content_rowid='id', tokenize='trigram');
CREATE TRIGGER segments_ai AFTER INSERT ON segments BEGIN
    INSERT INTO segments_fts(rowid, text) VALUES (new.id, new.text); END;
CREATE TABLE memories (id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id),
    created_at TEXT NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('summary','observation','profile')),
    text TEXT NOT NULL, covers_from TEXT, covers_to TEXT, confidence REAL);
CREATE VIRTUAL TABLE memories_fts USING fts5(text, content='memories', content_rowid='id', tokenize='trigram');
CREATE TRIGGER memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, text) VALUES (new.id, new.text); END;
INSERT INTO sources VALUES (1, 'desk', 'device'), (2, 'locket', 'system');
INSERT INTO segments(source_id, started_at, ended_at, language, text)
    VALUES (1, '2026-11-24T10:00:00.000+00:00', '2026-11-24T10:00:03.000+00:00', 'zh', '迁移前的转写内容');
INSERT INTO memories(source_id, created_at, kind, text) VALUES (2, '2026-11-24T10:05:00.000+00:00', 'summary', '迁移前的摘要内容');
PRAGMA user_version = 1;
"""


def test_migrates_v1_database(tmp_path: Path) -> None:
    db = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(db)
    conn.executescript(V1)
    conn.close()
    s = Store(db, tmp_path / "audio")
    assert s.search("迁移前的转写")[0].speaker is None
    assert s.search("迁移前的摘要")[0].kind == "summary"
    add_conv(s, "迁移后新增的交谈", ["新主题"], [])
    assert s.search(topic="新主题")[0].kind == "conversation"
    mid = s.search("迁移前的摘要")[0].id
    s.delete([mid])
    assert s.search("迁移前的摘要") == []
    s.close()
    assert sqlite3.connect(db).execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    # 再次打开不重复迁移
    Store(db, tmp_path / "audio").close()
