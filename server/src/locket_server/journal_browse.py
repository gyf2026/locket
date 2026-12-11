"""Paged, occurrence-ordered views of the journal for the console owner."""

from __future__ import annotations

import json
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING, Any

from .context.schema import FACT_CATEGORIES
from .permissions import has_scope
from .store import MEMORY_AT
from .timeutil import to_iso

if TYPE_CHECKING:
    from .service import MemoryService
    from .store import Principal


# Modern reports keep their credential's stable source name. Legacy updates already
# store that name. Display labels can differ, including after a client rename.
AGENT_ROWS = """
WITH project_links AS (
    SELECT m.id AS material_id, p.canonical_name AS project,
        f.id AS fact_id, f.event_at AS occurred_at,
        row_number() OVER (
            PARTITION BY m.id, p.id ORDER BY f.event_at DESC, f.id DESC
        ) AS position
    FROM ctx_materials m JOIN ctx_evidence e ON e.material_id = m.id
    JOIN ctx_facts f ON f.id = e.fact_id AND f.state <> 'retracted'
    JOIN ctx_fact_entities fe ON fe.fact_id = f.id
    JOIN ctx_entities p ON p.id = fe.entity_id AND p.kind = 'project'
    WHERE m.source_type = 'agent' AND (? OR f.sensitivity = 'normal')
), explicit_projects AS (
    SELECT m.id AS material_id, json_extract(ref.value, '$.name') AS project,
        NULL AS fact_id, max(COALESCE(json_extract(report.value, '$.event_at'), m.occurred_at)) AS occurred_at
    FROM ctx_materials m JOIN json_each(m.reported_items) report
    JOIN json_each(report.value, '$.entities') ref
    WHERE m.source_type = 'agent' AND json_extract(ref.value, '$.kind') = 'project'
        AND length(trim(json_extract(ref.value, '$.name'))) > 0
        AND NOT EXISTS (SELECT 1 FROM project_links l WHERE l.material_id = m.id)
    GROUP BY m.id, lower(trim(json_extract(ref.value, '$.name')))
), report_projects AS (
    SELECT material_id, project, fact_id, occurred_at FROM project_links WHERE position = 1
    UNION ALL SELECT material_id, project, fact_id, occurred_at FROM explicit_projects
), entries AS (
    SELECT 'a:' || m.id || ':' || COALESCE(CAST(l.fact_id AS TEXT), l.project, '0') AS id,
        COALESCE(NULLIF(m.token_name, ''), m.source_client) AS agent,
        COALESCE(NULLIF(m.source_client, ''), m.token_name) AS source,
        CASE WHEN l.project IS NOT NULL THEN 'project'
             WHEN c.topic IS NOT NULL THEN 'dialogue' ELSE 'unclassified' END AS kind,
        CASE WHEN l.project IS NOT NULL THEN lower(trim(l.project))
             ELSE COALESCE(c.topic_key, '') END AS topic,
        COALESCE(l.project, c.topic, '') AS title,
        COALESCE(l.occurred_at, m.occurred_at) AS occurred_at, m.received_at,
        COALESCE(f.statement, c.summary, m.body) AS summary, m.body,
        m.organize_state AS state, l.fact_id, NULL AS memory_id,
        m.occurred_at = m.received_at AND COALESCE(l.occurred_at, m.occurred_at) = m.received_at AS time_estimated
    FROM ctx_materials m LEFT JOIN report_projects l ON l.material_id = m.id
    LEFT JOIN ctx_facts f ON f.id = l.fact_id AND f.state IN ('confirmed','done','superseded','merged','cancelled')
    LEFT JOIN ctx_agent_conversations c ON c.material_id = m.id
    WHERE m.source_type = 'agent' AND (? OR m.sensitivity = 'normal')
      AND (? OR (? AND
          c.material_id IS NOT NULL AND json_array_length(m.reported_items) = 0
          AND NOT EXISTS (
              SELECT 1 FROM ctx_evidence ev JOIN ctx_facts cf ON cf.id = ev.fact_id
              WHERE ev.material_id = m.id AND cf.category <> 'memory'
          )
      ))
      AND (? OR NOT EXISTS (
          SELECT 1 FROM ctx_evidence ev JOIN ctx_facts cf ON cf.id = ev.fact_id
          WHERE ev.material_id = m.id AND cf.sensitivity <> 'normal'
      ))
    UNION ALL
    SELECT 'w:' || w.id, w.source_name, w.source_name,
        CASE WHEN p.id IS NOT NULL THEN 'project'
             WHEN w.session_id <> '' AND w.report_kind = 'turn' THEN 'dialogue' ELSE 'unclassified' END,
        CASE WHEN p.id IS NOT NULL THEN lower(trim(p.name))
             WHEN w.report_kind = 'turn' THEN w.session_id ELSE '' END,
        COALESCE(NULLIF(p.display_name, ''), p.name, NULLIF(w.title, ''), ''),
        w.occurred_at, w.ingested_at, w.summary, COALESCE(m.text, w.summary),
        'done', NULL, w.memory_id, w.occurred_at_source = 'ingested_fallback'
    FROM work_updates w LEFT JOIN work_projects p ON p.id = w.project_id
    LEFT JOIN memories m ON m.id = w.memory_id
    WHERE ? AND w.source_name <> 'owner'
    UNION ALL
    SELECT 'm:' || m.id, src.name, src.name, 'unclassified', '', '',
        COALESCE(m.covers_from, m.created_at), m.created_at, m.text, m.text, 'done', NULL, m.id,
        m.covers_from IS NULL
    FROM memories m JOIN sources src ON src.id = m.source_id WHERE src.kind = 'agent'
      AND ((? AND m.kind = 'activity') OR (? AND m.kind = 'observation'))
      AND NOT EXISTS (SELECT 1 FROM work_updates w WHERE w.memory_id = m.id)
)
"""


