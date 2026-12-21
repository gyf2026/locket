"""跨 Agent 上下文服务:上报、取证、确认、纠正、删除、观测。读取路径不调用生成式模型。"""

from __future__ import annotations

import difflib
import hashlib
import heapq
import json
import ntpath
import posixpath
import re
import sqlite3
import time as _time
import unicodedata
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, tzinfo
from typing import Any

from ..permissions import OWNER_SCOPE, can_delete_source, expand_scopes, has_scope
from ..sanitize import sanitize_text
from .. import input_dimensions as dims
from ..service import InvalidInput, PermissionDenied, parse_page_cursor, parse_user_time
from ..store import Principal, Store
from ..timeutil import from_iso, to_iso, to_user_iso, utcnow
from . import retrieval
from .project_identity import bind_named_project, entity_keys, project_entities, project_repository, rename_project
from .repo import OPEN_STATES, ContextRepo, StateError, historical_report_signature, norm
from .requirements import is_requirement
from .resolver import Resolution, Resolver, Visibility, parse_entity_ref
from .schema import ENTITY_KINDS, FACT_CATEGORIES, FACT_TYPE_CATEGORY, FACT_TYPES, SENSITIVITIES

MAX_STATEMENT = 500
MAX_NAME = 60
MAX_ITEMS = 50
MAX_LIMIT = 50
RESPONSE_BYTE_CAP = 24_000
FUTURE_SLACK = timedelta(minutes=5)
STATE_WEIGHT = {"confirmed": 3.0, "disputed": 1.5, "proposed": 1.0, "done": 0.5, "cancelled": 0.2, "merged": 0.1}
CLOSED_STATES = ("done", "cancelled", "superseded", "retracted", "merged")
# P4-WP11 语义去重/合并阈值。
AUTO_MERGE_THRESHOLD = 0.86
SUGGEST_THRESHOLD = 0.55
STATUS_TYPES = frozenset({"goal", "progress", "decision", "blocker", "next", "todo", "commitment"})
_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")


def _parse_turn_from_body(body: str) -> dict[str, Any] | None:
    """Parse structured turn provenance from material body across all supported turn sources."""
    tail = (body or "").rsplit("\n", 1)[-1].strip()
    if not tail.startswith('{"turn":'):
        return None
    try:
        parsed = json.loads(tail)
    except (TypeError, ValueError):
        return None
    turn = parsed.get("turn") if isinstance(parsed, dict) else None
    if not isinstance(turn, dict):
        return None
    source = turn.get("source")
    if source not in ("original", "structured", "compressed", "session"):
        return None
    key = "summary" if source in ("compressed", "session") else "user"
    text = str(turn.get(key) or "").strip()
    if not text:
        return None
    return {
        "input_source": source,
        "text": text,
        "reply": str(turn.get("reply") or "").strip(),
        "trigger": str(turn.get("trigger") or "").strip(),
    }


def _turn_body(turn: dict[str, Any]) -> tuple[str, str, list[dict[str, str]]]:
    """Keep provenance in the material itself, including when only a digest survives."""
    if not isinstance(turn, dict):
        raise InvalidInput("turn 必须是对象")
    source = turn.get("source")
    if source not in ("original", "structured", "compressed", "session"):
        raise InvalidInput("turn.source 必须是 original、structured、compressed 或 session")
    digest = source in ("compressed", "session")
    key = "summary" if digest else "user"
    allowed = {"source", "id", key, "reply"}
    if "trigger" in turn:
        if turn["trigger"] != "scheduled":
            raise InvalidInput("turn.trigger 仅支持 scheduled")
        allowed.add("trigger")
    if turn.keys() - allowed or any(not isinstance(v, str) for v in turn.values()):
        raise InvalidInput("turn 字段无效，请按来源提交字符串字段")
    content = turn.get(key, "")
    if not content.strip():
        raise InvalidInput(f"turn.{key} 不能为空")
    warnings: list[dict[str, str]] = []
    if source == "original":
        if len(content) > 1000:
            raise InvalidInput("超过 1000 字的用户输入请结构化整理后用 structured 提交")
        if len(content) > 500:
            warnings.append({
                "code": "turn_user_over_500",
                "field": "turn.user",
                "message": "本次用户输入未压缩到500字以内（本次已正常接收；超过500字建议改用 structured 分项整理，超过1000字将拒绝）。",
            })
    reply = turn.get("reply", "")
    if len(reply) > 1000:
        raise InvalidInput("turn.reply 超过 1000 字，请适度摘要压缩到 500 字以内")
    if len(reply) > 500:
        warnings.append({
            "code": "turn_reply_over_500",
            "field": "turn.reply",
            "message": "本次Agent回复未压缩到500字以内（本次已正常接收；超过500字建议适度摘要压缩，超过1000字将拒绝）。",
        })
    mid = turn.get("id", "").strip()
    if len(mid) > 200:
        raise InvalidInput("turn.id 最多 200 个字符")
    data = {k: sanitize_text(v)[0] for k, v in turn.items() if k != "id"}
    return json.dumps({"turn": data}, ensure_ascii=False, sort_keys=True), mid, warnings


def _similarity(a: str, b: str) -> float:
    """max(difflib 归一化相似度, token Jaccard)。"""
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return 0.0
    ratio = difflib.SequenceMatcher(None, na, nb).ratio()
    ta = set(_TOKEN_RE.findall(na))
    tb = set(_TOKEN_RE.findall(nb))
    union = ta | tb
    jac = len(ta & tb) / len(union) if union else 0.0
    return max(ratio, jac)


class NotFound(InvalidInput):
    """对象不存在,或调用方无权看到。两种情况对外表现一致,避免泄露存在性。"""

    def __init__(self, message: str = "没有找到可见的记录") -> None:
        super().__init__(message, "not_found")


def _rrf(ranks: Sequence[list[int]], k: int = 60) -> dict[int, float]:
    out: dict[int, float] = {}
    for lst in ranks:
        for i, fid in enumerate(lst):
            out[fid] = out.get(fid, 0.0) + 1.0 / (k + i + 1)
    return out


