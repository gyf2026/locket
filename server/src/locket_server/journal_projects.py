"""Project cards, history and user-confirmed merges in the memory journal."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from typing import TYPE_CHECKING, Any

from .context.project_identity import add_project_name, rename_project
from .context.repo import norm
from .context.review import merge_project_entities_tx

if TYPE_CHECKING:
    from .service import MemoryService
    from .store import Principal


# All work report paths use the same project identity after a journal merge.
_REPORTS = """
SELECT j.project_id, 'w:' || w.id AS id, NULL AS fact_id,
    CASE WHEN w.memory_id IS NOT NULL THEN 'm:' || w.memory_id END AS memory_id,
    NULLIF(w.source_name, 'owner') AS agent, w.client_type AS client, w.source_name AS source,
    w.occurred_at, w.ingested_at AS received_at, COALESCE(NULLIF(ws.summary, ''), w.summary) AS summary,
    'confirmed' AS state, w.merged_sources_json AS contributors, w.id AS sequence,
    COALESCE(w.session_id, '') AS session_id,
    COALESCE(NULLIF(w.title, ''), NULLIF(ws.topic, ''), '') AS session_title
FROM work_updates w JOIN ctx_journal_work_projects j ON j.work_id = w.project_id
LEFT JOIN work_agent_session_summaries ws ON ws.update_id = w.id
UNION ALL
SELECT 'entity:' || e.id, 'fact:' || f.id, f.id, NULL,
    COALESCE(NULLIF(m.token_name, ''), NULLIF(m.source_client, '')),
    COALESCE(t.client, ''), COALESCE(NULLIF(m.source_client, ''), m.token_name, f.source_client),
    f.event_at, COALESCE(m.received_at, f.received_at),
    COALESCE(NULLIF(fs.summary, ''), f.statement), f.state, '[]', COALESCE(m.id, f.id),
    COALESCE(NULLIF(rs.session_id, ''), NULLIF(rc.topic_key, ''), ''),
    COALESCE(NULLIF(rs.title_hint, ''), NULLIF(rs.topic, ''), NULLIF(rc.topic, ''), '')
FROM ctx_fact_entities fe JOIN ctx_entities e ON e.id = fe.entity_id
JOIN ctx_facts f ON f.id = fe.fact_id
LEFT JOIN ctx_agent_fact_summaries fs ON fs.fact_id = f.id
LEFT JOIN ctx_materials m ON m.id = (
    SELECT ev.material_id FROM ctx_evidence ev JOIN ctx_materials source ON source.id = ev.material_id
    WHERE ev.fact_id = f.id AND ev.role = 'supports' AND source.source_type = 'agent'
      AND (? OR source.sensitivity = 'normal')
    ORDER BY source.received_at DESC, source.id DESC LIMIT 1
)
LEFT JOIN ctx_agent_report_summaries rs ON rs.material_id = m.id
LEFT JOIN ctx_agent_conversations rc ON rc.material_id = m.id
LEFT JOIN tokens t ON t.name = m.token_name
WHERE e.kind = 'project' AND e.status = 'active' AND {scope}
"""

_FORMAL = "state IN ('confirmed','done','superseded','merged','cancelled')"
_KEEPALIVE_RE = re.compile(r"保活探测|PING-OK|保活通过|保活正常|DSH\s+schedule", re.I)
_FAULT_RE = re.compile(r"报错|失败|异常|超时|\b(?:429|500|502|503|504|error|fail)\b", re.I)

_MATERIAL_PROJECT_FACTS = """
UNION ALL
SELECT DISTINCT 'entity:' || e.id, 'fact:' || f.id, f.id, NULL,
    COALESCE(NULLIF(m.token_name, ''), NULLIF(m.source_client, '')),
    COALESCE(t.client, ''), COALESCE(NULLIF(m.source_client, ''), m.token_name, f.source_client),
    f.event_at, COALESCE(m.received_at, f.received_at),
    COALESCE(NULLIF(fs.summary, ''), f.statement), f.state, '[]', COALESCE(m.id, f.id),
    COALESCE(NULLIF(rs.session_id, ''), NULLIF(rc.topic_key, ''), ''),
    COALESCE(NULLIF(rs.title_hint, ''), NULLIF(rs.topic, ''), NULLIF(rc.topic, ''), '')
