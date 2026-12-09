"""记忆修改(需求 21):数据库 v3 迁移、修改历史与恢复、业务层权限与校验。"""

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from locket_server.service import InvalidInput, MemoryService, PermissionDenied
from locket_server.store import SCHEMA_VERSION, Principal, Store

T0 = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)
WRITER = Principal("kiro", frozenset({"read", "write"}))
READER = Principal("viewer", frozenset({"read"}))


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


@pytest.fixture
def service(store: Store) -> MemoryService:
    return MemoryService(store, ZoneInfo("Asia/Shanghai"), now_fn=lambda: T0 + timedelta(hours=1))


def add_conv(store: Store) -> str:
    src = store.ensure_source("locket", "system")
    mid = store.add_memory(
        src, "conversation", "和老王讨论预算\n决定:预算定为十万\n我的待办:周五前发邮件",
        covers_from=T0, covers_to=T0 + timedelta(minutes=20), title="预算讨论",
        details={"decisions": ["预算定为十万"], "my_todos": ["周五前发邮件"]},
        tags={"topic": ["预算"], "person": ["老王"], "keyword": ["预算", "邮件"]},
    )  # fmt: skip
    return f"m:{mid}"


# ---- 迁移 ----

V2 = """
CREATE TABLE sources (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, kind TEXT NOT NULL);
CREATE TABLE memories (
    id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id), created_at TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('summary', 'conversation', 'observation', 'profile')),
    text TEXT NOT NULL, covers_from TEXT, covers_to TEXT, confidence REAL, title TEXT, details TEXT
);
CREATE VIRTUAL TABLE memories_fts USING fts5(text, content='memories', content_rowid='id', tokenize='trigram');
CREATE TRIGGER memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, text) VALUES (new.id, new.text); END;
CREATE TABLE memory_tags (
    memory_id INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    type TEXT NOT NULL, value TEXT NOT NULL COLLATE NOCASE, PRIMARY KEY (memory_id, type, value)
);
INSERT INTO sources VALUES (1, 'locket', 'system');
INSERT INTO memories(source_id, created_at, kind, text) VALUES (1, '2026-11-24T10:05:00.000+00:00', 'summary', '迁移前的摘要内容');
INSERT INTO memory_tags VALUES (1, 'topic', '旧主题');
PRAGMA user_version = 2;
"""


def test_migrates_v2_database(tmp_path: Path) -> None:
    db = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(db)
    conn.executescript(V2)
    conn.close()
    s = Store(db, tmp_path / "audio")
    found = s.search("迁移前的摘要")
    assert [i.tags for i in found] == [{"topic": ["旧主题"]}]  # 标签没有在重建表时被连带删除
    src = s.ensure_source("kiro", "agent")
    s.add_memory(src, "activity", "迁移后可以写入活动")
    s.update_memory("m:1", "owner", "测试", text="迁移后修改的摘要")
    assert s.search("修改的摘要")[0].edited_by == "owner"
    s.delete(["m:1"])
    assert s.tag_counts("topic") == []  # 外键级联仍然有效
    s.close()
    check = sqlite3.connect(db)
    assert check.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert check.execute("PRAGMA foreign_key_check").fetchall() == []
    check.close()
    Store(db, tmp_path / "audio").close()  # 再次打开不重复迁移


# ---- 存储 ----


def test_update_changes_text_tags_and_search(store: Store) -> None:
    mid = add_conv(store)
    store.update_memory(mid, "kiro", "老王其实是老李", text="和老李讨论预算", tags={"person": ["老李"]})
    assert store.search("老王讨论") == []
    item = store.search("老李讨论")[0]
    assert item.tags == {"topic": ["预算"], "person": ["老李"], "keyword": ["预算", "邮件"]}  # 没给的标签类型不变
    assert item.title == "预算讨论" and item.edited_by == "kiro" and item.edited_at
    assert store.tag_counts("person")[0]["value"] == "老李"