def _entry(service: MemoryService, row: Any, *, full: bool = False) -> dict[str, Any]:
    item = dict(row)
    item["occurred_at"] = service._local_iso(item["occurred_at"])
    item["received_at"] = service._local_iso(item["received_at"])
    item["summary"] = item["summary"][:240]
    if item.get("memory_id"):
        item["memory_id"] = f"m:{item['memory_id']}"
    if not full:
        item.pop("body", None)
    return item


def agent_index(
    service: MemoryService, principal: Principal, limit: int, offset: int, *,
    agent: str, kind: str, topic: str | None, mcp: bool = False,
) -> dict[str, Any]:
    service._require(principal, "memory:read" if mcp else "admin")
    sensitive = has_scope(principal, "sensitive:read")
    work = has_scope(principal, "work:read")
    memory = has_scope(principal, "memory:read")
    all_categories = _can_read_materials(principal)
    params = [
        sensitive, sensitive, all_categories, memory and kind == "dialogue", sensitive,
        work and (memory or not mcp), work, memory,
    ]
    conditions = []
    for name, value in (("agent", agent), ("kind", kind), ("topic", topic)):
        if value is not None and (name == "topic" or value):
            conditions.append(f"{name} = ?")
            params.append(value)
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    if topic is not None:
        rows = service.store._query(
            AGENT_ROWS + "SELECT * FROM entries" + where + " ORDER BY occurred_at DESC, id DESC LIMIT ? OFFSET ?",
            [*params, limit + 1, offset],
        )
        items = [_entry(service, r, full=all_categories or not r["id"].startswith("a:")) for r in rows[:limit]]
        return {"items": items, "has_more": len(rows) > limit}

    latest = AGENT_ROWS + f"""
    , ranked AS (
        SELECT *, row_number() OVER (PARTITION BY agent, kind, topic ORDER BY occurred_at DESC, id DESC) AS rank
        FROM entries{where}
    ), groups AS (SELECT * FROM ranked WHERE rank = 1)
    """
    if agent or kind:
        rows = service.store._query(
            latest + "SELECT * FROM groups ORDER BY occurred_at DESC, id DESC LIMIT ? OFFSET ?",
            [*params, limit + 1, offset],
        )
        return {"items": [_entry(service, r) for r in rows[:limit]], "has_more": len(rows) > limit}
    rows = service.store._query(latest + """
        , previews AS (
            SELECT *, row_number() OVER (PARTITION BY agent ORDER BY occurred_at DESC, id DESC) AS preview,
                count(*) OVER (PARTITION BY agent) AS group_count
            FROM groups
        ), selected AS (
            SELECT agent, occurred_at FROM previews WHERE preview = 1
            ORDER BY occurred_at DESC, agent LIMIT ? OFFSET ?
        )
        SELECT p.* FROM selected s JOIN previews p ON p.agent = s.agent AND p.preview <= 5
        ORDER BY s.occurred_at DESC, s.agent, p.preview
        """, [*params, limit + 1, offset],
    )
    agents: dict[str, dict] = {}
    for row in rows:
        bucket = agents.setdefault(row["agent"], {
            "agent": row["agent"], "source": row["source"], "occurred_at": service._local_iso(row["occurred_at"]),
            "count": row["group_count"], "items": [],
        })
        bucket["items"].append(_entry(service, row))
    return {"agents": list(agents.values())[:limit], "has_more": len(agents) > limit}



