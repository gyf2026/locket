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
    from .store import Principal, Store


_SCHEDULED_TITLE_KEYWORDS = (
    "定时同步", "保活探测", "定时任务", "定时巡检", "定时汇总", "每日跑批", "跑批", "无人值守", "schedule", "cron",
)


def _scheduled_title_expr(expr: str) -> str:
    return "(" + " OR ".join(f"instr(lower({expr}), '{kw}') > 0" for kw in _SCHEDULED_TITLE_KEYWORDS) + ")"


_SCHEDULED_BODY_EXPR = (
    "(instr(m.body, '\"trigger\": \"scheduled\"') > 0 OR instr(m.body, '\"trigger\":\"scheduled\"') > 0)"
)
_SCHEDULED_DIALOGUE_EXPR = (
    f"({_SCHEDULED_BODY_EXPR} OR "
    + _scheduled_title_expr("COALESCE(NULLIF(s.title_hint, ''), NULLIF(s.topic, ''), c.topic, '')")
    + ")"
)
_SCHEDULED_WORK_EXPR = _scheduled_title_expr("COALESCE(NULLIF(w.title, ''), NULLIF(s.topic, ''), '')")

DIALOGUE_ROWS = f"""
dialogues AS (
    SELECT 'a:' || m.id AS id,
        COALESCE(NULLIF(m.token_name, ''), m.source_client) AS agent,
        COALESCE(NULLIF(m.source_client, ''), m.token_name) AS source,
        COALESCE(s.session_id, c.topic_key) AS topic,
        COALESCE(NULLIF(s.title_hint, ''), NULLIF(s.topic, ''), c.topic, '') AS title,
        m.occurred_at, m.received_at, COALESCE(s.summary, c.summary) AS summary,
        CASE WHEN s.retry_at <> '' THEN 'failed'
             WHEN s.material_id IS NOT NULL AND s.summary = '' THEN 'pending' ELSE 'done' END AS state,
        NULL AS memory_id, m.occurred_at = m.received_at AS time_estimated, m.id AS sequence, m.body,
        CASE WHEN {_SCHEDULED_DIALOGUE_EXPR} THEN 1 ELSE 0 END AS is_scheduled,
        (SELECT json_group_array(json_object('id', 'entity:' || linked.id, 'name', linked.canonical_name))
         FROM (
            SELECT DISTINCT e.id, e.canonical_name FROM ctx_evidence ev
            JOIN ctx_facts f ON f.id = ev.fact_id JOIN ctx_fact_entities fe ON fe.fact_id = f.id
            JOIN ctx_entities e ON e.id = fe.entity_id AND e.kind = 'project' AND e.status = 'active'
            WHERE e.id NOT IN (SELECT id FROM journal_session_tasks) AND ev.material_id = m.id AND ev.role = 'supports'
              AND f.category = 'work' AND f.state <> 'retracted'
            UNION
            SELECT DISTINCT e.id, e.canonical_name FROM ctx_material_projects mp
            JOIN ctx_entities e ON e.id = mp.project_id AND e.kind = 'project' AND e.status = 'active'
            WHERE mp.material_id = m.id AND mp.project_id IS NOT NULL
              AND e.id NOT IN (SELECT id FROM journal_session_tasks)
            UNION
            SELECT DISTINCT COALESCE(target.id, e.id) AS id, COALESCE(target.canonical_name, e.canonical_name) AS canonical_name
            FROM json_each(m.reported_items) report
            JOIN json_each(report.value, '$.entities') ref
            JOIN ctx_entities e ON e.kind = 'project'
            LEFT JOIN ctx_entities target ON e.status = 'merged' AND target.id = e.merged_into AND target.status = 'active'
            WHERE json_extract(ref.value, '$.kind') = 'project'
              AND NOT EXISTS (SELECT 1 FROM ctx_material_projects mp WHERE mp.material_id=m.id AND mp.project_id IS NOT NULL)
              AND (e.status = 'active' OR target.id IS NOT NULL)
              AND COALESCE(target.id, e.id) NOT IN (SELECT id FROM journal_session_tasks)
              AND (
                  e.id = json_extract(ref.value, '$.id')
                  OR (json_extract(ref.value, '$.id') IS NULL AND (
                      e.canonical_name = trim(json_extract(ref.value, '$.name')) COLLATE NOCASE
                      OR EXISTS (
                          SELECT 1 FROM ctx_aliases a WHERE a.entity_id = e.id AND a.confirmed = 1
                            AND a.alias = trim(json_extract(ref.value, '$.name')) COLLATE NOCASE
                      )
                  ))
              )
         ) linked) AS projects
    FROM ctx_materials m LEFT JOIN ctx_agent_report_summaries s ON s.material_id = m.id AND s.session_id <> ''
    LEFT JOIN ctx_agent_conversations c ON c.material_id = m.id
    WHERE m.source_type = 'agent' AND (s.material_id IS NOT NULL OR c.material_id IS NOT NULL)
      AND (? OR m.sensitivity = 'normal')
      AND (? OR (? AND json_array_length(m.reported_items) = 0 AND NOT EXISTS (
          SELECT 1 FROM ctx_evidence ev JOIN ctx_facts cf ON cf.id = ev.fact_id
          WHERE ev.material_id = m.id AND cf.category <> 'memory'
      )))
      AND (? OR NOT EXISTS (
          SELECT 1 FROM ctx_evidence ev JOIN ctx_facts cf ON cf.id = ev.fact_id
          WHERE ev.material_id = m.id AND cf.sensitivity <> 'normal'
      ))
    UNION ALL
    SELECT 'w:' || w.id, w.source_name, w.source_name, w.session_id,
        COALESCE(NULLIF(w.title, ''), NULLIF(s.topic, ''), ''), w.occurred_at, w.ingested_at,
        COALESCE(s.summary, ''), CASE WHEN s.retry_at <> '' THEN 'failed'
            WHEN COALESCE(s.summary, '') = '' THEN 'pending' ELSE 'done' END,
        w.memory_id, w.occurred_at_source = 'ingested_fallback', w.id, COALESCE(m.text, w.summary),
        CASE WHEN {_SCHEDULED_WORK_EXPR} THEN 1 ELSE 0 END,
        CASE WHEN p.work_id IS NOT NULL THEN json_array(json_object(
            'id', p.project_id, 'name', p.name
        )) ELSE '[]' END
    FROM work_updates w LEFT JOIN work_agent_session_summaries s ON s.update_id = w.id
    LEFT JOIN memories m ON m.id = w.memory_id
    LEFT JOIN ctx_journal_work_projects p ON p.work_id = w.project_id
    WHERE ? AND w.source_name <> 'owner' AND w.session_id <> '' AND w.report_kind = 'turn'
),
session_projects AS (
    SELECT agent, topic, json_group_array(json_object('id', pid, 'name', pname)) AS projects
    FROM (
        SELECT DISTINCT d.agent, d.topic,
            json_extract(p.value, '$.id') AS pid,
            json_extract(p.value, '$.name') AS pname
        FROM dialogues d, json_each(d.projects) p
        WHERE d.topic <> ''
    )
    GROUP BY agent, topic
)
"""


