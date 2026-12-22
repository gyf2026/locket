"""SQLite 存储:来源、录音、转写分段、记忆、令牌、运行状态。

一个 Store 持有一个连接,用锁串行化访问,可以在多个线程里使用。
另一个进程(例如 stdio 模式的 MCP)可以同时打开同一个文件,WAL 模式保证一写多读。
"""

from __future__ import annotations

import os
import tempfile
import base64
import hashlib
import json
import re
import secrets
import sqlite3
import threading
import unicodedata
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

from . import agent_access, health, db_crypto, foundation_schema, input_dimensions as dims
from .connect import CLIENTS
from .context.review import queue_voice_memory, save_transcript_proposals
from .context.schema import AGENT_SESSION_SCHEMA, JOURNAL_PROJECT_SCHEMA, SESSION_TASKS
from .context.schema import SCHEMA as CONTEXT_SCHEMA
from .corrections import MAX_CORRECTIONS, Correction, contains_term, correction_pairs, normalized
from .permissions import ALL_SCOPES, expand_scopes, validate_scopes
from .timeutil import from_iso, to_iso, utcnow
from .work_store import (
    DEFAULT_HISTORY_BACKFILL_DAYS,
    JOURNAL_TABLES_SQL,
    PROFILE_FACT_CATEGORIES,
    PROJECT_STATUSES,
    REPORT_KINDS,
    SYNC_STATES,
    V11_TABLES_SQL,
    compute_update_hash,
    infer_work_device,
    is_workspace_path,
    normalize_decisions_input,
    normalize_repo_fingerprint,
    normalize_statement,
    normalize_workspace_path,
    replay_project_updates,
    slugify_project,
    summaries_are_similar,
)

GENERIC_DIR_BASENAMES = frozenset({
    "src", "app", "server", "client", "web", "code", "workspace",
    "projects", "desktop", "documents", "home", "tmp", "temp", "repos",
})

SCHEMA_VERSION = 38
BUILTIN_NAMES = frozenset({
    "owner", "voice", "web", "locket", "mic", "服务端麦克风", "server microphone",
    "recorder-local-macos", "recorder-local-windows", "recorder-local-desktop",
})