def _can_read_materials(principal: Principal) -> bool:
    return all(has_scope(principal, f"{category}:read") for category in FACT_CATEGORIES)

TIMELINE_MEMORY = f"""
SELECT 'm:' || m.id AS id, {MEMORY_AT} AS occurred_at,
    CASE WHEN m.kind IN ('conversation','summary') THEN 'recording'
         WHEN src.kind = 'agent' THEN 'agent' ELSE 'note' END AS kind,
    COALESCE(m.title, '') || ' ' || m.text AS body, src.name AS source, m.created_at AS received_at,
    CASE WHEN src.kind = 'agent' THEN src.name END AS agent, '[]' AS projects
FROM memories m JOIN sources src ON src.id = m.source_id
WHERE ((m.kind IN ('summary','conversation','observation') AND ?)
       OR (m.kind = 'activity' AND ?))
  AND NOT EXISTS (SELECT 1 FROM work_updates w WHERE w.memory_id = m.id)
"""
TIMELINE_WORK = """
SELECT CASE WHEN m.id IS NOT NULL THEN 'm:' || m.id ELSE 'w:' || w.id END AS id,
    w.occurred_at, CASE WHEN w.project_id IS NOT NULL THEN 'project'
         WHEN w.session_id <> '' AND w.report_kind = 'turn' THEN 'dialogue' ELSE 'agent' END AS kind,
    COALESCE(p.display_name || ' ' || p.name || ' ', '') || w.title || ' ' || w.summary,
    w.source_name, w.ingested_at, NULLIF(w.source_name, 'owner'),
    CASE WHEN p.id IS NOT NULL THEN json_array(json_object(
        'id', CAST(p.id AS TEXT), 'name', COALESCE(NULLIF(p.display_name, ''), p.name)
    )) ELSE '[]' END
FROM work_updates w LEFT JOIN memories m ON m.id = w.memory_id
LEFT JOIN work_projects p ON p.id = w.project_id WHERE ?
"""
TIMELINE_FACT = """
SELECT 'f:' || f.id, f.event_at,
    CASE WHEN f.type IN ('todo','commitment','appointment') THEN 'todo'
         WHEN f.category = 'work' THEN 'project'
         WHEN f.type = 'note' AND EXISTS (
             SELECT 1 FROM ctx_fact_entities fe JOIN ctx_entities e ON e.id = fe.entity_id
             WHERE fe.fact_id = f.id AND e.kind = 'person'
         ) THEN 'person' ELSE 'note' END,
    f.statement, f.source_client, f.received_at,
    (SELECT json_object(
        'id', COALESCE(NULLIF(m.token_name, ''), m.source_client),
        'name', COALESCE(NULLIF(m.source_client, ''), m.token_name)
     )
     FROM ctx_evidence ev JOIN ctx_materials m ON m.id = ev.material_id
     WHERE ev.fact_id = f.id AND ev.role = 'supports' AND m.source_type = 'agent'
       AND (? OR m.sensitivity = 'normal')
       AND COALESCE(NULLIF(m.token_name, ''), m.source_client) <> ''
     ORDER BY m.id LIMIT 1),
    (SELECT json_group_array(json_object('id', 'entity:' || e.id, 'name', e.canonical_name))
     FROM ctx_fact_entities fe JOIN ctx_entities e ON e.id = fe.entity_id
     WHERE fe.fact_id = f.id AND e.kind = 'project')
FROM ctx_facts f WHERE f.state IN ('confirmed','done')
"""
TIMELINE_MATERIAL = """
SELECT 'a:' || m.id, m.occurred_at,
    CASE WHEN c.material_id IS NOT NULL THEN 'dialogue' ELSE 'agent' END,
    COALESCE(c.topic || ' ', '') || m.body, COALESCE(NULLIF(m.source_client, ''), m.token_name), m.received_at,
    COALESCE(NULLIF(m.token_name, ''), m.source_client), '[]'
FROM ctx_materials m LEFT JOIN ctx_agent_conversations c ON c.material_id = m.id
WHERE m.source_type = 'agent' AND ? AND (? OR m.sensitivity = 'normal')
"""


