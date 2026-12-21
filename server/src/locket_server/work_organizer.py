"""跨客户端工作项目整理器:按严格事件时间生成项目现状摘要、标记冲突决定、发现重复项目合并建议。

重要原则:
- 永远按 (occurred_at ASC, id ASC) 理解工作进展,后发生的覆盖早发生的,无论入库 (ingested_at) 先后。
- 合并建议只写入 project_merge_suggestions 待用户确认,绝不自动合并项目。
- 未配置 LLM 或调用失败时静默降级,绝不丢失已入库的工作进展。
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, tzinfo
from typing import Any

from .llm import ChatClient, LLMError
from .llm_queue import TaskControl
from .store import Store
from .summarize import parse_json_object
from .timeutil import from_iso

log = logging.getLogger(__name__)

MERGE_SUGGEST_JOB = "work_merge_suggest"
MIN_MERGE_CONFIDENCE = 0.65

PROJECT_ORGANIZE_PROMPT = """你是 Locket 的跨客户端工作项目整理助手。
下面给出一个工作项目、它当前重放出的状态与有效决定,以及按「真实发生时间 occurred_at 升序」排列的工作进展事件流。

只输出一个 JSON 对象,不要输出其他文字:
{"current_summary": "2 到 4 句话概括项目最新现状", "conflicts": [{"decision_key": "发生冲突的决定 key", "reason": "简短说明冲突原因"}]}

严格要求:
1. 时间线严格以 occurred_at 为准:更晚 occurred_at 的进展与决定覆盖更早 occurred_at 的状态,无论服务端入库时间 ingested_at 先后、也无论是否标为补录(backfill)。
2. current_summary 用 2 到 4 句话说明项目当前目标、所处阶段、已完成的关键内容、仍在阻塞的问题与下一步;使用材料中的主要语言,只写有依据的内容。
3. conflicts 仅在现有活跃决定(decisions)之间存在明显未解决的语义矛盾时才列出(如不同客户端在相近时间做出了互相冲突的技术选型而未互相替代),没有冲突则输出空列表 []。"""

MERGE_SUGGEST_PROMPT = """你是 Locket 的项目去重助手。下面是用户的活跃工作项目列表(包含 id、name、slug、repo_fingerprint、workspace_paths、goal、current_summary)。
不同 AI 客户端上报同一个项目时,有时一个带了 Git 仓库指纹(repo_fingerprint),另一个没有带仓库信息只写了项目名或别名,导致被拆成了两个项目。

请找出极可能是同一个项目的重复项目对,只输出一个 JSON 对象,不要输出其他文字:
{"suggestions": [{"source_id": 1, "target_id": 2, "confidence": 0.85, "reason": "判断为同一项目的依据"}]}

