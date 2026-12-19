"""跨 Agent 上下文层的表结构(材料 → 事实 → 依据,外加实体)。所有表以 ctx_ 开头,与旧表互不影响。"""

from __future__ import annotations

FACT_STATES = ("proposed", "confirmed", "done", "cancelled", "superseded", "disputed", "retracted", "merged")
FACT_ORIGINS = ("user_confirmed", "user_stated", "agent_reported", "organizer_inferred")
SENSITIVITIES = ("normal", "sensitive")
ENTITY_KINDS = ("person", "project", "place", "event", "topic", "other")
SOURCE_TYPES = ("voice", "agent", "web")

# 事实类型 → 所属信息类别(决定读写权限)。类别沿用 permissions.INFO_CATEGORIES。
FACT_TYPE_CATEGORY = {
    "goal": "work",
    "progress": "work",
    "decision": "work",
    "blocker": "work",
    "next": "work",
    "todo": "commitments",
    "commitment": "commitments",
    "appointment": "commitments",
    "preference": "profile",
    "event": "memory",
    "note": "memory",
}
FACT_TYPES = tuple(FACT_TYPE_CATEGORY)
FACT_CATEGORIES = tuple(dict.fromkeys(FACT_TYPE_CATEGORY.values()))

JOURNAL_PROJECT_SCHEMA = """
CREATE TABLE IF NOT EXISTS ctx_work_project_links (
    work_id INTEGER PRIMARY KEY REFERENCES work_projects(id) ON DELETE CASCADE,
    entity_id INTEGER NOT NULL REFERENCES ctx_entities(id)
);
CREATE VIEW IF NOT EXISTS ctx_journal_work_projects AS
WITH RECURSIVE chain(work_id, entity_id, next_id) AS (
    SELECT l.work_id, e.id, e.merged_into FROM ctx_work_project_links l
    JOIN ctx_entities e ON e.id = l.entity_id
    UNION
    SELECT chain.work_id, e.id, e.merged_into FROM chain JOIN ctx_entities e ON e.id = chain.next_id
)
SELECT p.id AS work_id, e.id AS entity_id,
    COALESCE('entity:' || e.id, CAST(p.id AS TEXT)) AS project_id,
    COALESCE(e.canonical_name, NULLIF(p.display_name, ''), p.name) AS name
FROM work_projects p
LEFT JOIN chain ON chain.work_id = p.id AND chain.next_id IS NULL
LEFT JOIN ctx_entities e ON e.id = chain.entity_id AND e.status = 'active';
"""

AGENT_SESSION_SCHEMA = """
CREATE TABLE IF NOT EXISTS ctx_agent_report_summaries (
    material_id INTEGER PRIMARY KEY REFERENCES ctx_materials(id) ON DELETE CASCADE,
    session_id TEXT NOT NULL DEFAULT '',
    is_conversation INTEGER NOT NULL DEFAULT 0,
    title_hint TEXT NOT NULL DEFAULT '',
    topic TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    retry_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS work_agent_session_summaries (
    update_id INTEGER PRIMARY KEY REFERENCES work_updates(id) ON DELETE CASCADE,
    topic TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    retry_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS ctx_agent_project_summaries (
    material_id INTEGER NOT NULL REFERENCES ctx_materials(id) ON DELETE CASCADE,
    project_key TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    retry_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (material_id, project_key)
);
CREATE TABLE IF NOT EXISTS ctx_agent_memory_summaries (
    memory_id INTEGER PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
    topic TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    retry_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS ctx_agent_fact_summaries (
    fact_id INTEGER PRIMARY KEY REFERENCES ctx_facts(id) ON DELETE CASCADE,
    topic TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    retry_at TEXT NOT NULL DEFAULT ''
);
"""

REQUIREMENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS ctx_requirement_reviews (
    fact_id INTEGER PRIMARY KEY REFERENCES ctx_facts(id) ON DELETE CASCADE,
    project_id INTEGER NOT NULL REFERENCES ctx_entities(id) ON DELETE CASCADE,
    condition TEXT NOT NULL,
    expressed_at TEXT NOT NULL,
    reason TEXT NOT NULL
);
"""

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS ctx_materials (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_type TEXT NOT NULL CHECK (source_type IN {SOURCE_TYPES}),
    source_client TEXT NOT NULL DEFAULT '',
    token_name TEXT NOT NULL DEFAULT '',
    occurred_at TEXT NOT NULL,
    received_at TEXT NOT NULL,
    sensitivity TEXT NOT NULL DEFAULT 'normal' CHECK (sensitivity IN {SENSITIVITIES}),
    body TEXT NOT NULL,
    content_hash TEXT NOT NULL UNIQUE,
    organize_state TEXT NOT NULL DEFAULT 'done' CHECK (organize_state IN ('pending', 'done', 'failed')),
    organized_at TEXT,
    organize_error TEXT,
    granted_scopes TEXT NOT NULL DEFAULT '[]',
    reported_items TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS ctx_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    source_key TEXT NOT NULL,
    UNIQUE(kind, source_key)
);
CREATE TABLE IF NOT EXISTS ctx_material_sources (
    material_id INTEGER PRIMARY KEY REFERENCES ctx_materials(id) ON DELETE CASCADE,
    source_id INTEGER NOT NULL REFERENCES ctx_sources(id),
    label TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ctx_material_ignores (
    material_id INTEGER PRIMARY KEY REFERENCES ctx_materials(id) ON DELETE CASCADE,
    ignored_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ctx_material_retries (
    material_id INTEGER PRIMARY KEY REFERENCES ctx_materials(id) ON DELETE CASCADE,
    attempts INTEGER NOT NULL,
    retry_at TEXT
);
CREATE INDEX IF NOT EXISTS ctx_materials_pending ON ctx_materials(organize_state, id);
CREATE INDEX IF NOT EXISTS ctx_materials_source_event ON ctx_materials(source_type, occurred_at);
CREATE INDEX IF NOT EXISTS ctx_materials_source_receipt ON ctx_materials(source_type, received_at);

CREATE TABLE IF NOT EXISTS ctx_project_splits (
    parent INTEGER NOT NULL REFERENCES ctx_entities(id) ON DELETE CASCADE,
    child INTEGER PRIMARY KEY REFERENCES ctx_entities(id) ON DELETE CASCADE,
    materials TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ctx_material_workspaces (
    material_id INTEGER PRIMARY KEY REFERENCES ctx_materials(id) ON DELETE CASCADE,
    workspace_key TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ctx_workspace_key ON ctx_material_workspaces(workspace_key);
CREATE TABLE IF NOT EXISTS ctx_material_projects (
    material_id INTEGER PRIMARY KEY REFERENCES ctx_materials(id) ON DELETE CASCADE,
    project_id INTEGER,
    source TEXT NOT NULL CHECK (source IN ('explicit', 'items', 'conflict', 'unresolved'))
);
CREATE INDEX IF NOT EXISTS ctx_material_projects_project ON ctx_material_projects(project_id, material_id);

CREATE TABLE IF NOT EXISTS ctx_time_basis (
    kind TEXT NOT NULL CHECK (kind IN ('material', 'fact')),
    ref_id INTEGER NOT NULL,
    time_basis TEXT NOT NULL CHECK (time_basis IN ('explicit', 'received_fallback')),
    PRIMARY KEY (kind, ref_id)
);

CREATE TABLE IF NOT EXISTS ctx_user_inputs (
    material_id INTEGER PRIMARY KEY REFERENCES ctx_materials(id) ON DELETE CASCADE,
    input_source TEXT NOT NULL CHECK (input_source IN ('original', 'structured', 'compressed', 'session')),
    text TEXT NOT NULL,
    reply TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    turn_id TEXT NOT NULL DEFAULT '',
    trigger TEXT NOT NULL DEFAULT '',
    occurred_at TEXT NOT NULL,
    time_basis TEXT NOT NULL DEFAULT 'received_fallback' CHECK (time_basis IN ('explicit', 'received_fallback'))
);
CREATE INDEX IF NOT EXISTS ctx_user_inputs_occurred ON ctx_user_inputs(occurred_at, material_id);
CREATE VIRTUAL TABLE IF NOT EXISTS ctx_user_inputs_fts USING fts5(text, tokenize='trigram');
CREATE TRIGGER IF NOT EXISTS ctx_user_inputs_ai AFTER INSERT ON ctx_user_inputs BEGIN
    INSERT INTO ctx_user_inputs_fts(rowid, text) VALUES (new.material_id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS ctx_user_inputs_au AFTER UPDATE OF text ON ctx_user_inputs BEGIN
    DELETE FROM ctx_user_inputs_fts WHERE rowid = old.material_id;
    INSERT INTO ctx_user_inputs_fts(rowid, text) VALUES (new.material_id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS ctx_user_inputs_ad AFTER DELETE ON ctx_user_inputs BEGIN
    DELETE FROM ctx_user_inputs_fts WHERE rowid = old.material_id;
END;

CREATE TABLE IF NOT EXISTS ctx_entities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN {ENTITY_KINDS}),
    canonical_name TEXT NOT NULL,
    norm_name TEXT NOT NULL,
    attrs TEXT NOT NULL DEFAULT '{{}}',
    confirmed INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'merged')),
    merged_into INTEGER REFERENCES ctx_entities(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ctx_entities_norm ON ctx_entities(norm_name);

CREATE TABLE IF NOT EXISTS ctx_aliases (
    id INTEGER PRIMARY KEY,
    entity_id INTEGER NOT NULL REFERENCES ctx_entities(id) ON DELETE CASCADE,
    alias TEXT NOT NULL,
    norm_alias TEXT NOT NULL,
    origin TEXT NOT NULL DEFAULT 'user',
    confirmed INTEGER NOT NULL DEFAULT 0,
    UNIQUE (entity_id, norm_alias)
);
CREATE INDEX IF NOT EXISTS ctx_aliases_norm ON ctx_aliases(norm_alias);

CREATE TABLE IF NOT EXISTS ctx_facts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL CHECK (type IN {FACT_TYPES}),
    category TEXT NOT NULL,
    statement TEXT NOT NULL,
    topic_key TEXT NOT NULL DEFAULT '',
    event_at TEXT NOT NULL,
    due_at TEXT,
    received_at TEXT NOT NULL,
    organized_at TEXT,
    state TEXT NOT NULL DEFAULT 'proposed' CHECK (state IN {FACT_STATES}),
    origin TEXT NOT NULL CHECK (origin IN {FACT_ORIGINS}),
    sensitivity TEXT NOT NULL DEFAULT 'normal' CHECK (sensitivity IN {SENSITIVITIES}),
    supersedes INTEGER REFERENCES ctx_facts(id),
    conflict_of INTEGER REFERENCES ctx_facts(id),
    duplicate_of INTEGER REFERENCES ctx_facts(id),
    owner_token TEXT NOT NULL DEFAULT '',
    source_client TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
{REQUIREMENT_SCHEMA}
CREATE INDEX IF NOT EXISTS ctx_facts_state ON ctx_facts(state, event_at);
CREATE INDEX IF NOT EXISTS ctx_facts_topic ON ctx_facts(topic_key);
CREATE VIRTUAL TABLE IF NOT EXISTS ctx_facts_fts USING fts5(statement, tokenize='trigram');

CREATE TABLE IF NOT EXISTS ctx_fact_search (
    fact_id INTEGER PRIMARY KEY REFERENCES ctx_facts(id) ON DELETE CASCADE,
    terms TEXT NOT NULL,
    sensitive INTEGER NOT NULL,
    rules_hash TEXT NOT NULL,
    model_hash TEXT NOT NULL,
    organized_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS ctx_clear_fact_search AFTER UPDATE OF statement ON ctx_facts
WHEN old.statement <> new.statement BEGIN
    DELETE FROM ctx_fact_search WHERE fact_id=new.id;
END;

CREATE TABLE IF NOT EXISTS ctx_fact_entities (
    fact_id INTEGER NOT NULL REFERENCES ctx_facts(id) ON DELETE CASCADE,
    entity_id INTEGER NOT NULL REFERENCES ctx_entities(id),
    PRIMARY KEY (fact_id, entity_id)
);
CREATE INDEX IF NOT EXISTS ctx_fact_entities_entity ON ctx_fact_entities(entity_id);

CREATE TABLE IF NOT EXISTS ctx_evidence (
    fact_id INTEGER NOT NULL REFERENCES ctx_facts(id) ON DELETE CASCADE,
    material_id INTEGER NOT NULL REFERENCES ctx_materials(id),
    span TEXT NOT NULL DEFAULT '',
    snippet TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'supports' CHECK (role IN ('supports', 'contradicts')),
    PRIMARY KEY (fact_id, material_id)
);
CREATE INDEX IF NOT EXISTS ctx_evidence_material ON ctx_evidence(material_id);

CREATE TABLE IF NOT EXISTS ctx_changes (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    fact_id INTEGER NOT NULL,
    from_state TEXT,
    to_state TEXT NOT NULL,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    sensitivity TEXT NOT NULL DEFAULT 'normal',
    fact_type TEXT NOT NULL DEFAULT '',
    statement TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS ctx_fact_edits (
    id INTEGER PRIMARY KEY,
    fact_id INTEGER NOT NULL,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    field TEXT NOT NULL,
    before TEXT,
    after TEXT,
    reason TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS ctx_vectors (
    kind TEXT NOT NULL,
    ref_id INTEGER NOT NULL,
    dim INTEGER NOT NULL,
    vec BLOB NOT NULL,
    model TEXT NOT NULL,
    PRIMARY KEY (kind, ref_id, model)
);

CREATE TABLE IF NOT EXISTS ctx_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ctx_metrics (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    tool TEXT NOT NULL,
    token_name TEXT NOT NULL DEFAULT '',
    resolution TEXT NOT NULL DEFAULT '',
    hits INTEGER NOT NULL DEFAULT 0,
    bytes INTEGER NOT NULL DEFAULT 0,
    elapsed_ms REAL NOT NULL DEFAULT 0,
    degraded TEXT NOT NULL DEFAULT '',
    gap TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT '',
    feedback TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ctx_metrics_tool ON ctx_metrics(tool, at);

CREATE TABLE IF NOT EXISTS ctx_merge_candidates (
    id INTEGER PRIMARY KEY,
    category TEXT NOT NULL DEFAULT '',
    fact_a_id INTEGER NOT NULL REFERENCES ctx_facts(id) ON DELETE CASCADE,
    fact_b_id INTEGER NOT NULL REFERENCES ctx_facts(id) ON DELETE CASCADE,
    similarity REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'confirmed', 'rejected')),
    canonical_fact_id INTEGER,
    created_at TEXT NOT NULL,
    decided_at TEXT,
    decided_by TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ctx_merge_candidates_status ON ctx_merge_candidates(status, id);
CREATE TABLE IF NOT EXISTS ctx_voice_segments (
    segment_id INTEGER PRIMARY KEY REFERENCES segments(id) ON DELETE CASCADE,
    material_id INTEGER NOT NULL REFERENCES ctx_materials(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ctx_voice_segments_material ON ctx_voice_segments(material_id);

CREATE TABLE IF NOT EXISTS ctx_transcript_readings (
    segment_id INTEGER PRIMARY KEY REFERENCES segments(id) ON DELETE CASCADE,
    reading TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ctx_transcript_reviews (
    id INTEGER PRIMARY KEY,
    segment_id INTEGER NOT NULL REFERENCES segments(id) ON DELETE CASCADE,
    original TEXT NOT NULL,
    before TEXT NOT NULL,
    proposed TEXT NOT NULL,
    old_word TEXT NOT NULL DEFAULT '',
    new_word TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('pending', 'accepted', 'rejected', 'automatic')),
    after TEXT,
    actor TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ctx_transcript_reviews_status ON ctx_transcript_reviews(status, id);

CREATE TABLE IF NOT EXISTS ctx_project_reviews (
    id INTEGER PRIMARY KEY,
    keep_id INTEGER NOT NULL REFERENCES ctx_entities(id),
    drop_id INTEGER NOT NULL REFERENCES ctx_entities(id),
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'merged', 'rejected', 'undone')),
    snapshot TEXT,
    created_at TEXT NOT NULL,
    decided_at TEXT,
    decided_by TEXT,
    undone_at TEXT,
    undone_by TEXT,
    UNIQUE (keep_id, drop_id)
);
CREATE TABLE IF NOT EXISTS ctx_agent_conversations (
    material_id INTEGER PRIMARY KEY REFERENCES ctx_materials(id) ON DELETE CASCADE,
    topic_key TEXT NOT NULL,
    topic TEXT NOT NULL,
    summary TEXT NOT NULL
);
""" + AGENT_SESSION_SCHEMA + JOURNAL_PROJECT_SCHEMA

