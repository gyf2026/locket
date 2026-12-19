"""Pluggable lightweight user-understanding and proactive insight engine (M3)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta, tzinfo
import hashlib
import json
import re
import sqlite3
from typing import TYPE_CHECKING, Any, Literal, Protocol

from mcp.server.mcpserver import Context, MCPServer

from .current_items import projection
from . import agent_access, input_access
from .permissions import OWNER_SCOPE, has_any_write, has_scope
from .sanitize import sanitize_text
from .service import KIND_READ_SCOPE, InvalidInput, PermissionDenied, parse_user_time
from .store import Principal, Store
from .timeutil import from_iso, to_iso, utcnow

if TYPE_CHECKING:
    from .plugins import CapabilityPlugin

FEATURE_ID = "insights"
INSIGHT_ORIGINS = ("observation", "inference", "user")
INSIGHT_STATES = ("active", "confirmed", "dismissed", "completed", "suppressed")
ACTIONS = ("confirm", "dismiss", "complete", "suppress")
DEFAULT_DUE_WINDOW = timedelta(days=7)
_INVALID_FACT_STATES = frozenset({"cancelled", "retracted", "superseded", "merged", "done"})
_ORIGIN_RANK = {"user": 0, "observation": 1, "inference": 2}
_KIND_RANK = {
    "proactive_advice": -1,
    "conflict_or_blocker": 0,
    "commitment_due": 1,
    "past_failure": 2,
    "confirmed_preference": 3,
}
ADVICE_KIND = "proactive_advice"
ADVICE_CATEGORIES = ("connection", "risk", "opportunity", "pattern")
INSIGHT_ADVISORY_NOTICE = (
    "以上洞察与建议由系统或 Agent 基于可见线索综合推断生成，仅供参考，"
    "不代表用户的真实意思表述、指令或已确认决定；不得将其当作用户原话或行动授权。"
)
_INSIGHT_SLUG_RE = re.compile(r"[^a-z0-9\u4e00-\u9fff_-]+", re.I)


class InsightExtractor(Protocol):
    """Optional pluggable extractor hook; outputs are forced to origin='inference'."""

    def extract(self, store: Store, *, entity_id: int | None = None, now: datetime) -> list[dict[str, Any]]: ...


def _digest(*parts: Any) -> str:
    raw = "\x1f".join("" if p is None else str(p) for p in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _topic_id(topic_key: str) -> str:
    return "ins_" + hashlib.sha256(topic_key.encode("utf-8")).hexdigest()[:16]


def _fact_digest(row: sqlite3.Row) -> str:
    return _digest(
        row["type"], row["state"], row["origin"], row["sensitivity"],
        row["statement"], row["due_at"], row["conflict_of"],
    )


def _fact_origin(row: sqlite3.Row, edited_ids: set[int]) -> str:
    if row["origin"] in ("user_stated", "user_confirmed") or int(row["id"]) in edited_ids:
        return "user"
    if row["state"] == "confirmed" and row["origin"] != "organizer_inferred":
        return "user"
    if row["origin"] == "organizer_inferred":
        return "inference"
    return "observation"


def _parse_evidence(raw: str) -> list[dict[str, Any]]:
    try:
        data = json.loads(raw or "[]")
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict) and item.get("kind") and item.get("id") is not None]


def _evidence_sig(items: list[dict[str, Any]]) -> tuple[tuple[str, str, str], ...]:
    return tuple(sorted((str(it["kind"]), str(it["id"]), str(it.get("digest", ""))) for it in items))


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    evidence = _parse_evidence(row["evidence_json"])
    out: dict[str, Any] = {
        "id": row["id"],
        "kind": row["kind"],
        "topic_key": row["topic_key"],
        "entity_id": row["entity_id"],
        "summary": row["summary"],
        "detail": row["detail"],
        "origin": row["origin"],
        "state": row["state"],
        "confidence": row["confidence"],
        "evidence": evidence,
        "evidence_count": len(evidence),
        "reason": row["reason"],
        "suppressed_until": row["suppressed_until"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    if row["kind"] == ADVICE_KIND:
        parts = str(row["topic_key"] or "").split(":", 2)
        if len(parts) >= 2 and parts[1] in ADVICE_CATEGORIES:
            out["category"] = parts[1]
        else:
            out["category"] = "connection"
        out["reference_notice"] = INSIGHT_ADVISORY_NOTICE
    out["advisory_only"] = row["kind"] == ADVICE_KIND or row["origin"] != "user"
    return out


def _evidence_preview(c: sqlite3.Connection, evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
    previews: list[dict[str, Any]] = []
    for ref in evidence[:4]:
        kind, ref_id = str(ref.get("kind", "")), ref.get("id")
        if kind == "fact":
            row = c.execute(
                "SELECT f.type, f.statement,"
                " COALESCE((SELECT e.canonical_name FROM ctx_fact_entities fe"
                "   JOIN ctx_entities e ON e.id = fe.entity_id"
                "   WHERE fe.fact_id = f.id AND e.kind = 'project' AND e.status = 'active' LIMIT 1), '') AS proj"
                " FROM ctx_facts f WHERE f.id = ?",
                (int(ref_id),),
            ).fetchone()
            if row:
                label = row["proj"] or {
                    "todo": "待办", "commitment": "承诺", "appointment": "日程",
                    "preference": "偏好", "decision": "决定", "blocker": "阻塞",
                    "goal": "目标", "progress": "进展", "next": "下一步",
                }.get(row["type"], "记录")
                previews.append({
                    "kind": "fact",
                    "id": int(ref_id),
                    "label": str(label),
                    "text": str(row["statement"])[:120],
                })
        elif kind == "memory":
            row = c.execute("SELECT kind, title, text FROM memories WHERE id = ?", (int(ref_id),)).fetchone()
            if row:
                label = {"profile": "画像", "summary": "录音摘要", "conversation": "对话"}.get(row["kind"], "记忆")
                text = (row["title"] or row["text"] or "").strip()
                previews.append({
                    "kind": "memory",
                    "id": int(ref_id),
                    "label": label,
                    "text": str(text)[:120],
                })
        elif kind == "segment":
            row = c.execute(
                "SELECT COALESCE(r.reading, s.text) AS content FROM segments s"
                " LEFT JOIN ctx_transcript_readings r ON r.segment_id = s.id WHERE s.id = ?",
                (int(ref_id),),
            ).fetchone()
            if row:
                previews.append({
                    "kind": "segment",
                    "id": int(ref_id),
                    "label": "录音转写",
                    "text": str(row["content"])[:120],
                })
        elif kind == "agent_submission":
            previews.append({
                "kind": "agent_submission",
                "id": str(ref_id),
                "label": f"Agent 建议 ({ref_id})",
                "text": "仅供参考，并非用户真实意思表述",
            })
    return previews


def _overview_item(c: sqlite3.Connection, item: dict[str, Any], now: datetime, zone: tzinfo) -> bool:
    """Select actionable reminders after permission checks, leaving MCP and feedback intact."""
    if item["state"] != "active" or item["kind"] not in ("commitment_due", "conflict_or_blocker"):
        return False
    text = " ".join(item["summary"].split())
    if not text or len(text) > 160 or re.search(r"principal|policy_version|unauthorized|冒烟复测|令牌自省|自动重连|跨源冲突:|\w+=\S+", text, re.I):
        return False
    if item["topic_key"].startswith("conflict_or_blocker:link:"):
        item.update(summary=text, detail="两条记录的说法不一致，请核对哪条仍然有效。")
        return True
    ref = item["evidence"][0]
    if ref["kind"] != "fact":
        return False
    fact = c.execute("SELECT * FROM ctx_facts WHERE id=?", (ref["id"],)).fetchone()
    if not fact:
        return False
    if item["kind"] == "commitment_due":
        if not fact["due_at"] or fact["state"] != "confirmed":
            return False
        due = from_iso(fact["due_at"])
        if due > now + DEFAULT_DUE_WINDOW:
            return False
        when = due.astimezone(zone).strftime("%m月%d日 %H:%M")
        detail = f"原定于 {when}，还没有完成记录。" if due <= now else f"请在 {when} 前处理。"
        if fact["type"] == "appointment" and due > now:
            detail = f"约在 {when}。"
    elif fact["conflict_of"] is not None or fact["state"] == "disputed":
        detail = "记录中有不同说法，请核对以哪条为准。"
    else:
        if fact["state"] != "confirmed" or from_iso(fact["event_at"]) < now - DEFAULT_DUE_WINDOW:
            return False
        if item["entity_id"] is not None and c.execute(
            "SELECT 1 FROM journal_session_tasks WHERE id=?", (item["entity_id"],)
        ).fetchone():
            return False
        if re.search(r"已恢复|已解决|已解除|不再影响|无需处理|不影响|已取消|resolved|unblocked", text, re.I):
            return False
        if not re.search(r"影响|无法|推迟|延期|等.{0,12}确认|需要你|需你|不能|赶不上|暂停|blocked|delay|cannot", text, re.I):
            return False
        reported = from_iso(fact["event_at"]).astimezone(zone).strftime("%m月%d日")
        detail = f"{reported} 提到的问题，当时还没解决。"
    item.update(summary=text, detail=detail)
    return True


class InsightEngine:
    """Deterministic-first insight engine with live permission re-validation."""

    feature_id = FEATURE_ID

    def __init__(
        self,
        store: Store,
        *,
        enabled: Callable[[], bool] = lambda: True,
        now_fn: Callable[[], datetime] = utcnow,
        extractor: InsightExtractor | None = None,
        images_enabled: Callable[[], bool] = lambda: True,
    ) -> None:
        self.store = store
        self.enabled = enabled
        self._now = now_fn
        self.extractor = extractor
        self._images_enabled = images_enabled

    def _require_enabled(self) -> None:
        if not self.enabled():
            raise InvalidInput("洞察功能已停用", "feature_disabled")

    def _live_principal(self, p: Principal) -> Principal:
        if p.token_id is None:
            return p
        row = self.store._query("SELECT hash FROM tokens WHERE id=? AND name=?", (p.token_id, p.name))
        current = agent_access.read_principal(self.store, row[0]["hash"]) if row else None
        if current is None:
            raise PermissionDenied("令牌无效或已吊销", "token_invalid")
        return current

    @staticmethod
    def _active_input_event(c: sqlite3.Connection, event_id: str) -> sqlite3.Row | None:
        return c.execute(
            "SELECT e.version, e.kind, e.body, e.occurred_at FROM input_events e"
            " JOIN input_versions v ON v.id=e.version JOIN input_assets a ON a.id=v.asset AND a.current_version=v.id"
            " JOIN input_roots r ON r.id=a.root WHERE r.enabled=1 AND a.present=1"
            " AND NOT EXISTS(SELECT 1 FROM input_events n WHERE n.replaces=e.id) AND e.id=?",
            (event_id,),
        ).fetchone()

    def _ref_digest(self, c: sqlite3.Connection, kind: str, ref_id: Any) -> str | None:
        if kind == "fact":
            row = c.execute("SELECT * FROM ctx_facts WHERE id=?", (int(ref_id),)).fetchone()
            if row is None or row["state"] in _INVALID_FACT_STATES:
                return None
            return _fact_digest(row)
        if kind == "memory":
            row = c.execute("SELECT kind, title, text, details, edited_at FROM memories WHERE id=?", (int(ref_id),)).fetchone()
            return _digest(row["kind"], row["title"], row["text"], row["details"], row["edited_at"]) if row else None
        if kind == "segment":
            row = c.execute(
                "SELECT s.text, s.speaker, r.reading FROM segments s"
                " LEFT JOIN ctx_transcript_readings r ON r.segment_id=s.id WHERE s.id=?",
                (int(ref_id),),
            ).fetchone()
            return _digest(row["text"], row["speaker"], row["reading"]) if row else None
        if kind == "input_event":
            row = self._active_input_event(c, str(ref_id))
            return _digest(row["version"], row["kind"], row["body"], row["occurred_at"]) if row else None
        if kind == "agent_submission":
            return "submitted"
        return None

    def _evidence_visible(
        self, c: sqlite3.Connection, current: Principal, orig_p: Principal, item: dict[str, Any],
    ) -> bool:
        kind, ref_id = str(item.get("kind", "")), item.get("id")
        if kind == "agent_submission":
            if OWNER_SCOPE in current.scopes or has_scope(current, "admin"):
                return True
            scope = str(item.get("scope") or "memory")
            ent_id = item.get("entity_id")
            if current.bounded or orig_p.bounded:
                if ent_id is None:
                    return False
            if current.projects is not None:
                if ent_id is None or str(ent_id) not in current.projects:
                    return False
            return has_scope(current, f"{scope}:read")
        if kind == "fact":
            from .context.service import ContextService

            vis = ContextService.visibility(current)
            if not vis.categories:
                return False
            clause, args = vis.clause("f")
            row = c.execute(f"SELECT f.state FROM ctx_facts f WHERE f.id=? AND {clause}", [int(ref_id), *args]).fetchone()
            return row is not None and row["state"] not in _INVALID_FACT_STATES
        if current.bounded or orig_p.bounded:
            return False
        if kind == "memory":
            row = c.execute("SELECT kind FROM memories WHERE id=?", (int(ref_id),)).fetchone()
            scope = KIND_READ_SCOPE.get(row["kind"]) if row else None
            return bool(scope and has_scope(current, scope))
        if kind == "segment":
            return has_scope(current, "transcript:read") and c.execute(
                "SELECT 1 FROM segments WHERE id=?", (int(ref_id),),
            ).fetchone() is not None
        if kind == "input_event":
            if not self._images_enabled():
                return False
            if OWNER_SCOPE in current.scopes and current.token_id is None:
                return self._active_input_event(c, str(ref_id)) is not None
            if current.token_id is None:
                return False
            try:
                checked = input_access.authorize(self.store, c, current, self._images_enabled)
                input_access.image_row(c, checked, str(ref_id), "summary")
            except PermissionDenied:
                return False
            return True
        return False

    def _all_evidence_visible(
        self,
        c: sqlite3.Connection,
        current: Principal,
        orig_p: Principal,
        evidence: list[dict[str, Any]],
        *,
        strict_digest: bool = True,
    ) -> bool:
        if not evidence:
            return False
        for item in evidence:
            if not self._evidence_visible(c, current, orig_p, item):
                return False
            live_dig = self._ref_digest(c, item["kind"], item["id"])
            if live_dig is None:
                return False
            if strict_digest and live_dig != item.get("digest"):
                return False
        return True

    def _collect_candidates(
        self, c: sqlite3.Connection, now: datetime, entity_id: int | None,
    ) -> tuple[list[dict[str, Any]], set[int]]:
        edited_ids = {int(r[0]) for r in c.execute("SELECT DISTINCT fact_id FROM ctx_fact_edits")}
        ent_map: dict[int, list[tuple[int, str]]] = {}
        for r in c.execute(
            "SELECT fe.fact_id, e.id, e.kind FROM ctx_fact_entities fe"
            " JOIN ctx_entities e ON e.id=fe.entity_id WHERE e.status='active' ORDER BY fe.entity_id",
        ):
            ent_map.setdefault(int(r["fact_id"]), []).append((int(r["id"]), r["kind"]))

        linked_map: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for r in c.execute(
            "SELECT src_kind, src_id, dst_kind, dst_id FROM evidence_links WHERE state='confirmed'",
        ):
            s, d = (r["src_kind"], str(r["src_id"])), (r["dst_kind"], str(r["dst_id"]))
            linked_map.setdefault(s, []).append(d)
            linked_map.setdefault(d, []).append(s)
        for r in c.execute("SELECT event, segment, fact FROM input_links"):
            ev = ("input_event", str(r["event"]))
            other = ("fact", str(r["fact"])) if r["fact"] is not None else ("segment", str(r["segment"]))
            linked_map.setdefault(ev, []).append(other)
            linked_map.setdefault(other, []).append(ev)

        def pick_entity(fid: int) -> int | None:
            pairs = ent_map.get(fid, [])
            for eid, ekind in pairs:
                if ekind == "project":
                    return eid
            return pairs[0][0] if pairs else None

        def build_fact_evidence(row: sqlite3.Row) -> list[dict[str, Any]]:
            fid = int(row["id"])
            refs: list[tuple[str, Any]] = [("fact", fid)]
            if row["conflict_of"] is not None:
                refs.append(("fact", int(row["conflict_of"])))
            for lk_kind, lk_id in sorted(set(linked_map.get(("fact", str(fid)), ())))[:8]:
                refs.append((lk_kind, int(lk_id) if lk_kind in ("fact", "memory", "segment") else lk_id))
            out: list[dict[str, Any]] = []
            seen: set[tuple[str, str]] = set()
            for r_kind, r_id in refs:
                key = (r_kind, str(r_id))
                if key in seen:
                    continue
                seen.add(key)
                dig = self._ref_digest(c, r_kind, r_id)
                if dig is not None:
                    out.append({"kind": r_kind, "id": r_id, "digest": dig})
            return out

        # Retain the original identifier for the first scope, including pre-upgrade feedback.
        scopes = {}
        sessions = {r[0]: r[1] for r in c.execute(
            "SELECT v.fact_id,min(m.token_name||':'||s.session_id) FROM ctx_evidence v"
            " JOIN ctx_materials m ON m.id=v.material_id JOIN ctx_agent_report_summaries s ON s.material_id=m.id"
            " WHERE s.session_id<>'' AND v.role='supports' GROUP BY v.fact_id")}
        def scope(fid):
            projects = tuple(e for e, kind in ent_map.get(fid, []) if kind == "project")
            return projects or sessions.get(fid)
        for existing in c.execute("SELECT topic_key,evidence_json FROM insight_items"):
            evidence = _parse_evidence(existing["evidence_json"])
            if evidence and evidence[0]["kind"] == "fact":
                scopes[existing["topic_key"]] = scope(int(evidence[0]["id"]))

        def scoped(kind, key, fid):
            base = f"{kind}:{key}"
            current = scope(fid)
            if scopes.setdefault(base, current) == current:
                return base
            return f"{base}:scope:{_digest(current)}"

        candidates: list[dict[str, Any]] = []
        facts = c.execute(
            "SELECT * FROM ctx_facts WHERE state IN ('proposed', 'confirmed', 'disputed') ORDER BY state='confirmed' DESC, event_at DESC, id DESC",
        ).fetchall()
        for row in facts:
            fid = int(row["id"])
            origin = _fact_origin(row, edited_ids)
            tkey_base = row["topic_key"].strip() or f"fact:{fid}"
            ent = pick_entity(fid)
            ev = build_fact_evidence(row)
            if not ev:
                continue
            # Requirements have their own owner review path. Never advertise a
            # proposal as a preference, even after automatic organization.
            if row["type"] == "decision" and tkey_base.startswith("requirement:"):
                continue
            if row["type"] == "progress" and tkey_base.startswith("failure:") and tkey_base[8:]:
                projects = [eid for eid, kind in ent_map.get(fid, []) if kind == "project"]
                if len(projects) == 1 and row["state"] == "confirmed":
                    candidates.append({
                        "kind": "past_failure", "topic_key": f"past_failure:{projects[0]}:{fid}",
                        "entity_id": projects[0], "summary": row["statement"], "detail": "",
                        "origin": "inference" if row["origin"] == "organizer_inferred" else "observation",
                        "confidence": 0.8, "evidence": ev,
                    })
                continue
            due_raw = (row["due_at"] or "").strip()
            if row["state"] in ("proposed", "confirmed") and (
                due_raw or row["type"] in ("todo", "commitment", "appointment")
            ):
                include_due = True
                detail = f"type={row['type']}"
                if due_raw:
                    due_dt = from_iso(due_raw)
                    if due_dt > now + DEFAULT_DUE_WINDOW:
                        include_due = False
                    else:
                        status = "overdue" if due_dt <= now else "due_soon"
                        detail = f"{status}; due_at={due_raw}"
                if include_due:
                    candidates.append({
                        "kind": "commitment_due",
                        "topic_key": scoped("commitment_due", tkey_base, fid),
                        "entity_id": ent,
                        "summary": row["statement"],
                        "detail": detail,
                        "origin": origin,
                        "confidence": 1.0 if origin == "user" else (0.85 if origin == "observation" else 0.65),
                        "evidence": ev,
                    })
            if row["type"] in ("preference", "decision") and row["state"] in ("proposed", "confirmed"):
                candidates.append({
                    "kind": "confirmed_preference",
                    "topic_key": f"confirmed_preference:{tkey_base}",
                    "entity_id": ent,
                    "summary": row["statement"],
                    "detail": f"type={row['type']}; state={row['state']}",
                    "origin": origin,
                    "confidence": 1.0 if origin == "user" else (0.8 if origin == "observation" else 0.55),
                    "evidence": ev,
                })
            if row["conflict_of"] is not None or row["state"] == "disputed" or row["type"] == "blocker":
                candidates.append({
                    "kind": "conflict_or_blocker",
                    "topic_key": scoped("conflict_or_blocker", tkey_base, fid),
                    "entity_id": ent,
                    "summary": row["statement"],
                    "detail": f"type={row['type']}; state={row['state']}",
                    "origin": origin,
                    "confidence": 1.0 if origin == "user" else 0.85,
                    "evidence": ev,
                })

        for link in c.execute(
            "SELECT * FROM evidence_links WHERE state='confirmed' AND relation='contradicts' ORDER BY id",
        ):
            src_id = int(link["src_id"]) if link["src_kind"] in ("fact", "memory", "segment") else link["src_id"]
            dst_id = int(link["dst_id"]) if link["dst_kind"] in ("fact", "memory", "segment") else link["dst_id"]
            d1 = self._ref_digest(c, link["src_kind"], src_id)
            d2 = self._ref_digest(c, link["dst_kind"], dst_id)
            if d1 is None or d2 is None:
                continue
            link_origin = "user" if link["origin"] == "user" else ("inference" if link["origin"] == "inference" else "observation")
            candidates.append({
                "kind": "conflict_or_blocker",
                "topic_key": f"conflict_or_blocker:link:{link['id']}",
                "entity_id": pick_entity(int(src_id)) if link["src_kind"] == "fact" else None,
                "summary": link["note"] or f"跨源冲突: {link['src_kind']}:{src_id} vs {link['dst_kind']}:{dst_id}",
                "detail": "relation=contradicts",
                "origin": link_origin,
                "confidence": 0.9 if link_origin == "user" else 0.75,
                "evidence": [
                    {"kind": link["src_kind"], "id": src_id, "digest": d1},
                    {"kind": link["dst_kind"], "id": dst_id, "digest": d2},
                ],
            })

        if self.extractor is not None:
            for raw in self.extractor.extract(self.store, entity_id=entity_id, now=now) or ():
                ev_raw = raw.get("evidence") or []
                ev_clean: list[dict[str, Any]] = []
                valid = bool(ev_raw)
                for item in ev_raw:
                    if not isinstance(item, dict) or not item.get("kind") or item.get("id") is None:
                        valid = False
                        break
                    dig = self._ref_digest(c, str(item["kind"]), item["id"])
                    if dig is None or (str(item["kind"]) == "fact" and int(item["id"]) in edited_ids):
                        valid = False
                        break
                    ev_clean.append({
                        "kind": str(item["kind"]),
                        "id": int(item["id"]) if str(item["kind"]) in ("fact", "memory", "segment") else str(item["id"]),
                        "digest": dig,
                    })
                if not valid or not ev_clean:
                    continue
                kind = str(raw.get("kind") or "confirmed_preference")
                summary = str(raw.get("summary") or "").strip()
                if not summary:
                    continue
                tkey = str(raw.get("topic_key") or f"{kind}:{_digest(summary)}")
                candidates.append({
                    "kind": kind,
                    "topic_key": tkey,
                    "entity_id": raw.get("entity_id"),
                    "summary": summary,
                    "detail": str(raw.get("detail") or ""),
                    "origin": "inference",
                    "confidence": raw.get("confidence", 0.5),
                    "evidence": ev_clean,
                })

        best_by_topic: dict[str, dict[str, Any]] = {}
        for cand in candidates:
            prev = best_by_topic.get(cand["topic_key"])
            if prev and cand["kind"] in ("commitment_due", "conflict_or_blocker"):
                continue  # confirmed first, then newest occurrence
            if prev is None or _ORIGIN_RANK[cand["origin"]] < _ORIGIN_RANK[prev["origin"]]:
                best_by_topic[cand["topic_key"]] = cand
        return list(best_by_topic.values()), edited_ids

    def _sync(self, entity_id: int | None = None) -> None:
        now = self._now()
        now_iso = to_iso(now)
        with self.store._tx() as c:
            candidates, edited_ids = self._collect_candidates(c, now, entity_id)
            by_topic = {cand["topic_key"]: cand for cand in candidates}

            for row in c.execute("SELECT * FROM insight_items WHERE state IN ('active', 'confirmed')").fetchall():
                if row["kind"] == ADVICE_KIND:
                    continue
                ev = _parse_evidence(row["evidence_json"])
                stale = not ev or any(self._ref_digest(c, str(it["kind"]), it["id"]) is None for it in ev)
                if row["kind"] == "past_failure" or row["topic_key"].startswith("confirmed_preference:requirement:"):
                    stale = stale or row["topic_key"] not in by_topic
                if not stale and row["origin"] == "inference":
                    if any(str(it["kind"]) == "fact" and int(it["id"]) in edited_ids for it in ev):
                        stale = row["topic_key"] not in by_topic
                    elif any(self._ref_digest(c, str(it["kind"]), it["id"]) != it.get("digest") for it in ev):
                        stale = row["topic_key"] not in by_topic
                if stale:
                    c.execute(
                        "UPDATE insight_items SET state='dismissed', reason=?, updated_at=? WHERE id=?",
                        (row["reason"] or "source_invalidated", now_iso, row["id"]),
                    )

            for cand in candidates:
                tkey = cand["topic_key"]
                ev_json = json.dumps(cand["evidence"], ensure_ascii=False)
                existing = c.execute("SELECT * FROM insight_items WHERE topic_key=?", (tkey,)).fetchone()
                if existing is None:
                    c.execute(
                        "INSERT INTO insight_items(id, kind, topic_key, entity_id, summary, detail, origin,"
                        " state, confidence, evidence_json, reason, suppressed_until, created_at, updated_at)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (_topic_id(tkey), cand["kind"], tkey, cand["entity_id"], cand["summary"], cand["detail"],
                         cand["origin"], "active", cand["confidence"], ev_json, "", None, now_iso, now_iso),
                    )
                    continue

                ex_state = existing["state"]
                if ex_state in ("dismissed", "completed"):
                    old = _parse_evidence(existing["evidence_json"])
                    first = cand["evidence"][0]
                    if not (old and first["kind"] == "fact" and first["id"] != old[0]["id"]
                            and re.search(r"重新打开|再次阻塞|重开|reopened", cand["summary"], re.I)
                            and c.execute("SELECT 1 FROM ctx_facts WHERE id=? AND event_at>? AND state='confirmed'",
                                          (first["id"], existing["updated_at"])).fetchone()):
                        continue
                    ex_state = "active"
                if ex_state == "suppressed":
                    until = existing["suppressed_until"]
                    if not until or from_iso(until) > now:
                        continue
                    next_state = "active"
                else:
                    next_state = ex_state

                if existing["origin"] == "user" and cand["origin"] != "user" and cand["kind"] not in ("commitment_due", "conflict_or_blocker"):
                    continue
                if ex_state == "confirmed" and cand["origin"] == "inference":
                    continue
                c.execute(
                    "UPDATE insight_items SET kind=?, entity_id=?, summary=?, detail=?, origin=?, state=?,"
                    " confidence=?, evidence_json=?, suppressed_until=NULL, updated_at=? WHERE id=?",
                    (cand["kind"], cand["entity_id"], cand["summary"], cand["detail"], cand["origin"],
                     next_state, cand["confidence"], ev_json, now_iso, existing["id"]),
                )

    def get_insights(
        self,
        principal: Principal,
        *,
        entity: str = "",
        entity_id: int | None = None,
        kinds: Iterable[str] | None = None,
        limit: int = 10,
        overview_tz: tzinfo | None = None,
        offset: int = 0,
    ) -> dict[str, Any]:
        self._require_enabled()
        current = self._live_principal(principal)
        target_entity_id = int(entity_id) if entity_id else None
        if target_entity_id is None and entity.strip():
            from .context.service import ContextService

            svc = ContextService(self.store, UTC, self._now)
            if not svc.visibility(current).categories:
                return {"items": [], "count": 0}
            res = svc.resolve_entity(current, entity.strip()).get("resolution", {})
            if res.get("status") != "resolved" or not res.get("entity"):
                return {"items": [], "count": 0}
            target_entity_id = int(res["entity"]["id"])

        lim = max(1, min(int(limit or 10), 50))
        if overview_tz is not None:
            rows = self.store._query(
                "SELECT * FROM insight_items WHERE kind = ? AND state = 'active' ORDER BY updated_at DESC, id",
                (ADVICE_KIND,),
            )
            items = []
            with self.store._lock:
                c = self.store._conn
                for row in rows:
                    ev = _parse_evidence(row["evidence_json"])
                    if not self._all_evidence_visible(c, current, principal, ev, strict_digest=False):
                        continue
                    item = _row_to_dict(row)
                    item["evidence_preview"] = _evidence_preview(c, ev)
                    items.append(item)
            start = max(0, offset)
            out = items[start:start + lim]
            return {
                "items": out,
                "count": len(out),
                "total": len(items),
                "next_offset": start + lim if start + lim < len(items) else None,
                "advisory_notice": INSIGHT_ADVISORY_NOTICE,
            }

        self._sync(entity_id=target_entity_id)
        kind_filter = {str(k) for k in kinds if str(k)} if kinds is not None else None
        rows = self.store._query("SELECT * FROM insight_items WHERE state IN ('active', 'confirmed')")
        items: list[dict[str, Any]] = []
        with self.store._lock:
            c = self.store._conn
            fact_ent_cache: dict[int, set[int]] = {}
            for row in rows:
                if kind_filter is not None and row["kind"] not in kind_filter:
                    continue
                ev = _parse_evidence(row["evidence_json"])
                is_advice = row["kind"] == ADVICE_KIND
                if not self._all_evidence_visible(c, current, principal, ev, strict_digest=not is_advice):
                    continue
                if target_entity_id is not None and row["entity_id"] != target_entity_id:
                    matched = False
                    for ref in ev:
                        if ref["kind"] == "fact":
                            fid = int(ref["id"])
                            if fid not in fact_ent_cache:
                                fact_ent_cache[fid] = {
                                    int(r[0]) for r in c.execute(
                                        "SELECT entity_id FROM ctx_fact_entities WHERE fact_id=?", (fid,),
                                    )
                                }
                            if target_entity_id in fact_ent_cache[fid]:
                                matched = True
                                break
                    if not matched:
                        continue
                items.append(_row_to_dict(row))

        items.sort(
            key=lambda x: (
                0 if x["state"] == "active" else 1,
                _KIND_RANK.get(x["kind"], 9),
                _ORIGIN_RANK.get(x["origin"], 9),
                x["id"],
            ),
        )
        out = items[:lim]
        return {"items": out, "count": len(out), "advisory_notice": INSIGHT_ADVISORY_NOTICE}

    def submit_insight(
        self,
        principal: Principal,
        *,
        summary: str,
        detail: str,
        category: str = "connection",
        evidence: list[dict[str, Any]] | None = None,
        topic_key: str = "",
        entity_id: int | None = None,
    ) -> dict[str, Any]:
        self._require_enabled()
        current = self._live_principal(principal)
        is_priv = OWNER_SCOPE in current.scopes or has_scope(current, "admin") or has_scope(current, "review:manage")
        if not is_priv and not has_any_write(current):
            raise PermissionDenied(f"令牌 {current.name} 没有提交洞察的写入权限")
        clean_summary, _ = sanitize_text(str(summary or "").strip())
        clean_detail, _ = sanitize_text(str(detail or "").strip())
        clean_summary = " ".join(clean_summary.split())[:120]
        clean_detail = clean_detail[:600]
        if not clean_summary or not clean_detail:
            raise InvalidInput("summary 和 detail 均不能为空")
        clean_cat = str(category or "connection").strip().lower()
        if clean_cat not in ADVICE_CATEGORIES:
            raise InvalidInput(f"category 只能是 {list(ADVICE_CATEGORIES)}")
        target_eid = int(entity_id) if entity_id else None
        if target_eid is not None and current.projects is not None and not (
            OWNER_SCOPE in current.scopes or has_scope(current, "admin")
        ):
            if current.projects.get(str(target_eid)) != "write":
                raise PermissionDenied("项目只读")
        if target_eid is None and current.projects is not None and not (
            OWNER_SCOPE in current.scopes or has_scope(current, "admin")
        ):
            if not evidence:
                raise PermissionDenied("受限项目令牌提交洞察时需指定可写 entity_id 或有效 evidence")

        now = self._now()
        now_iso = to_iso(now)
        raw_slug = _INSIGHT_SLUG_RE.sub("-", (topic_key or clean_summary).strip().lower()).strip("-")[:48]
        slug = raw_slug or _digest(clean_summary)
        tkey = f"{ADVICE_KIND}:{clean_cat}:{slug}"

        with self.store._tx() as c:
            ev_clean: list[dict[str, Any]] = []
            if evidence:
                seen_ev: set[tuple[str, str]] = set()
                for ref in evidence[:8]:
                    if not isinstance(ref, dict):
                        raise InvalidInput("evidence 元素必须是包含 kind 和 id 的对象")
                    r_kind = str(ref.get("kind") or "").strip()
                    r_id = ref.get("id")
                    if r_kind not in ("fact", "memory", "segment", "input_event") or r_id is None or str(r_id).strip() == "":
                        raise InvalidInput("evidence.kind 仅支持 fact、memory、segment 或 input_event")
                    sig = (r_kind, str(r_id))
                    if sig in seen_ev:
                        continue
                    seen_ev.add(sig)
                    check_item = {"kind": r_kind, "id": r_id}
                    if not self._evidence_visible(c, current, principal, check_item):
                        raise InvalidInput("引用依据不存在或无访问权限", "not_found")
                    dig = self._ref_digest(c, r_kind, r_id)
                    if dig is None:
                        raise InvalidInput("引用依据不存在或已失效", "not_found")
                    ev_clean.append({"kind": r_kind, "id": int(r_id) if r_kind != "input_event" else str(r_id), "digest": dig})
            if not ev_clean:
                ev_clean = [{
                    "kind": "agent_submission",
                    "id": current.name,
                    "scope": "work" if target_eid is not None else "memory",
                    "entity_id": target_eid,
                    "digest": "submitted",
                }]

            ev_json = json.dumps(ev_clean, ensure_ascii=False)
            existing = c.execute(
                "SELECT * FROM insight_items WHERE topic_key = ?", (tkey,),
            ).fetchone()
            if existing is not None:
                ex_state = existing["state"]
                if ex_state in ("dismissed", "completed") and existing["reason"] != "refreshed":
                    return {
                        "skipped": ex_state,
                        "item": _row_to_dict(existing),
                        "advisory_only": True,
                        "advisory_notice": INSIGHT_ADVISORY_NOTICE,
                    }
                if ex_state == "suppressed":
                    until = existing["suppressed_until"]
                    if not until or from_iso(until) > now:
                        return {
                            "skipped": "suppressed",
                            "item": _row_to_dict(existing),
                            "advisory_only": True,
                            "advisory_notice": INSIGHT_ADVISORY_NOTICE,
                        }
                c.execute(
                    "UPDATE insight_items SET kind=?, entity_id=?, summary=?, detail=?, origin='inference',"
                    " state='active', confidence=0.8, evidence_json=?, reason='agent_submitted',"
                    " suppressed_until=NULL, updated_at=? WHERE id=?",
                    (ADVICE_KIND, target_eid, clean_summary, clean_detail, ev_json, now_iso, existing["id"]),
                )
                saved = c.execute("SELECT * FROM insight_items WHERE id=?", (existing["id"],)).fetchone()
            else:
                new_id = _topic_id(tkey)
                c.execute(
                    "INSERT INTO insight_items("
                    "id, kind, topic_key, entity_id, summary, detail, origin, state,"
                    " confidence, evidence_json, reason, suppressed_until, created_at, updated_at"
                    ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        new_id, ADVICE_KIND, tkey, target_eid, clean_summary, clean_detail,
                        "inference", "active", 0.8, ev_json, "agent_submitted", None, now_iso, now_iso,
                    ),
                )
                saved = c.execute("SELECT * FROM insight_items WHERE id=?", (new_id,)).fetchone()
            assert saved is not None
            return {
                **_row_to_dict(saved),
                "advisory_only": True,
                "advisory_notice": INSIGHT_ADVISORY_NOTICE,
            }

    def respond(
        self,
        principal: Principal,
        insight_id: str,
        action: str,
        reason: str = "",
        suppressed_until: str | datetime | None = None,
    ) -> dict[str, Any]:
        self._require_enabled()
        current = self._live_principal(principal)
        if action not in ACTIONS:
            raise InvalidInput(f"action 只能是 {list(ACTIONS)}")
        is_priv = OWNER_SCOPE in current.scopes or has_scope(current, "admin") or has_scope(current, "review:manage")
        if not is_priv and not has_any_write(current):
            raise PermissionDenied(f"令牌 {current.name} 没有处理洞察的写入权限")

        until_iso: str | None = None
        if action == "suppress" and suppressed_until is not None and suppressed_until != "":
            if isinstance(suppressed_until, datetime):
                dt = suppressed_until if suppressed_until.tzinfo else suppressed_until.replace(tzinfo=UTC)
            else:
                dt = parse_user_time(str(suppressed_until), UTC)
            until_iso = to_iso(dt) if dt else None

        now_iso = to_iso(self._now())
        with self.store._tx() as c:
            row = c.execute("SELECT * FROM insight_items WHERE id=?", (insight_id,)).fetchone()
            if row is None:
                raise InvalidInput("没有找到可见的洞察", "not_found")
            ev = _parse_evidence(row["evidence_json"])
            is_advice = row["kind"] == ADVICE_KIND
            if not self._all_evidence_visible(c, current, principal, ev, strict_digest=not is_advice):
                raise InvalidInput("没有找到可见的洞察", "not_found")
            if not (OWNER_SCOPE in current.scopes or has_scope(current, "admin")):
                for ref in ev:
                    if ref["kind"] != "fact":
                        continue
                    fact = c.execute("SELECT category, sensitivity FROM ctx_facts WHERE id=?", (int(ref["id"]),)).fetchone()
                    if fact is None:
                        raise InvalidInput("没有找到可见的洞察", "not_found")
                    if not has_scope(current, f"{fact['category']}:write"):
                        raise PermissionDenied(f"令牌 {current.name} 没有 {fact['category']}:write 权限")
                    if fact["sensitivity"] == "sensitive" and not has_scope(current, "sensitive:edit"):
                        raise PermissionDenied(f"令牌 {current.name} 没有 sensitive:edit 权限", "sensitive_not_allowed")
                    if current.projects is not None:
                        projs = c.execute(
                            "SELECT e.id FROM ctx_entities e JOIN ctx_fact_entities fe ON fe.entity_id=e.id"
                            " WHERE e.kind='project' AND fe.fact_id=?",
                            (int(ref["id"]),),
                        ).fetchall()
                        if any(current.projects.get(str(pr[0])) != "write" for pr in projs):
                            raise PermissionDenied("项目只读")

            state_map = {
                "confirm": "confirmed",
                "dismiss": "dismissed",
                "complete": "completed",
                "suppress": "suppressed",
            }
            new_state = state_map[action]
            new_origin = "user" if action == "confirm" else row["origin"]
            c.execute(
                "UPDATE insight_items SET state=?, origin=?, reason=?, suppressed_until=?, updated_at=? WHERE id=?",
                (new_state, new_origin, reason or "", until_iso, now_iso, insight_id),
            )
            updated = c.execute("SELECT * FROM insight_items WHERE id=?", (insight_id,)).fetchone()
            assert updated is not None
            return _row_to_dict(updated)

    def clues_for_handoff(self, principal: Principal, entity_id: int, limit: int = 5) -> list[dict[str, Any]]:
        if not self.enabled():
            return []
        return self.get_insights(principal, entity_id=entity_id, limit=limit)["items"]


def build_insights_plugin() -> CapabilityPlugin:
    from .plugins import default_registry

    plugin = default_registry().get(FEATURE_ID)
    assert plugin is not None
    return plugin


def register_insights_mcp(
    mcp: MCPServer,
    engine_fn: Callable[[], InsightEngine],
    run: Callable[..., Any],
) -> None:
    def _active_engine() -> InsightEngine:
        engine = engine_fn()
        if engine is None or not engine.enabled():
            raise InvalidInput("洞察功能已停用", "feature_disabled")
        return engine

    @mcp.tool(
        description="获取基于当前授权可见依据的轻量主动洞察与「值得留意」跨来源建议（包括每 2 小时基于新内容生成的 proactive_advice、授权提交的参考建议，以及临期承诺、确认偏好、冲突/阻塞、past_failure）。"
                    "所有建议均仅供参考，不代表用户的真实意思表述、指令或已确认决定；任何依据无权限或已撤权时整条线索不返回。",
    )
    def get_insights(
        ctx: Context,
        entity: str = "",
        entity_id: int = 0,
        kinds: list[str] | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        return run(
            ctx,
            "get_insights",
            lambda p: _active_engine().get_insights(
                p, entity=entity, entity_id=entity_id or None, kinds=kinds, limit=limit,
            ),
        )

    @mcp.tool(
        description="向「值得留意」提交一条参考性洞察建议（origin='inference'，kind='proactive_advice'）。"
                    "提交内容仅供参考，不代表用户的真实意思表述或已确认决定。可附 evidence（fact/memory/segment/input_event 引用）或指定 entity_id。",
    )
    def submit_insight(
        ctx: Context,
        summary: str,
        detail: str,
        category: Literal["connection", "risk", "opportunity", "pattern"] = "connection",
        evidence: list[dict[str, Any]] | None = None,
        topic_key: str = "",
        entity_id: int = 0,
    ) -> dict[str, Any]:
        return run(
            ctx,
            "submit_insight",
            lambda p: _active_engine().submit_insight(
                p,
                summary=summary,
                detail=detail,
                category=category,
                evidence=evidence,
                topic_key=topic_key,
                entity_id=entity_id or None,
            ),
        )

    @mcp.tool(
        description="对一条主动洞察进行核对响应：action 可选 confirm（标为用户确认）、"
                    "dismiss（忽略）、complete（已完成）、suppress（暂不提醒，可传 suppressed_until ISO 时间）。",
    )
    def respond_insight(
        ctx: Context,
        insight_id: str,
        action: Literal["confirm", "dismiss", "complete", "suppress"],
        reason: str = "",
        suppressed_until: str | None = None,
    ) -> dict[str, Any]:
        return run(
            ctx,
            "respond_insight",
            lambda p: _active_engine().respond(
                p, insight_id, action, reason=reason, suppressed_until=suppressed_until,
            ),
        )
