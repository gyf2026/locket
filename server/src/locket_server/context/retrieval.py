"""Scoped keyword retrieval and lightweight intent ranking. No generative model."""
from __future__ import annotations

import re
import time

from ..service import InvalidInput

INTENTS = {
    "decision": ("decision", "goal"),
    "progress": ("progress", "blocker", "next", "todo"),
    "failure": ("blocker", "progress"),
    "preference": ("preference",),
    "history": (),
    "conversation": ("event", "note"),
}
# A group counts once even when several synonyms match.
SYNONYMS = (
    ("agent", "智能体"), ("权限", "授权", "访问控制", "permission", "permissions"),
    ("工具", "tool", "tools"), ("故障", "报错", "失败", "error", "failure"),
    ("接入", "连接", "connection"), ("验证", "测试", "verification"),
    ("转写", "语音识别", "asr"), ("向量", "embedding"), ("偏好", "习惯"),
    ("配置", "设置", "config"), ("窗口", "window"), ("仓库", "repo", "repository"),
)
ALIASES = {word: group for group in SYNONYMS for word in group}
WORDS = re.compile("|".join(sorted((w for w in ALIASES if not w.isascii()), key=len, reverse=True)))
FILLER = re.compile(r"为什么|之前|记得|当时|怎么|是不是|有没有|说过|上次|现在|帮我|查询|哪些|关于|什么|决定|要求|进展|最近|情况|如何|了吗|[我的是过了吗呢？?]")


def intent_for(intent, text):
    if intent and intent != "auto":
        if intent not in INTENTS:
            raise InvalidInput("intent 可选 auto、" + "、".join(INTENTS))
        return intent
    for name, pattern in (("failure", "故障|报错|失败|没采用|error|fail"),
                          ("decision", "为什么|决定|要求|纠正|decision"),
                          ("progress", "进展|做到|进度|阻塞|progress"),
                          ("preference", "偏好|习惯|prefer"), ("conversation", "会话|讨论|聊天")):
        if re.search(pattern, text, re.I):
            return name
    return ""


def quoted(text):
    text = text.strip()
    return len(text) > 2 and (text[0], text[-1]) in [('"', '"'), ("“", "”")]


def terms(text):
    """Preserve version strings and exact phrases. Split Chinese questions without a model."""
    if "\x00" in text:
        raise InvalidInput("检索文本含无效字符")
    if len(text) > 2000:
        raise InvalidInput("检索文本最多 2000 字")
    text = text.strip().casefold()
    if quoted(text):
        return [(text[1:-1],)]
    groups = []
    for word in text.split():
        if word in {"the", "what", "why", "was", "is", "how", "did", "to", "of", "my"} and " " in text:
            continue
        groups.append((word,))
        for part in re.findall(r"[a-z0-9_]+(?:[.-][a-z0-9_]+)*|[\u3400-\u9fff]+", word):
            if part.isascii():
                if len(part) > 1 or part == word:
                    groups.append(ALIASES.get(part, (part,)))
            elif len(part) >= 5 or WORDS.search(part):
                groups.extend(ALIASES[m] for m in WORDS.findall(part))
                for chunk in FILLER.split(WORDS.sub(" ", part)):
                    for piece in chunk.split():
                        if len(piece) >= 2:
                            groups.append((piece,))
    groups = list(dict.fromkeys(groups)) or [(text,)]
    if len(groups) > 64:
        raise InvalidInput("检索词过多，请缩短问题")
    return groups


def keyword_ids(repo, scope, args, groups, vis):
    # Intersect with visible IDs before ranking. No global top-k for literal matches.
    parts, values = [], []
    for token in dict.fromkeys(t for group in groups for t in group):
        if len(token) >= 3:
            parts.append("SELECT rowid AS id FROM ctx_facts_fts WHERE ctx_facts_fts MATCH ?")
            values.append('"' + token.replace('"', '""') + '"')
    short = [t for group in groups for t in group if len(t) < 3]
    condition = " OR ".join("instr(lower(s.statement),?)" for _ in short)
    if parts:
        condition = "s.id IN (" + " UNION ALL ".join(parts) + ")" + (" OR " + condition if short else "")
    # Hidden source snippets must not become searchable through extracted terms.
    extras = "" if "memory" in vis.categories else """
        AND NOT EXISTS (SELECT 1 FROM ctx_evidence e JOIN ctx_materials m ON m.id=e.material_id
                        WHERE e.fact_id=s.id AND m.source_type='agent' AND instr(m.body,'{"turn":')>0)"""
    sql = f"""WITH scoped AS ({scope})
        SELECT s.id, s.statement, k.terms FROM scoped s
        LEFT JOIN ctx_fact_search k ON k.fact_id=s.id AND ? AND (? OR k.sensitive=0) {extras}
        WHERE ({condition}) OR k.terms <> '' ORDER BY s.event_at DESC, s.id DESC"""
    scores = []
    for row in repo.q(sql, [*args, not vis.bounded, vis.sensitive, *values, *short]):
        body = row["statement"].casefold() + "\n" + (row["terms"] or "").casefold()
        count = sum(any(t in body for t in group) for group in groups)
        if count:
            scores.append((count, int(row["id"])))
    scores.sort(key=lambda pair: -pair[0])
    return [fid for _, fid in scores]


