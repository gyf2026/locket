"""One journal list for confirmed facts and tasks from recording summaries."""
from __future__ import annotations

import json
from collections import Counter
from typing import Any

from .context.repo import norm
from .context.schema import FACT_TYPES
from .context.service import MAX_NAME, MAX_STATEMENT, NotFound
from .current_items import projection
from .journal_visibility import FACT_ID, TASK_FIELDS, TASK_ID, related_task_ids, task_pairs
from .permissions import OWNER_SCOPE, expand_scopes, has_scope
from .sanitize import sanitize_text
from .service import InvalidInput, MemoryService, PermissionDenied
from .store import Principal, commitment_key
from .task_text import assigned_elsewhere, incidental, task_title
from .timeutil import to_iso

TASK_CATEGORIES = ("my_todos", "their_commitments")
CATEGORY_TO_TYPE = {"my_todos": "todo", "their_commitments": "commitment"}
TYPE_TO_CATEGORY = {"todo": "my_todos", "commitment": "their_commitments"}


def _pairs(service, p, ids):
    # Only one-to-one links with recording provenance can share completion.
    pairs = task_pairs(service, p, ids)
    counts = Counter(key for pair in pairs for key in pair)
    return [(f, m) for f, m in pairs if counts[f] == counts[m] == 1]