def test_history_and_revert(store: Store) -> None:
    mid = add_conv(store)
    store.update_memory(mid, "kiro", "改标题", title="新标题")
    store.update_memory(mid, "owner", "改正文", text="第二版正文")
    history = store.memory_history(mid)
    assert [h["editor"] for h in history] == ["owner", "kiro"]  # 从新到旧
    assert history[1]["before"]["title"] == "预算讨论" and history[0]["before"]["text"].startswith("和老王")
    store.revert_memory(mid, history[1]["id"], "owner")  # 回到第一次修改之前
    item = store.get_items([mid])[0]
    assert item.title == "预算讨论" and item.text.startswith("和老王") and item.tags and item.tags["person"] == ["老王"]
    assert store.memory_history(mid)[0]["reason"].startswith("恢复")  # 恢复本身也可以再恢复


def test_history_keeps_every_version(store: Store) -> None:
    mid = add_conv(store)
    for n in range(25):
        store.update_memory(mid, "kiro", "", text=f"版本 {n}")
    history = store.memory_history(mid)
    assert len(history) == 25
    assert history[0]["before"]["text"] == "版本 23" and history[-1]["before"]["text"].startswith("和老王")


def test_cannot_edit_segments_or_missing(store: Store) -> None:
    with pytest.raises(ValueError):
        store.update_memory("s:1", "kiro", "", text="x")
    with pytest.raises(ValueError):
        store.update_memory("m:999", "kiro", "", text="x")


# ---- 业务层 ----


def test_service_requires_write(service: MemoryService, store: Store) -> None:
    mid = add_conv(store)
    with pytest.raises(PermissionDenied):
        service.update_memory(READER, mid, text="x")


def test_service_rerenders_details(service: MemoryService, store: Store) -> None:
    mid = add_conv(store)
    item = service.get_items(WRITER, [mid])[0]
    assert item["body"] == "和老王讨论预算"  # 不含决定和待办的正文,用于修改
    out = service.update_memory(WRITER, mid, my_todos=["周四前发邮件"], reason="日期记错了")
    assert out["text"] == "和老王讨论预算\n决定:预算定为十万\n我的待办:周四前发邮件"
    assert out["details"]["my_todos"] == ["周四前发邮件"] and out["edited_by"] == "kiro"
    out = service.update_memory(WRITER, mid, text="和老王讨论明年预算")
    assert out["text"].startswith("和老王讨论明年预算\n决定:")


def test_service_validates(service: MemoryService, store: Store) -> None:
    mid = add_conv(store)
    with pytest.raises(InvalidInput):
        service.update_memory(WRITER, mid)  # 什么都没改
    with pytest.raises(InvalidInput):
        service.update_memory(WRITER, mid, text=" ")
    with pytest.raises(InvalidInput):
        service.update_memory(WRITER, "s:1", text="x")
    with pytest.raises(InvalidInput):
        service.update_memory(WRITER, "m:999", text="x")
    obs = service.add_observation(WRITER, "用户喜欢咖啡")
    with pytest.raises(InvalidInput):
        service.update_memory(WRITER, obs, decisions=["不适用"])  # 观察没有决定和待办
    assert service.update_memory(WRITER, obs, text="用户喜欢茶")["text"] == "用户喜欢茶"


def test_service_history_and_revert_are_local_times(service: MemoryService, store: Store) -> None:
    mid = add_conv(store)
    service.update_memory(WRITER, mid, title="新标题", reason="更准确")
    history = service.memory_history(WRITER, mid)
    assert history[0]["editor"] == "kiro" and history[0]["reason"] == "更准确" and history[0]["at"].endswith("+08:00")
    out = service.revert_memory(WRITER, mid, history[0]["id"])
    assert out["title"] == "预算讨论"


def test_migration_backs_up_first(tmp_path: Path) -> None:
    """升级数据库结构前先在 backups/ 里留一份原样的副本。"""
    db = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(db)
    conn.executescript(V2)
    conn.close()
    Store(db, tmp_path / "audio").close()
    backups = list((tmp_path / "backups").glob("before-v*.sqlite3"))
    assert len(backups) == 1
    old = sqlite3.connect(backups[0])
    assert old.execute("PRAGMA user_version").fetchone()[0] == 2
    assert old.execute("SELECT text FROM memories").fetchone()[0] == "迁移前的摘要内容"
    old.close()
    Store(db, tmp_path / "audio").close()
    assert len(list((tmp_path / "backups").glob("*.sqlite3"))) == 1  # 已是新版本,不再备份
