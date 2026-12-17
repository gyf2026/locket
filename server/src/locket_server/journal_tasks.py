"""One journal list for confirmed facts and tasks from recording summaries."""
from __future__ import annotations

import json
from collections import Counter
from typing import Any

from .current_items import projection
from .journal_visibility import FACT_ID, TASK_FIELDS, TASK_ID, task_pairs
from .service import InvalidInput, MemoryService
from .store import Principal, commitment_key
from .task_text import assigned_elsewhere, incidental, task_title
from .timeutil import to_iso


def _pairs(service, p, ids):
    # Only one-to-one links with recording provenance can share completion.
    pairs = task_pairs(service, p, ids)
    counts = Counter(key for pair in pairs for key in pair)
    return [(f, m) for f, m in pairs if counts[f] == counts[m] == 1]


def list_tasks(service: MemoryService, p: Principal, limit: int, offset: int, *,
               category: str, status: str, preview: bool = False) -> dict[str, Any]:
    service._require(p, "commitments:read")
    if category not in TASK_FIELDS.values() or status not in ("open", "done", "other"):
        raise InvalidInput("无效的待办筛选条件")
    done = status == "done"
    hidden = service.journal_hidden(p)
    excluded = set(hidden["ids"]) | set(hidden.get("related_ids", []))
    items = {}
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
    )} if not done else set()
    for m in service.store.list_commitments(category, "done" if done else "open", limit=None)["items"]:
        key = f"todo:{m['memory_id']}:{category}:{m['item_key']}"
        items[key] = dict(id=key, text=m["text"], at=m["at"], due=None, memory_id=m["memory_id"],
                          context=m["memory_title"] or "", origin="voice",
                          other=not m["updated_at"] and (
                              incidental(m["text"]) or (m["review"] or {}).get("status") == "completed"
                              or (category == "my_todos" and m["memory_kind"] in ("summary", "conversation")
                                  and assigned_elsewhere(m["text"], m["people"]))))
    where, args = service.context.visibility(p).clause("f")
    rows = service.store._query(
        "SELECT f.id,f.statement,f.event_at,f.due_at,f.origin,fs.summary,"
        " f.id IN (SELECT fact_id FROM ctx_changes WHERE from_state='done' AND to_state='confirmed'"
        " UNION SELECT fact_id FROM ctx_fact_edits WHERE field='journal_task') reopened,"
        " (SELECT e.canonical_name FROM ctx_fact_entities l JOIN ctx_entities e ON e.id=l.entity_id"
        " WHERE l.fact_id=f.id AND e.kind='project' AND e.status='active' ORDER BY e.id LIMIT 1) project"
        " FROM ctx_facts f LEFT JOIN ctx_agent_fact_summaries fs ON fs.fact_id=f.id"
        f" WHERE f.type=? AND f.state=? AND {where}",
        ("todo" if category == "my_todos" else "commitment", "done" if done else "confirmed", *args))
    with service.store._lock:
        outdated = projection(service.store._conn, service.context.visibility(p))[1] if not done else set()
    for r in rows:
        if r["id"] in outdated:
            continue
        key = f"fact:{r['id']}"
        text = r["summary"] or r["statement"]
        items[key] = dict(id=key, text=text, at=r["event_at"], due=r["due_at"], fact_id=r["id"],
                          context=r["project"] or "", origin=r["origin"],
                          other=not r["reopened"] and r["origin"] not in ("user_stated", "user_confirmed") and
                          (incidental(text) or incidental(r["statement"])))
    if rows and len(items) > len(rows):
        for f, m in _pairs(service, p, set(items)):
            if f in items and m in items:
                linked = items.pop(m)
                inferred.discard(f)
                items[f]["memory_id"] = linked["memory_id"]
                items[f]["other"] |= linked["other"]
                items[f]["context"] = items[f]["context"] or linked["context"]
    for key in inferred.intersection(items):
        items[key]["other"] = True
    visible = [v for k, v in items.items() if k not in excluded]
    selected = [v for v in visible if done or v["other"] == (status == "other")]
    selected.sort(key=lambda v: v["at"], reverse=True)
    if not done:
        selected.sort(key=lambda v: v["due"] or "9999")
    total = len(selected)
    if preview:
        groups = {}
        for item in selected:
            key = item.get("memory_id", item["id"])
            if key in groups:
                groups[key]["additional"] = groups[key].get("additional", 0) + 1
            else:
                groups[key] = item
        selected = list(groups.values())
    page = selected[offset:offset+limit]
    for item in page:
        item["title"] = task_title(item["text"])
        item["at"] = service._local_iso(item["at"])
        item["due"] = service._local_iso(item["due"])
    return {"items": page, "total": total, "has_more": offset+limit < len(selected)}


def toggle(service: MemoryService, p: Principal, key: str, done: bool) -> dict[str, Any]:
    service._require(p, "commitments:read")
    service._require(p, "commitments:write")
    match = FACT_ID.fullmatch(key) or TASK_ID.fullmatch(key)
    if not match or not 0 < int(match[1]) < 2**63:
        raise InvalidInput("请选择一条有效待办")
    now = service._now()
    with service.store._tx() as c:
        ids = {key}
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
                service.context.repo.transition(c, fid, "done" if done else "confirmed", actor=p.name, now=now,
                                                can_confirm=service.context.can_confirm(p), note="journal")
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