FROM ctx_facts f
JOIN ctx_evidence mev ON mev.fact_id = f.id AND mev.role = 'supports'
JOIN ctx_material_projects mp ON mp.material_id = mev.material_id
JOIN ctx_materials pm ON pm.id = mp.material_id AND pm.source_type = 'agent'
JOIN ctx_entities e ON e.id = mp.project_id
LEFT JOIN ctx_agent_fact_summaries fs ON fs.fact_id = f.id
LEFT JOIN ctx_materials m ON m.id = (
    SELECT ev.material_id FROM ctx_evidence ev JOIN ctx_materials source ON source.id = ev.material_id
    WHERE ev.fact_id = f.id AND ev.role = 'supports' AND source.source_type = 'agent'
      AND (? OR source.sensitivity = 'normal')
    ORDER BY source.received_at DESC, source.id DESC LIMIT 1
)
LEFT JOIN ctx_agent_report_summaries rs ON rs.material_id = m.id
LEFT JOIN ctx_agent_conversations rc ON rc.material_id = m.id
LEFT JOIN tokens t ON t.name = m.token_name
WHERE f.category = 'work'
  AND e.kind = 'project' AND e.status = 'active'
  AND e.id NOT IN (SELECT id FROM journal_session_tasks)
  AND (? OR pm.sensitivity = 'normal')
  AND NOT EXISTS (
      SELECT 1 FROM ctx_fact_entities fe2
      WHERE fe2.fact_id = f.id AND fe2.entity_id = e.id
  )
  AND {scope}
"""

_MATERIAL_PROJECT_DIALOGUES = """
UNION ALL
SELECT DISTINCT 'entity:' || e.id, 'a:' || m.id, NULL, NULL,
    COALESCE(NULLIF(m.token_name, ''), NULLIF(m.source_client, '')),
    COALESCE(t.client, ''), COALESCE(NULLIF(m.source_client, ''), m.token_name),
    m.occurred_at, m.received_at,
    COALESCE(NULLIF(rs.summary, ''), NULLIF(rc.summary, ''), ''),
    'confirmed', '[]', m.id,
    COALESCE(NULLIF(rs.session_id, ''), NULLIF(rc.topic_key, ''), ''),
    COALESCE(NULLIF(rs.title_hint, ''), NULLIF(rs.topic, ''), NULLIF(rc.topic, ''), '')
FROM ctx_material_projects mp
JOIN ctx_entities e ON e.id = mp.project_id
JOIN ctx_materials m ON m.id = mp.material_id
LEFT JOIN ctx_agent_report_summaries rs ON rs.material_id = m.id
LEFT JOIN ctx_agent_conversations rc ON rc.material_id = m.id
LEFT JOIN tokens t ON t.name = m.token_name
WHERE m.source_type = 'agent' AND m.organize_state = 'done'
  AND e.kind = 'project' AND e.status = 'active'
  AND e.id NOT IN (SELECT id FROM journal_session_tasks)
  AND (rs.material_id IS NOT NULL OR rc.material_id IS NOT NULL)
  AND COALESCE(NULLIF(rs.summary, ''), NULLIF(rc.summary, ''), '') <> ''
  AND NOT {scheduled_body}
  AND NOT {scheduled_title}
  AND (? OR (m.sensitivity = 'normal' AND NOT EXISTS (
      SELECT 1 FROM ctx_evidence ev JOIN ctx_facts cf ON cf.id = ev.fact_id
      WHERE ev.material_id = m.id AND cf.sensitivity <> 'normal'
  )))
  AND NOT EXISTS (
      SELECT 1 FROM ctx_evidence ev JOIN ctx_facts cf ON cf.id = ev.fact_id
      LEFT JOIN ctx_fact_entities fe ON fe.fact_id = cf.id
      WHERE ev.material_id = m.id AND cf.state IN ('confirmed','done','superseded','merged','cancelled')
        AND (fe.entity_id = e.id OR cf.category = 'work')
  )