def dialogue_candidates(store: Store, agent: str) -> list[dict[str, str]]:
    """Recent, non-sensitive session titles from the reporting Agent."""
    rows = store._query(
        "WITH " + DIALOGUE_ROWS + """
        SELECT topic, title FROM (
            SELECT topic, title, occurred_at, sequence, row_number() OVER (
                PARTITION BY topic ORDER BY occurred_at DESC, sequence DESC
            ) AS position
            FROM dialogues WHERE agent = ? AND title <> '' AND is_scheduled = 0
        ) WHERE position = 1 ORDER BY occurred_at DESC, sequence DESC LIMIT 30
        """,
        (False, True, True, False, True, agent),
    )
    return [dict(row) for row in rows]


# The stable credential name scopes session IDs. Display labels may change.
AGENT_ROWS = f"""
project_links AS (
    SELECT m.id AS material_id, p.id AS entity_id, p.canonical_name AS project,
        f.id AS fact_id, f.event_at AS occurred_at,
        row_number() OVER (
            PARTITION BY m.id, p.id ORDER BY f.event_at DESC, f.id DESC
        ) AS position
    FROM ctx_materials m JOIN ctx_evidence e ON e.material_id = m.id
    JOIN ctx_facts f ON f.id = e.fact_id AND f.state <> 'retracted'
    JOIN ctx_fact_entities fe ON fe.fact_id = f.id
    JOIN ctx_entities p ON p.id = fe.entity_id AND p.kind = 'project'
    WHERE p.id NOT IN (SELECT id FROM journal_session_tasks) AND m.source_type = 'agent' AND (? OR f.sensitivity = 'normal')
), reported_roots(id, root, next_id) AS (
    SELECT id, id, merged_into FROM ctx_entities WHERE kind = 'project'
    UNION
    SELECT r.id, e.id, e.merged_into FROM reported_roots r JOIN ctx_entities e ON e.id = r.next_id
), explicit_refs AS (
    SELECT m.id AS material_id, COALESCE(json_extract(report.value, '$.event_at'), m.occurred_at) AS occurred_at,
        json_extract(ref.value, '$.id') AS ref_id, json_extract(ref.value, '$.name') AS ref_name,
        (SELECT CASE WHEN COUNT(*) = 1 THEN MIN(p.canonical_name) END FROM ctx_entities p
         WHERE p.status = 'active' AND p.kind = 'project'
           AND ((json_extract(ref.value, '$.id') IS NOT NULL AND p.id IN (
                    SELECT root FROM reported_roots WHERE id = json_extract(ref.value, '$.id') AND next_id IS NULL))
                OR (json_extract(ref.value, '$.id') IS NULL AND (
                    p.canonical_name = trim(json_extract(ref.value, '$.name')) COLLATE NOCASE OR EXISTS (
                        SELECT 1 FROM ctx_aliases a WHERE a.entity_id = p.id AND a.confirmed = 1
                        AND a.alias = trim(json_extract(ref.value, '$.name')) COLLATE NOCASE))))
           AND (? OR NOT EXISTS (
                SELECT 1 FROM ctx_fact_entities fe JOIN ctx_facts f ON f.id = fe.fact_id
                WHERE fe.entity_id = p.id GROUP BY fe.entity_id HAVING MIN(f.sensitivity = 'sensitive') = 1
           ))) AS canonical_name
    FROM ctx_materials m JOIN json_each(m.reported_items) report
    JOIN json_each(report.value, '$.entities') ref
    WHERE m.source_type = 'agent' AND json_extract(ref.value, '$.kind') = 'project'
      AND NOT EXISTS (SELECT 1 FROM ctx_material_projects mp WHERE mp.material_id=m.id AND m.organize_state='done'
          AND (mp.source='unresolved' OR (mp.project_id IS NOT NULL AND EXISTS (
            SELECT 1 FROM ctx_evidence ev JOIN ctx_fact_entities fe ON fe.fact_id=ev.fact_id
            WHERE ev.material_id=m.id AND fe.entity_id=mp.project_id))))
), explicit_projects AS (
    SELECT r.material_id, COALESCE(r.canonical_name, r.ref_name) AS project,
        NULL AS fact_id, max(r.occurred_at) AS occurred_at
    FROM explicit_refs r
    WHERE NOT EXISTS (SELECT 1 FROM journal_session_tasks t WHERE t.id = r.ref_id OR
        (r.ref_id IS NULL AND t.canonical_name = trim(r.ref_name) COLLATE NOCASE))
      AND length(trim(COALESCE(r.canonical_name, r.ref_name))) > 0
        AND NOT EXISTS (SELECT 1 FROM project_links l WHERE l.material_id = r.material_id AND (
            l.entity_id = r.ref_id
            OR lower(trim(l.project)) = lower(trim(COALESCE(r.canonical_name, r.ref_name)))
            OR EXISTS (SELECT 1 FROM ctx_aliases a WHERE a.entity_id = l.entity_id AND a.confirmed = 1
                AND a.alias = trim(r.ref_name) COLLATE NOCASE)
        ))
    GROUP BY r.material_id, lower(trim(COALESCE(r.canonical_name, r.ref_name)))
), report_projects AS (
    SELECT material_id, project, fact_id, occurred_at FROM project_links WHERE position = 1
    UNION ALL SELECT material_id, project, fact_id, occurred_at FROM explicit_projects
), entries AS (
    SELECT 'a:' || m.id || ':' || COALESCE(CAST(l.fact_id AS TEXT), l.project, '0') AS id,
        COALESCE(NULLIF(m.token_name, ''), m.source_client) AS agent,
        COALESCE(NULLIF(m.source_client, ''), m.token_name) AS source,
        CASE WHEN l.project IS NOT NULL THEN 'project'
             WHEN {_SCHEDULED_BODY_EXPR} THEN 'scheduled'
             ELSE 'unclassified' END AS kind,
        CASE WHEN l.project IS NOT NULL THEN lower(trim(l.project))
             WHEN {_SCHEDULED_BODY_EXPR} THEN lower(trim(COALESCE(NULLIF(summary.title_hint, ''), NULLIF(summary.topic, ''), '定时任务')))
             ELSE '' END AS topic,
        CASE WHEN l.project IS NOT NULL THEN l.project
             WHEN {_SCHEDULED_BODY_EXPR} THEN COALESCE(NULLIF(summary.title_hint, ''), NULLIF(summary.topic, ''), '定时任务')
             ELSE '' END AS title,
        COALESCE(l.occurred_at, m.occurred_at) AS occurred_at, m.received_at,
        COALESCE(NULLIF(ps.summary, ''), CASE WHEN f.origin = 'agent_reported' THEN fs.summary ELSE f.statement END,
            CASE WHEN l.project IS NULL THEN summary.summary ELSE '' END, '') AS summary,
        CASE WHEN l.project IS NULL THEN m.body ELSE f.statement END AS body,
        m.organize_state AS state, f.id AS fact_id, NULL AS memory_id,
        m.occurred_at = m.received_at AND COALESCE(l.occurred_at, m.occurred_at) = m.received_at AS time_estimated
    FROM ctx_materials m LEFT JOIN report_projects l ON l.material_id = m.id
    LEFT JOIN ctx_facts f ON f.id = l.fact_id
    LEFT JOIN ctx_agent_fact_summaries fs ON fs.fact_id = f.id
    LEFT JOIN ctx_agent_report_summaries summary ON summary.material_id = m.id
    LEFT JOIN ctx_agent_project_summaries ps ON ps.material_id = m.id AND ps.project_key = lower(trim(l.project))
    WHERE m.source_type = 'agent' AND (? OR m.sensitivity = 'normal') AND ?
      AND (l.project IS NOT NULL OR NOT EXISTS (SELECT 1 FROM dialogues d WHERE d.id = 'a:' || m.id))
      AND (? OR NOT EXISTS (
          SELECT 1 FROM ctx_evidence ev JOIN ctx_facts cf ON cf.id = ev.fact_id
          WHERE ev.material_id = m.id AND cf.sensitivity <> 'normal'
      ))
    UNION ALL
    SELECT 'w:' || w.id, w.source_name, w.source_name,
        CASE WHEN p.id IS NOT NULL THEN 'project' ELSE 'unclassified' END,
        COALESCE(lower(trim(CASE WHEN j.entity_id IS NOT NULL THEN j.name ELSE p.name END)), ''),
        COALESCE(j.name, ws.topic, ''),
        w.occurred_at, w.ingested_at,
        COALESCE(ws.summary, ''),
        COALESCE(m.text, w.summary),
        CASE WHEN COALESCE(ws.summary, '') = ''
             THEN CASE WHEN ws.retry_at <> '' THEN 'failed' ELSE 'pending' END ELSE 'done' END,
        NULL, w.memory_id, w.occurred_at_source = 'ingested_fallback'
    FROM work_updates w LEFT JOIN work_projects p ON p.id = w.project_id
    LEFT JOIN ctx_journal_work_projects j ON j.work_id = w.project_id
    LEFT JOIN memories m ON m.id = w.memory_id
    LEFT JOIN work_agent_session_summaries ws ON ws.update_id = w.id
    WHERE ? AND w.source_name <> 'owner'
      AND (p.id IS NOT NULL OR w.report_kind <> 'turn' OR w.session_id = '')
    UNION ALL
    SELECT 'm:' || m.id, src.name, src.name, 'unclassified', '', COALESCE(ms.topic, ''),
        COALESCE(m.covers_from, m.created_at), m.created_at, COALESCE(ms.summary, ''), m.text,
        CASE WHEN ms.retry_at <> '' THEN 'failed' WHEN COALESCE(ms.summary, '') = '' THEN 'pending' ELSE 'done' END,
        NULL, m.id,
        m.covers_from IS NULL
    FROM memories m JOIN sources src ON src.id = m.source_id
    LEFT JOIN ctx_agent_memory_summaries ms ON ms.memory_id = m.id
    WHERE src.kind = 'agent'
      AND ((? AND m.kind = 'activity') OR (? AND m.kind = 'observation'))
      AND NOT EXISTS (SELECT 1 FROM work_updates w WHERE w.memory_id = m.id)
    UNION ALL
    SELECT id, agent, source,
        CASE WHEN is_scheduled = 1 THEN 'scheduled' ELSE 'dialogue' END,
        CASE WHEN is_scheduled = 1 THEN COALESCE(NULLIF(lower(trim(title)), ''), NULLIF(topic, ''), 'scheduled') ELSE topic END,
        CASE WHEN is_scheduled = 1 THEN COALESCE(NULLIF(title, ''), '定时任务') ELSE title END,
        occurred_at, received_at,
        summary, body, state, NULL, memory_id, time_estimated
    FROM dialogues
)
"""


