"""数据库升级与 ctx_* 重置测试: 保留令牌、设置和声纹。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from locket_server.context.repo import ContextRepo
from locket_server.store import SCHEMA_VERSION, Store
from locket_server.timeutil import utcnow


def test_fresh_db_starts_at_current_version_with_ctx_tables(tmp_path: Path) -> None:
    db = tmp_path / "fresh.sqlite3"
    s = Store(db, tmp_path / "audio")
    try:
        ver = int(s._query("PRAGMA user_version")[0][0])
        assert ver == SCHEMA_VERSION
        tables = {
            r[0]
            for r in s._query("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'ctx_%'")
        }
        assert {"ctx_materials", "ctx_entities", "ctx_aliases", "ctx_facts", "ctx_evidence", "ctx_changes",
                "ctx_fact_edits", "ctx_vectors", "ctx_state", "ctx_metrics", "ctx_merge_candidates"} <= tables
        fact_cols = {r[1] for r in s._query("PRAGMA table_info(ctx_facts)")}
        assert "duplicate_of" in fact_cols
    finally:
        s.close()


def test_v18_upgrades_to_current_with_backup_and_preserves_tokens(tmp_path: Path) -> None:
    db = tmp_path / "v18.sqlite3"
    old = Store(db, tmp_path / "audio")
    old.add_token("kiro", ["work:read", "work:write"], client="kiro", via="local")
    with old._tx() as c:
        c.execute("DROP TABLE IF EXISTS ctx_facts_fts")
        for tbl in (
            "ctx_requirement_reviews", "ctx_metrics", "ctx_state", "ctx_vectors", "ctx_fact_edits", "ctx_changes",
            "ctx_evidence", "ctx_fact_entities", "ctx_facts", "ctx_aliases", "ctx_entities", "ctx_materials",
        ):
            c.execute(f"DROP TABLE IF EXISTS {tbl}")
    old._conn.execute("PRAGMA user_version = 18")
    old.close()

    upgraded = Store(db, tmp_path / "audio")
    try:
        assert int(upgraded._query("PRAGMA user_version")[0][0]) == SCHEMA_VERSION
        assert [t.name for t in upgraded.list_tokens()] == ["kiro"]
        backups = list((tmp_path / "backups").glob(f"before-v{SCHEMA_VERSION}-*.sqlite3"))
        assert len(backups) == 1
        assert sqlite3.connect(backups[0]).execute("PRAGMA user_version").fetchone()[0] == 18
    finally:
        upgraded.close()


def test_v19_upgrades_to_current_and_backfills_ctx_changes(tmp_path: Path) -> None:
    db = tmp_path / "v19.sqlite3"
    old = Store(db, tmp_path / "audio")
    repo = ContextRepo(old)
    now = utcnow()
    with old._tx() as c:
        c.execute("DROP TABLE ctx_changes")
        c.execute(
            "CREATE TABLE ctx_changes (seq INTEGER PRIMARY KEY AUTOINCREMENT, fact_id INTEGER NOT NULL,"
            " from_state TEXT, to_state TEXT NOT NULL, at TEXT NOT NULL, actor TEXT NOT NULL, note TEXT NOT NULL DEFAULT '')"
        )
        fid = repo.create_entity(c, kind="project", name="Locket", now=now)
        c.execute(
            "INSERT INTO ctx_facts(id, type, category, statement, topic_key, event_at, received_at, state,"
            " origin, sensitivity, owner_token, source_client, updated_at)"
            " VALUES (7, 'goal', 'work', '上线 v20', '', ?, ?, 'confirmed', 'agent_reported', 'normal', 'k', 'k', ?)",
            (now.isoformat(), now.isoformat(), now.isoformat()),
        )
        c.execute("INSERT INTO ctx_fact_entities(fact_id, entity_id) VALUES (7, ?)", (fid,))
        c.execute(
            "INSERT INTO ctx_changes(fact_id, from_state, to_state, at, actor, note) VALUES (7, NULL, 'confirmed', ?, 'k', 'created')",
            (now.isoformat(),),
        )
    old._conn.execute("PRAGMA user_version = 19")
    old.close()

    upgraded = Store(db, tmp_path / "audio")
    try:
        assert int(upgraded._query("PRAGMA user_version")[0][0]) == SCHEMA_VERSION
        row = upgraded._query("SELECT category, sensitivity, fact_type, statement FROM ctx_changes WHERE fact_id = 7")[0]
        assert (row["category"], row["sensitivity"], row["fact_type"], row["statement"]) == (
            "work", "normal", "goal", "上线 v20"
        )
    finally:
        upgraded.close()


def test_v22_pending_material_survives_upgrade(tmp_path: Path) -> None:
    db = tmp_path / "v22.sqlite3"
    old = Store(db, tmp_path / "audio")
    try:
        repo = ContextRepo(old)
        now = utcnow()
        with old._tx() as c:
            material_id, _ = repo.insert_material(
                c, source_type="agent", source_client="agent", token_name="agent", occurred_at=now,
                received_at=now, sensitivity="normal", body="已有材料", organize_pending=True,
            )
            c.execute("ALTER TABLE ctx_materials DROP COLUMN reported_items")
            c.execute("PRAGMA user_version = 22")
    finally:
        old.close()

    upgraded = Store(db, tmp_path / "audio")
    try:
        material = ContextRepo(upgraded).material(material_id)
        assert (material["body"], material["organize_state"], material["reported_items"]) == ("已有材料", "pending", "[]")
    finally:
        upgraded.close()


def test_reset_context_tables_backs_up_and_preserves_tokens(tmp_path: Path) -> None:
    db = tmp_path / "reset.sqlite3"
    s = Store(db, tmp_path / "audio")
    try:
        s.add_token("claude", ["memory:read"], client="claude-code", via="local")
        repo = ContextRepo(s)
        now = utcnow()
        with s._tx() as c:
            mid, _ = repo.insert_material(
                c, source_type="agent", source_client="claude", token_name="claude",
                occurred_at=now, received_at=now, sensitivity="normal", body="材料", organize_pending=False,
            )
            eid = repo.create_entity(c, kind="person", name="王总", now=now)
            repo.insert_fact(
                c, type="event", statement="测试事实", topic_key="", event_at=now, due_at=None,
                received_at=now, state="proposed", origin="agent_reported", sensitivity="normal",
                supersedes=None, conflict_of=None, owner_token="claude", source_client="claude",
                entity_ids=[eid], material_id=mid, organized=True, now=now, actor="claude",
            )
        backup_path = s.reset_context_tables()
        assert backup_path.exists() and backup_path.name.startswith("before-context-reset-")
        assert repo.one("SELECT COUNT(*) FROM ctx_facts")[0] == 0
        assert repo.one("SELECT COUNT(*) FROM ctx_entities")[0] == 0
        assert repo.one("SELECT COUNT(*) FROM ctx_materials")[0] == 0
        assert [t.name for t in s.list_tokens()] == ["claude"]
    finally:
        s.close()


def test_migrate_v20_to_v21_adds_new_columns_idempotently(tmp_path: Path) -> None:
    """迁移为 tokens/ctx_materials/ctx_evidence/ctx_facts 补齐新列,且重复执行安全。"""
    from locket_server.store import _migrate_v20_to_v21

    conn = sqlite3.connect(tmp_path / "m.sqlite3")
    conn.executescript(
        "CREATE TABLE tokens (id INTEGER PRIMARY KEY, name TEXT, hash TEXT, scopes TEXT, created_at TEXT);"
        "CREATE TABLE ctx_materials (id INTEGER PRIMARY KEY, body TEXT);"
        "CREATE TABLE ctx_evidence (fact_id INTEGER, material_id INTEGER);"
        "CREATE TABLE ctx_facts (id INTEGER PRIMARY KEY, statement TEXT);"
    )
    _migrate_v20_to_v21(conn)
    _migrate_v20_to_v21(conn)  # 幂等:已存在则跳过

    def cols(table: str) -> set[str]:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}

    assert "secret" in cols("tokens")
    assert "granted_scopes" in cols("ctx_materials")
    assert "snippet" in cols("ctx_evidence")
    assert "conflict_of" in cols("ctx_facts")
    conn.close()


def test_v23_keeps_completed_write_backfills_on_upgrade(tmp_path: Path) -> None:
    db = tmp_path / "v23.sqlite3"
    old = Store(db, tmp_path / "audio")
    at = utcnow()
    with old._tx() as connection:
        connection.execute("ALTER TABLE agent_sync_configs DROP COLUMN initial_history_backfill_completed_at")
        connection.execute("ALTER TABLE agent_sync_configs DROP COLUMN history_backfill_days")
        connection.execute(
            "INSERT INTO agent_sync_configs(token_name, initial_sync_completed_at, initial_sync_scopes_json, updated_at)"
            " VALUES ('writer', ?, ?, ?), ('reader', ?, ?, ?)",
            (at.isoformat(), '["work:write"]', at.isoformat(), at.isoformat(), '["work:read"]', at.isoformat()),
        )
        ContextRepo.insert_material(
            connection, source_type="agent", source_client="", token_name="writer",
            occurred_at=at, received_at=at, sensitivity="normal", body="已上报", organize_pending=True,
        )
    old._conn.execute("PRAGMA user_version = 23")
    old.close()

    upgraded = Store(db, tmp_path / "audio")
    try:
        assert upgraded.get_sync_config("writer")["initial_history_backfill_completed_at"] == at.isoformat()
        assert upgraded.get_sync_config("writer")["history_backfill_days"] == 30
        assert upgraded.get_sync_config("writer")["last_report_at"]
        assert upgraded.get_sync_config("reader")["initial_history_backfill_completed_at"] is None
    finally:
        upgraded.close()