def _empty_page(*, partial: bool = False, resolution: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {"items": [], "total": 0, "has_more": False, "next_offset": None}
    if resolution:
        out["resolution"] = resolution
    if partial:
        out["partial"] = True
    return out


def _project_name(service: MemoryService, project_id: int | None) -> str:
    if not project_id:
        return ""
    ent = service.context.repo.entity(project_id)
    return str(ent["canonical_name"]) if ent is not None else ""


def _fact_task_dict(
    service: MemoryService,
    row: Any,
    *,
    project_id: int | None = None,
    project_name: str = "",
    material_id: int | None = None,
    reopened: bool = False,
) -> dict[str, Any]:
    text = row["statement"]
    state = row["state"]
    done = state == "done"
    is_other = (
        state == "confirmed"
        and not reopened
        and row["origin"] not in ("user_stated", "user_confirmed", "agent_reported")
        and incidental(text)
    )
    status = "done" if done else ("proposed" if state == "proposed" else ("other" if is_other else "open"))
    due_raw = row["due_at"]
    out: dict[str, Any] = {
        "id": f"fact:{row['id']}",
        "fact_id": int(row["id"]),
        "category": TYPE_TO_CATEGORY.get(row["type"], "my_todos"),
        "status": status,
        "done": done,
        "other": is_other,
        "title": task_title(text),
        "text": text,
        "at": service._local_iso(row["event_at"]),
        "due": service._local_iso(due_raw),
        "due_at": due_raw,
        "context": project_name,
        "project_id": project_id,
        "topic_key": row["topic_key"] or "",
        "origin": row["origin"],
        "source": "fact",
        "sensitivity": row["sensitivity"],
    }
    if material_id is not None:
        out["material_id"] = int(material_id)
    return out


def _fact_primary_project(c: Any, fact_id: int) -> tuple[int | None, str]:
    row = c.execute(
        "SELECT e.id, e.canonical_name FROM ctx_fact_entities l JOIN ctx_entities e ON e.id = l.entity_id"
        " WHERE l.fact_id = ? AND e.kind = 'project' AND e.status = 'active' ORDER BY e.id LIMIT 1",
        (fact_id,),
    ).fetchone()
    return (int(row[0]), str(row[1])) if row else (None, "")


def _fact_material_id(c: Any, fact_id: int) -> int | None:
    row = c.execute(
        "SELECT material_id FROM ctx_evidence WHERE fact_id = ? ORDER BY material_id LIMIT 1",
        (fact_id,),
    ).fetchone()
    return int(row[0]) if row else None


def _resolve_authorized_project(
    service: MemoryService, p: Principal, *, project: str, entity_id: int | None, require_write: bool,
) -> tuple[int | None, str]:
    if p.projects is None:
        return service.context._resolve_report_project(p, project=project, entity_id=entity_id)
    allowed_ids = {
        int(k) for k, perm in p.projects.items()
        if str(k).isdigit() and (perm == "write" if require_write else perm in ("read", "write"))
    }
    if entity_id:
        ent = service.context.repo.entity(int(entity_id))
        if ent is None or ent["kind"] != "project" or ent["status"] != "active":
            return None, "unmatched"
        eid = int(ent["id"])
        return (eid, "resolved") if eid in allowed_ids else (None, "unmatched")
    ref = (project or "").strip()
    if not ref:
        return None, "unmatched"
    n = norm(ref)
    if not n:
        return None, "unmatched"
    matched = []
    for eid in sorted(allowed_ids):
        ent = service.context.repo.entity(eid)
        if ent is not None and ent["kind"] == "project" and ent["status"] == "active" and ent["norm_name"] == n:
            matched.append(eid)
    if len(matched) == 1:
        return matched[0], "resolved"
    return None, ("ambiguous" if len(matched) > 1 else "unmatched")


def _excluded_ids(service: MemoryService, p: Principal) -> set[str]:
    hidden = service.journal_hidden(p)
    excluded = set(hidden["ids"]) | set(hidden.get("related_ids", []))
    if OWNER_SCOPE not in p.scopes:
        owner_ids = [row["item_id"] for row in service.store.journal_hidden_items("owner")]
        if owner_ids:
            excluded.update(owner_ids)
            excluded.update(related_task_ids(service, p, owner_ids))
    return excluded


def list_tasks(
    service: MemoryService, p: Principal, limit: int, offset: int, *,
    category: str, status: str, preview: bool = False,
    query: str = "", project: str = "", entity_id: int | None = None,
    include_proposed: bool = False,
) -> dict[str, Any]:
    service._require(p, "commitments:read")
    if category not in (*TASK_CATEGORIES, "all") or status not in ("open", "done", "other", "all"):
        raise InvalidInput("无效的待办筛选条件")
    if project and entity_id:
        raise InvalidInput("project 和 entity_id 只选一项")
    target_pid: int | None = None
    if project.strip() or entity_id:
        target_pid, proj_status = _resolve_authorized_project(
            service, p, project=project, entity_id=entity_id, require_write=False,
        )
        if proj_status != "resolved" or target_pid is None:
            return _empty_page(partial=bool(p.bounded), resolution=proj_status)

    excluded = _excluded_ids(service, p)

    items: dict[str, dict[str, Any]] = {}
    has_voice = False
    if not p.bounded:
        cats = TASK_CATEGORIES if category == "all" else (category,)
        mem_status = "all" if status == "all" else ("done" if status == "done" else "open")
        for cat in cats:
            for m in service.store.list_commitments(cat, mem_status, limit=None)["items"]:
                key = f"todo:{m['memory_id']}:{cat}:{m['item_key']}"
                is_done = bool(m["done"])
                is_other = (
                    (not is_done)
                    and (not m["updated_at"])
                    and (
                        incidental(m["text"])
                        or (m["review"] or {}).get("status") == "completed"
                        or (
                            cat == "my_todos"
                            and m["memory_kind"] in ("summary", "conversation")
                            and assigned_elsewhere(m["text"], m["people"])
                        )
                    )
                )
                item_status = "done" if is_done else ("other" if is_other else "open")
                items[key] = dict(
                    id=key, text=m["text"], at=m["at"], due=None, due_at=None,
                    memory_id=m["memory_id"], context=m["memory_title"] or "", project_id=None,
                    origin="voice", source="voice", category=cat, status=item_status,
                    done=is_done, other=is_other, sensitivity="normal", topic_key="",
                )
                has_voice = True

    # Legacy automatic extractions may paraphrase a recording or even retain an old
    # assignee. Keep unmatched copies in Other, unless a human acted on the fact.
    inferred = {f"fact:{r[0]}" for r in service.store._query(
        "SELECT f.id FROM ctx_facts f JOIN ctx_evidence e ON e.fact_id=f.id AND e.role='supports'"
        " JOIN ctx_voice_segments v ON v.material_id=e.material_id"
        " JOIN summary_segments ss ON ss.segment_id=v.segment_id"
        " WHERE f.origin='organizer_inferred' AND f.state='confirmed' AND f.type IN ('todo','commitment')"
        " AND f.id NOT IN (SELECT fact_id FROM ctx_fact_edits)"
        " AND f.id NOT IN (SELECT fact_id FROM ctx_changes WHERE from_state IS NOT NULL AND fact_id IS NOT NULL)"
        " AND NOT EXISTS (SELECT 1 FROM ctx_evidence x WHERE x.fact_id=f.id AND x.material_id<>e.material_id)"
        " GROUP BY f.id"
    )} if status != "done" else set()

    types = ("todo", "commitment") if category == "all" else (CATEGORY_TO_TYPE[category],)
    if status == "done":
        states = ["done"]
    elif status == "all":
        states = ["confirmed", "done"] + (["proposed"] if include_proposed else [])
    elif status == "open":
        states = ["confirmed"] + (["proposed"] if include_proposed else [])
    else:
        states = ["confirmed"]

    vis = service.context.visibility(p)
    where, args = vis.clause("f")
    type_marks = ",".join("?" for _ in types)
    state_marks = ",".join("?" for _ in states)
    rows = service.store._query(
        "SELECT f.id,f.type,f.state,f.statement,f.event_at,f.due_at,f.origin,f.sensitivity,f.topic_key,fs.summary,"
        " f.id IN (SELECT fact_id FROM ctx_changes WHERE from_state='done' AND to_state='confirmed'"
        " UNION SELECT fact_id FROM ctx_fact_edits WHERE field='journal_task') reopened,"
        " (SELECT e.id FROM ctx_fact_entities l JOIN ctx_entities e ON e.id=l.entity_id"
        " WHERE l.fact_id=f.id AND e.kind='project' AND e.status='active' ORDER BY e.id LIMIT 1) project_id,"
        " (SELECT e.canonical_name FROM ctx_fact_entities l JOIN ctx_entities e ON e.id=l.entity_id"
        " WHERE l.fact_id=f.id AND e.kind='project' AND e.status='active' ORDER BY e.id LIMIT 1) project"
        " FROM ctx_facts f LEFT JOIN ctx_agent_fact_summaries fs ON fs.fact_id=f.id"
        f" WHERE f.type IN ({type_marks}) AND f.state IN ({state_marks}) AND {where}",
        (*types, *states, *args),
    )
    if "confirmed" in states:
        with service.store._lock:
            outdated = projection(service.store._conn, vis)[1]
    else:
        outdated = set()

    for r in rows:
        if r["state"] == "confirmed" and r["id"] in outdated:
            continue
        key = f"fact:{r['id']}"
        text = r["summary"] or r["statement"]
        is_done = r["state"] == "done"
        is_other = (
            r["state"] == "confirmed"
            and not r["reopened"]
            and r["origin"] not in ("user_stated", "user_confirmed", "agent_reported")
            and (incidental(text) or incidental(r["statement"]))
        )
        item_status = "done" if is_done else ("proposed" if r["state"] == "proposed" else ("other" if is_other else "open"))
        items[key] = dict(
            id=key, text=text, at=r["event_at"], due=r["due_at"], due_at=r["due_at"],
            fact_id=r["id"], context=r["project"] or "", project_id=r["project_id"],
            origin=r["origin"], source="fact", category=TYPE_TO_CATEGORY[r["type"]],
            status=item_status, done=is_done, other=is_other,
            sensitivity=r["sensitivity"], topic_key=r["topic_key"] or "",
        )

    if not p.bounded and rows and has_voice:
        for f, m in _pairs(service, p, set(items)):
            if f in items and m in items and items[f]["done"] == items[m]["done"]:
                linked = items.pop(m)
                inferred.discard(f)
                items[f]["memory_id"] = linked["memory_id"]
                if not items[f]["done"] and items[f]["status"] != "proposed":
                    items[f]["other"] |= linked["other"]
                    if items[f]["other"]:
                        items[f]["status"] = "other"
                items[f]["context"] = items[f]["context"] or linked["context"]

    for key in inferred.intersection(items):
        if items[key]["status"] == "open":
            items[key]["other"] = True
            items[key]["status"] = "other"

    visible = [v for k, v in items.items() if k not in excluded]
    if status == "open":
        selected = [v for v in visible if v["status"] in ("open", "proposed")]
    elif status == "done":
        selected = [v for v in visible if v["status"] == "done"]
    elif status == "other":
        selected = [v for v in visible if v["status"] == "other"]
    else:
        selected = visible

    if target_pid is not None:
        selected = [v for v in selected if v.get("project_id") == target_pid]

    needle = query.strip().casefold()
    if needle:
        selected = [
            v for v in selected
            if needle in v["text"].casefold()
            or needle in task_title(v["text"]).casefold()
            or needle in (v["context"] or "").casefold()
            or needle in (v["topic_key"] or "").casefold()
        ]

    selected.sort(key=lambda v: v["at"], reverse=True)
    if status == "all":
        selected.sort(key=lambda v: (1 if v["done"] else (2 if v["other"] else 0), v["due"] or "9999"))
    elif status != "done":
        selected.sort(key=lambda v: v["due"] or "9999")

    total = len(selected)
    if preview:
        groups: dict[Any, dict[str, Any]] = {}
        for item in selected:
            key = item.get("memory_id", item["id"])
            if key in groups:
                groups[key]["additional"] = groups[key].get("additional", 0) + 1
            else:
                groups[key] = item
        selected = list(groups.values())

    page = selected[offset:offset + limit]
    for item in page:
        item["title"] = task_title(item["text"])
        item["at"] = service._local_iso(item["at"])
        item["due_at"] = item["due"]
        item["due"] = service._local_iso(item["due"])

    has_more = offset + limit < len(selected)
    out: dict[str, Any] = {
        "items": page,
        "total": total,
        "has_more": has_more,
        "next_offset": (offset + limit) if has_more else None,
    }
    if p.bounded:
        out["partial"] = True
    return out


def _resolve_person_for_create(
    service: MemoryService, c: Any, p: Principal, name: str, now: Any,
) -> int:
    pn = norm(name)
    vis = service.context.visibility(p)
    rows = c.execute(
        "SELECT id, canonical_name, norm_name FROM ctx_entities"
        " WHERE kind = 'person' AND status = 'active' AND ("
        " norm_name = ? OR EXISTS ("
        "   SELECT 1 FROM ctx_aliases a WHERE a.entity_id = ctx_entities.id"
        "   AND a.confirmed = 1 AND a.norm_alias = ?"
        " )) ORDER BY id",
        (pn, pn),
    ).fetchall()
    if vis.categories:
        matches = [r for r in rows if service.context.resolver._has_visible_or_no_facts(int(r["id"]), vis)]
    else:
        matches = list(rows)
    if len(matches) > 1:
        raise InvalidInput("匹配到多个同名人物，请补充区分信息或省略 person", "ambiguous_entity")
    if len(matches) == 1:
        return int(matches[0]["id"])
    not_person = c.execute(
        "SELECT id FROM ctx_entities"
        " WHERE status = 'active' AND kind = 'other' AND json_extract(attrs, '$.not_person') = 1"
        " AND (norm_name = ? OR EXISTS ("
        "   SELECT 1 FROM ctx_aliases a WHERE a.entity_id = ctx_entities.id"
        "   AND a.confirmed = 1 AND a.norm_alias = ?"
        " )) LIMIT 1",
        (pn, pn),
    ).fetchone()
    if not_person is not None:
        return int(not_person["id"])
    return service.context.repo.create_entity(c, kind="person", name=name, now=now, confirmed=False)


def create_task(
    service: MemoryService, p: Principal, *,
    statement: str, category: str = "my_todos", due_at: str | None = None,
    project: str = "", entity_id: int | None = None, person: str = "",
    topic_key: str = "", sensitivity: str = "normal", note: str = "", client: str = "",
) -> dict[str, Any]:
    service._require(p, "commitments:write")
    if category not in TASK_CATEGORIES:
        raise InvalidInput(f"category 只能是 {list(TASK_CATEGORIES)}")
    if sensitivity not in ("normal", "sensitive"):
        raise InvalidInput("sensitivity 只能是 ['normal', 'sensitive']")
    if sensitivity == "sensitive" and not has_scope(p, "sensitive:write"):
        raise PermissionDenied(f"令牌 {p.name} 没有 sensitive:write 权限", "sensitive_not_allowed")
    if project.strip() and entity_id:
        raise InvalidInput("project 和 entity_id 只选一项")

    ftype = CATEGORY_TO_TYPE[category]
    assert ftype in FACT_TYPES
    clean_stmt = service.context._clean(statement, MAX_STATEMENT, "statement")
    due_dt = service.context._time(due_at, "due_at") if due_at else None
    due_iso = to_iso(due_dt) if due_dt else None
    clean_topic = norm(topic_key or "")[:80]
    clean_note = sanitize_text(note.strip())[0][:1000] if note and note.strip() else ""
    clean_person = service.context._clean(person, MAX_NAME, "person") if person and person.strip() else ""
    source_client = (sanitize_text(client.strip())[0] if client and client.strip() else p.name)[:80]

    pid: int | None = None
    if p.projects is not None:
        if clean_person:
            raise PermissionDenied("项目受限接入创建待办暂不支持同时绑定人物实体")
        if not project.strip() and not entity_id:
            raise PermissionDenied("项目受限接入创建待办需要指定已授权写入的项目")
        resolved_pid, proj_status = _resolve_authorized_project(
            service, p, project=project, entity_id=entity_id, require_write=True,
        )
        if proj_status != "resolved" or resolved_pid is None:
            raise PermissionDenied("项目受限接入创建待办需要指定已授权写入的项目")
        pid = resolved_pid
    elif project.strip() or entity_id:
        resolved_pid, proj_status = service.context._resolve_report_project(
            p, project=project, entity_id=entity_id,
        )
        if proj_status == "ambiguous":
            raise InvalidInput("匹配到多个同名项目，请改传明确的 entity_id", "ambiguous_entity")
        if proj_status != "resolved" or resolved_pid is None:
            if entity_id:
                raise NotFound("未找到可见的项目")
            raise InvalidInput("未找到匹配的项目，请确认项目名称或省略 project", "entity_unmatched")
        pid = resolved_pid

    now = service._now()
    is_owner = OWNER_SCOPE in p.scopes
    source_type = "web" if is_owner else "agent"
    origin = "user_stated" if is_owner else "agent_reported"
    body_lines = [f"[{ftype}] {clean_stmt}"]
    if due_iso:
        body_lines.append(f"截止时间: {due_iso}")
    if clean_note:
        body_lines.append(f"备注: {clean_note}")
    body = "\n".join(body_lines)
    dedup_extra = json.dumps(
        {
            "direct_todo": True,
            "category": category,
            "topic_key": clean_topic,
            "due_at": due_iso,
            "project_id": pid,
            "person": norm(clean_person),
            "sensitivity": sensitivity,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    granted_scopes = json.dumps(sorted(expand_scopes(p.scopes)), ensure_ascii=False)

    created = False
    dirty_insights = False
    fact_id = 0
    material_id: int | None = None
    proj_name = ""

    with service.store._tx() as c:
        if pid is not None:
            ent = c.execute(
                "SELECT canonical_name FROM ctx_entities WHERE id = ? AND kind = 'project' AND status = 'active'",
                (pid,),
            ).fetchone()
            if ent is None:
                raise NotFound("未找到可见的项目")
            proj_name = str(ent[0])

        # Idempotency check against existing open confirmed todo with matching scope & content.
        dup_sql = (
            "SELECT f.* FROM ctx_facts f"
            " WHERE f.type = ? AND f.state = 'confirmed' AND f.sensitivity = ?"
            " AND f.topic_key = ? AND f.statement = ? AND COALESCE(f.due_at, '') = ?"
        )
        dup_params: list[Any] = [ftype, sensitivity, clean_topic, clean_stmt, due_iso or ""]
        if pid is not None:
            dup_sql += (
                " AND EXISTS (SELECT 1 FROM ctx_fact_entities fe WHERE fe.fact_id = f.id AND fe.entity_id = ?)"
            )
            dup_params.append(pid)
        else:
            dup_sql += (
                " AND NOT EXISTS (SELECT 1 FROM ctx_fact_entities fe JOIN ctx_entities e ON e.id = fe.entity_id"
                " WHERE fe.fact_id = f.id AND e.kind = 'project' AND e.status = 'active')"
            )
        if clean_person:
            dup_sql += (
                " AND EXISTS (SELECT 1 FROM ctx_fact_entities fe JOIN ctx_entities e ON e.id = fe.entity_id"
                " WHERE fe.fact_id = f.id AND e.kind = 'person' AND e.canonical_name = ?)"
            )
            dup_params.append(clean_person)
        else:
            dup_sql += (
                " AND NOT EXISTS (SELECT 1 FROM ctx_fact_entities fe JOIN ctx_entities e ON e.id = fe.entity_id"
                " WHERE fe.fact_id = f.id AND e.kind = 'person')"
            )
        dup_sql += " ORDER BY f.id LIMIT 1"
        existing = c.execute(dup_sql, dup_params).fetchone()
        if existing is not None:
            priv = c.execute(
                "SELECT 1 FROM ctx_fact_privacy WHERE fact_id = ?", (existing["id"],),
            ).fetchone()
            can_reuse = (
                existing["owner_token"] == p.name
                or (
                    not priv
                    and has_scope(p, "commitments:read")
                    and (sensitivity == "normal" or has_scope(p, "sensitive:read"))
                )
            )
            if can_reuse:
                can_reuse = f"fact:{int(existing['id'])}" not in _excluded_ids(service, p)
                if can_reuse and p.bounded:
                    clause, vargs = service.context.visibility(p).clause("f")
                    can_reuse = c.execute(
                        f"SELECT 1 FROM ctx_facts f WHERE f.id = ? AND {clause}", [existing["id"], *vargs],
                    ).fetchone() is not None
            if can_reuse:
                fact_id = int(existing["id"])
                material_id = _fact_material_id(c, fact_id)
                todo = _fact_task_dict(
                    service, existing, project_id=pid, project_name=proj_name, material_id=material_id,
                )
                return {"created": False, "duplicate": True, "todo": todo}

        entity_ids: list[int] = []
        if pid is not None:
            entity_ids.append(pid)
        if clean_person:
            entity_ids.append(_resolve_person_for_create(service, c, p, clean_person, now))

        mid, created = service.context.repo.insert_material(
            c, source_type=source_type, source_client=source_client, token_name=p.name,
            occurred_at=now, received_at=now, sensitivity=sensitivity, body=body,
            organize_pending=False, dedup_extra=dedup_extra, granted_scopes=granted_scopes,
        )
        material_id = mid
        if created:
            fact_id = service.context.repo.insert_fact(
                c, type=ftype, statement=clean_stmt, topic_key=clean_topic,
                event_at=now, due_at=due_dt, received_at=now, state="confirmed",
                origin=origin, sensitivity=sensitivity, supersedes=None, conflict_of=None,
                owner_token=p.name, source_client=source_client, entity_ids=entity_ids,
                material_id=mid, organized=True, now=now, actor=p.name, snippet=clean_stmt,
            )
            c.execute(
                "INSERT OR REPLACE INTO ctx_time_basis(kind, ref_id, time_basis) VALUES ('material', ?, 'explicit')",
                (mid,),
            )
            c.execute(
                "INSERT OR REPLACE INTO ctx_time_basis(kind, ref_id, time_basis) VALUES ('fact', ?, 'explicit')",
                (fact_id,),
            )
            if pid is not None:
                c.execute(
                    "INSERT OR REPLACE INTO ctx_material_projects(material_id, project_id, source)"
                    " VALUES (?, ?, 'explicit')",
                    (mid, pid),
                )
            from .context.propagation import mark_insights_dirty_tx

            dirty_insights = mark_insights_dirty_tx(c, to_iso(now))
        else:
            ev = c.execute(
                "SELECT fact_id FROM ctx_evidence WHERE material_id = ? ORDER BY fact_id LIMIT 1",
                (mid,),
            ).fetchone()
            if ev is None:
                raise NotFound()
            fact_id = int(ev[0])
            if c.execute("SELECT state FROM ctx_facts WHERE id = ?", (fact_id,)).fetchone()[0] != "confirmed":
                raise InvalidInput("同内容待办已被处理，请稍后重试", "todo_changed")
        row = c.execute("SELECT * FROM ctx_facts WHERE id = ?", (fact_id,)).fetchone()
        assert row is not None
        todo = _fact_task_dict(
            service, row, project_id=pid, project_name=proj_name, material_id=material_id,
        )

    service.context._index_pending()
    if dirty_insights and service.context.wake_insights:
        service.context.wake_insights()
    return {"created": created, "duplicate": not created, "todo": todo}


def toggle(service: MemoryService, p: Principal, key: str, done: bool) -> dict[str, Any]:
    service._require(p, "commitments:read")
    service._require(p, "commitments:write")
    match = FACT_ID.fullmatch(key) or TASK_ID.fullmatch(key)
    if not match or not 0 < int(match[1]) < 2**63:
        raise InvalidInput("请选择一条有效待办")
    if key.startswith("todo:") and p.bounded:
        raise PermissionDenied("当前仅允许操作授权范围内的结构化待办")
    if key in _excluded_ids(service, p):
        raise NotFound()
    now = service._now()
    with service.store._tx() as c:
        ids = {key}
        if not p.bounded:
            for pair in _pairs(service, p, ids):
                if len(task_pairs(service, p, set(pair))) == 1:
                    ids.update(pair)
        for current in sorted(ids):
            if current.startswith("fact:"):
                fid = int(current.split(":")[1])
                row = service.context.repo.fact(fid)
                if not row or row["type"] not in TASK_FIELDS or row["state"] not in ("confirmed", "done"):
                    if current != key:
                        continue
                    raise InvalidInput("事项已变化，请刷新")
                service.context._authorize_fact(p, row, "edit")
                if not done and row["state"] == "confirmed":
                    service.context.repo.log_edit(c, fid, p.name, "journal_task", "other", "open", "journal", now)
                can_confirm = service.context.can_confirm(p) or (not done and row["state"] == "done")
                service.context.repo.transition(
                    c, fid, "done" if done else "confirmed", actor=p.name, now=now,
                    can_confirm=can_confirm, note="journal",
                )
            else:
                _, _, mid, field, digest = current.split(":")
                row = c.execute("SELECT details FROM memories WHERE id=?", (int(mid),)).fetchone()
                details = json.loads(row[0] or "{}") if row else {}
                values = details.get(field) if isinstance(details, dict) else None
                if not isinstance(values, list) or not any(
                    isinstance(v, str) and commitment_key(v.strip()) == digest for v in values
                ):
                    raise InvalidInput("待办已变化，请刷新")
                service.store.write_commitment_state(c, int(mid), field, digest, done, to_iso(now), p.name)
    return {"done": done, "id": key}


def update_task(
    service: MemoryService, p: Principal, key: str, *,
    done: bool | None = None, statement: str | None = None,
    due_at: str | None = None, reason: str = "",
) -> dict[str, Any]:
    service._require(p, "commitments:read")
    service._require(p, "commitments:write")
    if done is None and statement is None and due_at is None:
        raise InvalidInput("至少提供 done、statement 或 due_at 中的一项")
    match = FACT_ID.fullmatch(key) or TASK_ID.fullmatch(key)
    if not match or not 0 < int(match[1]) < 2**63:
        raise InvalidInput("请传入 list_todos 返回的有效待办 ID（fact:... 或 todo:m:...）")

    if key in _excluded_ids(service, p):
        raise NotFound()
    if key.startswith("todo:"):
        if p.bounded:
            raise PermissionDenied("当前仅允许操作授权范围内的结构化待办")
        if statement is not None or due_at is not None:
            raise InvalidInput("录音摘要提取的待办目前仅支持更新 done 完成状态")
        toggle(service, p, key, bool(done))
        return {
            "todo": {
                "id": key,
                "done": bool(done),
                "status": "done" if done else "open",
                "source": "voice",
            }
        }

    fid = int(match[1])
    row = service.context.repo.fact(fid)
    if row is None or row["type"] not in TASK_FIELDS or row["state"] not in ("confirmed", "done", "proposed"):
        raise NotFound()
    service.context._authorize_fact(p, row, "edit")

    content_change = statement is not None or due_at is not None
    can_confirm = service.context.can_confirm(p)
    if content_change and not (
        can_confirm
        or row["state"] == "proposed"
        or (row["origin"] == "agent_reported" and row["owner_token"] == p.name)
    ):
        raise PermissionDenied(
            "已确认的他人或用户待办正文仅用户本人或 admin 可修改，可用 done 标记完成状态",
            "confirmed_readonly",
        )

    now = service._now()
    clean_reason = sanitize_text(reason.strip())[0][:200] if reason and reason.strip() else "mcp"
    dirty_insights = False
    paired_voice_keys: list[str] = []
    if done is not None and not p.bounded:
        for pair in _pairs(service, p, {key}):
            if len(task_pairs(service, p, set(pair))) == 1:
                for member in pair:
                    if member.startswith("todo:"):
                        paired_voice_keys.append(member)

    with service.store._tx() as c:
        if statement is not None:
            new_stmt = service.context._clean(statement, MAX_STATEMENT, "statement")
            service.context.repo.log_edit(c, fid, p.name, "statement", row["statement"], new_stmt, clean_reason, now)
            service.context.repo.update_statement(c, fid, new_stmt)
        if due_at is not None:
            dt = service.context._time(due_at, "due_at") if due_at else None
            due_val = to_iso(dt) if dt else None
            service.context.repo.log_edit(c, fid, p.name, "due_at", row["due_at"], due_val, clean_reason, now)
            c.execute("UPDATE ctx_facts SET due_at = ? WHERE id = ?", (due_val, fid))
        if done is not None:
            if row["state"] == "proposed" and not can_confirm:
                raise PermissionDenied("未确认的提议待办需由本人或 admin 确认后才能变为已确认", "confirm_denied")
            target_state = "done" if done else "confirmed"
            if not done and row["state"] == "confirmed":
                service.context.repo.log_edit(c, fid, p.name, "journal_task", "other", "open", clean_reason, now)
            allow_confirm = can_confirm or (not done and row["state"] == "done")
            service.context.repo.transition(
                c, fid, target_state, actor=p.name, now=now,
                can_confirm=allow_confirm, note=clean_reason,
            )
            for vkey in paired_voice_keys:
                _, _, mid, field, digest = vkey.split(":")
                mrow = c.execute("SELECT details FROM memories WHERE id=?", (int(mid),)).fetchone()
                details = json.loads(mrow[0] or "{}") if mrow else {}
                values = details.get(field) if isinstance(details, dict) else None
                if isinstance(values, list) and any(
                    isinstance(v, str) and commitment_key(v.strip()) == digest for v in values
                ):
                    service.store.write_commitment_state(c, int(mid), field, digest, bool(done), to_iso(now), p.name)
        c.execute("UPDATE ctx_facts SET updated_at = ? WHERE id = ?", (to_iso(now), fid))
        c.execute("DELETE FROM ctx_agent_fact_summaries WHERE fact_id = ?", (fid,))
        from .context.propagation import mark_insights_dirty_tx

        dirty_insights = mark_insights_dirty_tx(c, to_iso(now))
        updated_row = c.execute("SELECT * FROM ctx_facts WHERE id = ?", (fid,)).fetchone()
        assert updated_row is not None
        proj_id, proj_name = _fact_primary_project(c, fid)
        material_id = _fact_material_id(c, fid)
        reopened = bool(c.execute(
            "SELECT 1 FROM ctx_changes WHERE fact_id = ? AND from_state = 'done' AND to_state = 'confirmed'"
            " UNION SELECT 1 FROM ctx_fact_edits WHERE fact_id = ? AND field = 'journal_task' LIMIT 1",
            (fid, fid),
        ).fetchone())
        todo = _fact_task_dict(
            service, updated_row, project_id=proj_id, project_name=proj_name,
            material_id=material_id, reopened=reopened,
        )

    service.context._index_pending()
    if dirty_insights and service.context.wake_insights:
        service.context.wake_insights()
    return {"todo": todo}
