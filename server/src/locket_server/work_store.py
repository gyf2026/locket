"""跨客户端共享项目、工作进展、结构化画像与同步策略的存储辅助与状态机。

严格事件时间管理原则：
- 所有工作进展同时记录 occurred_at（真实发生时间）与 ingested_at（服务端入库时间）。
- 项目当前状态（目标、阶段、有效决定、阻塞、下一步、最后活跃客户端）永远按
  (occurred_at ASC, id ASC) 从事件流重算，确保后上传的历史补录不会覆盖更新的工作状态。
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlparse

from .context_rules import DEFAULT_MCP_RULES, DEFAULT_MCP_VERSION
from .permissions import INFO_CATEGORIES, expand_scopes
from .timeutil import utcnow

PROFILE_FACT_CATEGORIES = ("identity", "preference", "workflow", "tech_stack", "constraint", "goal")
PROJECT_STATUSES = ("active", "paused", "done", "archived")
REPORT_KINDS = ("checkpoint", "turn", "digest", "handoff")
SYNC_STATES = ("unconfigured", "awaiting_client", "active", "error")
DEFAULT_HISTORY_BACKFILL_DAYS = 30
MAX_HISTORY_BACKFILL_DAYS = 3650
INSTRUCTIONS_VERSION = 6

LOCAL_HISTORY_GUIDANCE = {
    "zh": "仅检查当前客户端已打开或记录且获授权的工作区与会话，包括其他盘符上的这些工作区。"
          "先按客户端状态排除用户已归档或删除的会话，不从其原文、摘要或缓存提取任何事项。排除的会话不算历史缺口。"
          "按 instructions 核对可用的授权会话材料，Git 只看 git log --no-patch 提交标题与时间。"
          "用 report 提交非涉密记录，轮次用 occurred_at，结构化事项用 event_at，沿用已有 topic_key。时间未知时勿编造。",
    "en": "Review only authorized workspaces and sessions opened or recorded by this client, including its workspaces on other drives. "
          "First exclude sessions the user archived or deleted in the client. Skip their transcripts, summaries and caches for all items. "
          "Excluded sessions do not count as gaps. Check authorized chat evidence per instructions. Limit Git to commit titles and times from git log --no-patch. "
          "Use report for non-sensitive records. Use occurred_at for turns and event_at for items when known. Reuse existing topic_key values.",
}

REPORTING_RULES_VERSION = DEFAULT_MCP_VERSION
REPORTING_GUIDANCE = DEFAULT_MCP_RULES["guidance"]
PROJECT_REPORTING_GUIDANCE = DEFAULT_MCP_RULES["project"]

V11_TABLES_SQL = """CREATE TABLE IF NOT EXISTS work_projects (
    id INTEGER PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    repo_fingerprint TEXT NOT NULL DEFAULT '',
    workspace_paths_json TEXT NOT NULL DEFAULT '[]',
    aliases_json TEXT NOT NULL DEFAULT '[]',
    goal TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused', 'done', 'archived')),
    stage TEXT NOT NULL DEFAULT '',
    current_summary TEXT NOT NULL DEFAULT '',
    where_to_resume TEXT NOT NULL DEFAULT '',
    decisions_json TEXT NOT NULL DEFAULT '[]',
    completed_json TEXT NOT NULL DEFAULT '[]',
    blockers_json TEXT NOT NULL DEFAULT '[]',
    next_steps_json TEXT NOT NULL DEFAULT '[]',
    owner_overrides_json TEXT NOT NULL DEFAULT '{}',
    last_client TEXT NOT NULL DEFAULT '',
    last_occurred_at TEXT,
    needs_organize INTEGER NOT NULL DEFAULT 0,
    organized_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS work_projects_repo ON work_projects(repo_fingerprint);
CREATE INDEX IF NOT EXISTS work_projects_status ON work_projects(status, last_occurred_at);

CREATE TABLE IF NOT EXISTS work_updates (
    id INTEGER PRIMARY KEY,
    project_id INTEGER REFERENCES work_projects(id) ON DELETE SET NULL,
    origin_project_id INTEGER REFERENCES work_projects(id) ON DELETE SET NULL,
    source_name TEXT NOT NULL,
    client_type TEXT NOT NULL DEFAULT '',
    event_id TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    turn_id TEXT NOT NULL DEFAULT '',
    report_kind TEXT NOT NULL DEFAULT 'checkpoint' CHECK (report_kind IN ('checkpoint', 'turn', 'digest', 'handoff')),
    content_hash TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT '',
    goal TEXT NOT NULL DEFAULT '',
    decisions_json TEXT NOT NULL DEFAULT '[]',
    completed_json TEXT NOT NULL DEFAULT '[]',
    blockers_json TEXT NOT NULL DEFAULT '[]',
    resolved_blockers_json TEXT NOT NULL DEFAULT '[]',
    next_steps_json TEXT,
    where_text TEXT NOT NULL DEFAULT '',
    occurred_at TEXT NOT NULL,
    occurred_at_source TEXT NOT NULL DEFAULT 'client' CHECK (occurred_at_source IN ('client', 'ingested_fallback')),
    ingested_at TEXT NOT NULL,
    is_backfill INTEGER NOT NULL DEFAULT 0,
    memory_id INTEGER REFERENCES memories(id) ON DELETE SET NULL,
    merged_sources_json TEXT NOT NULL DEFAULT '[]',
    organized_at TEXT
);
CREATE INDEX IF NOT EXISTS work_updates_project_time ON work_updates(project_id, occurred_at, id);
CREATE INDEX IF NOT EXISTS work_updates_ingested ON work_updates(ingested_at);
CREATE INDEX IF NOT EXISTS work_updates_memory ON work_updates(memory_id) WHERE memory_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS work_updates_event ON work_updates(source_name, event_id);
CREATE INDEX IF NOT EXISTS work_updates_turn ON work_updates(project_id, session_id, turn_id);
CREATE INDEX IF NOT EXISTS work_updates_hash ON work_updates(project_id, content_hash, occurred_at);

CREATE TABLE IF NOT EXISTS user_profile_facts (
    id INTEGER PRIMARY KEY,
    category TEXT NOT NULL CHECK (category IN ('identity', 'preference', 'workflow', 'tech_stack', 'constraint', 'goal')),
    fact_key TEXT NOT NULL DEFAULT '',
    statement TEXT NOT NULL,
    normalized_statement TEXT NOT NULL,
    scope_project_id INTEGER REFERENCES work_projects(id) ON DELETE SET NULL,
    origin_project_id INTEGER REFERENCES work_projects(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'superseded', 'conflict', 'archived')),
    confidence REAL NOT NULL DEFAULT 0.8,
    source_name TEXT NOT NULL,
    evidence_sources_json TEXT NOT NULL DEFAULT '[]',
    supersedes_id INTEGER REFERENCES user_profile_facts(id) ON DELETE SET NULL,
    verified_by_owner INTEGER NOT NULL DEFAULT 0,
    observed_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS profile_facts_lookup ON user_profile_facts(status, category, scope_project_id);
CREATE INDEX IF NOT EXISTS profile_facts_key ON user_profile_facts(fact_key, scope_project_id, status);

CREATE TABLE IF NOT EXISTS profile_observations (
    id INTEGER PRIMARY KEY,
    source_name TEXT NOT NULL,
    project_id INTEGER REFERENCES work_projects(id) ON DELETE CASCADE,
    input_json TEXT NOT NULL,
    received_at TEXT NOT NULL,
    reviewed_at TEXT
);
CREATE INDEX IF NOT EXISTS profile_observations_received ON profile_observations(received_at DESC);

CREATE TABLE IF NOT EXISTS agent_sync_configs (
    token_name TEXT PRIMARY KEY,
    sync_on_turn INTEGER NOT NULL DEFAULT 0,
    sync_scheduled INTEGER NOT NULL DEFAULT 0,
    schedule_times_json TEXT NOT NULL DEFAULT '["12:00", "18:00"]',
    sync_profile_auto INTEGER NOT NULL DEFAULT 0,
    custom_prompt_zh TEXT,
    custom_prompt_en TEXT,
    client_sync_state TEXT NOT NULL DEFAULT 'unconfigured' CHECK (client_sync_state IN ('unconfigured', 'awaiting_client', 'active', 'error')),
    schedule_confirmed_at TEXT,
    last_report_at TEXT,
    last_sync_cursor TEXT NOT NULL DEFAULT '',
    last_sync_note TEXT NOT NULL DEFAULT '',
    last_seen_policy_version TEXT NOT NULL DEFAULT '',
    applied_schedule_times_json TEXT,
    applied_sync_scheduled INTEGER,
    initial_sync_completed_at TEXT,
    initial_sync_scopes_json TEXT,
    initial_history_backfill_completed_at TEXT,
    history_backfill_days INTEGER NOT NULL DEFAULT 30,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS project_merge_suggestions (
    id INTEGER PRIMARY KEY,
    source_project_id INTEGER NOT NULL REFERENCES work_projects(id) ON DELETE CASCADE,
    target_project_id INTEGER NOT NULL REFERENCES work_projects(id) ON DELETE CASCADE,
    confidence REAL NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'dismissed')),
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    UNIQUE(source_project_id, target_project_id)
);
"""


JOURNAL_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS project_merges (
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES work_projects(id),
    target_id INTEGER NOT NULL REFERENCES work_projects(id),
    source_name TEXT NOT NULL,
    target_name TEXT NOT NULL,
    merged_at TEXT NOT NULL,
    undone_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS project_merges_active_source ON project_merges(source_id) WHERE undone_at IS NULL;
CREATE TABLE IF NOT EXISTS commitment_reviews (
    memory_id INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    category TEXT NOT NULL,
    item_key TEXT NOT NULL,
    evidence_id INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    status TEXT NOT NULL CHECK(status IN ('completed', 'superseded')),
    PRIMARY KEY(memory_id, category, item_key)
);
"""