class ContextService:
    def __init__(
        self,
        store: Store,
        tz: tzinfo,
        now_fn: Callable[[], datetime] = utcnow,
        embedder: Any | None = None,
        resolver_weights: dict[str, float] | None = None,
        images_enabled: Callable[[], bool] | None = None,
        insights_enabled: Callable[[], bool] | None = None,
    ) -> None:
        self.store = store
        self.tz = tz
        self._now = now_fn
        self.embedder = embedder
        self.repo = ContextRepo(store)
        self.resolver = Resolver(self.repo, now_fn, weights=resolver_weights)
        # 是否有可用的整理模型;由 ContextOrganizer 维护,供材料状态接口展示。
        self.organizer_ready: bool | None = None
        self.wake_organizer: Callable[[], None] | None = None
        self.wake_insights: Callable[[], None] | None = None
        self.unpause_organizer: Callable[[], None] | None = None
        self.images_enabled: Callable[[], bool] = images_enabled or (lambda: True)
        self.insights_enabled: Callable[[], bool] = insights_enabled or (lambda: True)
        self._vec_cache: dict[tuple[str, str], tuple[tuple[int, int, int], Any, Any]] = {}

    def _collect_linked_evidence(self, p: Principal, fact_ids: Iterable[int]) -> list[dict[str, Any]]:
        unique_fids = list(dict.fromkeys(int(fid) for fid in fact_ids))
        if not unique_fids:
            return []
        from ..evidence_graph import EvidenceGraph, SourceRef
        graph = EvidenceGraph(self.store, images_enabled=self.images_enabled)
        seen: set[tuple[str, str, str]] = set()
        items: list[dict[str, Any]] = []
        for fid in unique_fids:
            for item in graph.resolve_linked(p, SourceRef("fact", str(fid)), images_enabled=self.images_enabled):
                key = (str(item["link_id"]), str(item["kind"]), str(item["id"]))
                if key in seen:
                    continue
                seen.add(key)
                items.append({**item, "fact_id": fid})
        return items

    # ---- 权限 ----

    @staticmethod
    def can_confirm(p: Principal) -> bool:
        return OWNER_SCOPE in p.scopes or "admin" in expand_scopes(p.scopes)

    @staticmethod
    def visibility(p: Principal) -> Visibility:
        cats = frozenset(c for c in FACT_CATEGORIES if has_scope(p, f"{c}:read"))
        return Visibility(cats, has_scope(p, "sensitive:read"),
                          tuple(map(int, p.projects)) if p.projects is not None else None,
                          p.token_id if p.filtered else None)

    def _require_read(self, p: Principal) -> Visibility:
        vis = self.visibility(p)
        if not vis.categories:
            raise PermissionDenied(f"令牌 {p.name} 没有任何类别的读取权限")
        return vis

    def _authorize_fact(self, p: Principal, row: sqlite3.Row, need: str) -> None:
        """need: read | write | edit。无权时一律表现为不存在,不泄露记录是否存在。"""
        cat = row["category"]
        if p.bounded:
            vis = self.visibility(p)
            clause, args = vis.clause("f")
            if not self.repo.one(f"SELECT 1 FROM ctx_facts f WHERE f.id=? AND {clause}", [row["id"], *args]):
                raise NotFound()
            if need != "read" and p.projects is not None:
                projects = self.repo.q("SELECT e.id FROM ctx_entities e JOIN ctx_fact_entities fe ON fe.entity_id=e.id"
                                       " WHERE e.kind='project' AND fe.fact_id=?", (row["id"],))
                if any(p.projects.get(str(r[0])) != "write" for r in projects):
                    raise PermissionDenied("项目只读")
        if not has_scope(p, f"{cat}:read"):
            raise NotFound()
        sensitive = row["sensitivity"] == "sensitive"
        if sensitive and not has_scope(p, "sensitive:read"):
            raise NotFound()
        if need in ("write", "edit") and not has_scope(p, f"{cat}:write"):
            raise PermissionDenied(f"令牌 {p.name} 没有 {cat}:write 权限")
        if need == "edit" and sensitive and not has_scope(p, "sensitive:edit"):
            raise PermissionDenied(f"令牌 {p.name} 没有 sensitive:edit 权限", "sensitive_not_allowed")

    # ---- 时间与文本 ----

    def _time(self, value: str | datetime | None, field: str) -> datetime | None:
        if value is None or value == "":
            return None
        if isinstance(value, datetime):
            return value if value.tzinfo else value.replace(tzinfo=self.tz)
        try:
            return parse_user_time(value, self.tz)
        except InvalidInput as err:
            raise InvalidInput(f"{field}: {err}") from None

    def _ts(self, iso: str | None) -> str | None:
        return to_user_iso(from_iso(iso), self.tz) if iso else None

    @staticmethod
    def _clean(text: str, limit: int, field: str) -> str:
        t = (text or "").strip()
        if not t:
            raise InvalidInput(f"{field} 不能为空")
        out, _ = sanitize_text(t)
        return out[:limit]

    # ---- 上报 ----

    def _organizer_model(self) -> dict[str, Any]:
        """仅返回最近一次提取结果。stdio 不加载模型，从 serve 心跳读取配置状态。"""
        from ..status import STALE_S
        saved = self.store.get_status()
        ready = self.organizer_ready
        if ready is None:
            beat = saved.get("serve")
            if (not beat or beat["value"].get("stopped")
                    or (utcnow() - from_iso(beat["updated_at"])).total_seconds() >= STALE_S):
                return {"status": "heartbeat_missing"}
            ready = beat["value"].get("organizer_ready")
        if ready is False:
            return {"status": "not_configured"}
        last = saved.get("organizer_model")
        if not last:
            return {"status": "unknown"}
        return {"status": last["value"], "at": last["updated_at"]}

    def _can_link_project(self, eid: int, vis: Visibility, can_read_work: bool) -> bool:
        if can_read_work:
            return self.resolver._has_visible_or_no_facts(eid, vis)
        total = self.repo.one("SELECT COUNT(*) FROM ctx_fact_entities WHERE entity_id = ?", (eid,))
        if not total or total[0] == 0:
            return not vis.bounded
        check_vis = Visibility(frozenset(FACT_CATEGORIES), vis.sensitive, vis.projects, vis.token_id)
        clause, params = check_vis.clause("f")
        return self.repo.one(
            "SELECT 1 FROM ctx_facts f JOIN ctx_fact_entities fe ON fe.fact_id = f.id"
            f" WHERE fe.entity_id = ? AND {clause} LIMIT 1",
            [eid, *params],
        ) is not None

    def _resolve_report_project(
        self, p: Principal, *, project: str = "", entity_id: int | None = None,
    ) -> tuple[int | None, str]:
        vis = self.visibility(p)
        can_read_work = has_scope(p, "work:read")
        if entity_id:
            ent = self.repo.entity(int(entity_id))
            if ent is None or ent["kind"] != "project" or ent["status"] != "active":
                return None, "unmatched"
            eid = int(ent["id"])
            return (eid, "resolved") if self._can_link_project(eid, vis, can_read_work) else (None, "unmatched")
        ref = (project or "").strip()
        if not ref:
            return None, "unmatched"
        ref_id = parse_entity_ref(ref)
        if ref_id is not None:
            return self._resolve_report_project(p, entity_id=ref_id)
        n = norm(ref)
        if not n:
            return None, "unmatched"
        repo_fp = project_repository(ref) if ("/" in ref or ":" in ref or ref.strip().endswith(".git")) else ""
        entities = self.repo.q("SELECT id, norm_name, attrs FROM ctx_entities WHERE kind = 'project' AND status = 'active'")
        by_id = {int(e["id"]): e for e in entities}
        matched: set[int] = set()
        for e in entities:
            eid = int(e["id"])
            if e["norm_name"] == n:
                matched.add(eid)
            elif repo_fp:
                attrs = json.loads(e["attrs"] or "{}")
                if project_repository(str(attrs.get("repo", ""))) == repo_fp:
                    matched.add(eid)
        for a in self.repo.q("SELECT entity_id, norm_alias FROM ctx_aliases WHERE confirmed = 1"):
            eid = int(a["entity_id"])
            if eid in by_id and a["norm_alias"] == n:
                matched.add(eid)
        visible = sorted(eid for eid in matched if self._can_link_project(eid, vis, can_read_work))
        if len(visible) == 1:
            return visible[0], "resolved"
        return None, ("ambiguous" if len(visible) > 1 else "unmatched")

    def _is_project_ref(self, ref: dict[str, Any]) -> bool:
        if ref.get("kind") == "project":
            return True
        if not ref.get("kind") and ref.get("id"):
            ent = self.repo.entity(int(ref["id"]))
            return ent is not None and ent["kind"] == "project"
        return False

    def _items_project_attribution(self, p: Principal, items: list[dict[str, Any]]) -> tuple[int | None, bool]:
        refs = [ref for it in items for ref in it["entities"] if self._is_project_ref(ref)]
        if not refs:
            return None, False
        pids: set[int] = set()
        for ref in refs:
            if ref.get("id"):
                pid, status = self._resolve_report_project(p, entity_id=int(ref["id"]))
                if status != "resolved" or pid is None:
                    return None, True
                for clue in (ref.get("name"), ref.get("repository")):
                    if clue:
                        other, state = self._resolve_report_project(p, project=clue)
                        if state == "resolved" and other != pid:
                            return None, True
                pids.add(pid)
                continue
            name = str(ref.get("name") or "").strip()
            repo = str(ref.get("repository") or "").strip()
            if not name and not repo:
                return None, True
            resolved_one: int | None = None
            if name:
                npid, nst = self._resolve_report_project(p, project=name)
                if nst == "ambiguous":
                    return None, True
                if nst == "resolved":
                    resolved_one = npid
            if repo:
                rpid, rst = self._resolve_report_project(p, project=repo)
                if rst == "ambiguous":
                    return None, True
                if rst == "resolved":
                    if resolved_one is not None and resolved_one != rpid:
                        return None, True
                    resolved_one = rpid
                elif resolved_one is not None:
                    # A same-name project in another repository cannot authorize a shortcut.
                    existing = self.repo.entity(resolved_one)
                    if existing and project_repository(json.loads(existing["attrs"] or "{}").get("repo")) not in ("", repo):
                        return None, True
            if resolved_one is None:
                return None, True
            pids.add(resolved_one)
        if len(pids) == 1:
            return next(iter(pids)), False
        return None, True

    def _item_project_from_raw(self, raw_items_json: str) -> tuple[int | None, bool]:
        try:
            items = json.loads(raw_items_json or "[]")
        except (TypeError, ValueError):
            return None, False
        if not isinstance(items, list) or not items:
            return None, False
        refs = [
            ref for it in items if isinstance(it, dict)
            for ref in (it.get("entities") or []) if isinstance(ref, dict) and self._is_project_ref(ref)
        ]
        if not refs:
            return None, False
        pids: set[int] = set()
        for ref in refs:
            if ref.get("id"):
                ent = self.repo.entity(int(ref["id"]))
                if ent is None or ent["kind"] != "project" or ent["status"] != "active":
                    return None, True
                pids.add(int(ent["id"]))
                continue
            name = str(ref.get("name") or "").strip()
            repo = str(ref.get("repository") or "").strip()
            n = norm(name) if name else ""
            repo_fp = project_repository(repo) if repo else ""
            if not n and not repo_fp:
                return None, True
            matched: set[int] = set()
            entities = self.repo.q("SELECT id, norm_name, attrs FROM ctx_entities WHERE kind='project' AND status='active'")
            by_id = {int(e["id"]): e for e in entities}
            for e in entities:
                eid = int(e["id"])
                if n and e["norm_name"] == n:
                    matched.add(eid)
                if repo_fp:
                    attrs = json.loads(e["attrs"] or "{}")
                    if project_repository(str(attrs.get("repo", ""))) == repo_fp:
                        matched.add(eid)
            if n:
                for a in self.repo.q("SELECT entity_id, norm_alias FROM ctx_aliases WHERE confirmed=1"):
                    eid = int(a["entity_id"])
                    if eid in by_id and a["norm_alias"] == n:
                        matched.add(eid)
            if len(matched) != 1:
                return None, True
            pids.add(next(iter(matched)))
        if len(pids) == 1:
            return next(iter(pids)), False
        return None, True

    def sync_user_inputs(self, batch_size: int = 500) -> int:
        """Backfill ctx_user_inputs (and deterministic item project links) in bounded batches."""
        row = self.repo.one("SELECT value FROM ctx_state WHERE key = 'user_inputs_backfilled_id'")
        watermark = int(row[0]) if row and str(row[0]).isdigit() else 0
        added = 0
        while True:
            rows = self.repo.q(
                "SELECT m.id, m.source_type, m.occurred_at, m.received_at, m.body, m.reported_items, s.session_id"
                " FROM ctx_materials m LEFT JOIN ctx_agent_report_summaries s ON s.material_id = m.id"
                " WHERE m.id > ? ORDER BY m.id ASC LIMIT ?",
                (watermark, batch_size),
            )
            if not rows:
                break
            last_id = int(rows[-1]["id"])
            with self.store._tx() as c:
                for r in rows:
                    mid = int(r["id"])
                    if r["source_type"] != "agent":
                        continue
                    parsed = _parse_turn_from_body(r["body"])
                    if parsed is None:
                        continue
                    tb_row = c.execute(
                        "SELECT time_basis FROM ctx_time_basis WHERE kind='material' AND ref_id=?", (mid,)
                    ).fetchone()
                    tb = tb_row[0] if tb_row else ("explicit" if r["occurred_at"] != r["received_at"] else "received_fallback")
                    cur = c.execute(
                        "INSERT OR IGNORE INTO ctx_user_inputs("
                        "material_id, input_source, text, reply, session_id, turn_id, trigger, occurred_at, time_basis)"
                        " VALUES (?,?,?,?,?,?,?,?,?)",
                        (mid, parsed["input_source"], parsed["text"], parsed["reply"],
                         r["session_id"] or "", "", parsed["trigger"], r["occurred_at"], tb),
                    )
                    inserted = int(cur.rowcount or 0)
                    added += inserted
                    if not tb_row:
                        c.execute(
                            "INSERT OR IGNORE INTO ctx_time_basis(kind, ref_id, time_basis) VALUES ('material', ?, ?)",
                            (mid, tb),
                        )
                    if inserted and not c.execute("SELECT 1 FROM ctx_material_projects WHERE material_id = ?", (mid,)).fetchone():
                        pid, conflict = self._item_project_from_raw(r["reported_items"])
                        if conflict:
                            c.execute(
                                "INSERT OR IGNORE INTO ctx_material_projects(material_id, project_id, source)"
                                " VALUES (?, NULL, 'conflict')",
                                (mid,),
                            )
                        elif pid is not None:
                            c.execute(
                                "INSERT OR IGNORE INTO ctx_material_projects(material_id, project_id, source)"
                                " VALUES (?, ?, 'items')",
                                (mid, pid),
                            )
                c.execute(
                    "INSERT OR REPLACE INTO ctx_state(key, value) VALUES ('user_inputs_backfilled_id', ?)",
                    (str(last_id),),
                )
            watermark = last_id
            if len(rows) < batch_size:
                break
        if added and self.embedder is not None:
            self._index_pending(limit=max(64, batch_size))
        return added

    def _workspace_project(self, p: Principal, key: str) -> int | None:
        rows = self.repo.q(
            "SELECT DISTINCT mp.project_id FROM ctx_material_workspaces w"
            " JOIN ctx_material_projects mp ON mp.material_id=w.material_id"
            " JOIN ctx_materials m ON m.id=w.material_id"
            " JOIN ctx_entities e ON e.id=mp.project_id AND e.status='active'"
            " WHERE w.workspace_key=? AND (m.token_name=? OR ?) LIMIT 2",
            (key, p.name, has_scope(p, "work:read")))
        if len(rows) == 1:
            return self._resolve_report_project(p, entity_id=rows[0][0])[0]
        return None

    def report(
        self,
        p: Principal,
        *,
        items: list[dict[str, Any]] | None = None,
        text: str = "",
        occurred_at: str | None = None,
        sensitivity: str = "normal",
        client: str = "",
        source_type: str = "agent",
        session_id: str = "",
        session_title: str = "",
        report_kind: str = "general",
        turn: dict[str, Any] | None = None,
        project: str = "",
        entity_id: int | None = None,
        workspace_path: str = "",
        device_id: str = "",
    ) -> dict[str, Any]:
        """项目归属明确的结构化工作条目可直接写为提议，对话与其他材料后台整理。

        上报时记录该令牌此刻的 effective scopes 快照(granted_scopes),作为整理阶段的写上限。
        """
        project = (project or "").strip()
        if project and entity_id:
            raise InvalidInput("project 和 entity_id 只选一项")
        if project or entity_id:
            if p.projects is not None:
                raise PermissionDenied("项目受限接入请用结构化 items 上报，并提供授权项目 ID")
            if turn is None:
                raise InvalidInput("仅逐轮对话上报支持顶层 project/entity_id，结构化条目请在 items[].entities 中指定项目")
        workspace = ""
        if (workspace_path and device_id.strip() and source_type == "agent" and p.projects is None
                and (has_scope(p, "work:write") or has_scope(p, "work:read"))):
            # Keep raw paths out of prompts, receipts and storage.
            paths = ntpath if ntpath.splitdrive(workspace_path)[0] else posixpath
            path = paths.normcase(paths.normpath(workspace_path))
            if paths.isabs(path) and paths.basename(path):
                workspace = hashlib.sha256(json.dumps([device_id.strip(), path]).encode()).hexdigest()
        turn_id = ""
        parsed_turn = None
        turn_warnings: list[dict[str, str]] = []
        if turn is not None:
            if p.projects is not None or not has_scope(p, "memory:write"):
                raise PermissionDenied("逐轮上报需要不限项目的 memory:write 权限")
            if text.strip() or source_type != "agent" or report_kind != "conversation":
                raise InvalidInput("turn 仅用于 conversation，不能同时传 text")
            text, turn_id, turn_warnings = _turn_body(turn)
            parsed_turn = _parse_turn_from_body(text)
        items = items or []
        if not items and not text.strip():
            raise InvalidInput("items 和 text 至少提供一个")
        if len(items) > MAX_ITEMS:
            raise InvalidInput(f"一次最多上报 {MAX_ITEMS} 条")
        if sensitivity not in SENSITIVITIES:
            raise InvalidInput(f"sensitivity 只能是 {list(SENSITIVITIES)}")
        if report_kind not in ("general", "conversation"):
            raise InvalidInput("report_kind 只能是 general 或 conversation")
        session_id = session_id.strip()
        session_title = sanitize_text(" ".join(session_title.split()))[0].strip()
        is_conversation = report_kind == "conversation" or bool(session_id or session_title)
        feedback: dict[str, Any] = {}
        if turn_warnings:
            feedback["warnings"] = list(turn_warnings)
        if is_conversation:
            if source_type != "agent":
                raise InvalidInput("会话信息仅用于 Agent 上报")
            if not session_title:
                feedback.setdefault("warnings", []).append({
                    "code": "missing_session_title",
                    "field": "session_title",
                    "message": "提交不规范：缺少会话标题。本次可照常入库；后续请沿用同一会话标题。 "
                               "Submission format warning: session_title is missing. Reuse the same title on future reports.",
                })
            if len(session_id) > 200:
                raise InvalidInput("session_id 最多 200 个字符")
            if not session_id and session_title:
                title_key = unicodedata.normalize("NFKC", session_title).casefold()
                session_id = "title:" + hashlib.sha256(title_key.encode()).hexdigest()
            session_title = session_title[:120]
        now = self._now()
        explicit_occurred = self._time(occurred_at, "occurred_at")
        occurred = explicit_occurred or now
        if occurred > now + FUTURE_SLACK:
            raise InvalidInput("occurred_at 不能晚于当前时间")

        # 关卡①:按上报令牌自身权限先筛,越权直接整批拒绝(不静默丢弃、不降级)
        parsed: list[dict[str, Any]] = []
        from ..context_rules import current_mcp_rules
        aliases = current_mcp_rules(self.store)[0]["topic_aliases"] if items and source_type == "agent" else {}
        for i, raw in enumerate(items):
            item = self._parse_item(p, raw, i, now, sensitivity)
            prefix, _, suffix = item["topic_key"].partition(":")
            canonical = aliases.get(prefix)
            if canonical and suffix and item["type"] == ("decision" if canonical == "requirement" else "progress"):
                item["topic_key"] = f"{canonical}:{suffix}"[:80]
            parsed.append(item)
        if text.strip():
            if not has_scope(p, "memory:write"):
                raise PermissionDenied(f"令牌 {p.name} 没有 memory:write 权限,不能上报自由文本")
            if sensitivity == "sensitive" and not has_scope(p, "sensitive:write"):
                raise PermissionDenied(f"令牌 {p.name} 没有 sensitive:write 权限", "sensitive_not_allowed")
        if any(it["sensitivity"] == "sensitive" for it in parsed) and not has_scope(p, "sensitive:write"):
            raise PermissionDenied(
                f"令牌 {p.name} 没有 sensitive:write 权限,不能上报敏感内容", "sensitive_not_allowed"
            )

        if p.projects is not None:
            if text.strip() or is_conversation:
                raise PermissionDenied("项目受限接入请用结构化 items 上报，并提供授权项目 ID")
            for it in parsed:
                refs = it["entities"]
                if not refs and FACT_TYPE_CATEGORY[it["type"]] == "profile":
                    continue
                if len(refs) != 1 or refs[0]["kind"] != "project" or not refs[0]["id"]:
                    raise PermissionDenied("每项需要一个明确的项目实体 ID")
                ref = refs[0]
                bound_project = self.repo.entity(ref["id"])
                if (not bound_project or bound_project["kind"] != "project" or bound_project["status"] != "active"
                        or p.projects.get(str(ref["id"])) != "write"):
                    raise PermissionDenied("项目未授予写入权限")
                ref["name"] = bound_project["canonical_name"]
                ref["repository"] = ""
                ref["attrs"] = {}
        if p.bounded and any(it["supersedes"] for it in parsed):
            raise PermissionDenied("受限接入不能跨记录替代，使用 update_fact")
        # 关卡①(续):显式实体 id / 名称歧义 / supersedes 仍按上报令牌自身可见范围校验。
        # 越权或歧义作为该条错误返回，不静默绑定。
        vis = self.visibility(p)
        for it in parsed:
            if it["supersedes"]:
                r = self.repo.fact(int(it["supersedes"]))
                if r is None or r["category"] not in vis.categories or (
                        r["sensitivity"] == "sensitive" and not vis.sensitive):
                    raise NotFound(f"supersedes 指向的事实 #{it['supersedes']} 不存在")
        accepted: list[dict[str, Any]] = []
        items_out: list[dict[str, Any]] = []
        for it in parsed:
            err = self._ref_error(it, vis, principal=p)
            if err is not None:
                items_out.append({"index": it["idx"], "stored": False, "organize": "rejected", **err})
                continue
            accepted.append(it)
            items_out.append(
                {"index": it["idx"], "type": it["type"], "statement": it["statement"], "organize": "pending"})
        if not accepted and not text.strip():
            return {
                "material_id": None, "duplicate": False, "received_at": self._ts(to_iso(now)),
                "organize": "none", "items": items_out, **feedback,
            }

        if source_type == "agent":
            feedback["organizer_model"] = self._organizer_model()
            if p.projects is None and feedback["organizer_model"]["status"] == "not_configured":
                feedback["waiting_for"] = "organizer_model"
            elif p.projects is None and feedback["organizer_model"]["status"] == "heartbeat_missing":
                feedback["waiting_for"] = "serve"

        items_pid, items_conflict = self._items_project_attribution(p, accepted)
        mat_project: tuple[int | None, str] | None = None
        if project or entity_id:
            exp_pid, exp_status = self._resolve_report_project(p, project=project, entity_id=entity_id or None)
            field = "project" if project else "entity_id"
            if exp_status != "resolved" or exp_pid is None:
                feedback.setdefault("warnings", []).append({
                    "code": "project_unresolved",
                    "field": field,
                    "message": "未匹配到唯一可见项目，本次对话未归入项目回顾。",
                })
                mat_project = (None, "unresolved")
            elif items_conflict or (items_pid is not None and items_pid != exp_pid):
                feedback.setdefault("warnings", []).append({
                    "code": "project_attribution_conflict",
                    "field": field,
                    "message": "显式项目与同轮条目项目不一致，本次对话未归入项目回顾。",
                })
                mat_project = (None, "conflict")
            else:
                mat_project = (exp_pid, "explicit")
        elif items_conflict:
            refs = [ref for it in accepted for ref in it["entities"] if self._is_project_ref(ref)]
            one_name = len({(r["name"], r.get("repository")) for r in refs}) == 1
            mat_project = (None, "unresolved" if one_name and not any(r["id"] for r in refs) else "conflict")
        elif items_pid is not None:
            mat_project = (items_pid, "items")

        supplied = {ref["id"] for it in accepted for ref in it["entities"]
                    if ref.get("id") and ref["kind"] == "project"}
        if entity_id:
            supplied.add(entity_id)
        known_pid = self._workspace_project(p, workspace) if workspace else None
        if not known_pid and p.projects is None and mat_project and mat_project[0] and self.repo.one(
            "SELECT 1 FROM ctx_project_splits WHERE parent=?", (mat_project[0],)
        ):
            # A shared workspace may contain multiple independent projects. A mixed session is not a match.
            topics = {it["topic_key"] for it in accepted}
            topic = next(iter(topics)) if len(topics) == 1 else ""
            session = session_id if session_id and not session_id.startswith("title:") else ""
            if session or (workspace and topic):
                rows = self.repo.q(
                    "SELECT DISTINCT mp.project_id FROM ctx_material_projects mp"
                    " JOIN ctx_materials m ON m.id=mp.material_id"
                    " LEFT JOIN ctx_agent_report_summaries a ON a.material_id=m.id"
                    " LEFT JOIN ctx_material_workspaces w ON w.material_id=m.id"
                    " WHERE m.token_name=? AND mp.project_id IS NOT NULL AND ("
                    " (?<>'' AND a.session_id=?) OR (?<>'' AND w.workspace_key=? AND EXISTS ("
                    " SELECT 1 FROM ctx_evidence ev JOIN ctx_facts f ON f.id=ev.fact_id"
                    " WHERE ev.material_id=m.id AND f.topic_key=? AND f.state!='retracted'))) LIMIT 2",
                    (p.name, session, session, topic, workspace, topic))
                if len(rows) == 1:
                    known_pid = self._resolve_report_project(p, entity_id=rows[0][0])[0]
        if known_pid:
            if mat_project is None:
                mat_project = (known_pid, "explicit")
            elif mat_project[0] != known_pid and self.repo.one(
                "SELECT 1 FROM ctx_project_splits WHERE parent=? AND child=?", (mat_project[0], known_pid)
            ):
                mat_project = (known_pid, "explicit")
            elif mat_project[0] != known_pid:
                mat_project = (None, "conflict")
                feedback.setdefault("warnings", []).append({
                    "code": "workspace_conflict", "message": "工作区与项目线索冲突，未自动关联。"})
        pid = mat_project[0] if mat_project else None
        # Only complete, single-project reports can bypass extraction. Keep free text for the model.
        direct = bool(source_type == "agent" and p.projects is None and pid and accepted
                      and (not text.strip() or (parsed_turn and not parsed_turn["trigger"]))
                      and all(
                          (workspace or entity_id or it["topic_key"] or any(e["id"] for e in it["entities"]))
                          and FACT_TYPE_CATEGORY[it["type"]] == "work" and not it["supersedes"]
                          and len(it["entities"]) <= 1 and all(self._is_project_ref(e) for e in it["entities"])
                          for it in accepted))
        probe_reply = (parsed_turn["reply"] or "").strip() if parsed_turn else ""
        probe_text = (parsed_turn["text"] or "").strip() if parsed_turn else ""
        probe_combined = f"{probe_text} {probe_reply}"
        probe_has_error = bool(re.search(
            r"报错|失败|异常|超时|未知|没有收到|还有|进展|error|fail|\b(?:429|500|502|503|504)\b",
            probe_combined, re.I,
        ))
        probe_ok = bool(
            re.fullmatch(r"PING-OK status_code_expected_200; prompt_tokens=\d+", probe_reply)
            or (
                not probe_has_error
                and len(probe_reply) <= 200
                and "保活" in probe_combined
                and re.search(r"PING-OK|状态码\s*200|保活通过|保活正常", probe_reply, re.I)
            )
        )
        probe = bool(
            parsed_turn and not items
            and parsed_turn["input_source"] == "structured"
            and parsed_turn["trigger"] == "scheduled"
            and probe_ok
        )
        immediate = p.projects is not None or (direct and not text.strip()) or probe
        if immediate:
            feedback.pop("waiting_for", None)

        # items 以 "[type] statement"(附实体线索)形式拼入材料正文,作为整理模型的强提示。
        body_parts = [self._item_hint(it) for it in accepted]
        if text.strip():
            clean_text = text if turn is not None else sanitize_text(text.strip())[0]
            body_parts.append(clean_text)
        body = "\n".join(body_parts)
        mat_sens = "sensitive" if sensitivity == "sensitive" or any(
            it["sensitivity"] == "sensitive" for it in accepted) else "normal"
        # 上报时令牌 effective scopes 快照:整理器据此做写上限,消除权限洗白。
        granted_scopes = json.dumps(sorted(expand_scopes(p.scopes)), ensure_ascii=False)
        reported_items = json.dumps([
            {"type": it["type"], "statement": it["statement"], "hint": hint,
             "event_at": to_iso(it["event_at"]) if it["event_at"] else None,
             "due_at": to_iso(it["due_at"]) if it["due_at"] else None, "topic_key": it["topic_key"],
             "entities": [{**{k: e[k] for k in ("id", "name", "kind")},
                           **({"repository": e["repository"]} if e["repository"] else {})} for e in it["entities"]]}
            for it, hint in zip(accepted, body_parts)
        ], ensure_ascii=False, sort_keys=True)
        dedup_extra = reported_items if accepted else ""
        mat_time_basis = "explicit" if explicit_occurred is not None else "received_fallback"
        if source_type == "agent" and occurred_at is None and not text.strip() and all(it["event_at"] for it in accepted):
            occurred = max(it["event_at"] for it in accepted)
            dedup_extra = historical_report_signature(mat_sens, granted_scopes, reported_items)
            mat_time_basis = "explicit"
        if p.projects is not None:
            dedup_extra = "project-bound:" + dedup_extra
        proj_dedup = ""
        if project or entity_id:
            if mat_project is not None and mat_project[0] is not None:
                proj_dedup = f"project:{mat_project[0]}"
            else:
                proj_dedup = f"project_raw:{norm(project) if project else int(entity_id or 0)}"
        if is_conversation:
            if proj_dedup:
                dedup_extra = json.dumps([session_id, dedup_extra, proj_dedup], ensure_ascii=False)
            else:
                dedup_extra = json.dumps([session_id, dedup_extra], ensure_ascii=False)
        elif proj_dedup:
            dedup_extra = json.dumps([dedup_extra, proj_dedup], ensure_ascii=False)
        if workspace:
            dedup_extra = json.dumps([workspace, dedup_extra], ensure_ascii=False)
        # Stable client message IDs survive retries even when the original timestamp is unavailable.
        turn_key = ""
        if turn_id and session_id:
            turn_key = json.dumps([session_id, turn_id], ensure_ascii=False)
        with self.store._tx() as c:
            mid, created = self.repo.insert_material(
                c, source_type=source_type, source_client=client, token_name=p.name, occurred_at=occurred,
                received_at=now, sensitivity=mat_sens, body=body, organize_pending=not immediate,
                dedup_extra=dedup_extra, granted_scopes=granted_scopes,
                reported_items=reported_items, turn_key=turn_key,
            )
            if created:
                if workspace:
                    c.execute("INSERT INTO ctx_material_workspaces VALUES (?, ?)", (mid, workspace))
                receipt_pid = pid
            else:
                linked = c.execute("SELECT project_id FROM ctx_material_projects WHERE material_id=?", (mid,)).fetchone()
                receipt_pid = linked[0] if linked else None
            if receipt_pid and (has_scope(p, "work:read") or has_scope(p, "work:write")) and (
                self._resolve_report_project(p, entity_id=receipt_pid)[0] == receipt_pid
            ):
                feedback["project_id"] = receipt_pid
                if len(supplied) == 1 and receipt_pid not in supplied:
                    feedback["previous_project_id"] = next(iter(supplied))
                if has_scope(p, "work:read"):
                    feedback["project_name"] = self.repo.entity(receipt_pid)["canonical_name"]
            if not created:
                saved = c.execute(
                    "SELECT received_at, organize_state, body, reported_items, sensitivity FROM ctx_materials WHERE id=?", (mid,)
                ).fetchone()
                if turn_key and (saved["body"], saved["reported_items"], saved["sensitivity"]) != (
                    body, reported_items, mat_sens,
                ):
                    raise InvalidInput("该会话的 turn.id 已用于不同内容，请核对上报记录，勿覆盖历史")
                if turn_key and workspace:
                    original = c.execute("SELECT workspace_key FROM ctx_material_workspaces WHERE material_id=?",
                                         (mid,)).fetchone()
                    if original and original[0] != workspace:
                        raise InvalidInput("该会话的 turn.id 已用于其他工作区")
                if turn_key and (project or entity_id):
                    existing_mp = c.execute(
                        "SELECT project_id, source FROM ctx_material_projects WHERE material_id=?", (mid,)
                    ).fetchone()
                    cur_mp = (existing_mp["project_id"], existing_mp["source"]) if existing_mp else None
                    if cur_mp != mat_project and not (pid and cur_mp and cur_mp[0] == pid):
                        raise InvalidInput("该会话的 turn.id 已用于不同内容，请核对上报记录，勿覆盖历史")
                if saved["organize_state"] != "pending":
                    feedback.pop("waiting_for", None)
                for result in items_out:
                    if result["organize"] == "pending":
                        result["organize"] = saved["organize_state"]
                return {
                    "material_id": mid,
                    "duplicate": True,
                    "received_at": self._ts(saved["received_at"]),
                    "organize": saved["organize_state"],
                    "items": items_out,
                    **feedback,
                }
            if p.projects is not None or direct:
                # Anchor each proposal directly. Model inference cannot attach it to an unauthorized project.
                for it, result in zip(accepted, (v for v in items_out if "error" not in v), strict=True):
                    ids = [pid] if direct else [ref["id"] for ref in it["entities"]]
                    if ids and not c.execute("SELECT 1 FROM ctx_entities WHERE id=? AND kind='project' AND status='active'",
                                             (ids[0],)).fetchone():
                        raise PermissionDenied("项目已变化，请刷新授权")
                    if direct and has_scope(p, "work:read") and not p.bounded:
                        # Reuse ordinary conflict, correction and dedup rules, never trust a client confirmation.
                        entry = {**it, "confirmed": False, "event_at": it["event_at"] or occurred,
                                 "reported_topic": bool(it["topic_key"]),
                                 "entities": [{"kind": "project", "id": pid}]}
                        saved_item = self._store_item(
                            c, p, entry, mid, now, client, vis, snippet=it["statement"],
                            time_basis="explicit" if it["event_at"] or explicit_occurred else "received_fallback")
                        if not saved_item.get("stored"):
                            raise PermissionDenied("项目已变化，请刷新授权")
                        result.update(fact_id=saved_item["fact_id"], organize="done", state=saved_item["state"])
                        continue
                    fid = self.repo.insert_fact(
                        c, type=it["type"], statement=it["statement"], topic_key=it["topic_key"],
                        event_at=it["event_at"] or occurred, due_at=it["due_at"], received_at=now, state="proposed",
                        origin="agent_reported", sensitivity=it["sensitivity"], supersedes=None, conflict_of=None,
                        owner_token=p.name, source_client=client, entity_ids=ids, material_id=mid, organized=True,
                        now=now, actor=p.name, snippet=it["statement"])
                    fact_tb = "explicit" if (it["event_at"] is not None or explicit_occurred is not None) else "received_fallback"
                    c.execute(
                        "INSERT OR REPLACE INTO ctx_time_basis(kind, ref_id, time_basis) VALUES ('fact', ?, ?)",
                        (fid, fact_tb),
                    )
                    if is_requirement(it) and ids:
                        self._resolve_requirement_order(
                            c, fid, {**it, "event_at": it["event_at"] or occurred}, ids, fact_tb, now, p,
                        )
                    cur_fact = c.execute("SELECT state FROM ctx_facts WHERE id = ?", (fid,)).fetchone()
                    result.update(fact_id=fid, organize="done", state=cur_fact["state"] if cur_fact else "proposed")
            c.execute(
                "INSERT OR REPLACE INTO ctx_time_basis(kind, ref_id, time_basis) VALUES ('material', ?, ?)",
                (mid, mat_time_basis),
            )
            if source_type == "agent":
                self.store._touch_sync_report_tx(c, p.name, to_iso(now))
                c.execute(
                    "INSERT INTO ctx_agent_report_summaries(material_id, session_id, title_hint, is_conversation)"
                    " VALUES (?, ?, ?, ?)",
                    (mid, session_id, session_title, is_conversation),
                )
            if parsed_turn is not None:
                c.execute(
                    "INSERT OR IGNORE INTO ctx_user_inputs("
                    "material_id, input_source, text, reply, session_id, turn_id, trigger, occurred_at, time_basis)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (mid, parsed_turn["input_source"], parsed_turn["text"], parsed_turn["reply"],
                     session_id, turn_id, parsed_turn["trigger"], to_iso(occurred),
                     "explicit" if explicit_occurred is not None else "received_fallback"),
                )
            if direct or probe:
                from .session_summaries import STRUCTURED_LABEL, summary_text
                # The agent already supplied short display text. Never copy a mixed turn into a fact.
                summaries = []
                for result in items_out:
                    if "fact_id" not in result:
                        continue
                    summary = summary_text(STRUCTURED_LABEL.sub("", result["statement"]).strip())
                    summaries.append(summary)
                    c.execute("INSERT OR IGNORE INTO ctx_agent_fact_summaries(fact_id,summary) VALUES (?,?)",
                              (result["fact_id"], summary))
                summary = "保活检测正常" if probe else summary_text(" ".join(summaries))
                if immediate:
                    c.execute("UPDATE ctx_agent_report_summaries SET summary=? WHERE material_id=?", (summary, mid))
                if direct:
                    for it in accepted:
                        for ref in it["entities"]:
                            if ref["name"]:
                                c.execute("INSERT OR IGNORE INTO ctx_agent_project_summaries"
                                          "(material_id,project_key,summary) VALUES (?,lower(trim(?)),?)",
                                          (mid, ref["name"], summary))
            if mat_project is not None:
                c.execute(
                    "INSERT OR IGNORE INTO ctx_material_projects(material_id, project_id, source) VALUES (?, ?, ?)",
                    (mid, mat_project[0], mat_project[1]),
                )
        if not immediate and self.wake_organizer is not None and self.organizer_ready:
            self.wake_organizer()
        self._index_pending()
        return {
            "material_id": mid,
            "duplicate": False,
            "received_at": self._ts(to_iso(now)),
            "organize": "done" if immediate else "pending",
            "items": items_out,
            **feedback,
        }

    def create_manual_fact(self, p: Principal, item: dict[str, Any]) -> dict[str, Any]:
        if not self.can_confirm(p):
            raise PermissionDenied("直接记录事实需要 admin 权限(或用户本人)")
        now = self._now()
        fields = ("type", "statement", "entities", "due_at", "sensitivity")
        draft = {key: item[key] for key in fields if key in item}
        it = self._parse_item(p, {**draft, "confirmed": True}, 0, now, "normal")
        it["event_at"] = now
        if it["sensitivity"] == "sensitive" and not has_scope(p, "sensitive:write"):
            raise PermissionDenied("没有权限记录敏感事实", "sensitive_not_allowed")
        vis = self.visibility(p)
        body = self._item_hint(it)
        with self.store._tx() as c:
            mid, created = self.repo.insert_material(
                c, source_type="web", source_client="web", token_name=p.name, occurred_at=it["event_at"],
                received_at=now, sensitivity=it["sensitivity"], body=body, organize_pending=False,
                dedup_extra=f'manual:{it["sensitivity"]}',
            )
            if created:
                result = self._store_item(c, p, it, mid, now, "web", vis, origin="user_stated", snippet=body,
                                          time_basis="explicit")
                if not result["stored"]:
                    raise InvalidInput(f'无法关联对象 {result.get("entity", "")}，请使用无歧义的对象名。',
                                       str(result.get("error") or "invalid_entity"))
                fact_id = result["fact_id"]
            else:
                existing = c.execute(
                    "SELECT fact_id FROM ctx_evidence WHERE material_id = ? ORDER BY fact_id LIMIT 1", (mid,),
                ).fetchone()
                if existing is None:
                    raise NotFound()
                fact_id = existing["fact_id"]
        self._index_pending()
        return {"fact_id": int(fact_id)}

    def get_fact(self, p: Principal, fact_id: int) -> dict[str, Any]:
        if not 0 < fact_id < 2**63:
            raise NotFound()
        row = self.repo.fact(fact_id)
        if row is None:
            raise NotFound()
        self._authorize_fact(p, row, "read")
        return {"fact": self._hit(row, self.visibility(p))}

    def _ref_error(self, it: dict[str, Any], vis: Visibility, *, principal: Principal | None = None) -> dict[str, Any] | None:
        """上报关卡①的实体线索校验:显式 id 必须可见;名称歧义要求调用方先消歧。"""
        for ref in it["entities"]:
            if ref["id"]:
                ent = self.repo.entity(int(ref["id"]))
                if principal and ref["kind"] == "project" and has_scope(principal, "work:write"):
                    if self._resolve_report_project(principal, entity_id=ref["id"])[0]:
                        continue
                    return {"error": "entity_not_found", "entity": ref["id"]}
                if (ent is None or (ref["kind"] == "project" and ent["kind"] != "project")
                        or not self.resolver._has_visible_or_no_facts(int(ent["id"]), vis)):
                    return {"error": "entity_not_found", "entity": ref["id"]}
            elif not ref.get("repository"):
                res = self.resolver.resolve(ref["name"], vis, kind=ref["kind"])
                if res.status == "ambiguous":
                    return {"error": "ambiguous_entity", "entity": ref["name"], "candidates": res.candidates}
        return None

    @staticmethod
    def _item_hint(it: dict[str, Any]) -> str:
        """把一条结构化 item 拼成材料正文里的强提示行。"""
        line = f"[{it['type']}] {it['statement']}"
        names = [str(e.get("name")) for e in it["entities"] if e.get("name")]
        if names:
            line += f"（涉及:{'、'.join(names)}）"
        if it.get("due_at") is not None:
            line += f"（截止:{to_iso(it['due_at'])}）"
        return line

    def _parse_item(
        self, p: Principal, raw: dict[str, Any], idx: int, now: datetime, default_sens: str,
    ) -> dict[str, Any]:
        ftype = str(raw.get("type", "")).strip()
        if ftype not in FACT_TYPE_CATEGORY:
            raise InvalidInput(f"items[{idx}].type 只能是 {list(FACT_TYPES)}")
        cat = FACT_TYPE_CATEGORY[ftype]
        if not has_scope(p, f"{cat}:write"):
            raise PermissionDenied(f"令牌 {p.name} 没有 {cat}:write 权限,不能上报 {ftype}")
        sens = str(raw.get("sensitivity") or default_sens)
        if sens not in SENSITIVITIES:
            raise InvalidInput(f"items[{idx}].sensitivity 只能是 {list(SENSITIVITIES)}")
        event_at = self._time(raw.get("event_at"), f"items[{idx}].event_at")
        if event_at is not None and event_at > now + FUTURE_SLACK:
            raise InvalidInput(f"items[{idx}].event_at 不能晚于当前时间;未来的约定请用 due_at")
        due_at = self._time(raw.get("due_at"), f"items[{idx}].due_at")
        ents: list[dict[str, Any]] = []
        for e in raw.get("entities") or []:
            if isinstance(e, str):
                e = {"name": e}
            if not isinstance(e, dict) or not (e.get("name") or e.get("id")):
                raise InvalidInput(f"items[{idx}].entities 每项需要 name 或 id")
            kind = str(e.get("kind") or "")
            if kind and kind not in ENTITY_KINDS:
                raise InvalidInput(f"items[{idx}].entities.kind 只能是 {list(ENTITY_KINDS)}")
            attrs = e.get("attrs") if isinstance(e.get("attrs"), dict) else {}
            ents.append({
                "name": self._clean(str(e["name"]), MAX_NAME, "entities.name") if e.get("name") else "",
                "id": int(e["id"]) if e.get("id") else None, "kind": kind,
                "attrs": attrs,
                "repository": project_repository(attrs.get("repo")) if kind == "project" else "",
            })
        return {
            "idx": idx, "type": ftype,
            "statement": self._clean(str(raw.get("statement", "")), MAX_STATEMENT, f"items[{idx}].statement"),
            "topic_key": norm(str(raw.get("topic_key") or ""))[:80],
            "event_at": event_at, "due_at": due_at, "sensitivity": sens, "entities": ents,
            "supersedes": int(raw["supersedes"]) if raw.get("supersedes") else None,
            "confirmed": bool(raw.get("confirmed")),
        }

    def _bind_entity(
        self, c: sqlite3.Connection, ref: dict[str, Any], vis: Visibility, now: datetime, *, source_client: str,
        others: list[int],
    ) -> tuple[int | None, dict[str, Any]]:
        """把上报里的对象线索绑定到实体。返回 (实体 id 或 None, 说明)。"""
        if ref["id"]:
            ent = self.repo.entity(ref["id"])
            if (ent is None or (ref["kind"] == "project" and ent["kind"] != "project")
                    or not self.resolver._has_visible_or_no_facts(int(ent["id"]), vis)):
                return None, {"error": "entity_not_found", "entity": ref["id"]}
            return int(ent["id"]), {"id": int(ent["id"]), "name": ent["canonical_name"], "match": "id"}
        if ref["kind"] == "project":
            return bind_named_project(c, self, ref["name"], ref.get("repository", ""), ref["attrs"], vis, now)
        res = self.resolver.resolve(
            ref["name"], vis, kind=ref["kind"], with_entities=others, source_client=source_client,
        )
        if res.status == "resolved" and res.entity is not None:
            return int(res.entity["id"]), {"id": res.entity["id"], "name": res.entity["name"], "match": res.match}
        if res.status == "ambiguous":
            return None, {"error": "ambiguous_entity", "entity": ref["name"], "candidates": res.candidates}
        if ref["kind"] == "person":
            n = norm(ref["name"])
            not_person = c.execute(
                "SELECT id, canonical_name FROM ctx_entities"
                " WHERE status = 'active' AND kind = 'other' AND json_extract(attrs, '$.not_person') = 1"
                " AND (norm_name = ? OR EXISTS ("
                "     SELECT 1 FROM ctx_aliases a WHERE a.entity_id = ctx_entities.id"
                "       AND a.confirmed = 1 AND a.norm_alias = ?"
                " )) LIMIT 1",
                (n, n),
            ).fetchone()
            if not_person is not None:
                return int(not_person["id"]), {
                    "id": int(not_person["id"]), "name": not_person["canonical_name"], "match": "not_person",
                }
        eid = self.repo.create_entity(
            c, kind=ref["kind"] or "other", name=ref["name"], now=now, attrs=ref["attrs"], confirmed=False,
        )
        info: dict[str, Any] = {"id": eid, "name": ref["name"], "match": "new"}
        if res.candidates:
            info["near_candidates"] = res.candidates  # 提示 Agent:可能是已有对象的别名,需用户确认后再合并
        return eid, info

    def _store_item(
        self, c: sqlite3.Connection, p: Principal, it: dict[str, Any], material_id: int, now: datetime,
        client: str, vis: Visibility, *, origin: str = "agent_reported", lenient: bool = False,
        granted_scopes: frozenset[str] | None = None, snippet: str = "", owner_token: str | None = None,
        time_basis: str | None = None,
    ) -> dict[str, Any]:
        # 写上限:整理阶段以材料上报时的权限快照为准,而不是整理器自身的 owner 身份。
        if granted_scopes is not None:
            cat = FACT_TYPE_CATEGORY[it["type"]]
            if f"{cat}:write" not in granted_scopes:
                return {"index": it["idx"], "stored": False, "dropped": "category_not_allowed"}
            if it["sensitivity"] == "sensitive" and "sensitive:write" not in granted_scopes:
                return {"index": it["idx"], "stored": False, "dropped": "sensitive_not_allowed"}
        entity_ids: list[int] = []
        entity_info: list[dict[str, Any]] = []
        for ref in it["entities"]:
            eid, info = self._bind_entity(c, ref, vis, now, source_client=client, others=entity_ids)
            if eid is None:
                if lenient:  # 整理器遇到歧义对象:不绑定,事实仍保存(陈述里保留原名)
                    entity_info.append({**info, "linked": False})
                    continue
                return {"index": it["idx"], **info, "stored": False}
            entity_ids.append(eid)
            entity_info.append(info)
        can_confirm = self.can_confirm(p) and origin in ("agent_reported", "user_stated", "user_confirmed")
        state = "confirmed" if (it["confirmed"] and can_confirm) else "proposed"
        TIMELINE_TYPES = frozenset({"progress", "event", "note", "next"})
        def _is_human_touched(row: sqlite3.Row) -> bool:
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

        supersedes = it["supersedes"]
        conflict_of: int | None = None
        auto_supersede_olds: list[int] = []
        auto_supersede_new = False
        notes: list[str] = []
        if supersedes:
            target = self.repo.fact(int(supersedes))
            if is_requirement(it) or (target and is_requirement(target)):
                supersedes = None
        if origin == "organizer_inferred" and it["type"] in TIMELINE_TYPES:
            # Sequential progress/event/note entries are timeline logs, never automatic conflicts.
            explicit_conf = it.get("conflict_of")
            if type(explicit_conf) is int and explicit_conf > 0:
                conf_row = self.repo.fact(explicit_conf)
                if (conf_row is not None and conf_row["state"] in ("confirmed", "disputed")
                        and conf_row["category"] in vis.categories
                        and (conf_row["sensitivity"] != "sensitive" or vis.sensitive)):
                    conflict_of = explicit_conf
            targets = []
        else:
            targets = [] if is_requirement(it) else [
                target for target in self._conflict_targets(vis, it, entity_ids, supersedes) if not is_requirement(target)
            ]
        for old in targets:
            if old["state"] not in OPEN_STATES:
                continue
            if supersedes and int(old["id"]) == int(supersedes):
                continue
            if old["state"] in ("confirmed", "disputed") and not (state == "confirmed" and can_confirm):
                if (origin == "organizer_inferred" and it.get("auto_publish")
                        and not _is_human_touched(old)):
                    old_ts = from_iso(old["event_at"])
                    if it["event_at"] > old_ts:
                        auto_supersede_olds.append(int(old["id"]))
                        continue
                    if old_ts > it["event_at"]:
                        auto_supersede_new = True
                        continue
                conflict_of = int(old["id"])
        fid = self.repo.insert_fact(
            c, type=it["type"], statement=it["statement"], topic_key=it["topic_key"], event_at=it["event_at"],
            due_at=it["due_at"], received_at=now, state=state, origin=origin, sensitivity=it["sensitivity"],
            supersedes=supersedes, conflict_of=conflict_of, owner_token=owner_token if owner_token is not None else p.name,
            source_client=client, entity_ids=entity_ids, material_id=material_id, organized=True, now=now,
            actor=p.name, snippet=snippet,
        )
        if time_basis in ("explicit", "received_fallback"):
            c.execute(
                "INSERT OR REPLACE INTO ctx_time_basis(kind, ref_id, time_basis) VALUES ('fact', ?, ?)",
                (fid, time_basis),
            )
        # 显式 supersedes:仅当确有替代意图时把旧条标为 superseded。
        if supersedes:
            old = self.repo.fact(int(supersedes))
            if old is not None and old["state"] in OPEN_STATES:
                self.repo.transition(c, int(supersedes), "superseded", actor=p.name, now=now, can_confirm=True,
                                     note=f"被 #{fid} 替代")
                c.execute("UPDATE ctx_facts SET conflict_of = NULL WHERE id = ? AND conflict_of = ?",
                          (fid, int(supersedes)))
                notes.append(f"已替代 #{supersedes}")
        if auto_supersede_new:
            self.repo.transition(c, fid, "superseded", actor=p.name, now=now, can_confirm=True,
                                 note="已有更晚的自动记录")
            state = "superseded"
            notes.append("已有更晚的自动记录")
        elif auto_supersede_olds:
            for old_id in auto_supersede_olds:
                old_row = self.repo.fact(old_id)
                if old_row is not None and old_row["state"] in OPEN_STATES:
                    self.repo.transition(c, old_id, "superseded", actor=p.name, now=now, can_confirm=True,
                                         note=f"被更晚的 #{fid} 自动更新")
                    notes.append(f"#{old_id} 已被更晚的 #{fid} 自动更新")
        # 语义去重/合并与收敛 supersede(同 topic_key 且新 event_at 更大才覆盖旧值)。
        # A proposed interpretation must not replace a published fact before review.
        eff_tb = time_basis if time_basis in ("explicit", "received_fallback") else (
            "explicit" if to_iso(it["event_at"]) != to_iso(now) else "received_fallback"
        )
        if not auto_supersede_new:
            if is_requirement(it):
                if not (origin == "organizer_inferred" and it.get("requires_review")):
                    notes.extend(self._resolve_requirement_order(c, fid, it, entity_ids, eff_tb, now, p))
            elif not (origin == "organizer_inferred" and (
                    it.get("requires_review") or (it.get("auto_publish") and conflict_of))):
                notes.extend(self._resolve_similar(c, fid, it, entity_ids, now, p))
        cur = c.execute("SELECT state, conflict_of FROM ctx_facts WHERE id = ?", (fid,)).fetchone()
        if cur is not None:
            state = cur["state"]
            conflict_of = cur["conflict_of"]
        if (origin == "organizer_inferred" and it.get("auto_publish") and snippet
                and state == "proposed" and not conflict_of
                and all(info.get("linked", True) for info in entity_info)):
            self.repo.transition(c, fid, "confirmed", actor=p.name, now=now, can_confirm=True,
                                 note="原文依据充分，自动整理")
            state = "confirmed"
        out: dict[str, Any] = {
            "index": it["idx"], "fact_id": fid, "state": state, "stored": True, "entities": entity_info,
        }
        if conflict_of:
            out["conflict_of"] = conflict_of
        if notes:
            out["notes"] = notes
        return out

    def _conflict_targets(
        self, vis: Visibility, it: dict[str, Any], entity_ids: list[int], supersedes: int | None,
    ) -> list[sqlite3.Row]:
        rows: dict[int, sqlite3.Row] = {}
        if supersedes:
            r = self.repo.fact(supersedes)
            if r is None or r["category"] not in vis.categories or (r["sensitivity"] == "sensitive" and not vis.sensitive):
                raise NotFound(f"supersedes 指向的事实 #{supersedes} 不存在")
            rows[int(r["id"])] = r
        if it["topic_key"]:
            clause, params = vis.clause("f")
            for r in self.repo.q(
                f"SELECT f.* FROM ctx_facts f WHERE f.topic_key = ? AND f.category = ? AND {clause}"
                " AND f.state IN ('proposed','confirmed','disputed')",
                (it["topic_key"], FACT_TYPE_CATEGORY[it["type"]], *params),
            ):
                ents = set(self.repo.fact_entity_ids(int(r["id"])))
                if set(entity_ids) == ents or (ents & set(entity_ids)):
                    rows[int(r["id"])] = r
        return list(rows.values())

    # ---- 语义去重 / 合并(P4-WP11) ----

    def _resolve_requirement_order(
        self, c: sqlite3.Connection, new_id: int, it: dict[str, Any], entity_ids: list[int],
        time_basis: str, now: datetime, p: Principal,
    ) -> list[str]:
        """Keep requirement:* items ordered by explicit user expression time."""
        if not entity_ids or not is_requirement(it):
            return []
        rows = self.repo.q(
            "SELECT f.*, tb.time_basis AS tb FROM ctx_facts f"
            " LEFT JOIN ctx_time_basis tb ON tb.kind = 'fact' AND tb.ref_id = f.id"
            " WHERE f.category = 'work' AND f.type = 'decision' AND f.topic_key = ?"
            " AND f.sensitivity = ? AND f.state IN ('proposed', 'confirmed', 'disputed')"
            " AND f.id != ? ORDER BY f.id",
            (it["topic_key"], it["sensitivity"], int(new_id)),
        )
        entity_set = set(entity_ids)
        peers = [r for r in rows if set(self.repo.fact_entity_ids(int(r["id"]))) == entity_set]
        if not peers:
            return []

        def _basis(row: sqlite3.Row) -> str:
            return str(row["tb"] or ("explicit" if row["event_at"] != row["received_at"] else "received_fallback"))

        if time_basis != "explicit":
            for old in peers:
                if _basis(old) != "explicit" and it["statement"].strip() == old["statement"].strip():
                    self._merge_facts(c, int(old["id"]), new_id, now, p.name)
                    c.execute("UPDATE ctx_facts SET conflict_of = NULL WHERE id = ?", (new_id,))
                    return [f"#{new_id} 已合并到 #{old['id']}"]
            return []

        explicit_olds = [r for r in peers if _basis(r) == "explicit"]
        if not explicit_olds:
            return []
        new_ts = it["event_at"]
        newest = max(explicit_olds, key=lambda r: from_iso(r["event_at"]))
        if from_iso(newest["event_at"]) > new_ts:
            self.repo.transition(
                c, new_id, "superseded", actor=p.name, now=now, can_confirm=True,
                note=f"已有更晚的要求 #{newest['id']}",
            )
            c.execute("UPDATE ctx_facts SET conflict_of = NULL WHERE id = ?", (new_id,))
            return [f"已有更晚的要求 #{newest['id']}"]

        for old in explicit_olds:
            if from_iso(old["event_at"]) == new_ts and it["statement"].strip() == old["statement"].strip():
                self._merge_facts(c, int(old["id"]), new_id, now, p.name)
                c.execute("UPDATE ctx_facts SET conflict_of = NULL WHERE id = ?", (new_id,))
                return [f"#{new_id} 已合并到 #{old['id']}"]

        notes: list[str] = []
        for old in explicit_olds:
            if from_iso(old["event_at"]) < new_ts:
                old_id = int(old["id"])
                self.repo.transition(
                    c, old_id, "superseded", actor=p.name, now=now, can_confirm=True,
                    note=f"被更晚的要求 #{new_id} 更新",
                )
                c.execute("UPDATE ctx_facts SET conflict_of = NULL WHERE id = ? AND conflict_of = ?", (new_id, old_id))
                notes.append(f"#{old_id} 已被更新的要求 #{new_id} 覆盖")
        return notes

    def _load_merge_rules(self, c: sqlite3.Connection) -> list[dict[str, Any]]:
        row = c.execute("SELECT value FROM ctx_state WHERE key = 'merge_rules'").fetchone()
        if not row:
            return []
        try:
            data = json.loads(row[0])
        except (TypeError, ValueError):
            return []
        return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []

    def _save_merge_rules(self, c: sqlite3.Connection, rules: list[dict[str, Any]]) -> None:
        c.execute("INSERT OR REPLACE INTO ctx_state(key, value) VALUES ('merge_rules', ?)",
                  (json.dumps(rules[-200:], ensure_ascii=False),))

    @staticmethod
    def _match_rules(rules: list[dict[str, Any]], it: dict[str, Any], entity_ids: list[int]) -> Any:
        cat = FACT_TYPE_CATEGORY[it["type"]]
        for rule in rules:
            if rule.get("category") != cat:
                continue
            rids = {int(x) for x in (rule.get("entities") or [])}
            if rids:
                if not (rids & set(entity_ids)):
                    continue
            else:
                tk = rule.get("topic_key") or ""
                if not tk or tk != it["topic_key"]:
                    continue
            yield rule

    def _merge_facts(
        self, c: sqlite3.Connection, canonical_id: int, dup_id: int, now: datetime, actor: str,
    ) -> None:
        """把 dup 合并进 canonical(state='merged', duplicate_of),并迁移实体/证据。"""
        if int(canonical_id) == int(dup_id):
            return
        canon = self.repo.fact(int(canonical_id))
        dup = self.repo.fact(int(dup_id))
        if canon is None or dup is None or dup["state"] in ("merged", "superseded", "retracted"):
            return
        try:
            self.repo.transition(c, int(dup_id), "merged", actor=actor, now=now, can_confirm=True,
                                 note=f"合并到 #{canonical_id}")
        except StateError:
            return
        c.execute("UPDATE ctx_facts SET duplicate_of = ? WHERE id = ?", (int(canonical_id), int(dup_id)))
        c.execute(
            "INSERT OR IGNORE INTO ctx_fact_entities(fact_id, entity_id)"
            " SELECT ?, entity_id FROM ctx_fact_entities WHERE fact_id = ?", (int(canonical_id), int(dup_id)),
        )
        c.execute(
            "INSERT OR IGNORE INTO ctx_evidence(fact_id, material_id, span, snippet, role)"
            " SELECT ?, material_id, span, snippet, role FROM ctx_evidence WHERE fact_id = ?",
            (int(canonical_id), int(dup_id)),
        )
        if dup["sensitivity"] == "sensitive" and canon["sensitivity"] != "sensitive":
            c.execute("UPDATE ctx_facts SET sensitivity = 'sensitive' WHERE id = ?", (int(canonical_id),))
        if not canon["topic_key"] and dup["topic_key"]:
            c.execute("UPDATE ctx_facts SET topic_key = ? WHERE id = ?", (dup["topic_key"], int(canonical_id)))
        c.execute("UPDATE ctx_facts SET updated_at = ? WHERE id = ?", (to_iso(now), int(canonical_id)))

    def _record_merge_candidate(
        self, c: sqlite3.Connection, a_id: int, b_id: int, category: str, similarity: float, now: datetime,
    ) -> None:
        """记录待确认合并候选;同一对(含已拒绝)不再重复提示。"""
        if int(a_id) == int(b_id):
            return
        exists = c.execute(
            "SELECT 1 FROM ctx_merge_candidates WHERE category = ?"
            " AND ((fact_a_id = ? AND fact_b_id = ?) OR (fact_a_id = ? AND fact_b_id = ?))"
            " AND status IN ('pending', 'confirmed', 'rejected') LIMIT 1",
            (category, int(a_id), int(b_id), int(b_id), int(a_id)),
        ).fetchone()
        if exists:
            return
        c.execute(
            "INSERT INTO ctx_merge_candidates(category, fact_a_id, fact_b_id, similarity, status, created_at)"
            " VALUES (?,?,?,?, 'pending', ?)",
            (category, int(a_id), int(b_id), round(float(similarity), 4), to_iso(now)),
        )

    def _resolve_similar(
        self, c: sqlite3.Connection, new_id: int, it: dict[str, Any], entity_ids: list[int], now: datetime,
        p: Principal,
    ) -> list[str]:
        """新 fact 落库后:收敛 supersede + 自动合并 + 待确认候选。"""
        cat = FACT_TYPE_CATEGORY[it["type"]]
        sql = ("SELECT f.* FROM ctx_facts f WHERE f.category = ?"
               " AND f.state IN ('proposed','confirmed','disputed') AND f.id != ?")
        args: list[Any] = [cat, int(new_id)]
        ors: list[str] = []
        if it["topic_key"]:
            ors.append("f.topic_key = ?")
            args.append(it["topic_key"])
        if entity_ids:
            marks = ",".join("?" for _ in entity_ids)
            ors.append(f"EXISTS (SELECT 1 FROM ctx_fact_entities fe WHERE fe.fact_id = f.id"
                       f" AND fe.entity_id IN ({marks}))")
            args.extend(int(e) for e in entity_ids)
        if not ors:
            return []
        rows = self.repo.q(sql + " AND (" + " OR ".join(ors) + ") ORDER BY f.id", args)
        rows = [row for row in rows if row["sensitivity"] == it["sensitivity"]]
        entity_set = set(entity_ids)
        rows = [row for row in rows if not is_requirement(row)]
        explicit_status = it.get("reported_topic") and it["type"] in STATUS_TYPES
        if explicit_status:
            rows = [row for row in rows if not row["topic_key"] or (
                row["topic_key"] == it["topic_key"] and set(self.repo.fact_entity_ids(int(row["id"]))) == entity_set
            )]
        if not rows:
            return []
        rules = self._load_merge_rules(c)
        scored: list[tuple[float, sqlite3.Row, dict[str, Any] | None]] = []
        for r in rows:
            sim = _similarity(it["statement"], r["statement"])
            rule = next(iter(self._match_rules(rules, it, entity_ids)), None)
            if rule is not None:
                canon = self.repo.fact(int(rule.get("canonical_id") or 0))
                if canon is not None:
                    sim = max(sim, _similarity(it["statement"], canon["statement"]))
            scored.append((sim, r, rule))
        scored.sort(key=lambda x: x[0], reverse=True)
        notes: list[str] = []
        new_ts = it["event_at"]
        matching_statuses = []
        for sim, old, _ in scored:
            if not it["topic_key"] or old["topic_key"] != it["topic_key"]:
                continue
            old_entities = set(self.repo.fact_entity_ids(int(old["id"])))
            if old_entities != entity_set:
                continue
            if (explicit_status and old["type"] in STATUS_TYPES) or (
                    old["type"] == it["type"] and sim >= AUTO_MERGE_THRESHOLD):
                matching_statuses.append(old)
        newest = max(matching_statuses, key=lambda row: from_iso(row["event_at"]), default=None)
        if newest is not None and from_iso(newest["event_at"]) > new_ts:
            self.repo.transition(c, new_id, "superseded", actor=p.name, now=now, can_confirm=True,
                                 note=f"#{newest['id']} 的完成时间更晚")
            c.execute("UPDATE ctx_facts SET conflict_of = NULL WHERE id = ?", (new_id,))
            return [f"#{newest['id']} 的完成时间更晚"]
        for similarity, old, _ in scored:
            if (old in matching_statuses and from_iso(old["event_at"]) == new_ts
                    and old["type"] == it["type"] and similarity >= AUTO_MERGE_THRESHOLD
                    and old["due_at"] == (to_iso(it["due_at"]) if it["due_at"] else None)):
                self._merge_facts(c, int(old["id"]), new_id, now, p.name)
                c.execute("UPDATE ctx_facts SET conflict_of = NULL WHERE id = ?", (new_id,))
                return [f"#{new_id} 已合并到 #{old['id']}"]
        for old in matching_statuses:
            if new_ts > from_iso(old["event_at"]):
                old_id = int(old["id"])
                self.repo.transition(c, old_id, "superseded", actor=p.name, now=now, can_confirm=True,
                                     note=f"被完成时间更晚的 #{new_id} 更新")
                c.execute("UPDATE ctx_facts SET conflict_of = NULL WHERE id = ? AND conflict_of = ?", (new_id, old_id))
                notes.append(f"#{old_id} 已被更新的 #{new_id} 覆盖")
        if notes or matching_statuses:
            return notes
        auto_done = False
        done_ids: set[int] = set()
        for sim, r, rule in scored:
            old_id = int(r["id"])
            if old_id in done_ids:
                continue
            old = self.repo.fact(old_id)
            if old is None or old["state"] not in OPEN_STATES:
                continue
            old_ts = from_iso(old["event_at"])
            if auto_done:
                continue
            if sim >= AUTO_MERGE_THRESHOLD or (rule is not None and sim >= SUGGEST_THRESHOLD):
                new_row = self.repo.fact(int(new_id))
                if new_row is None or new_row["state"] not in OPEN_STATES:
                    auto_done = True
                    continue
                if new_ts > old_ts:
                    self._merge_facts(c, int(new_id), old_id, now, p.name)
                    done_ids.add(old_id)
                    notes.append(f"#{old_id} 已合并到 #{new_id}")
                else:
                    self._merge_facts(c, old_id, int(new_id), now, p.name)
                    done_ids.add(old_id)
                    notes.append(f"#{new_id} 已合并到 #{old_id}")
                    auto_done = True
                continue
            if sim >= SUGGEST_THRESHOLD:
                self._record_merge_candidate(c, old_id, int(new_id), cat, sim, now)
        return notes

    def list_merge_candidates(self, p: Principal, limit: int = 50) -> dict[str, Any]:
        """列出待确认的合并候选(用户本人/admin 确认或拒绝)。"""
        self._require_admin(p)
        rows = self.repo.q(
            "SELECT mc.*, fa.type AS a_type, fa.statement AS a_statement, fa.state AS a_state,"
            " fa.event_at AS a_event_at, fb.type AS b_type, fb.statement AS b_statement,"
            " CASE WHEN fa.origin = 'agent_reported' THEN COALESCE(sa.summary, '') ELSE fa.statement END AS a_display,"
            " CASE WHEN fb.origin = 'agent_reported' THEN COALESCE(sb.summary, '') ELSE fb.statement END AS b_display,"
            " fb.state AS b_state, fb.event_at AS b_event_at"
            " FROM ctx_merge_candidates mc JOIN ctx_facts fa ON fa.id = mc.fact_a_id"
            " JOIN ctx_facts fb ON fb.id = mc.fact_b_id"
            " LEFT JOIN ctx_agent_fact_summaries sa ON sa.fact_id = fa.id"
            " LEFT JOIN ctx_agent_fact_summaries sb ON sb.fact_id = fb.id"
            " WHERE mc.status = 'pending' ORDER BY mc.id DESC LIMIT ?",
            (max(1, min(int(limit), 200)),),
        )
        items = [{
            "id": int(r["id"]), "category": r["category"], "similarity": round(float(r["similarity"]), 4),
            "created_at": self._ts(r["created_at"]),
            "fact_a": {"id": int(r["fact_a_id"]), "type": r["a_type"], "statement": r["a_statement"],
                       "display_statement": r["a_display"], "state": r["a_state"], "event_at": self._ts(r["a_event_at"])},
            "fact_b": {"id": int(r["fact_b_id"]), "type": r["b_type"], "statement": r["b_statement"],
                       "display_statement": r["b_display"], "state": r["b_state"], "event_at": self._ts(r["b_event_at"])},
        } for r in rows]
        return {"items": items}

    def confirm_merge_candidate(self, p: Principal, candidate_id: int) -> dict[str, Any]:
        """确认合并两条事实,并记录合并规则使后续同类相似新事实自动合并。"""
        self._require_admin(p)
        now = self._now()
        with self.store._tx() as c:
            cand = c.execute("SELECT * FROM ctx_merge_candidates WHERE id = ?", (int(candidate_id),)).fetchone()
            if cand is None:
                raise NotFound("合并候选不存在")
            if cand["status"] != "pending":
                raise InvalidInput("合并候选已处理", "candidate_not_pending")
            a = self.repo.fact(int(cand["fact_a_id"]))
            b = self.repo.fact(int(cand["fact_b_id"]))
            if a is None or b is None:
                c.execute("UPDATE ctx_merge_candidates SET status = 'rejected', decided_at = ?, decided_by = ?,"
                          " note = 'fact_missing' WHERE id = ?", (to_iso(now), p.name, int(candidate_id)))
                raise NotFound("合并事实不存在")
            canon = a if from_iso(a["event_at"]) >= from_iso(b["event_at"]) else b
            dup = b if int(canon["id"]) == int(a["id"]) else a
            self._merge_facts(c, int(canon["id"]), int(dup["id"]), now, p.name)
            shared = a["topic_key"] or b["topic_key"] or f"merge-{int(canon['id'])}"
            c.execute("UPDATE ctx_facts SET topic_key = ? WHERE id IN (?, ?) AND (topic_key = '' OR topic_key IS NULL)",
                      (shared, int(a["id"]), int(b["id"])))
            ents = sorted(set(self.repo.fact_entity_ids(int(a["id"]))) & set(self.repo.fact_entity_ids(int(b["id"]))))
            if not ents:
                ents = sorted(set(self.repo.fact_entity_ids(int(canon["id"]))))
            rules = self._load_merge_rules(c)
            rules.append({"category": cand["category"], "entities": ents, "topic_key": shared,
                          "canonical_id": int(canon["id"]), "created_at": to_iso(now)})
            self._save_merge_rules(c, rules)
            c.execute("UPDATE ctx_merge_candidates SET status = 'confirmed', canonical_fact_id = ?, decided_at = ?,"
                      " decided_by = ?, note = ? WHERE id = ?",
                      (int(canon["id"]), to_iso(now), p.name, "confirmed", int(candidate_id)))
        return {"id": int(candidate_id), "status": "confirmed", "canonical_fact_id": int(canon["id"])}

    def reject_merge_candidate(self, p: Principal, candidate_id: int, note: str = "") -> dict[str, Any]:
        """拒绝合并候选;同一对不再重复提示。"""
        self._require_admin(p)
        now = self._now()
        with self.store._tx() as c:
            cand = c.execute("SELECT status FROM ctx_merge_candidates WHERE id = ?", (int(candidate_id),)).fetchone()
            if cand is None:
                raise NotFound("合并候选不存在")
            if cand["status"] != "pending":
                raise InvalidInput("合并候选已处理", "candidate_not_pending")
            c.execute("UPDATE ctx_merge_candidates SET status = 'rejected', decided_at = ?, decided_by = ?, note = ?"
                      " WHERE id = ?", (to_iso(now), p.name, note or "rejected", int(candidate_id)))
        return {"id": int(candidate_id), "status": "rejected"}

    # ---- 向量(可选) ----

    def _index_pending(self, limit: int = 64, *, strict: bool = False) -> int:
        encoder = self.embedder
        if encoder is None:
            return 0
        try:
            import numpy as np

            model = getattr(encoder, "name", type(encoder).__qualname__)
            facts = self.repo.q(
                "SELECT f.id, f.statement FROM ctx_facts f LEFT JOIN ctx_vectors v ON v.kind='fact' AND v.ref_id=f.id"
                " AND v.model=? WHERE v.ref_id IS NULL LIMIT ?", (model, limit))
            ents = self.repo.q(
                "SELECT e.id, e.canonical_name FROM ctx_entities e LEFT JOIN ctx_vectors v"
                " ON v.kind='entity' AND v.ref_id=e.id AND v.model=? WHERE v.ref_id IS NULL AND e.status='active' LIMIT ?", (model, limit))
            inputs = self.repo.q(
                "SELECT u.material_id, u.text FROM ctx_user_inputs u LEFT JOIN ctx_vectors v"
                " ON v.kind='user_input' AND v.ref_id=u.material_id AND v.model=? WHERE v.ref_id IS NULL LIMIT ?",
                (model, limit))
            alias_map: dict[int, list[str]] = {}
            if ents:
                for a in self.repo.q("SELECT entity_id, alias FROM ctx_aliases WHERE confirmed = 1 ORDER BY id"):
                    alias_map.setdefault(int(a["entity_id"]), []).append(str(a["alias"]))
            for kind, rows in (("fact", facts), ("entity", ents), ("user_input", inputs)):
                if not rows:
                    continue
                texts = [
                    " ".join([r[1], *alias_map.get(int(r[0]), [])]) if kind == "entity" else r[1]
                    for r in rows
                ]
                mat = encoder.embed(texts)
                with self.store._tx() as c:
                    for r, vec in zip(rows, mat, strict=True):
                        if kind == "fact":
                            valid = c.execute("SELECT 1 FROM ctx_facts WHERE id=? AND statement=?", tuple(r)).fetchone()
                        elif kind == "entity":
                            valid = c.execute("SELECT 1 FROM ctx_entities WHERE id=? AND canonical_name=?"
                                              " AND status='active'", tuple(r)).fetchone()
                            aliases = [a[0] for a in c.execute("SELECT alias FROM ctx_aliases WHERE entity_id=?"
                                                               " AND confirmed=1 ORDER BY id", (r[0],))]
                            if aliases != alias_map.get(int(r[0]), []):
                                continue
                        else:
                            valid = c.execute("SELECT 1 FROM ctx_user_inputs WHERE material_id=? AND text=?",
                                              tuple(r)).fetchone()
                        if not valid:
                            continue
                        v = np.asarray(vec, dtype=np.float32)
                        c.execute("INSERT OR REPLACE INTO ctx_vectors(kind, ref_id, dim, vec, model) VALUES (?,?,?,?,?)",
                                  (kind, int(r[0]), int(v.shape[0]), v.tobytes(), model))
            return len(facts) + len(ents) + len(inputs)
        except Exception:  # 语义索引是可选增强,失败不影响主流程
            if strict:
                raise
            return 0

    def _vector_rank(self, kind: str, text: str, limit: int = 50, min_score: float = 0.35,
                     *, scope: str = "", args=()) -> list[int] | None:
        encoder = self.embedder
        if encoder is None:
            return None
        try:
            import numpy as np

            model_name = getattr(encoder, "name", type(encoder).__qualname__)
            q = np.asarray(encoder.embed([text])[0], dtype=np.float32)
            q_dim = int(q.shape[0])
            if not scope:
                sig_row = self.repo.one(
                    "SELECT COUNT(*), COALESCE(MIN(ref_id), 0), COALESCE(MAX(ref_id), 0)"
                    " FROM ctx_vectors WHERE kind=? AND model=? AND dim=?",
                    (kind, model_name, q_dim),
                )
                sig = (int(sig_row[0]), int(sig_row[1]), int(sig_row[2])) if sig_row else (0, 0, 0)
                if sig[0] == 0:
                    return []
                cached = self._vec_cache.get((kind, model_name))
                if cached is not None and cached[0] == sig and cached[2].shape[1] == q_dim:
                    ref_ids, mat = cached[1], cached[2]
                else:
                    rows = self.store._query(
                        "SELECT ref_id, vec FROM ctx_vectors WHERE kind=? AND model=? AND dim=? ORDER BY ref_id",
                        (kind, model_name, q_dim),
                    )
                    if not rows:
                        return []
                    # 锁外构建矩阵并执行向量点积，避免阻塞并发写入。
                    ref_ids = np.array([int(r["ref_id"]) for r in rows], dtype=np.int64)
                    mat = np.stack([np.frombuffer(r["vec"], dtype=np.float32) for r in rows])
                    self._vec_cache[(kind, model_name)] = (sig, ref_ids, mat)
                scores = mat @ q
                mask = scores >= min_score
                if not np.any(mask):
                    return []
                hit_idx = np.flatnonzero(mask)
                hit_scores = scores[hit_idx]
                if len(hit_idx) > limit:
                    top = np.argpartition(hit_scores, -limit)[-limit:]
                    hit_idx = hit_idx[top]
                    hit_scores = hit_scores[top]
                order = np.argsort(-hit_scores)
                return [int(ref_ids[hit_idx[i]]) for i in order]

            sql = (
                "SELECT ref_id, vec FROM ctx_vectors WHERE kind=? AND model=? AND dim=?"
                f" AND ref_id IN (SELECT id FROM ({scope}))"
            )
            params = [kind, model_name, q_dim, *args]
            rows = self.store._query(sql, params)
            if not rows:
                return []
            # 锁外执行 numpy 矩阵乘，避免阻塞全局 SQLite 锁。
            best = []
            for off in range(0, len(rows), 256):
                chunk = rows[off:off + 256]
                mat = np.stack([np.frombuffer(r["vec"], dtype=np.float32) for r in chunk])
                for row, score in zip(chunk, mat @ q, strict=True):
                    if score >= min_score:
                        pair = (float(score), int(row["ref_id"]))
                        if len(best) < limit:
                            heapq.heappush(best, pair)
                        else:
                            heapq.heappushpop(best, pair)
            return [fid for _, fid in sorted(best, reverse=True)]
        except Exception:
            return None

    # ---- 对象解析 ----

    def resolve_entity(
        self, p: Principal, name: str, *, kind: str = "", with_entities: list[str] | None = None,
        since: str | None = None, until: str | None = None, client: str = "",
    ) -> dict[str, Any]:
        vis = self._require_read(p)
        t0 = _time.perf_counter()
        res = self._resolve(name, vis, kind, with_entities or [], since, until, client)
        out = {"resolution": res.as_dict()}
        self._metric("resolve_entity", p, res.status if not res.match else f"{res.status}:{res.match}", 0, out,
                     t0, "", "" if res.status == "resolved" else "entity_" + res.status, {"entity": name})
        return out

    def _resolve(
        self, name: str, vis: Visibility, kind: str, with_names: list[str], since: str | None, until: str | None,
        client: str,
    ) -> Resolution:
        hints: list[int] = []
        for w in with_names:
            ref = parse_entity_ref(w)
            if ref:
                hints.append(ref)
                continue
            r = self.resolver.resolve(w, vis)
            if r.status == "resolved" and r.entity:
                hints.append(int(r.entity["id"]))
        options = dict(kind=kind, with_entities=hints, since=self._time(since, "since"),
                       until=self._time(until, "until"), source_client=client)
        result = self.resolver.resolve(name, vis, **options)
        if self.embedder and result.status == "unmatched":
            near = self._vector_rank("entity", name, limit=5, min_score=0.6)
            if near:
                return self.resolver.resolve(name, vis, semantic_near=near, **options)
        return result

    # ---- 读取 ----

    def _hit(self, row: sqlite3.Row, vis: Visibility) -> dict[str, Any]:
        fid = int(row["id"])
        ents = []
        for eid in self.repo.fact_entity_ids(fid):
            e = self.repo.entity(eid)
            if e is not None:
                ents.append({"id": int(e["id"]), "name": e["canonical_name"], "kind": e["kind"]})
        marks = ",".join("?" for _ in range(1))
        _ = marks
        ev = [
            int(r[0]) for r in self.repo.q(
                "SELECT e.material_id FROM ctx_evidence e JOIN ctx_materials m ON m.id = e.material_id"
                " WHERE e.fact_id = ?" + ("" if vis.sensitive else " AND m.sensitivity = 'normal'") + " ORDER BY 1",
                (fid,))
        ]
        out: dict[str, Any] = {
            "id": fid, "type": row["type"], "statement": row["statement"][:MAX_STATEMENT], "state": row["state"],
            "origin": row["origin"], "event_at": self._ts(row["event_at"]), "received_at": self._ts(row["received_at"]),
            "entities": ents, "evidence_ids": ev,
        }
        if row["origin"] == "agent_reported":
            display = self.repo.one("SELECT summary FROM ctx_agent_fact_summaries WHERE fact_id = ?", (fid,))
            out["display_statement"] = display["summary"] if display else ""
        if row["due_at"]:
            out["due_at"] = self._ts(row["due_at"])
        if row["sensitivity"] == "sensitive":
            out["sensitivity"] = "sensitive"
        if is_requirement(row):
            out.pop("display_statement", None)
        if vis.bounded:
            out.pop("display_statement", None)
            return out
        if row["supersedes"]:
            out["supersedes"] = row["supersedes"]
        if row["conflict_of"]:
            out["conflict_of"] = row["conflict_of"]
        if row["duplicate_of"]:
            out["duplicate_of"] = row["duplicate_of"]
        if row["topic_key"]:
            out["topic_key"] = row["topic_key"]
        return out

    def query_facts(
        self,
        p: Principal,
        *,
        entity: str = "",
        entity_id: int | None = None,
        kind: str = "",
        with_entities: list[str] | None = None,
        types: list[str] | None = None,
        states: list[str] | None = None,
        since: str | None = None,
        until: str | None = None,
        text: str = "",
        include_closed: bool = False,
        limit: int = 20,
        cursor: str = "",
        client: str = "",
        filters: dict | None = None,
        journal_projects: bool = False,
        intent: str = "",
        record_metrics: bool = True,
    ) -> dict[str, Any]:
        vis = self._require_read(p)
        dim_sql, dim_params = dims.conditions(filters, "fact")
        t0 = _time.perf_counter()
        limit = max(1, min(int(limit or 20), MAX_LIMIT))
        offset = parse_page_cursor(cursor)
        degraded: list[str] = []
        resolution: Resolution | None = None
        entity_filter: int | None = None
        if entity_id:
            ent = self.repo.entity(int(entity_id))
            if ent is None or (kind and ent["kind"] != kind) or not self.resolver._has_visible_or_no_facts(int(ent["id"]), vis):
                raise NotFound("没有找到该对象")
            entity_filter = int(ent["id"])
        elif entity:
            resolution = self._resolve(entity, vis, kind, with_entities or [], since, until, client)
            if kind and resolution.entity and resolution.entity["kind"] != kind:
                resolution = Resolution("unmatched")
            if resolution.status == "resolved" and resolution.entity:
                entity_filter = int(resolution.entity["id"])
            else:
                gap = "entity_ambiguous" if resolution.status == "ambiguous" else "entity_unmatched"
                out = {
                    "resolution": resolution.as_dict(), "hits": [], "leads": [],
                    "gaps": [self._gap(gap, entity, vis)], "scope": self._scope(vis, entity=entity, kind=kind),
                    "has_more": False, "available_dimensions": dims.available("fact"),
                }
                if record_metrics:
                    self._metric("query_facts", p, resolution.status, 0, out, t0, "", gap, out["scope"])
                return out
        if types:
            bad = [t for t in types if t not in FACT_TYPE_CATEGORY]
            if bad:
                raise InvalidInput(f"未知的事实类型 {bad},可选 {list(FACT_TYPES)}")
        wanted_states = list(states) if states else (
            list(OPEN_STATES) + ["done", "cancelled", "superseded", "retracted"] if include_closed else list(OPEN_STATES)
        )

        clause, params = vis.clause("f")
        sql = ["SELECT f.*, " + dims.projection("fact") + " FROM ctx_facts f"]
        args: list[Any] = []
        if entity_filter is not None:
            sql.append("JOIN ctx_fact_entities fe ON fe.fact_id = f.id AND fe.entity_id = ?")
            args.append(entity_filter)
        sql.append(f"WHERE {clause}")
        args.extend(params)
        sql.append(dim_sql)
        args.extend(dim_params)
        sql.append(f"AND f.state IN ({','.join('?' for _ in wanted_states)})")
        args.extend(wanted_states)
        if journal_projects:
            from ..current_items import projection
            with self.store._lock:
                obsolete = projection(self.store._conn, vis)[1]
            sql.append("AND (f.type <> 'blocker' OR f.id NOT IN (SELECT value FROM json_each(?)))")
            args.append(json.dumps(list(obsolete)))
            sql.append("""AND EXISTS (
                SELECT 1 FROM ctx_fact_entities fe JOIN ctx_entities e ON e.id = fe.entity_id
                WHERE fe.fact_id = f.id AND e.kind = 'project' AND e.status = 'active'
                AND e.id NOT IN (SELECT id FROM journal_session_tasks)
            )""")
        if types:
            sql.append(f"AND f.type IN ({','.join('?' for _ in types)})")
            args.extend(types)
        lo, hi = self._time(since, "since"), self._time(until, "until")
        if lo:
            sql.append("AND f.event_at >= ?")
            args.append(to_iso(lo))
        if hi:
            sql.append("AND f.event_at <= ?")
            args.append(to_iso(hi))
        selected = retrieval.intent_for(intent, text) if intent else ""
        order = retrieval.order_by(selected, STATE_WEIGHT, bool(text.strip()))
        truncated = False
        if text.strip():
            scope = " ".join(sql)
            groups = retrieval.terms(text)
            kw = retrieval.keyword_ids(self.repo, scope, args, groups, vis)
            exact = retrieval.quoted(text)
            vec = [] if exact else self._vector_rank("fact", text.strip(), limit=51, scope=scope, args=args)
            if not exact and self.embedder is None:
                degraded.append("keyword_only")
            elif vec is None:
                degraded.append("semantic_unavailable")
            truncated = bool(vec and len(vec) > 50)
            scores = _rrf([kw, (vec or [])[:50]])
            # Bind a single JSON object to avoid SQLite's variable limit for long histories.
            sql = [f"SELECT f.* FROM json_each(?) rank CROSS JOIN ({scope}) f WHERE f.id=CAST(rank.key AS INTEGER)"]
            args.insert(0, json.dumps(scores))
        rows = self.repo.q(" ".join(sql) + " ORDER BY " + order + " LIMIT ? OFFSET ?", [*args, limit + 1, offset])
        page = rows[:limit]
        hits: list[dict[str, Any]] = []
        used = 0
        tasks = {r[0] for r in self.repo.q("SELECT id FROM journal_session_tasks")} if journal_projects else set()
        for r in page:
            h = self._hit(r, vis)
            if tasks:
                h["entities"] = [e for e in h["entities"] if e["id"] not in tasks]
            h["dimensions"] = dims.values("fact", r)
            size = len(json.dumps(h, ensure_ascii=False))
            if hits and used + size > RESPONSE_BYTE_CAP:
                break
            used += size
            hits.append(h)
        has_more = len(hits) < len(rows)
        out: dict[str, Any] = {
            "hits": hits, "leads": self._leads(hits, entity_filter, vis), "gaps": [],
            "scope": self._scope(vis, entity=entity or entity_id or "", kind=kind, types=types, states=wanted_states,
                                 text=text),
            "has_more": has_more, "available_dimensions": dims.available("fact"),
        }
        if truncated:
            out["semantic_truncated"] = True
        if selected:
            out["scope"]["intent"] = selected
        out["next_cursor"] = f"o:{offset + len(hits)}" if has_more else None
        if resolution is not None:
            out["resolution"] = resolution.as_dict()
        out["gaps"] = self._gaps(hits, vis, entity or str(entity_id or ""))
        if degraded:
            out["degraded"] = degraded
        if not record_metrics:
            return out
        qid = self._metric("query_facts", p, resolution.status if resolution else "", len(hits), out, t0,
                           ",".join(degraded), ",".join(g["type"] for g in out["gaps"]), out["scope"])
        out["query_id"] = qid
        return out

    def _scope(self, vis: Visibility, **filters: Any) -> dict[str, Any]:
        out: dict[str, Any] = {"categories": sorted(vis.categories), "sensitive": vis.sensitive}
        out.update({k: v for k, v in filters.items() if v not in ("", None, [])})
        return out

    def _leads(self, hits: list[dict[str, Any]], entity_id: int | None, vis: Visibility) -> list[dict[str, Any]]:
        leads: list[dict[str, Any]] = []
        now = self._now()
        for h in hits:
            if h["state"] == "disputed" or h.get("conflict_of"):
                leads.append({"fact_id": h["id"], "why": "与另一条记录冲突,待用户或管理 Agent 核对;不要把任一条当作定论"})
            if h["state"] == "proposed" and h["type"] in ("appointment", "todo", "commitment"):
                leads.append({"fact_id": h["id"], "why": "尚未确认的提议,不能当作已定安排"})
            if h.get("due_at") and h["state"] in ("proposed", "confirmed") and from_iso(h["due_at"]) < now:
                leads.append({"fact_id": h["id"], "why": "已过期限仍未完成,可能需要跟进或关闭"})
        if entity_id is not None:
            clause, params = vis.clause("f")
            n = self.repo.one(
                "SELECT COUNT(*) FROM ctx_facts f JOIN ctx_fact_entities fe ON fe.fact_id = f.id"
                f" WHERE fe.entity_id = ? AND f.state = 'superseded' AND {clause}", [entity_id, *params])
            if n and n[0]:
                leads.append({"why": f"该对象有 {n[0]} 条已被替代的历史记录,可用 states=['superseded'] 回看"})
        return leads[:10]

    def _gap(self, kind: str, subject: str, vis: Visibility) -> dict[str, Any]:
        msg = {
            "entity_ambiguous": f"「{subject}」在授权范围内匹配到多个对象,请向用户追问是哪一个",
            "entity_unmatched": f"在授权范围内没有找到名为「{subject}」的对象(未代入相似对象;不代表没发生过)",
        }[kind]
        return {"type": kind, "detail": msg}

    def _gaps(self, hits: list[dict[str, Any]], vis: Visibility, subject: str) -> list[dict[str, Any]]:
        gaps: list[dict[str, Any]] = []
        if not hits:
            gaps.append({"type": "no_match", "detail": "在当前授权范围和筛选条件下没有找到相关记录(不代表没发生过)"})
        pending = None if vis.bounded else self.repo.one("SELECT COUNT(*) FROM ctx_materials WHERE organize_state = 'pending'"
                                + ("" if vis.sensitive else " AND sensitivity = 'normal'"))
        if not vis.bounded and pending and pending[0]:
            gaps.append({"type": "pending_organize", "detail": f"有 {pending[0]} 条材料等待后台整理,结果可能不是最新"})
        if hits and all(h["state"] == "proposed" for h in hits):
            gaps.append({"type": "unconfirmed_only", "detail": "命中的记录全部是未确认的提议"})
        return gaps

    def get_evidence(self, p: Principal, material_id: int) -> dict[str, Any]:
        """返回某材料中「调用方可见事实」的原文片段(snippet)与材料元信息。

        S1 隔离:混合正文的材料不再原样返回整段 body;只有该材料下所有事实都对调用方可见时,
        才附带完整 body 供核对。跨类别/跨敏感的事实既不列出,也不通过 body 泄漏。
        """
        vis = self._require_read(p)
        mat = self.repo.one("SELECT * FROM ctx_materials WHERE id = ?", (int(material_id),))
        if mat is None or (mat["sensitivity"] == "sensitive" and not vis.sensitive):
            raise NotFound("没有找到可见的依据")
        clause, params = vis.clause("f")
        visible = self.repo.q(
            "SELECT f.id, e.snippet FROM ctx_facts f JOIN ctx_evidence e ON e.fact_id = f.id"
            f" WHERE e.material_id = ? AND {clause} ORDER BY f.id", [int(material_id), *params])
        all_ids = [int(r[0]) for r in self.repo.q(
            "SELECT fact_id FROM ctx_evidence WHERE material_id = ? ORDER BY fact_id", (int(material_id),))]
        if not all_ids or not visible:
            raise NotFound("没有找到可见的依据")
        visible_ids = [int(r["id"]) for r in visible]
        # A work fact alone must never grant access to its attached chat turn.
        is_turn = mat["source_type"] == "agent" and mat["body"].rsplit("\n", 1)[-1].startswith('{"turn":')
        hide_source = vis.bounded or (is_turn and "memory" not in vis.categories)
        out: dict[str, Any] = {
            "material_id": int(mat["id"]), "source_type": mat["source_type"], "source_client": mat["source_client"],
            "occurred_at": self._ts(mat["occurred_at"]), "received_at": self._ts(mat["received_at"]),
            "organize_state": mat["organize_state"], "sensitivity": mat["sensitivity"],
            "fact_ids": visible_ids,
            "snippets": [] if hide_source else [
                {"fact_id": int(r["id"]), "snippet": r["snippet"] or ""} for r in visible
            ],
        }
        # 只有全部事实都可见时才回完整 body;否则绝不回整段混合正文。
        if not hide_source and len(visible_ids) == len(all_ids):
            out["body"] = mat["body"]
        else:
            out["redacted"] = True
        out["linked_evidence"] = self._collect_linked_evidence(p, visible_ids)
        return out

    # ---- 交接 ----

    def get_handoff(
        self, p: Principal, *, project: str = "", repo: str = "", entity_id: int | None = None, days: int = 14,
        client: str = "", requirement_offset: int = 0,
    ) -> dict[str, Any]:
        if not has_scope(p, "work:read"):
            raise PermissionDenied(f"令牌 {p.name} 没有 work:read 权限")
        categories = {"work"}
        if has_scope(p, "commitments:read"):
            categories.add("commitments")
        base = self.visibility(p)
        vis = Visibility(frozenset(categories), base.sensitive, base.projects, base.token_id)
        t0 = _time.perf_counter()
        resolution: Resolution | None = None
        ent_id: int | None = None
        if entity_id:
            ent = self.repo.entity(int(entity_id))
            if ent is not None and ent["kind"] == "project" and self.resolver._has_visible_or_no_facts(int(ent["id"]), vis):
                ent_id = int(ent["id"])
        elif repo:
            fp = project_repository(repo)
            if fp:
                with self.store._lock:
                    matches = [row for row in project_entities(self.store._conn)
                               if fp in entity_keys(self.store._conn, row)[1]
                               and self.resolver._has_visible_or_no_facts(row["id"], vis)]
                if len(matches) == 1:
                    ent_id = matches[0]["id"]
                elif len(matches) > 1:
                    resolution = Resolution("ambiguous", candidates=[self.resolver.brief(row, vis) for row in matches])
        if ent_id is None and project:
            resolution = self._resolve(project, vis, "project", [], None, None, client)
            if resolution.status == "resolved" and resolution.entity:
                ent_id = int(resolution.entity["id"])
        if ent_id is None:
            out: dict[str, Any] = {
                "resolution": resolution.as_dict() if resolution else {"status": "unmatched"},
                "gaps": [self._gap("entity_ambiguous" if resolution and resolution.status == "ambiguous"
                                   else "entity_unmatched", project or repo, vis)],
            }
            if not vis.bounded:
                out["gaps"].extend(g for g in self._gaps([], vis, project) if g["type"] == "pending_organize")
            self._metric("get_handoff", p, (resolution.status if resolution else "unmatched"), 0, out, t0, "",
                         "entity_unmatched", {"project": project})
            return out
        ent = self.repo.entity(ent_id)
        assert ent is not None
        clause, params = vis.clause("f")
        horizon = to_iso(self._now() - timedelta(days=max(1, min(int(days), 365))))

        def pick(types: list[str], states: list[str], recent_only: bool, lim: int, prefix: str = "") -> list[dict[str, Any]]:
            sql = ("SELECT f.* FROM ctx_facts f JOIN ctx_fact_entities fe ON fe.fact_id = f.id WHERE fe.entity_id = ?"
                   f" AND {clause} AND f.type IN ({','.join('?' for _ in types)})"
                   f" AND f.state IN ({','.join('?' for _ in states)})")
            a: list[Any] = [ent_id, *params, *types, *states]
            if prefix:
                sql += " AND f.topic_key GLOB ?"
                a.append(prefix + ":?*")
            if types == ["decision"] and not prefix:
                sql += " AND f.topic_key NOT GLOB 'requirement:?*'"
            if recent_only:
                sql += " AND f.event_at >= ?"
                a.append(horizon)
            sql += " ORDER BY f.event_at DESC, f.id DESC LIMIT ?"
            a.append(lim)
            return [self._hit(r, vis) for r in self.repo.q(sql, a)]

        if not 0 <= requirement_offset <= 2**31 - 1:
            raise InvalidInput("要求分页参数无效")
        reqs = self.repo.q(
            "SELECT f.* FROM ctx_facts f JOIN ctx_fact_entities fe ON fe.fact_id = f.id"
            " LEFT JOIN ctx_time_basis tb ON tb.kind = 'fact' AND tb.ref_id = f.id"
            f" WHERE fe.entity_id = ? AND {clause} AND f.type = 'decision' AND f.topic_key GLOB 'requirement:?*'"
            " AND f.state IN ('confirmed', 'proposed', 'disputed')"
            " ORDER BY CASE WHEN COALESCE(tb.time_basis,"
            "   CASE WHEN f.event_at <> f.received_at THEN 'explicit' ELSE 'received_fallback' END) = 'explicit'"
            " THEN 1 ELSE 0 END DESC, f.event_at DESC, f.id DESC LIMIT 11 OFFSET ?",
            [ent_id, *params, requirement_offset],
        )
        req_hits = [self._hit(r, vis) for r in reqs[:10]]
        open_states = list(OPEN_STATES)
        out = {
            "project": {"id": ent_id, "name": ent["canonical_name"], "attrs": {} if vis.bounded else json.loads(ent["attrs"] or "{}")},
            # Separate windows keep explicit handoff records visible through unrelated activity.
            # Topic labels do not confer confirmation or change the source permissions.
            "requirements": req_hits,
            "next_requirement_offset": requirement_offset + 10 if len(reqs) > 10 else None,
            "failed_attempts": pick(["progress"], ["confirmed", "proposed", "done"], False, 5, "failure"),
            "verification": pick(["progress"], ["confirmed", "proposed", "done"], False, 5, "verification"),
            "goal": pick(["goal"], open_states, False, 1),
            "decisions": pick(["decision"], open_states, False, 10),
            "blockers": pick(["blocker"], open_states, False, 10),
            "next": pick(["next", "todo"], open_states, False, 10),
            "recent_progress": pick(["progress"], open_states + ["done"], True, 15),
            "completed": pick(["next", "todo", "blocker"], ["done"], True, 10),
            "disputed": pick([*FACT_TYPES_WORK, "todo"], ["disputed"], False, 10),
            "scope": self._scope(vis, window_days=days),
        }
        if resolution is not None:
            out["resolution"] = resolution.as_dict()
        groups = ("requirements", "failed_attempts", "verification", "goal", "decisions",
                  "blockers", "next", "recent_progress")
        hits = [h for k in groups for h in out[k]]
        hit_fact_ids = list(dict.fromkeys(int(h["id"]) for h in [*hits, *out["completed"], *out["disputed"]]))
        out["linked_evidence"] = self._collect_linked_evidence(p, hit_fact_ids)
        if self.insights_enabled():
            from ..insights import InsightEngine
            out["clues"] = InsightEngine(
                self.store,
                enabled=self.insights_enabled,
                now_fn=self._now,
                images_enabled=self.images_enabled,
            ).clues_for_handoff(p, ent_id, limit=5)
        out["gaps"] = self._gaps(hits, vis, project)
        self._metric("get_handoff", p, "resolved", sum(len(v) for v in out.values() if isinstance(v, list)), out, t0,
                     "", ",".join(g["type"] for g in out["gaps"]), out["scope"])  # type: ignore[arg-type]
        return out

    # ---- 变更游标 ----

    def list_changes(self, p: Principal, *, since_seq: int = 0, limit: int = 50) -> dict[str, Any]:
        vis = self._require_read(p)
        t0 = _time.perf_counter()
        limit = max(1, min(int(limit or 50), 200))
        marks = ",".join("?" for _ in vis.categories)
        vis_sql = f"COALESCE(f.category, NULLIF(ch.category, '')) IN ({marks})"
        vis_params: list[Any] = sorted(vis.categories)
        if not vis.sensitive:
            vis_sql += " AND COALESCE(f.sensitivity, ch.sensitivity, 'normal') = 'normal'"
        if vis.bounded:
            vis_sql, vis_params = vis.clause("f")
        rows = self.repo.q(
            "SELECT ch.seq, ch.fact_id, ch.from_state, ch.to_state, ch.at, ch.actor, ch.note,"
            " COALESCE(f.type, ch.fact_type) AS type, COALESCE(f.statement, ch.statement) AS statement,"
            " f.due_at AS due_at"
            " FROM ctx_changes ch LEFT JOIN ctx_facts f ON f.id = ch.fact_id"
            f" WHERE ch.seq > ? AND {vis_sql} ORDER BY ch.seq LIMIT ?", [int(since_seq), *vis_params, limit + 1])
        more = len(rows) > limit
        rows = rows[:limit]
        changes = [{
            "seq": r["seq"], "fact_id": r["fact_id"], "from": r["from_state"], "to": r["to_state"],
            "at": self._ts(r["at"]), "actor": r["actor"], "note": "" if vis.bounded else r["note"], "type": r["type"],
            "statement": r["statement"][:120], **({"due_at": self._ts(r["due_at"])} if r["due_at"] else {}),
        } for r in rows]
        dups = 0
        if rows:
            seen_key = f"ch_seen:{p.name}"
            with self.store._tx() as c:
                prev_row = c.execute("SELECT value FROM ctx_state WHERE key = ?", (seen_key,)).fetchone()
                seen: dict[str, int] = json.loads(prev_row[0]) if prev_row else {}
                for r in rows:
                    fk = str(r["fact_id"])
                    seq = int(r["seq"])
                    if seen.get(fk, 0) >= seq:
                        dups += 1
                    else:
                        seen[fk] = seq
                c.execute("INSERT OR REPLACE INTO ctx_state(key, value) VALUES (?, ?)",
                          (seen_key, json.dumps(seen, ensure_ascii=False)))
                if dups:
                    cur_dup = c.execute("SELECT value FROM ctx_state WHERE key = 'dup_change_fetches'").fetchone()
                    total_dups = (int(cur_dup[0]) if cur_dup else 0) + dups
                    c.execute("INSERT OR REPLACE INTO ctx_state(key, value) VALUES ('dup_change_fetches', ?)",
                              (str(total_dups),))
        out = {"changes": changes, "next_seq": rows[-1]["seq"] if rows else int(since_seq), "has_more": more}
        self._metric("list_changes", p, "", len(changes), out, t0, "", "",
                     {"since_seq": int(since_seq), "limit": limit, "duplicate_fetches": dups})
        return out

    def get_fact_edits(self, p: Principal, fact_id: int) -> dict[str, Any]:
        row = self.repo.fact(int(fact_id))
        if row is None:
            raise NotFound()
        self._authorize_fact(p, row, "read")
        rows = self.repo.q(
            "SELECT id, at, actor, field, before, after, reason FROM ctx_fact_edits"
            " WHERE fact_id = ? ORDER BY id DESC", (int(fact_id),))
        return {
            "fact_id": int(fact_id),
            "edits": [
                {
                    "id": int(r["id"]),
                    "at": self._ts(r["at"]),
                    "actor": r["actor"],
                    "field": r["field"],
                    "before": r["before"],
                    "after": r["after"],
                    "reason": r["reason"],
                }
                for r in rows
            ],
        }

    def material_stats(self, p: Principal, *, counts_only: bool = False, ignored: bool = False,
                       offset: int = 0) -> dict[str, Any]:
        self._require_admin(p)
        counts = {"pending": 0, "done": 0, "failed": 0, "ignored": 0}
        for r in self.repo.q(
            "SELECT CASE WHEN i.material_id IS NULL THEN m.organize_state ELSE 'ignored' END AS state,"
            " COUNT(*) AS n FROM ctx_materials m LEFT JOIN ctx_material_ignores i ON m.id = i.material_id GROUP BY 1"
        ):
            counts[r["state"]] = int(r["n"])
        if counts_only:
            return counts
        total = counts["ignored" if ignored else "failed"]
        offset = min(max(0, offset), max(0, (total - 1) // 10 * 10))
        failed_samples = [
            {
                "id": int(r["id"]),
                "source_type": r["source_type"],
                "source_client": r["source_client"],
                "occurred_at": self._ts(r["occurred_at"]),
                "error": r["organize_error"] or "",
                "version": r["generation"],
                "retry_at": self._ts(r["retry_at"]) if r["retry_at"] else None,
                "preview": (r["body"] or "")[:100],
            }
            for r in self.repo.q(
                "SELECT id, source_type, source_client, occurred_at, organize_error, body, "
                "coalesce((SELECT generation FROM health_generation WHERE material=ctx_materials.id),0) AS generation, "
                "(SELECT retry_at FROM ctx_material_retries WHERE material_id = ctx_materials.id) AS retry_at"
                " FROM ctx_materials WHERE organize_state = 'failed'"
                " AND (id IN (SELECT material_id FROM ctx_material_ignores)) = ? ORDER BY id DESC LIMIT 10 OFFSET ?",
                (int(ignored), offset),
            )
        ]
        out: dict[str, Any] = {
            **counts,
            "organizer_ready": bool(self.organizer_ready),
            "last_failed_error": failed_samples[0]["error"] if failed_samples else "",
            "failed_samples": failed_samples,
            "offset": offset,
        }
        return out

    def set_material_ignored(self, p: Principal, material_id: int, *, ignored: bool) -> dict[str, bool]:
        self._require_admin(p)
        if type(material_id) is not int or not 0 < material_id < 2**63:
            raise InvalidInput("无效的材料编号")
        with self.store._tx() as c:
            if ignored:
                changed = c.execute(
                    "INSERT OR IGNORE INTO ctx_material_ignores(material_id, ignored_at)"
                    " SELECT id, ? FROM ctx_materials WHERE id = ? AND organize_state = 'failed'",
                    (to_iso(self._now()), material_id),
                ).rowcount
                if changed:
                    c.execute("DELETE FROM ctx_material_retries WHERE material_id = ?", (material_id,))
            else:
                # Restoring a reminder never schedules a model request.
                changed = c.execute("DELETE FROM ctx_material_ignores WHERE material_id = ?", (material_id,)).rowcount
        return {"changed": bool(changed)}

    def retry_failed_materials(
        self,
        p: Principal,
        material_id: int | None = None,
        ids: list[int] | None = None,
    ) -> dict[str, Any]:
        self._require_admin(p)
        if material_id is not None and ids is not None:
            raise InvalidInput("不能同时传入 id 和 ids")
        if ids is not None:
            if not isinstance(ids, list) or not ids:
                raise InvalidInput("ids 应为非空整数列表")
            if len(ids) > 500:
                raise InvalidInput("单次批量重试最多 500 条")
            cleaned: list[int] = []
            seen: set[int] = set()
            for item in ids:
                if type(item) is not int or not 0 < item < 2**63:
                    raise InvalidInput("ids 只能包含正整数材料编号")
                if item not in seen:
                    seen.add(item)
                    cleaned.append(item)
            placeholders = ",".join("?" for _ in cleaned)
            with self.store._tx() as c:
                matched = [
                    int(r[0])
                    for r in c.execute(
                        f"SELECT id FROM ctx_materials WHERE organize_state = 'failed'"
                        f" AND id NOT IN (SELECT material_id FROM ctx_material_ignores)"
                        f" AND id IN ({placeholders})",
                        cleaned,
                    ).fetchall()
                ]
                if matched:
                    m_ph = ",".join("?" for _ in matched)
                    c.execute(
                        f"UPDATE ctx_materials SET organize_state = 'pending', organize_error = NULL"
                        f" WHERE id IN ({m_ph})",
                        matched,
                    )
                    c.execute(
                        f"DELETE FROM ctx_material_retries WHERE material_id IN ({m_ph})",
                        matched,
                    )
                count = len(matched)
        else:
            with self.store._tx() as c:
                matched = [
                    int(r[0])
                    for r in c.execute(
                        "SELECT id FROM ctx_materials WHERE organize_state = 'failed'"
                        " AND id NOT IN (SELECT material_id FROM ctx_material_ignores)"
                        " AND (? IS NULL OR id = ?)",
                        (material_id, material_id),
                    ).fetchall()
                ]
                for off in range(0, len(matched), 400):
                    chunk = matched[off:off + 400]
                    m_ph = ",".join("?" for _ in chunk)
                    c.execute(
                        f"UPDATE ctx_materials SET organize_state = 'pending', organize_error = NULL"
                        f" WHERE id IN ({m_ph})",
                        chunk,
                    )
                    c.execute(
                        f"DELETE FROM ctx_material_retries WHERE material_id IN ({m_ph})",
                        chunk,
                    )
                count = len(matched)
        if count > 0:
            if self.unpause_organizer:
                self.unpause_organizer()
            if self.wake_organizer:
                self.wake_organizer()
        return {"retried": int(count)}

    # ---- 确认、纠正、删除 ----

    def _edit_person_link(self, c: sqlite3.Connection, p: Principal, fact_id: int, name: str, now: datetime) -> None:
        names = c.execute(
            "SELECT e.id, e.canonical_name FROM ctx_fact_entities fe JOIN ctx_entities e ON e.id = fe.entity_id"
            " JOIN ctx_facts f ON f.id = fe.fact_id WHERE f.id = ? AND f.type = 'note' AND e.kind = 'person'",
            (fact_id,),
        ).fetchall()
        if len(names) != 1:
            raise InvalidInput("这条记录没有唯一的人物可供修改。")
        before = names[0]["canonical_name"]
        new = self._clean(name, MAX_NAME, "person_name")
        if new == before:
            return
        matches = c.execute(
            "SELECT id FROM ctx_entities WHERE kind = 'person' AND status = 'active' AND norm_name = ?",
            (norm(new),),
        ).fetchall()
        if len(matches) > 1:
            raise InvalidInput("有多位同名人物，请先核对对象。")
        eid = matches[0][0] if matches else self.repo.create_entity(c, kind="person", name=new, now=now)
        c.execute("DELETE FROM ctx_fact_entities WHERE fact_id = ? AND entity_id = ?", (fact_id, names[0]["id"]))
        c.execute("INSERT OR IGNORE INTO ctx_fact_entities VALUES (?, ?)", (fact_id, eid))
        self.repo.log_edit(c, fact_id, p.name, "person_name", before, new, "", now)

    def confirm_fact(self, p: Principal, fact_id: int, *, action: str = "confirm", note: str = "",
                     statement: str | None = None, person_name: str | None = None) -> dict[str, Any]:
        if person_name is not None and not isinstance(person_name, str):
            raise InvalidInput("person_name 应为文本")
        if statement is not None and not isinstance(statement, str):
            raise InvalidInput("statement 应为文本")
        if action not in ("confirm", "reject"):
            raise InvalidInput("action 只能是 confirm 或 reject")
        if not self.can_confirm(p) and not has_scope(p, "review:manage"):
            raise PermissionDenied("确认事实需要 review:manage 或 admin 权限", "confirm_denied")
        row = self.repo.fact(int(fact_id))
        if row is None:
            raise NotFound()
        self._authorize_fact(p, row, "edit")
        if not self.can_confirm(p) and row["state"] not in ("proposed", "disputed"):
            raise PermissionDenied("审核权限仅可处理待确认的事实")
        if (p.bounded or not self.can_confirm(p)) and (
            person_name is not None or row["conflict_of"] or self._open_conflicts(row)
        ):
            raise PermissionDenied("关联冲突或人物需由本人处理")
        now = self._now()
        dirty_insights = False
        stmt_pair: tuple[str, str] | None = None
        with self.store._tx() as c:
            try:
                if action == "confirm":
                    row = c.execute("SELECT * FROM ctx_facts WHERE id = ?", (int(fact_id),)).fetchone()
                    if row is None or ((statement is not None or person_name is not None) and row["state"] not in ("proposed", "disputed")):
                        raise InvalidInput("这条建议已处理，请刷新。")
                    if statement is not None:
                        new = self._clean(statement, MAX_STATEMENT, "statement")
                        if new != row["statement"]:
                            from .propagation import extract_changed_pair

                            stmt_pair = extract_changed_pair(row["statement"], new)
                            self.repo.log_edit(c, int(fact_id), p.name, "statement", row["statement"], new, note, now)
                            self.repo.update_statement(c, int(fact_id), new)
                    if person_name is not None:
                        self._edit_person_link(c, p, int(fact_id), person_name, now)
                    self.repo.transition(c, int(fact_id), "confirmed", actor=p.name, now=now, can_confirm=True, note=note)
                    # 被它解决的冲突:同主题、同对象、仍待核对的旧事实 → 已替代
                    for other in (self._open_conflicts(row) if person_name is None else []):
                        self.repo.transition(c, int(other["id"]), "superseded", actor=p.name, now=now,
                                             can_confirm=True, note=f"被已确认的 #{fact_id} 替代")
                else:
                    self.repo.transition(c, int(fact_id), "retracted", actor=p.name, now=now, can_confirm=True,
                                         note=note or "驳回")
                    old = row["conflict_of"]
                    if old:
                        o = self.repo.fact(int(old))
                        others = [r for r in self.repo.q(
                            "SELECT id FROM ctx_facts WHERE conflict_of = ? AND state IN ('proposed','confirmed')"
                            " AND id != ?", (old, fact_id))]
                        if o is not None and o["state"] == "disputed" and not others:
                            self.repo.transition(c, int(old), "confirmed", actor=p.name, now=now, can_confirm=True,
                                                 note=f"#{fact_id} 被驳回,恢复")
                c.execute("DELETE FROM ctx_agent_fact_summaries WHERE fact_id = ?", (int(fact_id),))
                from .propagation import mark_insights_dirty_tx

                dirty_insights = mark_insights_dirty_tx(c, to_iso(now))
            except StateError as err:
                raise InvalidInput(str(err), err.code) from None
        if dirty_insights and self.wake_insights:
            self.wake_insights()
        cur = self.repo.fact(int(fact_id))
        assert cur is not None
        out: dict[str, Any] = {"fact_id": int(fact_id), "state": cur["state"]}
        if stmt_pair and self.can_confirm(p):
            from .propagation import preview_term_propagation

            preview = preview_term_propagation(
                self.store, self, p, old_term=stmt_pair[0], new_term=stmt_pair[1], exclude_fact_id=int(fact_id),
            )
            if preview["counts"]["total"] > 0:
                out["propagation"] = {"suggestions": [preview]}
        return out

    def _open_conflicts(self, row: sqlite3.Row) -> list[sqlite3.Row]:
        ids: dict[int, sqlite3.Row] = {}
        if row["conflict_of"]:
            r = self.repo.fact(int(row["conflict_of"]))
            if r is not None and r["state"] in ("disputed", "confirmed", "proposed"):
                ids[int(r["id"])] = r
        if row["supersedes"]:
            r = self.repo.fact(int(row["supersedes"]))
            if r is not None and r["state"] in ("disputed", "confirmed", "proposed"):
                ids[int(r["id"])] = r
        if row["topic_key"]:
            mine = set(self.repo.fact_entity_ids(int(row["id"])))
            for r in self.repo.q("SELECT * FROM ctx_facts WHERE topic_key = ? AND category = ? AND state = 'disputed'"
                                 " AND id != ?", (row["topic_key"], row["category"], row["id"])):
                if mine & set(self.repo.fact_entity_ids(int(r["id"]))) or not mine:
                    ids[int(r["id"])] = r
        ids.pop(int(row["id"]), None)
        return list(ids.values())

    def update_fact(
        self, p: Principal, fact_id: int, *, statement: str | None = None, state: str | None = None,
        due_at: str | None = None, sensitivity: str | None = None, reason: str = "",
        person_name: str | None = None,
    ) -> dict[str, Any]:
        if person_name is not None:
            self._require_admin(p)
            if not isinstance(person_name, str):
                raise InvalidInput("person_name 应为文本")
        row = self.repo.fact(int(fact_id))
        if row is None:
            raise NotFound()
        self._authorize_fact(p, row, "write")
        changing_sens = sensitivity is not None and sensitivity != row["sensitivity"]
        if changing_sens:
            if sensitivity not in SENSITIVITIES:
                raise InvalidInput(f"sensitivity 只能是 {list(SENSITIVITIES)}")
            if not has_scope(p, "sensitive:edit"):
                raise PermissionDenied(f"令牌 {p.name} 没有 sensitive:edit 权限", "sensitive_not_allowed")
        if row["sensitivity"] == "sensitive":
            self._authorize_fact(p, row, "edit")
        can_confirm = self.can_confirm(p)
        content_change = statement is not None or due_at is not None or person_name is not None
        if content_change and row["state"] == "confirmed" and not can_confirm:
            raise PermissionDenied("已确认的事实只有用户本人或 admin 令牌可以修改内容", "confirmed_readonly")
        now = self._now()
        dirty_insights = False
        stmt_pair: tuple[str, str] | None = None
        with self.store._tx() as c:
            if statement is not None:
                new = self._clean(statement, MAX_STATEMENT, "statement")
                if new != row["statement"]:
                    from .propagation import extract_changed_pair

                    stmt_pair = extract_changed_pair(row["statement"], new)
                self.repo.log_edit(c, int(fact_id), p.name, "statement", row["statement"], new, reason, now)
                self.repo.update_statement(c, int(fact_id), new)
            if due_at is not None:
                dt = self._time(due_at, "due_at") if due_at else None
                self.repo.log_edit(c, int(fact_id), p.name, "due_at", row["due_at"], to_iso(dt) if dt else None,
                                   reason, now)
                c.execute("UPDATE ctx_facts SET due_at = ? WHERE id = ?", (to_iso(dt) if dt else None, int(fact_id)))
            if person_name is not None:
                self._edit_person_link(c, p, int(fact_id), person_name, now)
            if changing_sens:
                self.repo.log_edit(c, int(fact_id), p.name, "sensitivity", row["sensitivity"], sensitivity, reason, now)
                c.execute("UPDATE ctx_facts SET sensitivity = ? WHERE id = ?", (sensitivity, int(fact_id)))
                c.execute("UPDATE ctx_changes SET sensitivity = ? WHERE fact_id = ?", (sensitivity, int(fact_id)))
            if state is not None:
                try:
                    self.repo.transition(c, int(fact_id), state, actor=p.name, now=now, can_confirm=can_confirm,
                                         note=reason)
                except StateError as err:
                    if err.code == "confirm_denied":
                        raise PermissionDenied(str(err), err.code) from None
                    raise InvalidInput(str(err), err.code) from None
            c.execute("UPDATE ctx_facts SET updated_at = ? WHERE id = ?", (to_iso(now), int(fact_id)))
            c.execute("DELETE FROM ctx_agent_fact_summaries WHERE fact_id = ?", (int(fact_id),))
            from .propagation import mark_insights_dirty_tx

            dirty_insights = mark_insights_dirty_tx(c, to_iso(now))
        self._index_pending()
        if dirty_insights and self.wake_insights:
            self.wake_insights()
        cur = self.repo.fact(int(fact_id))
        assert cur is not None
        out: dict[str, Any] = {"fact": self._hit(cur, self.visibility(p))}
        if stmt_pair and self.can_confirm(p):
            from .propagation import preview_term_propagation

            preview = preview_term_propagation(
                self.store, self, p, old_term=stmt_pair[0], new_term=stmt_pair[1], exclude_fact_id=int(fact_id),
            )
            if preview["counts"]["total"] > 0:
                out["propagation"] = {"suggestions": [preview]}
        return out

    def delete_fact(self, p: Principal, fact_id: int) -> dict[str, Any]:
        row = self.repo.fact(int(fact_id))
        if row is None:
            raise NotFound()
        self._authorize_fact(p, row, "edit")
        if not can_delete_source(p, row["owner_token"]):
            raise PermissionDenied("没有删除权限:需要 delete:own(仅自己上报的)或 admin + delete:any")
        mats = [int(r[0]) for r in self.repo.q("SELECT material_id FROM ctx_evidence WHERE fact_id = ?", (int(fact_id),))]
        with self.store._tx() as c:
            live = c.execute("SELECT * FROM ctx_facts WHERE id=?", (fact_id,)).fetchone()
            if live is None:
                raise NotFound()
            self._authorize_fact(p, live, "edit")
            private = c.execute("SELECT 1 FROM ctx_fact_privacy WHERE fact_id=?", (fact_id,)).fetchone()
            if private:
                c.execute("DELETE FROM ctx_changes WHERE fact_id=?", (fact_id,))
            self.repo.delete_fact(c, int(fact_id))
            c.execute(
                "INSERT INTO ctx_changes(fact_id, from_state, to_state, at, actor, note, category, sensitivity,"
                " fact_type, statement) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (int(fact_id), row["state"], "deleted", to_iso(self._now()), p.name, "deleted",
                 row["category"], row["sensitivity"], row["type"], "" if private else row["statement"]),
            )
            for m in mats:  # 不再被任何事实引用、且无需整理的材料一并清除
                left = c.execute("SELECT 1 FROM ctx_evidence WHERE material_id = ? LIMIT 1", (m,)).fetchone()
                if not left:
                    deleted_mat = c.execute(
                        "DELETE FROM ctx_materials WHERE id = ? AND organize_state != 'pending'", (m,)
                    ).rowcount
                    if deleted_mat:
                        c.execute("DELETE FROM ctx_vectors WHERE kind = 'user_input' AND ref_id = ?", (m,))
                        c.execute("DELETE FROM ctx_time_basis WHERE kind = 'material' AND ref_id = ?", (m,))
        return {"deleted": int(fact_id)}

    # ---- 实体管理(用户本人 / admin) ----

    def _require_admin(self, p: Principal) -> None:
        if not self.can_confirm(p):
            raise PermissionDenied("管理对象需要 admin 权限(或用户本人)")

    def list_entities(self, p: Principal, *, kind: str = "", text: str = "", limit: int = 100,
                      formal: bool = False) -> dict[str, Any]:
        vis = self._require_read(p)
        rows = self.repo.q("SELECT * FROM ctx_entities WHERE status = 'active' ORDER BY updated_at DESC LIMIT 500")
        qn = norm(text) if text else ""
        out = []
        for r in rows:
            if kind and r["kind"] != kind:
                continue
            eid = int(r["id"])
            aliases_rows = self.repo.aliases(eid) if qn else None
            if qn:
                matched = qn in r["norm_name"]
                if not matched and aliases_rows:
                    matched = any(a["confirmed"] and qn in norm(a["alias"]) for a in aliases_rows)
                if not matched and not vis.bounded:
                    try:
                        attrs = json.loads(r["attrs"] or "{}") if r["attrs"] else {}
                    except (TypeError, ValueError):
                        attrs = {}
                    note = str(attrs.get("note") or "").strip() if isinstance(attrs, dict) else ""
                    if note and qn in norm(note):
                        matched = True
                if not matched:
                    continue
            if not self.resolver._has_visible_or_no_facts(eid, vis):
                continue
            b = self.resolver.brief(r, vis, formal=formal)
            if formal and "last_fact" not in b:
                continue
            b["aliases_all"] = [{"alias": a["alias"], "confirmed": bool(a["confirmed"])}
                                for a in (aliases_rows if aliases_rows is not None else self.repo.aliases(eid))]
            out.append(b)
        return {"entities": out[: max(1, min(limit, 200))]}

    def confirm_alias(self, p: Principal, entity_id: int, alias: str) -> dict[str, Any]:
        self._require_admin(p)
        with self.store._tx() as c:
            entity = self.repo.entity(entity_id)
            if entity is None:
                raise NotFound()
            resolved_id = entity["id"]
            self.repo.add_alias(c, resolved_id, alias, origin="user", confirmed=True)
            c.execute("UPDATE ctx_entities SET confirmed = 1 WHERE id = ?", (resolved_id,))
        out: dict[str, Any] = {"entity_id": resolved_id, "alias": alias, "confirmed": True}
        if entity["kind"] == "person":
            from .propagation import is_safe_term, preview_term_propagation

            clean_alias = (alias or "").strip()
            canonical = str(entity["canonical_name"])
            if is_safe_term(clean_alias) and norm(clean_alias) != norm(canonical):
                preview = preview_term_propagation(self.store, self, p, old_term=clean_alias, new_term=canonical)
                if preview["counts"]["total"] > 0:
                    out["propagation"] = {"suggestions": [preview]}
        return out

    def update_entity(
        self, p: Principal, entity_id: int, *, name: str | None = None, attrs: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self._require_admin(p)
        now = self._now()
        prop_batch: dict[str, Any] | None = None
        old_person_name = ""
        new_person_name = ""
        queued_cal = False
        dirty_insights = False
        with self.store._tx() as c:
            e = self.repo.entity(entity_id)
            if e is None:
                raise NotFound()
            eid = int(e["id"])
            old_attrs = json.loads(e["attrs"] or "{}") if e["attrs"] else {}
            if not isinstance(old_attrs, dict):
                old_attrs = {}
            is_person = e["kind"] == "person"
            if name:
                nm = self._clean(name, MAX_NAME, "name")
                if e["kind"] == "project":
                    rename_project(c, self, e, nm, now)
                else:
                    old_name = str(e["canonical_name"])
                    c.execute("UPDATE ctx_entities SET canonical_name = ?, norm_name = ?, confirmed = 1, updated_at = ? WHERE id = ?",
                              (nm, norm(nm), to_iso(now), eid))
                    c.execute("DELETE FROM ctx_vectors WHERE kind = 'entity' AND ref_id = ?", (eid,))
                    if is_person and nm != old_name:
                        from .propagation import sync_person_rename_tx

                        old_person_name = old_name
                        new_person_name = nm
                        prop_batch = sync_person_rename_tx(
                            self.store, self.repo, c,
                            entity_id=eid, old_name=old_name, new_name=nm, actor=p.name, now=now,
                            can_edit_sensitive=has_scope(p, "sensitive:edit"),
                        )
                        dirty_insights = bool(prop_batch and prop_batch.get("batch_id"))
            if attrs is not None:
                merged = {**old_attrs, **attrs}
                confirm_flag = ""
                if is_person and "note" in attrs:
                    note_clean = str(attrs.get("note") or "").strip()
                    merged["note"] = note_clean
                    if note_clean:
                        merged["note_origin"] = "user"
                        confirm_flag = ", confirmed = 1"
                    else:
                        merged.pop("note_origin", None)
                c.execute(f"UPDATE ctx_entities SET attrs = ?, updated_at = ?{confirm_flag} WHERE id = ?",
                          (json.dumps(merged, ensure_ascii=False), to_iso(now), eid))
                if is_person:
                    from .propagation import enqueue_person_calibration_tx, mark_insights_dirty_tx

                    old_note = str(old_attrs.get("note") or "").strip()
                    new_note = str(merged.get("note") or "").strip()
                    if new_note != old_note:
                        if new_note:
                            enqueue_person_calibration_tx(c, eid, to_iso(now))
                            queued_cal = True
                        dirty_insights = mark_insights_dirty_tx(c, to_iso(now)) or dirty_insights
        if queued_cal and self.wake_organizer:
            self.wake_organizer()
        if dirty_insights and self.wake_insights:
            self.wake_insights()
        out: dict[str, Any] = {"entity_id": eid}
        propagation: dict[str, Any] = {}
        if prop_batch and prop_batch.get("batch_id"):
            propagation["batch"] = prop_batch
        if queued_cal:
            propagation["calibration_queued"] = True
        if old_person_name and new_person_name:
            from .propagation import is_safe_term, preview_term_propagation

            if is_safe_term(old_person_name):
                preview = preview_term_propagation(
                    self.store, self, p, old_term=old_person_name, new_term=new_person_name,
                )
                if preview["counts"]["total"] > 0:
                    propagation["suggestions"] = [preview]
        if propagation:
            out["propagation"] = propagation
        return out

    def merge_entities(self, p: Principal, keep: int, drop: int) -> dict[str, Any]:
        from .review import merge_project_entities

        self._require_admin(p)
        rows = self.repo.q("SELECT id, kind, canonical_name, attrs FROM ctx_entities WHERE id IN (?, ?)", (keep, drop))
        kinds = [row["kind"] for row in rows]
        propagation: dict[str, Any] | None = None
        note_changed = False
        dirty_insights = False
        drop_name = ""
        keep_name = ""
        if keep != drop and kinds == ["project", "project"]:
            merge_project_entities(self, p, int(keep), int(drop))
        else:
            row_by_id = {int(r["id"]): r for r in rows}
            keep_row = row_by_id.get(int(keep))
            drop_row = row_by_id.get(int(drop))
            is_person_merge = (
                keep != drop
                and keep_row is not None
                and drop_row is not None
                and keep_row["kind"] == "person"
                and drop_row["kind"] == "person"
            )
            now = self._now()
            try:
                with self.store._tx() as c:
                    self.repo.merge_entities(c, int(keep), int(drop), now)
                    if is_person_merge and keep_row is not None and drop_row is not None:
                        from .propagation import enqueue_person_calibration_tx, mark_insights_dirty_tx, sync_person_merge_tx

                        keep_name = str(keep_row["canonical_name"])
                        drop_name = str(drop_row["canonical_name"])
                        drop_attrs = json.loads(drop_row["attrs"] or "{}") if drop_row["attrs"] else {}
                        drop_note = str(drop_attrs.get("note") or "").strip() if isinstance(drop_attrs, dict) else ""
                        batch, note_changed = sync_person_merge_tx(
                            self.store, self.repo, c,
                            keep_id=int(keep), keep_name=keep_name, drop_name=drop_name,
                            drop_note=drop_note, actor=p.name, now=now,
                            can_edit_sensitive=has_scope(p, "sensitive:edit"),
                        )
                        if note_changed:
                            enqueue_person_calibration_tx(c, int(keep), to_iso(now))
                            dirty_insights = mark_insights_dirty_tx(c, to_iso(now)) or bool(batch.get("batch_id"))
                        elif batch.get("batch_id"):
                            dirty_insights = True
                        if batch.get("batch_id") or note_changed:
                            propagation = {}
                            if batch.get("batch_id"):
                                propagation["batch"] = batch
                            if note_changed:
                                propagation["calibration_queued"] = True
            except ValueError as err:
                raise InvalidInput(str(err)) from None
            if note_changed and self.wake_organizer:
                self.wake_organizer()
            if dirty_insights and self.wake_insights:
                self.wake_insights()
            if is_person_merge and drop_name and keep_name:
                from .propagation import is_safe_term, preview_term_propagation

                if is_safe_term(drop_name):
                    preview = preview_term_propagation(self.store, self, p, old_term=drop_name, new_term=keep_name)
                    if preview["counts"]["total"] > 0:
                        propagation = {**(propagation or {}), "suggestions": [preview]}
        out: dict[str, Any] = {"kept": int(keep), "merged": int(drop)}
        if propagation:
            out["propagation"] = propagation
        return out

    def duplicate_suspects(self, p: Principal) -> dict[str, Any]:
        """疑似重复的实体对(只提示,合并必须由用户确认)。"""
        self._require_admin(p)
        from .resolver import _jaccard

        rows = self.repo.q("SELECT id, kind, canonical_name, norm_name FROM ctx_entities WHERE status='active'")
        pairs = []
        for i, a in enumerate(rows):
            for b in rows[i + 1 :]:
                if a["kind"] != b["kind"]:
                    continue
                if a["norm_name"] in b["norm_name"] or b["norm_name"] in a["norm_name"] or _jaccard(
                        a["norm_name"], b["norm_name"]) >= 0.6:
                    pairs.append({"a": {"id": a["id"], "name": a["canonical_name"]},
                                  "b": {"id": b["id"], "name": b["canonical_name"]}})
        return {"pairs": pairs[:50]}

    # ---- 观测 ----

    def _metric(
        self, tool: str, p: Principal, resolution: str, hits: int, payload: dict[str, Any], t0: float, degraded: str,
        gap: str, scope: Any,
    ) -> int:
        try:
            size = len(json.dumps(payload, ensure_ascii=False).encode())
            ms = (_time.perf_counter() - t0) * 1000
            with self.store._tx() as c:
                cur = c.execute(
                    "INSERT INTO ctx_metrics(at, tool, token_name, resolution, hits, bytes, elapsed_ms, degraded, gap,"
                    " scope) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (to_iso(self._now()), tool, p.name, resolution, hits, size, ms, degraded, gap,
                     json.dumps(scope, ensure_ascii=False)[:500]),
                )
            return int(cur.lastrowid or 0)
        except sqlite3.Error:
            return 0

    def mark_feedback(self, p: Principal, query_id: int, verdict: str) -> dict[str, Any]:
        self._require_read(p)
        if verdict not in ("hit", "miss", "wrong_entity", "stale"):
            raise InvalidInput("verdict 只能是 hit / miss / wrong_entity / stale")
        with self.store._tx() as c:
            cur = c.execute("UPDATE ctx_metrics SET feedback = ? WHERE id = ?", (verdict, int(query_id)))
            if cur.rowcount == 0:
                raise NotFound("没有这次查询记录")
        return {"query_id": int(query_id), "feedback": verdict}

    def metrics_summary(self, p: Principal, days: int = 7) -> dict[str, Any]:
        self._require_admin(p)
        since = to_iso(self._now() - timedelta(days=max(1, days)))
        rows = self.repo.q("SELECT * FROM ctx_metrics WHERE at >= ? ORDER BY id", (since,))

        def pct(vals: list[float], q: float) -> float:
            if not vals:
                return 0.0
            s = sorted(vals)
            return round(s[min(len(s) - 1, int(q * len(s)))], 2)

        tools: dict[str, Any] = {}
        for r in rows:
            t = tools.setdefault(r["tool"], {"count": 0, "ms": [], "bytes": [], "resolution": {}, "degraded": 0,
                                              "gaps": {}, "feedback": {}})
            t["count"] += 1
            t["ms"].append(r["elapsed_ms"])
            t["bytes"].append(r["bytes"])
            if r["resolution"]:
                t["resolution"][r["resolution"]] = t["resolution"].get(r["resolution"], 0) + 1
            if r["degraded"]:
                t["degraded"] += 1
            for g in filter(None, r["gap"].split(",")):
                t["gaps"][g] = t["gaps"].get(g, 0) + 1
            if r["feedback"]:
                t["feedback"][r["feedback"]] = t["feedback"].get(r["feedback"], 0) + 1
        for t in tools.values():
            ms, by = t.pop("ms"), t.pop("bytes")
            t["latency_ms"] = {"p50": pct(ms, 0.5), "p95": pct(ms, 0.95)}
            t["bytes"] = {"p50": pct(by, 0.5), "p95": pct(by, 0.95)}
        dup_row = self.repo.one("SELECT value FROM ctx_state WHERE key = 'dup_change_fetches'")
        recent_rows = self.repo.q("SELECT * FROM ctx_metrics ORDER BY id DESC LIMIT 30")
        recent = [
            {
                "id": int(r["id"]),
                "at": self._ts(r["at"]),
                "tool": r["tool"],
                "token_name": r["token_name"],
                "resolution": r["resolution"],
                "hits": int(r["hits"]),
                "bytes": int(r["bytes"]),
                "elapsed_ms": round(float(r["elapsed_ms"]), 2),
                "degraded": r["degraded"],
                "gap": r["gap"],
                "scope": r["scope"],
                "feedback": r["feedback"],
            }
            for r in recent_rows
        ]
        return {
            "since": self._ts(since),
            "tools": tools,
            "duplicate_change_fetches": int(dup_row[0]) if dup_row else 0,
            "recent": recent,
        }


FACT_TYPES_WORK = tuple(t for t, c in FACT_TYPE_CATEGORY.items() if c == "work")
