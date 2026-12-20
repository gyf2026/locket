import sqlite3
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from locket_server.store import SCHEMA_VERSION, Store
from locket_server.timeutil import file_stamp, to_iso, utcnow

T0 = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


def add_audio_file(store: Store, source_id: int, at: datetime, keep: bool = False) -> int:
    name = f"{file_stamp(at)}_mic.wav"
    (store.audio_dir / name).write_bytes(b"RIFF....")
    audio_id = store.add_audio(source_id, name, at, 1.0)
    if keep:
        store.set_keep(audio_id, True)
    return audio_id


def test_recording_receipts_are_purged_after_the_retention_period(store: Store) -> None:
    source = store.ensure_source("desk", "device")
    store.save_recording(source, "a" * 24, "d1", "a.wav", T0, 10.0, "zh", [])
    store.save_recording(source, "b" * 24, "d2", "b.wav", T0, 10.0, "zh", [])
    # 保留期按「回执写入时间」算,不是录音时间:离线很久的录音今天补传,回执也要留够 30 天
    store._conn.execute(
        "UPDATE recording_receipts SET created_at = ? WHERE recording_id = ?",
        (to_iso(utcnow() - timedelta(days=40)), "a" * 24),
    )
    assert store.purge_receipts(utcnow() - timedelta(days=30)) == 1
    assert store.recording_receipt(source, "a" * 24) is None
    assert store.recording_receipt(source, "b" * 24) == "d2"  # 没到期的照常去重
    assert store.purge_receipts(utcnow() - timedelta(days=30)) == 0


def test_migration_from_v17_backfills_receipt_times(tmp_path: Path) -> None:
    db = tmp_path / "db.sqlite3"
    old = Store(db, tmp_path / "audio")
    source = old.ensure_source("desk", "device")
    old.save_recording(source, "a" * 24, "d1", "a.wav", T0, 10.0, "zh", [])
    old._conn.execute("ALTER TABLE recording_receipts DROP COLUMN created_at")
    old._conn.execute("PRAGMA user_version = 17")
    old.close()

    migrated = Store(db, tmp_path / "audio")
    try:
        assert int(migrated._query("PRAGMA user_version")[0][0]) == SCHEMA_VERSION
        row = migrated._query("SELECT created_at FROM recording_receipts WHERE recording_id = ?", ("a" * 24,))[0]
        assert row["created_at"]  # 旧回执从迁移时刻起算,不会一升级就被清掉
        assert migrated.purge_receipts(utcnow() - timedelta(days=30)) == 0
    finally:
        migrated.close()


def test_current_schema_repairs_missing_upload_queue(tmp_path: Path) -> None:
    db = tmp_path / "db.sqlite3"
    audio_dir = tmp_path / "audio"
    initial = Store(db, audio_dir)
    initial.close()

    conn = sqlite3.connect(db)
    conn.execute("DROP TABLE audio_transcription_queue")
    conn.commit()
    conn.close()

    repaired = Store(db, audio_dir)
    try:
        assert repaired._query(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'audio_transcription_queue'"
        )
    finally:
        repaired.close()


# --- 1.2 表、来源、检索 ---


def test_wal_mode(store: Store) -> None:
    assert store.journal_mode() == "wal"


def test_source_is_idempotent(store: Store) -> None:
    a = store.ensure_source("desk", "device")
    b = store.ensure_source("desk", "device")
    assert a == b


def test_add_segment_and_search_chinese(store: Store) -> None:
    src = store.ensure_source("mic", "mic")
    store.add_segment(src, None, T0, T0 + timedelta(seconds=3), "zh", "下午三点和设计团队开会讨论原型")
    store.add_segment(src, None, T0, T0, "en", "buy some milk on the way home")
    hits = store.search("设计团队")
    assert [h.text for h in hits] == ["下午三点和设计团队开会讨论原型"]
    assert hits[0].source == "mic"
    assert hits[0].kind == "segment"
    assert hits[0].id.startswith("s:")


def test_search_short_query_falls_back_to_like(store: Store) -> None:
    src = store.ensure_source("mic", "mic")
    store.add_segment(src, None, T0, T0, "zh", "明天开会")
    assert len(store.search("开会")) == 1
    assert len(store.search("会")) == 1


