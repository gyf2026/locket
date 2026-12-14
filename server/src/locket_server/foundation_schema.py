"""Local perception records. Source-specific lifecycle, no projection into ordinary memory."""
from __future__ import annotations

import sqlite3

DEFAULT_TEXT_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"

SCHEMA = """
CREATE TABLE IF NOT EXISTS input_roots(
 id TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, device INTEGER NOT NULL, inode INTEGER NOT NULL,
 enabled INTEGER NOT NULL DEFAULT 1, epoch INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS input_assets(
 id TEXT PRIMARY KEY, root TEXT NOT NULL REFERENCES input_roots ON DELETE CASCADE,
 path TEXT NOT NULL, identity TEXT NOT NULL, current_version TEXT, present INTEGER NOT NULL DEFAULT 1,
 UNIQUE(root,path)
);
CREATE TABLE IF NOT EXISTS input_versions(
 id TEXT PRIMARY KEY, asset TEXT NOT NULL REFERENCES input_assets ON DELETE CASCADE,
 digest TEXT NOT NULL, bytes INTEGER NOT NULL, received_at TEXT NOT NULL, UNIQUE(asset,digest)
);
CREATE TABLE IF NOT EXISTS input_ignored(
 root TEXT NOT NULL REFERENCES input_roots ON DELETE CASCADE, digest TEXT NOT NULL, PRIMARY KEY(root,digest)
);
CREATE TABLE IF NOT EXISTS input_events(
 id TEXT PRIMARY KEY, version TEXT NOT NULL REFERENCES input_versions ON DELETE CASCADE,
 kind TEXT NOT NULL CHECK(kind IN ('observation','inference','confirmation')),
 processor TEXT NOT NULL, occurred_at TEXT, time_basis TEXT NOT NULL, confidence REAL,
 received_at TEXT NOT NULL, body TEXT NOT NULL, replaces TEXT REFERENCES input_events ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS input_replaces ON input_events(replaces);
CREATE INDEX IF NOT EXISTS input_events_version ON input_events(version);
CREATE INDEX IF NOT EXISTS input_imported ON input_versions(received_at);
CREATE INDEX IF NOT EXISTS input_processed ON input_events(received_at,id);
CREATE INDEX IF NOT EXISTS input_occurred ON input_events(occurred_at,id);
CREATE TABLE IF NOT EXISTS input_dimensions(
 event TEXT NOT NULL REFERENCES input_events ON DELETE CASCADE,
 name TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY(event,name)
);
CREATE INDEX IF NOT EXISTS input_dimension_lookup ON input_dimensions(name,value,event);
CREATE TABLE IF NOT EXISTS input_links(
 event TEXT NOT NULL REFERENCES input_events ON DELETE CASCADE,
 segment INTEGER REFERENCES segments(id) ON DELETE CASCADE,
 fact INTEGER REFERENCES ctx_facts(id) ON DELETE CASCADE,
 CHECK((segment IS NULL) <> (fact IS NULL)), UNIQUE(event,segment), UNIQUE(event,fact)
);
CREATE TABLE IF NOT EXISTS input_grants(
 root TEXT NOT NULL REFERENCES input_roots ON DELETE CASCADE,
 token INTEGER NOT NULL REFERENCES tokens(id) ON DELETE CASCADE,
 action TEXT NOT NULL CHECK(action IN ('summary','original')), PRIMARY KEY(root,token,action)
);
CREATE TABLE IF NOT EXISTS input_tasks(
 id TEXT PRIMARY KEY, version TEXT NOT NULL REFERENCES input_versions ON DELETE CASCADE,
 processor TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('queued','running','done','failed','cancelled')),
 attempts INTEGER NOT NULL DEFAULT 0, deadline REAL NOT NULL DEFAULT 0, lease TEXT, error TEXT,
 UNIQUE(version,processor)
);
UPDATE OR IGNORE input_tasks SET processor='photo-metadata:v2'
 WHERE processor='file-header:v1' AND state!='done';
CREATE INDEX IF NOT EXISTS input_tasks_due ON input_tasks(state,deadline);
CREATE TABLE IF NOT EXISTS input_audit(
 id INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, resource TEXT NOT NULL
);
"""