"""


def _is_routine_keepalive(summary: str | None) -> bool:
    text = (summary or "").strip()
    return bool(text and _KEEPALIVE_RE.search(text) and not _FAULT_RE.search(text))

_EXPLICIT_REPORTS = """
SELECT DISTINCT 'entity:' || :entity AS project_id,
    'a:' || m.id AS id, NULL AS fact_id, NULL AS memory_id,
    COALESCE(NULLIF(m.token_name, ''), NULLIF(m.source_client, '')) AS agent,
    COALESCE(t.client, '') AS client, COALESCE(NULLIF(m.source_client, ''), m.token_name) AS source,
    COALESCE(json_extract(item.value, '$.event_at'), m.occurred_at) AS occurred_at,
    m.received_at, json_extract(item.value, '$.statement') AS summary,
    CASE WHEN m.organize_state = 'done' THEN 'proposed' ELSE m.organize_state END AS state,
    '[]' AS contributors, m.id AS sequence,
    COALESCE(rs.session_id, '') AS session_id,
    COALESCE(NULLIF(rs.title_hint, ''), NULLIF(rs.topic, ''), '') AS session_title
FROM ctx_materials m JOIN json_each(m.reported_items) item
JOIN json_each(item.value, '$.entities') ref LEFT JOIN tokens t ON t.name = m.token_name
LEFT JOIN ctx_agent_report_summaries rs ON rs.material_id = m.id
WHERE m.source_type = 'agent' AND (:sensitive OR m.sensitivity = 'normal')
  AND NOT EXISTS (SELECT 1 FROM ctx_material_projects mp WHERE mp.material_id=m.id
                  AND mp.project_id IS NOT NULL AND mp.project_id<>:entity)
  AND json_extract(item.value, '$.type') IN ('goal','progress','decision','blocker','next')
  AND json_extract(ref.value, '$.kind') = 'project'
  AND (
      json_extract(ref.value, '$.id') IN (SELECT id FROM project_ids)
      OR (json_extract(ref.value, '$.id') IS NULL AND lower(trim(json_extract(ref.value, '$.name')))
          IN (SELECT name FROM project_names))
  )
  AND NOT EXISTS (
      SELECT 1 FROM ctx_evidence ev JOIN ctx_fact_entities fe ON fe.fact_id = ev.fact_id
      WHERE ev.material_id = m.id AND fe.entity_id = :entity
  )