def name_key(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip().casefold()


def _occupied_names(c: sqlite3.Connection, exclude: str = "") -> set[str]:
    rows = c.execute(
        "SELECT name,display_name FROM tokens WHERE revoked_at IS NULL AND name<>?"
        " UNION ALL SELECT name,'' FROM devices", (exclude,),
    )
    return BUILTIN_NAMES.union(name_key(v) for row in rows for v in row if v)


def check_display_name(c: sqlite3.Connection, value: str, exclude: str = "") -> None:
    from .service import InvalidInput
    if not value or len(value) > 40 or not value.isprintable():
        raise InvalidInput("显示名称需为 1 到 40 个可打印字符")
    if name_key(value) in _occupied_names(c, exclude):
        raise InvalidInput("名称已被使用或由系统保留，请换一个名称")

# 录音上传回执的保留天数:超过后定时清理,避免这张表只增不减。
RECEIPT_RETENTION_DAYS = 30
WRITE_LOCK_RETRIES = 3  # 写锁被别的进程占着时再试几次(退避 0.3 / 0.6 / 1.2 秒)
WRITE_LOCK_BACKOFF_S = 0.3
MAX_PENDING_DEVICES = 32
SCOPES = ALL_SCOPES  # 细粒度权限与旧版聚合权限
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

PROJECT_TOPIC_REWRITES_SQL = """
CREATE TABLE IF NOT EXISTS project_topic_rewrites (
    merge_id INTEGER NOT NULL REFERENCES project_merges(id) ON DELETE CASCADE,
    memory_id INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    source_topic TEXT NOT NULL,
    target_topic TEXT NOT NULL,
    added_target INTEGER NOT NULL,
    PRIMARY KEY(merge_id, memory_id)
);
"""

OAUTH_SCHEMA = """
CREATE TABLE IF NOT EXISTS oauth_clients (
    client_id TEXT PRIMARY KEY,
    client_secret_hash TEXT NOT NULL DEFAULT '',
    client_name TEXT NOT NULL DEFAULT '',
    redirect_uris TEXT NOT NULL,
    grant_types TEXT NOT NULL DEFAULT '["authorization_code","refresh_token"]',
    response_types TEXT NOT NULL DEFAULT '["code"]',
    token_endpoint_auth_method TEXT NOT NULL DEFAULT 'client_secret_basic',
    scope TEXT NOT NULL DEFAULT 'mcp',
    source TEXT NOT NULL DEFAULT 'dynamic' CHECK (source IN ('dynamic', 'manual')),
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    revoked_at TEXT
);
CREATE TABLE IF NOT EXISTS oauth_auth_codes (
    code_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
    token_id INTEGER NOT NULL REFERENCES tokens(id) ON DELETE CASCADE,
    redirect_uri TEXT NOT NULL,
    code_challenge TEXT NOT NULL DEFAULT '',
    code_challenge_method TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT 'mcp',
    resource TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    used_at TEXT
);
CREATE TABLE IF NOT EXISTS oauth_tokens (
    id INTEGER PRIMARY KEY,
    token_id INTEGER NOT NULL REFERENCES tokens(id) ON DELETE CASCADE,
    client_id TEXT NOT NULL REFERENCES oauth_clients(client_id) ON DELETE CASCADE,
    code_hash TEXT NOT NULL DEFAULT '',
    access_hash TEXT NOT NULL UNIQUE,
    refresh_hash TEXT UNIQUE,
    scope TEXT NOT NULL DEFAULT 'mcp',
    resource TEXT NOT NULL DEFAULT '',
    access_expires_at TEXT NOT NULL,
    refresh_expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    replaced_at TEXT,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS oauth_codes_expires ON oauth_auth_codes(expires_at);
CREATE INDEX IF NOT EXISTS oauth_tokens_token ON oauth_tokens(token_id, revoked_at);
CREATE INDEX IF NOT EXISTS oauth_tokens_client ON oauth_tokens(client_id, revoked_at);
CREATE INDEX IF NOT EXISTS oauth_tokens_code ON oauth_tokens(code_hash);
"""

PERF_INDEXES_SQL = """
CREATE INDEX IF NOT EXISTS segments_audio ON segments(audio_id);
CREATE INDEX IF NOT EXISTS segments_source_started ON segments(source_id, started_at);
CREATE INDEX IF NOT EXISTS memories_at ON memories(COALESCE(covers_from, created_at), id);
CREATE INDEX IF NOT EXISTS memories_kind_created ON memories(kind, created_at);
CREATE INDEX IF NOT EXISTS memory_vectors_model ON memory_vectors(model, memory_id);
CREATE INDEX IF NOT EXISTS input_audit_resource_action ON input_audit(resource, action, id);
CREATE INDEX IF NOT EXISTS input_links_segment ON input_links(segment);
CREATE INDEX IF NOT EXISTS input_links_fact ON input_links(fact);
CREATE INDEX IF NOT EXISTS ctx_changes_fact ON ctx_changes(fact_id);
CREATE INDEX IF NOT EXISTS ctx_fact_edits_fact ON ctx_fact_edits(fact_id);
CREATE INDEX IF NOT EXISTS agent_grants_log_token ON agent_grants_log(token_id);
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
CREATE TABLE IF NOT EXISTS transcription_failures (
    audio_id INTEGER PRIMARY KEY REFERENCES audio(id) ON DELETE CASCADE,
    failed_at TEXT NOT NULL,
    stage TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS journal_hidden_items (
    principal TEXT NOT NULL,
    item_id TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (principal, item_id)
);
CREATE TABLE IF NOT EXISTS recording_receipts (
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    recording_id TEXT NOT NULL,
    digest TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (source_id, recording_id)
);
CREATE TABLE IF NOT EXISTS audio_transcription_queue (
    audio_id INTEGER PRIMARY KEY REFERENCES audio(id) ON DELETE CASCADE,
    source_id INTEGER NOT NULL REFERENCES sources(id),
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    queued_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audio_transcription_queue_source
    ON audio_transcription_queue(source_id, started_at, audio_id);
CREATE TABLE IF NOT EXISTS voice_capture_windows (
    device TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    PRIMARY KEY (device, starts_at)
);
CREATE TABLE IF NOT EXISTS voice_capture_audio (
    audio_id INTEGER PRIMARY KEY REFERENCES audio(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS pending_voiceprints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    audio_id INTEGER NOT NULL UNIQUE REFERENCES audio(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    device_kind TEXT NOT NULL DEFAULT '',
    vector BLOB,
    dim INTEGER NOT NULL DEFAULT 0,
    model TEXT NOT NULL DEFAULT '',
    duration_s REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'confirmed', 'dismissed')),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS pending_voiceprints_status ON pending_voiceprints(status, created_at);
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
CREATE TABLE IF NOT EXISTS summary_processed_segments (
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
    memory_id INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    model TEXT NOT NULL,
    vector BLOB NOT NULL,
    UNIQUE(memory_id, model)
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
    created_by TEXT NOT NULL DEFAULT '',
    secret TEXT,
    display_name TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS local_mcp_bindings (
    token_id INTEGER PRIMARY KEY REFERENCES tokens(id) ON DELETE CASCADE,
    config_token_hash TEXT NOT NULL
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
CREATE TABLE IF NOT EXISTS desktop_pairing_links (
    hash TEXT PRIMARY KEY,
    expires_at TEXT NOT NULL,
    platform TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    base TEXT NOT NULL,
    via TEXT NOT NULL,
    console INTEGER NOT NULL DEFAULT 0,
    created_by TEXT NOT NULL DEFAULT ''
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
""" + V11_TABLES_SQL + JOURNAL_TABLES_SQL + PROJECT_TOPIC_REWRITES_SQL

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
TRANSCRIPT_SOURCE_MATCH = "(src.name = ? OR (',' || COALESCE(s.heard_by, '') || ',') LIKE ? ESCAPE '\\')"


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
    dimensions: dict[str, str] | None = None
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
    speaker_confirmed: bool = False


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
    token_id: int | None = field(default=None, compare=False)
    projects: dict[str, str] | None = field(default=None, hash=False)
    filtered: bool = False
    expires_at: str | None = None
    revision: int = 0

    @property
    def bounded(self) -> bool:
        return self.projects is not None or self.filtered


@dataclass(frozen=True)
class TokenInfo:
    name: str
    scopes: list[str]
    created_at: str
    revoked_at: str | None
    client: str = ""
    via: str = ""
    created_by: str = ""
    display_name: str = ""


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
        self.write_failure = None
        self.last_dropped = 0.0
        self.db_path = Path(db_path)
        self.audio_dir = Path(audio_dir)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._tx_depth = 0
        # WP10(b): 若库已加密且 sqlcipher3 可用,用 PRAGMA key 打开;否则普通明文 SQLite(默认不变)。
        self._conn = db_crypto.connect(self.db_path, isolation_level=None)
        try:
            self._conn.execute("PRAGMA busy_timeout = 5000")
            version = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
            if version > SCHEMA_VERSION:
                raise RuntimeError(f"数据库由较新版本创建 (v{version}，支持至 v{SCHEMA_VERSION})，"
                                   "请升级 Locket 或在新目录恢复匹配的快照，禁止直接降级。")
            self._initialize()
        except BaseException:
            self._conn.close()
            raise

    def _initialize(self) -> None:
        self._conn.row_factory = db_crypto.row_factory(self._conn)
        self._configure()
        check_fts_support(self._conn)
        migrated = self._migrate()
        version = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
        has_memories = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'memories'"
        ).fetchone()
        has_mcp_bindings = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'local_mcp_bindings'"
        ).fetchone()
        if not migrated and version == SCHEMA_VERSION and has_memories and has_mcp_bindings:
            # 已处于当前 schema 版本：跳过全量 DDL 与 tokens 更新，避免只读/多进程启动抢写锁。
            # 基础 schema 后加的运行队列表也要在这里幂等补齐。旧版本曾
            # 在不提升 user_version 的情况下发布过该表，直接跳过 DDL 会
            # 让已有数据库在启动 flush_upload_queue 时崩溃。
            with self._tx() as c:
                c.execute("""CREATE TABLE IF NOT EXISTS audio_transcription_queue (
                    audio_id INTEGER PRIMARY KEY REFERENCES audio(id) ON DELETE CASCADE,
                    source_id INTEGER NOT NULL REFERENCES sources(id),
                    started_at TEXT NOT NULL,
                    ended_at TEXT NOT NULL,
                    queued_at TEXT NOT NULL
                )""")
                c.execute("""CREATE INDEX IF NOT EXISTS audio_transcription_queue_source
                    ON audio_transcription_queue(source_id, started_at, audio_id)""")
            has_perf_idx = self._conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'input_audit_resource_action'"
            ).fetchone()
            if not has_perf_idx:
                with self._tx() as c:
                    for stmt in PERF_INDEXES_SQL.split(";"):
                        stmt = stmt.strip()
                        if stmt:
                            c.execute(stmt)
            if self._conn.execute("SELECT 1 FROM voiceprints LIMIT 1").fetchone():
                self._migrate_voiceprints()
            self._conn.execute(SESSION_TASKS)
            return
        self._conn.executescript(
            "BEGIN IMMEDIATE;\n" + SCHEMA + CONTEXT_SCHEMA + agent_access.SCHEMA + health.SCHEMA
            + foundation_schema.SCHEMA + foundation_schema.INGEST_SCHEMA + foundation_schema.EVIDENCE_INSIGHT_SCHEMA
            + OAUTH_SCHEMA + PERF_INDEXES_SQL
            + f"\nPRAGMA user_version={SCHEMA_VERSION}; COMMIT;"
        )
        self._conn.execute(SESSION_TASKS)
        self._migrate_voiceprints()
        if migrated:
            self._conn.execute("INSERT INTO memories_fts(memories_fts) VALUES ('rebuild')")
        with self._tx() as c:
            if migrated:
                c.execute("INSERT OR IGNORE INTO ctx_sources(kind,source_key)"
                          " SELECT DISTINCT source_type, CASE WHEN source_type='voice' THEN source_client ELSE token_name END"
                          " FROM ctx_materials")
                c.execute("INSERT OR IGNORE INTO ctx_material_sources(material_id,source_id,label)"
                          " SELECT m.id,s.id,s.source_key FROM ctx_materials m JOIN ctx_sources s ON s.kind=m.source_type"
                          " AND s.source_key=CASE WHEN m.source_type='voice' THEN m.source_client ELSE m.token_name END")
            c.execute(
                "UPDATE tokens SET scopes = 'admin,delete,owner,read,write'"
                " WHERE client = 'desktop-console' AND revoked_at IS NULL AND scopes NOT LIKE '%owner%'"
            )
            if not has_mcp_bindings:
                for row in c.execute("SELECT name, client FROM tokens WHERE revoked_at IS NOT NULL").fetchall():
                    if row["client"] in CLIENTS:
                        self._delete_mcp_connection_tx(c, row["name"])

    # ---- 连接管理 ----

    def _configure(self) -> None:
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA synchronous = NORMAL")

    def _begin_immediate(self) -> None:
        """拿到写锁。别的进程(MCP、CLI)正在写时,sqlite 等满 busy_timeout 会抛 locked,这里退避重试。"""
        for attempt in range(WRITE_LOCK_RETRIES + 1):
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                return
            except db_crypto.OPERATIONAL_ERRORS as err:
                if attempt == WRITE_LOCK_RETRIES or "locked" not in str(err):
                    raise
                time.sleep(WRITE_LOCK_BACKOFF_S * (2**attempt))

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self._tx_depth > 0 or self._conn.in_transaction:
                sp_name = f"locket_sp_{self._tx_depth + 1}"
                self._conn.execute(f"SAVEPOINT {sp_name}")
                self._tx_depth += 1
                try:
                    yield self._conn
                    self._conn.execute(f"RELEASE SAVEPOINT {sp_name}")
                except BaseException as exc:
                    if db_crypto.is_storage_error(exc):
                        self.write_failure = self.write_failure or time.time()
                    if self._conn.in_transaction:
                        try:
                            self._conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
                            self._conn.execute(f"RELEASE SAVEPOINT {sp_name}")
                        except db_crypto.DB_ERRORS:
                            pass
                    raise
                finally:
                    self._tx_depth -= 1
                return
            started = False
            try:
                self._begin_immediate()
                started = True
                self._tx_depth = 1
                yield self._conn
                self._conn.execute("COMMIT")
            except BaseException as exc:
                if db_crypto.is_storage_error(exc):
                    self.write_failure = self.write_failure or time.time()
                # SQLITE_FULL may already have rolled back the transaction.
                if started and self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
            finally:
                self._tx_depth = 0

    def _query(self, sql: str, params: Iterable[Any] | Mapping[str, Any] = ()) -> list[sqlite3.Row]:
        bound: Any = params if isinstance(params, Mapping) else tuple(params)
        with self._lock:
            return self._conn.execute(sql, bound).fetchall()

    def _migrate(self) -> bool:
        """把旧版本数据库逐级升级到当前结构。返回是否做了迁移。"""
        version = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
        has_tables = self._conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'memories'").fetchone()
        if version > SCHEMA_VERSION:
            raise RuntimeError("数据库版本已变化，请升级 Locket")
        if not has_tables:
            if version or self._conn.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
                raise RuntimeError("数据库缺少记忆表，请恢复完整快照")
            return False
        if version == SCHEMA_VERSION:
            return False
        steps: dict[int, str | Callable[[sqlite3.Connection], None]] = {
            1: MIGRATE_V1_TO_V2, 2: MIGRATE_V2_TO_V3, 3: _migrate_v3_to_v4, 4: _migrate_v4_to_v5, 5: _migrate_v5_to_v6,
            6: _migrate_v6_to_v7, 7: _migrate_v7_to_v8, 8: _migrate_v8_to_v9, 9: _migrate_v9_to_v10,
            10: _migrate_v10_to_v11, 11: _migrate_v11_to_v12, 12: _migrate_v12_to_v13,
            13: _migrate_v13_to_v14, 14: _migrate_v14_to_v15, 15: MIGRATE_V15_TO_V16, 16: MIGRATE_V16_TO_V17,
            17: _migrate_v17_to_v18, 18: _migrate_v18_to_v19, 19: _migrate_v19_to_v20,
            20: _migrate_v20_to_v21, 21: _migrate_v21_to_v22, 22: _migrate_v22_to_v23,
            23: _migrate_v23_to_v24, 24: _migrate_v24_to_v25,
            25: AGENT_SESSION_SCHEMA, 26: _migrate_v26_to_v27, 27: AGENT_SESSION_SCHEMA,
            28: _migrate_v28_to_v29, 29: _migrate_v29_to_v30, 30: self._migrate_journal_projects,
            31: self._migrate_review_policy, 32: self._migrate_agent_access, 33: foundation_schema.upgrade_34,
            34: foundation_schema.upgrade_35, 35: foundation_schema.upgrade_36, 36: foundation_schema.upgrade_37,
            37: OAUTH_SCHEMA,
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

    def _migrate_journal_projects(self, c: sqlite3.Connection) -> None:
        from .context.project_identity import reconcile_projects
        from .context.service import ContextService

        c.executescript(JOURNAL_TABLES_SQL + JOURNAL_PROJECT_SCHEMA)
        context = ContextService(self, UTC)
        with self._tx() as transaction:
            reconcile_projects(transaction, context,
                               Principal("locket-organizer", frozenset({"owner"})), utcnow())
            transaction.execute("PRAGMA user_version = 31")

    def _migrate_review_policy(self, c: sqlite3.Connection) -> None:
        from .context.review import retire_cosmetic_reviews

        c.executescript(CONTEXT_SCHEMA)
        with self._tx() as transaction:
            retire_cosmetic_reviews(transaction)
            transaction.execute("PRAGMA user_version = 32")

    def _migrate_agent_access(self, c: sqlite3.Connection) -> None:
        # Early stores used name as the primary key. Keep the original rowid and token hash.
        columns = {r[1] for r in c.execute("PRAGMA table_info(tokens)")}
        if columns and "id" not in columns:
            with self._tx() as tx:
                tx.execute("CREATE TABLE tokens_v33(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,"
                           " hash TEXT NOT NULL UNIQUE, scopes TEXT NOT NULL, created_at TEXT NOT NULL,"
                           " revoked_at TEXT, client TEXT NOT NULL DEFAULT '', via TEXT NOT NULL DEFAULT '',"
                           " created_by TEXT NOT NULL DEFAULT '', secret TEXT)")
                fields = [key for key in ("name", "hash", "scopes", "created_at", "revoked_at", "client", "via",
                                          "created_by", "secret") if key in columns]
                names = ",".join(fields)
                tx.execute(f"INSERT INTO tokens_v33(id,{names}) SELECT rowid,{names} FROM tokens")
                tx.execute("DROP TABLE tokens")
                tx.execute("ALTER TABLE tokens_v33 RENAME TO tokens")
        # Access tables and triggers are installed after the base schema, including for legacy stores without tokens.

    def _backup_before_migration(self) -> None:
        """升级前在数据目录的 backups/ 里留一份原样的副本,升级出问题时可以找回。"""
        from .timeutil import file_stamp

        target = self.db_path.parent / "backups" / f"before-v{SCHEMA_VERSION}-{file_stamp(utcnow())}.sqlite3"
        self.backup(target.with_name(f"{target.stem}-{secrets.token_hex(4)}.sqlite3"))

    def journal_mode(self) -> str:
        return str(self._query("PRAGMA journal_mode")[0][0])

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except db_crypto.DB_ERRORS:
                pass
            finally:
                self._conn.close()

    def backup(self, dest: Path) -> Path:
        """在线备份,服务运行中也能得到一致的副本。"""
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.resolve() == self.db_path.resolve():
            raise ValueError("备份目标不能是运行中的数据库")
        with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".snapshot-") as folder:
            candidate = Path(folder) / "snapshot"
            candidate.touch(mode=0o600)
            target = db_crypto.snapshot_connection(self._conn, self.db_path, candidate)
            try:
                if str(self.db_path) != ":memory:" and self.db_path.is_file():
                    src = db_crypto.connect(self.db_path, isolation_level=None)
                    try:
                        src.execute("PRAGMA busy_timeout = 5000")
                        src.backup(target, pages=256, sleep=0.01)
                    finally:
                        src.close()
                else:
                    with self._lock:
                        self._conn.backup(target)
                from .recovery import backup_managed
                backup_managed(target)
                if target.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise RuntimeError("快照完整性校验失败")
            finally:
                target.close()
            os.replace(candidate, dest)
        return dest

    def reset_context_tables(self) -> Path:
        """备份当前库后清空并重建所有 ctx_* 上下文表; 保留令牌、设置、声纹与音频文件。"""
        from .timeutil import file_stamp

        target = self.db_path.parent / "backups" / f"before-context-reset-{file_stamp(utcnow())}.sqlite3"
        self.backup(target)
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = OFF")
            try:
                with self._tx() as c:
                    c.execute("UPDATE agent_access SET projects='{}', revision=revision+1 WHERE projects IS NOT NULL")
                    c.execute("DELETE FROM health_operation")
                    c.execute("DELETE FROM health_generation")
                    c.execute("DELETE FROM input_links WHERE fact IS NOT NULL")
                    c.execute("DELETE FROM fact_dimensions")
                    c.execute("DROP VIEW IF EXISTS ctx_journal_work_projects")
                    for tbl in (
                        "ctx_agent_memory_summaries",
                        "ctx_agent_fact_summaries", "ctx_agent_project_summaries", "ctx_agent_report_summaries", "ctx_agent_conversations",
                        "ctx_fact_grants", "ctx_fact_privacy", "ctx_project_reviews", "ctx_transcript_reviews", "ctx_transcript_readings", "ctx_voice_segments",
                        "ctx_merge_candidates", "ctx_metrics", "ctx_state", "ctx_vectors", "ctx_fact_edits", "ctx_changes",
                        "ctx_requirement_reviews", "ctx_fact_search", "ctx_evidence", "ctx_fact_entities", "ctx_facts_fts", "ctx_facts",
                        "ctx_project_splits", "ctx_work_project_links", "ctx_aliases", "ctx_entities", "ctx_material_retries",
                        "ctx_material_ignores", "ctx_material_workspaces", "ctx_material_projects", "ctx_material_sources", "ctx_sources",
                        "ctx_time_basis", "ctx_user_inputs_fts", "ctx_user_inputs", "ctx_materials",
                    ):
                        c.execute(f"DROP TABLE IF EXISTS {tbl}")
                self._conn.executescript(
                    CONTEXT_SCHEMA + agent_access.SCHEMA + health.SCHEMA
                    + foundation_schema.INGEST_SCHEMA + PERF_INDEXES_SQL
                )
            finally:
                self._conn.execute("PRAGMA foreign_keys = ON")
            fk_bad = self._conn.execute("PRAGMA foreign_key_check").fetchone()
            if fk_bad:
                raise RuntimeError(f"重置上下文表后外键检查失败: {fk_bad}")
        return target

    def purge_input_audit(self, before: datetime) -> int:
        with self._tx() as c:
            if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='input_audit'").fetchone():
                return 0
            return c.execute("DELETE FROM input_audit WHERE at < ?", (to_iso(before),)).rowcount

    def auto_backup(
        self, backups_dir: Path, keep: int = 7, now: datetime | None = None, tz: tzinfo | None = None,
    ) -> Path | None:
        """每 12 小时最多创建一份 auto 快照(WP10:原按天去重改为 12 小时桶),只保留最近 keep 份。"""
        backups_dir = Path(backups_dir)
        backups_dir.mkdir(parents=True, exist_ok=True)
        current = now or utcnow()
        local_dt = current.astimezone(tz) if tz is not None else current
        # 12 小时桶:0 点–11:59 为 b0,12 点–23:59 为 b1;同一桶内不重复备份。
        bucket = local_dt.hour // 12
        bucket_key = f"{local_dt.strftime('%Y%m%d')}-b{bucket}"
        if any(backups_dir.glob(f"auto-{bucket_key}-*.sqlite3")):
            return None
        stamp = f"{bucket_key}-{local_dt.strftime('%H%M%S')}"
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
            row = c.execute("SELECT id, kind FROM sources WHERE name = ?", (name,)).fetchone()
            if row["kind"] != kind:
                from .service import InvalidInput
                raise InvalidInput("来源名称已被其他类型占用，请核对来源标识")
            return int(row["id"])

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

    def purge_receipts(self, older_than: datetime) -> int:
        """删除写入时间早于 older_than 的录音上传回执。返回删除条数。

        保留期按回执写入时间算,不是录音时间:离线很久的录音今天才补传,回执也要留够时间,
        否则客户端重传时会被当成新录音。时间未知的回执(极老的库)不动。
        """
        with self._tx() as c:
            return c.execute(
                "DELETE FROM recording_receipts WHERE created_at != '' AND created_at < ?", (to_iso(older_than),)
            ).rowcount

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

    def latest_recording_receipt_at(self, source_names: Iterable[str]) -> datetime | None:
        names = [name for name in dict.fromkeys(source_names) if name]
        if not names:
            return None
        marks = ",".join("?" for _ in names)
        rows = self._query(
            f"SELECT MAX(r.created_at) FROM recording_receipts r JOIN sources s ON s.id = r.source_id"
            f" WHERE s.name IN ({marks}) AND r.created_at != ''",
            tuple(names),
        )
        val = rows[0][0] if rows else None
        if not val:
            return None
        try:
            return from_iso(str(val))
        except (ValueError, TypeError):
            return None

    def save_recording(
        self, source_id: int, recording_id: str, digest: str, filename: str, started_at: datetime,
        seconds: float, language: str | None, utterances: Iterable[SegmentInput], voice_source: str = "",
        *, voice_only: bool = False, transcription_error: str | None = None, defer_transcription: bool = False,
    ) -> int:
        with self._lock:
            self._conn.execute("PRAGMA synchronous = FULL")
            try:
                with self._tx() as c:
                    c.execute(
                        "INSERT INTO recording_receipts(source_id, recording_id, digest, created_at) VALUES (?, ?, ?, ?)",
                        (source_id, recording_id, digest, to_iso(utcnow())),
                    )
                    audio = c.execute(
                        "INSERT INTO audio(source_id, path, started_at, duration_s, voice_source) VALUES (?, ?, ?, ?, ?)",
                        (source_id, filename, to_iso(started_at), seconds, voice_source),
                    )
                    audio_id = int(audio.lastrowid)
                    if voice_only:
                        c.execute("INSERT INTO voice_capture_audio VALUES (?)", (audio_id,))
                    if transcription_error:
                        self._mark_transcription_failure(c, audio_id, transcription_error)
                    if defer_transcription and not voice_only:
                        ended_at = started_at + timedelta(seconds=seconds)
                        c.execute(
                            "INSERT INTO audio_transcription_queue(audio_id, source_id, started_at, ended_at, queued_at)"
                            " VALUES (?, ?, ?, ?, ?)",
                            (audio_id, source_id, to_iso(started_at), to_iso(ended_at), to_iso(utcnow())),
                        )
                    else:
                        c.executemany(
                            "INSERT INTO segments(source_id, audio_id, started_at, ended_at, language, text, speaker, speaker_label)"
                            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            [(source_id, audio_id, *_segment_values(row, language)) for row in utterances],
                        )
                    return audio_id
            finally:
                self._conn.execute("PRAGMA synchronous = NORMAL")

    def pending_upload_queue(self, source_id: int | None = None) -> list[sqlite3.Row]:
        condition, params = ("WHERE q.source_id = ?", (source_id,)) if source_id is not None else ("", ())
        return self._query(
            "SELECT q.audio_id, q.source_id, s.name AS source, a.path, q.started_at, q.ended_at,"
            " q.queued_at, a.duration_s, a.voice_source"
            " FROM audio_transcription_queue q"
            " JOIN audio a ON a.id = q.audio_id"
            " JOIN sources s ON s.id = q.source_id"
            f" {condition} ORDER BY q.source_id, q.started_at, q.audio_id",
            params,
        )

    def replace_coalesced_audio(
        self, source_id: int, old_audio_ids: list[int], new_filename: str,
        started_at: datetime, seconds: float, voice_source: str,
    ) -> tuple[int, list[str]]:
        if not old_audio_ids:
            return 0, []
        marks = ",".join("?" for _ in old_audio_ids)
        with self._tx() as c:
            count = int(c.execute(
                f"SELECT COUNT(*) FROM audio_transcription_queue WHERE audio_id IN ({marks})",
                old_audio_ids,
            ).fetchone()[0])
            if count != len(old_audio_ids):
                return 0, []
            if len(old_audio_ids) == 1 and not new_filename:
                c.execute("DELETE FROM audio_transcription_queue WHERE audio_id = ?", (old_audio_ids[0],))
                return int(old_audio_ids[0]), []
            cur = c.execute(
                "INSERT INTO audio(source_id, path, started_at, duration_s, voice_source) VALUES (?, ?, ?, ?, ?)",
                (source_id, new_filename, to_iso(started_at), seconds, voice_source),
            )
            new_aid = int(cur.lastrowid)
            old_paths = [
                str(r[0]) for r in c.execute(f"SELECT path FROM audio WHERE id IN ({marks})", old_audio_ids).fetchall()
            ]
            c.execute(f"DELETE FROM audio WHERE id IN ({marks})", old_audio_ids)
            return new_aid, old_paths

    @staticmethod
    def _mark_transcription_failure(c: sqlite3.Connection, audio_id: int, stage: str) -> None:
        c.execute(
            "INSERT INTO transcription_failures(audio_id, failed_at, stage)"
            " SELECT id, ?, ? FROM audio WHERE id = ?"
            " AND NOT EXISTS (SELECT 1 FROM segments WHERE audio_id = audio.id)"
            " ON CONFLICT(audio_id) DO UPDATE SET failed_at = excluded.failed_at, stage = excluded.stage",
            (to_iso(utcnow()), stage, audio_id),
        )

    def mark_transcription_failure(self, audio_id: int, stage: str) -> None:
        with self._tx() as c:
            self._mark_transcription_failure(c, audio_id, stage)

    def transcription_failure_count(self) -> int:
        return int(self._query("SELECT COUNT(*) FROM transcription_failures")[0][0])

    def failed_transcriptions(self, audio_id: int | None = None) -> list[sqlite3.Row]:
        condition, params = ("WHERE a.id = ?", (audio_id,)) if audio_id is not None else ("", ())
        return self._query(
            "SELECT a.id, a.source_id, a.path, a.started_at, a.duration_s, a.voice_source,"
            " s.name AS source, f.failed_at, f.stage FROM transcription_failures f"
            " JOIN audio a ON a.id = f.audio_id JOIN sources s ON s.id = a.source_id "
            f"{condition} ORDER BY f.failed_at DESC, a.id DESC LIMIT 30", params,
        )

    def save_transcription(
        self, source_id: int, audio_id: int, language: str | None, rows: Iterable[SegmentInput],
        heard_by: list[str],
    ) -> list[int]:
        heard = ",".join(n.replace(",", "_") for n in dict.fromkeys(heard_by)) or None
        ids = []
        with self._tx() as c:
            for row in rows:
                cur = c.execute(
                    "INSERT INTO segments(source_id, audio_id, started_at, ended_at, language, text, speaker,"
                    " speaker_label, heard_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (source_id, audio_id, *_segment_values(row, language), heard),
                )
                ids.append(int(cur.lastrowid))
            c.execute("DELETE FROM transcription_failures WHERE audio_id = ?", (audio_id,))
        return ids

    def save_pending_voice_capture(
        self, source_id: int, filename: str, started_at: datetime, seconds: float, voice_source: str,
        device_kind: str, vector: bytes | None, dim: int, model: str,
    ) -> tuple[int, int]:
        with self._lock:
            self._conn.execute("PRAGMA synchronous = FULL")
            try:
                with self._tx() as c:
                    audio = c.execute(
                        "INSERT INTO audio(source_id, path, started_at, duration_s, voice_source) VALUES (?, ?, ?, ?, ?)",
                        (source_id, filename, to_iso(started_at), seconds, voice_source),
                    )
                    audio_id = int(audio.lastrowid or 0)
                    c.execute("INSERT INTO voice_capture_audio VALUES (?)", (audio_id,))
                    pending = c.execute(
                        "INSERT INTO pending_voiceprints"
                        "(audio_id, source, device_kind, vector, dim, model, duration_s, status, created_at)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
                        (audio_id, voice_source, device_kind, vector, dim, model, seconds, to_iso(utcnow())),
                    )
                    return audio_id, int(pending.lastrowid or 0)
            finally:
                self._conn.execute("PRAGMA synchronous = NORMAL")

    def start_voice_capture(self, device: str, now: datetime, until: datetime) -> None:
        with self._tx() as c:
            c.execute("DELETE FROM voice_capture_windows WHERE device = ?", (device,))
            c.execute(
                "INSERT INTO voice_capture_windows(device, starts_at, ends_at) VALUES (?, ?, ?)",
                (device, to_iso(now), to_iso(until)),
            )

    def clear_voice_capture(self, device: str) -> None:
        with self._tx() as c:
            c.execute("DELETE FROM voice_capture_windows WHERE device = ?", (device,))

    def active_voice_captures(self, now: datetime) -> dict[str, str]:
        return dict(self._query(
            "SELECT device, ends_at FROM voice_capture_windows WHERE ends_at > ?", (to_iso(now),),
        ))

    def is_voice_capture(self, device: str, start: datetime, end: datetime) -> bool:
        return bool(self._query(
            "SELECT 1 FROM voice_capture_windows WHERE device = ? AND starts_at < ? AND ends_at > ? LIMIT 1",
            (device, to_iso(end), to_iso(start)),
        ))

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
    def _window_source_ids(
        c: sqlite3.Connection,
        segment_ids: list[int],
        fallback_source_id: int,
        *,
        allowed_sources: set[str] | None = None,
    ) -> list[int]:
        if not segment_ids:
            return [fallback_source_id]
        marks = ",".join("?" * len(segment_ids))
        rows = c.execute(f"SELECT source_id, heard_by FROM segments WHERE id IN ({marks})", segment_ids).fetchall()
        ids = [r[0] for r in rows]
        heard_names = list(dict.fromkeys(name for _, hb in rows for name in _split_names(hb)))
        if allowed_sources is not None:
            heard_names = [name for name in heard_names if name in allowed_sources]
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
            self._refresh_speakers(c, changed)
            return len(changed)

    @staticmethod
    def _refresh_speakers(c: sqlite3.Connection, changed: list[int]) -> None:
        changed_marks = ",".join("?" * len(changed))
        changed_set = set(changed)
        # Participant labels are derived from the transcript. Keep them current
        # even when a manual edit prevents automatic rewriting of the summary.
        seg_labels = {
            int(r[0]): (
                "我" if r[1] == "me" else (
                    r[1][7:] if isinstance(r[1], str) and r[1].startswith("person:") else str(r[2] or "说话人")
                )
            )
            for r in c.execute(
                f"SELECT id, speaker_label, speaker FROM segments WHERE id IN ({changed_marks})", changed,
            )
        }
        linked = c.execute(
            f"SELECT DISTINCT memory_id FROM summary_segments WHERE segment_id IN ({changed_marks})", changed,
        ).fetchall()
        has_edited_summary = False
        for (mid,) in linked:
            participants = list(dict.fromkeys(r[0] for r in c.execute(
                "SELECT COALESCE(s.speaker_label, s.speaker) FROM summary_segments l"
                " JOIN segments s ON s.id=l.segment_id WHERE l.memory_id=? ORDER BY s.started_at,s.id", (mid,),
            ) if r[0]))
            mrow = c.execute("SELECT details, edited_at FROM memories WHERE id=?", (mid,)).fetchone()
            if mrow and mrow[1] is not None:
                has_edited_summary = True
            det_raw = mrow[0] if mrow else None
            if det_raw:
                try:
                    det = json.loads(det_raw)
                except (TypeError, ValueError):
                    continue
            else:
                det = {}
            if not isinstance(det, dict):
                continue
            det["participants"] = participants
            polished = det.get("polished_transcript")
            if isinstance(polished, list):
                new_blocks = []
                for block in polished:
                    if isinstance(block, dict):
                        b_sids = block.get("segment_ids")
                        matched_sid = None
                        if isinstance(b_sids, list):
                            for sid in b_sids:
                                if isinstance(sid, int) and sid in changed_set:
                                    matched_sid = sid
                                    break
                        if matched_sid is None and block.get("start_segment_id") in changed_set:
                            matched_sid = block.get("start_segment_id")
                        if matched_sid is not None and matched_sid in seg_labels:
                            block = {**block, "speaker": seg_labels[matched_sid]}
                    new_blocks.append(block)
                det["polished_transcript"] = new_blocks
            c.execute(
                "UPDATE memories SET details=? WHERE id=? AND (details IS NULL OR json_valid(details))",
                (json.dumps(det, ensure_ascii=False), mid),
            )
        Store.queue_segment_refresh(c, changed)
        # If linked summary was manually edited, queue_segment_refresh skips it; still re-queue bound voice material.
        if has_edited_summary:
            c.execute(
                f"UPDATE ctx_materials SET organize_state='pending', organize_error=NULL"
                f" WHERE source_type='voice' AND id IN ("
                f"   SELECT DISTINCT material_id FROM ctx_voice_segments WHERE segment_id IN ({changed_marks})"
                f" ) AND id NOT IN (SELECT material_id FROM ctx_material_ignores)",
                changed,
            )
        from .context.propagation import mark_insights_dirty_tx

        mark_insights_dirty_tx(c, to_iso(utcnow()))

    @staticmethod
    def queue_segment_refresh(c: sqlite3.Connection, changed: list[int]) -> None:
        changed_marks = ",".join("?" * len(changed))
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
            " WHERE name = 'summarize') OR EXISTS (SELECT 1 FROM portable_segments p WHERE p.segment_id = s.id)"
            " OR EXISTS (SELECT 1 FROM summary_processed_segments p WHERE p.segment_id = s.id))"
            f" AND s.id IN ({changed_marks})"
            " AND NOT EXISTS (SELECT 1 FROM summary_segments l WHERE l.segment_id = s.id)"
            " AND NOT EXISTS (SELECT 1 FROM memories m JOIN sources src ON src.id = m.source_id"
            " LEFT JOIN summary_state st ON st.memory_id = m.id"
            " WHERE src.kind = 'system' AND m.kind IN ('summary', 'conversation') AND COALESCE(st.linked, 0) = 0"
            " AND s.started_at >= m.covers_from AND s.started_at < m.covers_to)", changed,
        )

    def summary_refreshes(self, limit: int = 20) -> list[tuple[int, int]]:
        return [tuple(row) for row in self._query(
            "SELECT st.memory_id, st.revision FROM summary_state st JOIN memories m ON m.id = st.memory_id"
            " WHERE st.revision > 0 AND m.edited_at IS NULL ORDER BY st.memory_id LIMIT ?", (limit,),
        )]

    def unorganized_corrections(self, limit: int = 500) -> list[Segment]:
        rows = self._query(
            "SELECT s.id, src.name, s.started_at, s.ended_at, s.language, s.text, s.speaker, s.speaker_label, s.speaker_confirmed"
            " FROM summary_pending_segments p JOIN segments s ON s.id = p.segment_id"
            " JOIN sources src ON src.id = s.source_id ORDER BY s.id LIMIT ?", (limit,),
        )
        return [Segment(*r) for r in rows]

    USER_MERGE_QUEUE_KEY = "summary_user_merge_queue"

    @classmethod
    def _read_user_merge_queue_tx(cls, c: sqlite3.Connection) -> dict[str, str]:
        row = c.execute("SELECT value FROM app_kv WHERE key = ?", (cls.USER_MERGE_QUEUE_KEY,)).fetchone()
        if not row or not row[0]:
            return {}
        try:
            data = json.loads(row[0])
        except (TypeError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(k): str(v) for k, v in data.items() if str(k).isdigit() and isinstance(v, str) and v}

    @classmethod
    def _write_user_merge_queue_tx(cls, c: sqlite3.Connection, queue: dict[str, str], now: datetime | None = None) -> None:
        if not queue:
            c.execute("DELETE FROM app_kv WHERE key = ?", (cls.USER_MERGE_QUEUE_KEY,))
            return
        c.execute(
            "INSERT OR REPLACE INTO app_kv(key, value, updated_at) VALUES (?, ?, ?)",
            (cls.USER_MERGE_QUEUE_KEY, json.dumps(queue, ensure_ascii=False), to_iso(now or utcnow())),
        )

    def summary_user_merges(self, limit: int = 20) -> list[tuple[int, str]]:
        row = self._query("SELECT value FROM app_kv WHERE key = ?", (self.USER_MERGE_QUEUE_KEY,))
        if not row or not row[0][0]:
            return []
        try:
            raw = json.loads(row[0][0])
        except (TypeError, ValueError):
            return []
        if not isinstance(raw, dict) or not raw:
            return []
        queue = {str(k): str(v) for k, v in raw.items() if str(k).isdigit() and isinstance(v, str) and v}
        if not queue:
            return []
        mids = sorted(int(k) for k in queue)
        marks = ",".join("?" * len(mids))
        live_rows = self._query(
            f"SELECT id, edited_at FROM memories WHERE id IN ({marks}) AND edited_at IS NOT NULL ORDER BY id",
            mids,
        )
        live = {int(r[0]): str(r[1]) for r in live_rows if queue.get(str(r[0])) == str(r[1])}
        if len(live) != len(queue):
            with self._tx() as c:
                cur_q = self._read_user_merge_queue_tx(c)
                pruned = {
                    str(k): v for k, v in cur_q.items()
                    if str(k) not in queue or (int(k) in live and live[int(k)] == v)
                }
                if pruned != cur_q:
                    self._write_user_merge_queue_tx(c, pruned)
        return [(mid, live[mid]) for mid in sorted(live)[:limit]]

    def clear_summary_user_merge(self, memory_id: int) -> None:
        with self._tx() as c:
            queue = self._read_user_merge_queue_tx(c)
            if queue.pop(str(int(memory_id)), None) is not None:
                self._write_user_merge_queue_tx(c, queue)

    def summary_refresh_count(self) -> int:
        base = int(self._query(
            "SELECT COUNT(*) FROM summary_state st JOIN memories m ON m.id = st.memory_id"
            " WHERE st.revision > 0 AND m.edited_at IS NULL",
        )[0][0])
        return base + len(self.summary_user_merges(limit=10000))

    def _summary_filter(self, memory_id: str) -> tuple[str, list[Any]]:
        mid = _memory_id(memory_id)
        rows = self._query(
            "SELECT m.covers_from, m.covers_to, st.linked, m.source_id FROM memories m"
            " LEFT JOIN summary_state st ON st.memory_id = m.id WHERE m.id = ?", (mid,),
        )
        if not rows:
            return "0", []
        start, end, linked, primary_source = rows[0]
        if linked:
            where = "s.id IN (SELECT segment_id FROM summary_segments WHERE memory_id = ?)"
            params: list[Any] = [mid]
        elif start and end:
            # Older summaries lack precise links. Their date range is only safe to
            # use with an identified recording source, never the entire store.
            where = """s.started_at >= ? AND s.started_at < ? AND EXISTS (
                SELECT 1 FROM sources origin
                WHERE origin.kind IN ('device','mic','file')
                  AND (origin.id = ? OR EXISTS (
                      SELECT 1 FROM memory_sources ms WHERE ms.memory_id = ? AND ms.source_id = origin.id
                  ))
                  AND (s.source_id = origin.id OR instr(
                      ',' || COALESCE(s.heard_by, '') || ',', ',' || replace(origin.name, ',', '_') || ','
                  ) > 0)
            )"""
            params = [start, end, primary_source, mid]
        else:
            return "0", []
        return where, params

    def summary_audio_rows(self, memory_id: str) -> list[sqlite3.Row]:
        """Include unselected neighbors to distinguish whole recordings from shared files."""
        where, params = self._summary_filter(memory_id)
        return self._query(f"""
            WITH chosen AS (SELECT s.id, s.audio_id FROM segments s WHERE {where})
            SELECT s.id, s.started_at, s.ended_at, s.audio_id, a.path, a.keep,
                   a.started_at AS audio_at, a.duration_s, chosen.id IS NOT NULL AS selected
            FROM segments s LEFT JOIN chosen ON chosen.id = s.id
            LEFT JOIN audio a ON a.id = s.audio_id
            WHERE s.audio_id IN (SELECT audio_id FROM chosen) OR (s.audio_id IS NULL AND chosen.id IS NOT NULL)
            ORDER BY a.started_at, s.audio_id, s.started_at, s.id
        """, params)

    def summary_transcript(
        self, memory_id: str, limit: int = 500, *, newest_first: bool = False,
        before: tuple[str, int] | None = None,
    ) -> list[MemoryItem]:
        where, params = self._summary_filter(memory_id)
        if before is not None:
            where += " AND (s.started_at, s.id) < (?, ?)"
            params.extend(before)
        return self._segments_where(where, params, limit, newest_first=newest_first)

    def latest_summary_for_sources(
        self,
        source_names: list[str],
        *,
        before_start: datetime,
        before_end: datetime,
        since: datetime,
    ) -> tuple[MemoryItem, list[Segment]] | None:
        """读取同输入源在当前窗口之前、尚未人工编辑的最近一条摘要记忆及其末尾几条原转写。"""
        clean_sources = [name for name in dict.fromkeys(source_names) if name]
        if not clean_sources:
            return None
        marks = ",".join("?" * len(clean_sources))
        params: list[Any] = [
            to_iso(before_start),
            to_iso(since),
            to_iso(before_end),
            *clean_sources,
            *clean_sources,
        ]
        rows = self._query(
            "SELECT m.id FROM memories m"
            " JOIN summary_state st ON st.memory_id = m.id"
            " WHERE m.kind IN ('summary', 'conversation')"
            " AND st.linked = 1 AND st.revision = 0"
            " AND m.edited_at IS NULL"
            " AND m.covers_from IS NOT NULL AND m.covers_to IS NOT NULL"
            " AND m.covers_from < ?"
            " AND m.covers_to >= ? AND m.covers_to <= ?"
            f" AND (EXISTS (SELECT 1 FROM memory_sources ms JOIN sources s ON s.id = ms.source_id WHERE ms.memory_id = m.id AND s.name IN ({marks}))"
            f" OR EXISTS (SELECT 1 FROM summary_segments ss JOIN segments seg ON seg.id = ss.segment_id JOIN sources s ON s.id = seg.source_id WHERE ss.memory_id = m.id AND s.name IN ({marks})))"
            " ORDER BY m.covers_to DESC, m.id DESC LIMIT 1",
            tuple(params),
        )
        if not rows:
            return None
        mid = int(rows[0][0])
        items = self.get_items([f"m:{mid}"])
        if not items:
            return None
        seg_rows = self._query(
            "SELECT seg.id, s.name, seg.started_at, seg.ended_at, seg.language,"
            " COALESCE(tr.reading, seg.text), seg.speaker, seg.speaker_label, seg.speaker_confirmed"
            " FROM summary_segments ss"
            " JOIN segments seg ON seg.id = ss.segment_id"
            " JOIN sources s ON s.id = seg.source_id"
            " LEFT JOIN ctx_transcript_readings tr ON tr.segment_id = seg.id"
            " WHERE ss.memory_id = ? ORDER BY seg.started_at DESC, seg.id DESC LIMIT 20",
            (mid,),
        )
        tail = [Segment(*r) for r in reversed(seg_rows)]
        return items[0], tail

    @staticmethod
    def _validate_summary_window(
        c: sqlite3.Connection, window: list[Segment], cursor: int, advance_cursor: bool,
    ) -> list[int] | None:
        ids = [item.id for item in window]
        marks = ",".join("?" * len(ids))
        if advance_cursor:
            row = c.execute("SELECT cursor FROM jobs WHERE name = 'summarize'").fetchone()
            if not ids or int((row[0] if row else None) or 0) != cursor or min(ids) <= cursor:
                return None
            if c.execute(
                f"SELECT 1 FROM summary_processed_segments WHERE segment_id IN ({marks}) LIMIT 1", ids,
            ).fetchone():
                return None
        if window:
            labels = c.execute(
                f"SELECT id, speaker_label FROM segments WHERE id IN ({marks})", ids,
            )
            if dict(labels) != {item.id: item.speaker_label for item in window}:
                return None
        return ids

    @staticmethod
    def _advance_summary_cursor(c: sqlite3.Connection, ids: list[int], now: datetime, cursor: int) -> None:
        # Chronological windows may finish later IDs before earlier ones.
        c.executemany("INSERT INTO summary_processed_segments VALUES (?)", [(sid,) for sid in ids])
        first_pending = c.execute(
            "SELECT MIN(s.id) FROM segments s WHERE s.id > ?"
            " AND NOT EXISTS (SELECT 1 FROM portable_segments p WHERE p.segment_id = s.id)"
            " AND NOT EXISTS (SELECT 1 FROM summary_processed_segments p WHERE p.segment_id = s.id)",
            (cursor,),
        ).fetchone()[0]
        advanced = c.execute(
            "SELECT COALESCE(MAX(segment_id), ?) FROM summary_processed_segments"
            " WHERE ? IS NULL OR segment_id < ?",
            (cursor, first_pending, first_pending),
        ).fetchone()[0]
        c.execute("DELETE FROM summary_processed_segments WHERE segment_id <= ?", (advanced,))
        c.execute(
            "INSERT INTO jobs(name, last_run_at, cursor) VALUES ('summarize', ?, ?)"
            " ON CONFLICT(name) DO UPDATE SET last_run_at = excluded.last_run_at, cursor = excluded.cursor",
            (to_iso(now), str(advanced)),
        )

    def save_summary_plan(
        self,
        source_id: int,
        window: list[Segment],
        now: datetime,
        cursor: int,
        merge_target: tuple[int, list[Segment], str, str, str | None, dict[str, Any], dict[str, list[str]]] | None = None,
        new_entries: list[tuple[list[Segment], str, str, str | None, dict[str, Any], dict[str, list[str]]]] | tuple[()] = (),
        *,
        transcript_reviews: list | None = None,
        processed_window: list[Segment] | None = None,
        merge_allowed_sources: set[str] | None = None,
        entry_allowed_sources: list[set[str] | None] | None = None,
    ) -> bool:
        """原子提交延续合并、多段拆分与新增摘要写入，并推进 summarize 游标。"""
        with self._tx() as c:
            ids = self._validate_summary_window(c, processed_window or window, cursor, advance_cursor=True)
            if ids is None:
                return False
            if merge_target is not None:
                mid, m_segs, m_kind, m_text, m_title, m_details, m_tags = merge_target
                row = c.execute(
                    "SELECT m.covers_from, m.covers_to FROM memories m"
                    " JOIN summary_state st ON st.memory_id = m.id"
                    " WHERE m.id = ? AND m.edited_at IS NULL AND st.revision = 0",
                    (mid,),
                ).fetchone()
                if row is None:
                    return False
                if m_segs:
                    c.executemany(
                        "INSERT OR IGNORE INTO summary_segments VALUES (?, ?)",
                        [(mid, item.id) for item in m_segs],
                    )
                    seg_first = min(item.started_at for item in m_segs)
                    seg_last = max(item.ended_at for item in m_segs)
                    old_from, old_to = row[0], row[1]
                    new_from = min(old_from, seg_first) if old_from else seg_first
                    new_to = max(old_to, seg_last) if old_to else seg_last
                else:
                    new_from, new_to = row[0], row[1]
                if m_text:
                    c.execute(
                        "UPDATE memories SET kind = ?, text = ?, title = ?, details = ?, covers_from = ?, covers_to = ? WHERE id = ?",
                        (m_kind, m_text, m_title, json.dumps(m_details, ensure_ascii=False) if m_details else None, new_from, new_to, mid),
                    )
                    c.execute("UPDATE summary_state SET refreshed_at = ? WHERE memory_id = ?", (to_iso(now), mid))
                    c.execute("DELETE FROM memory_vectors WHERE memory_id = ?", (mid,))
                    c.execute("DELETE FROM memory_tags WHERE memory_id = ?", (mid,))
                    self._insert_memory_tags(c, mid, m_tags)
                elif m_segs:
                    c.execute(
                        "UPDATE memories SET covers_from = ?, covers_to = ? WHERE id = ?",
                        (new_from, new_to, mid),
                    )
                all_sids = [int(r[0]) for r in c.execute("SELECT segment_id FROM summary_segments WHERE memory_id = ?", (mid,)).fetchall()]
                origin_ids = self._window_source_ids(c, all_sids, source_id, allowed_sources=merge_allowed_sources)
                self._set_memory_sources(c, mid, origin_ids, source_id)
            created_entries: list[tuple[int, list[Segment], str]] = []
            for idx, (e_segs, e_kind, e_text, e_title, e_details, e_tags) in enumerate(new_entries):
                if e_text and e_segs:
                    first = min(item.started_at for item in e_segs)
                    last = max(item.ended_at for item in e_segs)
                    mid = self._insert_memory(c, source_id, e_kind, e_text, now, from_iso(first), from_iso(last), None, e_title, e_details)
                    self._insert_memory_tags(c, mid, e_tags)
                    c.execute("INSERT INTO summary_state(memory_id, linked) VALUES (?, 1)", (mid,))
                    c.executemany("INSERT INTO summary_segments VALUES (?, ?)", [(mid, item.id) for item in e_segs])
                    allowed = entry_allowed_sources[idx] if entry_allowed_sources and idx < len(entry_allowed_sources) else None
                    origin_ids = self._window_source_ids(c, [item.id for item in e_segs], source_id, allowed_sources=allowed)
                    self._set_memory_sources(c, mid, origin_ids, source_id)
                    created_entries.append((mid, e_segs, e_text))
            if transcript_reviews is not None:
                save_transcript_proposals(c, transcript_reviews, now)
                if merge_target is not None:
                    mid, m_segs, _, m_text, _, _, _ = merge_target
                    final_text = m_text
                    if not final_text:
                        existing_text = c.execute("SELECT text FROM memories WHERE id = ?", (mid,)).fetchone()
                        final_text = str(existing_text[0] or "") if existing_text else ""
                    queue_voice_memory(c, mid, m_segs, now, summary_text=final_text)
                for new_mid, e_segs, e_text in created_entries:
                    queue_voice_memory(c, new_mid, e_segs, now, summary_text=e_text)
            self._advance_summary_cursor(c, ids, now, cursor)
            return True

    def save_summary(
        self, source_id: int, window: list[Segment], now: datetime, cursor: int,
        kind: str, text: str, title: str | None, details: dict[str, Any], tags: dict[str, list[str]],
        refresh: tuple[int, int] | None = None, *, retry_skipped: bool = False,
        transcript_reviews: list | None = None,
        processed_window: list[Segment] | None = None,
        allowed_sources: set[str] | None = None,
    ) -> bool:
        with self._tx() as c:
            advance_cursor = refresh is None and not retry_skipped
            ids = self._validate_summary_window(c, processed_window or window, cursor, advance_cursor)
            if ids is None:
                return False
            marks = ",".join("?" * len(ids))
            if retry_skipped:
                selection = f"FROM summary_pending_segments WHERE segment_id IN ({marks})"
                if c.execute(f"SELECT COUNT(*) {selection}", ids).fetchone()[0] != len(ids):
                    return False
                c.execute(f"DELETE {selection}", ids)
            target_mid: int | None = None
            if refresh is not None:
                mid, revision = refresh
                target_mid = mid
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
                    origin_ids = self._window_source_ids(c, [item.id for item in window], source_id, allowed_sources=allowed_sources)
                    self._set_memory_sources(c, mid, origin_ids, source_id)
            else:
                if text:
                    first = min(item.started_at for item in window)
                    last = max(item.ended_at for item in window)
                    mid = self._insert_memory(c, source_id, kind, text, now, from_iso(first), from_iso(last), None, title, details)
                    target_mid = mid
                    self._insert_memory_tags(c, mid, tags)
                    c.execute("INSERT INTO summary_state(memory_id, linked) VALUES (?, 1)", (mid,))
                    c.executemany("INSERT INTO summary_segments VALUES (?, ?)", [(mid, item.id) for item in window])
                    origin_ids = self._window_source_ids(c, [item.id for item in window], source_id, allowed_sources=allowed_sources)
                    self._set_memory_sources(c, mid, origin_ids, source_id)
                if advance_cursor:
                    self._advance_summary_cursor(c, ids, now, cursor)
            if transcript_reviews is not None:
                save_transcript_proposals(c, transcript_reviews, now)
                if target_mid is not None and text:
                    queue_voice_memory(c, target_mid, window, now, summary_text=text)
            return True

    def save_user_merged_summary(
        self, source_id: int, window: list[Segment], now: datetime,
        memory_id: int, expected_edited_at: str, kind: str,
        text: str | None, title: str | None, details: dict[str, Any], tags: dict[str, list[str]],
        *, keep_existing: bool = False, transcript_reviews: list | None = None,
    ) -> bool:
        """重建时补充融合用户手动编辑过的摘要：只在不冲突时补充，保留 edited_at/edited_by 并可回退。"""
        mid = int(memory_id)
        when = to_iso(now)
        with self._tx() as c:
            queue = self._read_user_merge_queue_tx(c)
            if str(mid) not in queue:
                return False
            row = c.execute("SELECT edited_at FROM memories WHERE id = ?", (mid,)).fetchone()
            queue.pop(str(mid), None)
            self._write_user_merge_queue_tx(c, queue, now)
            if row is None or str(row[0] or "") != expected_edited_at:
                return False
            c.execute(
                "INSERT INTO summary_state(memory_id, linked, revision, refreshed_at) VALUES (?, 1, 0, ?)"
                " ON CONFLICT(memory_id) DO UPDATE SET revision = 0, refreshed_at = excluded.refreshed_at",
                (mid, when),
            )
            if not keep_existing and text:
                before = self._snapshot(c, mid)
                c.execute(
                    "INSERT INTO memory_edits(memory_id, at, editor, reason, before_json) VALUES (?, ?, ?, ?, ?)",
                    (mid, when, "locket-organizer", "重建时由整理模型补充融合（保留用户确认口径）",
                     json.dumps(before, ensure_ascii=False)),
                )
                c.execute(
                    "UPDATE memories SET kind = ?, text = ?, title = ?, details = ? WHERE id = ?",
                    (kind, text, title or None, json.dumps(details, ensure_ascii=False) if details else None, mid),
                )
                c.execute("DELETE FROM ctx_agent_memory_summaries WHERE memory_id = ?", (mid,))
                c.execute("DELETE FROM memory_vectors WHERE memory_id = ?", (mid,))
                c.execute("DELETE FROM memory_tags WHERE memory_id = ?", (mid,))
                self._insert_memory_tags(c, mid, tags)
                origin_ids = self._window_source_ids(c, [item.id for item in window], source_id)
                self._set_memory_sources(c, mid, origin_ids, source_id)
            if transcript_reviews is not None:
                save_transcript_proposals(c, transcript_reviews, now)
                if not keep_existing and text:
                    final_text = text
                else:
                    existing_text = c.execute("SELECT text FROM memories WHERE id = ?", (mid,)).fetchone()
                    final_text = str(existing_text[0] or "") if existing_text else ""
                queue_voice_memory(c, mid, window, now, summary_text=final_text)
            return True

    def save_refresh_entries(
        self,
        source_id: int,
        refresh: tuple[int, int],
        window: list[Segment],
        now: datetime,
        entries: list[tuple[list[Segment], str, str, str | None, dict[str, Any], dict[str, list[str]]]],
        *,
        transcript_reviews: list | None = None,
        entry_allowed_sources: list[set[str] | None] | None = None,
    ) -> bool:
        """重建/规则刷新时支持把多设备旧摘要拆分为多条独立记忆，并隔离语音材料。"""
        mid, revision = refresh
        if not entries or not all(e_segs for e_segs, *_ in entries):
            return False
        when = to_iso(now)
        with self._tx() as c:
            if self._validate_summary_window(c, window, 0, advance_cursor=False) is None:
                return False
            updated = c.execute(
                "UPDATE summary_state SET linked = 1, revision = 0, refreshed_at = ?"
                " WHERE memory_id = ? AND revision = ? AND EXISTS"
                " (SELECT 1 FROM memories WHERE id = ? AND edited_at IS NULL)",
                (when, mid, revision, mid),
            )
            if not updated.rowcount:
                return False

            first_segs, first_kind, first_text, first_title, first_details, first_tags = entries[0]
            first_from = min(item.started_at for item in first_segs)
            first_to = max(item.ended_at for item in first_segs)
            c.execute(
                "UPDATE memories SET kind = ?, text = ?, title = ?, details = ?,"
                " covers_from = ?, covers_to = ? WHERE id = ?",
                (
                    first_kind,
                    first_text,
                    first_title,
                    json.dumps(first_details, ensure_ascii=False) if first_details else None,
                    first_from,
                    first_to,
                    mid,
                ),
            )
            c.execute("DELETE FROM summary_segments WHERE memory_id = ?", (mid,))
            c.executemany(
                "INSERT OR IGNORE INTO summary_segments VALUES (?, ?)",
                [(mid, item.id) for item in first_segs],
            )
            c.execute("DELETE FROM memory_vectors WHERE memory_id = ?", (mid,))
            c.execute("DELETE FROM ctx_agent_memory_summaries WHERE memory_id = ?", (mid,))
            c.execute("DELETE FROM memory_tags WHERE memory_id = ?", (mid,))
            self._insert_memory_tags(c, mid, first_tags)
            first_allowed = entry_allowed_sources[0] if entry_allowed_sources else None
            origin_ids = self._window_source_ids(c, [item.id for item in first_segs], source_id, allowed_sources=first_allowed)
            self._set_memory_sources(c, mid, origin_ids, source_id)

            result_entries: list[tuple[int, list[Segment], str]] = [(mid, first_segs, first_text)]
            for idx, (e_segs, e_kind, e_text, e_title, e_details, e_tags) in enumerate(entries[1:], start=1):
                e_first = min(item.started_at for item in e_segs)
                e_last = max(item.ended_at for item in e_segs)
                new_mid = self._insert_memory(
                    c, source_id, e_kind, e_text, now, from_iso(e_first), from_iso(e_last), None, e_title, e_details,
                )
                self._insert_memory_tags(c, new_mid, e_tags)
                c.execute(
                    "INSERT INTO summary_state(memory_id, linked, revision, refreshed_at) VALUES (?, 1, 0, ?)",
                    (new_mid, when),
                )
                c.executemany(
                    "INSERT OR IGNORE INTO summary_segments VALUES (?, ?)",
                    [(new_mid, item.id) for item in e_segs],
                )
                allowed = entry_allowed_sources[idx] if entry_allowed_sources and idx < len(entry_allowed_sources) else None
                new_origin_ids = self._window_source_ids(c, [item.id for item in e_segs], source_id, allowed_sources=allowed)
                self._set_memory_sources(c, new_mid, new_origin_ids, source_id)
                result_entries.append((new_mid, e_segs, e_text))

            first_seg_ids = {item.id for item in first_segs}
            detached_seg_ids = [item.id for item in window if item.id not in first_seg_ids]
            if detached_seg_ids and c.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'ctx_voice_segments'",
            ).fetchone():
                for off in range(0, len(detached_seg_ids), 400):
                    chunk = detached_seg_ids[off:off + 400]
                    marks = ",".join("?" * len(chunk))
                    c.execute(f"DELETE FROM ctx_voice_segments WHERE segment_id IN ({marks})", chunk)

            if transcript_reviews is not None:
                save_transcript_proposals(c, transcript_reviews, now)
                for target_mid, e_segs, e_text in result_entries:
                    if e_text:
                        queue_voice_memory(c, target_mid, e_segs, now, summary_text=e_text)
            return True

    def replace_summary_entries(
        self,
        source_id: int,
        memory_id: int,
        window: list[Segment],
        now: datetime,
        entries: list[tuple[list[Segment], str, str, str | None, dict[str, Any], dict[str, list[str]]]],
        *,
        editor: str = "owner",
        reason: str = "重新整理录音记忆",
        transcript_reviews: list | None = None,
        entry_allowed_sources: list[set[str] | None] | None = None,
    ) -> list[int] | None:
        """单条录音记忆重新整理：原位更新第一项（记录编辑历史），其余拆分项新建为独立记忆并隔离语音材料。"""
        mid = int(memory_id)
        if not entries or not all(e_segs for e_segs, *_ in entries):
            return None
        when = to_iso(now)
        with self._tx() as c:
            if self._validate_summary_window(c, window, 0, advance_cursor=False) is None:
                return None
            row = c.execute(
                "SELECT kind FROM memories WHERE id = ?",
                (mid,),
            ).fetchone()
            if row is None or str(row[0] or "") not in ("summary", "conversation"):
                return None
            before = self._snapshot(c, mid)
            c.execute(
                "INSERT INTO memory_edits(memory_id, at, editor, reason, before_json) VALUES (?, ?, ?, ?, ?)",
                (mid, when, editor, reason[:300], json.dumps(before, ensure_ascii=False)),
            )
            queue = self._read_user_merge_queue_tx(c)
            if queue.pop(str(mid), None) is not None:
                self._write_user_merge_queue_tx(c, queue, now)

            first_segs, first_kind, first_text, first_title, first_details, first_tags = entries[0]
            first_from = min(item.started_at for item in first_segs)
            first_to = max(item.ended_at for item in first_segs)
            c.execute(
                "UPDATE memories SET kind = ?, text = ?, title = ?, details = ?,"
                " covers_from = ?, covers_to = ?, edited_at = NULL, edited_by = NULL WHERE id = ?",
                (
                    first_kind,
                    first_text,
                    first_title,
                    json.dumps(first_details, ensure_ascii=False) if first_details else None,
                    first_from,
                    first_to,
                    mid,
                ),
            )
            c.execute(
                "INSERT INTO summary_state(memory_id, linked, revision, refreshed_at) VALUES (?, 1, 0, ?)"
                " ON CONFLICT(memory_id) DO UPDATE SET linked = 1, revision = 0, refreshed_at = excluded.refreshed_at",
                (mid, when),
            )
            c.execute("DELETE FROM summary_segments WHERE memory_id = ?", (mid,))
            c.executemany(
                "INSERT OR IGNORE INTO summary_segments VALUES (?, ?)",
                [(mid, item.id) for item in first_segs],
            )
            c.execute("DELETE FROM memory_vectors WHERE memory_id = ?", (mid,))
            c.execute("DELETE FROM ctx_agent_memory_summaries WHERE memory_id = ?", (mid,))
            c.execute("DELETE FROM memory_tags WHERE memory_id = ?", (mid,))
            self._insert_memory_tags(c, mid, first_tags)
            first_allowed = entry_allowed_sources[0] if entry_allowed_sources else None
            origin_ids = self._window_source_ids(c, [item.id for item in first_segs], source_id, allowed_sources=first_allowed)
            self._set_memory_sources(c, mid, origin_ids, source_id)

            result_entries: list[tuple[int, list[Segment], str]] = [(mid, first_segs, first_text)]
            for idx, (e_segs, e_kind, e_text, e_title, e_details, e_tags) in enumerate(entries[1:], start=1):
                e_first = min(item.started_at for item in e_segs)
                e_last = max(item.ended_at for item in e_segs)
                new_mid = self._insert_memory(
                    c, source_id, e_kind, e_text, now, from_iso(e_first), from_iso(e_last), None, e_title, e_details,
                )
                self._insert_memory_tags(c, new_mid, e_tags)
                c.execute(
                    "INSERT INTO summary_state(memory_id, linked, revision, refreshed_at) VALUES (?, 1, 0, ?)",
                    (new_mid, when),
                )
                c.executemany(
                    "INSERT OR IGNORE INTO summary_segments VALUES (?, ?)",
                    [(new_mid, item.id) for item in e_segs],
                )
                allowed = entry_allowed_sources[idx] if entry_allowed_sources and idx < len(entry_allowed_sources) else None
                new_origin_ids = self._window_source_ids(c, [item.id for item in e_segs], source_id, allowed_sources=allowed)
                self._set_memory_sources(c, new_mid, new_origin_ids, source_id)
                result_entries.append((new_mid, e_segs, e_text))

            first_seg_ids = {item.id for item in first_segs}
            detached_seg_ids = [item.id for item in window if item.id not in first_seg_ids]
            if detached_seg_ids and c.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'ctx_voice_segments'",
            ).fetchone():
                for off in range(0, len(detached_seg_ids), 400):
                    chunk = detached_seg_ids[off:off + 400]
                    marks = ",".join("?" * len(chunk))
                    c.execute(f"DELETE FROM ctx_voice_segments WHERE segment_id IN ({marks})", chunk)

            if transcript_reviews is not None:
                save_transcript_proposals(c, transcript_reviews, now)
                for target_mid, e_segs, e_text in result_entries:
                    if e_text:
                        queue_voice_memory(c, target_mid, e_segs, now, summary_text=e_text)

            return [target_mid for target_mid, _, _ in result_entries]

    def transcript_readings(self, ids: list[int]) -> dict[int, str]:
        readings = {}
        for start in range(0, len(ids), 500):
            batch = ids[start:start + 500]
            marks = ",".join("?" for _ in batch)
            readings.update(self._query(
                f"SELECT segment_id, reading FROM ctx_transcript_readings WHERE segment_id IN ({marks})", batch,
            ))
        return readings

    def known_vocabulary(self, limit: int = 300) -> list[str]:
        """已确认人物、别名、项目和重复出现的人物/地点标签。"""
        terms: list[str] = []
        seen: set[str] = set()

        def _add(val: Any) -> None:
            s = str(val or "").strip()
            if not s or s == "me":
                return
            key = normalized(s)
            if not key or key in seen:
                return
            seen.add(key)
            terms.append(s)

        for row in self._query(
            "SELECT canonical_name FROM ctx_entities"
            " WHERE kind = 'person' AND confirmed = 1 AND status = 'active'"
            " ORDER BY updated_at DESC, id DESC LIMIT 150"
        ):
            _add(row[0])
        for row in self._query(
            "SELECT a.alias FROM ctx_aliases a JOIN ctx_entities e ON e.id = a.entity_id"
            " WHERE e.kind = 'person' AND e.status = 'active' AND a.confirmed = 1"
            " ORDER BY e.updated_at DESC, a.rowid DESC LIMIT 150"
        ):
            _add(row[0])
        for row in self._query(
            "SELECT canonical_name FROM ctx_entities"
            " WHERE kind = 'project' AND status = 'active'"
            " ORDER BY confirmed DESC, updated_at DESC, id DESC LIMIT 100"
        ):
            _add(row[0])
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
        for row in rows:
            _add(row[0])
        return terms[:max(1, limit)]

    def known_person_terms(self, limit: int = 300) -> set[str]:
        """已确认人物规范名、别名及声纹/人物标签（专用于二字近音模糊匹配）。"""
        terms: list[str] = []
        seen: set[str] = set()

        def _add(val: Any) -> None:
            s = str(val or "").strip()
            if not s or s == "me":
                return
            key = normalized(s)
            if not key or key in seen:
                return
            seen.add(key)
            terms.append(s)

        for row in self._query(
            "SELECT canonical_name FROM ctx_entities"
            " WHERE kind = 'person' AND status = 'active' AND confirmed = 1"
            " ORDER BY updated_at DESC, id DESC LIMIT 150"
        ):
            _add(row[0])
        for row in self._query(
            "SELECT a.alias FROM ctx_aliases a JOIN ctx_entities e ON e.id = a.entity_id"
            " WHERE e.kind = 'person' AND e.status = 'active' AND a.confirmed = 1"
            " ORDER BY e.updated_at DESC, a.rowid DESC LIMIT 150"
        ):
            _add(row[0])
        for row in self._query(
            "SELECT person FROM voice_samples GROUP BY person ORDER BY MAX(id) DESC LIMIT 100"
        ):
            _add(row[0])
        for row in self._query(
            "SELECT substr(speaker_label, 8) FROM segments"
            " WHERE speaker_confirmed = 1 AND speaker_label LIKE 'person:%'"
            " GROUP BY speaker_label ORDER BY MAX(id) DESC LIMIT 100"
        ):
            _add(row[0])
        return set(terms[:max(1, limit)])

    def tag_counts(
        self, tag_type: str, since: datetime | None = None, limit: int = 100, offset: int = 0,
    ) -> list[dict[str, Any]]:
        """某类标签的取值、条目数和最近出现时间,按条目数从多到少。"""
        where, params = _time_filter(MEMORY_AT, since, None)
        rows = self._query(
            f"SELECT t.value, COUNT(*) AS n, MAX({MEMORY_AT}) AS last_at"
            " FROM memory_tags t JOIN memories m ON m.id = t.memory_id"
            f" WHERE t.type = ? {''.join(' AND ' + w for w in where)}"
            " GROUP BY t.value COLLATE NOCASE ORDER BY n DESC, last_at DESC LIMIT ? OFFSET ?",
            [tag_type, *params, max(1, limit), max(0, offset)],
        )
        return [{"value": r[0], "count": r[1], "last": r[2]} for r in rows]

    def topic_previews(self, names: list[str], kinds: list[str]) -> dict[str, str]:
        sql = (
            "SELECT m.text FROM memory_tags t JOIN memories m ON m.id = t.memory_id"
            " WHERE t.type = 'topic' AND t.value = ? COLLATE NOCASE"
            f" AND m.kind IN ({','.join('?' * len(kinds))})"
            f" ORDER BY {MEMORY_AT} DESC, m.id DESC LIMIT 1"
        )
        with self._lock:
            previews = {}
            for name in names:
                row = self._conn.execute(sql, (name, *kinds)).fetchone()
                if row and row[0].strip():
                    first = row[0].strip().splitlines()[0]
                    sentence = re.split(r"(?<=[。！？!?])|(?<=\.)\s", first, maxsplit=1)[0].strip()
                    previews[name] = sentence if len(sentence) <= 110 else sentence[:109] + "…"
        return previews

    def delete_topic(self, name: str, *, delete_memories: bool, trash_actor: str) -> dict[str, int]:
        where = "type = 'topic' AND value = ? COLLATE NOCASE"
        when = to_iso(utcnow())
        with self._tx() as c:
            if not delete_memories:
                tags = c.execute(f"DELETE FROM memory_tags WHERE {where}", (name,)).rowcount
                return {"tags": tags, "memories": 0}
            ids = [r[0] for r in c.execute(f"SELECT DISTINCT memory_id FROM memory_tags WHERE {where}", (name,))]
            # Chunk the snapshot and delete operations for SQLite builds with smaller parameter limits.
            for index in range(0, len(ids), 500):
                batch = ids[index : index + 500]
                self._snapshot_to_trash(c, [], batch, trash_actor, when)
                _delete_ids(c, "memories", batch)
            return {"tags": len(ids), "memories": len(ids)}

    def source_counts(
        self, since: datetime | None = None, limit: int | None = None, offset: int = 0,
    ) -> list[dict[str, Any]]:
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
        return out[max(0, offset) : max(0, offset) + limit] if limit is not None else out[max(0, offset) :]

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
        filters: dict | None = None,
    ) -> list[MemoryItem]:
        """按词或筛选条件检索。显式查询 segment 时 person 匹配说话人，否则匹配记忆人物标签。
        ids 用于过滤语义检索候选。"""
        items, _ = self.search_page(
            query, since=since, until=until, limit=limit, kinds=kinds,
            topic=topic, person=person, source=source, ids=ids, offset=offset, filters=filters,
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
        filters: dict | None = None,
    ) -> tuple[list[MemoryItem], bool]:
        """分页检索，返回 (当前页条目, 是否还有更多)。"""
        terms = query.split()
        tagged = bool(topic or person or source or ids is not None)
        if not terms and not tagged and not kinds and not (since or until or filters):
            return [], False
        offset = max(0, offset)
        fetch = max(1, limit) + offset + 1
        want_segments = (kinds is None or "segment" in kinds) and (
            (not tagged and bool(terms or kinds or since or until or filters))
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
            items += self._search_segments(terms, since, until, fetch, person, source, filters)
        if want_memories:
            items += self._search_memories(terms, since, until, fetch, mem_kinds, topic, person, source, ids, filters)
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
        *,
        source_kind: str | None = None,
    ) -> list[MemoryItem]:
        where, params = _time_filter(MEMORY_AT, since, until)
        if source_kind:
            where.append("src.kind = ?")
            params.append(source_kind)
        if kinds:
            where.append(f"m.kind IN ({','.join('?' * len(kinds))})")
            params.extend(kinds)
        items = self._memories_where(" AND ".join(where) or "1", params, limit, newest_first=True, offset=offset)
        return items

    def recent_review_material(self, since: datetime, until: datetime, kinds: list[str]) -> list[MemoryItem]:
        bounds = [to_iso(since), to_iso(until)]
        where = (
            f"((m.created_at >= ? AND m.created_at < ?) OR ({MEMORY_AT} >= ? AND {MEMORY_AT} < ?))"
            f" AND m.kind IN ({','.join('?' * len(kinds))})"
        )
        return self._memories_where(where, [*bounds, *bounds, *kinds], 200, newest_first=True)

    def add_profile_observations(
        self, source_name: str, observations: list[dict[str, Any]], now: datetime,
    ) -> list[int]:
        received = to_iso(now)
        ids = []
        with self._tx() as c:
            for observation in observations:
                project_id = observation["scope_project_id"]
                payload = json.dumps(observation, ensure_ascii=False, sort_keys=True)
                row = c.execute(
                    "SELECT id FROM profile_observations WHERE source_name = ? AND project_id IS ?"
                    " AND input_json = ? AND received_at >= ? ORDER BY id DESC LIMIT 1",
                    (source_name, project_id, payload, to_iso(now - timedelta(days=30))),
                ).fetchone()
                if row:
                    ids.append(row["id"])
                    continue
                cursor = c.execute(
                    "INSERT INTO profile_observations(source_name, project_id, input_json, received_at) VALUES (?, ?, ?, ?)",
                    (source_name, project_id, payload, received),
                )
                ids.append(int(cursor.lastrowid or 0))
            self._touch_sync_report_tx(c, source_name, received)
        return ids

    def pending_profile_observations(self, until: datetime) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT o.*, p.name AS project_name FROM profile_observations o"
            " LEFT JOIN work_projects p ON p.id = o.project_id"
            " WHERE o.reviewed_at IS NULL AND o.received_at <= ? ORDER BY o.received_at, o.id LIMIT 100",
            (to_iso(until),),
        )
        return [
            {"id": r["id"], "source": r["source_name"], "project": r["project_name"],
             "received_at": r["received_at"], **json.loads(r["input_json"])}
            for r in rows
        ]

    def mark_profile_observations_reviewed(self, ids: list[int], now: datetime) -> None:
        if ids:
            with self._tx() as c:
                c.executemany("UPDATE profile_observations SET reviewed_at = ? WHERE id = ?",
                              [(to_iso(now), observation_id) for observation_id in ids])

    def recent_focus_reports(self, since: datetime, until: datetime) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT u.*, p.name AS project_name FROM work_updates u JOIN work_projects p ON p.id = u.project_id"
            " WHERE u.occurred_at >= ? AND u.occurred_at <= ? AND p.status = 'active'"
            " ORDER BY u.occurred_at DESC, u.id DESC LIMIT 80",
            (to_iso(since), to_iso(until)),
        )
        return [{**self._update_dict(row), "project_name": row["project_name"]} for row in rows]

    def recent_review_reports(self, since: datetime, until: datetime) -> list[dict[str, Any]]:
        return [self._update_dict(r) for r in self._query(
            "SELECT * FROM work_updates WHERE ingested_at >= ? AND ingested_at < ?"
            " ORDER BY ingested_at DESC, id DESC LIMIT 50",
            (to_iso(since), to_iso(until)),
        )]

    _SUMMARY_FILTER = (
        " AND NOT EXISTS (SELECT 1 FROM portable_segments p WHERE p.segment_id = s.id)"
        " AND NOT EXISTS (SELECT 1 FROM summary_processed_segments p WHERE p.segment_id = s.id)"
    )

    def pending_summary_count(self, last_id: int) -> int:
        return int(self._query(
            "SELECT count(*) FROM (SELECT s.id FROM segments s WHERE s.id > ?"
            + self._SUMMARY_FILTER +
            " UNION SELECT segment_id FROM summary_pending_segments)", (last_id,),
        )[0][0])

    def segments_after(self, last_id: int, limit: int = 500, *, for_summary: bool = False) -> list[Segment]:
        pending = self._SUMMARY_FILTER if for_summary else ""
        order = "s.started_at, s.id" if for_summary else "s.id"
        rows = self._query(
            "SELECT s.id, src.name, s.started_at, s.ended_at, s.language, s.text, s.speaker, s.speaker_label, s.speaker_confirmed"
            " FROM segments s JOIN sources src ON src.id = s.source_id"
            f" WHERE s.id > ?{pending} ORDER BY {order} LIMIT ?",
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
                " OR s.id <= COALESCE((SELECT CAST(cursor AS INTEGER) FROM jobs WHERE name = 'summarize'), 0)"
                " OR EXISTS (SELECT 1 FROM summary_processed_segments p WHERE p.segment_id = s.id)) LIMIT 1",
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
            c.execute("DELETE FROM transcription_failures WHERE audio_id = ?", (audio_id,))
        for _, path in audio:
            self._unlink(path)
        return ids

    def transcript_page(
        self, *, query: str, since: datetime | None, until: datetime | None,
        source: str, limit: int, offset: int, filters: dict | None = None,
    ) -> list[MemoryItem]:
        clauses, params = _time_filter("s.started_at", since, until)
        dims.constrain(clauses, params, filters, "segment")
        if source:
            clauses.append(TRANSCRIPT_SOURCE_MATCH)
            params.extend([source, f"%,{_escape_like(source.replace(',', '_'))},%"])
        if term := query.strip():
            clauses.append("""(instr(lower(s.text), lower(?)) > 0 OR EXISTS (
                SELECT 1 FROM ctx_transcript_readings r WHERE r.segment_id = s.id
                AND instr(lower(r.reading), lower(?)) > 0))""")
            params.extend([term, term])
        return self._segments_where(
            " AND ".join(clauses) or "1", params, limit, newest_first=True, offset=offset, with_dimensions=True,
        )

    @staticmethod
    def segment_conditions(terms, since, until, person, source, filters):
        where, params = _time_filter("s.started_at", since, until)
        dims.constrain(where, params, filters, "segment", mixed=True)
        if person:
            name = person.strip()
            if name.casefold() in {"me", "我"}:
                where.append("s.speaker = 'me'")
            else:
                where.append("s.speaker_label = ? COLLATE NOCASE")
                params.append(f"person:{name}")
        if source:
            where.append(TRANSCRIPT_SOURCE_MATCH)
            params.extend([source, f"%,{_escape_like(source)},%"])
        if terms:
            match_sql, match_params = _match_clause("s", "segments_fts", terms)
            where, params = [match_sql, *where], match_params + params
        return where, params

    @staticmethod
    def memory_conditions(terms, since, until, kinds, topic, person, source, filters):
        where, params = _time_filter(MEMORY_AT, since, until)
        dims.constrain(where, params, filters, "memory", mixed=True)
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
        return where, params

    def _search_segments(
        self,
        terms: list[str],
        since: datetime | None,
        until: datetime | None,
        limit: int,
        person: str | None,
        source: str | None = None,
        filters: dict | None = None,
    ) -> list[MemoryItem]:
        where, params = self.segment_conditions(terms, since, until, person, source, filters)
        return self._segments_where(" AND ".join(where) or "1", params, limit, newest_first=True, with_dimensions=True)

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
        filters: dict | None = None,
    ) -> list[MemoryItem]:
        if ids == []:
            return []
        where, params = self.memory_conditions(terms, since, until, kinds, topic, person, source, filters)
        if ids is not None:
            where.append(f"m.id IN ({','.join('?' * len(ids))})")
            params.extend(ids)
        return self._memories_where(" AND ".join(where) or "1", params, limit, newest_first=True, with_dimensions=True)

    def transcript_between(
        self, since: datetime, until: datetime, limit: int, offset: int, *, source: str | None = None,
        newest_first: bool = False,
    ) -> list[MemoryItem]:
        where = "s.started_at >= ? AND s.started_at < ?"
        params = [to_iso(since), to_iso(until)]
        if source:
            where += f" AND {TRANSCRIPT_SOURCE_MATCH}"
            params.extend([source, f"%,{_escape_like(source.replace(',', '_'))},%"])
        return self._segments_where(where, params, limit, newest_first=newest_first, offset=offset)

    def latest_transcript_at(self, source: str | None = None) -> str | None:
        if source:
            return self._query(
                "SELECT MAX(s.started_at) FROM segments s JOIN sources src ON src.id = s.source_id"
                f" WHERE {TRANSCRIPT_SOURCE_MATCH}",
                (source, f"%,{_escape_like(source.replace(',', '_'))},%"),
            )[0][0]
        return self._query("SELECT MAX(started_at) FROM segments")[0][0]

    def _segments_where(
        self, where: str, params: list[Any], limit: int, newest_first: bool = False, offset: int = 0, with_dimensions: bool = False,
    ) -> list[MemoryItem]:
        order = "DESC" if newest_first else "ASC"
        extra = ", " + dims.projection("segment") if with_dimensions else ""
        rows = self._query(
            "SELECT s.id, s.text, s.started_at, s.ended_at, s.language, s.speaker, s.speaker_label, s.speaker_confirmed, s.heard_by, src.name, src.kind, a.path AS audio_path"
            f"{extra}"
            " FROM segments s JOIN sources src ON src.id = s.source_id LEFT JOIN audio a ON s.audio_id = a.id"
            f" WHERE {where} ORDER BY s.started_at {order}, s.id {order} LIMIT ? OFFSET ?",
            [*params, limit, offset],
        )
        return [
            MemoryItem(
                dimensions=dims.values("segment", r) if with_dimensions else None,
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
        self, where: str, params: list[Any], limit: int, newest_first: bool = False, offset: int = 0, with_dimensions: bool = False,
    ) -> list[MemoryItem]:
        order = "DESC" if newest_first else "ASC"
        extra = ", " + dims.projection("memory") if with_dimensions else ""
        rows = self._query(
            f"SELECT m.id, m.kind, m.text, {MEMORY_AT} AS at, m.covers_to, m.confidence, m.title, m.details,"
            " m.edited_by, m.edited_at, st.revision, src.name, src.kind AS skind"
            f"{extra}"
            " FROM memories m JOIN sources src ON src.id = m.source_id"
            " LEFT JOIN summary_state st ON st.memory_id = m.id"
            f" WHERE {where} ORDER BY at {order}, m.id {order} LIMIT ? OFFSET ?",
            [*params, limit, max(0, offset)],
        )
        tags = self._tags_for([r["id"] for r in rows])
        mem_sources = self._sources_for([r["id"] for r in rows])
        return [
            MemoryItem(
                dimensions=dims.values("memory", r) if with_dimensions else None,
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

    def day_counts(
        self, since: datetime, until: datetime, tz: tzinfo, *, source: str | None = None,
    ) -> dict[str, dict[str, int]]:
        """按用户时区统计 [since, until) 内每天的记忆和转写分段数。"""
        a, b = to_iso(since), to_iso(until)
        counts: dict[str, dict[str, int]] = {}
        if source:
            seg_rows = self._query(
                "SELECT s.started_at FROM segments s JOIN sources src ON src.id = s.source_id"
                f" WHERE s.started_at >= ? AND s.started_at < ? AND {TRANSCRIPT_SOURCE_MATCH}",
                (a, b, source, f"%,{_escape_like(source.replace(',', '_'))},%"),
            )
        else:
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
        """删除超过保留期且未标记保存的录音。转写文本保留。返回删除的录音条数。

        转写失败的录音不自动删除:它没有文字,音频是唯一的原件,只随用户的主动删除而消失。
        """
        cutoff = (now or utcnow()) - timedelta(hours=max_age_hours)
        with self._tx() as c:
            rows = c.execute(
                "SELECT id, path FROM audio WHERE keep = 0 AND started_at < ?"
                " AND NOT EXISTS (SELECT 1 FROM pending_voiceprints p WHERE p.audio_id = audio.id"
                " AND p.status = 'pending')"
                " AND NOT EXISTS (SELECT 1 FROM transcription_failures f WHERE f.audio_id = audio.id)"
                " AND NOT EXISTS (SELECT 1 FROM audio_transcription_queue q WHERE q.audio_id = audio.id)",
                (to_iso(cutoff),)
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
        limit: int | None = 100,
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
        reviews = {
            (r["memory_id"], r["category"], r["item_key"]): {
                "status": r["status"], "evidence_id": f"m:{r['evidence_id']}",
            }
            for r in self._query("SELECT * FROM commitment_reviews")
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
                        "review": None if st else reviews.get((mid, cat, key)),
                    })
        total = len(extracted)
        offset = max(0, offset)
        limit = total if limit is None else max(1, limit)
        page = extracted[offset : offset + limit]
        return {
            "items": page,
            "total": total,
            "has_more": offset + limit < total,
            "counts": {"open": open_count, "done": done_count},
        }

    def save_commitment_reviews(
        self, reviews: list[tuple[dict[str, Any], str, str]], reviewed_at: datetime,
    ) -> None:
        with self._tx() as c:
            for item, status, evidence_id in reviews:
                if status == "open":
                    c.execute(
                        "DELETE FROM commitment_reviews WHERE memory_id = ? AND category = ? AND item_key = ?",
                        (_memory_id(item["memory_id"]), item["category"], item["item_key"]),
                    )
                    continue
                mid, evid = _memory_id(item["memory_id"]), _memory_id(evidence_id)
                c.execute(
                    "INSERT INTO commitment_reviews(memory_id, category, item_key, evidence_id, status)"
                    " SELECT ?, ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM memories WHERE id = ?)"
                    " AND EXISTS (SELECT 1 FROM memories WHERE id = ?)"
                    " AND NOT EXISTS (SELECT 1 FROM commitment_states WHERE memory_id = ? AND category = ? AND item_key = ?)"
                    " ON CONFLICT(memory_id, category, item_key) DO UPDATE SET"
                    " evidence_id = excluded.evidence_id, status = excluded.status",
                    (mid, item["category"], item["item_key"], evid, status, mid, evid,
                     mid, item["category"], item["item_key"]),
                )
            self._set_job_tx(c, "commitment_review", reviewed_at, None)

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
            self.write_commitment_state(c, mid, category, key, done, when, actor)
        return {
            "memory_id": f"m:{mid}",
            "category": category,
            "item_key": key,
            "done": bool(done),
            "updated_at": when,
            "updated_by": actor,
        }

    @staticmethod
    def write_commitment_state(c: sqlite3.Connection, mid: int, category: str, key: str, done: bool,
                               when: str, actor: str) -> None:
        c.execute(
            "INSERT INTO commitment_states(memory_id, category, item_key, done, updated_at, updated_by)"
            " VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(memory_id, category, item_key) DO UPDATE SET"
            " done=excluded.done, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
            (mid, category, key, int(bool(done)), when, actor),
        )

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

    def purge_trash(
        self, trash_ids: list[int] | None = None, older_than: datetime | None = None, *,
        check_count: Callable[[int], None] | None = None,
    ) -> int:
        with self._tx() as c:
            if trash_ids is not None:
                if not trash_ids:
                    return 0
                marks = ",".join("?" * len(trash_ids))
                match, params = f" WHERE id IN ({marks})", tuple(trash_ids)
            elif older_than is not None:
                match, params = " WHERE deleted_at < ?", (to_iso(older_than),)
            else:
                match, params = "", ()
            if check_count is not None:
                check_count(int(c.execute("SELECT COUNT(*) FROM trash" + match, params).fetchone()[0]))
            return c.execute("DELETE FROM trash" + match, params).rowcount

    @staticmethod
    def _range_rows(
        c: sqlite3.Connection, since: datetime, until: datetime,
    ) -> tuple[list[sqlite3.Row], list[sqlite3.Row], list[sqlite3.Row]]:
        bounds = (to_iso(since), to_iso(until))
        segments = c.execute("SELECT id FROM segments WHERE started_at >= ? AND started_at < ?", bounds).fetchall()
        memories = c.execute(
            "SELECT id FROM memories WHERE COALESCE(covers_from, created_at) >= ?"
            " AND COALESCE(covers_from, created_at) < ? AND kind NOT IN ('profile', 'activity')", bounds,
        ).fetchall()
        audio = c.execute(
            "SELECT id, path FROM audio WHERE started_at >= ? AND started_at < ?"
            " AND NOT EXISTS (SELECT 1 FROM voice_capture_audio v WHERE v.audio_id = audio.id)", bounds,
        ).fetchall()
        return segments, memories, audio

    def count_range(self, since: datetime, until: datetime) -> dict[str, int]:
        """预览范围删除，不包含长期画像、Agent 活动及声纹采集。"""
        with self._lock:
            segments, memories, audio = self._range_rows(self._conn, since, until)
        return {"segments": len(segments), "memories": len(memories), "audio": len(audio)}

    def delete_range(self, since: datetime, until: datetime, *, trash_actor: str = "local") -> dict[str, int]:
        """转写和记忆移入回收站，范围内的普通录音永久删除。"""
        when = to_iso(utcnow())
        with self._tx() as c:
            segments, memories, audio = self._range_rows(c, since, until)
            for rows, table in ((segments, "segments"), (memories, "memories")):
                for offset in range(0, len(rows), 500):
                    ids = [r["id"] for r in rows[offset:offset + 500]]
                    self._snapshot_to_trash(c, ids if table == "segments" else [], ids if table == "memories" else [],
                                            trash_actor, when)
                    _delete_ids(c, table, ids)
            for offset in range(0, len(audio), 500):
                self._delete_audio_rows(c, [r["id"] for r in audio[offset:offset + 500]])
        for row in audio:
            self._unlink(row["path"])
        return {"segments": len(segments), "memories": len(memories), "audio": len(audio)}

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
        sync_reading: bool = False,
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
            sets: dict[str, Any] = {"edited_at": when, "edited_by": editor}
            if text is not None:
                sets["text"] = text
            if title is not None:
                sets["title"] = title or None
            effective_details = details if details is not None else before.get("details")
            if (
                text is not None
                and text != before["text"]
                and isinstance(effective_details, dict)
                and isinstance(effective_details.get("polished_transcript"), list)
                and not (details is not None and details.get("polished_transcript") != (before.get("details") or {}).get("polished_transcript"))
            ):
                from .context.propagation import extract_changed_pair, replace_term_safe

                pairs = list(learned or ())
                if not pairs:
                    inferred = extract_changed_pair(before["text"], text)
                    if inferred:
                        pairs = [inferred]
                if pairs:
                    det_copy = json.loads(json.dumps(effective_details, ensure_ascii=False))
                    changed_pol = False
                    new_blocks = []
                    for block in det_copy.get("polished_transcript") or []:
                        if isinstance(block, dict) and isinstance(block.get("text"), str):
                            updated_bt = block["text"]
                            for old_t, new_t in pairs:
                                updated_bt = replace_term_safe(updated_bt, old_t, new_t)
                            if updated_bt != block["text"]:
                                changed_pol = True
                                block = {**block, "text": updated_bt}
                        new_blocks.append(block)
                    if changed_pol:
                        det_copy["polished_transcript"] = new_blocks
                        details = det_copy
            if details is not None:
                sets["details"] = json.dumps(details, ensure_ascii=False) if details else None
            c.execute(f"UPDATE memories SET {', '.join(k + ' = ?' for k in sets)} WHERE id = ?", [*sets.values(), mid])
            if text is not None or title is not None:
                c.execute("DELETE FROM ctx_agent_memory_summaries WHERE memory_id = ?", (mid,))
            c.execute("DELETE FROM memory_vectors WHERE memory_id = ?", (mid,))  # 内容变了,向量重新计算
            for tag_type, values in (tags or {}).items():
                if tag_type not in TAG_TYPES:
                    continue
                c.execute("DELETE FROM memory_tags WHERE memory_id = ? AND type = ?", (mid, tag_type))
                c.executemany(
                    "INSERT OR IGNORE INTO memory_tags(memory_id, type, value) VALUES (?, ?, ?)",
                    [(mid, t, v) for t, v in normalize_tags({tag_type: values})],
                )

            if sync_reading and text is not None and text != before["text"]:
                from .context.review import sync_summary_edit

                sync_summary_edit(self, c, mid, before["text"], text, editor, when)
            if sync_reading and (
                (text is not None and text != before["text"])
                or (title is not None and title != (before.get("title") or ""))
                or (details is not None and details != before.get("details"))
            ):
                if c.execute("SELECT 1 FROM summary_segments WHERE memory_id = ? LIMIT 1", (mid,)).fetchone():
                    queue_voice_memory(
                        c, mid, [], at or utcnow(),
                        summary_text=text if text is not None else before["text"],
                    )
            from .context.propagation import mark_insights_dirty_tx

            mark_insights_dirty_tx(c, when)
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
        from .context.propagation import get_glossary, get_rejected_glossary

        rejected = get_rejected_glossary(self)
        out: list[Correction] = []
        seen: set[str] = set()
        for old, new in [*((row[0], row[1]) for row in rows), *get_glossary(self)]:
            key = normalized(old)
            if (key, normalized(new)) in rejected:
                continue
            if key not in seen:
                seen.add(key)
                out.append((old, new))
            if len(out) >= limit:
                break
        return out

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
            " LEFT JOIN memory_vectors v ON v.memory_id = m.id AND v.model = ?"
            f" WHERE m.kind IN ({','.join('?' * len(SEMANTIC_KINDS))}) AND v.memory_id IS NULL"
            " ORDER BY m.id LIMIT ?",
            (model, *SEMANTIC_KINDS, limit),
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
        projects: dict | None = None, new_project: str = "", display_name: str | None = None,
    ) -> str:
        """创建令牌,返回明文。明文只在这里出现一次,数据库只存哈希。owner 令牌自动带上全部范围。"""
        scope_set = validate_scopes(scopes, allow_owner=allow_owner)
        token = new_access_token()
        try:
            with self._tx() as c:
                if display_name is not None:
                    display_name = display_name.strip()
                    check_display_name(c, display_name)
                inserted = c.execute(
                    "INSERT INTO tokens(name, hash, scopes, created_at, client, via, created_by, secret, display_name)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (name, _hash_token(token), ",".join(sorted(scope_set)), to_iso(utcnow()), client, via,
                     created_by, token, display_name or ""),
                )
                if projects is not None:
                    agent_access.validate_projects(c, scope_set, projects)
                    if new_project:
                        from .context.repo import norm
                        from .service import InvalidInput
                        key = norm(new_project)
                        if (not key or len(new_project) > 120 or len(projects) >= 500 or c.execute(
                                "SELECT 1 FROM ctx_entities e WHERE kind='project' AND status='active' AND"
                                " (norm_name=? OR EXISTS (SELECT 1 FROM ctx_aliases WHERE entity_id=e.id"
                                " AND confirmed=1 AND norm_alias=?))", (key, key)).fetchone()):
                            raise InvalidInput("请使用有效且不重复的项目名称")
                        at = to_iso(utcnow())
                        pid = c.execute("INSERT INTO ctx_entities(kind,canonical_name,norm_name,confirmed,created_at,updated_at)"
                                        " VALUES('project',?,?,1,?,?)", (new_project, key, at, at)).lastrowid
                        projects = {**projects, str(pid): "write" if "work:write" in expand_scopes(scope_set) else "read"}
                    c.execute("INSERT INTO agent_access(token_id,projects,revision) VALUES(?,?,1)",
                              (inserted.lastrowid, json.dumps(projects, sort_keys=True)))
        except db_crypto.INTEGRITY_ERRORS as err:
            raise ValueError(f"令牌名称 {name} 已存在") from err
        return token

    def verify_token(self, token: str) -> Principal | None:
        return agent_access.read_principal(self, _hash_token(token))

    def verify_mcp_token(self, token: str, *, resource: str = "") -> Principal | None:
        if token.startswith("lko_"):
            return self.verify_oauth_access_token(token, resource=resource)
        return self.verify_token(token)

    def token_client_type(self, name: str) -> str:
        rows = self._query("SELECT client FROM tokens WHERE name = ?", (name,))
        return str(rows[0]["client"]) if rows and rows[0]["client"] else ""

    def revoke_token(self, name: str) -> bool:
        now = to_iso(utcnow())
        with self._tx() as c:
            row = c.execute("SELECT id FROM tokens WHERE name = ? AND revoked_at IS NULL", (name,)).fetchone()
            cur = c.execute(
                "UPDATE tokens SET revoked_at = ? WHERE name = ? AND revoked_at IS NULL", (now, name)
            )
            if row:
                self._revoke_oauth_for_token_tx(c, int(row["id"]), now)
            return cur.rowcount > 0

    @staticmethod
    def _revoke_oauth_for_token_tx(c: sqlite3.Connection, token_id: int, now: str) -> None:
        c.execute(
            "UPDATE oauth_tokens SET revoked_at = ? WHERE token_id = ? AND revoked_at IS NULL",
            (now, token_id),
        )
        c.execute("DELETE FROM oauth_auth_codes WHERE token_id = ? AND used_at IS NULL", (token_id,))

    # These fields identify an Agent or control ownership. Audit entries keep the name
    # used at the time of the action.
    _MCP_NAME_REFERENCES = (
        ("sources", "name"),
        ("source_meta", "source_name"),
        ("work_updates", "source_name"),
        ("work_projects", "last_client"),
        ("user_profile_facts", "source_name"),
        ("profile_observations", "source_name"),
        ("ctx_materials", "token_name"),
        ("ctx_facts", "owner_token"),
        ("trash", "source_name"),
        ("tokens", "created_by"),
        ("desktop_pairing_links", "created_by"),
    )

    @classmethod
    def _has_mcp_name_references(cls, c: sqlite3.Connection, name: str) -> bool:
        if c.execute("SELECT 1 FROM ctx_sources WHERE source_key=?", (name,)).fetchone():
            return True
        return any(
            c.execute(f"SELECT 1 FROM {table} WHERE {column} = ? LIMIT 1", (name,)).fetchone()
            for table, column in (*cls._MCP_NAME_REFERENCES, ("devices", "name"))
        )

    def _rename_mcp_connection_tx(self, c: sqlite3.Connection, name: str, new_name: str) -> None:
        from .context.repo import content_hash as material_content_hash
        from .context.repo import historical_report_signature

        if name_key(new_name) in _occupied_names(c, name) or (
            c.execute("SELECT 1 FROM tokens WHERE name = ?", (new_name,)).fetchone()
            or c.execute("SELECT 1 FROM agent_sync_configs WHERE token_name = ?", (new_name,)).fetchone()
            or self._has_mcp_name_references(c, new_name)
        ):
            raise ValueError(f"接入标志 {new_name} 已存在或被历史记录使用")
        if (
            name in {"owner", "voice"}
            or c.execute("SELECT 1 FROM devices WHERE name = ?", (name,)).fetchone()
            or c.execute("SELECT 1 FROM sources WHERE name = ? AND kind != 'agent'", (name,)).fetchone()
        ):
            raise ValueError(f"{name} 是系统或录音来源，无法在此修改标志")

        c.execute("UPDATE tokens SET name = ? WHERE name = ?", (new_name, name))
        c.execute("UPDATE ctx_sources SET source_key=? WHERE source_key=? AND kind IN ('agent','web')",
                  (new_name, name))
        for table, column in self._MCP_NAME_REFERENCES:
            c.execute(f"UPDATE {table} SET {column} = ? WHERE {column} = ?", (new_name, name))
        c.execute("UPDATE agent_sync_configs SET token_name = ? WHERE token_name = ?", (new_name, name))
        c.execute("UPDATE journal_hidden_items SET principal = ? WHERE principal = ?", (f"token:{new_name}", f"token:{name}"))
        for row in c.execute(
            "SELECT id, occurred_at, body, content_hash, reported_items, sensitivity, granted_scopes"
            " FROM ctx_materials WHERE token_name = ?", (new_name,)
        ).fetchall():
            args = (row["occurred_at"], row["body"])
            extras = (
                "", row["reported_items"], f"manual:{row['sensitivity']}",
                historical_report_signature(row["sensitivity"], row["granted_scopes"], row["reported_items"]),
            )
            for extra in extras:
                if material_content_hash(name, *args, extra) == row["content_hash"]:
                    digest = material_content_hash(new_name, *args, extra)
                    c.execute("UPDATE ctx_materials SET content_hash = ? WHERE id = ?", (digest, row["id"]))
                    break
        # Restoring a trashed record reads source names from its snapshot.
        for row in c.execute("SELECT id, payload_json FROM trash WHERE instr(payload_json, ?) > 0", (name,)).fetchall():
            payload = json.loads(row["payload_json"])
            sources = [payload, *payload.get("sources", [])]
            changed = False
            for source in sources:
                if source.get("source_name") == name:
                    source["source_name"] = new_name
                    changed = True
                if source.get("name") == name:
                    source["name"] = new_name
                    changed = True
            if changed:
                c.execute("UPDATE trash SET payload_json = ? WHERE id = ?", (json.dumps(payload, ensure_ascii=False), row["id"]))

    def update_mcp_connection(
        self, name: str, new_name: str, scopes: Iterable[str] | None, *,
        reset_initial_sync: bool, sync_changes: dict[str, Any], display_name: str | None = None,
        expected_grant: tuple[int, str, str, int, str | None] | None = None,
    ) -> dict[str, Any]:
        with self._tx() as c:
            row = c.execute(
                "SELECT t.id,t.created_at,t.scopes,coalesce(a.revision,0),s.updated_at FROM tokens t"
                " LEFT JOIN agent_access a ON a.token_id=t.id LEFT JOIN agent_sync_configs s ON s.token_name=t.name"
                " WHERE t.name=? AND t.revoked_at IS NULL", (name,),
            ).fetchone()
            if expected_grant is not None and (not row or tuple(row) != expected_grant):
                raise ValueError("接入或权限已变更，请重新查看授权")
            if not row or "owner" in row["scopes"].split(","):
                raise ValueError(f"没有找到可以修改的令牌 {name}")
            if scopes and "admin" in scopes and c.execute(
                "SELECT 1 FROM agent_access a JOIN tokens t ON a.token_id=t.id WHERE t.name=? AND a.projects IS NOT NULL",
                (name,),
            ).fetchone():
                raise ValueError("请先解除项目限制再授予全局管理权限")
            if new_name != name:
                self._rename_mcp_connection_tx(c, name, new_name)
            if display_name is not None:
                check_display_name(c, display_name, new_name)
                c.execute("UPDATE tokens SET display_name=? WHERE name=?", (display_name, new_name))
            if scopes is not None:
                c.execute("UPDATE tokens SET scopes = ? WHERE name = ?", (",".join(sorted(scopes)), new_name))
            if reset_initial_sync:
                c.execute(
                    "UPDATE agent_sync_configs SET initial_sync_completed_at = NULL WHERE token_name = ?", (new_name,)
                )
            if sync_changes:
                return self.upsert_sync_config(new_name, **sync_changes, _connection=c)
            return self.get_sync_config(new_name)

    def remember_local_mcp_binding(self, name: str, *, matching_hashes: set[str] | None = None) -> None:
        with self._tx() as c:
            token = c.execute("SELECT id, hash FROM tokens WHERE name = ? AND revoked_at IS NULL", (name,)).fetchone()
            if token is not None and (matching_hashes is None or token["hash"] in matching_hashes):
                c.execute(
                    "INSERT OR REPLACE INTO local_mcp_bindings(token_id, config_token_hash) VALUES (?, ?)",
                    (token["id"], token["hash"]),
                )

    def local_mcp_binding_hashes(self, name: str) -> set[str]:
        rows = self._query(
            "SELECT t.hash, b.config_token_hash FROM tokens t LEFT JOIN local_mcp_bindings b ON b.token_id = t.id"
            " WHERE t.name = ? AND t.revoked_at IS NULL", (name,)
        )
        return {digest for row in rows for digest in row if digest}

    def delete_mcp_connection(self, name: str) -> bool:
        """Remove credentials and policy. Keep the name reserved while it owns data."""
        with self._tx() as c:
            return self._delete_mcp_connection_tx(c, name)

    def _delete_mcp_connection_tx(self, c: sqlite3.Connection, name: str) -> bool:
        row = c.execute("SELECT id, revoked_at FROM tokens WHERE name = ?", (name,)).fetchone()
        if not row:
            return False
        c.execute("DELETE FROM agent_sync_configs WHERE token_name = ?", (name,))
        c.execute("DELETE FROM local_mcp_bindings WHERE token_id = ?", (row["id"],))
        if self._has_mcp_name_references(c, name):
            c.execute(
                "UPDATE tokens SET revoked_at = COALESCE(revoked_at, ?), secret = NULL, hash = ? WHERE id = ?",
                (to_iso(utcnow()), secrets.token_hex(32), row["id"]),
            )
        else:
            c.execute("DELETE FROM journal_hidden_items WHERE principal = ?", (f"token:{name}",))
            c.execute("DELETE FROM tokens WHERE id = ?", (row["id"],))
        return not row["revoked_at"]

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

    def admin_log(self, limit: int = 50, offset: int = 0) -> list[dict[str, str]]:
        rows = self._query(
            "SELECT at, actor, action, detail FROM admin_log ORDER BY id DESC LIMIT ? OFFSET ?",
            (max(1, limit), max(0, offset)),
        )
        return [{"at": r[0], "actor": r[1], "action": r[2], "detail": r[3]} for r in rows]

    def list_tokens(self) -> list[TokenInfo]:
        rows = self._query(
            "SELECT name, scopes, created_at, revoked_at, client, via, created_by, display_name FROM tokens ORDER BY name"
        )
        return [TokenInfo(r[0], r[1].split(","), r[2], r[3], r[4], r[5], r[6], r[7]) for r in rows]

    def set_token_secret(self, name: str, secret: str) -> None:
        """保存/更新令牌明文(可逆,本地存储;受整库加密保护)。"""
        with self._tx() as c:
            c.execute("UPDATE tokens SET secret = ? WHERE name = ?", (secret, name))

    def get_token_secret(self, name: str) -> str | None:
        """读取令牌明文;旧版仅哈希的令牌返回 None。"""
        rows = self._query("SELECT secret FROM tokens WHERE name = ?", (name,))
        return rows[0]["secret"] if rows and rows[0]["secret"] else None

    def cleanup_orphan_tokens(self) -> list[str]:
        """清理重复的本机(local)接入令牌:同一 (client, via=local) 只保留最新一份,其余吊销。

        设备令牌(名称在 devices 表中)和 owner 令牌永不清理。返回被吊销的令牌名称(WP6)。
        """
        device_names = {d.name for d in self.list_devices()}
        groups: dict[tuple[str, str], list[TokenInfo]] = {}
        for tok in self.list_tokens():
            if tok.revoked_at or tok.name == "owner" or "owner" in tok.scopes:
                continue
            if tok.via != "local" or not tok.client or tok.name in device_names:
                continue
            groups.setdefault((tok.client, tok.via), []).append(tok)
        revoked: list[str] = []
        for tokens in groups.values():
            if len(tokens) < 2:
                continue
            # 保留最新创建的;created_at 相同则按名称排序保留最后一个,保证结果稳定。
            ordered = sorted(tokens, key=lambda t: (t.created_at or "", t.name))
            for stale in ordered[:-1]:
                if self.revoke_token(stale.name):
                    revoked.append(stale.name)
        return revoked

    def reset_initial_sync(self, name: str) -> None:
        """清除某个接入的「首次全量同步已完成」标记,让权限扩展后重新生成补拉 pending_action(WP7)。"""
        with self._tx() as c:
            c.execute(
                "UPDATE agent_sync_configs SET initial_sync_completed_at = NULL WHERE token_name = ?", (name,)
            )

    def update_token_scopes(self, name: str, scopes: Iterable[str]) -> None:
        scope_set = validate_scopes(scopes, allow_owner=False)
        with self._tx() as c:
            if "admin" in scope_set and c.execute(
                "SELECT 1 FROM tokens t JOIN agent_access a ON a.token_id=t.id WHERE t.name=? AND a.projects IS NOT NULL",
                (name,),
            ).fetchone():
                raise ValueError("请先移除项目范围限制")
            done = c.execute(
                "UPDATE tokens SET scopes = ? WHERE name = ? AND revoked_at IS NULL AND scopes NOT LIKE '%owner%'",
                (",".join(sorted(scope_set)), name),
            ).rowcount
        if not done:
            raise ValueError(f"没有找到可以修改的令牌 {name}")

    def set_token_via(self, name: str, via: str) -> None:
        with self._tx() as c:
            c.execute("UPDATE tokens SET via = ? WHERE name = ?", (via, name))

    def rotate_token(self, name: str, *, replacement: str | None = None) -> str:
        """同名同权限换一个新令牌,旧令牌立即失效。返回新令牌明文。"""
        token = replacement or new_access_token()
        now = to_iso(utcnow())
        with self._tx() as c:
            row = c.execute("SELECT id FROM tokens WHERE name = ? AND revoked_at IS NULL", (name,)).fetchone()
            done = c.execute(
                "UPDATE tokens SET hash = ?, secret = ?, created_at = ? WHERE name = ? AND revoked_at IS NULL",
                (_hash_token(token), token, now, name),
            ).rowcount
            if done and row:
                self._revoke_oauth_for_token_tx(c, int(row["id"]), now)
        if not done:
            raise ValueError(f"没有找到有效的令牌 {name}")
        return token

    # ---- MCP OAuth 2.1 ----

    def create_oauth_client(
        self,
        client_name: str,
        redirect_uris: list[str],
        *,
        grant_types: list[str] | None = None,
        response_types: list[str] | None = None,
        token_endpoint_auth_method: str = "client_secret_basic",
        scope: str = "mcp",
        source: str = "dynamic",
        created_by: str = "",
    ) -> dict[str, Any]:
        if source not in ("dynamic", "manual"):
            raise ValueError("source 只能是 dynamic 或 manual")
        grants = list(grant_types) if grant_types is not None else ["authorization_code", "refresh_token"]
        responses = list(response_types) if response_types is not None else ["code"]
        now = utcnow()
        now_iso = to_iso(now)
        client_id = "lkc_" + secrets.token_urlsafe(18)
        client_secret: str | None = None
        secret_hash = ""
        if token_endpoint_auth_method != "none":
            client_secret = "lks_" + secrets.token_urlsafe(32)
            secret_hash = _hash_token(client_secret)
        with self._tx() as c:
            if source == "dynamic":
                self._prune_unused_dynamic_clients_tx(c, now)
            c.execute(
                "INSERT INTO oauth_clients("
                " client_id, client_secret_hash, client_name, redirect_uris, grant_types,"
                " response_types, token_endpoint_auth_method, scope, source, created_by, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    client_id,
                    secret_hash,
                    client_name,
                    json.dumps(redirect_uris, ensure_ascii=False),
                    json.dumps(grants),
                    json.dumps(responses),
                    token_endpoint_auth_method,
                    scope,
                    source,
                    created_by,
                    now_iso,
                ),
            )
        record: dict[str, Any] = {
            "client_id": client_id,
            "client_id_issued_at": int(now.timestamp()),
            "client_name": client_name,
            "redirect_uris": list(redirect_uris),
            "grant_types": grants,
            "response_types": responses,
            "token_endpoint_auth_method": token_endpoint_auth_method,
            "scope": scope,
            "source": source,
            "created_by": created_by,
            "created_at": now_iso,
        }
        if client_secret is not None:
            record["client_secret"] = client_secret
            record["client_secret_expires_at"] = 0
        return record

    @staticmethod
    def _prune_unused_dynamic_clients_tx(c: sqlite3.Connection, now: datetime, *, max_unused: int = 200) -> None:
        cutoff = to_iso(now - timedelta(days=7))
        c.execute(
            "DELETE FROM oauth_clients WHERE source = 'dynamic' AND created_at < ?"
            " AND NOT EXISTS (SELECT 1 FROM oauth_tokens WHERE client_id = oauth_clients.client_id AND revoked_at IS NULL)"
            " AND NOT EXISTS (SELECT 1 FROM oauth_auth_codes WHERE client_id = oauth_clients.client_id AND used_at IS NULL)",
            (cutoff,),
        )
        unused = c.execute(
            "SELECT client_id FROM oauth_clients WHERE source = 'dynamic'"
            " AND NOT EXISTS (SELECT 1 FROM oauth_tokens WHERE client_id = oauth_clients.client_id AND revoked_at IS NULL)"
            " AND NOT EXISTS (SELECT 1 FROM oauth_auth_codes WHERE client_id = oauth_clients.client_id AND used_at IS NULL)"
            " ORDER BY created_at DESC"
        ).fetchall()
        if len(unused) >= max_unused:
            # Keep at most max_unused - 1 before inserting the new client.
            stale_ids = [(r["client_id"],) for r in unused[max_unused - 1 :]]
            c.executemany("DELETE FROM oauth_clients WHERE client_id = ?", stale_ids)

    def get_oauth_client(self, client_id: str) -> dict[str, Any] | None:
        if not client_id:
            return None
        rows = self._query(
            "SELECT client_id, client_secret_hash, client_name, redirect_uris, grant_types,"
            " response_types, token_endpoint_auth_method, scope, source, created_by, created_at"
            " FROM oauth_clients WHERE client_id = ? AND revoked_at IS NULL",
            (client_id,),
        )
        if not rows:
            return None
        r = rows[0]
        return {
            "client_id": r["client_id"],
            "client_secret_hash": r["client_secret_hash"],
            "client_name": r["client_name"],
            "redirect_uris": json.loads(r["redirect_uris"]),
            "grant_types": json.loads(r["grant_types"]),
            "response_types": json.loads(r["response_types"]),
            "token_endpoint_auth_method": r["token_endpoint_auth_method"],
            "scope": r["scope"],
            "source": r["source"],
            "created_by": r["created_by"],
            "created_at": r["created_at"],
        }

    def list_oauth_clients(self, *, created_by: str | None = None) -> list[dict[str, Any]]:
        now_iso = to_iso(utcnow())
        if created_by is None:
            rows = self._query(
                "SELECT c.client_id, c.client_name, c.redirect_uris, c.grant_types, c.response_types,"
                " c.token_endpoint_auth_method, c.scope, c.source, c.created_by, c.created_at,"
                " COUNT(DISTINCT CASE WHEN ot.revoked_at IS NULL AND ot.refresh_expires_at > ? THEN ot.id END) AS active_tokens"
                " FROM oauth_clients c"
                " LEFT JOIN oauth_tokens ot ON ot.client_id = c.client_id"
                " WHERE c.revoked_at IS NULL"
                " GROUP BY c.client_id"
                " HAVING c.source = 'manual' OR active_tokens > 0"
                " ORDER BY c.source DESC, c.created_at DESC",
                (now_iso,),
            )
        else:
            rows = self._query(
                "SELECT c.client_id, c.client_name, c.redirect_uris, c.grant_types, c.response_types,"
                " c.token_endpoint_auth_method, c.scope, c.source, c.created_by, c.created_at,"
                " COUNT(DISTINCT CASE WHEN ot.revoked_at IS NULL AND ot.refresh_expires_at > ? THEN ot.id END) AS active_tokens"
                " FROM oauth_clients c"
                " LEFT JOIN oauth_tokens ot ON ot.client_id = c.client_id"
                " WHERE c.revoked_at IS NULL AND c.created_by = ?"
                " GROUP BY c.client_id"
                " ORDER BY c.source DESC, c.created_at DESC",
                (now_iso, created_by),
            )
        items: list[dict[str, Any]] = []
        for r in rows:
            name_rows = self._query(
                "SELECT DISTINCT t.name, COALESCE(NULLIF(t.display_name, ''), t.name) AS label"
                " FROM oauth_tokens ot JOIN tokens t ON t.id = ot.token_id"
                " WHERE ot.client_id = ? AND ot.revoked_at IS NULL AND ot.refresh_expires_at > ?"
                " AND t.revoked_at IS NULL ORDER BY t.name",
                (r["client_id"], now_iso),
            )
            items.append({
                "client_id": r["client_id"],
                "client_name": r["client_name"],
                "redirect_uris": json.loads(r["redirect_uris"]),
                "grant_types": json.loads(r["grant_types"]),
                "response_types": json.loads(r["response_types"]),
                "token_endpoint_auth_method": r["token_endpoint_auth_method"],
                "scope": r["scope"],
                "source": r["source"],
                "created_by": r["created_by"],
                "created_at": r["created_at"],
                "active_tokens": int(r["active_tokens"]),
                "token_names": [nr["name"] for nr in name_rows],
            })
        return items

    def delete_oauth_client(self, client_id: str) -> bool:
        with self._tx() as c:
            cur = c.execute("DELETE FROM oauth_clients WHERE client_id = ?", (client_id,))
            return cur.rowcount > 0

    def create_oauth_code(
        self,
        client_id: str,
        token_id: int,
        redirect_uri: str,
        *,
        code_challenge: str = "",
        code_challenge_method: str = "",
        scope: str = "mcp",
        resource: str = "",
        ttl_s: int = 300,
    ) -> str:
        code = "lkcode_" + secrets.token_urlsafe(32)
        now = utcnow()
        with self._tx() as c:
            c.execute(
                "INSERT INTO oauth_auth_codes("
                " code_hash, client_id, token_id, redirect_uri, code_challenge,"
                " code_challenge_method, scope, resource, expires_at, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    _hash_token(code),
                    client_id,
                    token_id,
                    redirect_uri,
                    code_challenge,
                    code_challenge_method,
                    scope,
                    normalize_oauth_resource(resource),
                    to_iso(now + timedelta(seconds=ttl_s)),
                    to_iso(now),
                ),
            )
        return code

    def consume_oauth_code(
        self,
        code: str,
        *,
        client_id: str,
        redirect_uri: str,
        code_verifier: str = "",
        resource: str = "",
    ) -> dict[str, Any]:
        if not code:
            raise OAuthError("invalid_grant", "Authorization code is required")
        code_hash = _hash_token(code)
        now = utcnow()
        now_iso = to_iso(now)
        err: OAuthError | None = None
        result: dict[str, Any] | None = None
        with self._tx() as c:
            row = c.execute(
                "SELECT code_hash, client_id, token_id, redirect_uri, code_challenge,"
                " code_challenge_method, scope, resource, expires_at, used_at"
                " FROM oauth_auth_codes WHERE code_hash = ?",
                (code_hash,),
            ).fetchone()
            if not row:
                err = OAuthError("invalid_grant", "Invalid authorization code")
            elif row["used_at"] is not None:
                c.execute(
                    "UPDATE oauth_tokens SET revoked_at = ? WHERE code_hash = ? AND revoked_at IS NULL",
                    (now_iso, code_hash),
                )
                err = OAuthError("invalid_grant", "Authorization code has already been used")
            elif row["client_id"] != client_id:
                err = OAuthError("invalid_grant", "Authorization code was not issued to this client")
            elif from_iso(row["expires_at"]) <= now:
                err = OAuthError("invalid_grant", "Authorization code has expired")
            elif row["redirect_uri"] != redirect_uri:
                err = OAuthError("invalid_grant", "redirect_uri does not match authorization request")
            else:
                stored_challenge = row["code_challenge"] or ""
                stored_method = row["code_challenge_method"] or ""
                stored_resource = row["resource"] or ""
                if stored_challenge and (
                    stored_method != "S256" or not code_verifier or not _verify_pkce_s256(code_verifier, stored_challenge)
                ):
                    err = OAuthError("invalid_grant", "Invalid PKCE code_verifier")
                elif stored_resource and resource and not oauth_resource_matches(stored_resource, resource):
                    err = OAuthError("invalid_target", "Requested resource does not match authorized resource")
                else:
                    cur = c.execute(
                        "UPDATE oauth_auth_codes SET used_at = ? WHERE code_hash = ? AND used_at IS NULL",
                        (now_iso, code_hash),
                    )
                    if cur.rowcount == 0:
                        c.execute(
                            "UPDATE oauth_tokens SET revoked_at = ? WHERE code_hash = ? AND revoked_at IS NULL",
                            (now_iso, code_hash),
                        )
                        err = OAuthError("invalid_grant", "Authorization code has already been used")
                    else:
                        result = {
                            "code_hash": code_hash,
                            "client_id": row["client_id"],
                            "token_id": int(row["token_id"]),
                            "scope": row["scope"] or "mcp",
                            "resource": stored_resource or normalize_oauth_resource(resource),
                        }
        if err is not None:
            raise err
        assert result is not None
        principal = agent_access.read_principal_by_id(self, result["token_id"])
        if principal is None:
            raise OAuthError("invalid_grant", "Linked Locket connection is inactive or revoked")
        return result

    def issue_oauth_tokens(
        self,
        token_id: int,
        client_id: str,
        *,
        scope: str = "mcp",
        resource: str = "",
        code_hash: str = "",
        access_ttl_s: int = 3600,
        refresh_ttl_s: int = 90 * 86400,
    ) -> dict[str, Any]:
        now = utcnow()
        access_token = "lko_" + secrets.token_urlsafe(32)
        refresh_token = "lkr_" + secrets.token_urlsafe(32)
        with self._tx() as c:
            c.execute(
                "INSERT INTO oauth_tokens("
                " token_id, client_id, code_hash, access_hash, refresh_hash, scope, resource,"
                " access_expires_at, refresh_expires_at, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    token_id,
                    client_id,
                    code_hash,
                    _hash_token(access_token),
                    _hash_token(refresh_token),
                    scope,
                    normalize_oauth_resource(resource),
                    to_iso(now + timedelta(seconds=access_ttl_s)),
                    to_iso(now + timedelta(seconds=refresh_ttl_s)),
                    to_iso(now),
                ),
            )
        return {
            "access_token": access_token,
            "token_type": "Bearer",
            "expires_in": access_ttl_s,
            "refresh_token": refresh_token,
            "scope": scope,
        }

    def refresh_oauth_tokens(
        self,
        refresh_token: str,
        *,
        client_id: str,
        resource: str = "",
        access_ttl_s: int = 3600,
        refresh_ttl_s: int = 90 * 86400,
        grace_s: int = 60,
    ) -> dict[str, Any]:
        if not refresh_token or not refresh_token.startswith("lkr_"):
            raise OAuthError("invalid_grant", "Invalid refresh token")
        refresh_hash = _hash_token(refresh_token)
        now = utcnow()
        now_iso = to_iso(now)
        err: OAuthError | None = None
        result: dict[str, Any] | None = None
        with self._tx() as c:
            row = c.execute(
                "SELECT id, token_id, client_id, code_hash, scope, resource, refresh_expires_at, replaced_at, revoked_at"
                " FROM oauth_tokens WHERE refresh_hash = ?",
                (refresh_hash,),
            ).fetchone()
            if not row or row["revoked_at"] is not None:
                err = OAuthError("invalid_grant", "Invalid or revoked refresh token")
            elif row["client_id"] != client_id:
                err = OAuthError("invalid_grant", "Refresh token was not issued to this client")
            elif from_iso(row["refresh_expires_at"]) <= now:
                err = OAuthError("invalid_grant", "Refresh token has expired")
            elif row["replaced_at"] is not None and (now - from_iso(row["replaced_at"])).total_seconds() > grace_s:
                c.execute(
                    "UPDATE oauth_tokens SET revoked_at = ? WHERE client_id = ? AND token_id = ? AND revoked_at IS NULL",
                    (now_iso, client_id, int(row["token_id"])),
                )
                err = OAuthError("invalid_grant", "Refresh token has already been rotated")
            else:
                stored_resource = row["resource"] or ""
                if stored_resource and resource and not oauth_resource_matches(stored_resource, resource):
                    err = OAuthError("invalid_target", "Requested resource does not match authorized resource")
                else:
                    principal = agent_access.read_principal_by_id(self, int(row["token_id"]))
                    if principal is None:
                        c.execute(
                            "UPDATE oauth_tokens SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                            (now_iso, int(row["id"])),
                        )
                        err = OAuthError("invalid_grant", "Linked Locket connection is inactive or revoked")
                    else:
                        if row["replaced_at"] is None:
                            c.execute("UPDATE oauth_tokens SET replaced_at = ? WHERE id = ?", (now_iso, int(row["id"])))
                        access_token = "lko_" + secrets.token_urlsafe(32)
                        new_refresh_token = "lkr_" + secrets.token_urlsafe(32)
                        scope = row["scope"] or "mcp"
                        out_resource = stored_resource or normalize_oauth_resource(resource)
                        c.execute(
                            "INSERT INTO oauth_tokens("
                            " token_id, client_id, code_hash, access_hash, refresh_hash, scope, resource,"
                            " access_expires_at, refresh_expires_at, created_at"
                            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (
                                int(row["token_id"]),
                                client_id,
                                row["code_hash"] or "",
                                _hash_token(access_token),
                                _hash_token(new_refresh_token),
                                scope,
                                out_resource,
                                to_iso(now + timedelta(seconds=access_ttl_s)),
                                to_iso(now + timedelta(seconds=refresh_ttl_s)),
                                now_iso,
                            ),
                        )
                        result = {
                            "access_token": access_token,
                            "token_type": "Bearer",
                            "expires_in": access_ttl_s,
                            "refresh_token": new_refresh_token,
                            "scope": scope,
                        }
        if err is not None:
            raise err
        assert result is not None
        return result

    def revoke_oauth_token(self, token: str, *, client_id: str) -> bool:
        if not token:
            return False
        digest = _hash_token(token)
        now_iso = to_iso(utcnow())
        with self._tx() as c:
            row = c.execute(
                "SELECT id, token_id, client_id, access_hash, refresh_hash FROM oauth_tokens"
                " WHERE (access_hash = ? OR refresh_hash = ?) AND client_id = ? AND revoked_at IS NULL",
                (digest, digest, client_id),
            ).fetchone()
            if not row:
                return False
            if row["refresh_hash"] == digest:
                c.execute(
                    "UPDATE oauth_tokens SET revoked_at = ? WHERE client_id = ? AND token_id = ? AND revoked_at IS NULL",
                    (now_iso, client_id, int(row["token_id"])),
                )
            else:
                c.execute("UPDATE oauth_tokens SET revoked_at = ? WHERE id = ?", (now_iso, int(row["id"])))
            return True

    def verify_oauth_access_token(self, token: str, *, resource: str = "") -> Principal | None:
        if not token.startswith("lko_"):
            return None
        now = utcnow()
        rows = self._query(
            "SELECT ot.token_id, ot.resource, ot.access_expires_at"
            " FROM oauth_tokens ot"
            " JOIN oauth_clients oc ON oc.client_id = ot.client_id"
            " WHERE ot.access_hash = ? AND ot.revoked_at IS NULL AND oc.revoked_at IS NULL",
            (_hash_token(token),),
        )
        if not rows:
            return None
        r = rows[0]
        if from_iso(r["access_expires_at"]) <= now:
            return None
        stored_resource = r["resource"] or ""
        if stored_resource and resource and not oauth_resource_matches(stored_resource, resource):
            return None
        return agent_access.read_principal_by_id(self, int(r["token_id"]))

    def prune_oauth(self) -> None:
        now = utcnow()
        code_cutoff = to_iso(now - timedelta(hours=1))
        token_cutoff = to_iso(now - timedelta(days=7))
        with self._tx() as c:
            c.execute("DELETE FROM oauth_auth_codes WHERE expires_at < ?", (code_cutoff,))
            c.execute(
                "DELETE FROM oauth_tokens WHERE refresh_expires_at < ? OR (revoked_at IS NOT NULL AND revoked_at < ?)",
                (token_cutoff, token_cutoff),
            )
            self._prune_unused_dynamic_clients_tx(c, now)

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

    def create_device_setup_link(self, ttl_minutes: int = 10) -> str:
        secret = secrets.token_urlsafe(24)
        now = utcnow()
        with self._tx() as c:
            c.execute("DELETE FROM device_setup_links WHERE device_id IS NULL AND expires_at <= ?", (to_iso(now),))
            c.execute(
                "INSERT INTO device_setup_links(hash, expires_at, voice) VALUES (?, ?, ?)",
                (_hash_token(secret), to_iso(now + timedelta(minutes=ttl_minutes)), 0),
            )
        return secret

    def device_setup_status(self, setup_id: str) -> dict[str, str]:
        rows = self._query(
            "SELECT l.expires_at, d.name, d.approved_at FROM device_setup_links l"
            " LEFT JOIN devices d ON d.device_id = l.device_id WHERE l.hash = ?", (setup_id,),
        )
        if not rows:
            return {"state": "unavailable"}
        row = rows[0]
        if row["name"]:
            return {"state": "paired", "name": row["name"], "approved_at": row["approved_at"]}
        if row["expires_at"] <= to_iso(utcnow()):
            return {"state": "expired"}
        return {"state": "waiting", "expires_at": row["expires_at"]}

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
                (name, _hash_token(token), "transcript:write", now),
            )
            c.execute("DELETE FROM device_setup_links WHERE device_id = ?", (device_id,))
            c.execute("UPDATE device_setup_links SET device_id = ?, client_id = ? WHERE hash = ?", (device_id, client_id, key))
        return True, token

    def free_token_name(self, base: str, *, mcp: bool = False) -> str:
        """名称在表里唯一(含已吊销的令牌),被占用时依次加 -2、-3……。"""
        with self._lock:
            taken = {t.name for t in self.list_tokens()}
            occupied = _occupied_names(self._conn)
            n = 1
            name = base
            while (name in taken or name_key(name) in occupied
                   or self._has_mcp_name_references(self._conn, name)):
                n += 1
                suffix = f"-{n}"
                stem = base[:40 - len(suffix)] if mcp else base
                name = stem + suffix
            return name

    def create_desktop_pairing_link(
        self,
        *,
        platform: str,
        name: str,
        base: str,
        via: str,
        console: bool,
        created_by: str,
        ttl_minutes: int = 10,
    ) -> str:
        secret = secrets.token_urlsafe(24)
        now = utcnow()
        with self._tx() as c:
            if name:
                check_display_name(c, name)
            c.execute("DELETE FROM desktop_pairing_links WHERE expires_at <= ?", (to_iso(now),))
            c.execute(
                "INSERT INTO desktop_pairing_links(hash, expires_at, platform, name, base, via, console, created_by)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    _hash_token(secret),
                    to_iso(now + timedelta(minutes=ttl_minutes)),
                    platform,
                    name,
                    base,
                    via,
                    int(console),
                    created_by,
                ),
            )
        return secret

    def claim_desktop_pairing_link(self, secret: str, *, phone: bool = False) -> dict[str, Any] | None:
        """一次性认领桌面录音客户端配对链接；校验通过后立即删除记录。"""
        now = to_iso(utcnow())
        key = _hash_token(secret)
        with self._tx() as c:
            c.execute("DELETE FROM desktop_pairing_links WHERE expires_at <= ?", (now,))
            row = c.execute("SELECT * FROM desktop_pairing_links WHERE hash = ?", (key,)).fetchone()
            if row is None or (row["platform"] == "phone") != phone:
                return None
            c.execute("DELETE FROM desktop_pairing_links WHERE hash = ?", (key,))
        return {
            "platform": str(row["platform"]),
            "name": str(row["name"]),
            "base": str(row["base"]),
            "via": str(row["via"]),
            "console": bool(row["console"]),
            "created_by": str(row["created_by"]),
        }

    def issue_desktop_recorder_config(
        self,
        *,
        platform: str,
        name: str,
        base: str,
        via: str,
        console: bool,
        require_token: bool,
        created_by: str,
    ) -> dict[str, Any]:
        prefix = name if platform == "phone" and name.startswith("phone") else (
            f"{platform}-{name}" if name else platform)
        token_name = self.free_token_name(prefix)
        token = self.add_token(token_name, ["transcript:write"], client=platform, via=via, created_by=created_by,
                               display_name=name or None)
        try:
            need_console_token = bool(console and (require_token or via != "local"))
            admin_token = self.add_token(
                f"{token_name}-ui", ["owner"], allow_owner=True, client="desktop-console", via=via,
                created_by=created_by,
            ) if need_console_token else None
        except ValueError:
            self.revoke_token(token_name)
            raise
        config: dict[str, Any] = {
            "format": 1,
            "mode": "local" if via == "local" else "remote",
            "via": via,
            "name": token_name,
            "server": base,
            "recording_token": token,
        }
        if console:
            config["console"] = True
        if admin_token:
            config["console_token"] = admin_token
        return config

    def active_local_desktop_recorder(self) -> str | None:
        rows = self._query(
            "SELECT name FROM tokens"
            " WHERE revoked_at IS NULL AND client IN ('macos', 'windows') AND via = 'local'"
            " ORDER BY created_at DESC, id DESC LIMIT 1",
        )
        return str(rows[0][0]) if rows else None

    def is_local_desktop_token(self, name: str) -> bool:
        rows = self._query(
            "SELECT 1 FROM tokens"
            " WHERE name = ? AND revoked_at IS NULL AND client IN ('macos', 'windows') AND via = 'local'"
            " LIMIT 1",
            (name,),
        )
        return bool(rows)

    def get_recorder_verified_map(self) -> dict[str, str]:
        rows = self._query("SELECT value_json FROM runtime_status WHERE key = 'recorder_verified'")
        if not rows:
            return {}
        try:
            data = json.loads(rows[0][0])
        except Exception:
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(k): str(v) for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}

    def note_recorder_verified(self, name: str, at: str | None = None) -> None:
        stamp = at or to_iso(utcnow())
        with self._tx() as c:
            row = c.execute("SELECT value_json FROM runtime_status WHERE key = 'recorder_verified'").fetchone()
            current: dict[str, str] = {}
            if row:
                try:
                    loaded = json.loads(row[0])
                    if isinstance(loaded, dict):
                        current = {str(k): str(v) for k, v in loaded.items() if isinstance(k, str) and isinstance(v, str)}
                except Exception:
                    current = {}
            current[name] = stamp
            c.execute(
                "INSERT INTO runtime_status(key, value_json, updated_at) VALUES ('recorder_verified', ?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
                (json.dumps(current, ensure_ascii=False), stamp),
            )

    def clear_recorder_verified(self, name: str) -> None:
        with self._tx() as c:
            row = c.execute("SELECT value_json FROM runtime_status WHERE key = 'recorder_verified'").fetchone()
            if not row:
                return
            try:
                loaded = json.loads(row[0])
            except Exception:
                return
            if not isinstance(loaded, dict) or name not in loaded:
                return
            loaded.pop(name, None)
            c.execute(
                "UPDATE runtime_status SET value_json = ?, updated_at = ? WHERE key = 'recorder_verified'",
                (json.dumps(loaded, ensure_ascii=False), to_iso(utcnow())),
            )

    @staticmethod
    def _new_setup_device_name(c: sqlite3.Connection, device_id: str) -> str:
        base = "esp32-" + device_id.replace(":", "")
        name = base
        occupied = _occupied_names(c)
        while name_key(name) in occupied or c.execute("SELECT 1 FROM tokens WHERE name=?", (name,)).fetchone() or (
            c.execute("SELECT 1 FROM sources WHERE name=? AND kind!='device'", (name,)).fetchone()
        ):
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
            if not existing and (name_key(name) in _occupied_names(c) or c.execute(
                "SELECT 1 FROM tokens WHERE name = ? UNION SELECT 1 FROM sources WHERE name = ? AND kind!='device'", (name, name),
            ).fetchone()):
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
            self._queue_voice_history(c)
            return int(cur.lastrowid or 0)

    @staticmethod
    def _queue_voice_history(c: sqlite3.Connection) -> None:
        last = c.execute("SELECT MAX(id) FROM segments").fetchone()[0]
        if last:
            Store._set_job_tx(c, "voice_history", utcnow(), str(last))

    def enrolled_voice_people(self) -> int:
        return int(self._query("SELECT COUNT(DISTINCT person) FROM voice_samples")[0][0])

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
            "SELECT a.id, a.path, a.source_id,"
            " COALESCE(NULLIF(a.voice_source, ''), src.name) AS voice_source,"
            " a.started_at AS audio_at, s.started_at, s.ended_at, s.text"
            " FROM segments s JOIN audio a ON a.id = s.audio_id JOIN sources src ON src.id = s.source_id"
            f" WHERE s.id IN ({marks}) AND s.speaker_confirmed = 1 AND s.speaker_label = ?"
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

    def voice_recordings(self, maximum: float, audio_ids: tuple[int, ...] = ()) -> list[sqlite3.Row]:
        selection = (
            "SELECT a.id, a.voice_source AS source, a.started_at, a.duration_s, a.path,"
            " EXISTS (SELECT 1 FROM voice_capture_audio v WHERE v.audio_id = a.id) AS voice_only"
        )
        eligible = (
            " FROM audio a JOIN sources s ON s.id = a.source_id"
            " WHERE s.kind = 'device' AND a.voice_source != '' AND a.duration_s > 0 AND a.duration_s <= ?"
        )
        if audio_ids:
            placeholders = ",".join("?" for _ in audio_ids)
            return self._query(
                selection + eligible + f" AND a.id IN ({placeholders}) ORDER BY a.started_at, a.id",
                (maximum, *audio_ids),
            )
        return self._query(
            "SELECT id, source, started_at, duration_s, path, voice_only FROM (" + selection
            + ", ROW_NUMBER() OVER (PARTITION BY a.voice_source ORDER BY a.started_at DESC, a.id DESC) AS rank"
            + eligible + ") WHERE rank <= 50 ORDER BY source, rank",
            (maximum,),
        )

    def pending_voiceprint_for_audio(self, audio_id: int) -> sqlite3.Row | None:
        rows = self._query("SELECT * FROM pending_voiceprints WHERE audio_id = ?", (audio_id,))
        return rows[0] if rows else None

    def save_inferred_pending_voiceprint(
        self, audio_id: int, source: str, device_kind: str, duration_s: float,
    ) -> int | None:
        with self._tx() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO pending_voiceprints"
                "(audio_id, source, device_kind, vector, dim, model, duration_s, status, created_at)"
                " VALUES (?, ?, ?, NULL, 0, '', ?, 'pending', ?)",
                (int(audio_id), source, device_kind, float(duration_s), to_iso(utcnow())),
            )
            if cur.rowcount <= 0:
                return None
            return int(cur.lastrowid or 0) or None

    def list_pending_voiceprints(
        self, *, history: bool = False, limit: int = 30, offset: int = 0,
    ) -> list[dict[str, Any]]:
        status_sql = "p.status IN ('confirmed', 'dismissed')" if history else "p.status = 'pending'"
        rows = self._query(
            "SELECT p.id, p.audio_id, p.source, p.device_kind, p.vector, p.dim, p.duration_s, p.status,"
            " p.created_at, a.path"
            " FROM pending_voiceprints p JOIN audio a ON a.id = p.audio_id"
            f" WHERE {status_sql}"
            " ORDER BY p.created_at DESC, p.id DESC LIMIT ? OFFSET ?",
            (max(1, min(int(limit), 200)), max(0, int(offset))),
        )
        return [
            {
                "id": int(r["id"]),
                "audio_id": int(r["audio_id"]),
                "source": str(r["source"]),
                "device_kind": str(r["device_kind"]),
                "duration_s": float(r["duration_s"]),
                "status": str(r["status"]),
                "created_at": str(r["created_at"]),
                "has_vector": bool(r["vector"] and int(r["dim"]) > 0),
                "path": str(r["path"]),
            }
            for r in rows
        ]

    def get_pending_voiceprint(self, pending_id: int) -> sqlite3.Row | None:
        rows = self._query(
            "SELECT p.*, a.path FROM pending_voiceprints p JOIN audio a ON a.id = p.audio_id"
            " WHERE p.id = ? AND p.status = 'pending'",
            (pending_id,),
        )
        return rows[0] if rows else None

    def set_pending_voiceprint_status(self, pending_id: int, status: str) -> bool:
        if status not in {"confirmed", "dismissed"}:
            raise ValueError(f"无效的待确认声纹状态: {status}")
        with self._tx() as c:
            cur = c.execute(
                "UPDATE pending_voiceprints SET status = ? WHERE id = ? AND status = 'pending'",
                (status, pending_id),
            )
            return cur.rowcount > 0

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
            self._queue_voice_history(c)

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

    def journal_hidden_items(
        self, principal: str, item_id: str = "", *, hidden: bool | None = None, label: str = "",
        restore_ids: Iterable[str] = (),
    ) -> list[sqlite3.Row]:
        sql = "SELECT item_id, label FROM journal_hidden_items WHERE principal = ? ORDER BY item_id"
        if hidden is None:
            return self._query(sql, (principal,))
        with self._tx() as c:
            if hidden:
                c.execute(
                    "INSERT INTO journal_hidden_items(principal, item_id, label) VALUES (?, ?, ?)"
                    " ON CONFLICT(principal, item_id) DO UPDATE SET label = excluded.label WHERE excluded.label <> ''",
                    (principal, item_id, label),
                )
            else:
                c.executemany(
                    "DELETE FROM journal_hidden_items WHERE principal = ? AND item_id = ?",
                    ((principal, key) for key in {item_id, *restore_ids}),
                )
            return c.execute(sql, (principal,)).fetchall()

    def pending_context_material_count(self) -> int:
        return int(self._query("SELECT COUNT(*) FROM ctx_materials WHERE organize_state = 'pending'")[0][0])

    def recent_record_counts(self, since: datetime, until: datetime) -> tuple[int, int]:
        """Count transcript rows by recording time and Agent submissions by server receipt time."""
        bounds = (to_iso(since), to_iso(until))
        row = self._query(
            "SELECT (SELECT COUNT(*) FROM segments WHERE started_at >= ? AND started_at < ?) AS segments,"
            " (SELECT COUNT(*) FROM ctx_materials WHERE source_type = 'agent' AND received_at >= ? AND received_at < ?)"
            " + (SELECT COUNT(*) FROM work_updates WHERE source_name <> 'owner' AND ingested_at >= ? AND ingested_at < ?)"
            " + (SELECT COUNT(*) FROM memories m JOIN sources src ON src.id = m.source_id"
            " WHERE src.kind = 'agent' AND m.kind IN ('activity','observation')"
            " AND m.created_at >= ? AND m.created_at < ?"
            " AND NOT EXISTS (SELECT 1 FROM work_updates w WHERE w.memory_id = m.id)) AS agent_syncs",
            bounds * 4,
        )[0]
        return int(row["segments"]), int(row["agent_syncs"])

    def agent_journal_page(
        self, start: datetime | None, end: datetime | None, limit: int, offset: int, *,
        can_materials: bool, can_sensitive: bool, can_work: bool, can_memory: bool,
    ) -> list[sqlite3.Row]:
        bounds = (to_iso(start) if start else "", to_iso(end) if end else "￿")
        return self._query(
            """
            SELECT * FROM (
                SELECT 'agent:' || m.id AS id, COALESCE(c.topic, s.topic) AS title,
                    COALESCE(NULLIF(m.source_client, ''), m.token_name) AS source,
                    m.occurred_at, m.received_at, m.body, m.organize_state AS state, m.id AS material_id,
                    COALESCE(c.summary, s.summary, '') AS display_summary
                FROM ctx_materials m LEFT JOIN ctx_agent_report_summaries s ON s.material_id = m.id
                LEFT JOIN ctx_agent_conversations c ON c.material_id = m.id
                WHERE ? AND m.source_type = 'agent' AND (? OR m.sensitivity = 'normal')
                    AND m.occurred_at >= ? AND m.occurred_at < ?
                UNION ALL
                SELECT CASE WHEN w.memory_id IS NULL THEN 'work:' || w.id ELSE 'm:' || w.memory_id END,
                    s.topic, w.source_name, w.occurred_at, w.ingested_at, COALESCE(m.text, w.summary),
                    CASE WHEN s.retry_at <> '' THEN 'failed' WHEN COALESCE(s.summary, '') = '' THEN 'pending' ELSE 'done' END,
                    NULL, COALESCE(s.summary, '')
                FROM work_updates w LEFT JOIN memories m ON m.id = w.memory_id
                LEFT JOIN work_agent_session_summaries s ON s.update_id = w.id
                WHERE ? AND w.source_name <> 'owner' AND w.occurred_at >= ? AND w.occurred_at < ?
                UNION ALL
                SELECT 'm:' || m.id, s.topic, src.name, COALESCE(m.covers_from, m.created_at),
                    m.created_at, m.text,
                    CASE WHEN s.retry_at <> '' THEN 'failed' WHEN COALESCE(s.summary, '') = '' THEN 'pending' ELSE 'done' END,
                    NULL, COALESCE(s.summary, '')
                FROM memories m JOIN sources src ON src.id = m.source_id
                LEFT JOIN ctx_agent_memory_summaries s ON s.memory_id = m.id
                WHERE src.kind = 'agent' AND ((? AND m.kind = 'activity') OR (? AND m.kind = 'observation'))
                    AND COALESCE(m.covers_from, m.created_at) >= ? AND COALESCE(m.covers_from, m.created_at) < ?
                    AND NOT EXISTS (SELECT 1 FROM work_updates w WHERE w.memory_id = m.id)
            ) ORDER BY occurred_at DESC, received_at DESC, id DESC LIMIT ? OFFSET ?
            """,
            (can_materials, can_sensitive, *bounds, can_work, *bounds, can_work, can_memory, *bounds, limit, offset),
        )

    def agent_memory_display(self, memory_id: int) -> dict[str, str]:
        rows = self._query(
            "SELECT COALESCE(ws.topic, ms.topic, '') AS display_title,"
            " COALESCE(ws.summary, ms.summary, '') AS display_summary"
            " FROM memories m LEFT JOIN work_updates w ON w.memory_id = m.id"
            " LEFT JOIN work_agent_session_summaries ws ON ws.update_id = w.id"
            " LEFT JOIN ctx_agent_memory_summaries ms ON ms.memory_id = m.id WHERE m.id = ?",
            (memory_id,),
        )
        return dict(rows[0]) if rows else {}

    def get_job(self, name: str) -> Job | None:
        rows = self._query("SELECT name, last_run_at, cursor FROM jobs WHERE name = ?", (name,))
        return Job(rows[0][0], rows[0][1], rows[0][2]) if rows else None

    @staticmethod
    def _set_job_tx(c: sqlite3.Connection, name: str, last_run_at: datetime, cursor: str | None) -> None:
        c.execute(
            "INSERT INTO jobs(name, last_run_at, cursor) VALUES (?, ?, ?)"
            " ON CONFLICT(name) DO UPDATE SET last_run_at = excluded.last_run_at, cursor = excluded.cursor",
            (name, to_iso(last_run_at), cursor),
        )

    def set_job(self, name: str, last_run_at: datetime, cursor: str | None) -> None:
        with self._tx() as c:
            self._set_job_tx(c, name, last_run_at, cursor)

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

    # ---- v11: 跨客户端共享项目、工作进展、结构化画像与同步策略 ----

    def work_project_display_summaries(self, project_ids: list[int]) -> dict[int, str]:
        if not project_ids:
            return {}
        marks = ", ".join("?" for _ in project_ids)
        rows = self._query(
            f"""WITH ready AS (
                SELECT w.project_id, w.id, w.occurred_at,
                    CASE WHEN w.source_name = 'owner' THEN w.summary ELSE s.summary END AS summary
                FROM work_updates w LEFT JOIN work_agent_session_summaries s ON s.update_id = w.id
                WHERE w.project_id IN ({marks})
            ), ranked AS (
                SELECT *, row_number() OVER (PARTITION BY project_id ORDER BY occurred_at DESC, id DESC) AS position
                FROM ready WHERE summary <> ''
            )
            SELECT project_id, summary FROM ranked WHERE position = 1""",
            project_ids,
        )
        return {row["project_id"]: row["summary"] for row in rows}

    def work_update_display_summaries(self, update_ids: list[int]) -> dict[int, dict[str, str]]:
        if not update_ids:
            return {}
        marks = ", ".join("?" for _ in update_ids)
        rows = self._query(
            f"SELECT update_id, topic AS display_title, summary AS display_summary"
            f" FROM work_agent_session_summaries WHERE update_id IN ({marks})",
            update_ids,
        )
        return {row["update_id"]: {"display_title": row["display_title"], "display_summary": row["display_summary"]}
                for row in rows}

    def _project_dict(self, r: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(r["id"]),
            "slug": r["slug"],
            "name": r["name"],
            "display_name": r["display_name"],
            "repo_fingerprint": r["repo_fingerprint"],
            "workspace_paths": json.loads(r["workspace_paths_json"] or "[]"),
            "aliases": json.loads(r["aliases_json"] or "[]"),
            "goal": r["goal"],
            "status": r["status"],
            "stage": r["stage"],
            "current_summary": r["current_summary"],
            "where_to_resume": r["where_to_resume"],
            "decisions": json.loads(r["decisions_json"] or "[]"),
            "completed": json.loads(r["completed_json"] or "[]"),
            "blockers": json.loads(r["blockers_json"] or "[]"),
            "next_steps": json.loads(r["next_steps_json"] or "[]"),
            "last_client": r["last_client"],
            "last_occurred_at": r["last_occurred_at"],
            "needs_organize": bool(r["needs_organize"]),
            "organized_at": r["organized_at"],
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }

    @staticmethod
    def _update_dict(r: sqlite3.Row) -> dict[str, Any]:
        sources = json.loads(r["merged_sources_json"] or "[]")
        device = (sources[0].get("device") if sources else "") or infer_work_device(
            r["source_name"], r["client_type"], r["where_text"],
        )
        return {
            "id": int(r["id"]),
            "project_id": r["project_id"],
            "source_name": r["source_name"],
            "client_type": r["client_type"],
            "device": device,
            "event_id": r["event_id"],
            "session_id": r["session_id"],
            "turn_id": r["turn_id"],
            "report_kind": r["report_kind"],
            "title": r["title"],
            "summary": r["summary"],
            "stage": r["stage"],
            "goal": r["goal"],
            "decisions": json.loads(r["decisions_json"] or "[]"),
            "completed": json.loads(r["completed_json"] or "[]"),
            "blockers": json.loads(r["blockers_json"] or "[]"),
            "resolved_blockers": json.loads(r["resolved_blockers_json"] or "[]"),
            "next_steps": json.loads(r["next_steps_json"]) if r["next_steps_json"] is not None else None,
            "where": r["where_text"],
            "occurred_at": r["occurred_at"],
            "occurred_at_source": r["occurred_at_source"],
            "ingested_at": r["ingested_at"],
            "is_backfill": bool(r["is_backfill"]),
            "memory_id": f"m:{r['memory_id']}" if r["memory_id"] else None,
            "merged_sources": sources,
            "organized_at": r["organized_at"],
        }

    @staticmethod
    def _fact_dict(r: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(r["id"]),
            "category": r["category"],
            "fact_key": r["fact_key"],
            "statement": r["statement"],
            "scope_project_id": r["scope_project_id"],
            "status": r["status"],
            "confidence": float(r["confidence"]),
            "source_name": r["source_name"],
            "evidence_sources": json.loads(r["evidence_sources_json"] or "[]"),
            "supersedes_id": r["supersedes_id"],
            "verified_by_owner": bool(r["verified_by_owner"]),
            "observed_at": r["observed_at"],
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }

    @staticmethod
    def _sync_dict(r: sqlite3.Row) -> dict[str, Any]:
        keys = set(r.keys())
        raw_applied = r["applied_schedule_times_json"] if "applied_schedule_times_json" in keys else None
        raw_applied_sched = r["applied_sync_scheduled"] if "applied_sync_scheduled" in keys else None
        raw_init_scopes = r["initial_sync_scopes_json"] if "initial_sync_scopes_json" in keys else None
        return {
            "token_name": r["token_name"],
            "sync_on_turn": bool(r["sync_on_turn"]),
            "sync_scheduled": bool(r["sync_scheduled"]),
            "schedule_times": json.loads(r["schedule_times_json"] or '["12:00", "18:00"]'),
            "sync_profile_auto": bool(r["sync_profile_auto"]),
            "custom_prompt_zh": r["custom_prompt_zh"],
            "custom_prompt_en": r["custom_prompt_en"],
            "client_sync_state": r["client_sync_state"],
            "schedule_confirmed_at": r["schedule_confirmed_at"],
            "last_report_at": r["last_report_at"],
            "last_sync_cursor": r["last_sync_cursor"],
            "last_sync_note": r["last_sync_note"],
            "last_seen_policy_version": r["last_seen_policy_version"] if "last_seen_policy_version" in keys else "",
            "applied_schedule_times": json.loads(raw_applied) if raw_applied is not None else None,
            "applied_sync_scheduled": (
                (True if r["schedule_confirmed_at"] else None)
                if raw_applied_sched is None else bool(raw_applied_sched)
            ),
            "initial_sync_completed_at": r["initial_sync_completed_at"] if "initial_sync_completed_at" in keys else None,
            "initial_sync_scopes": json.loads(raw_init_scopes) if raw_init_scopes else [],
            "initial_history_backfill_completed_at": (
                r["initial_history_backfill_completed_at"] if "initial_history_backfill_completed_at" in keys else None
            ),
            "history_backfill_days": (
                r["history_backfill_days"] if "history_backfill_days" in keys else DEFAULT_HISTORY_BACKFILL_DAYS
            ),
            "updated_at": r["updated_at"],
        }

    def _find_project_row(
        self,
        c: sqlite3.Connection,
        *,
        project: str = "",
        repo: str = "",
        path: str = "",
    ) -> sqlite3.Row | None:
        repo_fp = normalize_repo_fingerprint(repo)
        valid_path = is_workspace_path(path)
        norm_path = normalize_workspace_path(path) if valid_path else ""
        clean_proj = (project or "").strip()

        if clean_proj.isdigit():
            row = c.execute("SELECT * FROM work_projects WHERE id = ?", (int(clean_proj),)).fetchone()
            if row:
                return row
        if clean_proj.startswith("p:") and clean_proj[2:].isdigit():
            row = c.execute("SELECT * FROM work_projects WHERE id = ?", (int(clean_proj[2:]),)).fetchone()
            if row:
                return row

        if repo_fp:
            row = c.execute("SELECT * FROM work_projects WHERE repo_fingerprint = ?", (repo_fp,)).fetchone()
            if row:
                return row

        all_rows = c.execute("SELECT * FROM work_projects ORDER BY id ASC").fetchall()
        if norm_path:
            for row in all_rows:
                paths = json.loads(row["workspace_paths_json"] or "[]")
                if norm_path in paths:
                    if not (repo_fp and row["repo_fingerprint"] and row["repo_fingerprint"] != repo_fp):
                        return row

        if clean_proj:
            low = clean_proj.casefold()
            for row in all_rows:
                if row["slug"].casefold() == low or row["name"].casefold() == low:
                    if not (repo_fp and row["repo_fingerprint"] and row["repo_fingerprint"] != repo_fp):
                        return row
                aliases = [str(a).casefold() for a in json.loads(row["aliases_json"] or "[]")]
                if low in aliases:
                    if not (repo_fp and row["repo_fingerprint"] and row["repo_fingerprint"] != repo_fp):
                        return row
            from .context.repo import norm

            name_key = norm(clean_proj)
            linked = c.execute(
                "SELECT w.*, j.entity_id FROM ctx_journal_work_projects j JOIN work_projects w ON w.id = j.work_id"
                " JOIN ctx_entities e ON e.id = j.entity_id"
                " JOIN ctx_work_project_links l ON l.work_id = w.id AND l.entity_id = j.entity_id"
                " WHERE (e.norm_name = ? OR EXISTS (SELECT 1 FROM ctx_aliases a"
                " WHERE a.entity_id = e.id AND a.norm_alias = ? AND a.confirmed = 1))"
                " AND (? = '' OR w.repo_fingerprint IN ('', ?)) ORDER BY w.id",
                (name_key, name_key, repo_fp, repo_fp),
            ).fetchall()
            if linked and len({row["entity_id"] for row in linked}) == 1:
                return linked[0]
        elif norm_path:
            base = norm_path.rsplit("/", 1)[-1].strip()
            base_low = base.casefold()
            if len(base) >= 2 and base_low not in GENERIC_DIR_BASENAMES:
                for row in all_rows:
                    aliases = [str(a).casefold() for a in json.loads(row["aliases_json"] or "[]")]
                    if (
                        row["slug"].casefold() == base_low
                        or row["name"].casefold() == base_low
                        or base_low in aliases
                    ):
                        if not (repo_fp and row["repo_fingerprint"] and row["repo_fingerprint"] != repo_fp):
                            return row
        return None

    @staticmethod
    def _canonical_project_tx(c: sqlite3.Connection, row: sqlite3.Row) -> sqlite3.Row:
        while merge := c.execute(
            "SELECT target_id FROM project_merges WHERE source_id = ? AND undone_at IS NULL", (row["id"],),
        ).fetchone():
            row = c.execute("SELECT * FROM work_projects WHERE id = ?", (merge["target_id"],)).fetchone()
        return row

    def find_project(self, *, project: str = "", repo: str = "", path: str = "") -> dict[str, Any] | None:
        with self._lock:
            row = self._find_project_row(self._conn, project=project, repo=repo, path=path)
            return self._project_dict(self._canonical_project_tx(self._conn, row)) if row else None

    def get_project(self, project_id_or_slug: int | str) -> dict[str, Any] | None:
        with self._lock:
            key = str(project_id_or_slug).strip()
            if key.isdigit():
                row = self._conn.execute("SELECT * FROM work_projects WHERE id = ?", (int(key),)).fetchone()
            else:
                row = self._conn.execute("SELECT * FROM work_projects WHERE slug = ? COLLATE NOCASE", (key,)).fetchone()
            return self._project_dict(self._canonical_project_tx(self._conn, row)) if row else None

    def list_projects(
        self, *, status: str | None = None, query: str = "", limit: int = 50, offset: int = 0,
        include_latest_summary: bool = False,
    ) -> list[dict[str, Any]]:
        latest_summary = (
            "(SELECT summary FROM work_updates WHERE project_id = work_projects.id"
            " ORDER BY occurred_at DESC, id DESC LIMIT 1)"
        )
        where = [
            "NOT EXISTS (SELECT 1 FROM project_merges WHERE source_id = work_projects.id AND undone_at IS NULL)",
        ]
        params: list[Any] = []
        if status and status != "all":
            if status not in PROJECT_STATUSES:
                raise ValueError(f"status 只能是 {'、'.join(PROJECT_STATUSES)} 或 all")
            where.append("status = ?")
            params.append(status)
        q = (query or "").strip()
        if q:
            pat = f"%{_escape_like(q)}%"
            latest_match = f" OR {latest_summary} LIKE ? ESCAPE '\\'" if include_latest_summary else ""
            where.append(
                "(name LIKE ? ESCAPE '\\' OR slug LIKE ? ESCAPE '\\' OR repo_fingerprint LIKE ? ESCAPE '\\'"
                " OR display_name LIKE ? ESCAPE '\\' OR goal LIKE ? ESCAPE '\\' OR current_summary LIKE ? ESCAPE '\\'"
                + latest_match + ")"
            )
            params.extend([pat] * (7 if include_latest_summary else 6))
        columns = f"*, {latest_summary} AS latest_summary" if include_latest_summary else "*"
        sql = (
            f"SELECT {columns} FROM work_projects"
            + (" WHERE " + " AND ".join(where) if where else "")
            + " ORDER BY COALESCE(last_occurred_at, created_at) DESC, id DESC LIMIT ? OFFSET ?"
        )
        rows = self._query(sql, [*params, max(1, min(limit, 200)), max(0, offset)])
        if include_latest_summary:
            return [{**self._project_dict(row), "latest_summary": row["latest_summary"] or ""} for row in rows]
        return [self._project_dict(r) for r in rows]

    def _resolve_or_create_project_tx(
        self,
        c: sqlite3.Connection,
        *,
        project: str = "",
        repo: str = "",
        path: str = "",
        goal: str = "",
        now_iso: str,
        follow_merges: bool = True,
    ) -> dict[str, Any]:
        repo_fp = normalize_repo_fingerprint(repo)
        valid_path = is_workspace_path(path)
        norm_path = normalize_workspace_path(path) if valid_path else ""
        clean_proj = (project or "").strip()
        row = self._find_project_row(c, project=clean_proj, repo=repo, path=norm_path)
        if row is not None:
            paths = json.loads(row["workspace_paths_json"] or "[]")
            changed = False
            new_repo = row["repo_fingerprint"]
            if repo_fp and not new_repo:
                new_repo = repo_fp
                changed = True
            if norm_path and norm_path not in paths:
                paths.append(norm_path)
                changed = True
            if changed:
                c.execute(
                    "UPDATE work_projects SET repo_fingerprint = ?, workspace_paths_json = ?, updated_at = ? WHERE id = ?",
                    (new_repo, json.dumps(paths, ensure_ascii=False), now_iso, row["id"]),
                )
                row = c.execute("SELECT * FROM work_projects WHERE id = ?", (row["id"],)).fetchone()
            return self._project_dict(self._canonical_project_tx(c, row) if follow_merges else row)

        display_name = clean_proj or (repo_fp.rsplit("/", 1)[-1] if repo_fp else "") or (
            norm_path.rsplit("/", 1)[-1] if norm_path else "默认工作项目"
        )
        base_slug = slugify_project(display_name, repo_fp)
        slug = base_slug
        idx = 2
        while c.execute("SELECT 1 FROM work_projects WHERE slug = ? COLLATE NOCASE", (slug,)).fetchone():
            slug = f"{base_slug[:55]}-{idx}"
            idx += 1
        paths = [norm_path] if norm_path else []
        cur = c.execute(
            "INSERT INTO work_projects(slug, name, repo_fingerprint, workspace_paths_json, goal, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (slug, display_name[:120], repo_fp, json.dumps(paths, ensure_ascii=False), goal[:500], now_iso, now_iso),
        )
        new_id = int(cur.lastrowid or 0)
        if clean_proj or repo_fp:
            self._link_new_work_project_tx(c, new_id, clean_proj, repo_fp)
        created = c.execute("SELECT * FROM work_projects WHERE id = ?", (new_id,)).fetchone()
        return self._project_dict(created)

    @staticmethod
    def _link_new_work_project_tx(c: sqlite3.Connection, work_id: int, name: str, repo: str) -> None:
        """Apply an existing, user-confirmed project identity to a new legacy report."""
        from .context.project_identity import entity_keys, project_entities, project_repository
        from .context.repo import norm

        key = norm(name)
        fingerprint = project_repository(repo)
        entities = [(e, *entity_keys(c, e)) for e in project_entities(c)]
        by_repo = [e for e, _, repositories in entities if fingerprint and fingerprint in repositories]
        by_name = [e for e, names, repositories in entities if key in names
                   and (not fingerprint or not repositories or fingerprint in repositories)]
        matches = by_repo or by_name
        if len(matches) == 1:
            c.execute("INSERT INTO ctx_work_project_links(work_id, entity_id) VALUES (?, ?)",
                      (work_id, matches[0]["id"]))

    def resolve_or_create_project(
        self, *, project: str = "", repo: str = "", path: str = "", goal: str = "", now: datetime | None = None,
    ) -> dict[str, Any]:
        now_iso = to_iso(now or utcnow())
        with self._tx() as c:
            return self._resolve_or_create_project_tx(
                c, project=project, repo=repo, path=path, goal=goal, now_iso=now_iso,
            )

    def _rebuild_project_state_tx(self, c: sqlite3.Connection, project_id: int, now_iso: str) -> dict[str, Any]:
        proj_row = c.execute("SELECT * FROM work_projects WHERE id = ?", (project_id,)).fetchone()
        if proj_row is None:
            raise ValueError(f"没有找到项目 #{project_id}")
        rows = c.execute(
            "SELECT * FROM work_updates WHERE project_id = ? ORDER BY occurred_at ASC, id ASC",
            (project_id,),
        ).fetchall()
        updates = [self._update_dict(r) for r in rows]
        overrides = json.loads(proj_row["owner_overrides_json"] or "{}")
        state = replay_project_updates(updates, owner_overrides=overrides)
        c.execute(
            "UPDATE work_projects SET goal = ?, stage = ?, where_to_resume = ?, decisions_json = ?,"
            " completed_json = ?, blockers_json = ?, next_steps_json = ?, last_client = ?,"
            " last_occurred_at = ?, needs_organize = 1, updated_at = ? WHERE id = ?",
            (
                state["goal"],
                state["stage"],
                state["where_to_resume"],
                json.dumps(state["decisions"], ensure_ascii=False),
                json.dumps(state["completed"], ensure_ascii=False),
                json.dumps(state["blockers"], ensure_ascii=False),
                json.dumps(state["next_steps"], ensure_ascii=False),
                state["last_client"],
                state["last_occurred_at"],
                now_iso,
                project_id,
            ),
        )
        updated = c.execute("SELECT * FROM work_projects WHERE id = ?", (project_id,)).fetchone()
        return self._project_dict(updated)

    def _touch_sync_report_tx(self, c: sqlite3.Connection, token_name: str, now_iso: str) -> None:
        row = c.execute("SELECT client_sync_state FROM agent_sync_configs WHERE token_name = ?", (token_name,)).fetchone()
        if row is None:
            c.execute(
                "INSERT INTO agent_sync_configs(token_name, client_sync_state, last_report_at, updated_at)"
                " VALUES (?, 'active', ?, ?)",
                (token_name, now_iso, now_iso),
            )
        else:
            next_state = "active" if row["client_sync_state"] in {"unconfigured", "awaiting_client", "error"} else row["client_sync_state"]
            c.execute(
                "UPDATE agent_sync_configs SET last_report_at = ?, client_sync_state = ?, updated_at = ? WHERE token_name = ?",
                (now_iso, next_state, now_iso, token_name),
            )

    def add_work_update(
        self,
        *,
        source_name: str,
        client_type: str = "",
        project: str = "",
        repo: str = "",
        path: str = "",
        title: str = "",
        summary: str,
        stage: str = "",
        goal: str = "",
        decisions: Iterable[Any] | None = None,
        completed: Iterable[str] | None = None,
        blockers: Iterable[str] | None = None,
        resolved_blockers: Iterable[str] | None = None,
        next_steps: list[str] | None = None,
        where_text: str = "",
        report_kind: str = "checkpoint",
        event_id: str = "",
        session_id: str = "",
        turn_id: str = "",
        occurred_at: datetime | None = None,
        occurred_at_from_client: bool = True,
        ingested_at: datetime | None = None,
        topics: list[str] | None = None,
    ) -> dict[str, Any]:
        if report_kind not in REPORT_KINDS:
            raise ValueError(f"report_kind 只能是 {'、'.join(REPORT_KINDS)}")
        clean_summary = (summary or "").strip()
        if not clean_summary:
            raise ValueError("summary 不能为空")
        clean_title = (title or "").strip()[:100]
        clean_stage = (stage or "").strip()[:60]
        clean_goal = (goal or "").strip()[:500]
        clean_where = (where_text or "").strip()[:500]
        raw_path = (path or "").strip()
        warnings: list[str] = []
        valid_path = ""
        if raw_path:
            if is_workspace_path(raw_path):
                valid_path = raw_path
            else:
                if not clean_where:
                    clean_where = raw_path[:500]
                warnings.append("path 不是有效的绝对路径，已忽略（恢复位置描述请填到 where）")
        clean_decisions = normalize_decisions_input(decisions)
        clean_completed = [str(x).strip()[:300] for x in (completed or ()) if str(x).strip()]
        clean_blockers = [str(x).strip()[:300] for x in (blockers or ()) if str(x).strip()]
        clean_resolved = [str(x).strip()[:300] for x in (resolved_blockers or ()) if str(x).strip()]
        clean_next = [str(x).strip()[:300] for x in next_steps if str(x).strip()] if next_steps is not None else None
        clean_event_id = (event_id or "").strip()[:120]
        clean_session_id = (session_id or "").strip()[:120]
        clean_turn_id = (turn_id or "").strip()[:120]

        ing_dt = ingested_at or utcnow()
        occ_dt = occurred_at or ing_dt
        ing_iso = to_iso(ing_dt)
        occ_iso = to_iso(occ_dt)
        occ_source = "client" if occurred_at_from_client and occurred_at is not None else "ingested_fallback"
        content_hash = compute_update_hash(clean_title, clean_summary, clean_decisions, clean_completed, clean_next)

        with self._tx() as c:
            if not client_type:
                tok = c.execute("SELECT client FROM tokens WHERE name = ?", (source_name,)).fetchone()
                if tok and tok["client"]:
                    client_type = str(tok["client"])

            matched = self._resolve_or_create_project_tx(
                c, project=project, repo=repo, path=valid_path, goal=clean_goal, now_iso=ing_iso, follow_merges=False,
            )
            row = c.execute("SELECT * FROM work_projects WHERE id = ?", (matched["id"],)).fetchone()
            proj = self._project_dict(self._canonical_project_tx(c, row))
            pid = proj["id"]
            device = infer_work_device(source_name, client_type, valid_path or clean_where)
            report_source = {
                "source": source_name, "client_type": client_type, "device": device,
                "report_kind": report_kind, "at": occ_iso, "event_id": clean_event_id,
            }

            # 四层确定性 + 近义去重
            origin_match = "project_id = ? AND COALESCE(origin_project_id, project_id) = ?"
            identity = (pid, matched["id"])
            dup_row: sqlite3.Row | None = None
            dup_mode = ""
            if clean_event_id:
                dup_row = c.execute(
                    "SELECT * FROM work_updates WHERE source_name = ? AND event_id = ? LIMIT 1",
                    (source_name, clean_event_id),
                ).fetchone()
                if dup_row:
                    dup_mode = "event_id"
            if dup_row is None and clean_session_id and clean_turn_id:
                dup_row = c.execute(
                    f"SELECT * FROM work_updates WHERE {origin_match} AND session_id = ? AND turn_id = ? LIMIT 1",
                    (*identity, clean_session_id, clean_turn_id),
                ).fetchone()
                if dup_row:
                    dup_mode = "session_turn"
            if dup_row is None:
                win_start = to_iso(occ_dt - timedelta(hours=24))
                win_end = to_iso(occ_dt + timedelta(hours=24))
                dup_row = c.execute(
                    f"SELECT * FROM work_updates WHERE {origin_match} AND content_hash = ?"
                    " AND occurred_at >= ? AND occurred_at <= ? LIMIT 1",
                    (*identity, content_hash, win_start, win_end),
                ).fetchone()
                if dup_row:
                    dup_mode = "content_hash"
            if dup_row is None:
                sim_start = to_iso(occ_dt - timedelta(hours=6))
                sim_end = to_iso(occ_dt + timedelta(hours=6))
                sim_rows = c.execute(
                    f"SELECT * FROM work_updates WHERE {origin_match}"
                    " AND occurred_at >= ? AND occurred_at <= ? ORDER BY id DESC LIMIT 30",
                    (*identity, sim_start, sim_end),
                ).fetchall()
                for cand in sim_rows:
                    if summaries_are_similar(clean_summary, cand["summary"]):
                        dup_row = cand
                        dup_mode = "similar_summary"
                        break

            if dup_row is not None:
                merged = json.loads(dup_row["merged_sources_json"] or "[]")
                marker = report_source
                if not any(
                    m.get("source") == source_name and m.get("report_kind") == report_kind
                    and m.get("event_id") == clean_event_id and m.get("device", "") == device
                    for m in merged
                ):
                    merged.append(marker)
                need_rebuild = False
                updates_cols: dict[str, Any] = {"merged_sources_json": json.dumps(merged, ensure_ascii=False)}
                if dup_mode == "session_turn":
                    if clean_stage and not dup_row["stage"]:
                        updates_cols["stage"] = clean_stage
                        need_rebuild = True
                    if clean_goal and not dup_row["goal"]:
                        updates_cols["goal"] = clean_goal
                        need_rebuild = True
                    if clean_where and not dup_row["where_text"]:
                        updates_cols["where_text"] = clean_where
                        need_rebuild = True
                    if clean_decisions and dup_row["decisions_json"] == "[]":
                        updates_cols["decisions_json"] = json.dumps(clean_decisions, ensure_ascii=False)
                        need_rebuild = True
                    if clean_next is not None and dup_row["next_steps_json"] is None:
                        updates_cols["next_steps_json"] = json.dumps(clean_next, ensure_ascii=False)
                        need_rebuild = True
                set_sql = ", ".join(f"{k} = ?" for k in updates_cols)
                c.execute(f"UPDATE work_updates SET {set_sql} WHERE id = ?", [*updates_cols.values(), dup_row["id"]])
                if need_rebuild:
                    self._rebuild_project_state_tx(c, pid, ing_iso)
                self._touch_sync_report_tx(c, source_name, ing_iso)
                dedup_out: dict[str, Any] = {
                    "status": "deduplicated",
                    "dedup_by": dup_mode,
                    "update_id": int(dup_row["id"]),
                    "project_id": pid,
                    "project_slug": proj["slug"],
                    "memory_id": f"m:{dup_row['memory_id']}" if dup_row["memory_id"] else None,
                    "occurred_at": dup_row["occurred_at"],
                    "ingested_at": ing_iso,
                    "is_backfill": bool(dup_row["is_backfill"]),
                }
                if warnings:
                    dedup_out["warnings"] = warnings
                return dedup_out

            is_backfill = int(
                bool(proj["last_occurred_at"] and occ_iso < proj["last_occurred_at"])
                or (ing_dt - occ_dt > timedelta(minutes=15))
            )

            # 关联到 memories(activity) 以便统一语义与关键词检索，时间锚定 occurred_at
            src_kind = "system" if source_name == "owner" else "agent"
            c.execute("INSERT OR IGNORE INTO sources(name, kind) VALUES (?, ?)", (source_name, src_kind))
            sid_row = c.execute("SELECT id, kind FROM sources WHERE name = ?", (source_name,)).fetchone()
            source_id = int(sid_row["id"])

            mem_id: int | None = None
            has_structured_delta = bool(
                clean_decisions or clean_completed or clean_blockers or clean_resolved or clean_next
            )
            if report_kind != "digest" or has_structured_delta:
                details: dict[str, Any] = {"project": matched["slug"]}
                if clean_where:
                    details["where"] = clean_where
                if clean_next:
                    details["next"] = clean_next
                if clean_stage:
                    details["stage"] = clean_stage
                if clean_decisions:
                    details["decisions"] = [d["text"] for d in clean_decisions]
                if clean_completed:
                    details["completed"] = clean_completed
                lines = [clean_summary]
                if clean_where:
                    lines.append(f"位置:{clean_where}")
                if clean_next:
                    lines.append("下一步:" + ";".join(clean_next))
                mem_text = "\n".join(lines)
                mem_title = clean_title or matched["name"]
                mem_id = self._insert_memory(
                    c, source_id, "activity", mem_text, ing_dt, occ_dt, occ_dt, None, mem_title[:60], details,
                )
                merged_topics = list(dict.fromkeys([matched["name"], *(topics or [])]))
                self._insert_memory_tags(c, mem_id, {"topic": merged_topics})
                self._set_memory_sources(c, mem_id, [source_id], source_id)
                _apply_project_topic_chain_tx(c, mem_id, matched["id"])

            cur = c.execute(
                "INSERT INTO work_updates(project_id, origin_project_id, source_name, client_type, event_id, session_id, turn_id,"
                " report_kind, content_hash, title, summary, stage, goal, decisions_json, completed_json,"
                " blockers_json, resolved_blockers_json, next_steps_json, where_text, occurred_at,"
                " occurred_at_source, ingested_at, is_backfill, memory_id, merged_sources_json)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    pid,
                    matched["id"],
                    source_name,
                    client_type,
                    clean_event_id,
                    clean_session_id,
                    clean_turn_id,
                    report_kind,
                    content_hash,
                    clean_title,
                    clean_summary,
                    clean_stage,
                    clean_goal,
                    json.dumps(clean_decisions, ensure_ascii=False),
                    json.dumps(clean_completed, ensure_ascii=False),
                    json.dumps(clean_blockers, ensure_ascii=False),
                    json.dumps(clean_resolved, ensure_ascii=False),
                    json.dumps(clean_next, ensure_ascii=False) if clean_next is not None else None,
                    clean_where,
                    occ_iso,
                    occ_source,
                    ing_iso,
                    is_backfill,
                    mem_id,
                    json.dumps([report_source], ensure_ascii=False),
                ),
            )
            upd_id = int(cur.lastrowid or 0)
            self._rebuild_project_state_tx(c, pid, ing_iso)
            self._touch_sync_report_tx(c, source_name, ing_iso)
            created_out: dict[str, Any] = {
                "status": "created",
                "update_id": upd_id,
                "project_id": pid,
                "project_slug": proj["slug"],
                "memory_id": f"m:{mem_id}" if mem_id else None,
                "occurred_at": occ_iso,
                "ingested_at": ing_iso,
                "is_backfill": bool(is_backfill),
            }
            if warnings:
                created_out["warnings"] = warnings
            return created_out

    def project_history_page(
        self, project_id: int | str, *, limit: int, offset: int,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
        project = self.get_project(project_id)
        if project is None:
            return None
        pid = project["id"]
        return {**project, **self.project_provenance(pid)}, self.list_project_updates(pid, limit=limit, offset=offset)

    def list_project_updates(
        self, project_id: int, *, limit: int = 50, newest_first: bool = True, offset: int = 0,
    ) -> list[dict[str, Any]]:
        order = "DESC" if newest_first else "ASC"
        rows = self._query(
            f"SELECT * FROM work_updates WHERE project_id = ? ORDER BY occurred_at {order}, id {order} LIMIT ? OFFSET ?",
            (project_id, max(1, min(limit, 200)), offset),
        )
        return [self._update_dict(r) for r in rows]

    def project_provenance(self, project_id: int) -> dict[str, Any]:
        rows = self._query(
            "SELECT DISTINCT source_name, client_type, where_text, merged_sources_json FROM work_updates WHERE project_id = ?",
            (project_id,),
        )
        by_device: dict[str, set[str]] = {}
        for row in rows:
            source = row["source_name"]
            markers = json.loads(row["merged_sources_json"] or "[]")
            original = markers[0] if markers and markers[0].get("source") == source else {}
            device = original.get("device") or infer_work_device(source, row["client_type"], row["where_text"])
            by_device.setdefault(device, set()).add(source)
            for marker in markers:
                source = marker.get("source", "")
                device = marker.get("device") or infer_work_device(source, marker.get("client_type", ""))
                if not device and source == row["source_name"]:
                    continue
                by_device.setdefault(device, set()).add(source)
        projects = self._query(
            "WITH RECURSIVE branch(id) AS (SELECT ? UNION ALL SELECT m.source_id FROM project_merges m"
            " JOIN branch b ON b.id = m.target_id WHERE m.undone_at IS NULL)"
            " SELECT workspace_paths_json FROM work_projects WHERE id IN (SELECT id FROM branch)",
            (project_id,),
        )
        for project in projects:
            for path in json.loads(project[0]):
                if device := infer_work_device(path=path):
                    by_device.setdefault(device, set())
        sources = {source for names in by_device.values() for source in names if source}
        known_sources = {source for device, names in by_device.items() if device for source in names}
        if "" in by_device:
            by_device[""].difference_update(known_sources)
        return {
            "sources": sorted(sources),
            "devices": sorted(device for device in by_device if device),
            "origins": [
                {"device": device, "sources": sorted(names - {""})}
                for device, names in sorted(by_device.items(), key=lambda pair: (not pair[0], pair[0]))
                if device or names - {""}
            ],
        }

    def get_work_update(self, update_id: int) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM work_updates WHERE id = ?", (update_id,))
        return self._update_dict(rows[0]) if rows else None

    def delete_work_update(self, update_id: int, *, trash_actor: str | None = None) -> dict[str, Any]:
        when = to_iso(utcnow())
        with self._tx() as c:
            row = c.execute("SELECT * FROM work_updates WHERE id = ?", (update_id,)).fetchone()
            if row is None:
                raise ValueError(f"没有找到工作进展 #{update_id}")
            mem_id = row["memory_id"]
            if mem_id is not None:
                if trash_actor is not None:
                    self._snapshot_to_trash(c, [], [int(mem_id)], trash_actor, when)
                c.execute("DELETE FROM memories WHERE id = ?", (int(mem_id),))
            c.execute("DELETE FROM work_updates WHERE id = ?", (update_id,))
            pid = row["project_id"]
            if pid is not None:
                self._rebuild_project_state_tx(c, int(pid), when)
        return {"deleted": 1, "update_id": update_id, "project_id": pid, "memory_id": f"m:{mem_id}" if mem_id else None}

    def update_project_fields(
        self,
        project_id: int,
        *,
        name: str | None = None,
        display_name: str | None = None,
        goal: str | None = None,
        status: str | None = None,
        stage: str | None = None,
        where_to_resume: str | None = None,
        next_steps: list[str] | None = None,
        blockers: list[str] | None = None,
        decisions: list[dict[str, Any]] | None = None,
        current_summary: str | None = None,
        aliases: list[str] | None = None,
        at: datetime | None = None,
    ) -> dict[str, Any]:
        now_iso = to_iso(at or utcnow())
        if status is not None and status not in PROJECT_STATUSES:
            raise ValueError(f"status 只能是 {'、'.join(PROJECT_STATUSES)}")
        with self._tx() as c:
            row = c.execute("SELECT * FROM work_projects WHERE id = ?", (project_id,)).fetchone()
            if row is None:
                raise ValueError(f"没有找到项目 #{project_id}")
            overrides = json.loads(row["owner_overrides_json"] or "{}")
            sets: dict[str, Any] = {"updated_at": now_iso}
            if name is not None and name.strip():
                sets["name"] = name.strip()[:120]
            if display_name is not None:
                sets["display_name"] = display_name.strip()[:120]
            if status is not None:
                sets["status"] = status
            if current_summary is not None:
                sets["current_summary"] = current_summary.strip()[:2000]
            if aliases is not None:
                clean_aliases = [str(a).strip()[:120] for a in aliases if str(a).strip()]
                sets["aliases_json"] = json.dumps(list(dict.fromkeys(clean_aliases)), ensure_ascii=False)
            for key, col, val in (
                ("goal", "goal", goal.strip()[:500] if goal is not None else None),
                ("stage", "stage", stage.strip()[:60] if stage is not None else None),
                ("where_to_resume", "where_to_resume", where_to_resume.strip()[:500] if where_to_resume is not None else None),
            ):
                if val is not None:
                    sets[col] = val
                    overrides[key] = {"value": val, "edited_at": now_iso}
            if next_steps is not None:
                clean_ns = [str(x).strip()[:300] for x in next_steps if str(x).strip()]
                sets["next_steps_json"] = json.dumps(clean_ns, ensure_ascii=False)
                overrides["next_steps"] = {"value": clean_ns, "edited_at": now_iso}
            if blockers is not None:
                clean_bl = [str(x).strip()[:300] for x in blockers if str(x).strip()]
                sets["blockers_json"] = json.dumps(clean_bl, ensure_ascii=False)
                overrides["blockers"] = {"value": clean_bl, "edited_at": now_iso}
            if decisions is not None:
                sets["decisions_json"] = json.dumps(decisions, ensure_ascii=False)
                overrides["decisions"] = {"value": decisions, "edited_at": now_iso}
            sets["owner_overrides_json"] = json.dumps(overrides, ensure_ascii=False)
            set_sql = ", ".join(f"{k} = ?" for k in sets)
            c.execute(f"UPDATE work_projects SET {set_sql} WHERE id = ?", [*sets.values(), project_id])
            updated = c.execute("SELECT * FROM work_projects WHERE id = ?", (project_id,)).fetchone()
            return self._project_dict(updated)

    def projects_needing_organize(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT * FROM work_projects WHERE needs_organize = 1"
            " AND NOT EXISTS (SELECT 1 FROM project_merges WHERE source_id = work_projects.id AND undone_at IS NULL)"
            " ORDER BY updated_at ASC LIMIT ?",
            (max(1, limit),),
        )
        return [self._project_dict(r) for r in rows]

    def save_project_organization(
        self,
        project_id: int,
        *,
        current_summary: str | None = None,
        decisions: list[dict[str, Any]] | None = None,
        organized_at: datetime | None = None,
    ) -> None:
        now_iso = to_iso(organized_at or utcnow())
        with self._tx() as c:
            sets: dict[str, Any] = {"needs_organize": 0, "organized_at": now_iso, "updated_at": now_iso}
            if current_summary is not None:
                sets["current_summary"] = current_summary.strip()[:2000]
            if decisions is not None:
                sets["decisions_json"] = json.dumps(decisions, ensure_ascii=False)
            set_sql = ", ".join(f"{k} = ?" for k in sets)
            c.execute(f"UPDATE work_projects SET {set_sql} WHERE id = ?", [*sets.values(), project_id])

    def merge_projects(self, source_id: int, target_id: int, *, at: datetime | None = None) -> dict[str, Any]:
        with self._tx() as c:
            return self._merge_projects_tx(c, source_id, target_id, to_iso(at or utcnow()))

    def _merge_projects_tx(
        self, c: sqlite3.Connection, source_id: int, target_id: int, now_iso: str,
    ) -> dict[str, Any]:
        if source_id == target_id:
            raise ValueError("源项目和目标项目不能相同")
        src = c.execute("SELECT * FROM work_projects WHERE id = ?", (source_id,)).fetchone()
        dst = c.execute("SELECT * FROM work_projects WHERE id = ?", (target_id,)).fetchone()
        if src is None or dst is None:
            raise ValueError("源项目或目标项目不存在")
        if any(self._canonical_project_tx(c, row)["id"] != row["id"] for row in (src, dst)):
            raise ValueError("项目已合并，请重新选择")
        merge = c.execute(
            "INSERT INTO project_merges(source_id, target_id, source_name, target_name, merged_at) VALUES (?, ?, ?, ?, ?)",
            (source_id, target_id, src["display_name"] or src["name"], dst["display_name"] or dst["name"], now_iso),
        )
        for update in c.execute(
            "SELECT DISTINCT memory_id FROM work_updates WHERE project_id = ? AND memory_id IS NOT NULL",
            (source_id,),
        ).fetchall():
            _rewrite_project_topic_tx(c, merge.lastrowid, update["memory_id"], src["name"], dst["name"])
        for table, column in (("work_updates", "project_id"), ("user_profile_facts", "scope_project_id")):
            c.execute(
                f"UPDATE {table} SET origin_project_id = COALESCE(origin_project_id, {column}), {column} = ?"
                f" WHERE {column} = ?", (target_id, source_id),
            )
        a, b = sorted((source_id, target_id))
        c.execute(
            "UPDATE project_merge_suggestions SET status = 'accepted', resolved_at = ?"
            " WHERE source_project_id = ? AND target_project_id = ? AND status = 'pending'",
            (now_iso, a, b),
        )
        return self._rebuild_project_state_tx(c, target_id, now_iso)

    def list_project_merges(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self._query(
            "SELECT m.*, (m.undone_at IS NULL AND NOT EXISTS (SELECT 1 FROM project_merges later"
            " WHERE later.source_id = m.target_id AND later.undone_at IS NULL)) AS can_undo"
            " FROM project_merges m ORDER BY m.id DESC",
        )]

    def undo_project_merge(self, merge_id: int, *, at: datetime | None = None) -> dict[str, Any]:
        now_iso = to_iso(at or utcnow())
        with self._tx() as c:
            merge = c.execute("SELECT * FROM project_merges WHERE id = ?", (merge_id,)).fetchone()
            if merge is None:
                raise ValueError("没有找到合并记录")
            source_id, target_id = merge["source_id"], merge["target_id"]
            if merge["undone_at"] is not None:
                return dict(merge)
            if c.execute(
                "SELECT 1 FROM project_merges WHERE source_id = ? AND undone_at IS NULL", (target_id,),
            ).fetchone():
                raise ValueError("请先撤销目标项目的后续合并")
            _undo_project_topics_tx(c, merge_id)
            c.execute("UPDATE project_merges SET undone_at = ? WHERE id = ?", (now_iso, merge_id))
            # Bring back work associated with the restored identity, including reports received after the merge.
            for table, column in (("work_updates", "project_id"), ("user_profile_facts", "scope_project_id")):
                c.execute(
                    "WITH RECURSIVE branch(id) AS (SELECT ? UNION ALL SELECT m.source_id FROM project_merges m"
                    " JOIN branch b ON b.id = m.target_id WHERE m.undone_at IS NULL)"
                    f" UPDATE {table} SET {column} = ? WHERE {column} = ? AND origin_project_id IN (SELECT id FROM branch)",
                    (source_id, source_id, target_id),
                )
            a, b = sorted((source_id, target_id))
            c.execute(
                "UPDATE project_merge_suggestions SET status = 'pending', resolved_at = NULL"
                " WHERE source_project_id = ? AND target_project_id = ? AND status = 'accepted'",
                (a, b),
            )
            for project_id in (source_id, target_id):
                self._rebuild_project_state_tx(c, project_id, now_iso)
                c.execute(
                    "UPDATE work_projects SET current_summary = COALESCE((SELECT summary FROM work_updates"
                    " WHERE project_id = ? ORDER BY occurred_at DESC, id DESC LIMIT 1), ''), organized_at = NULL"
                    " WHERE id = ?", (project_id, project_id),
                )
            return dict(c.execute("SELECT * FROM project_merges WHERE id = ?", (merge_id,)).fetchone())

    def save_merge_suggestion(
        self, source_id: int, target_id: int, confidence: float, reason: str, *, at: datetime | None = None,
    ) -> bool:
        if source_id == target_id:
            return False
        a_id, b_id = sorted((source_id, target_id))
        now_iso = to_iso(at or utcnow())
        with self._tx() as c:
            if not c.execute("SELECT 1 FROM work_projects WHERE id = ?", (a_id,)).fetchone():
                return False
            if not c.execute("SELECT 1 FROM work_projects WHERE id = ?", (b_id,)).fetchone():
                return False
            existing = c.execute(
                "SELECT id, status FROM project_merge_suggestions WHERE source_project_id = ? AND target_project_id = ?",
                (a_id, b_id),
            ).fetchone()
            if existing:
                if existing["status"] == "dismissed":
                    return False
                c.execute(
                    "UPDATE project_merge_suggestions SET confidence = ?, reason = ? WHERE id = ?",
                    (float(confidence), reason[:500], existing["id"]),
                )
                return False
            c.execute(
                "INSERT INTO project_merge_suggestions(source_project_id, target_project_id, confidence, reason, status, created_at)"
                " VALUES (?, ?, ?, ?, 'pending', ?)",
                (a_id, b_id, float(confidence), reason[:500], now_iso),
            )
            return True

    def list_merge_suggestions(self, status: str = "pending") -> list[dict[str, Any]]:
        where = ["s.status = ?"] if status and status != "all" else []
        if status == "pending":
            where.append(
                "NOT EXISTS (SELECT 1 FROM project_merges m WHERE m.undone_at IS NULL"
                " AND m.source_id IN (s.source_project_id, s.target_project_id))",
            )
        params = (status,) if status and status != "all" else ()
        rows = self._query(
            "SELECT s.* FROM project_merge_suggestions s" + (" WHERE " + " AND ".join(where) if where else "")
            + " ORDER BY s.confidence DESC, s.id DESC", params,
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            src = self.get_project(int(r["source_project_id"]))
            dst = self.get_project(int(r["target_project_id"]))
            if not src or not dst:
                continue
            out.append({
                "id": int(r["id"]),
                "source_project": src,
                "target_project": dst,
                "confidence": float(r["confidence"]),
                "reason": r["reason"],
                "status": r["status"],
                "created_at": r["created_at"],
                "resolved_at": r["resolved_at"],
            })
        return out

    def resolve_merge_suggestion(
        self, suggestion_id: int, action: str, *, target_id: int | None = None, at: datetime | None = None,
    ) -> dict[str, Any]:
        if action not in {"accept", "dismiss"}:
            raise ValueError("action 只能是 accept 或 dismiss")
        now_iso = to_iso(at or utcnow())
        with self._tx() as c:
            s = c.execute("SELECT * FROM project_merge_suggestions WHERE id = ?", (suggestion_id,)).fetchone()
            if not s or s["status"] != "pending":
                raise ValueError(f"没有待处理的合并建议 #{suggestion_id}")
            if action == "accept":
                a, b = s["source_project_id"], s["target_project_id"]
                if target_id is not None and target_id not in (a, b):
                    raise ValueError("保留的项目必须来自当前合并建议")
                source, target = (b, a) if target_id == a else (a, b)
                merged = self._merge_projects_tx(c, source, target, now_iso)
                return {"status": "accepted", "project": merged}
            c.execute(
                "UPDATE project_merge_suggestions SET status = 'dismissed', resolved_at = ? WHERE id = ?",
                (now_iso, suggestion_id),
            )
        return {"status": "dismissed", "id": suggestion_id}

    # ---- 结构化用户画像与偏好 ----

    def upsert_profile_fact(
        self,
        *,
        category: str,
        statement: str,
        source_name: str,
        fact_key: str = "",
        scope_project_id: int | None = None,
        confidence: float = 0.8,
        observed_at: datetime | None = None,
        evidence: str = "",
        is_owner: bool = False,
        fact_id: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        if category not in PROFILE_FACT_CATEGORIES:
            raise ValueError(f"category 只能是 {'、'.join(PROFILE_FACT_CATEGORIES)}")
        clean_stmt = (statement or "").strip()[:500]
        if not clean_stmt:
            raise ValueError("statement 不能为空")
        if not 0.0 <= confidence <= 1.0:
            raise ValueError("confidence 应在 0 到 1 之间")
        clean_key = (fact_key or "").strip()[:80]
        norm_stmt = normalize_statement(clean_stmt)
        now_dt = now or utcnow()
        obs_dt = observed_at or now_dt
        now_iso = to_iso(now_dt)
        obs_iso = to_iso(obs_dt)
        ev_entry = {"source": source_name, "at": obs_iso, **({"note": evidence[:200]} if evidence else {})}

        with self._tx() as c:
            if fact_id is not None:
                existing = c.execute("SELECT * FROM user_profile_facts WHERE id = ?", (fact_id,)).fetchone()
                if existing is None:
                    raise ValueError(f"没有找到画像条目 #{fact_id}")
                c.execute(
                    "UPDATE user_profile_facts SET category = ?, fact_key = ?, statement = ?, normalized_statement = ?,"
                    " scope_project_id = ?, confidence = ?, verified_by_owner = ?, updated_at = ? WHERE id = ?",
                    (
                        category, clean_key, clean_stmt, norm_stmt, scope_project_id,
                        float(confidence), int(bool(is_owner or existing["verified_by_owner"])), now_iso, fact_id,
                    ),
                )
                row = c.execute("SELECT * FROM user_profile_facts WHERE id = ?", (fact_id,)).fetchone()
                return {"status": "updated", "fact": self._fact_dict(row)}

            same_stmt = c.execute(
                "SELECT * FROM user_profile_facts WHERE status = 'active' AND category = ?"
                " AND scope_project_id IS ? AND normalized_statement = ? LIMIT 1",
                (category, scope_project_id, norm_stmt),
            ).fetchone()
            if same_stmt is not None:
                ev_list = json.loads(same_stmt["evidence_sources_json"] or "[]")
                if not any(e.get("source") == source_name and e.get("at") == obs_iso for e in ev_list):
                    ev_list.append(ev_entry)
                new_conf = min(1.0, max(float(same_stmt["confidence"]), float(confidence)) + 0.05)
                verified = int(bool(same_stmt["verified_by_owner"] or is_owner))
                c.execute(
                    "UPDATE user_profile_facts SET confidence = ?, evidence_sources_json = ?, verified_by_owner = ?,"
                    " updated_at = ? WHERE id = ?",
                    (new_conf, json.dumps(ev_list, ensure_ascii=False), verified, now_iso, same_stmt["id"]),
                )
                if not is_owner:
                    self._touch_sync_report_tx(c, source_name, now_iso)
                row = c.execute("SELECT * FROM user_profile_facts WHERE id = ?", (same_stmt["id"],)).fetchone()
                return {"status": "deduplicated", "fact": self._fact_dict(row)}

            key_match = None
            if clean_key:
                key_match = c.execute(
                    "SELECT * FROM user_profile_facts WHERE status = 'active' AND category = ?"
                    " AND scope_project_id IS ? AND fact_key = ? ORDER BY id DESC LIMIT 1",
                    (category, scope_project_id, clean_key),
                ).fetchone()

            if key_match is not None:
                if is_owner:
                    c.execute(
                        "UPDATE user_profile_facts SET status = 'superseded', updated_at = ? WHERE id = ?",
                        (now_iso, key_match["id"]),
                    )
                    cur = c.execute(
                        "INSERT INTO user_profile_facts(category, fact_key, statement, normalized_statement,"
                        " scope_project_id, status, confidence, source_name, evidence_sources_json, supersedes_id,"
                        " verified_by_owner, observed_at, created_at, updated_at)"
                        " VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, 1, ?, ?, ?)",
                        (
                            category, clean_key, clean_stmt, norm_stmt, scope_project_id, float(confidence),
                            source_name, json.dumps([ev_entry], ensure_ascii=False), key_match["id"],
                            obs_iso, now_iso, now_iso,
                        ),
                    )
                    row = c.execute("SELECT * FROM user_profile_facts WHERE id = ?", (int(cur.lastrowid or 0),)).fetchone()
                    return {"status": "updated", "fact": self._fact_dict(row)}
                if key_match["verified_by_owner"]:
                    cur = c.execute(
                        "INSERT INTO user_profile_facts(category, fact_key, statement, normalized_statement,"
                        " scope_project_id, status, confidence, source_name, evidence_sources_json, supersedes_id,"
                        " verified_by_owner, observed_at, created_at, updated_at)"
                        " VALUES (?, ?, ?, ?, ?, 'conflict', ?, ?, ?, ?, 0, ?, ?, ?)",
                        (
                            category, clean_key, clean_stmt, norm_stmt, scope_project_id, float(confidence),
                            source_name, json.dumps([ev_entry], ensure_ascii=False), key_match["id"],
                            obs_iso, now_iso, now_iso,
                        ),
                    )
                    self._touch_sync_report_tx(c, source_name, now_iso)
                    row = c.execute("SELECT * FROM user_profile_facts WHERE id = ?", (int(cur.lastrowid or 0),)).fetchone()
                    return {"status": "conflict", "fact": self._fact_dict(row), "existing_fact": self._fact_dict(key_match)}
                if obs_iso < key_match["observed_at"]:
                    cur = c.execute(
                        "INSERT INTO user_profile_facts(category, fact_key, statement, normalized_statement,"
                        " scope_project_id, status, confidence, source_name, evidence_sources_json, supersedes_id,"
                        " verified_by_owner, observed_at, created_at, updated_at)"
                        " VALUES (?, ?, ?, ?, ?, 'superseded', ?, ?, ?, NULL, 0, ?, ?, ?)",
                        (
                            category, clean_key, clean_stmt, norm_stmt, scope_project_id, float(confidence),
                            source_name, json.dumps([ev_entry], ensure_ascii=False), obs_iso, now_iso, now_iso,
                        ),
                    )
                    self._touch_sync_report_tx(c, source_name, now_iso)
                    row = c.execute("SELECT * FROM user_profile_facts WHERE id = ?", (int(cur.lastrowid or 0),)).fetchone()
                    return {
                        "status": "backfill_superseded",
                        "fact": self._fact_dict(row),
                        "active_fact": self._fact_dict(key_match),
                    }
                c.execute(
                    "UPDATE user_profile_facts SET status = 'superseded', updated_at = ? WHERE id = ?",
                    (now_iso, key_match["id"]),
                )
                supersedes_id = int(key_match["id"])
                result_status = "updated"
            else:
                supersedes_id = None
                result_status = "created"

            cur = c.execute(
                "INSERT INTO user_profile_facts(category, fact_key, statement, normalized_statement,"
                " scope_project_id, status, confidence, source_name, evidence_sources_json, supersedes_id,"
                " verified_by_owner, observed_at, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    category, clean_key, clean_stmt, norm_stmt, scope_project_id, float(confidence),
                    source_name, json.dumps([ev_entry], ensure_ascii=False), supersedes_id,
                    int(bool(is_owner)), obs_iso, now_iso, now_iso,
                ),
            )
            if not is_owner:
                self._touch_sync_report_tx(c, source_name, now_iso)
            row = c.execute("SELECT * FROM user_profile_facts WHERE id = ?", (int(cur.lastrowid or 0),)).fetchone()
            return {"status": result_status, "fact": self._fact_dict(row)}

    def get_profile_fact(self, fact_id: int) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM user_profile_facts WHERE id = ?", (fact_id,))
        return self._fact_dict(rows[0]) if rows else None

    def list_profile_facts(
        self,
        *,
        category: str | None = None,
        status: str | None = "active",
        scope_project_id: int | None = None,
        include_global: bool = True,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        where: list[str] = []
        params: list[Any] = []
        if status and status != "all":
            where.append("status = ?")
            params.append(status)
        if category:
            if category not in PROFILE_FACT_CATEGORIES:
                raise ValueError(f"category 只能是 {'、'.join(PROFILE_FACT_CATEGORIES)}")
            where.append("category = ?")
            params.append(category)
        if scope_project_id is not None:
            if include_global:
                where.append("(scope_project_id IS NULL OR scope_project_id = ?)")
                params.append(scope_project_id)
            else:
                where.append("scope_project_id = ?")
                params.append(scope_project_id)
        sql = (
            "SELECT * FROM user_profile_facts"
            + (" WHERE " + " AND ".join(where) if where else "")
            + " ORDER BY verified_by_owner DESC, observed_at DESC, id DESC LIMIT ?"
        )
        rows = self._query(sql, [*params, max(1, min(limit, 300))])
        return [self._fact_dict(r) for r in rows]

    def verify_profile_fact(self, fact_id: int, verified: bool, *, at: datetime | None = None) -> dict[str, Any]:
        now_iso = to_iso(at or utcnow())
        with self._tx() as c:
            row = c.execute("SELECT * FROM user_profile_facts WHERE id = ?", (fact_id,)).fetchone()
            if row is None:
                raise ValueError(f"没有找到画像条目 #{fact_id}")
            c.execute(
                "UPDATE user_profile_facts SET verified_by_owner = ?, updated_at = ? WHERE id = ?",
                (int(bool(verified)), now_iso, fact_id),
            )
            updated = c.execute("SELECT * FROM user_profile_facts WHERE id = ?", (fact_id,)).fetchone()
            return self._fact_dict(updated)

    def resolve_profile_conflict(self, conflict_id: int, action: str, *, at: datetime | None = None) -> dict[str, Any]:
        if action not in {"accept_incoming", "keep_existing"}:
            raise ValueError("action 只能是 accept_incoming 或 keep_existing")
        now_iso = to_iso(at or utcnow())
        with self._tx() as c:
            conflict = c.execute("SELECT * FROM user_profile_facts WHERE id = ?", (conflict_id,)).fetchone()
            if conflict is None or conflict["status"] != "conflict":
                raise ValueError(f"没有找到待解决的画像冲突 #{conflict_id}")
            target_id = conflict["supersedes_id"]
            if action == "keep_existing":
                c.execute(
                    "UPDATE user_profile_facts SET status = 'archived', updated_at = ? WHERE id = ?",
                    (now_iso, conflict_id),
                )
                return {"status": "kept_existing", "conflict_id": conflict_id}
            if target_id is not None:
                c.execute(
                    "UPDATE user_profile_facts SET status = 'superseded', updated_at = ? WHERE id = ?",
                    (now_iso, target_id),
                )
            c.execute(
                "UPDATE user_profile_facts SET status = 'active', verified_by_owner = 1, updated_at = ? WHERE id = ?",
                (now_iso, conflict_id),
            )
            updated = c.execute("SELECT * FROM user_profile_facts WHERE id = ?", (conflict_id,)).fetchone()
            return {"status": "accepted_incoming", "fact": self._fact_dict(updated)}

    def delete_profile_fact(self, fact_id: int) -> bool:
        with self._tx() as c:
            return c.execute("DELETE FROM user_profile_facts WHERE id = ?", (fact_id,)).rowcount > 0

    # ---- Agent 同步策略与状态 ----

    @staticmethod
    def _default_sync_config(token_name: str) -> dict[str, Any]:
        return {
            "token_name": token_name,
            "sync_on_turn": False,
            "sync_scheduled": False,
            "schedule_times": ["12:00", "18:00"],
            "sync_profile_auto": False,
            "custom_prompt_zh": None,
            "custom_prompt_en": None,
            "client_sync_state": "unconfigured",
            "schedule_confirmed_at": None,
            "last_report_at": None,
            "last_sync_cursor": "",
            "last_sync_note": "",
            "last_seen_policy_version": "",
            "applied_schedule_times": None,
            "applied_sync_scheduled": None,
            "initial_sync_completed_at": None,
            "initial_sync_scopes": [],
            "initial_history_backfill_completed_at": None,
            "history_backfill_days": DEFAULT_HISTORY_BACKFILL_DAYS,
            "updated_at": None,
        }

    def get_sync_config(self, token_name: str) -> dict[str, Any]:
        rows = self._query("SELECT * FROM agent_sync_configs WHERE token_name = ?", (token_name,))
        cfg = self._sync_dict(rows[0]) if rows else self._default_sync_config(token_name)
        # WP8:把全局上下文整理规则签名并入策略版本计算(规则变化 → policy_version 变化)。
        cfg["context_rules_signature"] = self.get_context_rules_signature()
        return cfg

    def get_context_rules_signature(self) -> str:
        rows = self._query("SELECT value FROM app_kv WHERE key = 'context_rules_signature'")
        return str(rows[0]["value"]) if rows and rows[0]["value"] else ""

    def set_context_rules_signature(self, signature: str) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT INTO app_kv(key, value, updated_at) VALUES ('context_rules_signature', ?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (str(signature)[:64], to_iso(utcnow())),
            )

    def list_sync_configs(self) -> dict[str, dict[str, Any]]:
        rows = self._query("SELECT * FROM agent_sync_configs")
        return {r["token_name"]: self._sync_dict(r) for r in rows}

    def upsert_sync_config(
        self,
        token_name: str,
        *,
        sync_on_turn: bool | None = None,
        sync_scheduled: bool | None = None,
        schedule_times: list[str] | None = None,
        sync_profile_auto: bool | None = None,
        history_backfill_days: int | None = None,
        custom_prompt_zh: str | None = None,
        custom_prompt_en: str | None = None,
        client_sync_state: str | None = None,
        at: datetime | None = None,
        _connection: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        now_iso = to_iso(at or utcnow())
        if client_sync_state is not None and client_sync_state not in SYNC_STATES:
            raise ValueError(f"client_sync_state 只能是 {'、'.join(SYNC_STATES)}")
        with (nullcontext(_connection) if _connection is not None else self._tx()) as c:
            cur = c.execute("SELECT * FROM agent_sync_configs WHERE token_name = ?", (token_name,)).fetchone()
            base = self._sync_dict(cur) if cur else self._default_sync_config(token_name)
            next_on_turn = base["sync_on_turn"] if sync_on_turn is None else bool(sync_on_turn)
            next_scheduled = base["sync_scheduled"] if sync_scheduled is None else bool(sync_scheduled)
            next_profile = base["sync_profile_auto"] if sync_profile_auto is None else bool(sync_profile_auto)
            next_backfill_days = base["history_backfill_days"] if history_backfill_days is None else history_backfill_days
            next_times = base["schedule_times"]
            if schedule_times is not None:
                clean_times = [str(t).strip()[:10] for t in schedule_times if str(t).strip()]
                next_times = clean_times or ["12:00", "18:00"]
            next_zh = base["custom_prompt_zh"] if custom_prompt_zh is None else (custom_prompt_zh.strip() or None)
            next_en = base["custom_prompt_en"] if custom_prompt_en is None else (custom_prompt_en.strip() or None)
            if client_sync_state is not None:
                next_state = client_sync_state
            elif next_on_turn or next_scheduled or next_profile:
                next_state = "awaiting_client" if base["client_sync_state"] == "unconfigured" else base["client_sync_state"]
            else:
                next_state = "unconfigured"
            c.execute(
                "INSERT INTO agent_sync_configs(token_name, sync_on_turn, sync_scheduled, schedule_times_json,"
                " sync_profile_auto, custom_prompt_zh, custom_prompt_en, client_sync_state,"
                " schedule_confirmed_at, last_report_at, last_sync_cursor, last_sync_note, updated_at, history_backfill_days)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(token_name) DO UPDATE SET"
                " sync_on_turn=excluded.sync_on_turn, sync_scheduled=excluded.sync_scheduled,"
                " schedule_times_json=excluded.schedule_times_json, sync_profile_auto=excluded.sync_profile_auto,"
                " custom_prompt_zh=excluded.custom_prompt_zh, custom_prompt_en=excluded.custom_prompt_en,"
                " client_sync_state=excluded.client_sync_state, updated_at=excluded.updated_at,"
                " initial_history_backfill_completed_at=CASE WHEN history_backfill_days != excluded.history_backfill_days"
                " THEN NULL ELSE initial_history_backfill_completed_at END,"
                " history_backfill_days=excluded.history_backfill_days",
                (
                    token_name,
                    int(next_on_turn),
                    int(next_scheduled),
                    json.dumps(next_times, ensure_ascii=False),
                    int(next_profile),
                    next_zh,
                    next_en,
                    next_state,
                    base["schedule_confirmed_at"],
                    base["last_report_at"],
                    base["last_sync_cursor"],
                    base["last_sync_note"],
                    now_iso,
                    next_backfill_days,
                ),
            )
            row = c.execute("SELECT * FROM agent_sync_configs WHERE token_name = ?", (token_name,)).fetchone()
            return self._sync_dict(row)

    def get_global_instructions(self) -> dict[str, Any]:
        rows = self._query(
            "SELECT key, value, updated_at FROM app_kv"
            " WHERE key IN ('global_agent_instructions_zh', 'global_agent_instructions_en')"
        )
        by_key = {r["key"]: r for r in rows}
        zh_row = by_key.get("global_agent_instructions_zh")
        en_row = by_key.get("global_agent_instructions_en")
        times = [r["updated_at"] for r in (zh_row, en_row) if r is not None and r["updated_at"]]
        return {
            "zh": str(zh_row["value"]) if zh_row is not None else "",
            "en": str(en_row["value"]) if en_row is not None else "",
            "updated_at": max(times) if times else None,
        }

    def set_global_instructions(
        self, *, zh: str | None = None, en: str | None = None, at: datetime | None = None,
    ) -> dict[str, Any]:
        now_iso = to_iso(at or utcnow())
        with self._tx() as c:
            for col_key, val in (("global_agent_instructions_zh", zh), ("global_agent_instructions_en", en)):
                if val is None:
                    continue
                c.execute(
                    "INSERT INTO app_kv(key, value, updated_at) VALUES (?, ?, ?)"
                    " ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (col_key, val.strip(), now_iso),
                )
        return self.get_global_instructions()

    def mark_policy_seen(self, token_name: str, policy_version: str, *, at: datetime | None = None) -> None:
        now_iso = to_iso(at or utcnow())
        clean_ver = (policy_version or "").strip()[:32]
        if not clean_ver:
            return
        with self._tx() as c:
            cur = c.execute("SELECT last_seen_policy_version FROM agent_sync_configs WHERE token_name = ?", (token_name,)).fetchone()
            if cur is not None and cur["last_seen_policy_version"] == clean_ver:
                return
            c.execute(
                "INSERT INTO agent_sync_configs(token_name, last_seen_policy_version, updated_at)"
                " VALUES (?, ?, ?)"
                " ON CONFLICT(token_name) DO UPDATE SET last_seen_policy_version=excluded.last_seen_policy_version",
                (token_name, clean_ver, now_iso),
            )

    def ack_initial_history_backfill(self, token_name: str, *, at: datetime) -> dict[str, Any]:
        now = to_iso(at)
        with self._tx() as c:
            c.execute(
                "INSERT INTO agent_sync_configs(token_name, initial_history_backfill_completed_at, updated_at)"
                " VALUES (?, ?, ?) ON CONFLICT(token_name) DO UPDATE SET"
                " initial_history_backfill_completed_at = excluded.initial_history_backfill_completed_at,"
                " updated_at = excluded.updated_at"
                " WHERE agent_sync_configs.initial_history_backfill_completed_at IS NULL",
                (token_name, now, now),
            )
            row = c.execute("SELECT * FROM agent_sync_configs WHERE token_name = ?", (token_name,)).fetchone()
            return self._sync_dict(row)

    def ack_schedule_disabled(self, token_name: str, *, at: datetime) -> dict[str, Any] | None:
        """Confirm cleanup of a previously applied schedule, including a retried confirmation."""
        with self._tx() as c:
            row = c.execute("SELECT * FROM agent_sync_configs WHERE token_name = ?", (token_name,)).fetchone()
            cfg = self._sync_dict(row) if row else None
            if cfg is None or cfg["applied_sync_scheduled"] is None:
                return None
            if cfg["applied_sync_scheduled"]:
                c.execute(
                    "UPDATE agent_sync_configs SET schedule_confirmed_at = NULL, applied_sync_scheduled = 0,"
                    " applied_schedule_times_json = NULL, updated_at = ? WHERE token_name = ?",
                    (to_iso(at), token_name),
                )
                row = c.execute("SELECT * FROM agent_sync_configs WHERE token_name = ?", (token_name,)).fetchone()
                return self._sync_dict(row)
            return cfg

    def ack_sync_status(
        self,
        token_name: str,
        *,
        mode: str = "",
        schedule_confirmed: bool | None = None,
        applied_schedule_times: list[str] | None = None,
        initial_sync_completed: bool | None = None,
        initial_sync_scopes: list[str] | None = None,
        cursor: str | None = None,
        note: str = "",
        state: str = "",
        at: datetime | None = None,
    ) -> dict[str, Any]:
        now_iso = to_iso(at or utcnow())
        if state and state not in SYNC_STATES:
            raise ValueError(f"state 只能是 {'、'.join(SYNC_STATES)}")
        clean_mode = (mode or "").strip().lower()
        init_flag = initial_sync_completed
        if init_flag is None and clean_mode in {"initial_full", "initial_full_sync", "full"}:
            init_flag = True
        with self._tx() as c:
            cur = c.execute("SELECT * FROM agent_sync_configs WHERE token_name = ?", (token_name,)).fetchone()
            base = self._sync_dict(cur) if cur else self._default_sync_config(token_name)
            if schedule_confirmed is True:
                sched_at = now_iso
                applied_sched_val: int | None = 1
                clean_applied = (
                    [str(t).strip()[:10] for t in applied_schedule_times if str(t).strip()]
                    if applied_schedule_times is not None
                    else list(base["schedule_times"])
                )
                applied_times_json: str | None = json.dumps(clean_applied, ensure_ascii=False)
            elif schedule_confirmed is False:
                sched_at = None
                applied_sched_val = 0
                applied_times_json = None
            else:
                sched_at = base["schedule_confirmed_at"]
                applied_sched_val = (
                    None if base["applied_sync_scheduled"] is None else int(base["applied_sync_scheduled"])
                )
                applied_times_json = (
                    json.dumps(base["applied_schedule_times"], ensure_ascii=False)
                    if base["applied_schedule_times"] is not None
                    else None
                )
            if init_flag is True:
                init_at: str | None = now_iso
                clean_init_scopes = sorted({str(s).strip() for s in (initial_sync_scopes or base["initial_sync_scopes"]) if str(s).strip()})
                init_scopes_json: str | None = json.dumps(clean_init_scopes, ensure_ascii=False)
            elif init_flag is False:
                init_at = None
                init_scopes_json = None
            else:
                init_at = base["initial_sync_completed_at"]
                init_scopes_json = (
                    json.dumps(base["initial_sync_scopes"], ensure_ascii=False)
                    if base["initial_sync_completed_at"]
                    else None
                )
            next_state = state or (
                "active"
                if (schedule_confirmed is not None or init_flag is not None or cursor is not None or mode)
                else base["client_sync_state"]
            )
            if next_state == "unconfigured":
                next_state = "active"
            if cursor is not None:
                next_cursor = str(cursor)[:200]
            elif init_flag is True and not base["last_sync_cursor"]:
                next_cursor = now_iso
            else:
                next_cursor = base["last_sync_cursor"]
            next_note = (note or "").strip()[:300] or base["last_sync_note"]
            c.execute(
                "INSERT INTO agent_sync_configs(token_name, sync_on_turn, sync_scheduled, schedule_times_json,"
                " sync_profile_auto, custom_prompt_zh, custom_prompt_en, client_sync_state,"
                " schedule_confirmed_at, last_report_at, last_sync_cursor, last_sync_note,"
                " applied_schedule_times_json, applied_sync_scheduled,"
                " initial_sync_completed_at, initial_sync_scopes_json, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(token_name) DO UPDATE SET"
                " client_sync_state=excluded.client_sync_state, schedule_confirmed_at=excluded.schedule_confirmed_at,"
                " last_sync_cursor=excluded.last_sync_cursor, last_sync_note=excluded.last_sync_note,"
                " applied_schedule_times_json=excluded.applied_schedule_times_json,"
                " applied_sync_scheduled=excluded.applied_sync_scheduled,"
                " initial_sync_completed_at=excluded.initial_sync_completed_at,"
                " initial_sync_scopes_json=excluded.initial_sync_scopes_json,"
                " updated_at=excluded.updated_at",
                (
                    token_name,
                    int(base["sync_on_turn"]),
                    int(base["sync_scheduled"]),
                    json.dumps(base["schedule_times"], ensure_ascii=False),
                    int(base["sync_profile_auto"]),
                    base["custom_prompt_zh"],
                    base["custom_prompt_en"],
                    next_state,
                    sched_at,
                    base["last_report_at"],
                    next_cursor,
                    next_note,
                    applied_times_json,
                    applied_sched_val,
                    init_at,
                    init_scopes_json,
                    now_iso,
                ),
            )
            if init_flag is True:
                token = c.execute("SELECT scopes FROM tokens WHERE name=?", (token_name,)).fetchone()
                if token and "sync:initial" in token[0].split(","):
                    remaining = sorted(set(token[0].split(",")) - {"sync:initial"})
                    c.execute("UPDATE tokens SET scopes=? WHERE name=?", (",".join(remaining), token_name))
            row = c.execute("SELECT * FROM agent_sync_configs WHERE token_name = ?", (token_name,)).fetchone()
            return self._sync_dict(row)


def check_fts_support(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("CREATE VIRTUAL TABLE temp.locket_probe USING fts5(x, tokenize='trigram')")
        conn.execute("DROP TABLE temp.locket_probe")
    except db_crypto.OPERATIONAL_ERRORS as err:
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


class OAuthError(Exception):
    """RFC 6749 OAuth 错误。"""

    def __init__(self, error: str, description: str, status: int = 400) -> None:
        super().__init__(description)
        self.error = error
        self.description = description
        self.status = status


def normalize_oauth_resource(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    if not parsed.scheme or not parsed.netloc:
        return raw.rstrip("/")
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    if scheme == "https" and netloc.endswith(":443") and not netloc.startswith("["):
        netloc = netloc[:-4]
    elif scheme == "http" and netloc.endswith(":80") and not netloc.startswith("["):
        netloc = netloc[:-3]
    elif scheme == "https" and netloc.endswith("]:443"):
        netloc = netloc[:-4]
    elif scheme == "http" and netloc.endswith("]:80"):
        netloc = netloc[:-3]
    path = parsed.path.rstrip("/")
    return urlunparse(parsed._replace(scheme=scheme, netloc=netloc, path=path))


def oauth_resource_matches(expected: str, provided: str) -> bool:
    exp = normalize_oauth_resource(expected)
    prov = normalize_oauth_resource(provided)
    if not exp or not prov:
        return True
    if exp == prov:
        return True
    if exp.endswith("/mcp") and prov == exp[: -len("/mcp")]:
        return True
    if prov.endswith("/mcp") and exp == prov[: -len("/mcp")]:
        return True
    return False


def _verify_pkce_s256(verifier: str, challenge: str) -> bool:
    if not re.fullmatch(r"[A-Za-z0-9\-._~]{43,128}", verifier):
        return False
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    computed = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return secrets.compare_digest(computed, challenge)


def new_access_token() -> str:
    return "lk_" + secrets.token_urlsafe(32)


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
    clean_terms = [t for t in terms if "\x00" not in t]
    if len(clean_terms) != len(terms):
        return "0", []
    if all(len(t) >= MIN_FTS_QUERY for t in clean_terms):
        expr = " AND ".join('"' + t.replace('"', '""') + '"' for t in clean_terms)
        return f"{alias}.id IN (SELECT rowid FROM {fts} WHERE {fts} MATCH ?)", [expr]
    likes = " AND ".join(f"{alias}.text LIKE ? ESCAPE '\\'" for _ in clean_terms)
    return f"({likes})", [f"%{_escape_like(t)}%" for t in clean_terms]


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


def _rewrite_project_topic_tx(
    c: sqlite3.Connection, merge_id: int, memory_id: int, source_name: str, target_name: str,
) -> None:
    source = normalize_tags({"topic": [source_name]})
    target = normalize_tags({"topic": [target_name]})
    if not source or not target:
        return
    source_topic, target_topic = source[0][1], target[0][1]
    if source_topic.casefold() == target_topic.casefold():
        return
    removed = c.execute(
        "DELETE FROM memory_tags WHERE memory_id = ? AND type = 'topic' AND value = ? RETURNING value",
        (memory_id, source_topic),
    ).fetchone()
    if removed is None:
        return
    added = c.execute(
        "INSERT OR IGNORE INTO memory_tags(memory_id, type, value) VALUES (?, 'topic', ?)",
        (memory_id, target_topic),
    ).rowcount
    c.execute(
        "INSERT INTO project_topic_rewrites(merge_id, memory_id, source_topic, target_topic, added_target)"
        " VALUES (?, ?, ?, ?, ?)",
        (merge_id, memory_id, removed[0], target_topic, added),
    )


def _apply_project_topic_chain_tx(c: sqlite3.Connection, memory_id: int, project_id: int) -> None:
    while merge := c.execute(
        "SELECT m.id, m.target_id, src.name AS source_topic, dst.name AS target_topic FROM project_merges m"
        " JOIN work_projects src ON src.id = m.source_id JOIN work_projects dst ON dst.id = m.target_id"
        " WHERE m.source_id = ? AND m.undone_at IS NULL", (project_id,),
    ).fetchone():
        _rewrite_project_topic_tx(c, merge["id"], memory_id, merge["source_topic"], merge["target_topic"])
        project_id = merge["target_id"]


def _undo_project_topics_tx(c: sqlite3.Connection, merge_id: int) -> None:
    rewrites = c.execute("SELECT * FROM project_topic_rewrites WHERE merge_id = ?", (merge_id,)).fetchall()
    for row in rewrites:
        tag = (row["memory_id"], row["target_topic"])
        if not c.execute("SELECT 1 FROM memory_tags WHERE memory_id = ? AND type = 'topic' AND value = ?", tag).fetchone():
            continue  # A user may have removed this tag while projects were merged.
        if row["added_target"]:
            c.execute("DELETE FROM memory_tags WHERE memory_id = ? AND type = 'topic' AND value = ?", tag)
        c.execute(
            "INSERT OR IGNORE INTO memory_tags(memory_id, type, value) VALUES (?, 'topic', ?)",
            (row["memory_id"], row["source_topic"]),
        )
    c.execute("DELETE FROM project_topic_rewrites WHERE merge_id = ?", (merge_id,))


MIGRATE_V15_TO_V16 = """
BEGIN;
CREATE TABLE IF NOT EXISTS desktop_pairing_links (
    hash TEXT PRIMARY KEY,
    expires_at TEXT NOT NULL,
    platform TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    base TEXT NOT NULL,
    via TEXT NOT NULL,
    console INTEGER NOT NULL DEFAULT 0,
    created_by TEXT NOT NULL DEFAULT ''
);
COMMIT;
"""

MIGRATE_V16_TO_V17 = """
BEGIN;
CREATE TABLE IF NOT EXISTS pending_voiceprints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    audio_id INTEGER NOT NULL UNIQUE REFERENCES audio(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    device_kind TEXT NOT NULL DEFAULT '',
    vector BLOB,
    dim INTEGER NOT NULL DEFAULT 0,
    model TEXT NOT NULL DEFAULT '',
    duration_s REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'confirmed', 'dismissed')),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS pending_voiceprints_status ON pending_voiceprints(status, created_at);
COMMIT;
"""


def _migrate_v22_to_v23(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(ctx_materials)")}
    if columns and "reported_items" not in columns:
        conn.execute("ALTER TABLE ctx_materials ADD COLUMN reported_items TEXT NOT NULL DEFAULT '[]'")


def _migrate_v23_to_v24(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(agent_sync_configs)")}
    if not columns:
        return
    if "initial_history_backfill_completed_at" not in columns:
        conn.execute("ALTER TABLE agent_sync_configs ADD COLUMN initial_history_backfill_completed_at TEXT")
    # Preserve old full-sync acknowledgements that included a write-side backfill.
    conn.execute(
        "UPDATE agent_sync_configs SET initial_history_backfill_completed_at = initial_sync_completed_at"
        " WHERE initial_history_backfill_completed_at IS NULL AND initial_sync_completed_at IS NOT NULL"
        " AND (initial_sync_scopes_json IS NULL OR EXISTS ("
        " SELECT 1 FROM json_each(initial_sync_scopes_json)"
        " WHERE value IN ('work:write', 'memory:write', 'profile:write', 'commitments:write')))"
    )


def _migrate_v28_to_v29(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(journal_hidden_items)")}
    if columns and "label" not in columns:
        conn.execute("ALTER TABLE journal_hidden_items ADD COLUMN label TEXT NOT NULL DEFAULT ''")


def _migrate_v29_to_v30(conn: sqlite3.Connection) -> None:
    from .context.project_reports import repair_project_links

    conn.execute("BEGIN IMMEDIATE")
    try:
        repair_project_links(conn)
        conn.execute("PRAGMA user_version = 30")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def _migrate_v26_to_v27(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(ctx_agent_report_summaries)")}
    if columns and "is_conversation" not in columns:
        conn.execute("ALTER TABLE ctx_agent_report_summaries ADD COLUMN is_conversation INTEGER NOT NULL DEFAULT 0")


def _migrate_v24_to_v25(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(agent_sync_configs)")}
    if not columns:
        return
    if "history_backfill_days" not in columns:
        conn.execute(
            "ALTER TABLE agent_sync_configs ADD COLUMN history_backfill_days"
            f" INTEGER NOT NULL DEFAULT {DEFAULT_HISTORY_BACKFILL_DAYS}"
        )
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'ctx_materials'").fetchone():
        conn.execute(
            "WITH reports AS (SELECT token_name, MAX(received_at) AS last_report_at FROM ctx_materials"
            " WHERE source_type = 'agent' GROUP BY token_name)"
            " UPDATE agent_sync_configs AS config SET last_report_at = reports.last_report_at FROM reports"
            " WHERE config.token_name = reports.token_name"
            " AND (config.last_report_at IS NULL OR config.last_report_at < reports.last_report_at)"
        )


def _migrate_v21_to_v22(conn: sqlite3.Connection) -> None:
    """P4-WP11:允许 state='merged'、新增 duplicate_of 与合并候选表。旧表需重建以满足 CHECK 约束。"""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'ctx_facts'").fetchone()
    cols = {r[1] for r in conn.execute("PRAGMA table_info(ctx_facts)")}
    if cols and ("merged" not in (row[0] if row else "") or "duplicate_of" not in cols):
        dup_expr = "duplicate_of" if "duplicate_of" in cols else "NULL"
        conn.executescript(
            "CREATE TABLE ctx_facts_v22 ("
            " id INTEGER PRIMARY KEY,"
            " type TEXT NOT NULL,"
            " category TEXT NOT NULL,"
            " statement TEXT NOT NULL,"
            " topic_key TEXT NOT NULL DEFAULT '',"
            " event_at TEXT NOT NULL,"
            " due_at TEXT,"
            " received_at TEXT NOT NULL,"
            " organized_at TEXT,"
            " state TEXT NOT NULL DEFAULT 'proposed'"
            "   CHECK (state IN ('proposed','confirmed','done','cancelled','superseded','disputed','retracted','merged')),"
            " origin TEXT NOT NULL,"
            " sensitivity TEXT NOT NULL DEFAULT 'normal' CHECK (sensitivity IN ('normal','sensitive')),"
            " supersedes INTEGER REFERENCES ctx_facts(id),"
            " conflict_of INTEGER REFERENCES ctx_facts(id),"
            " duplicate_of INTEGER REFERENCES ctx_facts(id),"
            " owner_token TEXT NOT NULL DEFAULT '',"
            " source_client TEXT NOT NULL DEFAULT '',"
            " updated_at TEXT NOT NULL"
            ");"
            "INSERT INTO ctx_facts_v22( id, type, category, statement, topic_key, event_at, due_at, received_at,"
            " organized_at, state, origin, sensitivity, supersedes, conflict_of, duplicate_of, owner_token,"
            " source_client, updated_at)"
            f" SELECT id, type, category, statement, topic_key, event_at, due_at, received_at, organized_at, state,"
            f" origin, sensitivity, supersedes, conflict_of, {dup_expr}, owner_token, source_client, updated_at"
            " FROM ctx_facts;"
            "DROP TABLE ctx_facts;"
            "ALTER TABLE ctx_facts_v22 RENAME TO ctx_facts;"
            "CREATE INDEX IF NOT EXISTS ctx_facts_state ON ctx_facts(state, event_at);"
            "CREATE INDEX IF NOT EXISTS ctx_facts_topic ON ctx_facts(topic_key);"
        )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS ctx_merge_candidates ("
        " id INTEGER PRIMARY KEY,"
        " category TEXT NOT NULL DEFAULT '',"
        " fact_a_id INTEGER NOT NULL REFERENCES ctx_facts(id) ON DELETE CASCADE,"
        " fact_b_id INTEGER NOT NULL REFERENCES ctx_facts(id) ON DELETE CASCADE,"
        " similarity REAL NOT NULL DEFAULT 0,"
        " status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','confirmed','rejected')),"
        " canonical_fact_id INTEGER,"
        " created_at TEXT NOT NULL,"
        " decided_at TEXT,"
        " decided_by TEXT NOT NULL DEFAULT '',"
        " note TEXT NOT NULL DEFAULT ''"
        ")"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS ctx_merge_candidates_status ON ctx_merge_candidates(status, id)")


def _migrate_v20_to_v21(conn: sqlite3.Connection) -> None:
    """统一入库与 S1 隔离所需的新列;已存在则跳过,旧数据不重建。"""
    def _add(table: str, column: str, spec: str) -> None:
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if cols and column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {spec}")

    _add("tokens", "secret", "TEXT")
    _add("ctx_materials", "granted_scopes", "TEXT NOT NULL DEFAULT '[]'")
    _add("ctx_evidence", "snippet", "TEXT NOT NULL DEFAULT ''")
    _add("ctx_facts", "conflict_of", "INTEGER REFERENCES ctx_facts(id)")


def _migrate_v19_to_v20(conn: sqlite3.Connection) -> None:
    """ctx_changes 增加可见性与内容快照列,使已删除事实仍保留审计变更与权限隔离。"""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(ctx_changes)")}
    if not cols:
        return
    for col, spec in (
        ("category", "TEXT NOT NULL DEFAULT ''"),
        ("sensitivity", "TEXT NOT NULL DEFAULT 'normal'"),
        ("fact_type", "TEXT NOT NULL DEFAULT ''"),
        ("statement", "TEXT NOT NULL DEFAULT ''"),
    ):
        if col not in cols:
            conn.execute(f"ALTER TABLE ctx_changes ADD COLUMN {col} {spec}")
    conn.execute(
        "UPDATE ctx_changes"
        " SET category = COALESCE((SELECT category FROM ctx_facts WHERE id = ctx_changes.fact_id), category),"
        "     sensitivity = COALESCE((SELECT sensitivity FROM ctx_facts WHERE id = ctx_changes.fact_id), sensitivity),"
        "     fact_type = COALESCE((SELECT type FROM ctx_facts WHERE id = ctx_changes.fact_id), fact_type),"
        "     statement = COALESCE((SELECT statement FROM ctx_facts WHERE id = ctx_changes.fact_id), statement)"
        " WHERE fact_type = '' OR category = ''"
    )


def _migrate_v18_to_v19(conn: sqlite3.Connection) -> None:
    """新建跨 Agent 上下文表 (ctx_*); 保留原有设置、令牌、声纹与业务表。"""
    conn.executescript(CONTEXT_SCHEMA)


def _migrate_v17_to_v18(conn: sqlite3.Connection) -> None:
    """给录音上传回执加写入时间,便于按保留期清理;已有回执从迁移时刻起算。"""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(recording_receipts)")}
    if not columns or "created_at" in columns:
        return
    conn.execute("ALTER TABLE recording_receipts ADD COLUMN created_at TEXT NOT NULL DEFAULT ''")
    conn.execute("UPDATE recording_receipts SET created_at = ?", (to_iso(utcnow()),))


def _migrate_v14_to_v15(conn: sqlite3.Connection) -> None:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'project_merges'").fetchone():
        return  # Databases older than v14 have no merge history to replay.
    conn.execute("BEGIN IMMEDIATE")
    with conn:
        for statement in PROJECT_TOPIC_REWRITES_SQL.split(";"):
            if statement.strip():
                conn.execute(statement)
        updates = conn.execute(
            "SELECT DISTINCT u.memory_id, u.origin_project_id FROM work_updates u JOIN project_merges m"
            " ON m.source_id = u.origin_project_id AND m.undone_at IS NULL WHERE u.memory_id IS NOT NULL",
        ).fetchall()
        for update in updates:
            _apply_project_topic_chain_tx(conn, update["memory_id"], update["origin_project_id"])


def _migrate_v13_to_v14(conn: sqlite3.Connection) -> None:
    for table, column, spec in (
        ("work_projects", "display_name", "TEXT NOT NULL DEFAULT ''"),
        ("work_updates", "origin_project_id", "INTEGER REFERENCES work_projects(id) ON DELETE SET NULL"),
        ("user_profile_facts", "origin_project_id", "INTEGER REFERENCES work_projects(id) ON DELETE SET NULL"),
    ):
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if columns and column not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {spec}")


def _migrate_v12_to_v13(conn: sqlite3.Connection) -> None:
    """为 Agent 同步策略新增首次全量同步完成时间与授权同步范围追踪字段。"""
    with conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(agent_sync_configs)")}
        if cols:
            for col, spec in (
                ("initial_sync_completed_at", "TEXT"),
                ("initial_sync_scopes_json", "TEXT"),
            ):
                if col not in cols:
                    conn.execute(f"ALTER TABLE agent_sync_configs ADD COLUMN {col} {spec}")


def _migrate_v11_to_v12(conn: sqlite3.Connection) -> None:
    """新增全局 Agent 指令 KV 表与客户端策略版本/已应用定时状态追踪字段。"""
    with conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS app_kv ("
            " key TEXT PRIMARY KEY,"
            " value TEXT NOT NULL DEFAULT '',"
            " updated_at TEXT NOT NULL"
            ")"
        )
        cols = {row[1] for row in conn.execute("PRAGMA table_info(agent_sync_configs)")}
        if cols:
            for col, spec in (
                ("last_seen_policy_version", "TEXT NOT NULL DEFAULT ''"),
                ("applied_schedule_times_json", "TEXT"),
                ("applied_sync_scheduled", "INTEGER"),
            ):
                if col not in cols:
                    conn.execute(f"ALTER TABLE agent_sync_configs ADD COLUMN {col} {spec}")


def _migrate_v10_to_v11(conn: sqlite3.Connection) -> None:
    """新增跨客户端共享项目、工作进展、结构化用户画像、Agent 同步策略与合并建议表。"""
    with conn:
        for stmt in V11_TABLES_SQL.split(";"):
            sql = stmt.strip()
            if sql:
                conn.execute(sql)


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
