"""SQLite 存储:来源、录音、转写分段、记忆、令牌、运行状态。

一个 Store 持有一个连接,用锁串行化访问,可以在多个线程里使用。
另一个进程(例如 stdio 模式的 MCP)可以同时打开同一个文件,WAL 模式保证一写多读。
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any

from .corrections import MAX_CORRECTIONS, Correction, contains_term, correction_pairs, normalized
from .timeutil import from_iso, to_iso, utcnow

SCHEMA_VERSION = 10
MAX_PENDING_DEVICES = 32
SCOPES = frozenset({"read", "write", "delete", "admin"})  # 删除从写入中拆出(需求 25.2)
OWNER_SCOPE = "owner"  # 用户本人。只能用命令行创建(add_token 的 allow_owner),网页和 MCP 不能创建
ADMIN_LOG_KEEP = 200
SOURCE_KINDS = ("device", "mic", "file", "agent", "system")
MEMORY_KINDS = ("summary", "conversation", "observation", "profile", "activity")
TAG_TYPES = ("topic", "person", "keyword")
COMMITMENT_CATEGORIES = ("my_todos", "their_commitments", "decisions", "next")
SPEAKERS = ("me", "other")
MAX_TAGS_PER_TYPE = 10
MAX_TAG_CHARS = 40
MIN_FTS_QUERY = 3  # trigram 分词器至少需要 3 个字符
MAX_EDIT_VERSIONS = 20  # 每条记忆保留的修改历史条数
SEMANTIC_KINDS = ("summary", "conversation", "observation", "activity")  # 画像不建向量(需求 23.4)
MEMORIES_COLUMNS = f"""
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id),
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN {MEMORY_KINDS}),
    text TEXT NOT NULL,
    covers_from TEXT,
    covers_to TEXT,
    confidence REAL,
    title TEXT,
    details TEXT,
    edited_at TEXT,
    edited_by TEXT
"""

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN {SOURCE_KINDS})
);
CREATE TABLE IF NOT EXISTS audio (
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id),
    path TEXT NOT NULL,
    started_at TEXT NOT NULL,
    duration_s REAL NOT NULL,
    voice_source TEXT NOT NULL DEFAULT '',
    keep INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS audio_started ON audio(started_at);
CREATE TABLE IF NOT EXISTS recording_receipts (
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    recording_id TEXT NOT NULL,
    digest TEXT NOT NULL,
    PRIMARY KEY (source_id, recording_id)
);
CREATE TABLE IF NOT EXISTS segments (
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id),
    audio_id INTEGER REFERENCES audio(id) ON DELETE SET NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    language TEXT,
    text TEXT NOT NULL,
    speaker TEXT CHECK (speaker IN ('me', 'other')),
    speaker_label TEXT,
    speaker_confirmed INTEGER NOT NULL DEFAULT 0,
    heard_by TEXT
);
CREATE INDEX IF NOT EXISTS segments_started ON segments(started_at);
CREATE VIRTUAL TABLE IF NOT EXISTS segments_fts USING fts5(
    text, content='segments', content_rowid='id', tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS segments_ai AFTER INSERT ON segments BEGIN
    INSERT INTO segments_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS segments_ad AFTER DELETE ON segments BEGIN
    INSERT INTO segments_fts(segments_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TABLE IF NOT EXISTS memories ({MEMORIES_COLUMNS});
CREATE TABLE IF NOT EXISTS summary_state (
    memory_id INTEGER PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
    linked INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 0,
    refreshed_at TEXT
);
CREATE TABLE IF NOT EXISTS summary_segments (
    memory_id INTEGER NOT NULL REFERENCES summary_state(memory_id) ON DELETE CASCADE,
    segment_id INTEGER NOT NULL REFERENCES segments(id) ON DELETE CASCADE,
    PRIMARY KEY (memory_id, segment_id)
);
CREATE INDEX IF NOT EXISTS summary_segments_segment ON summary_segments(segment_id);
CREATE TABLE IF NOT EXISTS portable_imports (fingerprint TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS portable_segments (
    segment_id INTEGER PRIMARY KEY REFERENCES segments(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS summary_pending_segments (
    segment_id INTEGER PRIMARY KEY REFERENCES segments(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS memories_created ON memories(created_at);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    text, content='memories', content_rowid='id', tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE OF text ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, text) VALUES ('delete', old.id, old.text);
    INSERT INTO memories_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TABLE IF NOT EXISTS memory_edits (
    id INTEGER PRIMARY KEY,
    memory_id INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    at TEXT NOT NULL,
    editor TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    before_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS memory_edits_memory ON memory_edits(memory_id, id);
CREATE TABLE IF NOT EXISTS memory_corrections (
    memory_id INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    observed TEXT NOT NULL,
    canonical TEXT NOT NULL,
    PRIMARY KEY (memory_id, observed)
);
CREATE TABLE IF NOT EXISTS memory_vectors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id INTEGER NOT NULL UNIQUE REFERENCES memories(id) ON DELETE CASCADE,
    model TEXT NOT NULL,
    vector BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS memory_tags (
    memory_id INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    type TEXT NOT NULL CHECK (type IN {TAG_TYPES}),
    value TEXT NOT NULL COLLATE NOCASE,
    PRIMARY KEY (memory_id, type, value)
);
CREATE INDEX IF NOT EXISTS memory_tags_value ON memory_tags(type, value);
CREATE TABLE IF NOT EXISTS memory_sources (
    memory_id INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    source_id INTEGER NOT NULL REFERENCES sources(id),
    PRIMARY KEY (memory_id, source_id)
);
CREATE INDEX IF NOT EXISTS memory_sources_source ON memory_sources(source_id);
CREATE TABLE IF NOT EXISTS commitment_states (
    memory_id INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    category TEXT NOT NULL CHECK (category IN ('my_todos', 'their_commitments', 'decisions', 'next')),
    item_key TEXT NOT NULL,
    done INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (memory_id, category, item_key)
);
CREATE TABLE IF NOT EXISTS source_meta (
    source_name TEXT PRIMARY KEY,
    alias TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trash (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('memory', 'segment')),
    original_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    preview TEXT NOT NULL DEFAULT '',
    memory_kind TEXT NOT NULL DEFAULT '',
    source_name TEXT NOT NULL DEFAULT '',
    source_kind TEXT NOT NULL DEFAULT '',
    occurred_at TEXT NOT NULL,
    deleted_at TEXT NOT NULL,
    deleted_by TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS trash_deleted ON trash(deleted_at);
CREATE TABLE IF NOT EXISTS voice_samples (
    id INTEGER PRIMARY KEY,
    person TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    label TEXT NOT NULL DEFAULT '',
    vector BLOB NOT NULL,
    dim INTEGER NOT NULL,
    model TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS voiceprints (
    name TEXT PRIMARY KEY,
    vector BLOB NOT NULL,
    dim INTEGER NOT NULL,
    model TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tokens (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    hash TEXT NOT NULL UNIQUE,
    scopes TEXT NOT NULL,
    created_at TEXT NOT NULL,
    revoked_at TEXT,
    client TEXT NOT NULL DEFAULT '',
    via TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS admin_log (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS devices (
    device_id TEXT PRIMARY KEY,
    client_id TEXT,
    name TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL CHECK (state IN ('pending', 'approved')),
    code TEXT,
    challenge TEXT,
    pending_hash TEXT,
    code_expires_at TEXT,
    created_at TEXT NOT NULL,
    approved_at TEXT,
    last_seen_at TEXT
);
CREATE TABLE IF NOT EXISTS device_setup_links (
    hash TEXT PRIMARY KEY,
    expires_at TEXT NOT NULL,
    device_id TEXT REFERENCES devices(device_id) ON DELETE CASCADE,
    client_id TEXT,
    voice INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS runtime_status (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    name TEXT PRIMARY KEY,
    last_run_at TEXT,
    cursor TEXT
);
"""

# v1 -> v2:分段加说话人;记忆加 conversation 类型、标题和详情。
# memories 的 CHECK 约束要变,SQLite 只能重建表。
MIGRATE_V1_TO_V2 = """
BEGIN;
ALTER TABLE segments ADD COLUMN speaker TEXT CHECK (speaker IN ('me', 'other'));
DROP TRIGGER IF EXISTS memories_ai;
DROP TRIGGER IF EXISTS memories_ad;
ALTER TABLE memories RENAME TO memories_v1;
CREATE TABLE memories (
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id),
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('summary', 'conversation', 'observation', 'profile')),
    text TEXT NOT NULL,
    covers_from TEXT,
    covers_to TEXT,
    confidence REAL,
    title TEXT,
    details TEXT
);
INSERT INTO memories(id, source_id, created_at, kind, text, covers_from, covers_to, confidence)
    SELECT id, source_id, created_at, kind, text, covers_from, covers_to, confidence FROM memories_v1;
DROP TABLE memories_v1;
COMMIT;
"""

# v2 -> v3:记忆加 activity 类型和修改者、修改时间(需求 21、22)。CHECK 约束要变,只能重建表。
# 调用方先关闭外键检查:否则删除旧表会连带删除 memory_tags。
MIGRATE_V2_TO_V3 = f"""
BEGIN;
DROP TRIGGER IF EXISTS memories_ai;
DROP TRIGGER IF EXISTS memories_ad;
DROP TRIGGER IF EXISTS memories_au;
CREATE TABLE memories_v3 ({MEMORIES_COLUMNS});
INSERT INTO memories_v3(id, source_id, created_at, kind, text, covers_from, covers_to, confidence, title, details)
    SELECT id, source_id, created_at, kind, text, covers_from, covers_to, confidence, title, details FROM memories;
DROP TABLE memories;
ALTER TABLE memories_v3 RENAME TO memories;
COMMIT;
"""
# 记忆的时间点:摘要用它覆盖的起点,其他用创建时间
MEMORY_AT = "COALESCE(m.covers_from, m.created_at)"


@dataclass(frozen=True)
class MemoryItem:
    """检索结果。id 带前缀:s: 为转写分段,m: 为记忆。"""

    id: str
    kind: str
    text: str
    source: str
    source_kind: str
    at: str
    ended_at: str | None = None
    language: str | None = None
    confidence: float | None = None
    speaker: str | None = None
    title: str | None = None
    details: dict[str, Any] | None = None
    tags: dict[str, list[str]] | None = None
    edited_by: str | None = None
    edited_at: str | None = None
    speaker_label: str | None = None
    speaker_confirmed: bool | None = None
    needs_refresh: bool | None = None
    heard_by: list[str] | None = None  # 转写:还被哪些来源听到(合并重复后)
    has_audio: bool | None = None
    sources: list[dict[str, str]] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass(frozen=True)
class VoiceSample:
    id: int
    label: str
    vector: bytes
    dim: int
    model: str
    created_at: str
    person: str = 'me'
    source: str = ''


@dataclass(frozen=True)
class StoredSegment:
    """已入库的转写行,用于判断重叠合并。"""

    id: int
    source_id: int
    source: str
    audio_id: int | None
    started_at: str
    ended_at: str
    text: str
    heard_by: tuple[str, ...]


@dataclass(frozen=True)
class Segment:
    id: int
    source: str
    started_at: str
    ended_at: str
    language: str | None
    text: str
    speaker: str | None = None
    speaker_label: str | None = None


@dataclass(frozen=True)
class SourceInfo:
    name: str
    kind: str
    items: int
    last_at: str | None


@dataclass(frozen=True)
class Principal:
    """调用方身份:Agent 名称和权限范围。"""

    name: str
    scopes: frozenset[str]


@dataclass(frozen=True)
class TokenInfo:
    name: str
    scopes: list[str]
    created_at: str
    revoked_at: str | None
    client: str = ""
    via: str = ""
    created_by: str = ""


@dataclass(frozen=True)
class DeviceInfo:
    device_id: str
    name: str
    state: str
    approved: bool
    created_at: str
    approved_at: str | None
    last_seen_at: str | None


@dataclass(frozen=True)
class Pairing:
    code: str
    challenge: str
    token: str


@dataclass(frozen=True)
class Job:
    name: str
    last_run_at: str | None
    cursor: str | None


SegmentInput = tuple[datetime, datetime, str, str | None] | tuple[datetime, datetime, str, str | None, str | None]


def _segment_values(row: SegmentInput, language: str | None) -> tuple[str, str, str | None, str, str | None, str | None]:
    start, end, text, speaker, *labels = row
    return to_iso(start), to_iso(end), language, text, speaker, labels[0] if labels else None


