"""SQLite 存储:来源、录音、转写分段、记忆、令牌、运行状态。

一个 Store 持有一个连接,用锁串行化访问,可以在多个线程里使用。
另一个进程(例如 stdio 模式的 MCP)可以同时打开同一个文件,WAL 模式保证一写多读。
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .timeutil import from_iso, to_iso, utcnow

SCHEMA_VERSION = 1
SCOPES = frozenset({"read", "write"})
SOURCE_KINDS = ("device", "mic", "file", "agent", "system")
MEMORY_KINDS = ("summary", "observation", "profile")
MIN_FTS_QUERY = 3  # trigram 分词器至少需要 3 个字符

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
    keep INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS audio_started ON audio(started_at);
CREATE TABLE IF NOT EXISTS segments (
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id),
    audio_id INTEGER REFERENCES audio(id) ON DELETE SET NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    language TEXT,
    text TEXT NOT NULL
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
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id),
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN {MEMORY_KINDS}),
    text TEXT NOT NULL,
    covers_from TEXT,
    covers_to TEXT,
    confidence REAL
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
CREATE TABLE IF NOT EXISTS tokens (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    hash TEXT NOT NULL UNIQUE,
    scopes TEXT NOT NULL,
    created_at TEXT NOT NULL,
    revoked_at TEXT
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

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass(frozen=True)
class Segment:
    id: int
    source: str
    started_at: str
    ended_at: str
    language: str | None
    text: str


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


@dataclass(frozen=True)
class Job:
    name: str
    last_run_at: str | None
    cursor: str | None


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
        self._conn.executescript(SCHEMA)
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

    def add_audio(self, source_id: int, filename: str, started_at: datetime, duration_s: float) -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO audio(source_id, path, started_at, duration_s) VALUES (?, ?, ?, ?)",
                (source_id, filename, to_iso(started_at), duration_s),
            )
            return int(cur.lastrowid or 0)

    def add_segment(
        self,
        source_id: int,
        audio_id: int | None,
        started_at: datetime,
        ended_at: datetime,
        language: str | None,
        text: str,
    ) -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO segments(source_id, audio_id, started_at, ended_at, language, text)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (source_id, audio_id, to_iso(started_at), to_iso(ended_at), language, text),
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
    ) -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO memories(source_id, created_at, kind, text, covers_from, covers_to, confidence)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    source_id,
                    to_iso(created_at or utcnow()),
                    kind,
                    text,
                    to_iso(covers_from) if covers_from else None,
                    to_iso(covers_to) if covers_to else None,
                    confidence,
                ),
            )
            return int(cur.lastrowid or 0)

    # ---- 读取 ----

    def search(
        self,
        query: str,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 10,
    ) -> list[MemoryItem]:
        terms = query.split()
        if not terms:
            return []
        items = self._search_segments(terms, since, until, limit) + self._search_memories(terms, since, until, limit)
        items.sort(key=lambda i: i.at, reverse=True)
        return items[:limit]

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
    ) -> list[MemoryItem]:
        where, params = _time_filter(MEMORY_AT, since, until)
        if kinds:
            where.append(f"m.kind IN ({','.join('?' * len(kinds))})")
            params.extend(kinds)
        items = self._memories_where(" AND ".join(where) or "1", params, limit, newest_first=True)
        return items

    def segments_after(self, last_id: int, limit: int = 500) -> list[Segment]:
        rows = self._query(
            "SELECT s.id, src.name, s.started_at, s.ended_at, s.language, s.text"
            " FROM segments s JOIN sources src ON src.id = s.source_id"
            " WHERE s.id > ? ORDER BY s.id LIMIT ?",
            (last_id, limit),
        )
        return [Segment(r[0], r[1], r[2], r[3], r[4], r[5]) for r in rows]

    def _search_segments(
        self, terms: list[str], since: datetime | None, until: datetime | None, limit: int
    ) -> list[MemoryItem]:
        where, params = _time_filter("s.started_at", since, until)
        match_sql, match_params = _match_clause("s", "segments_fts", terms)
        return self._segments_where(" AND ".join([match_sql, *where]), match_params + params, limit, newest_first=True)

    def _search_memories(
        self, terms: list[str], since: datetime | None, until: datetime | None, limit: int
    ) -> list[MemoryItem]:
        where, params = _time_filter(MEMORY_AT, since, until)
        match_sql, match_params = _match_clause("m", "memories_fts", terms)
        return self._memories_where(" AND ".join([match_sql, *where]), match_params + params, limit, newest_first=True)

    def _segments_where(
        self, where: str, params: list[Any], limit: int, newest_first: bool = False
    ) -> list[MemoryItem]:
        order = "DESC" if newest_first else "ASC"
        rows = self._query(
            "SELECT s.id, s.text, s.started_at, s.ended_at, s.language, src.name, src.kind"
            " FROM segments s JOIN sources src ON src.id = s.source_id"
            f" WHERE {where} ORDER BY s.started_at {order} LIMIT ?",
            [*params, limit],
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
            )
            for r in rows
        ]

    def _memories_where(
        self, where: str, params: list[Any], limit: int, newest_first: bool = False
    ) -> list[MemoryItem]:
        order = "DESC" if newest_first else "ASC"
        rows = self._query(
            f"SELECT m.id, m.kind, m.text, {MEMORY_AT} AS at, m.covers_to, m.confidence, src.name, src.kind AS skind"
            " FROM memories m JOIN sources src ON src.id = m.source_id"
            f" WHERE {where} ORDER BY at {order}, m.id {order} LIMIT ?",
            [*params, limit],
        )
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
            )
            for r in rows
        ]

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

    # ---- 删除 ----

    def delete(self, ids: list[str]) -> dict[str, int]:
        """按条目删除。删除转写分段时一并删除对应录音。"""
        seg_ids, mem_ids = _split_ids(ids)
        with self._tx() as c:
            audio = _audio_of_segments(c, seg_ids)
            segs = _delete_ids(c, "segments", seg_ids)
            mems = _delete_ids(c, "memories", mem_ids)
            self._delete_audio_rows(c, [a for a, _ in audio])
        for _, path in audio:
            self._unlink(path)
        return {"segments": segs, "memories": mems}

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

    # ---- 令牌 ----

    def add_token(self, name: str, scopes: Iterable[str]) -> str:
        """创建令牌,返回明文。明文只在这里出现一次,数据库只存哈希。"""
        scope_set = set(scopes)
        if not scope_set or not scope_set <= SCOPES:
            raise ValueError(f"范围只能是 {sorted(SCOPES)} 的组合")
        token = "lk_" + secrets.token_urlsafe(32)
        try:
            with self._tx() as c:
                c.execute(
                    "INSERT INTO tokens(name, hash, scopes, created_at) VALUES (?, ?, ?, ?)",
                    (name, _hash_token(token), ",".join(sorted(scope_set)), to_iso(utcnow())),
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

    def list_tokens(self) -> list[TokenInfo]:
        rows = self._query("SELECT name, scopes, created_at, revoked_at FROM tokens ORDER BY name")
        return [TokenInfo(r[0], r[1].split(","), r[2], r[3]) for r in rows]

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