def infer_work_device(source: str = "", client: str = "", path: str = "") -> str:
    """Return an OS family when the report identifies one."""
    if _WIN_DRIVE_PATH_RE.match(path) or path.startswith("\\\\"):
        return "Windows"
    if path.startswith("/Users/"):
        return "macOS"
    for pattern, label in (
        (r"\b(?:windows|win(?:10|11)?)\b", "Windows"),
        (r"\b(?:mac|macos|darwin|osx)\b", "macOS"),
        (r"\b(?:linux|ubuntu|debian|fedora)\b", "Linux"),
    ):
        if re.search(pattern, f"{source} {client}", re.IGNORECASE):
            return label
    if path.startswith("/home/"):
        return "Linux"
    return ""


_DEFAULT_GIT_PORTS = {80, 443, 22}
_WIN_DRIVE_PATH_RE = re.compile(r"^[A-Za-z]:[/\\]")
_PROSE_PUNCT_RE = re.compile(r"[。，；！？\n\r]")


def normalize_repo_fingerprint(repo: str) -> str:
    """把 git@github.com:User/Repo.git / https://user:pass@github.com:443/User/Repo 等规范化为 host/user/repo。"""
    raw = (repo or "").strip()
    if not raw:
        return ""
    scp = re.match(r"^(?:[^@/\s]+@)?([^:/\s]+):(.+)$", raw)
    if scp and "://" not in raw:
        host, path = scp.group(1), scp.group(2)
    elif "://" in raw:
        parsed = urlparse(raw)
        host = parsed.hostname or ""
        try:
            port = parsed.port
        except ValueError:
            port = None
        if port and port not in _DEFAULT_GIT_PORTS:
            host = f"{host}:{port}"
        path = parsed.path or ""
    else:
        parts = raw.strip("/").split("/", 1)
        host, path = parts[0], parts[1] if len(parts) > 1 else ""
    host = host.strip().lower()
    path = path.strip().strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    path = path.strip("/").lower()
    if not host and not path:
        return ""
    return f"{host}/{path}".strip("/")