def upgrade_34(c):
    """Rebuild only vector caches. Version, tables and data commit together."""
    c.execute("BEGIN IMMEDIATE")
    try:
        if c.execute("PRAGMA user_version").fetchone()[0] != 33:
            raise RuntimeError("数据库版本已变化，请重新启动")
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "memory_vectors" in tables:
            c.execute("ALTER TABLE memory_vectors RENAME TO vectors_33")
            c.execute("CREATE TABLE memory_vectors(id INTEGER PRIMARY KEY AUTOINCREMENT,"
                      "memory_id INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,"
                      "model TEXT NOT NULL,vector BLOB NOT NULL,UNIQUE(memory_id,model))")
            c.execute("INSERT INTO memory_vectors SELECT id,memory_id,model,vector FROM vectors_33")
            c.execute("DROP TABLE vectors_33")
        if "ctx_vectors" in tables and "model" not in {r[1] for r in c.execute("PRAGMA table_info(ctx_vectors)")}:
            c.execute("ALTER TABLE ctx_vectors RENAME TO ctx_vectors_33")
            c.execute("CREATE TABLE ctx_vectors(kind TEXT NOT NULL,ref_id INTEGER NOT NULL,dim INTEGER NOT NULL,"
                      "vec BLOB NOT NULL,model TEXT NOT NULL,PRIMARY KEY(kind,ref_id,model))")
            c.execute("INSERT INTO ctx_vectors SELECT kind,ref_id,dim,vec,? FROM ctx_vectors_33", (DEFAULT_TEXT_MODEL,))
            c.execute("DROP TABLE ctx_vectors_33")
        sql = ""
        for line in SCHEMA.splitlines(True):
            sql += line
            if sqlite3.complete_statement(sql):
                c.execute(sql)
                sql = ""
        if c.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("数据库迁移后外键检查失败")
        c.execute("PRAGMA user_version=34")
        c.execute("COMMIT")
    except BaseException:
        if c.in_transaction:
            c.execute("ROLLBACK")
        raise


# Install after the core tables exist. No backfill: an upgrade is not an import.
# A restored or re-imported row gets its own local insertion time.
INGEST_SCHEMA = "".join(f"""
CREATE TABLE IF NOT EXISTS {table}_ingest(
 id INTEGER PRIMARY KEY REFERENCES {table}(id) ON DELETE CASCADE,
 inserted_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS {table}_inserted ON {table}_ingest(inserted_at);
CREATE TRIGGER IF NOT EXISTS {table}_record_ingest AFTER INSERT ON {table} BEGIN
 INSERT INTO {table}_ingest(id, inserted_at)
 VALUES (new.id, strftime('%Y-%m-%dT%H:%M:%f+00:00','now'));
END;
""" for table in ("audio", "segments", "memories"))

# Install after core and context schemas. Never copy access grants to derived data.
INGEST_SCHEMA += "".join(f"""
CREATE TABLE IF NOT EXISTS {target}_dimensions(
 {target} INTEGER NOT NULL REFERENCES {parent}(id) ON DELETE CASCADE,
 name TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY({target}, name)
);
CREATE INDEX IF NOT EXISTS {target}_dimension_lookup ON {target}_dimensions(name,value,{target});
CREATE TRIGGER IF NOT EXISTS clear_{target}_dimensions AFTER UPDATE OF {column} ON {parent}
 WHEN old.{column} IS NOT new.{column} BEGIN
 DELETE FROM {target}_dimensions WHERE {target}=new.id;
END;
""" for target, parent, column in (
    ("segment", "segments", "text"), ("memory", "memories", "text"), ("fact", "ctx_facts", "statement")
))
INGEST_SCHEMA += "".join(f"""
CREATE TRIGGER IF NOT EXISTS clear_reading_dimensions_{op} AFTER {op} ON ctx_transcript_readings BEGIN
 DELETE FROM segment_dimensions WHERE segment={ref}.segment_id;
END;
""" for op, ref in (("INSERT", "new"), ("UPDATE", "new"), ("DELETE", "old")))
