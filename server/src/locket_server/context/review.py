"""Human review for transcript readings and potentially duplicate projects."""

from __future__ import annotations

import hashlib
import json
import re
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Any

from pypinyin import lazy_pinyin

from ..sanitize import sanitize_text
from ..timeutil import to_iso

if TYPE_CHECKING:
    import sqlite3
    from datetime import datetime

    from ..store import Principal, Segment, Store
    from .service import ContextService


def queue_voice_window(c: sqlite3.Connection, window: list[Segment], now: datetime) -> None:
    from ..timeutil import from_iso
    from .repo import ContextRepo
    from .schema import FACT_CATEGORIES

    ids = [seg.id for seg in window]
    if not ids:
        return
    marks = ",".join("?" for _ in ids)
    existing = {row[0] for row in c.execute(
        f"SELECT segment_id FROM ctx_voice_segments WHERE segment_id IN ({marks})", ids,
    )}
    new = [seg for seg in window if seg.id not in existing]
    if not new:
        return
    sources = {seg.source for seg in new}
    mid, _ = ContextRepo.insert_material(
        c, source_type="voice", source_client=next(iter(sources)) if len(sources) == 1 else "", token_name="voice",
        occurred_at=from_iso(new[0].started_at), received_at=now, sensitivity="normal",
        body="", organize_pending=True, dedup_extra=f"segments:{new[0].id}:{new[-1].id}",
        granted_scopes=json.dumps([*(f"{category}:write" for category in FACT_CATEGORIES), "sensitive:write"]),
    )
    c.executemany("INSERT INTO ctx_voice_segments VALUES (?, ?)", [(seg.id, mid) for seg in new])


def queue_voice_memory(
    c: sqlite3.Connection, memory_id: int, segs: list[Segment], now: datetime, *, summary_text: str = "",
) -> int | None:
    """Bind one voice ctx_material 1-to-1 to a summarized memory, consolidating legacy fragments."""
    from ..timeutil import from_iso
    from .repo import ContextRepo
    from .schema import FACT_CATEGORIES

    linked_ids = [
        int(row[0]) for row in c.execute(
            "SELECT segment_id FROM summary_segments WHERE memory_id = ?", (memory_id,),
        )
    ]
    seg_ids = list(dict.fromkeys([*linked_ids, *(int(seg.id) for seg in segs)]))
    if not seg_ids:
        return None
    marks = ",".join("?" for _ in seg_ids)
    seg_rows = c.execute(
        f"SELECT s.id, s.started_at, src.name FROM segments s JOIN sources src ON src.id = s.source_id"
        f" WHERE s.id IN ({marks}) ORDER BY s.started_at, s.id",
        seg_ids,
    ).fetchall()
    if not seg_rows:
        return None
    occurred_at = from_iso(seg_rows[0][1])
    occurred_iso = to_iso(occurred_at)
    sources = {str(row[2]) for row in seg_rows if row[2]}
    source_client = next(iter(sources)) if len(sources) == 1 else ""
    clean_body = sanitize_text((summary_text or "").strip())[0]
    voice_scopes = json.dumps([*(f"{category}:write" for category in FACT_CATEGORIES), "sensitive:write"])
    existing_mids = [
        int(row[0]) for row in c.execute(
            f"SELECT DISTINCT v.material_id FROM ctx_voice_segments v"
            f" JOIN ctx_materials m ON m.id = v.material_id"
            f" WHERE m.source_type = 'voice' AND v.segment_id IN ({marks})"
            f" ORDER BY v.material_id ASC",
            seg_ids,
        )
    ]
    if not existing_mids:
        primary_mid, _ = ContextRepo.insert_material(
            c, source_type="voice", source_client=source_client, token_name="voice",
            occurred_at=occurred_at, received_at=now, sensitivity="normal",
            body=clean_body, organize_pending=True, dedup_extra=f"memory:{memory_id}",
            granted_scopes=voice_scopes,
        )
    else:
        primary_mid = existing_mids[0]
        other_mids = existing_mids[1:]
        emarks = ",".join("?" for _ in existing_mids)
        max_organized_at = c.execute(
            f"SELECT MAX(organized_at) FROM ctx_materials WHERE id IN ({emarks})",
            existing_mids,
        ).fetchone()[0]
        if clean_body:
            c.execute(
                "UPDATE ctx_materials"
                " SET source_client = ?, occurred_at = CASE WHEN occurred_at < ? THEN occurred_at ELSE ? END,"
                " received_at = ?, body = ?, organize_state = 'pending', organize_error = NULL,"
                " organized_at = COALESCE(organized_at, ?)"
                " WHERE id = ?",
                (source_client, occurred_iso, occurred_iso, to_iso(now), clean_body, max_organized_at, primary_mid),
            )
        else:
            c.execute(
                "UPDATE ctx_materials"
                " SET source_client = ?, occurred_at = CASE WHEN occurred_at < ? THEN occurred_at ELSE ? END,"
                " received_at = ?, organize_state = 'pending', organize_error = NULL,"
                " organized_at = COALESCE(organized_at, ?)"
                " WHERE id = ?",
                (source_client, occurred_iso, occurred_iso, to_iso(now), max_organized_at, primary_mid),
            )
        for other_mid in other_mids:
            c.execute(
                "INSERT OR IGNORE INTO ctx_evidence(fact_id, material_id, span, snippet, role)"
                " SELECT fact_id, ?, span, snippet, role FROM ctx_evidence WHERE material_id = ?",
                (primary_mid, other_mid),
            )
            c.execute("DELETE FROM ctx_evidence WHERE material_id = ?", (other_mid,))
            c.execute("UPDATE ctx_voice_segments SET material_id = ? WHERE material_id = ?", (primary_mid, other_mid))
            c.execute(
                "DELETE FROM ctx_materials WHERE id = ?"
                " AND NOT EXISTS (SELECT 1 FROM ctx_material_ignores WHERE material_id = ?)"
                " AND NOT EXISTS (SELECT 1 FROM ctx_evidence WHERE material_id = ?)"
                " AND NOT EXISTS (SELECT 1 FROM ctx_voice_segments WHERE material_id = ?)",
                (other_mid, other_mid, other_mid, other_mid),
            )
    c.executemany(
        "INSERT OR REPLACE INTO ctx_voice_segments(segment_id, material_id) VALUES (?, ?)",
        [(sid, primary_mid) for sid in seg_ids],
    )
    return primary_mid