要求:
1. 仅在具体交付物与工作历史能互相印证，或有相同完整仓库地址等明确依据时建议合并。仅名称、缩写、技术或目标相似时不建议合并。
2. confidence 为 0 到 1 的浮点数;没有把握的不要输出。
3. source_id 与 target_id 必须是输入中存在的不同项目 id;不要编造 id。没有重复时输出 {"suggestions": []}。"""


class WorkOrganizer:
    """定时或手动整理工作项目摘要与合并建议。"""

    def __init__(self, store: Store, chat: ChatClient | None, tz: tzinfo) -> None:
        self.project_guidance = ""
        self.store = store
        self.chat = chat
        self.tz = tz
        self.lock = threading.Lock()

    def tick(self, now: datetime, *, control: TaskControl | None = None) -> dict[str, int | None | bool]:
        """后台定时任务入口:非阻塞拿锁,避免与手动整理重叠。"""
        if not self.lock.acquire(blocking=False):
            return {"organized": None, "suggestions": None, "busy": True}
        try:
            if control is not None:
                control.checkpoint()
            organized = self.organize_projects(now, control=control)
            if control is not None:
                control.checkpoint()
            suggestions = self.suggest_project_merges(now)
            return {"organized": organized, "suggestions": suggestions}
        finally:
            self.lock.release()

    def organize_now(self, now: datetime, *, control: TaskControl | None = None) -> dict[str, int | None]:
        """手动立即整理:整理待整理项目并强制重新检查合并建议。"""
        with self.lock:
            if control is not None:
                control.checkpoint()
            organized = self.organize_projects(now, control=control)
            if control is not None:
                control.checkpoint()
            suggestions = self.suggest_project_merges(now, force=True)
            return {"organized": organized, "suggestions_created": suggestions}

    def organize_projects(self, now: datetime, *, control: TaskControl | None = None) -> int | None:
        """为 needs_organize=1 的项目生成按事件时间线理解的现状摘要并标记冲突决定。"""
        if self.chat is None:
            return None
        projects = self.store.projects_needing_organize(limit=10)
        if not projects:
            return 0
        organized = 0
        for p_idx, proj in enumerate(projects, 1):
            if control is not None:
                control.checkpoint()
                control.set_progress(f"正在整理项目 {p_idx}/{len(projects)}")
            updates = self.store.list_project_updates(proj["id"], limit=30, newest_first=False)
            if not updates:
                self.store.save_project_organization(
                    proj["id"],
                    current_summary="",
                    decisions=proj.get("decisions") or [],
                    organized_at=now,
                )
                organized += 1
                continue
            chat = self.chat
            if chat is None:
                return None if organized == 0 else organized
            try:
                reply = chat.chat([
                    {"role": "system", "content": PROJECT_ORGANIZE_PROMPT + self.project_guidance},
                    {"role": "user", "content": self._format_project_input(proj, updates)},
                ])
            except LLMError as err:
                log.warning("整理工作项目 #%s 失败,下轮重试: %s", proj["id"], err)
                return None if organized == 0 else organized

            raw = (reply.content or "").strip()
            data = parse_json_object(raw) if raw else None
            if data is not None:
                current_summary = str(data.get("current_summary") or "").strip()
                raw_conflicts = data.get("conflicts")
            else:
                current_summary = raw[:2000]
                raw_conflicts = None

            decisions = _apply_decision_conflicts(proj.get("decisions") or [], raw_conflicts)
            self.store.save_project_organization(
                proj["id"],
                current_summary=current_summary or None,
                decisions=decisions,
                organized_at=now,
            )
            organized += 1
        return organized

    def suggest_project_merges(self, now: datetime, *, force: bool = False) -> int:
        """基于活跃项目卡片让 LLM 发现可能的重复项目并写入合并建议表(绝不自动合并)。"""
        if self.chat is None:
            return 0
        projects = self.store.list_projects(status="active", limit=50)
        if len(projects) < 2:
            return 0
        max_updated = max((str(p.get("updated_at") or "") for p in projects), default="")
        if not force:
            job = self.store.get_job(MERGE_SUGGEST_JOB)
            if job and job.cursor and max_updated and job.cursor >= max_updated:
                return 0

        cards = [
            {
                "id": p["id"],
                "name": p["name"],
                "slug": p["slug"],
                "repo_fingerprint": p["repo_fingerprint"],
                "workspace_paths": p["workspace_paths"],
                "goal": p["goal"],
                "current_summary": p["current_summary"],
            }
            for p in projects
        ]
        chat = self.chat
        if chat is None:
            return 0
        try:
            reply = chat.chat([
                {"role": "system", "content": MERGE_SUGGEST_PROMPT + self.project_guidance},
                {"role": "user", "content": json.dumps({"projects": cards}, ensure_ascii=False)},
            ])
        except LLMError as err:
            log.warning("生成项目合并建议失败,下轮重试: %s", err)
            return 0

        raw = (reply.content or "").strip()
        data = parse_json_object(raw) if raw else None
        suggestions = data.get("suggestions") if isinstance(data, dict) else None
        valid_ids = {int(p["id"]) for p in projects}
        created = 0
        if isinstance(suggestions, list):
            for item in suggestions:
                if not isinstance(item, dict):
                    continue
                src_id = _as_int(item.get("source_id"))
                dst_id = _as_int(item.get("target_id"))
                conf = _as_float(item.get("confidence"))
                reason = str(item.get("reason") or "").strip()
                if (
                    src_id is None
                    or dst_id is None
                    or src_id == dst_id
                    or src_id not in valid_ids
                    or dst_id not in valid_ids
                    or conf is None
                    or conf < MIN_MERGE_CONFIDENCE
                    or not reason
                ):
                    continue
                if self.store.save_merge_suggestion(src_id, dst_id, min(1.0, conf), reason, at=now):
                    created += 1
        self.store.set_job(MERGE_SUGGEST_JOB, now, max_updated)
        return created

    def _format_project_input(self, proj: dict[str, Any], updates: list[dict[str, Any]]) -> str:
        lines = [
            f"项目: {proj['name']} (id={proj['id']}, slug={proj['slug']}, status={proj['status']})",
            f"仓库: {proj['repo_fingerprint'] or '(无)'}",
            f"目标: {proj['goal'] or '(未设)'}",
            f"当前阶段(按事件时间重放): {proj['stage'] or '(未设)'}",
            f"恢复位置: {proj['where_to_resume'] or '(无)'}",
        ]
        decisions = proj.get("decisions") or []
        if decisions:
            lines.append("当前重放出的决定:")
            for dec in decisions:
                lines.append(
                    f"- key={dec.get('key')} status={dec.get('status')} source={dec.get('source')} "
                    f"valid_from={self._fmt_ts(dec.get('valid_from'))}: {dec.get('text')}"
                )
        if proj.get("blockers"):
            lines.append("当前阻塞: " + "; ".join(str(b) for b in proj["blockers"]))
        if proj.get("next_steps"):
            lines.append("当前下一步: " + "; ".join(str(n) for n in proj["next_steps"]))

        lines.append("\n按 occurred_at 升序排列的工作进展事件:")
        for upd in updates:
            occ = self._fmt_ts(upd.get("occurred_at"))
            ing = self._fmt_ts(upd.get("ingested_at"))
            backfill = " [补录]" if upd.get("is_backfill") else ""
            header = f"- occurred_at={occ} (ingested_at={ing}{backfill}) source={upd.get('source_name')}"
            if upd.get("stage"):
                header += f" stage={upd['stage']}"
            lines.append(header)
            if upd.get("title"):
                lines.append(f"  标题: {upd['title']}")
            lines.append(f"  摘要: {upd['summary']}")
            if upd.get("decisions"):
                dec_txt = "; ".join(
                    f"[{d.get('key') or '-'}] {d.get('text')}" for d in upd["decisions"] if isinstance(d, dict)
                )
                if dec_txt:
                    lines.append(f"  决定: {dec_txt}")
            if upd.get("completed"):
                lines.append("  已完成: " + "; ".join(upd["completed"]))
            if upd.get("blockers"):
                lines.append("  阻塞: " + "; ".join(upd["blockers"]))
            if upd.get("resolved_blockers"):
                lines.append("  已解决阻塞: " + "; ".join(upd["resolved_blockers"]))
            if upd.get("next_steps"):
                lines.append("  下一步: " + "; ".join(upd["next_steps"]))
        return "\n".join(lines)

    def _fmt_ts(self, iso: str | None) -> str:
        if not iso:
            return ""
        try:
            return from_iso(iso).astimezone(self.tz).isoformat(timespec="seconds")
        except ValueError:
            return iso


def _apply_decision_conflicts(
    decisions: list[dict[str, Any]], raw_conflicts: Any,
) -> list[dict[str, Any]] | None:
    if not isinstance(raw_conflicts, list) or not decisions:
        return None
    conflict_map: dict[str, str] = {}
    for item in raw_conflicts:
        if not isinstance(item, dict):
            continue
        key = str(item.get("decision_key") or "").strip()
        if key:
            conflict_map[key] = str(item.get("reason") or "").strip()[:300]
    if not conflict_map:
        return None

    low_map = {k.casefold(): (k, v) for k, v in conflict_map.items()}
    changed = False
    updated: list[dict[str, Any]] = []
    for dec in decisions:
        copy = dict(dec)
        dkey = str(copy.get("key") or "").strip()
        reason: str | None = None
        if dkey in conflict_map:
            reason = conflict_map[dkey]
        elif dkey.casefold() in low_map:
            reason = low_map[dkey.casefold()][1]
        if reason is not None and copy.get("status") in {"active", "conflict"}:
            copy["status"] = "conflict"
            if reason:
                copy["conflict_reason"] = reason
            changed = True
        updated.append(copy)
    return updated if changed else None


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if 0.0 <= num <= 1.0 else None
