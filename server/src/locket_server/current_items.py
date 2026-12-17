"""Read-only projection of visible milestones. Never rewrite historical evidence."""
import re

_CLOSED = re.compile(r"已(?:经)?(?:完成|解决|恢复|取消|解除|修复|通过|上线|办妥)|复测通过|不再阻塞|无需处理|\b(?:resolved|completed|cancelled|unblocked)\b", re.I)
_NEGATED = re.compile(r"尚未|未通过|仍然|并未|未能|是否|如果|预计|计划|待确认|[?？]|\b(?:not|if|pending)\b", re.I)
_REOPEN = re.compile(r"重新打开|再次阻塞|重新阻塞|重开|\breopened\b", re.I)


def subject(text):
    text = re.sub(r"推迟|延迟|延期", "延期", text.casefold())
    text = re.sub(r"阻塞|受阻|堵塞", "阻塞", text)
    return re.sub(r"[\s，。！,.!]+", "", text)


def projection(c, visibility):
    where, args = visibility.clause("f")
    rows = c.execute(f"""
        SELECT f.id,f.type,f.topic_key,f.statement,f.event_at,f.state,f.due_at,
          (SELECT group_concat(entity_id) FROM (
            SELECT l.entity_id FROM ctx_fact_entities l JOIN ctx_entities e ON e.id=l.entity_id
            WHERE l.fact_id=f.id AND e.kind='project' AND e.status='active' ORDER BY l.entity_id
          )) projects,
          (SELECT min(m.token_name || ':' || a.session_id) FROM ctx_evidence v
           JOIN ctx_materials m ON m.id=v.material_id JOIN ctx_agent_report_summaries a ON a.material_id=m.id
           WHERE v.fact_id=f.id AND v.role='supports' AND a.session_id<>'') session,
          EXISTS(SELECT 1 FROM ctx_fact_edits x WHERE x.fact_id=f.id) edited
        FROM ctx_facts f WHERE f.state IN ('confirmed','cancelled','done')
          AND f.type IN ('appointment','todo','commitment','blocker','progress','decision') AND {where}
        ORDER BY f.event_at, edited, f.id""", args)
    keys, latest, closed = {}, {}, set()
    for row in rows:
        text, topic, fid = row["statement"], row["topic_key"], row["id"]
        scope = ("project", row["projects"]) if row["projects"] else ("session", row["session"])
        kind = row["type"]
        resolved = row["state"] != "confirmed" or (_CLOSED.search(text) and not _NEGATED.search(text))
        if kind in ("progress", "decision") and not resolved and not _REOPEN.search(text):
            continue
        # Keep unrelated commitments and deadlines separate without a reported key.
        key = (scope, topic or (kind, subject(text), row["due_at"]))
        keys[fid] = key
        if resolved:
            closed.add(key)
        elif _REOPEN.search(text) or row["edited"] or kind in ("todo", "commitment", "appointment", "blocker"):
            closed.discard(key)
        latest[key] = fid
    return keys, {fid for fid, key in keys.items() if key in closed or latest[key] != fid}