def fact_feedback(store: Store) -> str:
    edits = store._query(
        "SELECT e.field, e.before, e.after FROM ctx_fact_edits e JOIN ctx_facts f ON f.id = e.fact_id"
        " WHERE f.sensitivity = 'normal' AND e.field IN ('statement','due_at','person_name')"
        " AND NOT EXISTS (SELECT 1 FROM ctx_fact_privacy WHERE fact_id = f.id) ORDER BY e.id DESC LIMIT 15",
        (),
    )
    decisions = store._query(
        "SELECT f.type, c.statement, c.from_state, c.to_state FROM ctx_changes c"
        " JOIN ctx_facts f ON f.id = c.fact_id WHERE c.from_state IN ('proposed','disputed')"
        " AND c.to_state IN ('confirmed','retracted') AND c.actor <> 'locket-organizer'"
        " AND f.sensitivity = 'normal' AND NOT EXISTS (SELECT 1 FROM ctx_fact_privacy WHERE fact_id = f.id)"
        " ORDER BY c.seq DESC LIMIT 15",
        (),
    )
    project_decisions = store._query(
        "SELECT a.canonical_name AS project, b.canonical_name AS other_project, r.status, r.reason"
        " FROM ctx_project_reviews r JOIN ctx_entities a ON a.id = r.keep_id JOIN ctx_entities b ON b.id = r.drop_id"
        " WHERE r.status <> 'pending' ORDER BY r.decided_at DESC, r.id DESC LIMIT 10", (),
    )
    if not (edits or decisions or project_decisions):
        return ""
    records = [dict(row) for row in [*edits, *decisions, *project_decisions]]
    payload = json.dumps(records, ensure_ascii=False)
    return "用户之前的纠正和确认（仅在上下文相符时参考）：\n" + sanitize_text(payload)[0][:7000] + "\n\n"


def retire_cosmetic_reviews(c: sqlite3.Connection) -> None:
    """Old suggestions lack confidence, so archive only explicit cosmetic ones without rewriting text."""
    for row in c.execute("SELECT * FROM ctx_transcript_reviews WHERE status = 'pending'").fetchall():
        reason = row["reason"]
        if _MINOR.search(reason) and not _IMPORTANT.search(reason):
            c.execute("UPDATE ctx_transcript_reviews SET status = 'rejected', actor = 'locket-filter' WHERE id = ?",
                      (row["id"],))


def transcript_feedback(store: Store, window: list[Segment]) -> tuple[set[tuple[str, str]], str]:
    rows = store._query(
        "SELECT old_word, new_word, before, proposed, after, status FROM ctx_transcript_reviews"
        " WHERE status IN ('accepted','rejected','automatic') AND actor <> 'locket-filter' ORDER BY id DESC LIMIT 100", (),
    )
    texts = "\n".join(seg.text for seg in window)
    approved: set[tuple[str, str]] = set()
    latest: set[tuple[str, str]] = set()
    examples = []
    for row in rows:
        old, new = row["old_word"], row["new_word"]
        # Full-line manual edits are useful when the same phrase is heard again.
        if not (old or row["before"]) or (old or row["before"]) not in texts:
            continue
        pair = (old, new)
        if old and new and pair not in latest and row["status"] == "accepted" and row["after"] == row["proposed"]:
            approved.add(pair)
        latest.add(pair)
        examples.append(dict(row))
        if len(examples) == 12:
            break
    decided_words = {old for old, _ in latest if old}
    for old, new in store.learned_corrections():
        if old and new and old in texts and old not in decided_words:
            approved.add((old, new))
            decided_words.add(old)
    payload = sanitize_text(json.dumps(examples, ensure_ascii=False))[0][:7000] if examples else ""
    return approved, payload


_IMPORTANT = re.compile(
    r"人名|姓名|项目名|专名|专有名|地名|公司名|机构名|产品名|金额|日期|时间|数量|否定|承诺|截止|"
    r"\b(name|person|project|amount|date|time|negation|commitment)\b", re.I,
)
_PROTECTED = re.compile(
    r"[0-9零〇一二两三四五六七八九十百千万亿点元年月日时分秒%％]|不|没|无|别|否|未|勿|禁止|"
    r"同意|取消|必须|可以|需要|承诺|答应|应该|已经|可能|今天|明天|昨天|\b(?:not|never|no|must|will|cannot)\b", re.I
)
_MINOR = re.compile(r"错别字|标点|口吃|重复字|通顺|语病|语气词|typo|punctuation|grammar", re.I)


def _correction_action(old: str, new: str, reason: str, kind: str, confidence: Any, learned: bool) -> str:
    """Apply a model's valid transcript reading directly.

    Transcript proposals are reversible readings layered over the immutable ASR
    text. Requiring an inbox decision for names, dates or negations made routine
    organization noisy. Structural validation still happens in
    :func:`transcript_proposals`, while the owner can correct a reading later.
    """
    if not isinstance(old, str) or not isinstance(new, str):
        return "skip"
    if not old.strip() or not new.strip() or old == new:
        return "skip"
    if type(confidence) in (float, int) and confidence < 0.7:
        return "skip"
    a, b = (re.sub(r"[\s，,、。；;：:]", "", word) for word in (old, new))
    if not a or not b:
        return "skip"
    changes = [(a[i:j], b[k:l]) for tag, i, j, k, l in SequenceMatcher(None, a, b).get_opcodes()
               if tag != "equal"]
    if not changes:
        return "skip" if re.search(r"\d", a) else "automatic"
    if len(changes) == 1:
        left, right = changes[0]
        if left and len(left) <= 3 and left * 2 in a and not right:
            return "automatic"
        if (len(left) == len(right) == 1 and len(a) > 1 and lazy_pinyin(left) == lazy_pinyin(right)
                and all("\u4e00" <= ch <= "\u9fff" for ch in left + right)):
            return "automatic"
        if {left, right} <= {"", "的", "地", "得", "呃", "嗯"}:
            return "automatic"
    # The organizer explicitly proposed this replacement. Keep it as a reading
    # even when it changes a protected token or is a larger contextual rewrite.
    return "automatic"


def transcript_proposals(
    window: list[Segment], proposals: Any, approved: set[tuple[str, str]],
) -> list[tuple[int, str, str, str, str, str, bool]]:
    if not isinstance(proposals, list):
        return []
    candidates: dict[int, tuple[int, str, str, str, str, str, bool]] = {}
    for item in proposals[:40]:
        if not isinstance(item, dict):
            continue
        line = item.get("line")
        if type(line) is not int or not 1 <= line <= len(window) or (line in candidates and not candidates[line][-1]):
            continue
        old, new = item.get("before"), item.get("after")
        if not isinstance(old, str) or not isinstance(new, str):
            continue
        old, new = old.strip(), new.strip()
        seg = window[line - 1]
        if not old or not new or old == new or len(new) > 120 or len(old) > 120 or seg.text.count(old) != 1:
            continue
        if sanitize_text(new)[0] != new:
            continue
        reason = sanitize_text(str(item.get("reason") or ""))[0][:300]
        confidence = item.get("confidence")
        action = _correction_action(old, new, reason, str(item.get("kind")), confidence, (old, new) in approved)
        if action == "skip":
            continue
        auto = action == "automatic"
        candidates[line] = (seg.id, seg.text, seg.text.replace(old, new, 1), old, new, reason, auto)
    return list(candidates.values())


def save_transcript_proposals(c: sqlite3.Connection, proposals: list, now: datetime) -> None:
    for sid, original, proposed, old, new, reason, auto in proposals:
        previous = c.execute(
            "SELECT 1 FROM ctx_transcript_reviews WHERE segment_id = ? AND (proposed = ? OR status <> 'rejected')",
            (sid, proposed),
        ).fetchone()
        if previous or c.execute("SELECT 1 FROM ctx_transcript_readings WHERE segment_id=?", (sid,)).fetchone():
            continue
        c.execute(
            "INSERT INTO ctx_transcript_reviews(segment_id, original, before, proposed, old_word, new_word,"
            " reason, status, after, actor, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'locket-organizer', ?)",
            (sid, original, original, proposed, old, new, reason,
             "automatic" if auto else "pending", proposed if auto else None, to_iso(now)),
        )
        if auto:
            c.execute("INSERT INTO ctx_transcript_readings VALUES (?, ?)", (sid, proposed))