def timeline(
    service: MemoryService, principal: Principal, limit: int, offset: int, *,
    date: str, query: str, kind: str, topic: str, person: str, source: str, recordings: bool,
) -> dict[str, Any]:
    service._require(principal, "admin")
    bounds = []
    if date:
        start = datetime.combine(service._date(date), time.min, service.tz)
        if start.date().isoformat() != date:
            from .service import InvalidInput
            raise InvalidInput("date 应为 ISO 日期")
        bounds = [to_iso(start), to_iso(start + timedelta(days=1))]
    if recordings:
        service._require(principal, "transcript:read")
        segments = service.store.transcript_page(
            query=query, since=start if bounds else None, until=start + timedelta(days=1) if bounds else None,
            source=source, limit=limit + 1, offset=offset,
        )
        return {
            "items": [
                {"id": item["id"], "kind": "recording", "occurred_at": item["time"], "memory": item}
                for item in service._transcript_items(segments[:limit])
            ],
            "has_more": len(segments) > limit,
        }
    fact_scope, fact_params = service.context.visibility(principal).clause("f")
    memory = has_scope(principal, "memory:read")
    work = has_scope(principal, "work:read")
    sensitive = has_scope(principal, "sensitive:read")
    clauses = []
    params: list[Any] = [memory, work, work, sensitive, *fact_params, _can_read_materials(principal), sensitive]
    if bounds:
        clauses.append("occurred_at >= ? AND occurred_at < ?")
        params.extend(bounds)
    if kind:
        clauses.append("kind = ?")
        params.append(kind)
    if source:
        clauses.append("""(
            source = ? COLLATE NOCASE OR (kind = 'recording' AND EXISTS (
                SELECT 1 FROM memory_sources ms JOIN sources origin ON origin.id = ms.source_id
                WHERE ms.memory_id = CAST(substr(feed.id, 3) AS INTEGER)
                  AND origin.name = ? COLLATE NOCASE
            ))
        )""")
        params.extend([source, source])
    if query.strip():
        clauses.append("""(instr(lower(body || ' ' || source), lower(?)) > 0 OR EXISTS (
            SELECT 1 FROM memory_tags mt WHERE 'm:' || mt.memory_id = feed.id AND instr(lower(mt.value), lower(?)) > 0
        ))""")
        params.extend([query.strip()] * 2)
    filter_scope, filter_params = service.context.visibility(principal).clause("visible")
    for value, entity_kind, tag_type in ((topic, "project", "topic"), (person, "person", "person")):
        if not value:
            continue
        clauses.append(f"""(
            EXISTS (SELECT 1 FROM memory_tags mt WHERE 'm:' || mt.memory_id = feed.id AND mt.type = ?
                    AND mt.value = ? COLLATE NOCASE)
            OR EXISTS (
                SELECT 1 FROM ctx_fact_entities fe JOIN ctx_entities e ON e.id = fe.entity_id
                JOIN ctx_facts visible ON visible.id = fe.fact_id
                LEFT JOIN ctx_evidence ev ON ev.fact_id = fe.fact_id
                WHERE {filter_scope} AND ('f:' || fe.fact_id = feed.id OR 'a:' || ev.material_id = feed.id)
                  AND (e.kind = ? OR (? = 'topic' AND e.kind = 'topic'))
                  AND (e.canonical_name = ? COLLATE NOCASE OR EXISTS (
                     SELECT 1 FROM ctx_aliases a WHERE a.entity_id = e.id AND a.confirmed = 1
                     AND a.alias = ? COLLATE NOCASE
                  ))
            )
        )""")
        params.extend([tag_type, value, *filter_params, entity_kind, tag_type, value, value])
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    rows = service.store._query(
        "WITH feed(id, occurred_at, kind, body, source, received_at, agent, projects) AS ("
        + " UNION ALL ".join((TIMELINE_MEMORY, TIMELINE_WORK, TIMELINE_FACT + f" AND {fact_scope}", TIMELINE_MATERIAL))
        + ") SELECT * FROM feed" + where + " ORDER BY occurred_at DESC, id DESC LIMIT ? OFFSET ?",
        [*params, limit + 1, offset],
    )
    page = rows[:limit]
    items = {item.id: service._item(item) for item in service.store.get_items([r["id"] for r in page if r["id"].startswith("m:")])}
    entries = []
    for row in page:
        item = dict(row)
        item["occurred_at"] = service._local_iso(row["occurred_at"])
        item["memory"] = items.get(row["id"])
        item["body"] = row["body"].strip()[:600]
        item["projects"] = json.loads(row["projects"])
        if row["agent"]:
            item["agent"] = (
                json.loads(row["agent"]) if row["id"].startswith("f:")
                else {"id": row["agent"], "name": row["source"]}
            )
        entries.append(item)
    return {"items": entries, "has_more": len(rows) > limit}


def project_timeline(service: MemoryService, principal: Principal, entity_id: int, limit: int, offset: int) -> dict[str, Any]:
    from .context.service import NotFound

    service._require(principal, "admin")
    service._require(principal, "work:read")
    ctx = service.context
    entity = ctx.repo.entity(entity_id)
    if entity is None or entity["kind"] != "project":
        raise NotFound()
    visible = ctx.visibility(principal)
    clause, params = visible.clause("f")
    rows = ctx.repo.q(
        "SELECT f.* FROM ctx_fact_entities fe JOIN ctx_facts f ON f.id = fe.fact_id"
        f" WHERE fe.entity_id = ? AND {clause} AND f.state IN ('confirmed','done','superseded','merged','cancelled')"
        " ORDER BY f.event_at DESC, f.id DESC LIMIT ? OFFSET ?",
        [entity["id"], *params, limit + 1, offset],
    )
    if not rows and offset == 0:
        raise NotFound()
    return {"name": entity["canonical_name"], "items": [ctx._hit(row, visible) for row in rows[:limit]],
            "has_more": len(rows) > limit}
