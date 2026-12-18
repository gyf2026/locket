"""上下文层的数据访问:材料、实体、事实、依据、变更日志。写操作都接收事务连接 c,由调用方用 store._tx() 包住。"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from ..store import Store
from ..timeutil import to_iso
from .schema import FACT_TYPE_CATEGORY, SCHEMA

# 允许的状态流转。到 confirmed 另需调用方有确认权限(见 ContextRepo.transition)。
ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "proposed": frozenset({"confirmed", "done", "cancelled", "superseded", "disputed", "retracted", "merged"}),
    "confirmed": frozenset({"done", "cancelled", "superseded", "disputed", "retracted", "merged"}),
    "disputed": frozenset({"confirmed", "superseded", "retracted", "merged"}),
    "done": frozenset({"confirmed", "proposed", "retracted", "merged"}),
    "cancelled": frozenset({"confirmed", "proposed", "retracted", "merged"}),
    "superseded": frozenset(),
    "retracted": frozenset(),
    "merged": frozenset(),
}
# 默认视为「仍然有效」的状态
OPEN_STATES = ("proposed", "confirmed", "disputed")


class StateError(ValueError):
    """非法状态流转或缺少确认权限。"""

    def __init__(self, message: str, code: str = "invalid_transition") -> None:
        super().__init__(message)
        self.code = code


_STRIP = re.compile(r"[\s\-_·.,，。、'\"“”‘’()（）\[\]【】]+")


def norm(text: str) -> str:
    """名称归一:全半角、大小写、空白与常见标点。"""
    return _STRIP.sub("", unicodedata.normalize("NFKC", text or "").casefold())


def content_hash(token_name: str, occurred_at: str, body: str, dedup_extra: str = "") -> str:
    raw = f"{token_name}\x00{occurred_at}\x00{body}" + (f"\x00{dedup_extra}" if dedup_extra else "")
    return hashlib.sha256(raw.encode()).hexdigest()


def historical_report_signature(sensitivity: str, granted_scopes: str, reported_items: str) -> str:
    return json.dumps([sensitivity, granted_scopes, reported_items], ensure_ascii=False)


class ContextRepo:
    def __init__(self, store: Store) -> None:
        self.store = store
        with store._lock:
            store._conn.executescript(SCHEMA)

    # ---- 读 ----

    def q(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        return self.store._query(sql, params)

    def one(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
        rows = self.q(sql, params)
        return rows[0] if rows else None

    # ---- 材料 ----

    @staticmethod
    def insert_material(
        c: sqlite3.Connection, *, source_type: str, source_client: str, token_name: str,
        occurred_at: datetime, received_at: datetime, sensitivity: str, body: str, organize_pending: bool,
        dedup_extra: str = "", granted_scopes: str = "[]", reported_items: str = "[]", turn_key: str = "",
    ) -> tuple[int, bool]:
        """返回 (id, 是否新建)。相同令牌、事件时间、正文视为重复上报,返回已有 id。"""
        occ = to_iso(occurred_at)
        # Recording summaries share the voice principal, but belong to independent inputs.
        key = source_client if source_type == "voice" else token_name
        c.execute("INSERT OR IGNORE INTO ctx_sources(kind,source_key) VALUES (?,?)", (source_type, key))
        source_id = c.execute("SELECT id FROM ctx_sources WHERE kind=? AND source_key=?",
                              (source_type, key)).fetchone()[0]
        if turn_key:
            h = legacy = content_hash(f"turn:{source_id}", "", turn_key)
        else:
            h = content_hash(f"source:{source_id}", occ, body, dedup_extra)
            legacy = content_hash(token_name, occ, body, dedup_extra)
        row = c.execute(
            "SELECT id FROM ctx_materials WHERE content_hash IN (?,?) AND source_type=?"
            " AND token_name=? AND (? != 'voice' OR source_client=?)",
            (h, legacy, source_type, token_name, source_type, source_client),
        ).fetchone()
        if row:
            return int(row[0]), False
        cur = c.execute(
            "INSERT INTO ctx_materials(source_type, source_client, token_name, occurred_at, received_at,"
            " sensitivity, body, content_hash, organize_state, granted_scopes, reported_items)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (source_type, source_client, token_name, occ, to_iso(received_at), sensitivity, body, h,
             "pending" if organize_pending else "done", granted_scopes, reported_items),
        )
        mid = int(cur.lastrowid or 0)
        token = c.execute("SELECT display_name FROM tokens WHERE name=?", (key,)).fetchone()
        label = (token and token[0]) or key or source_client
        c.execute("INSERT INTO ctx_material_sources(material_id,source_id,label) VALUES (?,?,?)",
                  (mid, source_id, label))
        return mid, True

    def material(self, material_id: int) -> sqlite3.Row | None:
        return self.one("SELECT * FROM ctx_materials WHERE id = ?", (int(material_id),))

    # ---- 实体 ----

    def create_entity(
        self, c: sqlite3.Connection, *, kind: str, name: str, now: datetime, attrs: dict[str, Any] | None = None,
        confirmed: bool = False,
    ) -> int:
        ts = to_iso(now)
        cur = c.execute(
            "INSERT INTO ctx_entities(kind, canonical_name, norm_name, attrs, confirmed, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (kind, name.strip(), norm(name), json.dumps(attrs or {}, ensure_ascii=False), int(confirmed), ts, ts),
        )
        return int(cur.lastrowid or 0)

    def add_alias(
        self, c: sqlite3.Connection, entity_id: int, alias: str, *, origin: str = "user", confirmed: bool = False,
    ) -> bool:
        n = norm(alias)
        if not n:
            return False
        cur = c.execute(
            "INSERT OR IGNORE INTO ctx_aliases(entity_id, alias, norm_alias, origin, confirmed) VALUES (?,?,?,?,?)",
            (entity_id, alias.strip(), n, origin, int(confirmed)),
        )
        if cur.rowcount == 0 and confirmed:
            c.execute(
                "UPDATE ctx_aliases SET confirmed = 1 WHERE entity_id = ? AND norm_alias = ?", (entity_id, n),
            )
        return cur.rowcount > 0

    def entity(self, entity_id: int) -> sqlite3.Row | None:
        """跟随合并重定向,返回最终的活跃实体。"""
        seen = set()
        row = self.one("SELECT * FROM ctx_entities WHERE id = ?", (entity_id,))
        while row is not None and row["status"] == "merged":
            if row["id"] in seen or row["merged_into"] is None:
                return None
            seen.add(row["id"])
            row = self.one("SELECT * FROM ctx_entities WHERE id = ?", (row["merged_into"],))
        return row

    def aliases(self, entity_id: int) -> list[sqlite3.Row]:
        return self.q("SELECT alias, confirmed, origin FROM ctx_aliases WHERE entity_id = ? ORDER BY id", (entity_id,))

    def merge_entities(self, c: sqlite3.Connection, keep: int, drop: int, now: datetime,
                       *, confirm_keep: bool = True) -> None:
        """把 drop 合并进 keep:别名、事实关联迁移,drop 标记为 merged 并重定向。依据不动。"""
        if keep == drop:
            raise ValueError("不能把实体合并到自己")
        k = c.execute("SELECT status FROM ctx_entities WHERE id = ?", (keep,)).fetchone()
        d = c.execute("SELECT canonical_name, status FROM ctx_entities WHERE id = ?", (drop,)).fetchone()
        if not k or not d or k[0] != "active" or d[1] != "active":
            raise ValueError("两个实体都必须存在且处于活跃状态")
        c.execute("UPDATE OR IGNORE ctx_aliases SET entity_id = ? WHERE entity_id = ?", (keep, drop))
        c.execute("DELETE FROM ctx_aliases WHERE entity_id = ?", (drop,))
        c.execute("INSERT OR IGNORE INTO ctx_aliases(entity_id, alias, norm_alias, origin, confirmed)"
                  " VALUES (?,?,?,?,1)", (keep, d[0], norm(d[0]), "merge"))
        c.execute("UPDATE OR IGNORE ctx_fact_entities SET entity_id = ? WHERE entity_id = ?", (keep, drop))
        c.execute("DELETE FROM ctx_fact_entities WHERE entity_id = ?", (drop,))
        c.execute("UPDATE ctx_material_projects SET project_id = ? WHERE project_id = ?", (keep, drop))
        c.execute("UPDATE ctx_entities SET status = 'merged', merged_into = ?, updated_at = ? WHERE id = ?",
                  (keep, to_iso(now), drop))
        c.execute("UPDATE ctx_entities SET confirmed = MAX(confirmed, ?), updated_at = ? WHERE id = ?",
                  (int(confirm_keep), to_iso(now), keep))

    # ---- 事实 ----

    def insert_fact(
        self, c: sqlite3.Connection, *, type: str, statement: str, topic_key: str, event_at: datetime,
        due_at: datetime | None, received_at: datetime, state: str, origin: str, sensitivity: str,
        supersedes: int | None, conflict_of: int | None, owner_token: str, source_client: str,
        entity_ids: Iterable[int], material_id: int | None, organized: bool, now: datetime,
        actor: str, snippet: str = "",
    ) -> int:
        cur = c.execute(
            "INSERT INTO ctx_facts(type, category, statement, topic_key, event_at, due_at, received_at, organized_at,"
            " state, origin, sensitivity, supersedes, conflict_of, owner_token, source_client, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (type, FACT_TYPE_CATEGORY[type], statement, topic_key, to_iso(event_at),
             to_iso(due_at) if due_at else None, to_iso(received_at), to_iso(now) if organized else None,
             state, origin, sensitivity, supersedes, conflict_of, owner_token, source_client, to_iso(now)),
        )
        fid = int(cur.lastrowid or 0)
        c.execute("INSERT INTO ctx_facts_fts(rowid, statement) VALUES (?, ?)", (fid, statement))
        for eid in dict.fromkeys(entity_ids):
            c.execute("INSERT OR IGNORE INTO ctx_fact_entities(fact_id, entity_id) VALUES (?,?)", (fid, eid))
        if material_id is not None:
            c.execute("INSERT OR IGNORE INTO ctx_evidence(fact_id, material_id, snippet) VALUES (?,?,?)",
                      (fid, material_id, snippet or ""))
        cat = FACT_TYPE_CATEGORY[type]
        c.execute(
            "INSERT INTO ctx_changes(fact_id, from_state, to_state, at, actor, note, category, sensitivity,"
            " fact_type, statement) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (fid, None, state, to_iso(now), actor, "created", cat, sensitivity, type, statement),
        )
        return fid

    def fact(self, fact_id: int) -> sqlite3.Row | None:
        return self.one("SELECT * FROM ctx_facts WHERE id = ?", (fact_id,))

    def fact_entity_ids(self, fact_id: int) -> list[int]:
        return [int(r[0]) for r in self.q("SELECT entity_id FROM ctx_fact_entities WHERE fact_id = ? ORDER BY entity_id",
                                          (fact_id,))]

    def evidence_ids(self, fact_id: int) -> list[int]:
        return [int(r[0]) for r in self.q("SELECT material_id FROM ctx_evidence WHERE fact_id = ? ORDER BY material_id",
                                          (fact_id,))]

    def transition(
        self, c: sqlite3.Connection, fact_id: int, to_state: str, *, actor: str, now: datetime,
        can_confirm: bool, note: str = "",
    ) -> None:
        """唯一的状态修改入口:校验流转是否合法,到 confirmed 必须有确认权限,并写变更日志。"""
        row = c.execute(
            "SELECT state, category, sensitivity, type, statement FROM ctx_facts WHERE id = ?", (fact_id,)
        ).fetchone()
        if row is None:
            raise StateError("事实不存在", "not_found")
        cur_state, cat, sens, ftype, stmt = row[0], row[1], row[2], row[3], row[4]
        if to_state == cur_state:
            return
        if to_state not in ALLOWED_TRANSITIONS.get(cur_state, frozenset()):
            raise StateError(f"事实不能从 {cur_state} 变为 {to_state}")
        if to_state == "confirmed" and not can_confirm:
            raise StateError("只有用户本人或持 admin 权限的令牌可以确认事实", "confirm_denied")
        c.execute("UPDATE ctx_facts SET state = ?, updated_at = ? WHERE id = ?", (to_state, to_iso(now), fact_id))
        c.execute(
            "INSERT INTO ctx_changes(fact_id, from_state, to_state, at, actor, note, category, sensitivity,"
            " fact_type, statement) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (fact_id, cur_state, to_state, to_iso(now), actor, note, cat, sens, ftype, stmt),
        )

    def log_edit(
        self, c: sqlite3.Connection, fact_id: int, actor: str, field: str, before: Any, after: Any, reason: str,
        now: datetime,
    ) -> None:
        c.execute(
            "INSERT INTO ctx_fact_edits(fact_id, at, actor, field, before, after, reason) VALUES (?,?,?,?,?,?,?)",
            (fact_id, to_iso(now), actor, field, None if before is None else str(before),
             None if after is None else str(after), reason),
        )

    def delete_fact(self, c: sqlite3.Connection, fact_id: int) -> None:
        c.execute("DELETE FROM ctx_facts_fts WHERE rowid = ?", (fact_id,))
        c.execute("DELETE FROM ctx_vectors WHERE kind = 'fact' AND ref_id = ?", (fact_id,))
        c.execute("DELETE FROM ctx_time_basis WHERE kind = 'fact' AND ref_id = ?", (fact_id,))
        c.execute("UPDATE ctx_facts SET supersedes = NULL WHERE supersedes = ?", (fact_id,))
        c.execute("UPDATE ctx_facts SET conflict_of = NULL WHERE conflict_of = ?", (fact_id,))
        c.execute("UPDATE ctx_facts SET duplicate_of = NULL WHERE duplicate_of = ?", (fact_id,))
        c.execute("DELETE FROM ctx_fact_entities WHERE fact_id = ?", (fact_id,))
        c.execute("DELETE FROM ctx_evidence WHERE fact_id = ?", (fact_id,))
        c.execute("DELETE FROM ctx_fact_edits WHERE fact_id = ?", (fact_id,))
        c.execute("DELETE FROM ctx_facts WHERE id = ?", (fact_id,))

    def update_statement(self, c: sqlite3.Connection, fact_id: int, statement: str) -> None:
        c.execute("DELETE FROM ctx_facts_fts WHERE rowid = ?", (fact_id,))
        c.execute("INSERT INTO ctx_facts_fts(rowid, statement) VALUES (?, ?)", (fact_id, statement))
        c.execute("DELETE FROM ctx_vectors WHERE kind = 'fact' AND ref_id = ?", (fact_id,))
        c.execute("UPDATE ctx_facts SET statement = ? WHERE id = ?", (statement, fact_id))
        c.execute("DELETE FROM ctx_agent_fact_summaries WHERE fact_id = ?", (fact_id,))