def suggest_project(c: sqlite3.Connection, project_id: int, related_id: Any, reason: str,
                    now: datetime) -> None:
    """A name resemblance alone never needs a decision. Respect either direction of an earlier review."""
    if type(related_id) is not int or not 0 < related_id < 2**63 or related_id == project_id or not reason.strip():
        return
    keep, drop = sorted((project_id, related_id))
    if c.execute("SELECT 1 FROM ctx_project_splits WHERE parent IN (?,?) AND child IN (?,?)",
                 (keep, drop, keep, drop)).fetchone():
        return
    c.execute("""
        INSERT INTO ctx_project_reviews(keep_id,drop_id,reason,created_at)
        SELECT ?,?,?,? WHERE (SELECT count(*) FROM ctx_entities
            WHERE id IN (?,?) AND kind='project' AND status='active')=2
          AND NOT EXISTS (SELECT 1 FROM ctx_project_reviews WHERE keep_id=? AND drop_id=?)
        ON CONFLICT(keep_id,drop_id) DO UPDATE SET reason=excluded.reason
          WHERE status='pending' AND reason=''
    """, (keep, drop, reason.strip(), to_iso(now), keep, drop, drop, keep))


def review_queue(ctx: ContextService, p: Principal, *, history: bool = False, offset: int = 0) -> dict[str, Any]:
    ctx._require_admin(p)
    offset = max(0, min(offset, 10000))
    trans_filter = "<>" if history else "="
    trans = ctx.repo.q(
        f"SELECT r.*, s.started_at, src.name AS source FROM ctx_transcript_reviews r"
        f" JOIN segments s ON s.id = r.segment_id JOIN sources src ON src.id = s.source_id"
        f" WHERE r.status {trans_filter} 'pending' ORDER BY r.id DESC LIMIT 31 OFFSET ?", (offset,),
    )
    project_filter = ("r.status <> 'pending'" if history else
                      "r.status = 'pending' AND r.reason <> '' AND k.status = 'active' AND d.status = 'active'")
    projects = ctx.repo.q(
        "SELECT r.id, r.keep_id, r.drop_id, r.reason, r.status, r.created_at, r.decided_at, r.decided_by,"
        " r.undone_at, r.undone_by, k.canonical_name AS keep_name, d.canonical_name AS drop_name"
        " FROM ctx_project_reviews r JOIN ctx_entities k ON k.id = r.keep_id"
        f" JOIN ctx_entities d ON d.id = r.drop_id WHERE {project_filter} ORDER BY r.id DESC LIMIT 31 OFFSET ?",
        (offset,),
    )

    def project_item(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        for side in ("keep", "drop"):
            data[f"{side}_evidence"] = [dict(e) for e in ctx.repo.q(
                "SELECT DISTINCT f.id, f.statement, m.source_type, m.source_client,"
                " CASE WHEN f.origin = 'agent_reported' THEN COALESCE(fs.summary, '') ELSE f.statement END AS display_statement"
                " FROM ctx_fact_entities fe JOIN ctx_facts f ON f.id = fe.fact_id"
                " LEFT JOIN ctx_agent_fact_summaries fs ON fs.fact_id = f.id"
                " JOIN ctx_evidence ev ON ev.fact_id = f.id JOIN ctx_materials m ON m.id = ev.material_id"
                " WHERE fe.entity_id = ? AND f.state IN ('proposed','confirmed','done')"
                " ORDER BY f.event_at DESC LIMIT 3", (row[f"{side}_id"],),
            )]
        return data

    facts = ctx.repo.q(
        "SELECT f.* FROM ctx_facts f WHERE " + (
            "EXISTS (SELECT 1 FROM ctx_changes ch WHERE ch.fact_id = f.id"
            " AND ch.from_state IS NOT NULL AND ch.to_state IN ('confirmed','retracted'))"
            if history else
            "("
            "f.state = 'disputed'"
            " OR (f.state = 'proposed' AND ("
            "  f.conflict_of IS NOT NULL"
            "  OR f.sensitivity = 'sensitive'"
            "  OR f.type IN ('todo', 'commitment', 'appointment')"
            " ))"
            ")"
        ) + " ORDER BY f.updated_at DESC, f.id DESC LIMIT 31 OFFSET ?", (offset,),
    )
    vis = ctx.visibility(p)
    fact_items = []
    for row in facts[:30]:
        item = ctx._hit(row, vis)
        if not history and _batchable(row):
            item["version"] = _review_version(row, "fact")
        item["sources"] = [dict(ev) for ev in ctx.repo.q(
            "SELECT m.source_type, m.source_client, e.snippet FROM ctx_evidence e"
            " JOIN ctx_materials m ON m.id = e.material_id WHERE e.fact_id = ? LIMIT 3", (row["id"],),
        )]
        src_types = {str(s.get("source_type") or "") for s in item["sources"]}
        is_voice = "voice" in src_types and "agent" not in src_types
        item["is_voice"] = is_voice
        project_eids = [int(e["id"]) for e in (item.get("entities") or []) if e.get("kind") == "project" and e.get("id")]
        has_agent_project = False
        if project_eids:
            marks = ",".join("?" for _ in project_eids)
            has_agent_project = bool(ctx.repo.q(
                f"SELECT 1 FROM ctx_fact_entities fe"
                f" JOIN ctx_evidence ev ON ev.fact_id = fe.fact_id"
                f" JOIN ctx_materials m ON m.id = ev.material_id"
                f" WHERE fe.entity_id IN ({marks}) AND m.source_type = 'agent' LIMIT 1",
                tuple(project_eids),
            ))
        item["has_agent_project"] = has_agent_project
        scene = ""
        if is_voice:
            sc_rows = ctx.repo.q(
                "SELECT json_extract(mem.details, '$.scene') AS scene"
                " FROM ctx_evidence ev"
                " JOIN ctx_voice_segments vs ON vs.material_id = ev.material_id"
                " JOIN summary_segments ss ON ss.segment_id = vs.segment_id"
                " JOIN memories mem ON mem.id = ss.memory_id"
                " WHERE ev.fact_id = ? AND json_valid(mem.details)"
                " AND COALESCE(json_extract(mem.details, '$.scene'), '') <> ''"
                " ORDER BY mem.id DESC LIMIT 1",
                (row["id"],),
            )
            if sc_rows and sc_rows[0]["scene"]:
                scene = str(sc_rows[0]["scene"]).strip()
        item["scene"] = scene
        has_person = row["type"] == "note" and any(e.get("kind") == "person" for e in item.get("entities") or [])
        conflict_id = row["conflict_of"]
        conflict_target = None
        if conflict_id is not None:
            t_row = ctx.repo.fact(int(conflict_id))
            if (t_row is not None and t_row["category"] in vis.categories
                    and (t_row["sensitivity"] != "sensitive" or vis.sensitive)):
                t_hit = ctx._hit(t_row, vis)
                conflict_target = {
                    "id": int(t_row["id"]),
                    "statement": t_row["statement"],
                    "display_statement": t_hit.get("display_statement") or t_row["statement"],
                    "event_at": ctx._ts(t_row["event_at"]),
                    "state": t_row["state"],
                }
        if conflict_id is not None:
            item["review_kind"] = "conflict"
            item["review_reason"] = "与已有同主题记录存在先后或说法冲突，请确认保留哪一条"
        elif row["state"] == "disputed":
            item["review_kind"] = "disputed"
            item["review_reason"] = "这条记录存在争议，需要核对以哪个版本为准"
        elif row["sensitivity"] == "sensitive":
            item["review_kind"] = "sensitive"
            item["review_reason"] = "涉及敏感信息，需你确认后收录"
        elif has_person:
            item["review_kind"] = "person"
            item["review_reason"] = "涉及人物识别或关系推断，请确认是否正确"
        elif row["type"] in ("todo", "commitment", "appointment"):
            item["review_kind"] = "commitment"
            item["review_reason"] = "不确定是否需要记入你的待办或承诺"
        else:
            item["review_kind"] = "other"
            item["review_reason"] = "置信度偏低，请确认是否收录"
        if conflict_target is not None:
            item["conflict_target"] = conflict_target
        fact_items.append(item)
    legacy = ctx.store.list_project_merges() if history else ctx.store.list_merge_suggestions()
    legacy_items = []
    for item in legacy[offset:offset + 30]:
        if history:
            names = (item["target_name"], item["source_name"])
            status = "undone" if item["undone_at"] else "merged"
            paths = (item["target_id"], item["source_id"])
        else:
            pair = (item["target_project"], item["source_project"])
            names = tuple(project["display_name"] or project["name"] for project in pair)
            paths = tuple(project["id"] for project in pair)
            status = "pending"
        legacy_items.append({
            "legacy": True, "id": item["id"], "keep_name": names[0], "drop_name": names[1],
            "keep_project": paths[0], "drop_project": paths[1], "keep_evidence": [], "drop_evidence": [],
            "status": status, "reason": item.get("reason") or "", "can_undo": bool(item.get("can_undo")),
        })
    voiceprint_items: list[dict[str, Any]] = []
    if "owner" in p.scopes:
        from .propagation import get_pending_voiceprint_meta

        vp_meta = get_pending_voiceprint_meta(ctx.store)
        raw_vps = ctx.store.list_pending_voiceprints(history=history, limit=31, offset=offset)
        for r in raw_vps:
            audio_avail = (ctx.store.audio_dir / r["path"]).is_file()
            if not history and not r["has_vector"] and not audio_avail:
                continue
            meta = vp_meta.get(str(r["id"])) or {}
            entry = {k: v for k, v in r.items() if k != "path"}
            entry["audio_available"] = audio_avail
            for mk in ("origin", "suggested_person", "evidence", "confidence", "anonymous", "memory_id", "confirmed_person"):
                if mk in meta and meta[mk] not in (None, ""):
                    entry[mk] = meta[mk]
            voiceprint_items.append(entry)
    return {"transcripts": [dict(r, version=_review_version(r, "transcript")) for r in trans[:30]],
            "projects": [project_item(r) for r in projects[:30]] + legacy_items,
            "facts": fact_items,
            "voiceprints": voiceprint_items[:30],
            "has_more": max(len(trans), len(projects), len(facts), len(voiceprint_items), len(legacy) - offset) > 30}


def people_directory(ctx: ContextService, p: Principal, offset: int) -> dict[str, Any]:
    ctx._require_admin(p)
    offset = max(0, min(offset, 10000))
    vis = ctx.visibility(p)
    rows = ctx.repo.q(
        "SELECT f.* FROM ctx_facts f WHERE f.type = 'note' AND f.state = 'confirmed'"
        " AND EXISTS (SELECT 1 FROM ctx_fact_entities fe JOIN ctx_entities e ON e.id = fe.entity_id"
        " WHERE fe.fact_id = f.id AND e.kind = 'person' AND e.status = 'active')"
        " ORDER BY f.event_at DESC, f.id DESC LIMIT 31 OFFSET ?", (offset,),
    )
    clause, params = vis.clause("f")
    person_rows = ctx.repo.q(
        "SELECT e.id, e.canonical_name, e.attrs, MAX(f.event_at) AS latest_at, COUNT(DISTINCT f.id) AS total"
        " FROM ctx_entities e JOIN ctx_fact_entities fe ON fe.entity_id = e.id"
        " JOIN ctx_facts f ON f.id = fe.fact_id"
        f" WHERE e.kind = 'person' AND e.status = 'active' AND f.state IN ('confirmed','done') AND {clause}"
        " GROUP BY e.id ORDER BY latest_at DESC, e.id DESC LIMIT 31 OFFSET ?",
        [*params, offset],
    )
    people: list[dict[str, Any]] = []
    for pr in person_rows[:30]:
        eid = int(pr["id"])
        efacts = ctx.repo.q(
            "SELECT f.* FROM ctx_facts f JOIN ctx_fact_entities fe ON fe.fact_id = f.id"
            f" WHERE fe.entity_id = ? AND f.state IN ('confirmed','done') AND {clause}"
            " ORDER BY f.event_at DESC, f.id DESC LIMIT 50",
            [eid, *params],
        )
        try:
            attrs = json.loads(pr["attrs"] or "{}") if pr["attrs"] else {}
        except (TypeError, ValueError):
            attrs = {}
        people.append({
            "id": eid,
            "name": pr["canonical_name"],
            "note": str(attrs.get("note") or "") if isinstance(attrs, dict) else "",
            "aliases": [a["alias"] for a in ctx.repo.aliases(eid) if a["confirmed"]],
            "latest_at": ctx._ts(pr["latest_at"]),
            "count": int(pr["total"]),
            "facts": [ctx._hit(row, vis) for row in efacts],
        })
    return {
        "facts": [ctx._hit(row, vis) for row in rows[:30]],
        "people": people,
        "has_more": len(person_rows) > 30,
    }


def delete_person(ctx: ContextService, p: Principal, entity_id: int) -> dict[str, Any]:
    from .service import NotFound

    ctx._require_admin(p)
    now = ctx._now()
    with ctx.store._tx() as c:
        entity = ctx.repo.entity(int(entity_id))
        if entity is None or entity["kind"] != "person" or entity["status"] != "active":
            raise NotFound()
        eid = int(entity["id"])
        attrs = json.loads(entity["attrs"] or "{}")
        attrs["not_person"] = True
        c.execute(
            "UPDATE ctx_entities SET kind = 'other', attrs = ?, confirmed = 1, updated_at = ? WHERE id = ?",
            (json.dumps(attrs, ensure_ascii=False), to_iso(now), eid),
        )
        c.execute("DELETE FROM ctx_vectors WHERE kind = 'entity' AND ref_id = ?", (eid,))
        for row in c.execute(
            "SELECT f.id FROM ctx_facts f JOIN ctx_fact_entities fe ON fe.fact_id = f.id"
            " WHERE fe.entity_id = ? AND f.state = 'proposed' AND f.type = 'note'",
            (eid,),
        ).fetchall():
            ctx.repo.transition(
                c, int(row["id"]), "retracted", actor=p.name, now=now,
                can_confirm=True, note="非人物，移除人物标记",
            )
    return {"entity_id": eid, "kind": "other", "removed": True}


def _changed_words(before: str, after: str) -> tuple[str, str]:
    from difflib import SequenceMatcher

    changes = [op for op in SequenceMatcher(None, before, after, autojunk=False).get_opcodes() if op[0] != "equal"]
    if len(changes) == 1 and changes[0][0] == "replace":
        _, start, end, new_start, new_end = changes[0]
        # Keep a little context to avoid learning that a single common character
        # should always be replaced elsewhere.
        left = min(2, start, new_start)
        right = min(2, len(before) - end, len(after) - new_end)
        old, new = before[start - left:end + right], after[new_start - left:new_end + right]
        if 2 <= len(old) <= 120 and 2 <= len(new) <= 120:
            return old, new
    return "", ""


def _linked_change(before: str, after: str, targets: list[str]) -> tuple[int, str, str] | None:
    """Only carry a local spelling change across a unique, shared phrase."""
    if before == after or max(len(before), len(after)) > 12000:
        return None
    start = 0
    while start < min(len(before), len(after)) and before[start] == after[start]:
        start += 1
    end, stop = len(before), len(after)
    while end > start and stop > start and before[end - 1] == after[stop - 1]:
        end -= 1
        stop -= 1
    if _PROTECTED.findall(before.lower()) != _PROTECTED.findall(after.lower()):
        return None
    if max(end, stop) - start > 20:
        return None
    for width in range(4, -1, -1):
        left = max(0, start - width)
        old, new = before[left:end + width], after[left:stop + width]
        if min(len(old), len(new)) < 2 or before.count(old) != 1:
            continue
        if old.casefold() != new.casefold() and _correction_action(old, new, "", "minor", 1, False) != "automatic":
            continue
        if sum(t.count(old) for t in targets) == 1:
            return next(i for i, t in enumerate(targets) if old in t), old, new
    return None


def sync_summary_edit(store: Store, c: sqlite3.Connection, mid: int, before: str, after: str,
                      actor: str, now: str) -> None:
    rows = c.execute(
        "SELECT s.id,s.text,COALESCE(r.reading,s.text) FROM summary_segments l JOIN segments s ON s.id=l.segment_id"
        " LEFT JOIN ctx_transcript_readings r ON r.segment_id=s.id WHERE l.memory_id=?", (mid,),
    ).fetchall()
    change = _linked_change(before, after, [r[2] for r in rows]) if rows else None
    if not change:
        return
    index, old, new = change
    sid, raw, reading = rows[index]
    updated = reading.replace(old, new, 1)
    if c.execute("SELECT 1 FROM ctx_transcript_reviews WHERE segment_id=? AND status='rejected' AND proposed=?",
                 (sid, updated)).fetchone():
        return
    c.execute("INSERT INTO ctx_transcript_readings VALUES (?,?) ON CONFLICT(segment_id)"
              " DO UPDATE SET reading=excluded.reading", (sid, updated))
    c.execute("UPDATE ctx_transcript_reviews SET status='rejected', actor=?, at=?"
              " WHERE segment_id=? AND status='pending'", (actor, now, sid))
    c.execute(
        "INSERT INTO ctx_transcript_reviews(segment_id,original,before,proposed,old_word,new_word,reason,status,"
        " after,actor,at) VALUES (?,?,?,?,?,?,'摘要校对','automatic',?,?,?)",
        (sid, raw, reading, updated, old, new, updated, actor, now),
    )
    store.queue_segment_refresh(c, [sid])


def _sync_edited_summary(store: Store, c: sqlite3.Connection, sid: int, before: str, after: str,
                         actor: str, now: str) -> None:
    from .propagation import replace_term_safe

    rows = c.execute(
        "SELECT m.id,m.text,m.details FROM summary_segments l JOIN memories m ON m.id=l.memory_id"
        " WHERE l.segment_id=? AND m.edited_at IS NOT NULL", (sid,),
    ).fetchall()
    for mid, text, det_raw in rows:
        change = _linked_change(before, after, [text])
        if not change:
            continue
        _, old, new = change
        snapshot = store._snapshot(c, mid)
        det_without_polished = {
            k: v for k, v in (snapshot["details"] or {}).items() if k != "polished_transcript"
        }
        # Structured sections need a coordinated edit, not a text-only substitution.
        if old in json.dumps(det_without_polished, ensure_ascii=False):
            continue
        det_obj = json.loads(det_raw) if det_raw else None
        if isinstance(det_obj, dict) and isinstance(det_obj.get("polished_transcript"), list):
            new_blocks = []
            for block in det_obj["polished_transcript"]:
                if isinstance(block, dict) and isinstance(block.get("text"), str):
                    sids = block.get("segment_ids")
                    if (isinstance(sids, list) and sid in sids) or old in block["text"]:
                        block = {**block, "text": replace_term_safe(block["text"], old, new)}
                new_blocks.append(block)
            det_obj = {**det_obj, "polished_transcript": new_blocks}
        c.execute("INSERT INTO memory_edits(memory_id,at,editor,reason,before_json) VALUES (?,?,?,'转写校对',?)",
                  (mid, now, actor, json.dumps(snapshot, ensure_ascii=False)))
        c.execute(
            "UPDATE memories SET text=?,details=?,edited_at=?,edited_by=? WHERE id=?",
            (
                text.replace(old, new, 1),
                json.dumps(det_obj, ensure_ascii=False) if det_obj else None,
                now, actor, mid,
            ),
        )
        c.execute("DELETE FROM memory_vectors WHERE memory_id=?", (mid,))
        c.execute("DELETE FROM ctx_agent_memory_summaries WHERE memory_id=?", (mid,))


def decide_transcript(ctx: ContextService, p: Principal, *, review_id: int | None, segment_id: int | None,
                      action: str, reading: Any, expected: Any) -> dict[str, Any]:
    from ..service import InvalidInput
    from .propagation import (
        extract_changed_pair,
        is_safe_term,
        mark_insights_dirty_tx,
        preview_term_propagation,
    )
    from .service import NotFound

    ctx._require_admin(p)
    if reading is not None and not isinstance(reading, str):
        raise InvalidInput("reading 应为文本")
    if action not in ("accept", "reject", "edit"):
        raise InvalidInput("无效的转写校对操作")
    changed_text = False
    dirty_insights = False
    old_word = ""
    new_word = ""
    with ctx.store._tx() as c:
        review = c.execute("SELECT * FROM ctx_transcript_reviews WHERE id = ?", (review_id,)).fetchone()
        if action != "edit":
            if not review or review["status"] != "pending":
                raise InvalidInput("这条建议已处理，请刷新。")
            segment_id = review["segment_id"]
        row = c.execute(
            "SELECT s.text, COALESCE(t.reading, s.text) FROM segments s"
            " LEFT JOIN ctx_transcript_readings t ON t.segment_id = s.id WHERE s.id = ?", (segment_id,),
        ).fetchone()
        if not row:
            raise NotFound()
        original, before = row
        if (action == "accept" and review["before"] != before) or (action == "edit" and expected != before):
            raise InvalidInput("转写已更新，请刷新后再修改。")
        after = None
        now = to_iso(ctx._now())
        if action != "reject":
            after = ctx._clean(reading if reading is not None else review["proposed"] if review else "",
                               max(4000, len(original) + 500), "reading")
            c.execute(
                "INSERT INTO ctx_transcript_readings VALUES (?, ?) ON CONFLICT(segment_id)"
                " DO UPDATE SET reading = excluded.reading", (segment_id, after),
            )
            if after != before:
                changed_text = True
                ctx.store.queue_segment_refresh(c, [segment_id])
                _sync_edited_summary(ctx.store, c, segment_id, before, after, p.name, now)
                # If linked memory was manually edited, queue_segment_refresh skips it; still re-queue voice material.
                if c.execute(
                    "SELECT 1 FROM summary_segments l JOIN memories m ON m.id = l.memory_id"
                    " WHERE l.segment_id = ? AND m.edited_at IS NOT NULL LIMIT 1",
                    (segment_id,),
                ).fetchone():
                    c.execute(
                        "UPDATE ctx_materials SET organize_state='pending', organize_error=NULL"
                        " WHERE source_type='voice' AND id IN ("
                        "   SELECT DISTINCT material_id FROM ctx_voice_segments WHERE segment_id = ?"
                        " ) AND id NOT IN (SELECT material_id FROM ctx_material_ignores)",
                        (segment_id,),
                    )
                dirty_insights = mark_insights_dirty_tx(c, now)
        status = "rejected" if action == "reject" else "accepted"
        if action == "edit":
            old_word, new_word = _changed_words(before, after or before)
            if not is_safe_term(old_word):
                pair = extract_changed_pair(before, after or before)
                if pair:
                    old_word, new_word = pair
            c.execute(
                "UPDATE ctx_transcript_reviews SET status = 'rejected', after = ?, actor = ?, at = ?"
                " WHERE segment_id = ? AND status = 'pending'", (after, p.name, now, segment_id),
            )
            c.execute(
                "INSERT INTO ctx_transcript_reviews(segment_id, original, before, proposed, old_word, new_word,"
                " status, after, actor, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (segment_id, original, before, after, old_word, new_word, status, after, p.name, now),
            )
        else:
            if action == "accept" and review:
                old_word = str(review["old_word"] or "")
                new_word = str(review["new_word"] or "")
                if not is_safe_term(old_word):
                    pair = extract_changed_pair(before, after or before)
                    if pair:
                        old_word, new_word = pair
            elif action == "reject" and review:
                from .propagation import record_rejected_glossary_tx

                r_old = str(review["old_word"] or "").strip()
                r_new = str(review["new_word"] or "").strip()
                if r_old and r_new:
                    record_rejected_glossary_tx(c, r_old, r_new, now)
            c.execute("UPDATE ctx_transcript_reviews SET status = ?, after = ?, actor = ?, at = ? WHERE id = ?",
                      (status, after, p.name, now, review_id))
    if changed_text:
        if ctx.wake_organizer:
            ctx.wake_organizer()
        if dirty_insights and ctx.wake_insights:
            ctx.wake_insights()
    result: dict[str, Any] = {
        "segment_id": segment_id,
        "reading": after if after is not None else before,
        "status": status,
    }
    if changed_text and old_word and new_word and is_safe_term(old_word):
        preview = preview_term_propagation(
            ctx.store, ctx, p, old_term=old_word, new_term=new_word, exclude_segment_id=segment_id,
        )
        if preview["counts"]["total"] > 0:
            result["propagation"] = {"suggestions": [preview]}
    return result


def decide_project(ctx: ContextService, p: Principal, review_id: int, action: str) -> dict[str, Any]:
    from ..service import InvalidInput
    from .service import NotFound

    ctx._require_admin(p)
    with ctx.store._tx() as c:
        row = c.execute("SELECT * FROM ctx_project_reviews WHERE id = ?", (review_id,)).fetchone()
        if not row:
            raise NotFound()
        keep, drop = row["keep_id"], row["drop_id"]
        now = ctx._now()
        if action == "undo" and row["status"] == "merged":
            for later in c.execute(
                "SELECT snapshot FROM ctx_project_reviews WHERE id <> ? AND status = 'merged'"
                " AND (keep_id IN (?, ?) OR drop_id IN (?, ?))", (review_id, keep, drop, keep, drop),
            ):
                if review_id in json.loads(later["snapshot"]).get("prior_merges", []):
                    raise InvalidInput("项目已参与其他合并，请先撤销后续合并。")
            _undo_project(c, keep, drop, json.loads(row["snapshot"]), now)
            c.execute("UPDATE ctx_project_reviews SET status = 'undone', undone_at = ?, undone_by = ? WHERE id = ?",
                      (to_iso(now), p.name, review_id))
            return {"status": "undone"}
        if row["status"] != "pending" or action not in ("merge", "reject"):
            raise InvalidInput("这条项目建议的状态已变更。")
        if action == "merge":
            _apply_project_merge(c, ctx, p, review_id, keep, drop, now)
            return {"status": "merged"}
        c.execute(
            "UPDATE ctx_project_reviews SET status = 'rejected', decided_at = ?, decided_by = ? WHERE id = ?",
            (to_iso(now), p.name, review_id),
        )
    return {"status": "rejected"}


def merge_project_entities(ctx: ContextService, p: Principal, keep: int, drop: int) -> None:
    with ctx.store._tx() as c:
        merge_project_entities_tx(c, ctx, p, keep, drop, ctx._now())


def merge_project_entities_tx(c: sqlite3.Connection, ctx: ContextService, p: Principal,
                              keep: int, drop: int, now: datetime) -> None:
    c.execute(
        "INSERT OR IGNORE INTO ctx_project_reviews(keep_id, drop_id, reason, created_at) VALUES (?, ?, '', ?)",
        (keep, drop, to_iso(now)),
    )
    review_id = c.execute("SELECT id FROM ctx_project_reviews WHERE keep_id = ? AND drop_id = ?",
                          (keep, drop)).fetchone()[0]
    _apply_project_merge(c, ctx, p, review_id, keep, drop, now)


def _apply_project_merge(c: sqlite3.Connection, ctx: ContextService, p: Principal, review_id: int,
                         keep: int, drop: int, now: datetime) -> None:
    # Prefer newer project details while preserving a user-confirmed project's fields.
    details = c.execute(
        "SELECT e.id,e.attrs,e.confirmed,COALESCE(MAX(f.event_at),'') AS latest FROM ctx_entities e"
        " LEFT JOIN ctx_fact_entities fe ON fe.entity_id=e.id LEFT JOIN ctx_facts f ON f.id=fe.fact_id"
        " AND f.category='work' AND f.state<>'retracted' WHERE e.id IN (?,?) GROUP BY e.id", (keep, drop)
    ).fetchall()
    snapshot = _merge_project(c, ctx, keep, drop, now)
    if p.name == "locket-organizer":
        dst, src = sorted(details, key=lambda row: row["id"] != keep)
        before, incoming = json.loads(dst["attrs"]), json.loads(src["attrs"])
        after = dict(before)
        for key in ("goal", "stage", "description"):
            if incoming.get(key) and (key not in before or not dst["confirmed"] and src["latest"] > dst["latest"]):
                after[key] = incoming[key]
        if before != after:
            snapshot["metadata"] = {"before": before, "after": after}
            c.execute("UPDATE ctx_entities SET attrs=? WHERE id=?", (json.dumps(after, ensure_ascii=False), keep))
    snapshot["prior_merges"] = [r[0] for r in c.execute(
        "SELECT id FROM ctx_project_reviews WHERE status = 'merged'"
        " AND (keep_id IN (?, ?) OR drop_id IN (?, ?))", (keep, drop, keep, drop),
    )]
    c.execute(
        "UPDATE ctx_project_reviews SET status = 'merged', snapshot = ?, decided_at = ?, decided_by = ?,"
        " undone_at = NULL, undone_by = NULL WHERE id = ?",
        (json.dumps(snapshot, ensure_ascii=False), to_iso(now), p.name, review_id),
    )


def _merge_project(c: sqlite3.Connection, ctx: ContextService, keep: int, drop: int, now: datetime) -> dict[str, Any]:
    from ..service import InvalidInput
    from .project_identity import project_repository
    from .repo import norm

    if keep != drop:
        for entity in c.execute("SELECT id, attrs FROM ctx_entities WHERE id IN (?, ?) AND status = 'active'",
                                (keep, drop)).fetchall():
            repository = project_repository(json.loads(entity["attrs"] or "{}").get("repo"))
            if repository:
                ctx.repo.add_alias(c, entity["id"], repository, origin="project_repository", confirmed=True)
    old_aliases = {r["norm_alias"]: r["confirmed"] for r in c.execute(
        "SELECT norm_alias, confirmed FROM ctx_aliases WHERE entity_id = ?", (keep,),
    )}
    old_links = {r[0] for r in c.execute("SELECT fact_id FROM ctx_fact_entities WHERE entity_id = ?", (keep,))}
    materials = [r[0] for r in c.execute("SELECT material_id FROM ctx_material_projects WHERE project_id=?", (drop,))]
    aliases = [dict(r) for r in c.execute(
        "SELECT alias, norm_alias, origin, confirmed FROM ctx_aliases WHERE entity_id = ?", (drop,),
    )]
    links = [r[0] for r in c.execute("SELECT fact_id FROM ctx_fact_entities WHERE entity_id = ?", (drop,))]
    drop_name = c.execute("SELECT norm_name FROM ctx_entities WHERE id = ?", (drop,)).fetchone()
    try:
        ctx.repo.merge_entities(c, keep, drop, now, confirm_keep=False)
    except ValueError as err:
        raise InvalidInput(str(err)) from None
    confirmed_names = {a["norm_alias"] for a in aliases if a["confirmed"]}
    confirmed_names.add(norm(drop_name[0]))
    promoted = sorted(name for name in confirmed_names if old_aliases.get(name) == 0)
    c.executemany("UPDATE ctx_aliases SET confirmed = 1 WHERE entity_id = ? AND norm_alias = ?",
                  [(keep, name) for name in promoted])
    copied = [dict(r) for r in c.execute(
        "SELECT alias, norm_alias, origin, confirmed FROM ctx_aliases WHERE entity_id = ?", (keep,),
    ) if r["norm_alias"] not in old_aliases]
    return {"materials": materials, "aliases": aliases, "copied": copied, "promoted": promoted, "links": links,
            "added": sorted(set(links) - old_links)}


def _undo_project(c: sqlite3.Connection, keep: int, drop: int, snapshot: dict, now: datetime) -> None:
    from ..service import InvalidInput

    pair = c.execute("SELECT id, status, merged_into FROM ctx_entities WHERE id IN (?, ?)", (keep, drop))
    states = {r["id"]: (r["status"], r["merged_into"]) for r in pair}
    if states != {keep: ("active", None), drop: ("merged", keep)}:
        raise InvalidInput("项目已参与其他合并，请先撤销后续合并。")
    if metadata := snapshot.get("metadata"):
        attrs = json.loads(c.execute("SELECT attrs FROM ctx_entities WHERE id=?", (keep,)).fetchone()[0])
        for key, value in metadata["after"].items():
            if attrs.get(key) == value:
                if key in metadata["before"]:
                    attrs[key] = metadata["before"][key]
                else:
                    attrs.pop(key, None)
        c.execute("UPDATE ctx_entities SET attrs=? WHERE id=?", (json.dumps(attrs, ensure_ascii=False), keep))
    for alias in snapshot["copied"]:
        c.execute(
            "DELETE FROM ctx_aliases WHERE entity_id = ? AND norm_alias = ? AND alias = ? AND origin = ? AND confirmed = ?",
            (keep, alias["norm_alias"], alias["alias"], alias["origin"], alias["confirmed"]),
        )
    c.executemany("UPDATE ctx_aliases SET confirmed = 0 WHERE entity_id = ? AND norm_alias = ?",
                  [(keep, name) for name in snapshot.get("promoted", [])])
    c.executemany(
        "INSERT OR IGNORE INTO ctx_aliases(entity_id, alias, norm_alias, origin, confirmed) VALUES (?, ?, ?, ?, ?)",
        [(drop, a["alias"], a["norm_alias"], a["origin"], a["confirmed"]) for a in snapshot["aliases"]],
    )
    c.executemany(
        "INSERT OR IGNORE INTO ctx_fact_entities(fact_id, entity_id) SELECT id, ? FROM ctx_facts WHERE id = ?",
        [(drop, fid) for fid in snapshot["links"]],
    )
    c.executemany("DELETE FROM ctx_fact_entities WHERE entity_id = ? AND fact_id = ?",
                  [(keep, fid) for fid in snapshot["added"]])
    c.executemany("UPDATE ctx_material_projects SET project_id=? WHERE material_id=? AND project_id=?",
                  [(drop, mid, keep) for mid in snapshot.get("materials", [])])
    c.execute("UPDATE ctx_entities SET status = 'active', merged_into = NULL, updated_at = ? WHERE id = ?",
              (to_iso(now), drop))


def _review_version(row: sqlite3.Row, kind: str) -> str:
    fields = ("id", "segment_id", "before", "proposed", "at") if kind == "transcript" else (
        "id", "type", "state", "statement", "updated_at", "conflict_of", "sensitivity",
    )
    return hashlib.sha256(json.dumps([row[k] for k in fields]).encode()).hexdigest()


def _batchable(row: sqlite3.Row) -> bool:
    return (row["type"] in ("event", "note") and row["state"] == "proposed"
            and not row["conflict_of"])


def reject_selected(ctx: ContextService, p: Principal, items: Any) -> dict[str, int]:
    from ..service import InvalidInput
    ctx._require_admin(p)
    if not isinstance(items, list) or not 1 <= len(items) <= 60:
        raise InvalidInput("请选择本页要忽略的建议")
    now = ctx._now()
    total = 0
    with ctx.store._tx() as c:
        for item in items:
            if (not isinstance(item, dict) or item.get("kind") not in ("fact", "transcript")
                    or type(item.get("id")) is not int or not 0 < item["id"] < 2**63
                    or not isinstance(item.get("version"), str)):
                raise InvalidInput("无效的建议，请刷新")
            kind, key = item["kind"], item["id"]
            sql = ("SELECT * FROM ctx_transcript_reviews WHERE id = ? AND status = 'pending'"
                   if kind == "transcript" else "SELECT * FROM ctx_facts WHERE id = ?")
            row = c.execute(sql, (key,)).fetchone()
            if not row or _review_version(row, kind) != item["version"]:
                continue
            principal = "owner" if "owner" in p.scopes else f"token:{p.name}"
            entry = f"s:{row['segment_id']}" if kind == "transcript" else f"fact:{key}"
            if c.execute("SELECT 1 FROM journal_hidden_items WHERE principal = ? AND item_id = ?",
                         (principal, entry)).fetchone():
                continue
            if kind == "transcript":
                from .propagation import record_rejected_glossary_tx

                r_old = str(row["old_word"] or "").strip()
                r_new = str(row["new_word"] or "").strip()
                if r_old and r_new:
                    record_rejected_glossary_tx(c, r_old, r_new, to_iso(now))
                c.execute("UPDATE ctx_transcript_reviews SET status = 'rejected', actor = ?, at = ? WHERE id = ?",
                          (p.name, to_iso(now), key))
            elif _batchable(row):
                ctx.repo.transition(c, key, "retracted", actor=p.name, now=now, can_confirm=True, note="批量忽略")
            else:
                continue
            total += 1
    return {"total": total, "skipped": len(items) - total}


_AUTO_DECIDE_PROMPT = """你是 Locket 的待确认事项自动判断助手。用户授权你代为处理常规的待确认记录，避免打扰用户。

请逐条审查输入的待确认记录（每条包含 fact_id, type, statement, event_at, snippet, review_kind，若有冲突对象还包含 conflict_target）。
对每条给出以下三种动作之一：
- "reject": 例行保活探测（PING-OK、状态码 200 保活通过、心跳正常）、无实质信息噪声、重复记录、误把普通提问/Agent 建议当成待办。
- "confirm": 有明确原文依据的正常进度、事件、事实或合理待办。
  - 若存在 conflict_target，且两条只是同一项目的先后进展/不同轮次记录（并不互相矛盾），请设 "supersede_conflict": false（保留两条记录，不覆盖旧记录）。
  - 若新记录确实修正/取代了旧的自动记录（同一件事的新状态），请设 "supersede_conflict": true。
- "keep": 确实存在无法判断的严重矛盾、涉及重要人物关系歧义、或确实需要本人拍板的高影响决定。

只输出 JSON 对象，不要输出其他文字：
{"decisions": [{"fact_id": 整数, "action": "confirm|reject|keep", "supersede_conflict": false, "reason": "简短中文理由"}]}"""


def auto_decide_reviews(
    ctx: ContextService, p: Principal, chat: Any, limit: int = 30,
) -> dict[str, Any]:
    """Use the configured LLM to triage pending review items while protecting human-edited conflicts."""
    from ..service import InvalidInput
    from ..summarize import parse_json_object

    ctx._require_admin(p)
    if chat is None:
        raise InvalidInput("请先在模型设置中启用记忆整理模型")
    lim = max(1, min(int(limit or 30), 60))

    def _is_human_touched(c: sqlite3.Connection, row: sqlite3.Row) -> bool:
        if row["origin"] in ("user_stated", "user_confirmed"):
            return True
        rid = int(row["id"])
        if c.execute(
            "SELECT 1 FROM ctx_fact_edits WHERE fact_id = ? AND actor <> 'locket-organizer' LIMIT 1", (rid,),
        ).fetchone():
            return True
        if c.execute(
            "SELECT 1 FROM ctx_changes WHERE fact_id = ? AND actor <> 'locket-organizer'"
            " AND from_state IS NOT NULL LIMIT 1", (rid,),
        ).fetchone():
            return True
        return False

    pending_filter = (
        "("
        "f.state = 'disputed'"
        " OR (f.state = 'proposed' AND ("
        "  f.conflict_of IS NOT NULL"
        "  OR f.sensitivity = 'sensitive'"
        "  OR f.type IN ('todo', 'commitment', 'appointment')"
        " ))"
        ")"
    )
    rows = ctx.repo.q(
        f"SELECT f.* FROM ctx_facts f WHERE {pending_filter} ORDER BY f.updated_at DESC, f.id DESC LIMIT ?",
        (lim,),
    )
    if not rows:
        return {"processed": 0, "confirmed": 0, "rejected": 0, "kept": 0, "remaining": 0}

    payload: list[dict[str, Any]] = []
    by_id: dict[int, sqlite3.Row] = {}
    for row in rows:
        fid = int(row["id"])
        by_id[fid] = row
        ev_rows = ctx.repo.q(
            "SELECT snippet FROM ctx_evidence WHERE fact_id = ? LIMIT 2", (fid,),
        )
        snippet = " | ".join(str(r["snippet"] or "")[:200] for r in ev_rows if r["snippet"])
        entry: dict[str, Any] = {
            "fact_id": fid,
            "type": row["type"],
            "statement": str(row["statement"])[:300],
            "event_at": row["event_at"],
            "snippet": snippet,
            "review_kind": (
                "conflict" if row["conflict_of"] is not None
                else ("disputed" if row["state"] == "disputed" else row["type"])
            ),
        }
        if row["conflict_of"] is not None:
            t_row = ctx.repo.fact(int(row["conflict_of"]))
            if t_row is not None:
                entry["conflict_target"] = {
                    "id": int(t_row["id"]),
                    "statement": str(t_row["statement"])[:300],
                    "event_at": t_row["event_at"],
                }
        payload.append(entry)

    reply = chat.chat([
        {"role": "system", "content": _AUTO_DECIDE_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ])
    data = parse_json_object(reply.content or "")
    decisions = data.get("decisions") if isinstance(data, dict) else None
    if not isinstance(decisions, list):
        raise InvalidInput("模型未返回合法的自动判断结果")

    confirmed = rejected = kept = 0
    seen: set[int] = set()
    for dec in decisions:
        if not isinstance(dec, dict):
            continue
        fid = dec.get("fact_id")
        if type(fid) is not int or fid not in by_id or fid in seen:
            continue
        seen.add(fid)
        row = by_id[fid]
        action = str(dec.get("action") or "keep").strip().lower()
        reason = sanitize_text(str(dec.get("reason") or ""))[0].strip()[:120]
        supersede = bool(dec.get("supersede_conflict"))
        if action == "reject":
            try:
                ctx.confirm_fact(p, fid, action="reject", note=f"模型自动清理：{reason}" if reason else "模型自动清理")
                rejected += 1
            except Exception:
                kept += 1
        elif action == "confirm":
            conflict_id = row["conflict_of"]
            if conflict_id is not None:
                with ctx.store._tx() as c:
                    t_row = c.execute("SELECT * FROM ctx_facts WHERE id = ?", (int(conflict_id),)).fetchone()
                    if supersede and t_row is not None and _is_human_touched(c, t_row):
                        kept += 1
                        continue
                    if not supersede:
                        c.execute("UPDATE ctx_facts SET conflict_of = NULL WHERE id = ?", (fid,))
            try:
                ctx.confirm_fact(p, fid, action="confirm", note=f"模型自动确认：{reason}" if reason else "模型自动确认")
                confirmed += 1
            except Exception:
                kept += 1
        else:
            kept += 1

    kept += len(by_id) - len(seen)
    remaining_row = ctx.repo.one(f"SELECT COUNT(*) FROM ctx_facts f WHERE {pending_filter}")
    remaining = int(remaining_row[0]) if remaining_row else 0
    return {
        "processed": len(by_id),
        "confirmed": confirmed,
        "rejected": rejected,
        "kept": kept,
        "remaining": remaining,
    }
