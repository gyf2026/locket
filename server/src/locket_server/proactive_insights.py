"""Independent 2-hour holistic proactive insight analyzer ("值得留意").

Synthesizes user profile, recent open todos, active project progress, and recent
voice transcripts/summaries into 0–5 high-signal cross-source suggestions and
insights. Runs independently of material organization and stores results in
``insight_items`` with ``kind='proactive_advice'`` (no schema migration needed).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, tzinfo
import hashlib
import json
import logging
import re
import threading
from typing import Any

from .insights import InsightEngine, _digest, _parse_evidence, _topic_id
from .llm import ChatClient
from .sanitize import sanitize_text
from .store import Store
from .summarize import parse_json_object
from .timeutil import from_iso, to_iso, utcnow

log = logging.getLogger(__name__)

ADVICE_KIND = "proactive_advice"
INSIGHTS_INTERVAL_S = 2 * 3600
JOB_NAME = "proactive_insights"
MAX_ADVICE_ITEMS = 5
ADVICE_CATEGORIES = ("connection", "risk", "opportunity", "pattern")
_SLUG_RE = re.compile(r"[^a-z0-9\u4e00-\u9fff_-]+", re.I)

PROACTIVE_INSIGHTS_PROMPT = """你是 Locket 的跨来源全局洞察助手。下面按类别提供用户的最新整体信息：
- profile: 用户长期画像与已确认偏好（编号 M* / F*）
- todos: 近期未完成的待办与承诺（编号 F* / M*）
- projects: 活跃项目近 30 天的目标、进展、决定与阻塞（编号 F*）
- voice_and_conversations: 近期录音摘要、独立对话与转写片段（编号 M* / S*）
- previous_insights: 已生成或用户已处理过的洞察（请勿重复）

请站在全局视角，结合**多条跨来源或跨项目**的线索做整体分析，提出最多 5 条真正能让人「眼前一亮」的建议、发现或风险提醒。

严格禁止：
1. 不要列普通待办或提醒某事没做（待办已有单独模块）。
2. 不要做单条记录的冲突核对（例如「记录中有不同说法请核对」）。
3. 不要复述单条项目进展、日常流水、保活探测或心跳日志（如 PING-OK、状态码 200）。
4. 不要输出没有依据的空泛建议或鸡汤。如果确实没有值得提出的高价值洞察，请返回空数组 {"insights": []}。

每条洞察必须满足：
- category 只能是:
  - connection: 跨项目/跨录音/跨待办之间的隐藏关联或可复用经验
  - risk: 多个线索叠加暴露出的系统性风险、盲点或方向冲突
  - opportunity: 可立刻 leverage 的优化机会、提效建议或优先级建议
  - pattern: 反复出现的行为模式、瓶颈或环境趋势
- title: 简短有力的一句话标题（不超过 36 字，禁止出现 F*/M*/S* 等内部编号）
- advice: 2–3 句具体、可操作、有信息密度的洞察与建议（使用「你」称呼用户；用自然语言指代事件和项目，禁止在正文中出现 F968、M3、S8 等内部编号，编号只放在 evidence 数组里）
- evidence: 至少 1 个（建议 2 个及以上）来自输入数据的真实编号数组，如 ["F12", "M3", "S8"]
- topic_key: 简短稳定的英文/中文主题标识（便于去重）