def _scheduled_turn_summary(body: str | None) -> str:
    text = (body or "").strip()
    if not text:
        return ""
    idx = text.rfind('{"turn"')
    if idx < 0:
        idx = text.rfind('{ "turn"')
    if idx >= 0:
        try:
            turn = json.loads(text[idx:]).get("turn")
            if isinstance(turn, dict):
                for key in ("reply", "user", "summary"):
                    val = turn.get(key)
                    if isinstance(val, str) and val.strip():
                        return val.strip()[:240]
        except (TypeError, ValueError):
            pass
    return ""


def _entry(service: MemoryService, row: Any, *, full: bool = False) -> dict[str, Any]:
    item = dict(row)
    item["occurred_at"] = service._local_iso(item["occurred_at"])
    item["received_at"] = service._local_iso(item["received_at"])
    if item["kind"] == "scheduled" and not item["summary"] and item.get("body"):
        fallback = _scheduled_turn_summary(item["body"])
        if fallback:
            item["summary"] = fallback
    item["summary"] = item["summary"][:460 if item["kind"] == "dialogue" else 240]
    if not item["summary"] and item["state"] == "done":
        item["state"] = "pending"
    if item.get("memory_id"):
        item["memory_id"] = f"m:{item['memory_id']}"
    if not full or item["body"] is None:
        item.pop("body", None)
    return item