class Store:
    def __init__(self, db_path: Path, audio_dir: Path) -> None:
        self.db_path = Path(db_path)
        self.audio_dir = Path(audio_dir)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._configure()
        check_fts_support(self._conn)
        migrated = self._migrate()
        self._conn.executescript(SCHEMA)
        self._migrate_voiceprints()
        if migrated:
            self._conn.execute("INSERT INTO memories_fts(memories_fts) VALUES ('rebuild')")
        self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    # ---- 连接管理 ----

    def _configure(self) -> None:
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA synchronous = NORMAL")

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def _query(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).fetchall()

    def _migrate(self) -> bool:
        """把旧版本数据库逐级升级到当前结构。返回是否做了迁移。"""
        version = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
        has_tables = self._conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'memories'").fetchone()
        if not has_tables or version >= SCHEMA_VERSION:
            return False
        steps: dict[int, str | Callable[[sqlite3.Connection], None]] = {
            1: MIGRATE_V1_TO_V2, 2: MIGRATE_V2_TO_V3, 3: _migrate_v3_to_v4, 4: _migrate_v4_to_v5, 5: _migrate_v5_to_v6,
            6: _migrate_v6_to_v7, 7: _migrate_v7_to_v8, 8: _migrate_v8_to_v9, 9: _migrate_v9_to_v10,
        }  # fmt: skip
        if version not in steps:
            raise RuntimeError(f"无法识别的数据库版本 {version}")
        self._backup_before_migration()
        self._conn.execute("PRAGMA foreign_keys = OFF")  # 重建表时不能触发级联删除
        try:
            while version < SCHEMA_VERSION:
                step = steps[version]
                if callable(step):
                    step(self._conn)
                else:
                    self._conn.executescript(step)
                version += 1
                self._conn.execute(f"PRAGMA user_version = {version}")
            if self._conn.execute("PRAGMA foreign_key_check").fetchone():
                raise RuntimeError("数据库迁移后外键检查失败")
        finally:
            self._conn.execute("PRAGMA foreign_keys = ON")
        return True

    def _backup_before_migration(self) -> None:
        """升级前在数据目录的 backups/ 里留一份原样的副本,升级出问题时可以找回。"""
        from .timeutil import file_stamp

        target = self.db_path.parent / "backups" / f"before-v{SCHEMA_VERSION}-{file_stamp(utcnow())}.sqlite3"
        target.parent.mkdir(parents=True, exist_ok=True)
        copy = sqlite3.connect(target)
        try:
            self._conn.backup(copy)
        finally:
            copy.close()

    def journal_mode(self) -> str:
        return str(self._query("PRAGMA journal_mode")[0][0])

    def close(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self._conn.close()

    def backup(self, dest: Path) -> Path:
        """在线备份,服务运行中也能得到一致的副本。"""
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        target = sqlite3.connect(dest)
        try:
            with self._lock:
                self._conn.backup(target)
        finally:
            target.close()
        return dest

    def auto_backup(
        self, backups_dir: Path, keep: int = 7, now: datetime | None = None, tz: tzinfo | None = None,
    ) -> Path | None:
        """每天最多创建一份 auto-YYYYMMDD-HHMMSS.sqlite3 快照，只保留最近 keep 份。"""
        backups_dir = Path(backups_dir)
        backups_dir.mkdir(parents=True, exist_ok=True)
        current = now or utcnow()
        local_dt = current.astimezone(tz) if tz is not None else current
        day_stamp = local_dt.strftime("%Y%m%d")
        if any(backups_dir.glob(f"auto-{day_stamp}-*.sqlite3")):
            return None
        stamp = local_dt.strftime("%Y%m%d-%H%M%S")
        created = self.backup(backups_dir / f"auto-{stamp}.sqlite3")
        autos = sorted(backups_dir.glob("auto-*.sqlite3"), key=lambda p: p.name, reverse=True)
        for stale in autos[max(1, keep):]:
            stale.unlink(missing_ok=True)
        return created

    def list_backups(self, backups_dir: Path) -> list[dict[str, Any]]:
        backups_dir = Path(backups_dir)
        if not backups_dir.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for path in backups_dir.glob("*.sqlite3"):
            if not path.is_file():
                continue
            stat = path.stat()
            kind = "auto" if path.name.startswith("auto-") else "migration" if path.name.startswith("before-") else "manual"
            modified = datetime.fromtimestamp(stat.st_mtime, tz=utcnow().tzinfo)
            out.append({
                "name": path.name,
                "bytes": int(stat.st_size),
                "modified_at": to_iso(modified),
                "kind": kind,
            })
        out.sort(key=lambda r: (r["modified_at"], r["name"]), reverse=True)
        return out

    # ---- 来源 ----

    def ensure_source(self, name: str, kind: str) -> int:
        with self._tx() as c:
            c.execute("INSERT OR IGNORE INTO sources(name, kind) VALUES (?, ?)", (name, kind))
            return int(c.execute("SELECT id FROM sources WHERE name = ?", (name,)).fetchone()[0])

    def list_sources(self) -> list[SourceInfo]:
        rows = self._query(
            """
            SELECT s.name, s.kind,
                   (SELECT COUNT(*) FROM segments WHERE source_id = s.id)
                 + (SELECT COUNT(*) FROM memories WHERE source_id = s.id) AS items,
                   MAX(COALESCE((SELECT MAX(started_at) FROM segments WHERE source_id = s.id), ''),
                       COALESCE((SELECT MAX(created_at) FROM memories WHERE source_id = s.id), '')) AS last_at
            FROM sources s ORDER BY s.name
            """
        )
        return [SourceInfo(r["name"], r["kind"], r["items"], r["last_at"] or None) for r in rows]

    # ---- 写入 ----

    def add_audio(
        self, source_id: int, filename: str, started_at: datetime, duration_s: float, voice_source: str = "",
    ) -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO audio(source_id, path, started_at, duration_s, voice_source) VALUES (?, ?, ?, ?, ?)",
                (source_id, filename, to_iso(started_at), duration_s, voice_source),
            )
            return int(cur.lastrowid or 0)

    def recording_upload_sources(self) -> set[str]:
        rows = self._query(
            "SELECT s.name FROM sources s WHERE EXISTS"
            " (SELECT 1 FROM recording_receipts r WHERE r.source_id = s.id)"
        )
        return {row["name"] for row in rows}

    def recording_receipt(self, source_id: int, recording_id: str) -> str | None:
        rows = self._query(
            "SELECT digest FROM recording_receipts WHERE source_id = ? AND recording_id = ?", (source_id, recording_id)
        )
        return rows[0]["digest"] if rows else None

    def save_recording(
        self, source_id: int, recording_id: str, digest: str, filename: str, started_at: datetime,
        seconds: float, language: str | None, utterances: Iterable[SegmentInput], voice_source: str = "",
    ) -> None:
        with self._lock:
            self._conn.execute("PRAGMA synchronous = FULL")
            try:
                with self._tx() as c:
                    c.execute("INSERT INTO recording_receipts VALUES (?, ?, ?)", (source_id, recording_id, digest))
                    audio = c.execute(
                        "INSERT INTO audio(source_id, path, started_at, duration_s, voice_source) VALUES (?, ?, ?, ?, ?)",
                        (source_id, filename, to_iso(started_at), seconds, voice_source),
                    )
                    c.executemany(
                        "INSERT INTO segments(source_id, audio_id, started_at, ended_at, language, text, speaker, speaker_label)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        [(source_id, audio.lastrowid, *_segment_values(row, language)) for row in utterances],
                    )
            finally:
                self._conn.execute("PRAGMA synchronous = NORMAL")

    def add_segment(
        self,
        source_id: int,
        audio_id: int | None,
        started_at: datetime,
        ended_at: datetime,
        language: str | None,
        text: str,
        speaker: str | None = None,
        speaker_label: str | None = None,
    ) -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO segments(source_id, audio_id, started_at, ended_at, language, text, speaker, speaker_label)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (source_id, audio_id, to_iso(started_at), to_iso(ended_at), language, text, speaker, speaker_label),
            )
            return int(cur.lastrowid or 0)

    def add_memory(
        self,
        source_id: int,
        kind: str,
        text: str,
        *,
        created_at: datetime | None = None,
        covers_from: datetime | None = None,
        covers_to: datetime | None = None,
        confidence: float | None = None,
        title: str | None = None,
        details: dict[str, Any] | None = None,
        tags: dict[str, list[str]] | None = None,
        source_ids: list[int] | None = None,
    ) -> int:
        with self._tx() as c:
            memory_id = self._insert_memory(
                c, source_id, kind, text, created_at or utcnow(), covers_from, covers_to, confidence, title, details,
            )
            self._insert_memory_tags(c, memory_id, tags)
            self._set_memory_sources(c, memory_id, source_ids or [source_id], source_id)
            return memory_id

    @staticmethod
    def _insert_memory(
        c: sqlite3.Connection, source_id: int, kind: str, text: str, created_at: datetime,
        covers_from: datetime | None, covers_to: datetime | None, confidence: float | None,
        title: str | None, details: dict[str, Any] | None,
    ) -> int:
        cur = c.execute(
            "INSERT INTO memories(source_id, created_at, kind, text, covers_from, covers_to, confidence,"
            " title, details) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (source_id, to_iso(created_at), kind, text, to_iso(covers_from) if covers_from else None,
             to_iso(covers_to) if covers_to else None, confidence, title,
             json.dumps(details, ensure_ascii=False) if details else None),
        )
        return int(cur.lastrowid or 0)

    @staticmethod
    def _insert_memory_tags(c: sqlite3.Connection, memory_id: int, tags: dict[str, list[str]] | None) -> None:
        c.executemany(
            "INSERT OR IGNORE INTO memory_tags(memory_id, type, value) VALUES (?, ?, ?)",
            [(memory_id, t, v) for t, v in normalize_tags(tags or {})],
        )

    @staticmethod
    def _set_memory_sources(
        c: sqlite3.Connection, memory_id: int, source_ids: Iterable[int], fallback_source_id: int
    ) -> None:
        ids = list(dict.fromkeys(source_ids)) or [fallback_source_id]
        c.execute("DELETE FROM memory_sources WHERE memory_id = ?", (memory_id,))
        c.executemany(
            "INSERT OR IGNORE INTO memory_sources(memory_id, source_id) VALUES (?, ?)",
            [(memory_id, sid) for sid in ids],
        )

    @staticmethod
    def _window_source_ids(c: sqlite3.Connection, segment_ids: list[int], fallback_source_id: int) -> list[int]:
        if not segment_ids:
            return [fallback_source_id]
        marks = ",".join("?" * len(segment_ids))
        rows = c.execute(f"SELECT source_id, heard_by FROM segments WHERE id IN ({marks})", segment_ids).fetchall()
        ids = [r[0] for r in rows]
        heard_names = list(dict.fromkeys(name for _, hb in rows for name in _split_names(hb)))
        if heard_names:
            hmarks = ",".join("?" * len(heard_names))
            ids.extend(r[0] for r in c.execute(f"SELECT id FROM sources WHERE name IN ({hmarks})", heard_names))
        return list(dict.fromkeys(ids)) or [fallback_source_id]

    def set_segment_speaker(self, ids: list[str], person: str) -> int:
        seg_ids, mem_ids = _split_ids(ids)
        if not seg_ids or mem_ids:
            raise ValueError("请选择转写片段")
        seg_ids = list(dict.fromkeys(seg_ids))
        marks = ",".join("?" * len(seg_ids))
        speaker, label = ("me", "me") if person == "me" else ("other", f"person:{person}")
        with self._tx() as c:
            rows = c.execute(
                f"SELECT id, speaker_label, speaker_confirmed FROM segments WHERE id IN ({marks})", seg_ids,
            ).fetchall()
            if len(rows) != len(seg_ids):
                raise ValueError("部分转写已删除，请刷新后重试")
            changed = [r[0] for r in rows if r[1] != label or not r[2]]
            if not changed:
                return 0
            changed_marks = ",".join("?" * len(changed))
            c.execute(
                f"UPDATE segments SET speaker = ?, speaker_label = ?, speaker_confirmed = 1"
                f" WHERE id IN ({changed_marks})", [speaker, label, *changed],
            )
            c.execute(
                "INSERT INTO summary_state(memory_id, revision)"
                " SELECT m.id, 1 FROM memories m JOIN sources src ON src.id = m.source_id"
                " LEFT JOIN summary_state st ON st.memory_id = m.id"
                " WHERE src.kind = 'system' AND m.kind IN ('summary', 'conversation') AND m.edited_at IS NULL"
                f" AND (EXISTS (SELECT 1 FROM summary_segments l WHERE l.memory_id = m.id AND l.segment_id IN ({changed_marks}))"
                " OR (COALESCE(st.linked, 0) = 0 AND EXISTS (SELECT 1 FROM segments s"
                f" WHERE s.id IN ({changed_marks}) AND s.started_at >= m.covers_from"
                " AND s.started_at < m.covers_to)))"
                " ON CONFLICT(memory_id) DO UPDATE SET revision = revision + 1", [*changed, *changed],
            )
            c.execute(
                "INSERT OR IGNORE INTO summary_pending_segments(segment_id)"
                " SELECT s.id FROM segments s WHERE (s.id <= (SELECT CAST(cursor AS INTEGER) FROM jobs"
                " WHERE name = 'summarize') OR EXISTS (SELECT 1 FROM portable_segments p WHERE p.segment_id = s.id))"
                f" AND s.id IN ({changed_marks})"
                " AND NOT EXISTS (SELECT 1 FROM summary_segments l WHERE l.segment_id = s.id)"
                " AND NOT EXISTS (SELECT 1 FROM memories m JOIN sources src ON src.id = m.source_id"
                " LEFT JOIN summary_state st ON st.memory_id = m.id"
                " WHERE src.kind = 'system' AND m.kind IN ('summary', 'conversation') AND COALESCE(st.linked, 0) = 0"
                " AND s.started_at >= m.covers_from AND s.started_at < m.covers_to)", changed,
            )
            return len(changed)

    def summary_refreshes(self, limit: int = 20) -> list[tuple[int, int]]:
        return [tuple(row) for row in self._query(
            "SELECT st.memory_id, st.revision FROM summary_state st JOIN memories m ON m.id = st.memory_id"
            " WHERE st.revision > 0 AND m.edited_at IS NULL ORDER BY st.memory_id LIMIT ?", (limit,),
        )]

    def unorganized_corrections(self, limit: int = 500) -> list[Segment]:
        rows = self._query(
            "SELECT s.id, src.name, s.started_at, s.ended_at, s.language, s.text, s.speaker, s.speaker_label"
            " FROM summary_pending_segments p JOIN segments s ON s.id = p.segment_id"
            " JOIN sources src ON src.id = s.source_id ORDER BY s.id LIMIT ?", (limit,),
        )
        return [Segment(*r) for r in rows]

    def summary_refresh_count(self) -> int:
        return int(self._query(
            "SELECT COUNT(*) FROM summary_state st JOIN memories m ON m.id = st.memory_id"
            " WHERE st.revision > 0 AND m.edited_at IS NULL",
        )[0][0])

    def summary_transcript(self, memory_id: str, limit: int = 500) -> list[MemoryItem]:
        mid = _memory_id(memory_id)
        rows = self._query(
            "SELECT m.covers_from, m.covers_to, st.linked FROM memories m"
            " LEFT JOIN summary_state st ON st.memory_id = m.id WHERE m.id = ?", (mid,),
        )
        if not rows:
            return []
        start, end, linked = rows[0]
        if linked:
            return self._segments_where(
                "s.id IN (SELECT segment_id FROM summary_segments WHERE memory_id = ?)", [mid], limit,
            )
        if start and end:
            return self._segments_where("s.started_at >= ? AND s.started_at < ?", [start, end], limit)
        return []

    def save_summary(
        self, source_id: int, window: list[Segment], now: datetime, cursor: int,
        kind: str, text: str, title: str | None, details: dict[str, Any], tags: dict[str, list[str]],
        refresh: tuple[int, int] | None = None, *, retry_skipped: bool = False,
    ) -> bool:
        with self._tx() as c:
            if refresh is None and not retry_skipped:
                row = c.execute("SELECT cursor FROM jobs WHERE name = 'summarize'").fetchone()
                if int((row[0] if row else None) or 0) != cursor:
                    return False
            if window:
                ids = [item.id for item in window]
                labels = c.execute(
                    f"SELECT id, speaker_label FROM segments WHERE id IN ({','.join('?' * len(ids))})", ids,
                )
                if dict(labels) != {item.id: item.speaker_label for item in window}:
                    return False
            if retry_skipped:
                selection = f"FROM summary_pending_segments WHERE segment_id IN ({','.join('?' * len(ids))})"
                if c.execute(f"SELECT COUNT(*) {selection}", ids).fetchone()[0] != len(ids):
                    return False
                c.execute(f"DELETE {selection}", ids)
            if refresh is not None:
                mid, revision = refresh
                updated = c.execute(
                    "UPDATE summary_state SET revision = 0, refreshed_at = ?"
                    " WHERE memory_id = ? AND revision = ? AND EXISTS"
                    " (SELECT 1 FROM memories WHERE id = ? AND edited_at IS NULL)",
                    (to_iso(now), mid, revision, mid),
                )
                if not updated.rowcount:
                    return False
                if text:
                    c.execute(
                        "UPDATE memories SET kind = ?, text = ?, title = ?, details = ? WHERE id = ?",
                        (kind, text, title, json.dumps(details, ensure_ascii=False) if details else None, mid),
                    )
                    c.execute("DELETE FROM memory_vectors WHERE memory_id = ?", (mid,))
                    c.execute("DELETE FROM memory_tags WHERE memory_id = ?", (mid,))
                    self._insert_memory_tags(c, mid, tags)
                    origin_ids = self._window_source_ids(c, [item.id for item in window], source_id)
                    self._set_memory_sources(c, mid, origin_ids, source_id)
            else:
                if text:
                    first = min(item.started_at for item in window)
                    last = max(item.ended_at for item in window)
                    mid = self._insert_memory(c, source_id, kind, text, now, from_iso(first), from_iso(last), None, title, details)
                    self._insert_memory_tags(c, mid, tags)
                    c.execute("INSERT INTO summary_state(memory_id, linked) VALUES (?, 1)", (mid,))
                    c.executemany("INSERT INTO summary_segments VALUES (?, ?)", [(mid, item.id) for item in window])
                    origin_ids = self._window_source_ids(c, [item.id for item in window], source_id)
                    self._set_memory_sources(c, mid, origin_ids, source_id)
                if not retry_skipped:
                    c.execute(
                        "INSERT INTO jobs(name, last_run_at, cursor) VALUES ('summarize', ?, ?)"
                        " ON CONFLICT(name) DO UPDATE SET last_run_at = excluded.last_run_at, cursor = excluded.cursor",
                        (to_iso(now), str(window[-1].id)),
                    )
            return True

    def known_vocabulary(self) -> list[str]:
        """已确认的说话人和重复出现的人物标签。"""
        rows = self._query(
            "SELECT name FROM ("
            " SELECT person AS name, MAX(id) AS recent, 0 AS priority FROM voice_samples GROUP BY person"
            " UNION ALL SELECT substr(speaker_label, 8), MAX(id), 0 FROM segments"
            " WHERE speaker_confirmed = 1 AND speaker_label LIKE 'person:%' GROUP BY speaker_label"
            " UNION ALL SELECT t.value, MAX(t.memory_id), 1 FROM memory_tags t JOIN memories m ON m.id = t.memory_id"
            " WHERE (t.type = 'person' OR (t.type IN ('topic', 'keyword') AND"
            "             (t.value LIKE '%公园' OR t.value LIKE '%广场' OR t.value LIKE '%机场'"
            "              OR t.value LIKE '%车站' OR t.value LIKE '%大厦' OR t.value LIKE '%大学'"
            "              OR t.value LIKE '%医院'))) GROUP BY t.value HAVING COUNT(*) >= 2 OR MAX(m.edited_at) IS NOT NULL"
            " ORDER BY priority, recent DESC LIMIT 180)"
        )
        return [row[0] for row in rows]

    def tag_counts(self, tag_type: str, since: datetime | None = None, limit: int = 100) -> list[dict[str, Any]]:
        """某类标签的取值、条目数和最近出现时间,按条目数从多到少。"""
        where, params = _time_filter(MEMORY_AT, since, None)
        rows = self._query(
            f"SELECT t.value, COUNT(*) AS n, MAX({MEMORY_AT}) AS last_at"
            " FROM memory_tags t JOIN memories m ON m.id = t.memory_id"
            f" WHERE t.type = ? {''.join(' AND ' + w for w in where)}"
            " GROUP BY t.value COLLATE NOCASE ORDER BY n DESC, last_at DESC LIMIT ?",
            [tag_type, *params, limit],
        )
        return [{"value": r[0], "count": r[1], "last": r[2]} for r in rows]

    def source_counts(self, since: datetime | None = None) -> list[dict[str, Any]]:
        """每个记忆来源的记忆数、转写数、别名备注和最近时间,按总条目数从多到少。"""
        since_iso = to_iso(since) if since else ""
        sources = self._query(
            "SELECT s.id, s.name, s.kind, COALESCE(m.alias, '') AS alias, COALESCE(m.note, '') AS note"
            " FROM sources s LEFT JOIN source_meta m ON m.source_name = s.name ORDER BY s.name"
        )
        by_id = {
            r["id"]: {
                "name": r["name"], "kind": r["kind"], "alias": r["alias"], "note": r["note"],
                "memories": 0, "segments": 0, "last": "",
            }
            for r in sources
        }
        id_by_name = {r["name"]: r["id"] for r in sources}
        mem_rows = self._query(
            f"SELECT eff.sid, COUNT(DISTINCT eff.mid) AS n, MAX(eff.at) AS last_at FROM ("
            f" SELECT ms.source_id AS sid, m.id AS mid, {MEMORY_AT} AS at"
            " FROM memory_sources ms JOIN memories m ON m.id = ms.memory_id"
            f" WHERE (? = '' OR {MEMORY_AT} >= ?)"
            f" UNION SELECT m.source_id AS sid, m.id AS mid, {MEMORY_AT} AS at"
            " FROM memories m"
            " WHERE NOT EXISTS (SELECT 1 FROM memory_sources ms2 WHERE ms2.memory_id = m.id)"
            f" AND (? = '' OR {MEMORY_AT} >= ?)"
            ") eff GROUP BY eff.sid",
            (since_iso, since_iso, since_iso, since_iso),
        )
        for r in mem_rows:
            entry = by_id.get(r["sid"])
            if entry:
                entry["memories"] = r["n"]
                if r["last_at"] and r["last_at"] > entry["last"]:
                    entry["last"] = r["last_at"]
        seg_rows = self._query(
            "SELECT source_id, COUNT(*) AS n, MAX(started_at) AS last_at FROM segments"
            " WHERE (? = '' OR started_at >= ?) GROUP BY source_id",
            (since_iso, since_iso),
        )
        for r in seg_rows:
            entry = by_id.get(r["source_id"])
            if entry:
                entry["segments"] += r["n"]
                if r["last_at"] and r["last_at"] > entry["last"]:
                    entry["last"] = r["last_at"]
        hb_rows = self._query(
            "SELECT source_id, heard_by, started_at FROM segments"
            " WHERE heard_by IS NOT NULL AND heard_by != '' AND (? = '' OR started_at >= ?)",
            (since_iso, since_iso),
        )
        for r in hb_rows:
            for name in _split_names(r["heard_by"]):
                sid = id_by_name.get(name)
                if sid is not None and sid != r["source_id"] and sid in by_id:
                    by_id[sid]["segments"] += 1
                    if r["started_at"] and r["started_at"] > by_id[sid]["last"]:
                        by_id[sid]["last"] = r["started_at"]
        out = [
            {**v, "last": v["last"] or None}
            for v in by_id.values()
            if v["memories"] > 0 or v["segments"] > 0 or v["alias"] or v["note"]
        ]
        out.sort(key=lambda r: r["name"])
        out.sort(key=lambda r: r["last"] or "", reverse=True)
        out.sort(key=lambda r: r["memories"] + r["segments"], reverse=True)
        return out

    def set_source_meta(self, name: str, alias: str = "", note: str = "", at: datetime | None = None) -> dict[str, Any]:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("来源名称不能为空")
        clean_alias = alias.strip()[:60]
        clean_note = note.strip()[:300]
        when = to_iso(at or utcnow())
        with self._tx() as c:
            if not clean_alias and not clean_note:
                c.execute("DELETE FROM source_meta WHERE source_name = ?", (clean_name,))
            else:
                c.execute(
                    "INSERT INTO source_meta(source_name, alias, note, updated_at) VALUES (?, ?, ?, ?)"
                    " ON CONFLICT(source_name) DO UPDATE SET alias=excluded.alias, note=excluded.note, updated_at=excluded.updated_at",
                    (clean_name, clean_alias, clean_note, when),
                )
        return {"name": clean_name, "alias": clean_alias, "note": clean_note}

    # ---- 读取 ----

    def search(
        self,
        query: str = "",
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 10,
        kinds: list[str] | None = None,
        topic: str | None = None,
        person: str | None = None,
        source: str | None = None,
        ids: list[int] | None = None,
        offset: int = 0,
    ) -> list[MemoryItem]:
        """按词或筛选条件检索。显式查询 segment 时 person 匹配说话人，否则匹配记忆人物标签。
        ids 用于过滤语义检索候选。"""
        items, _ = self.search_page(
            query, since=since, until=until, limit=limit, kinds=kinds,
            topic=topic, person=person, source=source, ids=ids, offset=offset,
        )
        return items

    def search_page(
        self,
        query: str = "",
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 10,
        kinds: list[str] | None = None,
        topic: str | None = None,
        person: str | None = None,
        source: str | None = None,
        ids: list[int] | None = None,
        offset: int = 0,
    ) -> tuple[list[MemoryItem], bool]:
        """分页检索，返回 (当前页条目, 是否还有更多)。"""
        terms = query.split()
        tagged = bool(topic or person or source or ids is not None)
        if not terms and not tagged and not kinds and not (since or until):
            return [], False
        offset = max(0, offset)
        fetch = max(1, limit) + offset + 1
        want_segments = (kinds is None or "segment" in kinds) and (
            (not tagged and bool(terms or kinds or since or until))
            or (
                not topic
                and ids is None
                and (kinds is None or kinds == ["segment"])
                and bool(person or source)
                and (kinds == ["segment"] or not person)
            )
        )
        mem_kinds = [k for k in kinds if k != "segment"] if kinds else None
        want_memories = mem_kinds is None or bool(mem_kinds)
        items: list[MemoryItem] = []
        if want_segments:
            items += self._search_segments(terms, since, until, fetch, person, source)
        if want_memories:
            items += self._search_memories(terms, since, until, fetch, mem_kinds, topic, person, source, ids)
        items.sort(key=lambda i: i.at, reverse=True)
        sliced = items[offset:]
        return sliced[:limit], len(sliced) > limit

    def recent(self, minutes: int, now: datetime | None = None) -> list[MemoryItem]:
        since = (now or utcnow()) - timedelta(minutes=minutes)
        items = self._segments_where("s.started_at >= ?", [to_iso(since)], 1000) + self._memories_where(
            f"{MEMORY_AT} >= ?", [to_iso(since)], 1000
        )
        items.sort(key=lambda i: i.at)
        return items

    def between(self, since: datetime, until: datetime, limit: int = 200) -> list[MemoryItem]:
        a, b = to_iso(since), to_iso(until)
        items = self._segments_where("s.started_at >= ? AND s.started_at < ?", [a, b], limit) + self._memories_where(
            f"{MEMORY_AT} >= ? AND {MEMORY_AT} < ?", [a, b], limit
        )
        items.sort(key=lambda i: i.at)
        return items[:limit]

    def memories(
        self,
        kinds: list[str] | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[MemoryItem]:
        where, params = _time_filter(MEMORY_AT, since, until)
        if kinds:
            where.append(f"m.kind IN ({','.join('?' * len(kinds))})")
            params.extend(kinds)
        items = self._memories_where(" AND ".join(where) or "1", params, limit, newest_first=True, offset=offset)
        return items

    def segments_after(self, last_id: int, limit: int = 500, *, for_summary: bool = False) -> list[Segment]:
        pending = " AND NOT EXISTS (SELECT 1 FROM portable_segments p WHERE p.segment_id = s.id)" if for_summary else ""
        rows = self._query(
            "SELECT s.id, src.name, s.started_at, s.ended_at, s.language, s.text, s.speaker, s.speaker_label"
            " FROM segments s JOIN sources src ON src.id = s.source_id"
            f" WHERE s.id > ?{pending} ORDER BY s.id LIMIT ?",
            (last_id, limit),
        )
        return [Segment(*r) for r in rows]

    # ---- 多输入源重叠合并(需求 27) ----

    def overlapping_segments(self, start: datetime, end: datetime, exclude_source_id: int) -> list[StoredSegment]:
        """时间区间和 [start, end] 相交、来自其他来源的转写行。"""
        rows = self._query(
            "SELECT s.id, s.source_id, src.name, s.audio_id, s.started_at, s.ended_at, s.text, s.heard_by"
            " FROM segments s JOIN sources src ON src.id = s.source_id"
            " WHERE s.source_id != ? AND s.started_at < ? AND s.ended_at > ? ORDER BY s.started_at, s.id",
            (exclude_source_id, to_iso(end), to_iso(start)),
        )
        return [StoredSegment(r[0], r[1], r[2], r[3], r[4], r[5], r[6], tuple(_split_names(r[7]))) for r in rows]

    def merge_heard_by(self, segment_ids: list[int], names: list[str]) -> None:
        """给这些转写行追加「还被谁听到」,已有的不重复,并同步到关联记忆的来源。"""
        clean = [n.replace(",", "_") for n in names if n]
        with self._tx() as c:
            for sid in segment_ids:
                row = c.execute("SELECT heard_by FROM segments WHERE id = ?", (sid,)).fetchone()
                if row is None:
                    continue
                merged = _split_names(row[0])
                merged += [n for n in clean if n not in merged]
                c.execute("UPDATE segments SET heard_by = ? WHERE id = ?", (",".join(merged) or None, sid))
            if clean and segment_ids:
                nmarks = ",".join("?" * len(clean))
                sids = [r[0] for r in c.execute(f"SELECT id FROM sources WHERE name IN ({nmarks})", clean)]
                if sids:
                    smarks = ",".join("?" * len(segment_ids))
                    mids = [
                        r[0]
                        for r in c.execute(
                            f"SELECT DISTINCT memory_id FROM summary_segments WHERE segment_id IN ({smarks})",
                            segment_ids,
                        )
                    ]
                    c.executemany(
                        "INSERT OR IGNORE INTO memory_sources(memory_id, source_id) VALUES (?, ?)",
                        [(mid, sid) for mid in mids for sid in sids],
                    )

    def replace_segments(
        self,
        old_ids: list[int],
        source_id: int,
        audio_id: int,
        rows: list[SegmentInput],
        language: str | None,
        heard_by: list[str],
        *,
        protect_confirmed: bool = False,
    ) -> list[int]:
        """原子替换重复转写。已确认说话人的转写及其同一录音由调用方保留。"""
        marks = ",".join("?" * len(old_ids))
        heard = ",".join(n.replace(",", "_") for n in dict.fromkeys(heard_by) if n) or None
        with self._tx() as c:
            if protect_confirmed and c.execute(
                f"SELECT 1 FROM segments s WHERE (s.id IN ({marks}) OR s.audio_id IN"
                f" (SELECT audio_id FROM segments WHERE id IN ({marks}))) AND (s.speaker_confirmed = 1"
                " OR s.id <= COALESCE((SELECT CAST(cursor AS INTEGER) FROM jobs WHERE name = 'summarize'), 0)) LIMIT 1",
                (*old_ids, *old_ids),
            ).fetchone():
                return []
            audio = [(r[0], r[1]) for r in c.execute(
                f"SELECT DISTINCT a.id, a.path FROM audio a JOIN segments s ON s.audio_id = a.id WHERE s.id IN ({marks})", old_ids)]  # fmt: skip
            c.execute(f"DELETE FROM segments WHERE id IN ({marks})", old_ids)
            self._delete_audio_rows(c, [a for a, _ in audio])
            ids = []
            for row in rows:
                cur = c.execute(
                    "INSERT INTO segments(source_id, audio_id, started_at, ended_at, language, text, speaker, speaker_label, heard_by)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (source_id, audio_id, *_segment_values(row, language), heard),
                )
                ids.append(int(cur.lastrowid or 0))
        for _, path in audio:
            self._unlink(path)
        return ids

    def _search_segments(
        self,
        terms: list[str],
        since: datetime | None,
        until: datetime | None,
        limit: int,
        person: str | None,
        source: str | None = None,
    ) -> list[MemoryItem]:
        where, params = _time_filter("s.started_at", since, until)
        if person:
            name = person.strip()
            if name.casefold() in {"me", "我"}:
                where.append("s.speaker = 'me'")
            else:
                where.append("s.speaker_label = ? COLLATE NOCASE")
                params.append(f"person:{name}")
        if source:
            where.append("(src.name = ? OR (',' || COALESCE(s.heard_by, '') || ',') LIKE ? ESCAPE '\\')")
            params.extend([source, f"%,{_escape_like(source)},%"])
        if terms:
            match_sql, match_params = _match_clause("s", "segments_fts", terms)
            where, params = [match_sql, *where], match_params + params
        return self._segments_where(" AND ".join(where) or "1", params, limit, newest_first=True)

    def _search_memories(
        self,
        terms: list[str],
        since: datetime | None,
        until: datetime | None,
        limit: int,
        kinds: list[str] | None = None,
        topic: str | None = None,
        person: str | None = None,
        source: str | None = None,
        ids: list[int] | None = None,
    ) -> list[MemoryItem]:
        where, params = _time_filter(MEMORY_AT, since, until)
        if ids is not None:
            if not ids:
                return []
            where.append(f"m.id IN ({','.join('?' * len(ids))})")
            params.extend(ids)
        if source:
            where.append(
                "(src.name = ? OR EXISTS (SELECT 1 FROM memory_sources ms JOIN sources msrc"
                " ON msrc.id = ms.source_id WHERE ms.memory_id = m.id AND msrc.name = ?))"
            )
            params.extend([source, source])
        if terms:
            for term in terms:
                match_sql, match_params = _match_clause("m", "memories_fts", [term])
                where.append(
                    f"({match_sql} OR m.title LIKE ? ESCAPE '\\' OR EXISTS"
                    " (SELECT 1 FROM memory_tags tag WHERE tag.memory_id = m.id AND tag.value LIKE ? ESCAPE '\\'))"
                )
                pattern = f"%{_escape_like(term)}%"
                params.extend([*match_params, pattern, pattern])
        if kinds:
            where.append(f"m.kind IN ({','.join('?' * len(kinds))})")
            params.extend(kinds)
        for tag_type, value in (("topic", topic), ("person", person)):
            if value:
                where.append(
                    "m.id IN (SELECT memory_id FROM memory_tags WHERE type = ? AND value = ? COLLATE NOCASE)"
                )
                params.extend([tag_type, value.strip()])
        return self._memories_where(" AND ".join(where) or "1", params, limit, newest_first=True)

    def transcript_between(self, since: datetime, until: datetime, limit: int, offset: int) -> list[MemoryItem]:
        return self._segments_where("s.started_at >= ? AND s.started_at < ?", [to_iso(since), to_iso(until)],
                                    limit, offset=offset)

    def _segments_where(
        self, where: str, params: list[Any], limit: int, newest_first: bool = False, offset: int = 0,
    ) -> list[MemoryItem]:
        order = "DESC" if newest_first else "ASC"
        rows = self._query(
            "SELECT s.id, s.text, s.started_at, s.ended_at, s.language, s.speaker, s.speaker_label, s.speaker_confirmed, s.heard_by, src.name, src.kind, a.path AS audio_path"
            " FROM segments s JOIN sources src ON src.id = s.source_id LEFT JOIN audio a ON s.audio_id = a.id"
            f" WHERE {where} ORDER BY s.started_at {order}, s.id {order} LIMIT ? OFFSET ?",
            [*params, limit, offset],
        )
        return [
            MemoryItem(
                id=f"s:{r['id']}",
                kind="segment",
                text=r["text"],
                source=r["name"],
                source_kind=r["kind"],
                at=r["started_at"],
                ended_at=r["ended_at"],
                language=r["language"],
                speaker=r["speaker"],
                speaker_label=r["speaker_label"],
                speaker_confirmed=True if r["speaker_confirmed"] else None,
                heard_by=_split_names(r["heard_by"]) or None,
                has_audio=bool(r["audio_path"] and (self.audio_dir / r["audio_path"]).is_file()),
            )
            for r in rows
        ]

    def _memories_where(
        self, where: str, params: list[Any], limit: int, newest_first: bool = False, offset: int = 0,
    ) -> list[MemoryItem]:
        order = "DESC" if newest_first else "ASC"
        rows = self._query(
            f"SELECT m.id, m.kind, m.text, {MEMORY_AT} AS at, m.covers_to, m.confidence, m.title, m.details,"
            " m.edited_by, m.edited_at, st.revision, src.name, src.kind AS skind"
            " FROM memories m JOIN sources src ON src.id = m.source_id"
            " LEFT JOIN summary_state st ON st.memory_id = m.id"
            f" WHERE {where} ORDER BY at {order}, m.id {order} LIMIT ? OFFSET ?",
            [*params, limit, max(0, offset)],
        )
        tags = self._tags_for([r["id"] for r in rows])
        mem_sources = self._sources_for([r["id"] for r in rows])
        return [
            MemoryItem(
                id=f"m:{r['id']}",
                kind=r["kind"],
                text=r["text"],
                source=r["name"],
                source_kind=r["skind"],
                at=r["at"],
                ended_at=r["covers_to"],
                confidence=r["confidence"],
                title=r["title"],
                details=json.loads(r["details"]) if r["details"] else None,
                tags=tags.get(r["id"]),
                edited_by=r["edited_by"],
                edited_at=r["edited_at"],
                needs_refresh=True if r["revision"] and not r["edited_at"] else None,
                sources=mem_sources.get(r["id"]) or [{"name": r["name"], "kind": r["skind"]}],
            )
            for r in rows
        ]

    def _sources_for(self, memory_ids: list[int]) -> dict[int, list[dict[str, str]]]:
        if not memory_ids:
            return {}
        rows = self._query(
            f"SELECT ms.memory_id, src.name, src.kind FROM memory_sources ms"
            f" JOIN sources src ON src.id = ms.source_id"
            f" WHERE ms.memory_id IN ({','.join('?' * len(memory_ids))}) ORDER BY src.name",
            memory_ids,
        )
        out: dict[int, list[dict[str, str]]] = {}
        for r in rows:
            out.setdefault(r[0], []).append({"name": r[1], "kind": r[2]})
        return out

    def _tags_for(self, memory_ids: list[int]) -> dict[int, dict[str, list[str]]]:
        if not memory_ids:
            return {}
        rows = self._query(
            f"SELECT memory_id, type, value FROM memory_tags WHERE memory_id IN ({','.join('?' * len(memory_ids))})"
            " ORDER BY rowid",
            memory_ids,
        )
        out: dict[int, dict[str, list[str]]] = {}
        for r in rows:
            out.setdefault(r[0], {}).setdefault(r[1], []).append(r[2])
        return out

    # ---- 录音 ----

    def set_keep(self, audio_id: int, keep: bool) -> None:
        with self._tx() as c:
            c.execute("UPDATE audio SET keep = ? WHERE id = ?", (int(keep), audio_id))

    def keep_segments(self, seg_ids: list[int], keep: bool) -> int:
        """按转写分段设置对应录音的保存标记。返回涉及的录音条数。"""
        if not seg_ids:
            return 0
        with self._tx() as c:
            audio_ids = [a for a, _ in _audio_of_segments(c, seg_ids)]
            if audio_ids:
                c.execute(
                    f"UPDATE audio SET keep = ? WHERE id IN ({','.join('?' * len(audio_ids))})",
                    [int(keep), *audio_ids],
                )
        return len(audio_ids)

    def audio_path(self, audio_id: int) -> Path | None:
        rows = self._query("SELECT path FROM audio WHERE id = ?", (audio_id,))
        return self.audio_dir / rows[0][0] if rows else None

    def segment_audio_path(self, segment_id: int) -> Path | None:
        """返回转写分段关联的录音文件真实路径;不存在或越界则返回 None。"""
        rows = self._query(
            "SELECT a.path FROM segments s JOIN audio a ON s.audio_id = a.id WHERE s.id = ?",
            (segment_id,),
        )
        if not rows or not rows[0]["path"]:
            return None
        base = self.audio_dir.resolve()
        resolved = (self.audio_dir / rows[0]["path"]).resolve()
        if not resolved.is_relative_to(base) or not resolved.is_file():
            return None
        return resolved

    def day_counts(self, since: datetime, until: datetime, tz: tzinfo) -> dict[str, dict[str, int]]:
        """按用户时区统计 [since, until) 内每天的记忆和转写分段数。"""
        a, b = to_iso(since), to_iso(until)
        counts: dict[str, dict[str, int]] = {}
        mem_rows = self._query(
            f"SELECT {MEMORY_AT} AS at FROM memories m"
            " WHERE m.kind IN ('activity', 'conversation', 'summary', 'observation')"
            f" AND {MEMORY_AT} >= ? AND {MEMORY_AT} < ?",
            (a, b),
        )
        for r in mem_rows:
            day = from_iso(r["at"]).astimezone(tz).date().isoformat()
            counts.setdefault(day, {"memories": 0, "segments": 0})["memories"] += 1
        seg_rows = self._query(
            "SELECT started_at FROM segments WHERE started_at >= ? AND started_at < ?",
            (a, b),
        )
        for r in seg_rows:
            day = from_iso(r["started_at"]).astimezone(tz).date().isoformat()
            counts.setdefault(day, {"memories": 0, "segments": 0})["segments"] += 1
        return dict(sorted(counts.items()))

    def discard_audio(self, audio_id: int) -> None:
        """删除一条录音及其文件,例如识别结果为空时。"""
        rows = self._query("SELECT path FROM audio WHERE id = ?", (audio_id,))
        with self._tx() as c:
            self._delete_audio_rows(c, [audio_id])
        for r in rows:
            self._unlink(r["path"])

    def purge_audio(self, now: datetime | None = None, max_age_hours: int = 24) -> int:
        """删除超过保留期且未标记保存的录音。转写文本保留。返回删除的录音条数。"""
        cutoff = (now or utcnow()) - timedelta(hours=max_age_hours)
        with self._tx() as c:
            rows = c.execute(
                "SELECT id, path FROM audio WHERE keep = 0 AND started_at < ?", (to_iso(cutoff),)
            ).fetchall()
            self._delete_audio_rows(c, [r["id"] for r in rows])
            known = {r[0] for r in c.execute("SELECT path FROM audio").fetchall()}
        for r in rows:
            self._unlink(r["path"])
        self._purge_orphans(known, cutoff)
        return len(rows)

    def _purge_orphans(self, known: set[str], cutoff: datetime) -> None:
        """清理数据库里没有记录的残留录音,例如进程中途退出留下的文件。"""
        for path in self.audio_dir.iterdir():
            if path.is_file() and path.name not in known and path.stat().st_mtime < cutoff.timestamp():
                path.unlink(missing_ok=True)

    def _delete_audio_rows(self, c: sqlite3.Connection, ids: list[int]) -> None:
        if not ids:
            return
        marks = ",".join("?" * len(ids))
        c.execute(f"UPDATE segments SET audio_id = NULL WHERE audio_id IN ({marks})", ids)
        c.execute(f"DELETE FROM audio WHERE id IN ({marks})", ids)

    def _unlink(self, filename: str) -> None:
        (self.audio_dir / filename).unlink(missing_ok=True)

    # ---- 待办与决定状态 ----

    def list_commitments(
        self,
        category: str | None = None,
        status: str = "all",
        source: str | None = None,
        person: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        if category and category not in COMMITMENT_CATEGORIES:
            raise ValueError(f"category 只能是 {'、'.join(COMMITMENT_CATEGORIES)}")
        if status not in {"all", "open", "done"}:
            raise ValueError("status 只能是 all、open 或 done")
        where = ["m.details IS NOT NULL", "m.details != ''"]
        params: list[Any] = []
        if source:
            where.append(
                "(src.name = ? OR EXISTS (SELECT 1 FROM memory_sources ms JOIN sources msrc"
                " ON msrc.id = ms.source_id WHERE ms.memory_id = m.id AND msrc.name = ?))"
            )
            params.extend([source, source])
        if person:
            where.append("m.id IN (SELECT memory_id FROM memory_tags WHERE type = 'person' AND value = ? COLLATE NOCASE)")
            params.append(person.strip())
        rows = self._query(
            f"SELECT m.id, m.kind, m.title, m.details, {MEMORY_AT} AS at, src.name AS sname, src.kind AS skind"
            " FROM memories m JOIN sources src ON src.id = m.source_id"
            f" WHERE {' AND '.join(where)} ORDER BY at DESC, m.id DESC LIMIT 1000",
            params,
        )
        mids = [r["id"] for r in rows]
        tags = self._tags_for(mids)
        mem_sources = self._sources_for(mids)
        states: dict[tuple[int, str, str], dict[str, Any]] = {}
        if mids:
            marks = ",".join("?" * len(mids))
            for st in self._query(
                f"SELECT memory_id, category, item_key, done, updated_at, updated_by"
                f" FROM commitment_states WHERE memory_id IN ({marks})",
                mids,
            ):
                states[(st["memory_id"], st["category"], st["item_key"])] = {
                    "done": bool(st["done"]),
                    "updated_at": st["updated_at"],
                    "updated_by": st["updated_by"],
                }
        extracted: list[dict[str, Any]] = []
        open_count = 0
        done_count = 0
        categories = (category,) if category else COMMITMENT_CATEGORIES
        for r in rows:
            try:
                details = json.loads(r["details"]) if r["details"] else None
            except ValueError:
                continue
            if not isinstance(details, dict):
                continue
            mid = r["id"]
            mem_tags = tags.get(mid) or {}
            srcs = mem_sources.get(mid) or [{"name": r["sname"], "kind": r["skind"]}]
            for cat in categories:
                if cat == "next" and r["kind"] != "activity":
                    continue
                values = details.get(cat)
                if not isinstance(values, list):
                    continue
                for raw_text in values:
                    if not isinstance(raw_text, str) or not raw_text.strip():
                        continue
                    text = raw_text.strip()
                    key = commitment_key(text)
                    st = states.get((mid, cat, key))
                    is_done = bool(st and st["done"])
                    if is_done:
                        done_count += 1
                    else:
                        open_count += 1
                    if status == "open" and is_done:
                        continue
                    if status == "done" and not is_done:
                        continue
                    extracted.append({
                        "memory_id": f"m:{mid}",
                        "category": cat,
                        "item_key": key,
                        "text": text,
                        "done": is_done,
                        "updated_at": st["updated_at"] if st else None,
                        "updated_by": st["updated_by"] if st else "",
                        "memory_kind": r["kind"],
                        "memory_title": r["title"],
                        "at": r["at"],
                        "source": r["sname"],
                        "source_kind": r["skind"],
                        "sources": srcs,
                        "people": mem_tags.get("person", []),
                    })
        total = len(extracted)
        offset = max(0, offset)
        limit = max(1, limit)
        page = extracted[offset : offset + limit]
        return {
            "items": page,
            "total": total,
            "has_more": offset + limit < total,
            "counts": {"open": open_count, "done": done_count},
        }

    def set_commitment_done(
        self,
        memory_id: str,
        category: str,
        item_key: str,
        done: bool,
        actor: str,
        at: datetime | None = None,
    ) -> dict[str, Any]:
        mid = _memory_id(memory_id)
        if category not in COMMITMENT_CATEGORIES:
            raise ValueError(f"category 只能是 {'、'.join(COMMITMENT_CATEGORIES)}")
        key = item_key.strip()
        if not key or len(key) > 64:
            raise ValueError("item_key 无效")
        when = to_iso(at or utcnow())
        with self._tx() as c:
            if not c.execute("SELECT 1 FROM memories WHERE id = ?", (mid,)).fetchone():
                raise ValueError(f"没有找到记忆 {memory_id}")
            c.execute(
                "INSERT INTO commitment_states(memory_id, category, item_key, done, updated_at, updated_by)"
                " VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(memory_id, category, item_key) DO UPDATE SET"
                " done=excluded.done, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                (mid, category, key, int(bool(done)), when, actor),
            )
        return {
            "memory_id": f"m:{mid}",
            "category": category,
            "item_key": key,
            "done": bool(done),
            "updated_at": when,
            "updated_by": actor,
        }

    # ---- 删除与回收站 ----

    def delete(self, ids: list[str], *, trash_actor: str | None = None) -> dict[str, int]:
        """按条目删除。删除转写分段时一并删除对应录音。trash_actor 非空时在删除前写入回收站快照。"""
        seg_ids, mem_ids = _split_ids(ids)
        when = to_iso(utcnow())
        with self._tx() as c:
            if trash_actor is not None:
                self._snapshot_to_trash(c, seg_ids, mem_ids, trash_actor, when)
            audio = _audio_of_segments(c, seg_ids)
            segs = _delete_ids(c, "segments", seg_ids)
            mems = _delete_ids(c, "memories", mem_ids)
            self._delete_audio_rows(c, [a for a, _ in audio])
        for _, path in audio:
            self._unlink(path)
        return {"segments": segs, "memories": mems}

    @staticmethod
    def _snapshot_to_trash(
        c: sqlite3.Connection, seg_ids: list[int], mem_ids: list[int], actor: str, deleted_at: str,
    ) -> None:
        if mem_ids:
            marks = ",".join("?" * len(mem_ids))
            rows = c.execute(
                "SELECT m.id, m.source_id, m.created_at, m.kind, m.text, m.covers_from, m.covers_to,"
                " m.confidence, m.title, m.details, m.edited_at, m.edited_by, src.name AS sname, src.kind AS skind"
                f" FROM memories m JOIN sources src ON src.id = m.source_id WHERE m.id IN ({marks})",
                mem_ids,
            ).fetchall()
            for r in rows:
                mid = r["id"]
                tags: dict[str, list[str]] = {}
                for t, v in c.execute("SELECT type, value FROM memory_tags WHERE memory_id = ? ORDER BY rowid", (mid,)):
                    tags.setdefault(t, []).append(v)
                srcs = [
                    {"name": sr[0], "kind": sr[1]}
                    for sr in c.execute(
                        "SELECT s.name, s.kind FROM memory_sources ms JOIN sources s ON s.id = ms.source_id"
                        " WHERE ms.memory_id = ?",
                        (mid,),
                    )
                ]
                edits = [
                    dict(er)
                    for er in c.execute(
                        "SELECT at, editor, reason, before_json FROM memory_edits WHERE memory_id = ? ORDER BY id",
                        (mid,),
                    )
                ]
                corrections = [
                    [cr[0], cr[1]]
                    for cr in c.execute(
                        "SELECT observed, canonical FROM memory_corrections WHERE memory_id = ? ORDER BY rowid",
                        (mid,),
                    )
                ]
                commitments = [
                    dict(cs)
                    for cs in c.execute(
                        "SELECT category, item_key, done, updated_at, updated_by FROM commitment_states"
                        " WHERE memory_id = ?",
                        (mid,),
                    )
                ]
                payload = {
                    "source_name": r["sname"],
                    "source_kind": r["skind"],
                    "created_at": r["created_at"],
                    "kind": r["kind"],
                    "text": r["text"],
                    "covers_from": r["covers_from"],
                    "covers_to": r["covers_to"],
                    "confidence": r["confidence"],
                    "title": r["title"],
                    "details": r["details"],
                    "edited_at": r["edited_at"],
                    "edited_by": r["edited_by"],
                    "tags": tags,
                    "sources": srcs,
                    "edits": edits,
                    "corrections": corrections,
                    "commitment_states": commitments,
                }
                occurred = r["covers_from"] or r["created_at"]
                preview = (r["text"] or "").strip().replace("\n", " ")[:160]
                c.execute(
                    "INSERT INTO trash(kind, original_id, title, preview, memory_kind, source_name, source_kind,"
                    " occurred_at, deleted_at, deleted_by, payload_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        "memory", f"m:{mid}", r["title"] or "", preview, r["kind"],
                        r["sname"], r["skind"], occurred, deleted_at, actor,
                        json.dumps(payload, ensure_ascii=False),
                    ),
                )
        if seg_ids:
            marks = ",".join("?" * len(seg_ids))
            rows = c.execute(
                "SELECT s.id, s.started_at, s.ended_at, s.language, s.text, s.speaker, s.speaker_label,"
                " s.speaker_confirmed, s.heard_by, src.name AS sname, src.kind AS skind"
                f" FROM segments s JOIN sources src ON src.id = s.source_id WHERE s.id IN ({marks})",
                seg_ids,
            ).fetchall()
            for r in rows:
                payload = {
                    "source_name": r["sname"],
                    "source_kind": r["skind"],
                    "started_at": r["started_at"],
                    "ended_at": r["ended_at"],
                    "language": r["language"],
                    "text": r["text"],
                    "speaker": r["speaker"],
                    "speaker_label": r["speaker_label"],
                    "speaker_confirmed": r["speaker_confirmed"],
                    "heard_by": r["heard_by"],
                }
                preview = (r["text"] or "").strip().replace("\n", " ")[:160]
                c.execute(
                    "INSERT INTO trash(kind, original_id, title, preview, memory_kind, source_name, source_kind,"
                    " occurred_at, deleted_at, deleted_by, payload_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        "segment", f"s:{r['id']}", "", preview, "segment",
                        r["sname"], r["skind"], r["started_at"], deleted_at, actor,
                        json.dumps(payload, ensure_ascii=False),
                    ),
                )

    def list_trash(self, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        total = int(self._query("SELECT COUNT(*) FROM trash")[0][0])
        rows = self._query(
            "SELECT id, kind, original_id, title, preview, memory_kind, source_name, source_kind,"
            " occurred_at, deleted_at, deleted_by FROM trash ORDER BY id DESC LIMIT ? OFFSET ?",
            (max(1, limit), max(0, offset)),
        )
        items = [
            {
                "id": int(r["id"]),
                "kind": r["kind"],
                "original_id": r["original_id"],
                "title": r["title"],
                "preview": r["preview"],
                "memory_kind": r["memory_kind"],
                "source": r["source_name"],
                "source_kind": r["source_kind"],
                "occurred_at": r["occurred_at"],
                "deleted_at": r["deleted_at"],
                "deleted_by": r["deleted_by"],
            }
            for r in rows
        ]
        return {"items": items, "total": total, "has_more": offset + limit < total}

    def restore_trash(self, trash_ids: list[int]) -> dict[str, Any]:
        if not trash_ids:
            return {"memories": 0, "segments": 0, "ids": []}
        restored_ids: list[str] = []
        mem_count = 0
        seg_count = 0
        marks = ",".join("?" * len(trash_ids))
        with self._tx() as c:
            rows = c.execute(f"SELECT id, kind, payload_json FROM trash WHERE id IN ({marks}) ORDER BY id", trash_ids).fetchall()
            for r in rows:
                payload = json.loads(r["payload_json"])
                c.execute(
                    "INSERT OR IGNORE INTO sources(name, kind) VALUES (?, ?)",
                    (payload["source_name"], payload["source_kind"]),
                )
                primary_sid = int(
                    c.execute("SELECT id FROM sources WHERE name = ?", (payload["source_name"],)).fetchone()[0]
                )
                if r["kind"] == "memory":
                    cur = c.execute(
                        "INSERT INTO memories(source_id, created_at, kind, text, covers_from, covers_to,"
                        " confidence, title, details, edited_at, edited_by)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            primary_sid, payload["created_at"], payload["kind"], payload["text"],
                            payload.get("covers_from"), payload.get("covers_to"), payload.get("confidence"),
                            payload.get("title"), payload.get("details"),
                            payload.get("edited_at"), payload.get("edited_by"),
                        ),
                    )
                    new_mid = int(cur.lastrowid or 0)
                    self._insert_memory_tags(c, new_mid, payload.get("tags"))
                    src_ids: list[int] = []
                    for sinfo in payload.get("sources") or []:
                        c.execute("INSERT OR IGNORE INTO sources(name, kind) VALUES (?, ?)", (sinfo["name"], sinfo["kind"]))
                        sid = int(c.execute("SELECT id FROM sources WHERE name = ?", (sinfo["name"],)).fetchone()[0])
                        src_ids.append(sid)
                    self._set_memory_sources(c, new_mid, src_ids or [primary_sid], primary_sid)
                    for edit in payload.get("edits") or []:
                        c.execute(
                            "INSERT INTO memory_edits(memory_id, at, editor, reason, before_json) VALUES (?, ?, ?, ?, ?)",
                            (new_mid, edit["at"], edit["editor"], edit["reason"], edit["before_json"]),
                        )
                    corr = correction_pairs(payload.get("corrections") or [])
                    if corr:
                        self._replace_memory_corrections(c, new_mid, corr)
                    for cs in payload.get("commitment_states") or []:
                        c.execute(
                            "INSERT OR IGNORE INTO commitment_states"
                            "(memory_id, category, item_key, done, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?)",
                            (new_mid, cs["category"], cs["item_key"], cs["done"], cs["updated_at"], cs["updated_by"]),
                        )
                    restored_ids.append(f"m:{new_mid}")
                    mem_count += 1
                else:
                    cur = c.execute(
                        "INSERT INTO segments(source_id, audio_id, started_at, ended_at, language, text,"
                        " speaker, speaker_label, speaker_confirmed, heard_by)"
                        " VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            primary_sid, payload["started_at"], payload["ended_at"], payload.get("language"),
                            payload["text"], payload.get("speaker"), payload.get("speaker_label"),
                            int(payload.get("speaker_confirmed") or 0), payload.get("heard_by"),
                        ),
                    )
                    restored_ids.append(f"s:{int(cur.lastrowid or 0)}")
                    seg_count += 1
                c.execute("DELETE FROM trash WHERE id = ?", (r["id"],))
        return {"memories": mem_count, "segments": seg_count, "ids": restored_ids}

    def purge_trash(self, trash_ids: list[int] | None = None, older_than: datetime | None = None) -> int:
        with self._tx() as c:
            if trash_ids is not None:
                if not trash_ids:
                    return 0
                marks = ",".join("?" * len(trash_ids))
                return c.execute(f"DELETE FROM trash WHERE id IN ({marks})", trash_ids).rowcount
            if older_than is not None:
                return c.execute("DELETE FROM trash WHERE deleted_at < ?", (to_iso(older_than),)).rowcount
            return c.execute("DELETE FROM trash").rowcount

    def count_range(self, since: datetime, until: datetime) -> dict[str, int]:
        """delete_range 将删除的数量,用于确认前显示。"""
        a, b = to_iso(since), to_iso(until)
        q = "SELECT COUNT(*) FROM {} WHERE {} >= ? AND {} < ?"
        mem_at = "COALESCE(covers_from, created_at)"
        return {
            "segments": self._query(q.format("segments", "started_at", "started_at"), (a, b))[0][0],
            "memories": self._query(q.format("memories", mem_at, mem_at), (a, b))[0][0],
            "audio": self._query(q.format("audio", "started_at", "started_at"), (a, b))[0][0],
        }

    def delete_range(self, since: datetime, until: datetime) -> dict[str, int]:
        """删除时间范围 [since, until) 内的转写、记忆和录音。"""
        a, b = to_iso(since), to_iso(until)
        with self._tx() as c:
            audio = c.execute(
                "SELECT id, path FROM audio WHERE started_at >= ? AND started_at < ?", (a, b)
            ).fetchall()
            segs = c.execute("DELETE FROM segments WHERE started_at >= ? AND started_at < ?", (a, b)).rowcount
            mems = c.execute(
                "DELETE FROM memories WHERE COALESCE(covers_from, created_at) >= ?"
                " AND COALESCE(covers_from, created_at) < ?",
                (a, b),
            ).rowcount
            self._delete_audio_rows(c, [r["id"] for r in audio])
        for r in audio:
            self._unlink(r["path"])
        return {"segments": segs, "memories": mems, "audio": len(audio)}

    def get_items(self, ids: list[str]) -> list[MemoryItem]:
        seg_ids, mem_ids = _split_ids(ids)
        items: list[MemoryItem] = []
        if seg_ids:
            items += self._segments_where(f"s.id IN ({','.join('?' * len(seg_ids))})", seg_ids, len(seg_ids))
        if mem_ids:
            items += self._memories_where(f"m.id IN ({','.join('?' * len(mem_ids))})", mem_ids, len(mem_ids))
        return items

    # ---- 修改记忆(需求 21) ----

    def update_memory(
        self,
        memory_id: str,
        editor: str,
        reason: str = "",
        *,
        text: str | None = None,
        title: str | None = None,
        details: dict[str, Any] | None = None,
        tags: dict[str, list[str]] | None = None,
        at: datetime | None = None,
        expected: MemoryItem | None = None,
        learned: list[Correction] | None = None,
        restore_corrections: list[Correction] | None = None,
    ) -> None:
        """一个事务里记录修改前的内容并修改。tags 只替换给出的标签类型;details 整体替换。"""
        mid = _memory_id(memory_id)
        when = to_iso(at or utcnow())
        with self._tx() as c:
            before = self._snapshot(c, mid)
            if expected is not None:
                edited_at = c.execute("SELECT edited_at FROM memories WHERE id = ?", (mid,)).fetchone()[0]
                if (
                    edited_at != expected.edited_at or before["text"] != expected.text or before["title"] != expected.title
                    or before["details"] != expected.details or before["tags"] != (expected.tags or {})
                ):
                    raise ValueError("这条记忆在纠正期间已经被修改，请刷新后重试")
            c.execute(
                "INSERT INTO memory_edits(memory_id, at, editor, reason, before_json) VALUES (?, ?, ?, ?, ?)",
                (mid, when, editor, reason[:300], json.dumps(before, ensure_ascii=False)),
            )
            c.execute(
                "DELETE FROM memory_edits WHERE memory_id = ? AND id NOT IN"
                " (SELECT id FROM memory_edits WHERE memory_id = ? ORDER BY id DESC LIMIT ?)",
                (mid, mid, MAX_EDIT_VERSIONS),
            )
            sets: dict[str, Any] = {"edited_at": when, "edited_by": editor}
            if text is not None:
                sets["text"] = text
            if title is not None:
                sets["title"] = title or None
            if details is not None:
                sets["details"] = json.dumps(details, ensure_ascii=False) if details else None
            c.execute(f"UPDATE memories SET {', '.join(k + ' = ?' for k in sets)} WHERE id = ?", [*sets.values(), mid])
            c.execute("DELETE FROM memory_vectors WHERE memory_id = ?", (mid,))  # 内容变了,向量重新计算
            for tag_type, values in (tags or {}).items():
                if tag_type not in TAG_TYPES:
                    continue
                c.execute("DELETE FROM memory_tags WHERE memory_id = ? AND type = ?", (mid, tag_type))
                c.executemany(
                    "INSERT OR IGNORE INTO memory_tags(memory_id, type, value) VALUES (?, ?, ?)",
                    [(mid, t, v) for t, v in normalize_tags({tag_type: values})],
                )

            prior = correction_pairs(before.get("corrections", []))
            if restore_corrections is not None:
                self._replace_memory_corrections(c, mid, restore_corrections)
            elif prior or learned:
                snapshot = self._snapshot(c, mid)
                material = _memory_correction_text(snapshot)
                known = {normalized(old): (old, new) for old, new in prior if contains_term(material, new)}
                for old, new in learned or ():
                    known.pop(normalized(old), None)
                    known[normalized(old)] = (old, new)
                self._replace_memory_corrections(c, mid, list(known.values())[-MAX_CORRECTIONS:])

    @staticmethod
    def _replace_memory_corrections(c: sqlite3.Connection, mid: int, pairs: list[Correction]) -> None:
        c.execute("DELETE FROM memory_corrections WHERE memory_id = ?", (mid,))
        c.executemany("INSERT OR IGNORE INTO memory_corrections VALUES (?, ?, ?)",
                      [(mid, observed, canonical) for observed, canonical in pairs])

    def learned_corrections(self, limit: int = 300) -> list[Correction]:
        rows = self._query(
            "SELECT c.observed, c.canonical FROM memory_corrections c JOIN memories m ON m.id = c.memory_id"
            " ORDER BY m.edited_at DESC, m.id DESC, c.rowid DESC LIMIT ?", (limit,),
        )
        return [(row[0], row[1]) for row in rows]

    def memory_history(self, memory_id: str) -> list[dict[str, Any]]:
        """修改历史,从新到旧。before 是那次修改之前的内容。"""
        mid = _memory_id(memory_id)
        rows = self._query(
            "SELECT id, at, editor, reason, before_json FROM memory_edits WHERE memory_id = ? ORDER BY id DESC", (mid,)
        )
        return [{"id": r[0], "at": r[1], "editor": r[2], "reason": r[3], "before": json.loads(r[4])} for r in rows]

    def revert_memory(self, memory_id: str, edit_id: int, editor: str, at: datetime | None = None) -> None:
        """恢复到某次修改之前的内容。恢复也记一条历史,可以再恢复回来。"""
        found = [h for h in self.memory_history(memory_id) if h["id"] == edit_id]
        if not found:
            raise ValueError(f"记忆 {memory_id} 没有修改记录 {edit_id}")
        before = found[0]["before"]
        self.update_memory(
            memory_id, editor, f"恢复到 {found[0]['at']} 之前的版本",
            text=before["text"], title=before["title"] or "", details=before["details"] or {},
            tags={t: before["tags"].get(t, []) for t in TAG_TYPES}, at=at,
            restore_corrections=correction_pairs(before.get("corrections", [])),
        )  # fmt: skip

    def edited_between(self, since: datetime, until: datetime, kinds: list[str]) -> list[tuple[MemoryItem, str]]:
        """这段时间里被修改过的记忆,以及最近一次修改的理由。"""
        where = f"m.edited_at >= ? AND m.edited_at < ? AND m.kind IN ({','.join('?' * len(kinds))})"
        items = self._memories_where(where, [to_iso(since), to_iso(until), *kinds], 200)
        reasons = {
            r[0]: r[1]
            for r in self._query(
                "SELECT memory_id, reason FROM memory_edits WHERE at >= ? AND at < ? ORDER BY id",
                (to_iso(since), to_iso(until)),
            )
        }
        return [(i, reasons.get(int(i.id[2:]), "")) for i in items]

    def refreshed_between(self, since: datetime, until: datetime) -> list[MemoryItem]:
        return self._memories_where(
            "st.refreshed_at >= ? AND st.refreshed_at < ?", [to_iso(since), to_iso(until)], 200,
        )

    def _snapshot(self, c: sqlite3.Connection, mid: int) -> dict[str, Any]:
        row = c.execute("SELECT text, title, details FROM memories WHERE id = ?", (mid,)).fetchone()
        if row is None:
            raise ValueError(f"没有找到记忆 m:{mid}")
        tags: dict[str, list[str]] = {}
        for t, v in c.execute("SELECT type, value FROM memory_tags WHERE memory_id = ? ORDER BY rowid", (mid,)):
            tags.setdefault(t, []).append(v)
        snapshot = {"text": row[0], "title": row[1], "details": json.loads(row[2]) if row[2] else None, "tags": tags}
        pairs = c.execute(
            "SELECT observed, canonical FROM memory_corrections WHERE memory_id = ? ORDER BY rowid", (mid,),
        ).fetchall()
        if pairs:
            snapshot["corrections"] = [list(pair) for pair in pairs]
        return snapshot

    # ---- 语义检索的向量(需求 23) ----

    def vector_pending(self, model: str, limit: int) -> list[tuple[int, str]]:
        """还没有这个模型向量的记忆:id 和用于计算向量的文本(标题加正文)。"""
        rows = self._query(
            "SELECT m.id, COALESCE(m.title || '\n', '') || m.text FROM memories m"
            " LEFT JOIN memory_vectors v ON v.memory_id = m.id"
            f" WHERE m.kind IN ({','.join('?' * len(SEMANTIC_KINDS))}) AND (v.memory_id IS NULL OR v.model != ?)"
            " ORDER BY m.id LIMIT ?",
            (*SEMANTIC_KINDS, model, limit),
        )
        return [(r[0], r[1]) for r in rows]

    def put_vectors(
        self, model: str, rows: list[tuple[int, bytes]], *, expected: dict[int, str] | None = None,
    ) -> None:
        """只写入仍与计算时内容一致的记忆向量。"""
        with self._tx() as c:
            for mid, blob in rows:
                c.execute(
                    "INSERT OR REPLACE INTO memory_vectors(memory_id, model, vector)"
                    " SELECT ?, ?, ? WHERE EXISTS (SELECT 1 FROM memories WHERE id = ?"
                    " AND (? IS NULL OR COALESCE(title || '\n', '') || text = ?))",
                    (mid, model, blob, mid, expected.get(mid) if expected else None,
                     expected.get(mid) if expected else None),
                )

    def vector_signature(self, model: str) -> tuple[int, int]:
        """行数和最大 id:有新增、替换或删除时会变,用来判断内存里的向量是否过期。"""
        row = self._query("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM memory_vectors WHERE model = ?", (model,))[0]
        return int(row[0]), int(row[1])

    def load_vectors(self, model: str) -> list[tuple[int, bytes]]:
        return [(r[0], r[1]) for r in self._query("SELECT memory_id, vector FROM memory_vectors WHERE model = ?", (model,))]

    def vector_counts(self, model: str) -> tuple[int, int]:
        indexed = self._query("SELECT COUNT(*) FROM memory_vectors WHERE model = ?", (model,))[0][0]
        marks = ",".join("?" * len(SEMANTIC_KINDS))
        return int(indexed), int(self._query(f"SELECT COUNT(*) FROM memories WHERE kind IN ({marks})", SEMANTIC_KINDS)[0][0])

    # ---- 令牌 ----

    def add_token(
        self,
        name: str,
        scopes: Iterable[str],
        allow_owner: bool = False,
        client: str = "",
        via: str = "",
        created_by: str = "",
    ) -> str:
        """创建令牌,返回明文。明文只在这里出现一次,数据库只存哈希。owner 令牌自动带上全部范围。"""
        scope_set = set(scopes)
        allowed = SCOPES | ({OWNER_SCOPE} if allow_owner else set())
        if not scope_set or not scope_set <= allowed:
            raise ValueError(f"范围只能是 {sorted(allowed)} 的组合")
        if OWNER_SCOPE in scope_set:
            scope_set |= SCOPES
        token = "lk_" + secrets.token_urlsafe(32)
        try:
            with self._tx() as c:
                c.execute(
                    "INSERT INTO tokens(name, hash, scopes, created_at, client, via, created_by) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (name, _hash_token(token), ",".join(sorted(scope_set)), to_iso(utcnow()), client, via, created_by),
                )
        except sqlite3.IntegrityError as err:
            raise ValueError(f"令牌名称 {name} 已存在") from err
        return token

    def verify_token(self, token: str) -> Principal | None:
        rows = self._query(
            "SELECT name, scopes FROM tokens WHERE hash = ? AND revoked_at IS NULL", (_hash_token(token),)
        )
        if not rows:
            return None
        return Principal(rows[0]["name"], frozenset(rows[0]["scopes"].split(",")))

    def revoke_token(self, name: str) -> bool:
        with self._tx() as c:
            cur = c.execute(
                "UPDATE tokens SET revoked_at = ? WHERE name = ? AND revoked_at IS NULL", (to_iso(utcnow()), name)
            )
            return cur.rowcount > 0

    def add_admin_log(self, actor: str, action: str, detail: str = "") -> None:
        """记录管理操作。detail 只写模块和非敏感参数。只保留最近 ADMIN_LOG_KEEP 条。"""
        with self._tx() as c:
            c.execute(
                "INSERT INTO admin_log(at, actor, action, detail) VALUES (?, ?, ?, ?)",
                (to_iso(utcnow()), actor, action, detail[:300]),
            )
            c.execute(
                "DELETE FROM admin_log WHERE id NOT IN (SELECT id FROM admin_log ORDER BY id DESC LIMIT ?)",
                (ADMIN_LOG_KEEP,),
            )

    def admin_log(self, limit: int = 50) -> list[dict[str, str]]:
        rows = self._query("SELECT at, actor, action, detail FROM admin_log ORDER BY id DESC LIMIT ?", (limit,))
        return [{"at": r[0], "actor": r[1], "action": r[2], "detail": r[3]} for r in rows]

    def list_tokens(self) -> list[TokenInfo]:
        rows = self._query(
            "SELECT name, scopes, created_at, revoked_at, client, via, created_by FROM tokens ORDER BY name"
        )
        return [TokenInfo(r[0], r[1].split(","), r[2], r[3], r[4], r[5], r[6]) for r in rows]

    def update_token_scopes(self, name: str, scopes: Iterable[str]) -> None:
        scope_set = set(scopes)
        if not scope_set or not scope_set <= SCOPES:
            raise ValueError(f"范围只能是 {sorted(SCOPES)} 的组合")
        with self._tx() as c:
            done = c.execute(
                "UPDATE tokens SET scopes = ? WHERE name = ? AND revoked_at IS NULL AND scopes NOT LIKE '%owner%'",
                (",".join(sorted(scope_set)), name),
            ).rowcount
        if not done:
            raise ValueError(f"没有找到可以修改的令牌 {name}")

    def set_token_via(self, name: str, via: str) -> None:
        with self._tx() as c:
            c.execute("UPDATE tokens SET via = ? WHERE name = ?", (via, name))

    def rotate_token(self, name: str) -> str:
        """同名同权限换一个新令牌,旧令牌立即失效。返回新令牌明文。"""
        token = "lk_" + secrets.token_urlsafe(32)
        with self._tx() as c:
            done = c.execute(
                "UPDATE tokens SET hash = ?, created_at = ? WHERE name = ? AND revoked_at IS NULL",
                (_hash_token(token), to_iso(utcnow()), name),
            ).rowcount
        if not done:
            raise ValueError(f"没有找到有效的令牌 {name}")
        return token

    # ---- 小智设备 ----

    def device(self, device_id: str) -> DeviceInfo | None:
        rows = self._query(
            "SELECT device_id, name, state, created_at, approved_at, last_seen_at FROM devices WHERE device_id = ?",
            (device_id,),
        )
        return _device_info(rows[0]) if rows else None

    def list_devices(self, *, approved_only: bool = False) -> list[DeviceInfo]:
        if not approved_only:
            self.prune_pairing_requests()
        where = " WHERE state = 'approved'" if approved_only else ""
        rows = self._query(
            "SELECT device_id, name, state, created_at, approved_at, last_seen_at FROM devices" + where + " ORDER BY name"
        )
        return [_device_info(r) for r in rows]

    def prune_pairing_requests(self) -> None:
        with self._tx() as c:
            self._prune_pairing_requests(c, to_iso(utcnow()))

    @staticmethod
    def _prune_pairing_requests(c: sqlite3.Connection, now: str) -> None:
        c.execute(
            "DELETE FROM devices WHERE state = 'pending' AND approved_at IS NULL"
            " AND (code_expires_at IS NULL OR code_expires_at <= ?)", (now,),
        )

    def create_device_setup_link(self, ttl_minutes: int = 10, *, voice: bool = False) -> str:
        secret = secrets.token_urlsafe(24)
        now = utcnow()
        with self._tx() as c:
            c.execute("DELETE FROM device_setup_links WHERE device_id IS NULL AND expires_at <= ?", (to_iso(now),))
            c.execute(
                "INSERT INTO device_setup_links(hash, expires_at, voice) VALUES (?, ?, ?)",
                (_hash_token(secret), to_iso(now + timedelta(minutes=ttl_minutes)), int(voice)),
            )
        return secret

    def redeem_device_setup_link(self, secret: str, device_id: str, client_id: str) -> tuple[bool, str | None]:
        """首次配对时下发令牌。同一设备随后用这个地址获取配置，但无法再次取出令牌。"""
        now = to_iso(utcnow())
        key = _hash_token(secret)
        with self._tx() as c:
            link = c.execute("SELECT * FROM device_setup_links WHERE hash = ?", (key,)).fetchone()
            if link is None:
                return False, None
            if link["device_id"]:
                return (link["device_id"], link["client_id"]) == (device_id, client_id), None
            if link["expires_at"] <= now:
                return False, None

            existing = c.execute("SELECT name FROM devices WHERE device_id = ?", (device_id,)).fetchone()
            name = existing["name"] if existing else self._new_setup_device_name(c, device_id)
            token = "lk_" + secrets.token_urlsafe(32)
            c.execute(
                "INSERT INTO devices(device_id, client_id, name, state, created_at, approved_at, last_seen_at)"
                " VALUES (?, ?, ?, 'approved', ?, ?, ?)"
                " ON CONFLICT(device_id) DO UPDATE SET client_id = excluded.client_id, state = 'approved',"
                " code = NULL, challenge = NULL, pending_hash = NULL, code_expires_at = NULL,"
                " approved_at = excluded.approved_at, last_seen_at = excluded.last_seen_at",
                (device_id, client_id, name, now, now, now),
            )
            c.execute(
                "INSERT INTO tokens(name, hash, scopes, created_at, client) VALUES (?, ?, ?, ?, 'xiaozhi')"
                " ON CONFLICT(name) DO UPDATE SET hash = excluded.hash, scopes = excluded.scopes,"
                " created_at = excluded.created_at, revoked_at = NULL, client = excluded.client",
                (name, _hash_token(token), "read,write" if link["voice"] else "write", now),
            )
            c.execute("DELETE FROM device_setup_links WHERE device_id = ?", (device_id,))
            c.execute("UPDATE device_setup_links SET device_id = ?, client_id = ? WHERE hash = ?", (device_id, client_id, key))
        return True, token

    @staticmethod
    def _new_setup_device_name(c: sqlite3.Connection, device_id: str) -> str:
        base = "xiaozhi-" + device_id.replace(":", "")
        name = base
        while c.execute("SELECT name FROM tokens WHERE name = ? UNION SELECT name FROM devices WHERE name = ?",
                        (name, name)).fetchone():
            name = f"{base}-{secrets.token_hex(3)}"
        return name

    def start_pairing(self, device_id: str, client_id: str, ttl_minutes: int = 10) -> Pairing | None:
        """为设备生成新的激活码、challenge 和令牌(只存哈希),设备回到待确认状态。每次调用都换一组。"""
        token = "lk_" + secrets.token_urlsafe(32)
        challenge = secrets.token_hex(16)
        now = utcnow()
        with self._tx() as c:
            at = to_iso(now)
            self._prune_pairing_requests(c, at)
            existing = c.execute("SELECT state, approved_at, name FROM devices WHERE device_id = ?", (device_id,)).fetchone()
            if existing and existing["approved_at"] is not None:
                return None
            pending = c.execute("SELECT code FROM devices WHERE state = 'pending' AND code_expires_at > ?", (at,)).fetchall()
            if not existing and len(pending) >= MAX_PENDING_DEVICES:
                return None
            taken = {r[0] for r in pending}
            code = next((x for x in (f"{secrets.randbelow(10**6):06d}" for _ in range(100)) if x not in taken), None)
            if code is None:
                return None
            name = existing["name"] if existing else "xiaozhi-" + device_id.replace(":", "")[-6:]
            if not existing and c.execute(
                "SELECT 1 FROM tokens WHERE name = ? UNION SELECT 1 FROM devices WHERE name = ?", (name, name),
            ).fetchone():
                name = self._new_setup_device_name(c, device_id)
            c.execute(
                "INSERT INTO devices(device_id, client_id, name, state, created_at) VALUES (?, ?, ?, 'pending', ?)"
                " ON CONFLICT(device_id) DO NOTHING",
                (device_id, client_id, name, to_iso(now)),
            )
            c.execute(
                "UPDATE devices SET state = 'pending', client_id = ?, code = ?, challenge = ?, pending_hash = ?,"
                " code_expires_at = ?, last_seen_at = ? WHERE device_id = ?",
                (client_id, code, challenge, _hash_token(token), to_iso(now + timedelta(minutes=ttl_minutes)),
                 to_iso(now), device_id),
            )  # fmt: skip
        return Pairing(code, challenge, token)

    def pairing_state(self, challenge: str) -> str | None:
        """'pending'、'approved',challenge 不存在时为 None。"""
        rows = self._query(
            "SELECT state FROM devices WHERE challenge = ? AND code_expires_at > ?", (challenge, to_iso(utcnow())),
        )
        return rows[0][0] if rows else None

    def approve_device(self, code: str, *, voice: bool = False) -> DeviceInfo | None:
        """确认激活码，按用途授予收音或语音问答权限。"""
        now = to_iso(utcnow())
        with self._tx() as c:
            row = c.execute(
                "SELECT device_id, name, pending_hash FROM devices WHERE code = ? AND state = 'pending'"
                " AND code_expires_at > ?",
                (code, now),
            ).fetchone()
            if row is None:
                return None
            c.execute("DELETE FROM tokens WHERE name = ?", (row["name"],))
            c.execute(
                "INSERT INTO tokens(name, hash, scopes, created_at, client) VALUES (?, ?, ?, ?, 'xiaozhi')",
                (row["name"], row["pending_hash"], "read,write" if voice else "write", now),
            )
            # challenge 保留,设备轮询 /activate 时据此返回 200
            c.execute(
                "UPDATE devices SET state = 'approved', code = NULL, pending_hash = NULL, approved_at = ?"
                " WHERE device_id = ?",
                (now, row["device_id"]),
            )
        return self.device(row["device_id"])

    def restore_device(self, device_id: str) -> None:
        """设备用有效令牌连接成功:恢复为已配对(撤销伪造请求造成的「需要重新配对」标记)。"""
        with self._tx() as c:
            c.execute(
                "UPDATE devices SET state = 'approved', code = NULL, pending_hash = NULL, last_seen_at = ?"
                " WHERE device_id = ? AND approved_at IS NOT NULL",
                (to_iso(utcnow()), device_id),
            )

    def touch_device(self, device_id: str) -> None:
        with self._tx() as c:
            c.execute("UPDATE devices SET last_seen_at = ? WHERE device_id = ?", (to_iso(utcnow()), device_id))

    def remove_device(self, name: str) -> bool:
        with self._tx() as c:
            c.execute("UPDATE tokens SET revoked_at = ? WHERE name = ? AND revoked_at IS NULL", (to_iso(utcnow()), name))
            return c.execute("DELETE FROM devices WHERE name = ?", (name,)).rowcount > 0

    # ---- 声纹 ----

    # ---- 声纹:同一个人可以有多份样本(需求 11.6) ----

    def _migrate_voiceprints(self) -> None:
        """旧版只有一份声纹(voiceprints 表)。新表为空时把它复制成第一份样本,然后清空旧表。"""
        if self._conn.execute("SELECT 1 FROM voice_samples LIMIT 1").fetchone():
            return
        rows = self._conn.execute("SELECT name, vector, dim, model, created_at FROM voiceprints").fetchall()
        if not rows:
            return
        with self._conn:
            for name, vector, dim, model, created_at in rows:
                self._conn.execute(
                    "INSERT INTO voice_samples(person, label, vector, dim, model, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (name, "最初录入", vector, dim, model, created_at),
                )
            self._conn.execute("DELETE FROM voiceprints")

    def add_voice_sample(
        self, person: str, vector: bytes, dim: int, model: str, label: str = "", source: str = "",
        *, limit: int | None = None,
    ) -> int | None:
        with self._tx() as c:
            if limit is not None and c.execute(
                "SELECT COUNT(*) FROM voice_samples WHERE person = ? AND source = ?", (person, source),
            ).fetchone()[0] >= limit:
                return None
            cur = c.execute(
                "INSERT INTO voice_samples(person, source, label, vector, dim, model, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (person, source, label[:40], vector, dim, model, to_iso(utcnow())),
            )
            return int(cur.lastrowid or 0)

    def voice_samples(self, person: str | None = None) -> list[VoiceSample]:
        where, params = (" WHERE person = ?", (person,)) if person is not None else ("", ())
        rows = self._query(
            "SELECT id, label, vector, dim, model, created_at, person, source FROM voice_samples" + where + " ORDER BY id",
            params,
        )
        return [VoiceSample(*r) for r in rows]

    def voice_segments(self, ids: list[str], person: str) -> list[sqlite3.Row]:
        seg_ids, mem_ids = _split_ids(ids)
        if not seg_ids or mem_ids:
            raise ValueError("请选择转写片段")
        marks = ",".join("?" * len(seg_ids))
        label = "me" if person == "me" else f"person:{person}"
        rows = self._query(
            "SELECT a.id, a.path, a.voice_source, a.started_at AS audio_at, s.started_at, s.ended_at"
            " FROM segments s JOIN audio a ON a.id = s.audio_id"
            f" WHERE s.id IN ({marks}) AND a.voice_source != '' AND s.speaker_confirmed = 1 AND s.speaker_label = ?"
            " ORDER BY a.id, s.started_at, s.id", (*seg_ids, label),
        )
        if len(rows) != len(set(seg_ids)):
            raise ValueError("所选片段须已标为此人，且设备录音仍在保留期内")
        overlap = self._query(
            f"SELECT 1 FROM segments s JOIN segments other ON other.audio_id = s.audio_id"
            f" AND other.id NOT IN ({marks}) AND other.started_at < s.ended_at AND other.ended_at > s.started_at"
            f" WHERE s.id IN ({marks}) LIMIT 1", (*seg_ids, *seg_ids),
        )
        if overlap:
            raise ValueError("所选片段与未选中的转写重叠，请选择该人独自发言的片段")
        return rows

    def voice_recordings(self, minimum: float, maximum: float, audio_id: int | None = None) -> list[sqlite3.Row]:
        filters, params = (" AND a.id = ?", (audio_id,)) if audio_id is not None else ("", ())
        return self._query(
            "SELECT a.id, a.voice_source AS source, a.started_at, a.duration_s, a.path"
            " FROM audio a"
            " WHERE a.voice_source != '' AND a.duration_s BETWEEN ? AND ?" + filters
            + " ORDER BY a.started_at DESC, a.id DESC LIMIT 50",
            (minimum, maximum, *params),
        )

    def delete_voice_sample(self, sample_id: int) -> bool:
        with self._tx() as c:
            return c.execute("DELETE FROM voice_samples WHERE id = ?", (sample_id,)).rowcount > 0

    def set_voiceprint(self, name: str, vector: bytes, dim: int, model: str) -> None:
        """替换这个人的全部样本(命令行 locket voice enroll 的默认行为)。"""
        with self._tx() as c:
            c.execute("DELETE FROM voice_samples WHERE person = ? AND source = ''", (name,))
            c.execute(
                "INSERT INTO voice_samples(person, label, vector, dim, model, created_at) VALUES (?, '', ?, ?, ?, ?)",
                (name, vector, dim, model, to_iso(utcnow())),
            )

    def get_voiceprint(self, name: str) -> tuple[bytes, int, str, str] | None:
        """最近录入的一份样本;用于判断是否已录入和显示录入时间。"""
        samples = self.voice_samples(name)
        if not samples:
            return None
        last = samples[-1]
        return last.vector, last.dim, last.model, last.created_at

    def delete_voiceprint(self, name: str) -> bool:
        """删除这个人的全部样本。"""
        with self._tx() as c:
            return c.execute("DELETE FROM voice_samples WHERE person = ?", (name,)).rowcount > 0

    def speaker_counts(self, since: datetime, until: datetime) -> dict[str, int]:
        rows = self._query(
            "SELECT COALESCE(speaker, 'unknown'), COUNT(*) FROM segments WHERE started_at >= ? AND started_at < ?"
            " GROUP BY 1",
            (to_iso(since), to_iso(until)),
        )
        return {r[0]: r[1] for r in rows}

    # ---- 运行状态与任务进度 ----

    def set_status(self, key: str, value: Any) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT INTO runtime_status(key, value_json, updated_at) VALUES (?, ?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
                (key, json.dumps(value, ensure_ascii=False), to_iso(utcnow())),
            )

    def get_status(self) -> dict[str, dict[str, Any]]:
        rows = self._query("SELECT key, value_json, updated_at FROM runtime_status")
        return {r[0]: {"value": json.loads(r[1]), "updated_at": r[2]} for r in rows}

    def get_job(self, name: str) -> Job | None:
        rows = self._query("SELECT name, last_run_at, cursor FROM jobs WHERE name = ?", (name,))
        return Job(rows[0][0], rows[0][1], rows[0][2]) if rows else None

    def set_job(self, name: str, last_run_at: datetime, cursor: str | None) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT INTO jobs(name, last_run_at, cursor) VALUES (?, ?, ?)"
                " ON CONFLICT(name) DO UPDATE SET last_run_at = excluded.last_run_at, cursor = excluded.cursor",
                (name, to_iso(last_run_at), cursor),
            )

    def stats(self) -> dict[str, Any]:
        mem_counts = {k: 0 for k in MEMORY_KINDS}
        for r in self._query("SELECT kind, COUNT(*) FROM memories GROUP BY kind"):
            mem_counts[r[0]] = r[1]
        last = {
            k: self._query(f"SELECT MAX(created_at) FROM memories WHERE kind = '{k}'")[0][0] for k in MEMORY_KINDS
        }
        audio_files = [p for p in self.audio_dir.iterdir() if p.is_file()]
        return {
            "segments": self._query("SELECT COUNT(*) FROM segments")[0][0],
            "memories": mem_counts,
            "audio_files": len(audio_files),
            "audio_bytes": sum(p.stat().st_size for p in audio_files),
            "audio_kept": self._query("SELECT COUNT(*) FROM audio WHERE keep = 1")[0][0],
            "last_segment_at": self._query("SELECT MAX(started_at) FROM segments")[0][0],
            "last_summary_at": last["summary"],
            "last_profile_at": last["profile"],
            "last_conversation_at": last["conversation"],
        }