def test_search_english_case_insensitive(store: Store) -> None:
    src = store.ensure_source("mic", "mic")
    store.add_segment(src, None, T0, T0, "en", "Meeting with Alice about the Budget")
    assert len(store.search("budget")) == 1
    assert len(store.search("alice budget")) == 1
    assert len(store.search("alice carol")) == 0


def test_search_handles_quotes_and_operators(store: Store) -> None:
    src = store.ensure_source("mic", "mic")
    store.add_segment(src, None, T0, T0, "en", 'he said "NOT OR AND" loudly')
    assert len(store.search('"NOT OR')) == 1


def test_search_time_filter_and_memories(store: Store) -> None:
    src = store.ensure_source("mic", "mic")
    agent = store.ensure_source("claude", "agent")
    store.add_segment(src, None, T0, T0, "zh", "早上讨论预算")
    store.add_segment(src, None, T0 + timedelta(hours=5), T0 + timedelta(hours=5), "zh", "下午讨论预算")
    store.add_memory(agent, "observation", "用户在控制预算", created_at=T0 + timedelta(hours=6))
    hits = store.search("预算", since=T0 + timedelta(hours=1))
    assert {h.text for h in hits} == {"下午讨论预算", "用户在控制预算"}
    obs = [h for h in hits if h.kind == "observation"][0]
    assert obs.source == "claude" and obs.source_kind == "agent"


def test_search_limit_newest_first(store: Store) -> None:
    src = store.ensure_source("mic", "mic")
    for i in range(5):
        store.add_segment(src, None, T0 + timedelta(minutes=i), T0, "zh", f"第{i}次提到咖啡")
    hits = store.search("咖啡", limit=2)
    assert [h.text for h in hits] == ["第4次提到咖啡", "第3次提到咖啡"]


def test_recent_returns_window_oldest_first(store: Store) -> None:
    src = store.ensure_source("mic", "mic")
    store.add_segment(src, None, T0 - timedelta(hours=2), T0, "zh", "很久以前")
    store.add_segment(src, None, T0 - timedelta(minutes=10), T0, "zh", "十分钟前")
    store.add_segment(src, None, T0 - timedelta(minutes=1), T0, "zh", "一分钟前")
    items = store.recent(30, now=T0)
    assert [i.text for i in items] == ["十分钟前", "一分钟前"]


def test_memories_by_kind_latest(store: Store) -> None:
    sys_src = store.ensure_source("locket", "system")
    store.add_memory(sys_src, "profile", "旧画像", created_at=T0)
    store.add_memory(sys_src, "profile", "新画像", created_at=T0 + timedelta(days=1))
    assert [m.text for m in store.memories(kinds=["profile"], limit=1)] == ["新画像"]


def test_invalid_memory_kind_rejected(store: Store) -> None:
    src = store.ensure_source("x", "agent")
    with pytest.raises(sqlite3.IntegrityError):
        store.add_memory(src, "rumor", "x")


def test_segments_after_cursor(store: Store) -> None:
    src = store.ensure_source("mic", "mic")
    a = store.add_segment(src, None, T0, T0, "zh", "一")
    b = store.add_segment(src, None, T0, T0, "zh", "二")
    assert [s.text for s in store.segments_after(a)] == ["二"]
    assert store.segments_after(b) == []


def test_list_sources_with_counts(store: Store) -> None:
    mic = store.ensure_source("mic", "mic")
    store.ensure_source("claude", "agent")
    store.add_segment(mic, None, T0, T0, "zh", "你好")
    rows = {s.name: s for s in store.list_sources()}
    assert rows["mic"].items == 1
    assert rows["claude"].items == 0


def test_tokens_hash_only(store: Store) -> None:
    token = store.add_token("claude", ["read", "write"])
    raw = sqlite3.connect(store.db_path).execute("select hash from tokens").fetchone()[0]
    assert token not in raw
    principal = store.verify_token(token)
    assert principal is not None and principal.name == "claude"
    assert principal.scopes == frozenset({"read", "write"})
    assert store.verify_token("wrong") is None


def test_token_revoke_and_duplicate(store: Store) -> None:
    token = store.add_token("cursor", ["read"])
    with pytest.raises(ValueError):
        store.add_token("cursor", ["read"])
    assert store.revoke_token("cursor") is True
    assert store.verify_token(token) is None
    assert [t.name for t in store.list_tokens()] == ["cursor"]