"""


def _reports(service: MemoryService, p: Principal) -> tuple[str, list[Any]]:
    from .journal_browse import _SCHEDULED_BODY_EXPR, _can_read_materials, _scheduled_title_expr

    vis = service.context.visibility(p)
    scope, params = vis.clause("f")
    sql = _REPORTS.format(scope=scope)
    query_params: list[Any] = [vis.sensitive, *params]
    if not p.bounded:
        sql += _MATERIAL_PROJECT_FACTS.format(scope=scope)
        query_params.extend([vis.sensitive, vis.sensitive, *params])
        if _can_read_materials(p):
            sql += _MATERIAL_PROJECT_DIALOGUES.format(
                scheduled_body=_SCHEDULED_BODY_EXPR,
                scheduled_title=_scheduled_title_expr(
                    "COALESCE(NULLIF(rs.title_hint, ''), NULLIF(rs.topic, ''), NULLIF(rc.topic, ''), '')"
                ),
            )
            query_params.append(vis.sensitive)
    return sql, query_params


def _require(service: MemoryService, p: Principal) -> None:
    if "project:manage" in p.scopes and not p.bounded:
        service._require(p, "work:write")
    else:
        service._require(p, "admin")
    service._require(p, "work:read")


def _project(service: MemoryService, p: Principal, conn: sqlite3.Connection, key: str) -> dict[str, Any]:
    from .service import InvalidInput

    raw_id = key.removeprefix("entity:")
    row_id = int(raw_id) if raw_id.isascii() and raw_id.isdigit() and len(raw_id) <= 19 else 0
    if not 0 < row_id < 2**63:
        raise InvalidInput("找不到项目，请刷新后重试。")
    if key.startswith("entity:"):
        entity = service.context.repo.entity(row_id)
        visited = set()
        while entity and entity["kind"] == "project" and entity["merged_into"] and entity["id"] not in visited:
            visited.add(entity["id"])
            entity = service.context.repo.entity(entity["merged_into"])
        if (entity is not None and entity["kind"] == "project" and entity["status"] == "active"
                and (service.context.resolver._has_visible_or_no_facts(entity["id"], service.context.visibility(p))
                     or conn.execute("SELECT 1 FROM ctx_journal_work_projects WHERE entity_id = ? LIMIT 1",
                                     (entity["id"],)).fetchone())):
            return {"id": f"entity:{entity['id']}", "name": entity["canonical_name"], "entity_id": entity["id"]}
    else:
        legacy = conn.execute("SELECT * FROM work_projects WHERE id = ?", (row_id,)).fetchone()
        if legacy is not None:
            legacy = service.store._canonical_project_tx(conn, legacy)
            row = conn.execute("SELECT * FROM ctx_journal_work_projects WHERE work_id = ?", (legacy["id"],)).fetchone()
            return {"id": row["project_id"], "name": row["name"], "entity_id": row["entity_id"], "work_id": row["work_id"]}
    raise InvalidInput("找不到项目，请刷新后重试。")


def _pair(service: MemoryService, p: Principal, conn: sqlite3.Connection, source: str, target: str) -> tuple[dict, dict]:
    from .service import InvalidInput

    drop, keep = (_project(service, p, conn, key) for key in (source, target))
    if drop["id"] != source or keep["id"] != target or source == target:
        raise InvalidInput("项目已变更，请刷新后重新选择合并对象。")
    return drop, keep


_SYNTHETIC_TITLE_RE = re.compile(r"^title:[0-9a-f]{32,}$", re.I)
_STANDALONE_SESSION = "__standalone__"


def _clean_session_title(title: str | None) -> str:
    text = (title or "").strip()
    if not text or _SYNTHETIC_TITLE_RE.match(text):
        return ""
    return text


def _present(service: MemoryService, row: sqlite3.Row, resolved_titles: dict[tuple[str, str], str] | None = None) -> dict[str, Any]:
    keys = set(row.keys())
    sid = str(row["session_id"] or "") if "session_id" in keys else ""
    stitle = _clean_session_title(str(row["session_title"] or "")) if "session_title" in keys else ""
    if sid and not stitle and resolved_titles is not None:
        stitle = resolved_titles.get((str(row["agent"] or ""), sid), "")
    return {
        **{key: row[key] for key in ("id", "fact_id", "memory_id", "agent", "client", "source", "state")},
        "summary": row["summary"][:460],
        "occurred_at": service._local_iso(row["occurred_at"]),
        "received_at": service._local_iso(row["received_at"]),
        "session_id": sid,
        "session_title": stitle,
    }


def catalog(service: MemoryService, p: Principal) -> dict[str, Any]:
    _require(service, p)
    reports, params = _reports(service, p)
    from .current_items import projection
    with service.store._lock:
        obsolete = projection(service.store._conn, service.context.visibility(p))[1]
    params.append(json.dumps(list(obsolete)))
    rows = service.store._query(
        f"""WITH reports AS ({reports}), newest AS (
            SELECT *, ROW_NUMBER() OVER (
                PARTITION BY project_id
                ORDER BY (state IN ('confirmed','done')) DESC, occurred_at DESC, sequence DESC, id DESC
            ) AS position
            FROM reports WHERE state NOT IN ('retracted', 'disputed')
              AND (fact_id IS NULL OR fact_id NOT IN (
                SELECT id FROM ctx_facts WHERE type='blocker' AND id IN (SELECT value FROM json_each(?))))
        ), projects AS (
            SELECT j.project_id AS id, j.name FROM ctx_journal_work_projects j
            JOIN work_projects w ON w.id = j.work_id WHERE j.entity_id IS NULL AND w.status = 'active'
            AND NOT EXISTS (SELECT 1 FROM project_merges m WHERE m.source_id = w.id AND m.undone_at IS NULL)
            UNION ALL
            SELECT 'entity:' || e.id, e.canonical_name FROM ctx_entities e
            WHERE e.kind = 'project' AND e.status = 'active' AND e.id NOT IN (SELECT id FROM journal_session_tasks) AND (
                EXISTS (SELECT 1 FROM reports r WHERE r.project_id = 'entity:' || e.id AND r.state <> 'retracted')
                OR EXISTS (SELECT 1 FROM ctx_journal_work_projects j JOIN work_projects w ON w.id = j.work_id
                           WHERE j.entity_id = e.id AND w.status = 'active')
            )
        )
        SELECT p.*, n.id AS report_id, n.memory_id, n.occurred_at, n.summary, n.state AS report_state,
            EXISTS (
                SELECT 1 FROM ctx_fact_entities fe JOIN ctx_facts f ON f.id = fe.fact_id
                WHERE 'entity:' || fe.entity_id = p.id
                  AND (f.state = 'disputed' OR (f.state = 'proposed' AND (f.conflict_of IS NOT NULL OR f.sensitivity = 'sensitive')))
            ) OR EXISTS (
                SELECT 1 FROM ctx_project_reviews pr JOIN ctx_entities k ON k.id = pr.keep_id JOIN ctx_entities d ON d.id = pr.drop_id
                WHERE pr.status = 'pending' AND pr.reason <> '' AND k.status = 'active' AND d.status = 'active'
                  AND ('entity:' || pr.keep_id = p.id OR 'entity:' || pr.drop_id = p.id)
            ) AS needs_review
        FROM projects p
        LEFT JOIN newest n ON n.project_id = p.id AND n.position = 1
        ORDER BY n.occurred_at DESC, p.name, p.id""", params,
    )
    return {"items": [{**dict(row), "needs_review": bool(row["needs_review"]), "occurred_at": service._local_iso(row["occurred_at"])} for row in rows]}


def detail(
    service: MemoryService,
    p: Principal,
    key: str,
    limit: int,
    offset: int,
    *,
    session: str | None = None,
    session_agent: str | None = None,
) -> dict[str, Any]:
    _require(service, p)
    with service.store._lock:
        project = _project(service, p, service.store._conn, key)
        reports, params = _reports(service, p)
        from .journal_browse import _can_read_materials
        raw = _can_read_materials(p) and not p.bounded
        sensitive = service.context.visibility(p).sensitive
        # Include unorganized turns explicitly assigned to the project. Never infer
        # membership from an Agent or session alone.
        if raw and project["entity_id"]:
            reports += """ UNION ALL
                SELECT 'entity:' || p.id,'a:'||m.id,NULL,NULL,m.token_name,'',m.source_client,
                  m.occurred_at,m.received_at,COALESCE(a.summary,''),m.organize_state,'[]',m.id,
                  COALESCE(a.session_id,''),
                  COALESCE(NULLIF(a.title_hint,''),NULLIF(a.topic,''),'')
                FROM ctx_materials m JOIN ctx_entities p ON p.id=?
                LEFT JOIN ctx_agent_report_summaries a ON a.material_id=m.id
                WHERE m.source_type='agent' AND m.organize_state IN ('pending','failed')
                  AND (? OR m.sensitivity='normal') AND EXISTS (
                    SELECT 1 FROM json_each(m.reported_items) i JOIN json_each(i.value,'$.entities') ref
                    WHERE json_extract(ref.value,'$.kind')='project' AND
                      (json_extract(ref.value,'$.id')=p.id OR (json_extract(ref.value,'$.id') IS NULL AND
                       lower(trim(json_extract(ref.value,'$.name')))=lower(trim(p.canonical_name)) AND
                       NOT EXISTS(SELECT 1 FROM ctx_entities other WHERE other.kind='project'
                         AND other.id<>p.id AND other.status='active'
                         AND lower(trim(other.canonical_name))=lower(trim(p.canonical_name))))))"""
            params.extend([project["entity_id"], sensitive])
        ranked_cte = f"""WITH reports AS ({reports}), selected AS (
              SELECT r.*, m.body, m.id material_id FROM reports r
              LEFT JOIN ctx_materials m ON m.id=r.sequence AND ?
                AND (r.id='a:'||m.id OR EXISTS(SELECT 1 FROM ctx_evidence v WHERE v.material_id=m.id
                     AND v.fact_id=r.fact_id AND v.role='supports'))
                AND m.source_type='agent' AND (? OR (m.sensitivity='normal' AND NOT EXISTS (
                  SELECT 1 FROM ctx_evidence v JOIN ctx_facts f ON f.id=v.fact_id
                  WHERE v.material_id=m.id AND f.sensitivity<>'normal')))
              WHERE project_id=? AND ({_FORMAL} OR r.id LIKE 'a:%')
            ), ranked AS (
              SELECT *, group_concat(id) OVER (PARTITION BY COALESCE('a:'||material_id,id)) aliases,
                row_number() OVER (PARTITION BY COALESCE('a:'||material_id,id)
                 ORDER BY occurred_at DESC,id DESC) position FROM selected
            )"""
        base_params = [*params, raw, sensitive, project["id"]]
        meta_rows = service.store._query(
            f"""{ranked_cte}
            SELECT agent, source, client, occurred_at, summary, session_id, session_title, sequence, id
            FROM ranked WHERE position=1
            ORDER BY occurred_at DESC, sequence DESC, id DESC""",
            base_params,
        )
        session_buckets: dict[tuple[str, str], dict[str, Any]] = {}
        first_at: str | None = None
        last_at: str | None = None
        for row in meta_rows:
            occ = row["occurred_at"]
            if occ:
                if first_at is None or occ < first_at:
                    first_at = occ
                if last_at is None or occ > last_at:
                    last_at = occ
            sid = str(row["session_id"] or "")
            agent_key = str(row["agent"] or "") if sid else ""
            bkey = (agent_key, sid)
            stitle = _clean_session_title(str(row["session_title"] or ""))
            bucket = session_buckets.get(bkey)
            if bucket is None:
                session_buckets[bkey] = {
                    "session_id": sid,
                    "title": stitle,
                    "agent": agent_key,
                    "source": str(row["source"] or row["agent"] or "") if sid else "",
                    "client": str(row["client"] or "") if sid else "",
                    "count": 1,
                    "first_raw": occ,
                    "last_raw": occ,
                    "latest_summary": str(row["summary"] or "")[:240],
                }
            else:
                bucket["count"] += 1
                if not bucket["title"] and stitle:
                    bucket["title"] = stitle
                if occ and (not bucket["first_raw"] or occ < bucket["first_raw"]):
                    bucket["first_raw"] = occ
                if occ and (not bucket["last_raw"] or occ > bucket["last_raw"]):
                    bucket["last_raw"] = occ
                if not bucket["latest_summary"] and row["summary"]:
                    bucket["latest_summary"] = str(row["summary"])[:240]
        resolved_titles = {bkey: b["title"] for bkey, b in session_buckets.items() if bkey[1] and b["title"]}
        named_sessions = [
            {
                "session_id": b["session_id"],
                "title": b["title"],
                "agent": b["agent"],
                "source": b["source"],
                "client": b["client"],
                "count": b["count"],
                "first_occurred_at": service._local_iso(b["first_raw"]) if b["first_raw"] else None,
                "last_occurred_at": service._local_iso(b["last_raw"]) if b["last_raw"] else None,
                "latest_summary": b["latest_summary"],
            }
            for bkey, b in session_buckets.items()
            if bkey[1]
        ]
        named_sessions.sort(key=lambda s: s["last_occurred_at"] or "", reverse=True)
        standalone_bucket = session_buckets.get(("", ""))
        sessions = list(named_sessions)
        if standalone_bucket is not None:
            sessions.append({
                "session_id": "",
                "title": "",
                "agent": "",
                "source": "",
                "client": "",
                "count": standalone_bucket["count"],
                "first_occurred_at": service._local_iso(standalone_bucket["first_raw"]) if standalone_bucket["first_raw"] else None,
                "last_occurred_at": service._local_iso(standalone_bucket["last_raw"]) if standalone_bucket["last_raw"] else None,
                "latest_summary": standalone_bucket["latest_summary"],
            })

        item_filter = ""
        item_params: list[Any] = list(base_params)
        if session == _STANDALONE_SESSION:
            item_filter = " AND COALESCE(session_id, '') = ''"
        elif session:
            item_filter = " AND session_id = ?"
            item_params.append(session)
            if session_agent is not None:
                item_filter += " AND COALESCE(agent, '') = ?"
                item_params.append(session_agent)
        item_params.extend([limit + 1, offset])
        rows = service.store._query(
            f"""{ranked_cte}
            SELECT * FROM ranked WHERE position=1{item_filter}
              ORDER BY occurred_at DESC, sequence DESC, id DESC LIMIT ? OFFSET ?""",
            item_params,
        )
        result = _preview_side(service, p, project)
        overview: dict[str, Any] = {
            "total_items": len(meta_rows),
            "session_count": len(named_sessions),
            "first_occurred_at": service._local_iso(first_at) if first_at else None,
            "last_occurred_at": service._local_iso(last_at) if last_at else None,
        }
        if project["entity_id"] is not None:
            ent = service.context.repo.entity(project["entity_id"])
            if ent is not None:
                try:
                    attrs = json.loads(ent["attrs"] or "{}")
                except (TypeError, ValueError):
                    attrs = {}
                if isinstance(attrs, dict):
                    for field in ("goal", "stage", "description"):
                        val = attrs.get(field)
                        if isinstance(val, str) and val.strip():
                            overview[field] = val.strip()
        result["overview"] = overview
        result["sessions"] = sessions
    return {
        **result,
        "items": [
            {**_present(service, row, resolved_titles), "reports": row["aliases"].split(","), **({"body": row["body"]} if row["body"] else {})}
            for row in rows[:limit]
        ],
        "has_more": len(rows) > limit,
    }


def _preview_side(service: MemoryService, p: Principal, project: dict) -> dict[str, Any]:
    reports, params = _reports(service, p)
    rows = service.store._query(
        f"""WITH reports AS ({reports}), selected AS (
            SELECT * FROM reports WHERE project_id = ? AND state <> 'retracted'
        ), clients AS (
            SELECT selected.* FROM selected WHERE agent IS NOT NULL
            UNION ALL
            SELECT project_id, selected.id, fact_id, memory_id, json_extract(marker.value, '$.source'),
                COALESCE(json_extract(marker.value, '$.client_type'), ''), json_extract(marker.value, '$.source'),
                occurred_at, received_at, summary, state, contributors, sequence, session_id, session_title
            FROM selected, json_each(contributors) marker
            WHERE COALESCE(json_extract(marker.value, '$.source'), '') NOT IN ('', 'owner', agent)
        )
        SELECT * FROM clients""",
        [*params, project["id"]],
    )
    if project["entity_id"] is not None:
        with service.store._lock:
            rows += service.store._conn.execute(
                """WITH RECURSIVE project_ids(id) AS (
                    SELECT :entity UNION SELECT e.id FROM ctx_entities e JOIN project_ids ON e.merged_into = project_ids.id
                ), active_names(entity_id, name) AS (
                    SELECT id, lower(trim(canonical_name)) FROM ctx_entities WHERE kind = 'project' AND status = 'active'
                    UNION
                    SELECT e.id, lower(trim(a.alias)) FROM ctx_aliases a JOIN ctx_entities e ON e.id = a.entity_id
                    WHERE a.confirmed = 1 AND e.kind = 'project' AND e.status = 'active'
                ), project_names(name) AS (
                    SELECT name FROM active_names GROUP BY name HAVING COUNT(*) = 1 AND MIN(entity_id) = :entity
                ) """ + _EXPLICIT_REPORTS,
                {"entity": project["entity_id"], "sensitive": service.context.visibility(p).sensitive},
            ).fetchall()
    latest: dict[tuple[str, str, str], sqlite3.Row] = {}
    for row in sorted(
        rows,
        key=lambda item: (
            not _is_routine_keepalive(item["summary"]),
            item["occurred_at"],
            item["sequence"],
            item["id"],
        ),
        reverse=True,
    ):
        if row["agent"]:
            latest.setdefault((row["agent"], row["source"], row["client"]), row)
    return {"id": project["id"], "name": project["name"],
            "clients": [_present(service, row) for row in latest.values()]}


def preview(service: MemoryService, p: Principal, source: str, target: str) -> dict[str, Any]:
    _require(service, p)
    with service.store._lock:
        drop, keep = _pair(service, p, service.store._conn, source, target)
        return {"source": _preview_side(service, p, drop), "target": _preview_side(service, p, keep)}


def _attach_work_project(service: MemoryService, conn: sqlite3.Connection, project: dict, now: datetime) -> int:
    if project["entity_id"] is not None:
        return project["entity_id"]
    work_id = project["work_id"]
    root = service.context.repo.create_entity(conn, kind="project", name=project["name"], now=now)
    # Old work merges still supply valid names and aliases for future Agent reports.
    legacy = conn.execute(
        """WITH RECURSIVE branch(id) AS (
            SELECT ? UNION SELECT m.source_id FROM project_merges m JOIN branch ON m.target_id = branch.id
            WHERE m.undone_at IS NULL
        )
        SELECT p.name, p.display_name, p.aliases_json, p.repo_fingerprint
        FROM work_projects p JOIN branch ON branch.id = p.id""",
        (work_id,),
    )
    for name, display_name, aliases, repository in legacy:
        for alias in (name, display_name, *json.loads(aliases)):
            if alias and norm(alias) != norm(project["name"]):
                add_project_name(conn, service.context, root, alias, origin="merge")
        if repository:
            service.context.repo.add_alias(conn, root, repository, origin="project_repository", confirmed=True)
    conn.execute("INSERT INTO ctx_work_project_links(work_id, entity_id) VALUES (?, ?)", (work_id, root))
    return root


def merge(service: MemoryService, p: Principal, source: str, target: str) -> dict[str, Any]:
    _require(service, p)
    now = service.context._now()
    with service.store._tx() as conn:
        drop, keep = _pair(service, p, conn, source, target)
        keep_id = _attach_work_project(service, conn, keep, now)
        drop_id = _attach_work_project(service, conn, drop, now)
        merge_project_entities_tx(conn, service.context, p, keep_id, drop_id, now)
    return {"id": f"entity:{keep_id}", "name": keep["name"]}


def rename(service: MemoryService, p: Principal, key: str, name: str) -> dict[str, Any]:
    from .context.service import MAX_NAME
    from .service import InvalidInput

    _require(service, p)
    ctx = service.context
    name = ctx._clean(name, MAX_NAME, "项目名称")
    now = ctx._now()
    with service.store._tx() as conn:
        project = _project(service, p, conn, key)
        if project["id"] != key:
            raise InvalidInput("项目已变更，请刷新后重试。")
        root = _attach_work_project(service, conn, project, now)
        rename_project(conn, ctx, ctx.repo.entity(root), name, now)
    return {"id": f"entity:{root}", "name": name}