def check_fts_support(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("CREATE VIRTUAL TABLE temp.locket_probe USING fts5(x, tokenize='trigram')")
        conn.execute("DROP TABLE temp.locket_probe")
    except sqlite3.OperationalError as err:
        raise RuntimeError(
            f"当前 Python 自带的 SQLite {sqlite3.sqlite_version} 不支持 FTS5 trigram 分词器,需要 3.34 以上。"
            "请使用 python.org 或 uv 提供的 Python 3.12。"
        ) from err


def _device_info(r: sqlite3.Row) -> DeviceInfo:
    return DeviceInfo(r[0], r[1], r[2], r[2] == "approved", r[3], r[4], r[5])


def normalize_tags(tags: dict[str, list[str]]) -> list[tuple[str, str]]:
    """去空白、去重(忽略大小写)、截断长度和数量,丢弃未知的标签类型。"""
    out: list[tuple[str, str]] = []
    for tag_type in TAG_TYPES:
        seen: set[str] = set()
        for raw in tags.get(tag_type) or []:
            value = str(raw).strip().strip("#")[:MAX_TAG_CHARS]
            if value and value.lower() not in seen and len(seen) < MAX_TAGS_PER_TYPE:
                seen.add(value.lower())
                out.append((tag_type, value))
    return out


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _time_filter(column: str, since: datetime | None, until: datetime | None) -> tuple[list[str], list[Any]]:
    where: list[str] = []
    params: list[Any] = []
    if since:
        where.append(f"{column} >= ?")
        params.append(to_iso(since))
    if until:
        where.append(f"{column} < ?")
        params.append(to_iso(until))
    return where, params


def _match_clause(alias: str, fts: str, terms: list[str]) -> tuple[str, list[Any]]:
    """所有词都够长时用 FTS5;否则退回 LIKE。每个词都要出现(AND)。"""
    if all(len(t) >= MIN_FTS_QUERY for t in terms):
        expr = " AND ".join('"' + t.replace('"', '""') + '"' for t in terms)
        return f"{alias}.id IN (SELECT rowid FROM {fts} WHERE {fts} MATCH ?)", [expr]
    likes = " AND ".join(f"{alias}.text LIKE ? ESCAPE '\\'" for _ in terms)
    return f"({likes})", [f"%{_escape_like(t)}%" for t in terms]


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _split_ids(ids: list[str]) -> tuple[list[int], list[int]]:
    segs: list[int] = []
    mems: list[int] = []
    for raw in ids:
        prefix, _, num = raw.partition(":")
        if prefix not in {"s", "m"} or not num.isdigit():
            raise ValueError(f"无效的记忆 id: {raw}(应为 s:<数字> 或 m:<数字>)")
        (segs if prefix == "s" else mems).append(int(num))
    return segs, mems


def _split_names(raw: str | None) -> list[str]:
    return [n for n in (raw or "").split(",") if n]


def commitment_key(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:16]


def _migrate_v9_to_v10(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(device_setup_links)")}
    if columns and "voice" not in columns:
        conn.execute("ALTER TABLE device_setup_links ADD COLUMN voice INTEGER NOT NULL DEFAULT 0")


def _migrate_v8_to_v9(conn: sqlite3.Connection) -> None:
    """新增待办完成状态、来源别名备注与回收站表。"""
    with conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS commitment_states ("
            " memory_id INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,"
            " category TEXT NOT NULL CHECK (category IN ('my_todos', 'their_commitments', 'decisions', 'next')),"
            " item_key TEXT NOT NULL,"
            " done INTEGER NOT NULL DEFAULT 0,"
            " updated_at TEXT NOT NULL,"
            " updated_by TEXT NOT NULL DEFAULT '',"
            " PRIMARY KEY (memory_id, category, item_key)"
            ")"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS source_meta ("
            " source_name TEXT PRIMARY KEY,"
            " alias TEXT NOT NULL DEFAULT '',"
            " note TEXT NOT NULL DEFAULT '',"
            " updated_at TEXT NOT NULL"
            ")"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS trash ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " kind TEXT NOT NULL CHECK (kind IN ('memory', 'segment')),"
            " original_id TEXT NOT NULL,"
            " title TEXT NOT NULL DEFAULT '',"
            " preview TEXT NOT NULL DEFAULT '',"
            " memory_kind TEXT NOT NULL DEFAULT '',"
            " source_name TEXT NOT NULL DEFAULT '',"
            " source_kind TEXT NOT NULL DEFAULT '',"
            " occurred_at TEXT NOT NULL,"
            " deleted_at TEXT NOT NULL,"
            " deleted_by TEXT NOT NULL DEFAULT '',"
            " payload_json TEXT NOT NULL"
            ")"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS trash_deleted ON trash(deleted_at)")


def _migrate_v7_to_v8(conn: sqlite3.Connection) -> None:
    """建立 memory_sources 关联表并回填历史记忆来源（设备、Agent 或系统）。"""
    conn.execute("BEGIN")
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS memory_sources ("
            " memory_id INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,"
            " source_id INTEGER NOT NULL REFERENCES sources(id),"
            " PRIMARY KEY (memory_id, source_id)"
            ")"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS memory_sources_source ON memory_sources(source_id)")
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'memories'").fetchone():
            seg_cols = {r[1] for r in conn.execute("PRAGMA table_info(segments)")}
            has_heard = "heard_by" in seg_cols
            has_ss = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'summary_segments'").fetchone() is not None
            id_by_name = {r[1]: r[0] for r in conn.execute("SELECT id, name FROM sources")}

            def add_heard(mid: int, raw_heard: str | None) -> None:
                for name in _split_names(raw_heard):
                    sid = id_by_name.get(name)
                    if sid is not None:
                        conn.execute(
                            "INSERT OR IGNORE INTO memory_sources(memory_id, source_id) VALUES (?, ?)", (mid, sid),
                        )

            if has_ss:
                conn.execute(
                    "INSERT OR IGNORE INTO memory_sources(memory_id, source_id)"
                    " SELECT ss.memory_id, s.source_id FROM summary_segments ss JOIN segments s ON s.id = ss.segment_id"
                )
                if has_heard:
                    for mid, hb in conn.execute(
                        "SELECT ss.memory_id, s.heard_by FROM summary_segments ss"
                        " JOIN segments s ON s.id = ss.segment_id WHERE s.heard_by IS NOT NULL AND s.heard_by != ''"
                    ).fetchall():
                        add_heard(mid, hb)

            for mid, start, end in conn.execute(
                "SELECT m.id, m.covers_from, m.covers_to FROM memories m"
                " WHERE m.kind IN ('conversation', 'summary') AND m.covers_from IS NOT NULL AND m.covers_to IS NOT NULL"
                " AND NOT EXISTS (SELECT 1 FROM memory_sources ms WHERE ms.memory_id = m.id)"
            ).fetchall():
                cols = "source_id, heard_by" if has_heard else "source_id, NULL"
                for sid, hb in conn.execute(
                    f"SELECT {cols} FROM segments WHERE started_at >= ? AND started_at < ?", (start, end),
                ).fetchall():
                    conn.execute(
                        "INSERT OR IGNORE INTO memory_sources(memory_id, source_id) VALUES (?, ?)", (mid, sid),
                    )
                    if hb:
                        add_heard(mid, hb)

            conn.execute(
                "INSERT OR IGNORE INTO memory_sources(memory_id, source_id)"
                " SELECT m.id, m.source_id FROM memories m"
                " WHERE NOT EXISTS (SELECT 1 FROM memory_sources ms WHERE ms.memory_id = m.id)"
            )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _migrate_v6_to_v7(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(segments)")}
    if columns and "speaker_confirmed" not in columns:
        conn.execute("ALTER TABLE segments ADD COLUMN speaker_confirmed INTEGER NOT NULL DEFAULT 0")


def _migrate_v5_to_v6(conn: sqlite3.Connection) -> None:
    with conn:
        for table, column, spec in (
            ("segments", "speaker_label", "TEXT"),
            ("audio", "voice_source", "TEXT NOT NULL DEFAULT ''"),
            ("voice_samples", "source", "TEXT NOT NULL DEFAULT ''"),
        ):
            columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            if columns and column not in columns:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {spec}")


def _migrate_v4_to_v5(conn: sqlite3.Connection) -> None:
    """转写加 heard_by:合并重复时记下还被哪些来源听到(需求 27)。"""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(segments)")}
    if cols and "heard_by" not in cols:
        with conn:
            conn.execute("ALTER TABLE segments ADD COLUMN heard_by TEXT")


def _migrate_v3_to_v4(conn: sqlite3.Connection) -> None:
    """令牌加客户端、接入方式、创建者;已确认的小智设备令牌加上 delete(需求 25.2)。"""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'tokens'").fetchone():
        return  # 很旧的数据库还没有令牌表,随后按新结构创建
    with conn:
        for col in ("client", "via", "created_by"):
            conn.execute(f"ALTER TABLE tokens ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        has_devices = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'devices'").fetchone()
        if has_devices:
            conn.execute(
                "UPDATE tokens SET scopes = 'delete,read,write', client = 'xiaozhi' WHERE scopes = 'read,write'"
                " AND name IN (SELECT name FROM devices WHERE state = 'approved')"
            )


def _memory_correction_text(snapshot: dict[str, Any]) -> str:
    return "\n".join([
        snapshot.get("title") or "", snapshot["text"],
        *(tag for values in snapshot["tags"].values() for tag in values),
    ])


def _memory_id(raw: str) -> int:
    prefix, _, num = raw.partition(":")
    if prefix != "m" or not num.isdigit():
        raise ValueError(f"只能修改记忆(m:<数字>),收到: {raw}。转写原文不能修改")
    return int(num)


def _delete_ids(c: sqlite3.Connection, table: str, ids: list[int]) -> int:
    if not ids:
        return 0
    return c.execute(f"DELETE FROM {table} WHERE id IN ({','.join('?' * len(ids))})", ids).rowcount


def _audio_of_segments(c: sqlite3.Connection, seg_ids: list[int]) -> list[tuple[int, str]]:
    if not seg_ids:
        return []
    rows = c.execute(
        f"SELECT a.id, a.path FROM audio a JOIN segments s ON s.audio_id = a.id"
        f" WHERE s.id IN ({','.join('?' * len(seg_ids))})",
        seg_ids,
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


def parse_time(text: str | None) -> datetime | None:
    return from_iso(text) if text else None