只输出一个 JSON 对象，不要输出其他文字：
{"insights": [{"topic_key": "...", "category": "connection|risk|opportunity|pattern", "title": "...", "advice": "...", "evidence": ["F12", "M3"]}]}"""


_INTERNAL_REF_LIST = r"[FMS]\d+(?:\s*[、,，/]\s*[FMS]\d+)*"
_INTERNAL_REF_PAREN_RE = re.compile(
    rf"[（(\[]\s*(?P<prefix>见|参考|来源|依据|如)?\s*(?P<refs>{_INTERNAL_REF_LIST})\s*[）)\]]"
)
_INTERNAL_REF_TOKEN_RE = re.compile(r"[FMS]\d+")
_INTERNAL_REF_LOC_RE = re.compile(r"(?<![A-Za-z0-9_])([FMS]\d+)\s*(?:里|中)")
_INTERNAL_REF_INLINE_RE = re.compile(r"(?<![A-Za-z0-9_])([FMS]\d+)(?![A-Za-z0-9_])")
_COMMON_TECH_TOKENS = frozenset({
    "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10", "F11", "F12",
    "M1", "M2", "M3", "M4", "S3", "S24",
})


def _strip_internal_refs(text: str, refs: set[str] | frozenset[str] | None = None) -> str:
    """Remove internal fact/memory/segment IDs (e.g. F968, M3, S8) without touching tech terms."""
    allowed = {r.strip().upper() for r in refs if r and r.strip()} if refs else None

    def _replace_paren(match: re.Match[str]) -> str:
        tokens = _INTERNAL_REF_TOKEN_RE.findall(match.group("refs"))
        if allowed is not None:
            return "" if tokens and all(tok in allowed for tok in tokens) else match.group(0)
        if match.group("prefix") or any(tok not in _COMMON_TECH_TOKENS for tok in tokens):
            return ""
        return match.group(0)

    def _replace_loc(match: re.Match[str]) -> str:
        tok = match.group(1)
        if allowed is not None:
            return "此前记录中" if tok in allowed else match.group(0)
        return "此前记录中" if tok.startswith("F") and tok not in _COMMON_TECH_TOKENS else match.group(0)

    def _replace_inline(match: re.Match[str]) -> str:
        tok = match.group(1)
        if allowed is None or tok not in allowed or tok in _COMMON_TECH_TOKENS:
            return match.group(0)
        return ""

    cleaned = _INTERNAL_REF_PAREN_RE.sub(_replace_paren, text or "")
    cleaned = _INTERNAL_REF_LOC_RE.sub(_replace_loc, cleaned)
    cleaned = _INTERNAL_REF_INLINE_RE.sub(_replace_inline, cleaned)
    cleaned = re.sub(r"[（(]\s*[、,，/：:\s]*[）)]", "", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    cleaned = re.sub(r"\s+([，。、；：！？」）)\]])", r"\1", cleaned)
    return cleaned.strip()


def _normalize_slug(raw: str, fallback: str) -> str:
    cleaned = _SLUG_RE.sub("-", (raw or "").strip().lower()).strip("-")[:48]
    return cleaned or _digest(fallback)


class ProactiveInsightAnalyzer:
    """Runs holistic cross-source analysis on an independent 2-hour cadence."""

    def __init__(
        self,
        store: Store,
        tz_fn: Callable[[], tzinfo],
        chat_fn: Callable[[], ChatClient | None],
        enabled_fn: Callable[[], bool] = lambda: True,
        now_fn: Callable[[], datetime] = utcnow,
        images_enabled: Callable[[], bool] = lambda: True,
    ) -> None:
        self.store = store
        self._tz = tz_fn
        self._chat = chat_fn
        self._enabled = enabled_fn
        self._now = now_fn
        self._images_enabled = images_enabled
        self._lock = threading.Lock()

    def last_run_info(self) -> dict[str, Any]:
        rows = self.store._query("SELECT last_run_at, cursor FROM jobs WHERE name = ?", (JOB_NAME,))
        if not rows:
            return {"ran_at": None, "fingerprint": "", "item_fps": [], "generated": 0, "model": ""}
        cursor_raw = rows[0]["cursor"] or ""
        try:
            data = json.loads(cursor_raw) if cursor_raw else {}
            if isinstance(data, dict):
                raw_fps = data.get("item_fps")
                item_fps = [str(x) for x in raw_fps] if isinstance(raw_fps, list) else []
                return {
                    "ran_at": data.get("ran_at") or rows[0]["last_run_at"],
                    "fingerprint": str(data.get("fingerprint") or ""),
                    "item_fps": item_fps,
                    "generated": int(data.get("generated") or 0),
                    "model": str(data.get("model") or ""),
                }
        except (TypeError, ValueError):
            pass
        return {"ran_at": rows[0]["last_run_at"], "fingerprint": "", "item_fps": [], "generated": 0, "model": ""}

    def _gather_context(
        self, now: datetime,
    ) -> tuple[dict[str, Any], str, list[str], dict[str, tuple[str, int]], bool]:
        since_30d = to_iso(now - timedelta(days=30))
        since_14d = to_iso(now - timedelta(days=14))
        since_7d = to_iso(now - timedelta(days=7))
        zone = self._tz()

        valid_refs: dict[str, tuple[str, int]] = {}
        fp_parts: list[str] = []

        def fmt_date(iso: str | None) -> str:
            if not iso:
                return ""
            try:
                return from_iso(iso).astimezone(zone).strftime("%Y-%m-%d %H:%M")
            except (TypeError, ValueError):
                return str(iso)[:16]

        def add_fact(fid: int, updated_at: str) -> str:
            tag = f"F{fid}"
            valid_refs[tag] = ("fact", fid)
            fp_parts.append(f"{tag}:{updated_at}")
            return tag

        def add_memory(mid: int, edited_or_created: str) -> str:
            tag = f"M{mid}"
            valid_refs[tag] = ("memory", mid)
            fp_parts.append(f"{tag}:{edited_or_created}")
            return tag

        def add_segment(sid: int, started_at: str) -> str:
            tag = f"S{sid}"
            valid_refs[tag] = ("segment", sid)
            fp_parts.append(f"{tag}:{started_at}")
            return tag

        with self.store._lock:
            c = self.store._conn

            # 1. Profile & confirmed preferences
            profile_items: list[dict[str, Any]] = []
            prof_rows = c.execute(
                "SELECT id, text, created_at, edited_at FROM memories"
                " WHERE kind = 'profile' AND trim(text) <> '' AND trim(text) <> '无'"
                " ORDER BY created_at DESC, id DESC LIMIT 1",
            ).fetchall()
            for r in prof_rows:
                tag = add_memory(int(r["id"]), str(r["edited_at"] or r["created_at"]))
                profile_items.append({
                    "ref": tag,
                    "type": "daily_profile",
                    "at": fmt_date(r["created_at"]),
                    "text": sanitize_text(str(r["text"]))[0][:1200],
                })
            pref_rows = c.execute(
                "SELECT f.id, f.statement, f.event_at, f.updated_at FROM ctx_facts f"
                " WHERE f.type = 'preference' AND f.state = 'confirmed' AND f.sensitivity = 'normal'"
                " AND NOT EXISTS (SELECT 1 FROM ctx_fact_privacy p WHERE p.fact_id = f.id)"
                " ORDER BY f.event_at DESC, f.id DESC LIMIT 15",
            ).fetchall()
            for r in pref_rows:
                tag = add_fact(int(r["id"]), str(r["updated_at"]))
                profile_items.append({
                    "ref": tag,
                    "type": "preference",
                    "at": fmt_date(r["event_at"]),
                    "text": sanitize_text(str(r["statement"]))[0][:240],
                })

            # 2. Recent active todos & commitments
            todo_items: list[dict[str, Any]] = []
            todo_rows = c.execute(
                "SELECT f.id, f.type, f.statement, f.due_at, f.event_at, f.updated_at FROM ctx_facts f"
                " WHERE f.type IN ('todo', 'commitment', 'appointment')"
                " AND f.state = 'confirmed' AND f.sensitivity = 'normal'"
                " AND NOT EXISTS (SELECT 1 FROM ctx_fact_privacy p WHERE p.fact_id = f.id)"
                " ORDER BY CASE WHEN f.due_at IS NOT NULL THEN 0 ELSE 1 END, f.due_at ASC, f.event_at DESC LIMIT 20",
            ).fetchall()
            for r in todo_rows:
                tag = add_fact(int(r["id"]), str(r["updated_at"]))
                item: dict[str, Any] = {
                    "ref": tag,
                    "type": r["type"],
                    "at": fmt_date(r["event_at"]),
                    "text": sanitize_text(str(r["statement"]))[0][:240],
                }
                if r["due_at"]:
                    item["due_at"] = fmt_date(r["due_at"])
                todo_items.append(item)
            mem_todo_rows = c.execute(
                "SELECT id, title, details, created_at, edited_at FROM memories"
                " WHERE kind IN ('summary', 'conversation') AND created_at >= ?"
                " AND details IS NOT NULL AND details <> ''"
                " ORDER BY created_at DESC, id DESC LIMIT 15",
                (since_14d,),
            ).fetchall()
            added_mem_todos = 0
            for r in mem_todo_rows:
                if added_mem_todos >= 10:
                    break
                try:
                    det = json.loads(r["details"] or "{}")
                except (TypeError, ValueError):
                    continue
                if not isinstance(det, dict):
                    continue
                open_todos = [str(x).strip() for x in (det.get("my_todos") or []) if str(x).strip()]
                commitments = [str(x).strip() for x in (det.get("their_commitments") or []) if str(x).strip()]
                if not open_todos and not commitments:
                    continue
                tag = add_memory(int(r["id"]), str(r["edited_at"] or r["created_at"]))
                todo_items.append({
                    "ref": tag,
                    "type": "recording_todos",
                    "at": fmt_date(r["created_at"]),
                    "my_todos": [sanitize_text(x)[0][:120] for x in open_todos[:5]],
                    "their_commitments": [sanitize_text(x)[0][:120] for x in commitments[:5]],
                })
                added_mem_todos += 1

            # 3. Active projects & recent progress/decisions/blockers
            proj_rows = c.execute(
                "SELECT f.id, f.type, f.statement, f.event_at, f.updated_at,"
                " COALESCE(e.canonical_name, '') AS project_name"
                " FROM ctx_facts f"
                " LEFT JOIN ctx_fact_entities fe ON fe.fact_id = f.id"
                " LEFT JOIN ctx_entities e ON e.id = fe.entity_id AND e.kind = 'project' AND e.status = 'active'"
                " WHERE f.type IN ('goal', 'progress', 'decision', 'blocker', 'next')"
                " AND f.state = 'confirmed' AND f.sensitivity = 'normal'"
                " AND f.event_at >= ?"
                " AND NOT EXISTS (SELECT 1 FROM ctx_fact_privacy p WHERE p.fact_id = f.id)"
                " ORDER BY f.event_at DESC, f.id DESC LIMIT 40",
                (since_30d,),
            ).fetchall()
            grouped_projects: dict[str, list[dict[str, Any]]] = {}
            seen_pf: set[int] = set()
            for r in proj_rows:
                fid = int(r["id"])
                if fid in seen_pf:
                    continue
                seen_pf.add(fid)
                tag = add_fact(fid, str(r["updated_at"]))
                pname = str(r["project_name"] or "").strip() or "未归属项目"
                grouped_projects.setdefault(pname, []).append({
                    "ref": tag,
                    "type": r["type"],
                    "at": fmt_date(r["event_at"]),
                    "text": sanitize_text(str(r["statement"]))[0][:240],
                })
            # If no facts in last 30 days, fall back to latest confirmed project facts so cold/archive DBs still work.
            if not grouped_projects:
                fallback_rows = c.execute(
                    "SELECT f.id, f.type, f.statement, f.event_at, f.updated_at,"
                    " COALESCE(e.canonical_name, '') AS project_name"
                    " FROM ctx_facts f"
                    " LEFT JOIN ctx_fact_entities fe ON fe.fact_id = f.id"
                    " LEFT JOIN ctx_entities e ON e.id = fe.entity_id AND e.kind = 'project' AND e.status = 'active'"
                    " WHERE f.type IN ('goal', 'progress', 'decision', 'blocker', 'next')"
                    " AND f.state = 'confirmed' AND f.sensitivity = 'normal'"
                    " AND NOT EXISTS (SELECT 1 FROM ctx_fact_privacy p WHERE p.fact_id = f.id)"
                    " ORDER BY f.event_at DESC, f.id DESC LIMIT 40",
                ).fetchall()
                for r in fallback_rows:
                    fid = int(r["id"])
                    if fid in seen_pf:
                        continue
                    seen_pf.add(fid)
                    tag = add_fact(fid, str(r["updated_at"]))
                    pname = str(r["project_name"] or "").strip() or "未归属项目"
                    grouped_projects.setdefault(pname, []).append({
                        "ref": tag,
                        "type": r["type"],
                        "at": fmt_date(r["event_at"]),
                        "text": sanitize_text(str(r["statement"]))[0][:240],
                    })

            # 4. Recent voice summaries, conversations, and transcript segments
            voice_items: list[dict[str, Any]] = []
            sum_rows = c.execute(
                "SELECT id, kind, title, text, created_at, edited_at FROM memories"
                " WHERE kind IN ('summary', 'conversation') AND created_at >= ? AND trim(text) <> ''"
                " ORDER BY created_at DESC, id DESC LIMIT 12",
                (since_14d,),
            ).fetchall()
            for r in sum_rows:
                title_s = sanitize_text(str(r["title"] or ""))[0][:80]
                text_s = sanitize_text(str(r["text"]))[0][:360]
                tag = add_memory(
                    int(r["id"]),
                    f"{r['edited_at'] or r['created_at']}:{_digest(title_s + ':' + text_s)[:8]}",
                )
                voice_items.append({
                    "ref": tag,
                    "type": r["kind"],
                    "at": fmt_date(r["created_at"]),
                    "title": title_s,
                    "text": text_s,
                })
            seg_rows = c.execute(
                "SELECT s.id, s.started_at, s.speaker, s.speaker_label,"
                " COALESCE(r.reading, s.text) AS content"
                " FROM segments s LEFT JOIN ctx_transcript_readings r ON r.segment_id = s.id"
                " WHERE s.started_at >= ? AND trim(COALESCE(r.reading, s.text)) <> ''"
                " ORDER BY s.started_at DESC, s.id DESC LIMIT 25",
                (since_7d,),
            ).fetchall()
            for r in seg_rows:
                text = str(r["content"] or "").strip()
                if len(text) < 4:
                    continue
                spk = "我" if r["speaker"] == "me" else (
                    r["speaker_label"].partition(":")[2]
                    if (r["speaker_label"] or "").startswith("person:")
                    else ("他人" if r["speaker"] == "other" else "说话人")
                )
                tag = add_segment(
                    int(r["id"]),
                    f"{r['started_at']}:{_digest(spk + ':' + text)[:8]}",
                )
                voice_items.append({
                    "ref": tag,
                    "type": "transcript",
                    "at": fmt_date(r["started_at"]),
                    "speaker": spk,
                    "text": sanitize_text(text)[0][:200],
                })

            # 4.5 People notes & confirmed aliases (does not count as has_data by itself)
            people_notes: list[dict[str, Any]] = []
            try:
                p_rows = c.execute(
                    "SELECT id, canonical_name, attrs, updated_at FROM ctx_entities"
                    " WHERE kind = 'person' AND status = 'active'"
                    " ORDER BY updated_at DESC, id DESC LIMIT 20",
                ).fetchall()
                alias_map: dict[int, list[str]] = {}
                for ar in c.execute("SELECT entity_id, alias FROM ctx_aliases WHERE confirmed = 1").fetchall():
                    alias_map.setdefault(int(ar[0]), []).append(str(ar[1]))
                for pr in p_rows:
                    eid = int(pr["id"])
                    try:
                        pattrs = json.loads(pr["attrs"] or "{}") if pr["attrs"] else {}
                    except (TypeError, ValueError):
                        pattrs = {}
                    note = str(pattrs.get("note") or "").strip() if isinstance(pattrs, dict) else ""
                    aliases = alias_map.get(eid, [])[:6]
                    if not note and not aliases:
                        continue
                    pname = str(pr["canonical_name"])
                    entry: dict[str, Any] = {"name": pname}
                    if aliases:
                        entry["aliases"] = aliases
                    if note:
                        entry["note"] = sanitize_text(note)[0][:180]
                    people_notes.append(entry)
                    fp_parts.append(f"P{eid}:{pr['updated_at']}:{_digest(pname + ':' + note + ':' + ','.join(aliases))[:8]}")
            except Exception:
                pass

            # 5. Previous proactive insights so LLM avoids duplicates
            prev_rows = c.execute(
                "SELECT topic_key, summary, state, reason FROM insight_items"
                " WHERE kind = ? ORDER BY updated_at DESC LIMIT 30",
                (ADVICE_KIND,),
            ).fetchall()
            prev_items = [
                {
                    "topic_key": str(r["topic_key"]),
                    "title": str(r["summary"])[:100],
                    "state": str(r["state"]),
                }
                for r in prev_rows
                if not (r["state"] == "dismissed" and r["reason"] == "refreshed")
            ]

        has_data = bool(valid_refs)
        payload = {
            "now": now.astimezone(zone).strftime("%Y-%m-%d %H:%M"),
            "profile": profile_items,
            "todos": todo_items,
            "projects": grouped_projects,
            "voice_and_conversations": voice_items,
            "people_notes": people_notes,
            "previous_insights": prev_items,
        }
        fp_parts.sort()
        fingerprint = hashlib.sha256("\n".join(fp_parts).encode("utf-8")).hexdigest()[:24]
        item_fps = sorted({_digest(p)[:8] for p in fp_parts})
        return payload, fingerprint, item_fps, valid_refs, has_data

    def _fit_budget(self, payload: dict[str, Any], chat: ChatClient) -> str:
        from .llm import _effective_output, _effective_window

        window = _effective_window(chat, 32768)
        output = _effective_output(chat) or min(8192, window // 4)
        budget = max(2000, window - output - len(PROACTIVE_INSIGHTS_PROMPT.encode("utf-8")) - 512)
        text = json.dumps(payload, ensure_ascii=False)
        while len(text.encode("utf-8")) > budget:
            if payload.get("voice_and_conversations"):
                payload["voice_and_conversations"].pop()
            elif payload.get("todos"):
                payload["todos"].pop()
            elif payload.get("projects"):
                biggest = max(payload["projects"].items(), key=lambda kv: len(kv[1]))
                if len(biggest[1]) > 1:
                    biggest[1].pop()
                else:
                    payload["projects"].pop(biggest[0])
            elif payload.get("people_notes"):
                payload["people_notes"].pop()
            elif payload.get("previous_insights"):
                payload["previous_insights"].pop()
            else:
                break
            text = json.dumps(payload, ensure_ascii=False)
        return text

    def run_once(self, *, force: bool = False) -> dict[str, Any]:
        if not self._enabled():
            return {"ran": False, "skipped": "disabled", "generated": 0}
        chat = self._chat()
        if chat is None:
            return {"ran": False, "skipped": "no_model", "generated": 0}
        if not self._lock.acquire(blocking=False):
            return {"ran": False, "skipped": "busy", "generated": 0}
        try:
            from .context.propagation import clear_insights_dirty_tx, get_insights_dirty

            now = self._now()
            now_iso = to_iso(now)
            info = self.last_run_info()
            dirty_at = get_insights_dirty(self.store) if not force else None
            if not force and dirty_at:
                try:
                    dirty_age = (now - from_iso(dirty_at)).total_seconds()
                    if dirty_age < 20:
                        return {
                            "ran": False,
                            "skipped": "debounce",
                            "retry_after_s": max(1, int(20 - dirty_age) + 1),
                            "generated": 0,
                        }
                except (TypeError, ValueError):
                    pass
                if info["ran_at"]:
                    try:
                        elapsed = (now - from_iso(info["ran_at"])).total_seconds()
                        if elapsed < 60:
                            return {
                                "ran": False,
                                "skipped": "debounce",
                                "retry_after_s": max(1, int(60 - elapsed) + 1),
                                "generated": 0,
                            }
                    except (TypeError, ValueError):
                        pass
            elif not force and info["ran_at"]:
                try:
                    last_dt = from_iso(info["ran_at"])
                    if (now - last_dt).total_seconds() < INSIGHTS_INTERVAL_S:
                        return {"ran": False, "skipped": "cooldown", "generated": 0}
                except (TypeError, ValueError):
                    pass

            payload, fingerprint, item_fps, valid_refs, has_data = self._gather_context(now)
            if not has_data:
                if dirty_at:
                    with self.store._tx() as c:
                        clear_insights_dirty_tx(c, dirty_at)
                return {"ran": False, "skipped": "no_data", "generated": 0}
            no_new_content = bool(
                (fingerprint and fingerprint == info["fingerprint"])
                or (not dirty_at and info["item_fps"] and set(item_fps).issubset(set(info["item_fps"])))
            )
            if not force and no_new_content:
                with self.store._tx() as c:
                    cursor = json.dumps({
                        "ran_at": now_iso,
                        "fingerprint": info["fingerprint"] or fingerprint,
                        "item_fps": info["item_fps"] or item_fps,
                        "generated": info["generated"],
                        "model": str(info.get("model") or getattr(chat, "model", "") or ""),
                    }, ensure_ascii=False)
                    self.store._set_job_tx(c, JOB_NAME, now, cursor)
                    clear_insights_dirty_tx(c, dirty_at)
                return {"ran": False, "skipped": "unchanged", "generated": 0}

            user_content = self._fit_budget(payload, chat)
            reply = chat.chat([
                {"role": "system", "content": PROACTIVE_INSIGHTS_PROMPT},
                {"role": "user", "content": user_content},
            ])
            data = parse_json_object(reply.content or "")
            raw_list = data.get("insights") if isinstance(data, dict) else None
            if not isinstance(raw_list, list):
                raise ValueError("洞察模型没有返回合法的 JSON insights 数组")

            helper = InsightEngine(
                self.store, enabled=self._enabled, now_fn=self._now, images_enabled=self._images_enabled,
            )
            validated: list[dict[str, Any]] = []
            seen_topics: set[str] = set()
            with self.store._tx() as c:
                for raw in raw_list[:MAX_ADVICE_ITEMS]:
                    if not isinstance(raw, dict):
                        continue
                    category = str(raw.get("category") or "connection").strip().lower()
                    if category not in ADVICE_CATEGORIES:
                        category = "connection"
                    ev_raw = raw.get("evidence")
                    if not isinstance(ev_raw, list):
                        continue
                    ev_clean: list[dict[str, Any]] = []
                    ev_tokens: set[str] = set()
                    seen_ev: set[tuple[str, int]] = set()
                    for ref_token in ev_raw[:8]:
                        key = str(ref_token or "").strip().upper()
                        target = valid_refs.get(key)
                        if target is None or target in seen_ev:
                            continue
                        seen_ev.add(target)
                        ev_tokens.add(key)
                        r_kind, r_id = target
                        dig = helper._ref_digest(c, r_kind, r_id)
                        if dig is not None:
                            ev_clean.append({"kind": r_kind, "id": r_id, "digest": dig})
                    if not ev_clean:
                        continue
                    title, _ = sanitize_text(_strip_internal_refs(str(raw.get("title") or "").strip(), ev_tokens))
                    advice, _ = sanitize_text(_strip_internal_refs(str(raw.get("advice") or "").strip(), ev_tokens))
                    title = " ".join(title.split())[:120]
                    advice = advice[:600]
                    if not title or not advice:
                        continue
                    slug = _normalize_slug(str(raw.get("topic_key") or ""), title)
                    tkey = f"{ADVICE_KIND}:{category}:{slug}"
                    if tkey in seen_topics:
                        continue
                    seen_topics.add(tkey)
                    validated.append({
                        "topic_key": tkey,
                        "category": category,
                        "summary": title,
                        "detail": advice,
                        "evidence": ev_clean,
                    })

                keep_topics = [item["topic_key"] for item in validated]
                if keep_topics:
                    marks = ",".join("?" for _ in keep_topics)
                    c.execute(
                        f"UPDATE insight_items SET state='dismissed', reason='refreshed', updated_at=?"
                        f" WHERE kind=? AND state='active' AND reason <> 'agent_submitted' AND topic_key NOT IN ({marks})",
                        (now_iso, ADVICE_KIND, *keep_topics),
                    )
                else:
                    c.execute(
                        "UPDATE insight_items SET state='dismissed', reason='refreshed', updated_at=?"
                        " WHERE kind=? AND state='active' AND reason <> 'agent_submitted'",
                        (now_iso, ADVICE_KIND),
                    )

                saved = 0
                for item in validated:
                    tkey = item["topic_key"]
                    ev_json = json.dumps(item["evidence"], ensure_ascii=False)
                    existing = c.execute(
                        "SELECT id, state, reason, suppressed_until FROM insight_items WHERE topic_key = ?",
                        (tkey,),
                    ).fetchone()
                    if existing is None:
                        c.execute(
                            "INSERT INTO insight_items("
                            "id, kind, topic_key, entity_id, summary, detail, origin, state,"
                            " confidence, evidence_json, reason, suppressed_until, created_at, updated_at"
                            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                _topic_id(tkey), ADVICE_KIND, tkey, None, item["summary"], item["detail"],
                                "inference", "active", 0.85, ev_json, "", None, now_iso, now_iso,
                            ),
                        )
                        saved += 1
                        continue
                    ex_state = existing["state"]
                    if ex_state in ("dismissed", "completed") and existing["reason"] != "refreshed":
                        continue
                    if ex_state == "suppressed":
                        until = existing["suppressed_until"]
                        if not until or from_iso(until) > now:
                            continue
                    c.execute(
                        "UPDATE insight_items SET kind=?, summary=?, detail=?, origin='inference', state='active',"
                        " confidence=0.85, evidence_json=?, reason='', suppressed_until=NULL, updated_at=?"
                        " WHERE id=?",
                        (ADVICE_KIND, item["summary"], item["detail"], ev_json, now_iso, existing["id"]),
                    )
                    saved += 1

                cursor = json.dumps({
                    "ran_at": now_iso,
                    "fingerprint": fingerprint,
                    "item_fps": item_fps,
                    "generated": saved,
                    "model": str(reply.serving_model or getattr(chat, "model", "") or ""),
                }, ensure_ascii=False)
                self.store._set_job_tx(c, JOB_NAME, now, cursor)
                clear_insights_dirty_tx(c, dirty_at)
            log.info("全局主动洞察分析完成: 生成 %s 条建议", saved)
            return {"ran": True, "generated": saved, "last_analyzed_at": now_iso}
        finally:
            self._lock.release()