def is_workspace_path(path: str) -> bool:
    """校验 path 是否为合法的工作区路径（Unix 绝对路径、~ 路径或 Windows 盘符路径），拒绝自然语言或 URL。"""
    raw = (path or "").strip()
    if not raw or len(raw) > 500:
        return False
    if "://" in raw or _PROSE_PUNCT_RE.search(raw):
        return False
    return (
        raw.startswith("/")
        or raw.startswith("~/")
        or raw.startswith("~\\")
        or bool(_WIN_DRIVE_PATH_RE.match(raw))
    )


def normalize_workspace_path(path: str) -> str:
    raw = (path or "").strip().replace("\\", "/")
    if not raw:
        return ""
    if len(raw) > 1:
        raw = raw.rstrip("/")
    return raw


def summaries_are_similar(a: str, b: str) -> bool:
    """用于 turn 同步与 digest 补漏之间的近义摘要软去重。"""
    na = normalize_statement(a)
    nb = normalize_statement(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
    if len(shorter) >= 12 and shorter in longer and (len(shorter) / len(longer)) >= 0.72:
        return True
    return len(shorter) >= 12 and difflib.SequenceMatcher(None, na, nb).ratio() >= 0.82


def slugify_project(name: str, repo_fp: str = "") -> str:
    candidate = (name or "").strip().lower()
    if not candidate and repo_fp:
        candidate = repo_fp.rsplit("/", 1)[-1]
    slug = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", candidate, flags=re.UNICODE).strip("-_")
    slug = re.sub(r"-{2,}", "-", slug)
    return slug[:60] or "project"


def normalize_statement(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).casefold()


def normalize_decisions_input(decisions: Iterable[Any] | None) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for item in decisions or ():
        if isinstance(item, str):
            txt = item.strip()
            if txt:
                out.append({"key": "", "text": txt, "supersedes": ""})
        elif isinstance(item, dict):
            txt = str(item.get("text") or "").strip()
            if txt:
                out.append({
                    "key": str(item.get("key") or "").strip()[:80],
                    "text": txt[:500],
                    "supersedes": str(item.get("supersedes") or "").strip()[:300],
                })
    return out


def compute_update_hash(
    title: str,
    summary: str,
    decisions: list[dict[str, str]],
    completed: list[str],
    next_steps: list[str] | None,
) -> str:
    payload = {
        "title": normalize_statement(title),
        "summary": normalize_statement(summary),
        "decisions": sorted(normalize_statement(d["text"]) for d in decisions),
        "completed": sorted(normalize_statement(c) for c in completed),
        "next_steps": [normalize_statement(n) for n in (next_steps or ())],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _dedup_text_list(existing: list[str], additions: Iterable[str], *, cap: int = 30) -> list[str]:
    seen = {normalize_statement(x): i for i, x in enumerate(existing)}
    out = list(existing)
    for raw in additions:
        clean = str(raw).strip()
        if not clean:
            continue
        norm = normalize_statement(clean)
        if norm in seen:
            out[seen[norm]] = clean
        else:
            seen[norm] = len(out)
            out.append(clean)
    return out[-cap:] if cap > 0 else out


def _matches_blocker(blocker: str, resolved: str) -> bool:
    b_norm = normalize_statement(blocker)
    r_norm = normalize_statement(resolved)
    if not r_norm:
        return False
    if b_norm == r_norm:
        return True
    return len(r_norm) >= 3 and (r_norm in b_norm or b_norm in r_norm)


def replay_project_updates(
    updates: list[dict[str, Any]],
    owner_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按严格事件时间 (occurred_at ASC, id ASC) 重放进展，计算项目当前态。"""
    goal = ""
    goal_at = ""
    stage = ""
    stage_at = ""
    where_to_resume = ""
    where_at = ""
    next_steps: list[str] = []
    next_at = ""
    completed: list[str] = []
    blockers: list[str] = []
    decisions: list[dict[str, Any]] = []
    last_client = ""
    last_occurred_at: str | None = None

    for upd in updates:
        occ = upd["occurred_at"]
        src = upd["source_name"]
        last_client = src
        last_occurred_at = occ

        if upd.get("goal"):
            goal = upd["goal"]
            goal_at = occ
        if upd.get("stage"):
            stage = upd["stage"]
            stage_at = occ
        where_val = upd.get("where") if upd.get("where") is not None else upd.get("where_text")
        if where_val:
            where_to_resume = where_val
            where_at = occ
        if upd.get("next_steps") is not None:
            next_steps = list(upd["next_steps"])
            next_at = occ
        if upd.get("completed"):
            completed = _dedup_text_list(completed, upd["completed"], cap=30)
        if upd.get("resolved_blockers"):
            resolved = upd["resolved_blockers"]
            blockers = [b for b in blockers if not any(_matches_blocker(b, r) for r in resolved)]
        if upd.get("blockers"):
            blockers = _dedup_text_list(blockers, upd["blockers"], cap=30)

        for dec in upd.get("decisions") or ():
            d_key = str(dec.get("key") or "").strip()
            d_text = str(dec.get("text") or "").strip()
            d_sup = str(dec.get("supersedes") or "").strip()
            if not d_text:
                continue
            matched: dict[str, Any] | None = None
            if d_key:
                for item in decisions:
                    if item["key"] == d_key and item["status"] == "active":
                        matched = item
                        break
                if matched is None:
                    for item in decisions:
                        if item["key"] == d_key:
                            matched = item
                            break
            elif d_sup:
                sup_norm = normalize_statement(d_sup)
                for item in decisions:
                    if item["status"] == "active" and (
                        item["key"].casefold() == sup_norm or sup_norm in normalize_statement(item["text"])
                    ):
                        matched = item
                        break
            if matched is None:
                text_norm = normalize_statement(d_text)
                for item in decisions:
                    if normalize_statement(item["text"]) == text_norm:
                        matched = item
                        break

            provenance = {"source": src, "at": occ}
            if matched is not None:
                if normalize_statement(matched["text"]) == normalize_statement(d_text) and matched["status"] == "active":
                    if not any(s["source"] == src and s["at"] == occ for s in matched["sources"]):
                        matched["sources"].append(provenance)
                else:
                    matched["history"].append({
                        "text": matched["text"],
                        "source": matched["source"],
                        "status": "superseded",
                        "valid_from": matched["valid_from"],
                        "valid_until": occ,
                        "sources": list(matched["sources"]),
                    })
                    if d_key:
                        matched["key"] = d_key
                    matched["text"] = d_text
                    matched["status"] = "active"
                    matched["source"] = src
                    matched["valid_from"] = occ
                    matched["valid_until"] = None
                    matched["sources"] = [provenance]
            else:
                eff_key = d_key or f"dec_{hashlib.sha256(d_text.encode('utf-8')).hexdigest()[:8]}"
                decisions.append({
                    "key": eff_key,
                    "text": d_text,
                    "status": "active",
                    "source": src,
                    "valid_from": occ,
                    "valid_until": None,
                    "sources": [provenance],
                    "history": [],
                })

    overrides = owner_overrides or {}
    if isinstance(overrides.get("goal"), dict) and overrides["goal"].get("edited_at", "") >= goal_at:
        goal = str(overrides["goal"].get("value") or "")
    if isinstance(overrides.get("stage"), dict) and overrides["stage"].get("edited_at", "") >= stage_at:
        stage = str(overrides["stage"].get("value") or "")
    if isinstance(overrides.get("where_to_resume"), dict) and overrides["where_to_resume"].get("edited_at", "") >= where_at:
        where_to_resume = str(overrides["where_to_resume"].get("value") or "")
    if isinstance(overrides.get("next_steps"), dict) and overrides["next_steps"].get("edited_at", "") >= next_at:
        next_steps = list(overrides["next_steps"].get("value") or [])
    if isinstance(overrides.get("blockers"), dict) and overrides["blockers"].get("edited_at", "") >= (last_occurred_at or ""):
        blockers = list(overrides["blockers"].get("value") or [])
    if isinstance(overrides.get("decisions"), dict) and overrides["decisions"].get("edited_at", "") >= (last_occurred_at or ""):
        decisions = list(overrides["decisions"].get("value") or [])

    return {
        "goal": goal,
        "stage": stage,
        "where_to_resume": where_to_resume,
        "next_steps": next_steps,
        "completed": completed,
        "blockers": blockers,
        "decisions": decisions,
        "last_client": last_client,
        "last_occurred_at": last_occurred_at,
    }


def compute_policy_version(
    *,
    server_version: str,
    scopes: Iterable[str],
    sync_cfg: dict[str, Any],
    global_zh: str = "",
    global_en: str = "",
    allowed_tools: Iterable[str] | None = None,
    context_rules: dict[str, str] | None = None,
    reporting_guidance_version: str = "",
) -> str:
    """对服务端版本、有效权限、可用工具集、同步策略、上下文整理规则、上报指引版本与全局/自定义提示词计算稳定的短版本号。"""
    if context_rules is None:
        try:
            from .context_rules import DEFAULT_CONTEXT_RULES

            context_rules = DEFAULT_CONTEXT_RULES
        except Exception:  # noqa: BLE001 - 规则文件缺失时不影响版本计算
            context_rules = {}
    rules_payload = json.dumps(
        {str(k): str(v) for k, v in sorted(context_rules.items())}, ensure_ascii=False, sort_keys=True
    )
    rules_hash = hashlib.sha256(rules_payload.encode("utf-8")).hexdigest()[:10]
    payload = {
        "server_version": server_version,
        "scopes": sorted(scopes),
        "access": sync_cfg.get("access"),
        "access_revision": sync_cfg.get("access_revision", 0),
        "sync_on_turn": bool(sync_cfg.get("sync_on_turn")),
        "sync_scheduled": bool(sync_cfg.get("sync_scheduled")),
        # Refresh agents that saw the revoked policy before it included the cleanup action.
        "schedule_ack_version": 2,
        "instructions_version": INSTRUCTIONS_VERSION,
        "history_backfill_days": sync_cfg.get("history_backfill_days", DEFAULT_HISTORY_BACKFILL_DAYS),
        "schedule_times": list(sync_cfg.get("schedule_times") or ["12:00", "18:00"]),
        "sync_profile_auto": bool(sync_cfg.get("sync_profile_auto")),
        "custom_zh": (sync_cfg.get("custom_prompt_zh") or "").strip(),
        "custom_en": (sync_cfg.get("custom_prompt_en") or "").strip(),
        "global_zh": (global_zh or "").strip(),
        "global_en": (global_en or "").strip(),
        "context_rules_hash": rules_hash,
        "context_rules_signature": (sync_cfg.get("context_rules_signature") or ""),
        "reporting_guidance_version": reporting_guidance_version or REPORTING_RULES_VERSION,
    }
    if allowed_tools is not None:
        payload["allowed_tools"] = sorted(allowed_tools)
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:10]


_READ_TOOLS_BY_CAT: dict[str, tuple[str, ...]] = {
    "profile": ("query_facts",),
    "work": ("get_handoff", "query_facts"),
    "commitments": ("query_facts", "list_changes"),
    "memory": ("query_facts", "resolve_entity", "get_evidence"),
    "transcript": ("search_transcript",),
}

_CAT_LABELS_ZH: dict[str, str] = {
    "profile": "用户画像与偏好",
    "work": "项目进展、决定与跨客户端上下文",
    "commitments": "待办、承诺与约定",
    "memory": "日常记忆与交谈摘要",
    "transcript": "原始语音转写",
}

_CAT_LABELS_EN: dict[str, str] = {
    "profile": "user profile and preferences",
    "work": "project progress, decisions, and cross-client context",
    "commitments": "to-dos, commitments, and appointments",
    "memory": "daily memories and conversation summaries",
    "transcript": "raw speech transcripts",
}


def is_english(lang: str) -> bool:
    """运行时消息的语言:只有明确以 en 开头才算英文,其余一律中文。"""
    return str(lang).strip().lower().startswith("en")


def build_initial_sync_plan(scopes: Iterable[str]) -> dict[str, Any]:
    """根据令牌授权范围生成首次全量同步计划与授权数据边界。"""
    eff = expand_scopes(scopes)
    is_owner = "owner" in eff
    read_scopes = [cat for cat in INFO_CATEGORIES if is_owner or f"{cat}:read" in eff]
    write_scopes = [cat for cat in ("work", "profile", "commitments", "memory") if is_owner or f"{cat}:write" in eff]

    read_tools: list[str] = []
    for cat in read_scopes:
        read_tools.extend(_READ_TOOLS_BY_CAT.get(cat, ()))
    if ("memory" in read_scopes and "transcript" in read_scopes) or is_owner:
        read_tools.append("get_conversation")

    return {
        "read_scopes": read_scopes,
        "write_scopes": write_scopes,
        "read_tools": list(dict.fromkeys(read_tools)),
        "baseline_read_scopes": sorted(f"{cat}:read" for cat in read_scopes),
        "full_sync_enabled": (is_owner or "admin" in eff or "sync:initial" in eff) and bool(read_scopes),
    }


def initial_sync_status(sync_cfg: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    enabled = plan["full_sync_enabled"]
    pending = enabled and not sync_cfg.get("initial_sync_completed_at")
    return {
        "initial_full_sync_enabled": enabled,
        "initial_sync_required": pending,
        "initial_history_backfill_required": bool(
            plan["write_scopes"] and not sync_cfg.get("initial_history_backfill_completed_at")
        ),
        "sync_mode": "initial_full" if pending else "incremental",
    }


def compute_pending_actions(
    sync_cfg: dict[str, Any],
    timezone: str,
    *,
    scopes: Iterable[str] | None = None,
    project_restricted: bool = False,
    lang: str = "zh",
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """计算 Locket 后台同步策略与客户端上次 ack 状态之间的差集待办动作。message 按 lang 返回中英文。"""
    en = is_english(lang)
    labels = _CAT_LABELS_EN if en else _CAT_LABELS_ZH
    joiner = ", " if en else "、"
    actions: list[dict[str, Any]] = []
    effective_scopes = expand_scopes(scopes) if scopes is not None else None
    plan = build_initial_sync_plan(effective_scopes or ())
    status = initial_sync_status(sync_cfg, plan)
    if status["initial_sync_required"]:
        read_scopes = plan["read_scopes"]
        read_desc = joiner.join(labels.get(cat, cat) for cat in read_scopes)
        actions.append(
            {
                "type": "initial_full_sync",
                "mode": "initial_full",
                "next_mode": "incremental",
                "read_scopes": read_scopes,
                "write_scopes": [],
                "read_tools": plan["read_tools"],
                "write_tools": [],
                "message": (
                    f"First time using Locket MCP: pull the full baseline within the authorized read scopes ({read_desc}). "
                    "Use the listed read_tools and page through the results. After completing the read, call "
                    "ack_sync_status(mode='initial_full', initial_sync_completed=True)."
                    if en else
                    f"首次接入 Locket MCP：拉取授权读取范围内的全量基线数据（{read_desc}）。"
                    "使用列出的 read_tools 分页读取，读完后调用 "
                    "ack_sync_status(mode='initial_full', initial_sync_completed=True)。"
                ),
            }
        )

    if status["initial_history_backfill_required"]:
        until = now or utcnow()
        days = sync_cfg.get("history_backfill_days", DEFAULT_HISTORY_BACKFILL_DAYS)
        start = (until - timedelta(days=days)).isoformat(timespec="seconds")
        end = until.isoformat(timespec="seconds")
        write_scopes = plan["write_scopes"]
        write_desc = joiner.join(labels.get(cat, cat) for cat in write_scopes)
        if project_restricted:
            history = (
                "Extract authorized facts from chat summaries only for writable projects. Use report_kind=general "
                "with structured items and a writable project ID per project item. Omit text and session fields. "
                if en else "从会话摘要提取可写项目内的授权事项。用 report_kind=general 和结构化 items，"
                "每条项目记录带可写项目 ID，不传 text 或会话字段。"
            )
        else:
            history = (
                "Review each conversation. Report authorized material per chat with report_kind=conversation, "
                "session_title and a stable session_id when available. "
                if en else "逐个检查对话，按会话补报授权材料，report_kind=conversation，"
                "附 session_title 和可用的稳定 session_id。"
            )
        if not project_restricted and "memory" in write_scopes:
            history += (
                "Follow instructions for each available turn. Label compressed or session summaries when originals are lost. "
                if en else "按 instructions 逐轮补报，可追溯的用户输入按长度处理，原文丢失时标明压缩或会话摘要来源。"
            )
        if not project_restricted and "memory" not in write_scopes:
            history += (
                "Use only structured items in authorized categories. Do not submit free-text summaries via text. "
                if en else "只提交授权类别的结构化 items，不用 text 上报自由文本摘要。"
            )
        if "work" in write_scopes:
            history += (
                "Include each project with actual progress, even if ongoing. Use type=progress with a project entity. "
                "Separate user decisions from verified progress. Do not repeat chat facts. "
                if en else "逐个补报有实际进展的项目，包括尚未完结的项目。用 type=progress 关联项目实体，"
                "将用户要求与已验证进展分条记录，与会话去重。"
            )
        history += (
            "Use reporting_guidance. Never upload entire transcripts, secrets or source code. Check each result. "
            if en else "遵循 reporting_guidance，禁止上传包含双方发言的完整对话原文、密钥和源码，逐条检查结果。"
        )
        actions.append(
            {
                "type": "initial_history_backfill",
                "mode": "initial_history_backfill",
                "history_backfill_days": days,
                "report_kind": "general" if project_restricted else "conversation",
                "include_project_progress": "work" in write_scopes,
                "since": start,
                "until": end,
                "timezone": timezone,
                "write_scopes": write_scopes,
                "write_tools": ["report"],
                "message": (
                    f"Backfill missing facts from the last {days} days ({start} to {end}) "
                    f"in these authorized categories: {write_desc}. {history}{LOCAL_HISTORY_GUIDANCE['en']} "
                    "Preserve completion status and leave existing facts unchanged. "
                    "After reviewing the whole period and sending all eligible items, including when there are none, "
                    "call ack_sync_status(mode='initial_history_backfill'). If any part is inaccessible or a report fails, "
                    "leave the action pending and explain what remains."
                    if en else
                    f"补报最近 {days} 天（{start} 至 {end}）尚未上报的授权事项（{write_desc}）。{history}"
                    f"{LOCAL_HISTORY_GUIDANCE['zh']}保留历史完成状态，已有事实保持原样。"
                    "检查完整个时间窗并成功提交所有符合条件的事项后，调用 ack_sync_status(mode='initial_history_backfill')。"
                    "若确认没有符合条件的事项，也可确认完成。无法核查某段历史或上报失败时，保留待办并说明。"
                ),
            }
        )

    can_schedule = effective_scopes is None or "work" in plan["write_scopes"] or (
        not project_restricted and "memory" in plan["write_scopes"]
    )
    want_sched = can_schedule and bool(sync_cfg.get("sync_scheduled"))
    times = list(sync_cfg.get("schedule_times") or ["12:00", "18:00"])
    confirmed_at = sync_cfg.get("schedule_confirmed_at")
    applied_sched = sync_cfg.get("applied_sync_scheduled")
    applied_times = sync_cfg.get("applied_schedule_times")
    schedule_instructions = (
        "If onboarding already authorized sync, configure the task using this client's scheduler. Otherwise ask for authorization. "
        "On each run, call get_my_permissions to verify the principal and check that scheduled sync remains authorized. "
        f"Follow instructions to backfill missing authorized turns or work progress since sync_policy.recommended_since. {LOCAL_HISTORY_GUIDANCE['en']} "
        "Call ack_sync_status(mode='scheduled', schedule_confirmed=True, applied_schedule_times=...) only after the task is saved. "
        "If the client has no scheduler, leave this action pending and report the limitation."
        if en else
        "如果用户已在接入消息中授权执行已开启的同步策略，就用客户端自己的调度功能配置任务；否则先征得授权。"
        "每次运行先调用 get_my_permissions，核对身份并确认定时同步仍开启且有权限。"
        f"从 sync_policy.recommended_since 起，按 instructions 补报遗漏的授权轮次或进展。{LOCAL_HISTORY_GUIDANCE['zh']}"
        "确认任务已保存后，才调用 ack_sync_status(mode='scheduled', schedule_confirmed=True, applied_schedule_times=...)。"
        "如果客户端不支持定时任务，保留此待办并说明原因。"
    )

    if want_sched and not confirmed_at:
        actions.append(
            {
                "type": "configure_schedule",
                "schedule_times": times,
                "timezone": timezone,
                "message": (
                    f"Locket has enabled scheduled summary sync ({', '.join(times)}, timezone {timezone}). {schedule_instructions}"
                    if en else
                    f"Locket 已开启定时汇总同步（{', '.join(times)}，时区 {timezone}）。{schedule_instructions}"
                ),
            }
        )
    elif want_sched and applied_times is not None and sorted(applied_times) != sorted(times):
        actions.append(
            {
                "type": "update_schedule",
                "from": applied_times,
                "to": times,
                "timezone": timezone,
                "message": (
                    f"Locket scheduled summary times changed from {', '.join(applied_times)} to {', '.join(times)} "
                    f"(timezone {timezone}). Update the existing task instead of creating a duplicate. {schedule_instructions}"
                    if en else
                    f"Locket 定时汇总时间已从 {', '.join(applied_times)} 改为 {', '.join(times)}（时区 {timezone}）。"
                    f"请更新已有任务，避免重复创建。{schedule_instructions}"
                ),
            }
        )
    elif not want_sched and applied_sched is True:
        if can_schedule:
            reason = "Locket has turned off scheduled summary sync. " if en else "Locket 后台已关闭定时汇总同步。"
        else:
            reason = (
                "This connection no longer has work:write or unrestricted memory:write for scheduled sync. "
                if en else "此接入已失去定时同步所需的 work:write 或不限项目的 memory:write 权限。"
            )
        actions.append(
            {
                "type": "disable_schedule",
                "message": (
                    reason + "If authorized, disable the existing local task and then call "
                    "ack_sync_status(mode='scheduled', schedule_confirmed=False). Otherwise ask the user."
                    if en else
                    reason + "若用户已授权执行此变更，请停用客户端本地对应的任务，"
                    "实际停用后调用 ack_sync_status(mode='scheduled', schedule_confirmed=False)。否则请先询问用户。"
                ),
            }
        )
    return actions