ENTRY_ORDER = "occurred_at DESC, received_at DESC, CAST(substr(id, 3) AS INTEGER) DESC, id DESC"


def agent_index(
    service: MemoryService, principal: Principal, limit: int, offset: int, *,
    agent: str, kind: str, topic: str | None, mcp: bool = False, exclude_projects: bool = False,
    search_terms: tuple[str, ...] = (), project_id: int | None = None, since: str = "", until: str = "",
) -> dict[str, Any]:
    service._require(principal, "memory:read" if mcp else "admin")
    sensitive = has_scope(principal, "sensitive:read")
    work = has_scope(principal, "work:read")
    memory = has_scope(principal, "memory:read")
    all_categories = _can_read_materials(principal)
    params = [
        sensitive, all_categories, memory and kind in ("dialogue", "scheduled"), sensitive, work and (memory or not mcp),
        sensitive, sensitive, sensitive, all_categories, sensitive,
        work and (memory or not mcp), work, memory,
    ]
    sql = "WITH RECURSIVE " + DIALOGUE_ROWS + ", " + AGENT_ROWS
    conditions = []
    if search_terms:
        conditions.append("EXISTS (SELECT 1 FROM json_each(?) t WHERE instr(lower(title||' '||summary),t.value))")
        params.append(json.dumps(search_terms))
    if project_id:
        conditions.append("""EXISTS (SELECT 1 FROM dialogues d, json_each(d.projects) j
            WHERE d.id=entries.id AND json_extract(j.value,'$.id')=?)""")
        params.append(f"entity:{project_id}")
    elif exclude_projects:
        conditions.append("""(kind <> 'dialogue' OR (
            NOT EXISTS (SELECT 1 FROM session_projects sp WHERE sp.agent = entries.agent AND sp.topic = entries.topic)
            AND NOT EXISTS (SELECT 1 FROM dialogues d WHERE d.id = entries.id AND json_array_length(d.projects) > 0)
        ))""")
    if since:
        conditions.append("occurred_at >= ?")
        params.append(since)
    if until:
        conditions.append("occurred_at <= ?")
        params.append(until)
    for name, value in (("agent", agent), ("kind", kind), ("topic", topic)):
        if value is not None and (name == "topic" or value):
            if name == "topic" and kind == "project":
                conditions.append("""(topic = ? OR EXISTS (
                    SELECT 1 FROM ctx_entities p JOIN ctx_aliases a ON a.entity_id = p.id
                    WHERE p.kind = 'project' AND p.status = 'active' AND a.confirmed = 1
                    AND lower(trim(a.alias)) = ? AND lower(trim(p.canonical_name)) = entries.topic
                ))""")
                params.extend((value, value))
            else:
                conditions.append(f"{name} = ?")
                params.append(value)
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    if topic is not None:
        if kind == "dialogue" and not agent and len(service.store._query(
            sql + "SELECT DISTINCT agent FROM entries" + where + " LIMIT 2", params,
        )) > 1:
            from .service import InvalidInput

            raise InvalidInput("多个 Agent 有这个会话主题，查历史时请同时提供 agent 和 topic")
        rows = service.store._query(
            sql + "SELECT * FROM entries" + where + f" ORDER BY {ENTRY_ORDER} LIMIT ? OFFSET ?",
            [*params, limit + 1, offset],
        )
        items = [_entry(service, r, full=all_categories or not r["id"].startswith("a:")) for r in rows[:limit]]
        return {"items": items, "has_more": len(rows) > limit}

    latest = sql + f"""
    , ranked AS (
        SELECT *,
            count(*) OVER (PARTITION BY agent, kind, topic) AS run_count,
            row_number() OVER (
                PARTITION BY agent, kind, topic ORDER BY (kind = 'dialogue' AND summary <> '') DESC, {ENTRY_ORDER}
            ) AS rank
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
    CASE WHEN src.kind = 'agent' THEN COALESCE(ms.summary, '')
         ELSE COALESCE(m.title, '') || ' ' || m.text END AS body,
    src.name AS source, m.created_at AS received_at,
    CASE WHEN src.kind = 'agent' THEN src.name END AS agent, '[]' AS projects, NULL AS dialogue, NULL AS fact_state,
    NULL AS fact_type
FROM memories m JOIN sources src ON src.id = m.source_id
LEFT JOIN ctx_agent_memory_summaries ms ON ms.memory_id = m.id
WHERE ((m.kind IN ('summary','conversation','observation') AND ?)
       OR (m.kind = 'activity' AND ?))
  AND NOT EXISTS (SELECT 1 FROM work_updates w WHERE w.memory_id = m.id)
"""
TIMELINE_WORK = """
SELECT CASE WHEN m.id IS NOT NULL THEN 'm:' || m.id ELSE 'w:' || w.id END AS id,
    w.occurred_at, CASE WHEN w.project_id IS NOT NULL THEN 'project' ELSE 'agent' END AS kind,
    CASE WHEN w.source_name = 'owner' THEN w.summary ELSE COALESCE(ws.summary, '') END,
    w.source_name, w.ingested_at, NULLIF(w.source_name, 'owner'),
    CASE WHEN p.work_id IS NOT NULL THEN json_array(json_object(
        'id', p.project_id, 'name', p.name
    )) ELSE '[]' END, NULL, NULL, NULL
FROM work_updates w LEFT JOIN memories m ON m.id = w.memory_id
LEFT JOIN ctx_journal_work_projects p ON p.work_id = w.project_id
LEFT JOIN work_agent_session_summaries ws ON ws.update_id = w.id WHERE ?
    AND (w.report_kind <> 'turn' OR w.session_id = '' OR w.source_name = 'owner')
"""
FACT_PROJECTS_CTE = """
fact_projects AS (
    SELECT fe.fact_id, e.id, e.canonical_name
    FROM ctx_fact_entities fe JOIN ctx_entities e ON e.id = fe.entity_id
    WHERE e.kind = 'project' AND e.status = 'active'
      AND e.id NOT IN (SELECT id FROM journal_session_tasks)
    UNION
    SELECT ev.fact_id, e.id, e.canonical_name
    FROM ctx_evidence ev
    JOIN ctx_materials m ON m.id = ev.material_id
    JOIN ctx_material_projects mp ON mp.material_id = m.id
    JOIN ctx_entities e ON e.id = mp.project_id
    WHERE ev.role = 'supports' AND m.source_type = 'agent' AND (? OR m.sensitivity = 'normal')
      AND e.kind = 'project' AND e.status = 'active'
      AND e.id NOT IN (SELECT id FROM journal_session_tasks)
    UNION
    SELECT ev.fact_id, CAST(substr(json_extract(pj.value, '$.id'), 8) AS INTEGER),
        json_extract(pj.value, '$.name')
    FROM ctx_evidence ev
    JOIN ctx_materials m ON m.id = ev.material_id
    LEFT JOIN ctx_agent_report_summaries rs ON rs.material_id = m.id AND rs.session_id <> ''
    LEFT JOIN ctx_agent_conversations rc ON rc.material_id = m.id
    JOIN session_projects sp
      ON sp.agent = COALESCE(NULLIF(m.token_name, ''), m.source_client)
     AND sp.topic = COALESCE(rs.session_id, rc.topic_key)
    JOIN json_each(sp.projects) pj
    WHERE ev.role = 'supports' AND m.source_type = 'agent' AND (? OR m.sensitivity = 'normal')
      AND json_extract(pj.value, '$.id') LIKE 'entity:%'
)
"""
TIMELINE_FACT = """
SELECT 'f:' || f.id, f.event_at,
    CASE WHEN f.type IN ('todo','commitment','appointment') THEN 'todo'
         WHEN f.category = 'work' AND EXISTS (
             SELECT 1 FROM fact_projects fp WHERE fp.fact_id = f.id
         ) THEN 'project'
         WHEN f.category = 'work' AND (
             f.origin = 'agent_reported' OR EXISTS (
                 SELECT 1 FROM ctx_evidence ev JOIN ctx_materials m ON m.id = ev.material_id
                 WHERE ev.fact_id = f.id AND ev.role = 'supports' AND m.source_type = 'agent'
             )
         ) THEN 'agent'
         WHEN f.type = 'note' AND EXISTS (
             SELECT 1 FROM ctx_fact_entities fe JOIN ctx_entities e ON e.id = fe.entity_id
             WHERE fe.fact_id = f.id AND e.kind = 'person' AND e.status = 'active'
         ) THEN 'person' ELSE 'note' END,
    CASE WHEN f.origin = 'agent_reported' THEN COALESCE(fs.summary, '') ELSE f.statement END,
    f.source_client, f.received_at,
    (SELECT json_object(
        'id', COALESCE(NULLIF(m.token_name, ''), m.source_client),
        'name', COALESCE(NULLIF(m.source_client, ''), m.token_name)
     )
     FROM ctx_evidence ev JOIN ctx_materials m ON m.id = ev.material_id
     WHERE ev.fact_id = f.id AND ev.role = 'supports' AND m.source_type = 'agent'
       AND (? OR m.sensitivity = 'normal')
       AND COALESCE(NULLIF(m.token_name, ''), m.source_client) <> ''
     ORDER BY m.id LIMIT 1),
    (SELECT json_group_array(json_object('id', 'entity:' || fp.id, 'name', fp.canonical_name))
     FROM fact_projects fp WHERE fp.fact_id = f.id), NULL, f.state, f.type
FROM ctx_facts f LEFT JOIN ctx_agent_fact_summaries fs ON fs.fact_id = f.id
WHERE f.state IN ('confirmed','done')
"""
TIMELINE_MATERIAL = f"""
SELECT 'a:' || m.id, m.occurred_at,
    CASE WHEN {_SCHEDULED_BODY_EXPR} THEN 'scheduled' ELSE 'agent' END,
    COALESCE(s.summary, ''),
    COALESCE(NULLIF(m.source_client, ''), m.token_name), m.received_at,
    COALESCE(NULLIF(m.token_name, ''), m.source_client),
    (SELECT json_group_array(json_object('id','entity:' || e.id,'name',e.canonical_name))
     FROM ctx_material_projects mp JOIN ctx_entities e ON e.id=mp.project_id
     WHERE mp.material_id=m.id AND e.kind='project' AND e.status='active'
       AND e.id NOT IN (SELECT id FROM journal_session_tasks)), NULL, NULL, NULL
FROM ctx_materials m LEFT JOIN ctx_agent_report_summaries s ON s.material_id = m.id
WHERE m.source_type = 'agent' AND ? AND (? OR m.sensitivity = 'normal')
    AND NOT EXISTS (SELECT 1 FROM dialogues d WHERE d.id = 'a:' || m.id)
    AND NOT EXISTS (
        SELECT 1 FROM ctx_evidence ev JOIN ctx_facts f ON f.id = ev.fact_id
        WHERE ev.material_id = m.id AND f.state IN ('confirmed','done') AND {{fact_scope}}
    )
"""
TIMELINE_DIALOGUE = """
SELECT t.id, t.occurred_at,
    CASE WHEN t.is_scheduled = 1 THEN 'scheduled' ELSE 'dialogue' END,
    t.summary, t.source, t.received_at, t.agent,
    COALESCE(sp.projects, t.projects) AS projects,
    json_object('topic', CASE WHEN t.is_scheduled = 1 THEN COALESCE(NULLIF(lower(trim(t.title)), ''), NULLIF(t.topic, ''), 'scheduled') ELSE t.topic END, 'title', t.title, 'state', t.state),
    NULL, NULL
FROM (
    SELECT *, row_number() OVER (
        PARTITION BY agent, topic ORDER BY (summary <> '') DESC, occurred_at DESC, received_at DESC, sequence DESC, id DESC
    ) AS position FROM dialogues
) t
LEFT JOIN session_projects sp ON sp.agent = t.agent AND sp.topic = t.topic
WHERE t.position = 1
"""