def test_token_scope_validated(store: Store) -> None:
    with pytest.raises(ValueError):
        store.add_token("x", ["owner"])  # 网页和 MCP 不能创建 owner 令牌
    owner = store.verify_token(store.add_token("me", ["owner"], allow_owner=True))
    assert owner is not None and owner.scopes == frozenset({"owner", "read", "write", "delete", "admin"})
    assert store.verify_token(store.add_token("agent", ["read", "admin"])).scopes == frozenset({"read", "admin"})


def test_admin_log_keeps_latest(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("locket_server.store.ADMIN_LOG_KEEP", 3)
    for i in range(5):
        store.add_admin_log("claude", "set_mic", f"enabled={i}")
    log = store.admin_log()
    assert [e["detail"] for e in log] == ["enabled=4", "enabled=3", "enabled=2"]
    assert log[0]["actor"] == "claude"


def test_runtime_status_and_jobs(store: Store) -> None:
    store.set_status("serve", {"pid": 1})
    assert store.get_status()["serve"]["value"] == {"pid": 1}
    assert store.get_job("summarize") is None
    store.set_job("summarize", T0, "42")
    job = store.get_job("summarize")
    assert job is not None and job.cursor == "42"


# --- 1.3 录音清理 ---


def test_purge_old_audio_keeps_marked(store: Store) -> None:
    src = store.ensure_source("mic", "mic")
    old = add_audio_file(store, src, T0 - timedelta(hours=25))
    kept = add_audio_file(store, src, T0 - timedelta(hours=30), keep=True)
    fresh = add_audio_file(store, src, T0 - timedelta(hours=1))
    seg = store.add_segment(src, old, T0, T0, "zh", "文字保留")
    removed = store.purge_audio(now=T0, max_age_hours=24)
    assert removed == 1
    names = {p.name for p in store.audio_dir.iterdir()}
    assert len(names) == 2
    assert store.audio_path(kept) is not None and store.audio_path(fresh) is not None
    assert store.audio_path(old) is None
    # 转写文本不随录音删除
    assert store.search("文字保留")[0].id == f"s:{seg}"


def test_purge_removes_orphan_files(store: Store) -> None:
    orphan = store.audio_dir / "stray.wav"
    orphan.write_bytes(b"x")
    import os

    old = (T0 - timedelta(hours=48)).timestamp()
    os.utime(orphan, (old, old))
    store.purge_audio(now=T0, max_age_hours=24)
    assert not orphan.exists()


def test_purge_survives_missing_file(store: Store) -> None:
    src = store.ensure_source("mic", "mic")
    aid = store.add_audio(src, "gone.wav", T0 - timedelta(hours=30), 1.0)
    assert store.purge_audio(now=T0, max_age_hours=24) == 1
    assert store.audio_path(aid) is None


# --- 1.4 删除与备份 ---


def test_delete_by_ids_removes_audio_too(store: Store) -> None:
    src = store.ensure_source("mic", "mic")
    aid = add_audio_file(store, src, T0)
    seg = store.add_segment(src, aid, T0, T0, "zh", "删掉这句话")
    mem = store.add_memory(src, "summary", "删掉这条摘要")
    counts = store.delete([f"s:{seg}", f"m:{mem}", "m:9999"])
    assert counts == {"segments": 1, "memories": 1}
    assert store.search("删掉这") == []
    assert list(store.audio_dir.iterdir()) == []


def test_delete_rejects_bad_ids(store: Store) -> None:
    with pytest.raises(ValueError):
        store.delete(["12"])


def test_delete_range(store: Store) -> None:
    src = store.ensure_source("mic", "mic")
    store.add_segment(src, None, T0 - timedelta(hours=2), T0, "zh", "范围外的内容")
    aid = add_audio_file(store, src, T0 + timedelta(minutes=5))
    store.add_segment(src, aid, T0 + timedelta(minutes=5), T0, "zh", "范围内的内容")
    store.add_memory(src, "summary", "范围内的摘要", created_at=T0 + timedelta(minutes=20))
    counts = store.delete_range(T0, T0 + timedelta(hours=1))
    assert counts == {"segments": 1, "memories": 1, "audio": 1}
    assert [h.text for h in store.search("内容")] == ["范围外的内容"]
    assert list(store.audio_dir.iterdir()) == []


def test_fts_index_follows_delete(store: Store) -> None:
    src = store.ensure_source("mic", "mic")
    seg = store.add_segment(src, None, T0, T0, "zh", "秘密计划")
    store.delete([f"s:{seg}"])
    assert store.search("秘密计划") == []


def test_backup_is_consistent_copy(store: Store, tmp_path: Path) -> None:
    src = store.ensure_source("mic", "mic")
    store.add_segment(src, None, T0, T0, "zh", "需要备份的内容")
    out = store.backup(tmp_path / "b" / "copy.sqlite3")
    copy = Store(out, tmp_path / "audio2")
    assert copy.search("需要备份")[0].text == "需要备份的内容"
    copy.close()


def test_reopen_keeps_data(tmp_path: Path) -> None:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    src = s.ensure_source("mic", "mic")
    s.add_segment(src, None, T0, T0, "zh", "重启后还在")
    s.close()
    s2 = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    assert len(s2.search("重启后")) == 1
    s2.close()


def test_stats(store: Store) -> None:
    src = store.ensure_source("mic", "mic")
    add_audio_file(store, src, T0)
    store.add_segment(src, None, T0, T0, "zh", "统计")
    store.add_memory(src, "summary", "摘要", created_at=T0)
    st = store.stats()
    assert st["segments"] == 1
    assert st["memories"]["summary"] == 1
    assert st["audio_files"] == 1 and st["audio_bytes"] > 0
    assert st["last_segment_at"] is not None


def test_memory_sources_and_search_by_source(store: Store) -> None:
    from locket_server.store import Segment

    mic = store.ensure_source("mic", "mic")
    phone = store.ensure_source("phone-iphone", "device")
    kiro = store.ensure_source("kiro", "agent")
    sys_src = store.ensure_source("locket", "system")

    s1 = store.add_segment(mic, None, T0, T0 + timedelta(seconds=10), "zh", "用电脑麦克风讨论方案")
    store.merge_heard_by([s1], ["phone-iphone"])
    seg_row = Segment(s1, "mic", T0.isoformat(), (T0 + timedelta(seconds=10)).isoformat(), "zh", "用电脑麦克风讨论方案")
    assert store.save_summary(sys_src, [seg_row], T0 + timedelta(minutes=1), 0, "summary", "方案讨论摘要", "方案讨论", {}, {})
    store.add_memory(kiro, "activity", "在 Kiro 里完成了前端模块", created_at=T0 + timedelta(minutes=2))

    # 删除原始转写后,摘要依然保留来源归因
    store.delete([f"s:{s1}"])
    mic_hits = store.search(source="mic")
    assert [m.title for m in mic_hits] == ["方案讨论"]
    assert {s["name"] for s in mic_hits[0].sources or []} == {"mic", "phone-iphone"}

    phone_hits = store.search(source="phone-iphone")
    assert [m.title for m in phone_hits] == ["方案讨论"]

    kiro_hits = store.search(source="kiro")
    assert len(kiro_hits) == 1 and kiro_hits[0].kind == "activity"
    assert kiro_hits[0].sources == [{"name": "kiro", "kind": "agent"}]

    counts = {c["name"]: c for c in store.source_counts()}
    assert counts["mic"]["memories"] == 1 and counts["mic"]["segments"] == 0
    assert counts["phone-iphone"]["memories"] == 1
    assert counts["kiro"]["memories"] == 1 and counts["kiro"]["kind"] == "agent"


def test_migrate_v7_to_v8_backfills_memory_sources(tmp_path: Path) -> None:
    from locket_server.store import SCHEMA_VERSION

    db = tmp_path / "v7.sqlite3"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE sources (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, kind TEXT NOT NULL);
        CREATE TABLE audio (id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL, path TEXT NOT NULL, started_at TEXT NOT NULL, duration_s REAL NOT NULL, voice_source TEXT NOT NULL DEFAULT '', keep INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE segments (id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL, audio_id INTEGER, started_at TEXT NOT NULL, ended_at TEXT NOT NULL, language TEXT, text TEXT NOT NULL, speaker TEXT, speaker_label TEXT, speaker_confirmed INTEGER NOT NULL DEFAULT 0, heard_by TEXT);
        CREATE TABLE memories (id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL, created_at TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, covers_from TEXT, covers_to TEXT, confidence REAL, title TEXT, details TEXT, edited_at TEXT, edited_by TEXT);
        CREATE TABLE summary_state (memory_id INTEGER PRIMARY KEY, linked INTEGER NOT NULL DEFAULT 0, revision INTEGER NOT NULL DEFAULT 0, refreshed_at TEXT);
        CREATE TABLE summary_segments (memory_id INTEGER NOT NULL, segment_id INTEGER NOT NULL, PRIMARY KEY (memory_id, segment_id));
        INSERT INTO sources(id, name, kind) VALUES (1, 'mic', 'mic'), (2, 'esp', 'device'), (3, 'locket', 'system'), (4, 'kiro', 'agent');
        INSERT INTO segments(id, source_id, started_at, ended_at, text, heard_by) VALUES
            (1, 1, '2026-12-01T10:00:00+00:00', '2026-12-01T10:01:00+00:00', '第一句', 'esp'),
            (2, 2, '2026-12-01T12:00:00+00:00', '2026-12-01T12:01:00+00:00', '第二句', NULL);
        INSERT INTO memories(id, source_id, created_at, kind, text, covers_from, covers_to) VALUES
            (10, 3, '2026-12-01T10:05:00+00:00', 'summary', '关联摘要', '2026-12-01T10:00:00+00:00', '2026-12-01T10:01:00+00:00'),
            (11, 3, '2026-12-01T12:05:00+00:00', 'conversation', '时间段交谈', '2026-12-01T12:00:00+00:00', '2026-12-01T12:02:00+00:00'),
            (12, 4, '2026-12-01T13:00:00+00:00', 'observation', 'Agent 观察', NULL, NULL);
        INSERT INTO summary_state(memory_id, linked) VALUES (10, 1);
        INSERT INTO summary_segments(memory_id, segment_id) VALUES (10, 1);
        PRAGMA user_version = 7;
        """
    )
    conn.close()

    reopened = Store(db, tmp_path / "audio")
    try:
        assert sqlite3.connect(db).execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        by_id = {m.id: m for m in reopened.get_items(["m:10", "m:11", "m:12"])}
        assert {s["name"] for s in by_id["m:10"].sources or []} == {"mic", "esp"}
        assert [s["name"] for s in by_id["m:11"].sources or []] == ["esp"]
        assert [s["name"] for s in by_id["m:12"].sources or []] == ["kiro"]
    finally:
        reopened.close()


# --- 写锁:别的进程占着锁时退避重试 ---


def test_write_waits_for_a_lock_held_by_another_process(store: Store) -> None:
    """另一个进程(例如 stdio 模式的 MCP)占着写锁时,写事务退避重试,而不是直接抛 locked。"""
    store._conn.execute("PRAGMA busy_timeout = 50")  # 缩短单次等待,免得测试等满 5 秒
    holding = threading.Event()
    released = threading.Event()

    def hold_then_release() -> None:  # sqlite 连接只能在创建它的线程里用,所以在子线程里开
        holder = sqlite3.connect(store.db_path, isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")
        holding.set()
        time.sleep(0.5)
        holder.execute("COMMIT")
        holder.close()
        released.set()

    threading.Thread(target=hold_then_release, daemon=True).start()
    assert holding.wait(5)
    store.set_status("probe", {"ok": True})  # 锁在 0.5 秒后放开,前两次尝试都会失败
    assert released.wait(5)
    assert store.get_status()["probe"]["value"] == {"ok": True}


def test_write_gives_up_after_the_retries(store: Store) -> None:
    store._conn.execute("PRAGMA busy_timeout = 50")
    holder = sqlite3.connect(store.db_path, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    try:
        started = time.monotonic()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            store.set_status("probe", {"ok": True})
        assert time.monotonic() - started >= 0.3 + 0.6 + 1.2  # 三次退避都等过
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    store.set_status("probe", {"ok": True})  # 锁放开后照常能写
    assert store.get_status()["probe"]["value"] == {"ok": True}