def order_by(intent, state_weight, ranked):
    # Only static, validated type names and integer constants enter the SQL.
    state = "CASE f.state " + " ".join(f"WHEN '{s}' THEN {w}" for s, w in state_weight.items()) + " ELSE 0 END"
    fields = []
    if INTENTS.get(intent):
        types = ",".join(f"'{t}'" for t in INTENTS[intent])
        fields.append(f"f.type IN ({types})")
    if intent == "failure":
        fields.append("f.topic_key GLOB 'failure:?*'")
    if intent == "decision":
        fields.append("f.topic_key GLOB 'requirement:?*' AND f.state='confirmed' AND EXISTS "
                      "(SELECT 1 FROM ctx_requirement_reviews review WHERE review.fact_id=f.id)")
    if intent in ("failure", "progress"):
        fields.append("f.state IN ('confirmed','proposed','done')")
    if intent in ("progress", "history"):
        fields.append("f.event_at")
    if ranked:
        fields.append("rank.value")
    fields.extend([state, "f.event_at", "f.id"])
    return ", ".join(f"({field}) DESC" for field in fields)


def recall(service, principal, **options):
    start = time.perf_counter()
    result = _recall(service, principal, **options)
    result["query_id"] = service.context._metric(
        "recall", principal, result.get("resolution", {}).get("status", ""),
        len(result["hits"]) + len(result.get("conversations", [])), result, start,
        ",".join(result.get("degraded", [])), ",".join(g["type"] for g in result["gaps"]), result["scope"])
    return result


def _recall(service, principal, *, query, project, entity_id, intent, since, until, include_closed, limit, cursor):
    from ..journal_browse import agent_index
    from ..timeutil import to_iso

    ctx = service.context
    vis = ctx._require_read(principal)
    query, project = query.strip(), project.strip()
    if not query or (entity_id and project):
        raise InvalidInput("请提供查询问题，project 和 entity_id 只选一项")
    groups = terms(query)
    selected = intent_for(intent, query)
    history = selected == "history" if include_closed is None else include_closed
    states = None
    if include_closed is None and selected in ("failure", "progress"):
        states = ["confirmed", "proposed", "disputed", "done"]
    # Broad questions request a scoped overview. Never relax specific words on a miss.
    generic = re.fullmatch(
        r"(?:请问|帮我|查看|这个项目|项目|当前|目前|现在|之前|最近|最新|我|的|有什么|有哪些|到|了|哪一步|哪|如何|怎样|什么|情况|"
        r"进度|进展|做到|决定|要求|偏好|习惯|故障|失败|[？?\s])+", query)
    overview = generic and selected in ("decision", "progress", "preference", "failure")
    if overview and selected != "preference" and not (project or entity_id):
        overview = False
    limit = max(1, min(limit, 20))
    result = ctx.query_facts(
        principal, entity=project, entity_id=entity_id or None, kind="project" if project or entity_id else "",
        text="" if overview else query, intent=selected, since=since or None, until=until or None,
        types=list(INTENTS[selected]) if overview else None, states=states, include_closed=history, record_metrics=False,
        limit=limit, cursor=cursor,
    )
    result.pop("available_dimensions", None)
    resolution = result.get("resolution", {})
    if "entity" in resolution:
        resolution["entity"].pop("last_fact", None)
    if project and resolution.get("status") != "resolved":
        return result
    project_id = entity_id or resolution.get("entity", {}).get("id")
    for hit in result["hits"]:
        hit.pop("dimensions", None)
        hit.pop("received_at", None)
    if (not cursor and "memory" in vis.categories and not vis.bounded
            and (not project_id or "work" in vis.categories)
            and (selected in ("conversation", "history") or not result["hits"])):
        lo, hi = ctx._time(since or None, "since"), ctx._time(until or None, "until")
        conversations = agent_index(
            service, principal, min(limit, 3), 0, agent="", kind="dialogue", topic=None, mcp=True,
            search_terms=tuple(dict.fromkeys(t for group in groups for t in group)),
            project_id=project_id, since=to_iso(lo) if lo else "", until=to_iso(hi) if hi else "",
        )
        result["conversations"] = [{key: row[key] for key in ("agent", "topic", "title", "summary", "occurred_at")}
                                   for row in conversations["items"]]
        result["more_conversations"] = conversations["has_more"]
        if result["conversations"]:
            result["gaps"] = [gap for gap in result["gaps"] if gap["type"] != "no_match"]
    return result