def timeline(
    service: MemoryService, principal: Principal, limit: int, offset: int, *,
    date: str, query: str, kind: str, topic: str, person: str, source: str, recordings: bool,
    include_done: bool = False,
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
    all_categories = _can_read_materials(principal)
    params: list[Any] = [
        sensitive, all_categories, memory, sensitive, work,
        sensitive, sensitive,
        memory, work, work, sensitive, *fact_params, all_categories, sensitive, *fact_params,
    ]
    if bounds:
        clauses.append("occurred_at >= ? AND occurred_at < ?")
        params.extend(bounds)
    if kind == "project":
        clauses.append("(kind = 'project' OR (kind = 'dialogue' AND json_array_length(projects) > 0))")
    elif kind == "dialogue":
        clauses.append("kind = 'dialogue' AND json_array_length(projects) = 0")
    elif kind == "todo":
        clauses.append("kind = 'todo'")
        if not include_done:
            from .current_items import projection
            with service.store._lock:
                outdated = projection(service.store._conn, service.context.visibility(principal))[1]
            clauses.append("(fact_state IS NULL OR fact_state <> 'done')")
            if outdated:
                clauses.append(
                    "NOT (feed.id LIKE 'f:%' AND CAST(substr(feed.id, 3) AS INTEGER) IN (SELECT value FROM json_each(?)))"
                )
                params.append(json.dumps(sorted(outdated)))
    elif kind:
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
        clauses.append("""(
            instr(lower(body || ' ' || source || ' ' || COALESCE(json_extract(dialogue, '$.title'), '')), lower(?)) > 0
            OR EXISTS (SELECT 1 FROM json_each(projects) project
                WHERE instr(lower(json_extract(project.value, '$.name')), lower(?)) > 0)
            OR EXISTS (SELECT 1 FROM memory_tags mt WHERE 'm:' || mt.memory_id = feed.id
                AND instr(lower(mt.value), lower(?)) > 0)
        )""")
        params.extend([query.strip()] * 3)
    filter_scope, filter_params = service.context.visibility(principal).clause("visible")
    for value, entity_kind, tag_type in ((topic, "project", "topic"), (person, "person", "person")):
        if not value:
            continue
        clauses.append(f"""(
            EXISTS (SELECT 1 FROM memory_tags mt WHERE 'm:' || mt.memory_id = feed.id AND mt.type = ?
                    AND mt.value = ? COLLATE NOCASE)
            OR (? = 'topic' AND EXISTS (
                SELECT 1 FROM json_each(projects) project
                WHERE json_extract(project.value, '$.name') = ? COLLATE NOCASE OR EXISTS (
                    SELECT 1 FROM ctx_aliases a WHERE a.confirmed = 1 AND a.alias = ? COLLATE NOCASE
                      AND 'entity:' || a.entity_id = json_extract(project.value, '$.id')
                )
            ))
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
        params.extend([tag_type, value, tag_type, value, value, *filter_params, entity_kind, tag_type, value, value])
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    rows = service.store._query(
        "WITH " + DIALOGUE_ROWS + ", " + FACT_PROJECTS_CTE
        + ", feed(id, occurred_at, kind, body, source, received_at, agent, projects, dialogue, fact_state, fact_type) AS ("
        + " UNION ALL ".join((TIMELINE_MEMORY, TIMELINE_WORK, TIMELINE_FACT + f" AND {fact_scope}",
                              TIMELINE_MATERIAL.format(fact_scope=fact_scope), TIMELINE_DIALOGUE))
        + ") SELECT * FROM feed" + where + " ORDER BY occurred_at DESC, id DESC LIMIT ? OFFSET ?",
        [*params, limit + 1, offset],
    )
    page = rows[:limit]
    items = {item.id: service._item(item) for item in service.store.get_items([r["id"] for r in page if r["id"].startswith("m:")])}
    # Link only visible progress supported by this exact report. The UI groups
    # after applying hidden-item preferences, including across loaded pages.
    reports = [int(r["id"][2:]) for r in page if r["kind"] == "dialogue" and r["id"].startswith("a:")]
    progress: dict[int, list[str]] = {}
    if reports and work and kind in ("", "project") and not query.strip():
        for link in service.store._query(f"""
            SELECT DISTINCT ev.material_id, f.id FROM ctx_evidence ev
            JOIN ctx_facts f ON f.id = ev.fact_id
            WHERE ev.material_id IN (SELECT value FROM json_each(?)) AND ev.role = 'supports'
              AND f.type = 'progress' AND f.state IN ('confirmed','done') AND {fact_scope}
              AND NOT EXISTS (SELECT 1 FROM ctx_evidence other WHERE other.fact_id = f.id
                              AND other.role = 'supports' AND other.material_id <> ev.material_id)
        """, [json.dumps(reports), *fact_params]):
            progress.setdefault(link["material_id"], []).append(f"f:{link['id']}")
    scheduled_fallback: dict[int, str] = {}
    missing_sched = [
        int(row["id"][2:]) for row in page
        if row["kind"] == "scheduled" and not (row["body"] or "").strip() and row["id"].startswith("a:")
    ]
    if missing_sched:
        for mat in service.store._query(
            "SELECT id, body FROM ctx_materials WHERE id IN (SELECT value FROM json_each(?))",
            [json.dumps(missing_sched)],
        ):
            summary = _scheduled_turn_summary(mat["body"])
            if summary:
                scheduled_fallback[int(mat["id"])] = summary
    entries = []
    for row in page:
        item = dict(row)
        item["occurred_at"] = service._local_iso(row["occurred_at"])
        item["memory"] = items.get(row["id"])
        item["body"] = row["body"].strip()[:600]
        if row["kind"] == "scheduled" and not item["body"] and row["id"].startswith("a:"):
            item["body"] = scheduled_fallback.get(int(row["id"][2:]), "")
        item["projects"] = json.loads(row["projects"])
        item["dialogue"] = json.loads(row["dialogue"]) if row["dialogue"] else None
        if row["fact_type"]:
            item["fact_type"] = row["fact_type"]
        if item["dialogue"] and row["kind"] == "scheduled" and item["body"] and item["dialogue"].get("state") == "pending":
            item["dialogue"]["state"] = "done"
        if item["dialogue"] and row["id"].startswith("a:") and (links := progress.get(int(row["id"][2:]))):
            item["dialogue"]["progress_ids"] = links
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