# Read-time classification only. Keep the original entity, evidence and feedback intact.
SESSION_TASKS = """
CREATE TEMP VIEW IF NOT EXISTS journal_session_tasks AS
SELECT e.id, e.canonical_name FROM ctx_entities e
WHERE e.kind = 'project' AND e.status = 'active' AND e.confirmed = 0
  AND COALESCE(json_extract(e.attrs, '$.repo'), '') = ''
  AND COALESCE(json_extract(e.attrs, '$.goal'), '') = ''
  AND NOT EXISTS (SELECT 1 FROM ctx_journal_work_projects j WHERE j.entity_id = e.id)
  AND NOT EXISTS (SELECT 1 FROM ctx_aliases a WHERE a.entity_id = e.id AND a.confirmed)
  AND (e.canonical_name LIKE '%接入' OR e.canonical_name LIKE '%安装'
       OR e.canonical_name LIKE '%重连' OR e.canonical_name LIKE '%配置'
       OR e.canonical_name LIKE '%调用手册' OR e.canonical_name LIKE '%指标分析'
       OR e.canonical_name LIKE '%故障排查' OR e.canonical_name LIKE '%历史补报')
  AND 1 = (
    SELECT min(CASE WHEN m.source_type = 'agent' AND s.session_id <> ''
                 AND f.origin IN ('organizer_inferred','agent_reported') AND f.type <> 'goal'
                 THEN 1 ELSE 0 END)
    FROM ctx_fact_entities fe JOIN ctx_facts f ON f.id = fe.fact_id
    LEFT JOIN ctx_evidence v ON v.fact_id = f.id AND v.role = 'supports'
    LEFT JOIN ctx_materials m ON m.id = v.material_id
    LEFT JOIN ctx_agent_report_summaries s ON s.material_id = m.id
    WHERE fe.entity_id = e.id AND f.state <> 'retracted' AND f.sensitivity = 'normal'
  )
"""
