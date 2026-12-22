"""信息分类细粒度权限模型与能力自省。

每一类信息独立控制 read / write：
- profile: 用户画像与偏好 (profile:read, profile:write)
- work: 跨客户端项目与工作进展 (work:read, work:write)
- commitments: 待办、承诺与决定核销 (commitments:read, commitments:write)
- memory: 日常摘要、交谈记忆与观察 (memory:read, memory:write)
- transcript: 原始语音转写与录音 (transcript:read, transcript:write)

删除权限分为两级：
- delete:own: 仅允许删除当前令牌自己创建的记录
- delete:any: 高度敏感权限，允许删除其他 Agent / 设备 / 系统创建的记录，强制要求同时持有 admin（或 owner）

向后兼容旧作用域：
- read -> 展开为全部 5 类 *:read
- write -> 展开为全部 5 类 *:write
- delete -> 仅展开为 delete:own（不再隐式授予跨来源删除权限）
- owner -> 全部权限
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Protocol

from .context.schema import FACT_CATEGORIES

INFO_CATEGORIES = ("profile", "work", "commitments", "memory", "transcript")
CATEGORY_SCOPES = frozenset(f"{cat}:{action}" for cat in INFO_CATEGORIES for action in ("read", "write"))
DELETE_SCOPES = frozenset({"delete:own", "delete:any"})
# 敏感事实(健康、财务、证件等)的独立权限:上报 / 读取 / 修改。默认全关,旧版聚合权限 read/write 也不展开到这里。
SENSITIVE_SCOPES = frozenset({"sensitive:write", "sensitive:read", "sensitive:edit"})
LEGACY_SCOPES = frozenset({"read", "write", "delete", "admin"})
DELEGATED = frozenset({"sync:initial", "review:manage", "device:manage", "system:read", "project:manage"})
ALL_SCOPES = DELEGATED | LEGACY_SCOPES | CATEGORY_SCOPES | DELETE_SCOPES | SENSITIVE_SCOPES
# Explicit provisioning preset only. Never expand existing admin tokens on read.
MANAGER_SCOPES = (ALL_SCOPES - LEGACY_SCOPES) | {"admin"}
OWNER_SCOPE = "owner"


class PrincipalLike(Protocol):
    name: str
    scopes: frozenset[str]


def validate_scopes(scopes: Iterable[str], *, allow_owner: bool = False) -> frozenset[str]:
    """校验并规范化权限列表。delete:any 必须与 admin 或 owner 同时存在。"""
    scope_set = {str(s).strip() for s in scopes if str(s).strip()}
    allowed = ALL_SCOPES | ({OWNER_SCOPE} if allow_owner else set())
    if not scope_set or not scope_set <= allowed:
        raise ValueError(f"权限范围只能是 {sorted(allowed)} 的组合")
    if "delete:any" in scope_set and "admin" not in scope_set and OWNER_SCOPE not in scope_set:
        raise ValueError("delete:any 是高度敏感权限，必须同时拥有 admin 管理权限")
    if OWNER_SCOPE in scope_set:
        scope_set |= LEGACY_SCOPES
    if "sync:initial" in scope_set and not any(s == "read" or s.endswith(":read") and not s.startswith(("system:", "sensitive:")) for s in scope_set):
        raise ValueError("首次同步需要至少一项分类读取权限")
    return frozenset(scope_set)


def expand_scopes(scopes: Iterable[str]) -> frozenset[str]:
    """把旧版聚合权限展开为细粒度权限集合。"""
    raw = {str(s).strip() for s in scopes if str(s).strip()}
    if OWNER_SCOPE in raw:
        return frozenset(ALL_SCOPES | {OWNER_SCOPE})
    eff = set(raw)
    if "read" in raw:
        eff.update(f"{cat}:read" for cat in INFO_CATEGORIES)
    if "write" in raw:
        eff.update(f"{cat}:write" for cat in INFO_CATEGORIES)
    if "delete" in raw:
        eff.add("delete:own")
    return frozenset(eff)


def has_scope(p: PrincipalLike, scope: str) -> bool:
    if OWNER_SCOPE in p.scopes:
        return True
    return scope in expand_scopes(p.scopes)


def has_any_read(p: PrincipalLike) -> bool:
    eff = expand_scopes(p.scopes)
    return OWNER_SCOPE in eff or any(f"{cat}:read" in eff for cat in INFO_CATEGORIES)


def has_any_write(p: PrincipalLike) -> bool:
    eff = expand_scopes(p.scopes)
    return OWNER_SCOPE in eff or any(f"{cat}:write" in eff for cat in INFO_CATEGORIES)


def can_delete_any(p: PrincipalLike) -> bool:
    if OWNER_SCOPE in p.scopes:
        return True
    eff = expand_scopes(p.scopes)
    return "admin" in eff and "delete:any" in eff


def can_delete_own(p: PrincipalLike) -> bool:
    if OWNER_SCOPE in p.scopes:
        return True
    eff = expand_scopes(p.scopes)
    return "delete:own" in eff or "delete:any" in eff


def can_delete_source(p: PrincipalLike, source_name: str) -> bool:
    """判断调用方是否有权删除由 source_name 创建的记录。"""
    if OWNER_SCOPE in p.scopes:
        return True
    if can_delete_any(p):
        return True
    return source_name == p.name and can_delete_own(p)


# MCP administration that reads only configuration or counters, never raw memories.
ADMIN_CONFIG_TOOLS = (
    "get_settings", "set_general", "set_summarize_rules", "set_merge", "set_search", "set_speaker",
    "organize_now", "get_organize_status",
)
ADMIN_MEMORY_TOOLS = frozenset({
    "search_memories", "update_memory", "memory_history", "revert_memory", "delete_memory",
    "list_commitments", "set_commitment_done",
})
ADMIN_MANAGEMENT_TOOLS = (
    "get_organization_rules", "save_organization_rules",
    "list_failed_materials", "manage_failed_material", "retry_material", "plan_components",
    "rebuild_memory",
)
BOUNDED_EXCLUSIONS = frozenset({"search_transcript", "list_project_history", "list_agent_conversations",
                                 "get_conversation", "merge_projects", "rename_project"})
ADMIN_ONLY_TOOLS = ADMIN_MEMORY_TOOLS | frozenset(ADMIN_MANAGEMENT_TOOLS) | frozenset({"rotate_connection",
                              "get_admin_log", "list_connections", "revoke_connection",
                              "list_oauth_clients", "create_oauth_client", "delete_oauth_client",
                              "set_network", "set_asr", "use_llm", "list_llm_models", "set_mic",
                              "forget_voiceprint"})


def allowed_mcp_tools(p: PrincipalLike, *, schedule_cleanup: bool = False) -> list[str]:
    """返回当前令牌有权调用的 MCP 工具清单。"""
    eff = expand_scopes(p.scopes)
    is_owner = OWNER_SCOPE in eff
    any_read = has_any_read(p)
    fact_read = any(f"{cat}:read" in eff for cat in FACT_CATEGORIES)
    fact_write = any(f"{cat}:write" in eff for cat in FACT_CATEGORIES)
    fact_edit = any({f"{cat}:read", f"{cat}:write"} <= eff for cat in FACT_CATEGORIES)
    tools = ["get_my_permissions"]
    if any_read or "admin" in eff:
        tools.extend(["get_status", "list_sources", "list_linked_evidence"])
    if fact_read:
        tools.extend(["query_facts", "recall", "resolve_entity", "get_evidence", "list_changes"])
    if is_owner or "work:read" in eff:
        tools.extend(["get_handoff", "list_project_history"])
    if "memory:read" in eff:
        tools.append("list_agent_conversations")
    if is_owner or "commitments:read" in eff:
        tools.append("list_todos")
    if is_owner or "commitments:write" in eff:
        tools.append("create_todo")
    if is_owner or ("commitments:read" in eff and "commitments:write" in eff):
        tools.append("update_todo")
    if is_owner or "transcript:read" in eff:
        tools.append("search_transcript")
    if is_owner or ("memory:read" in eff and "transcript:read" in eff):
        tools.append("get_conversation")
    if fact_write:
        tools.append("report")
    if has_any_write(p) or is_owner:
        tools.append("link_evidence")
    if fact_edit:
        tools.append("update_fact")
    if is_owner or any_read or has_any_write(p) or schedule_cleanup:
        tools.append("ack_sync_status")
    if fact_edit and (can_delete_own(p) or can_delete_any(p)):
        tools.append("delete_fact")
    if fact_edit and ("admin" in eff or "review:manage" in eff):
        tools.append("confirm_fact")
    if is_owner or "admin" in eff:
        tools.extend([
            *ADMIN_CONFIG_TOOLS, *ADMIN_MANAGEMENT_TOOLS, "pause_listening", "set_mic", "list_audio_devices",
            "set_network", "set_asr", "use_llm", "list_llm_models",
            "list_devices", "remove_device", "forget_voiceprint",
            "get_connection_options", "create_connection", "list_agent_grants", "update_connection",
            "list_connections", "rotate_connection", "revoke_connection",
            "list_oauth_clients", "create_oauth_client", "delete_oauth_client", "get_admin_log",
        ])
        if any(f"{k}:read" in eff for k in ("work", "memory", "profile", "transcript")):
            tools.append("search_memories")
        if {"memory:read", "work:read"} & eff:
            tools.append("memory_history")
        if "commitments:read" in eff:
            tools.append("list_commitments")
            if "commitments:write" in eff:
                tools.append("set_commitment_done")
        if any({cat + ":read", cat + ":write"} <= eff for cat in ("memory", "work")):
            tools.extend(["update_memory", "revert_memory"])
            if can_delete_own(p):
                tools.append("delete_memory")
    if "device:manage" in eff:
        tools.extend(["pause_listening", "list_devices", "remove_device", "list_audio_devices"])
    if ("system:read" in eff or "admin" in eff) and not getattr(p, "bounded", False):
        tools.extend(["get_health", "respond_health"])
    if "system:read" in eff:
        tools.extend(["get_status", "list_sources"])
    if ("project:manage" in eff or "admin" in eff) and (is_owner or {"work:read", "work:write"} <= eff):
        tools.extend(["rename_project", "merge_projects"])
    if getattr(p, "bounded", False):
        tools = [t for t in tools if t not in BOUNDED_EXCLUSIONS and t not in ADMIN_ONLY_TOOLS]
    return list(dict.fromkeys(tools))


def describe_permissions(
    p: PrincipalLike,
    sync_config: dict[str, Any] | None = None,
    *,
    compact: bool = False,
) -> dict[str, Any]:
    """返回供 Agent 自省的权限与同步策略描述。compact=True 时精简掉完整工具清单与重复 sync_policy。"""
    eff = expand_scopes(p.scopes)
    is_owner = OWNER_SCOPE in eff
    summary: dict[str, Any] = {
        "principal": p.name,
        "categories": {
            cat: {
                "read": is_owner or f"{cat}:read" in eff,
                "write": is_owner or f"{cat}:write" in eff,
            }
            for cat in INFO_CATEGORIES
        },
        "sensitive": {
            "read": is_owner or "sensitive:read" in eff,
            "write": is_owner or "sensitive:write" in eff,
            "edit": is_owner or "sensitive:edit" in eff,
        },
        "delete": {
            "own": can_delete_own(p),
            "any": can_delete_any(p),
        },
        "admin": is_owner or ("admin" in eff),
    }
    if compact:
        return summary
    summary["access"] = {"projects": getattr(p, "projects", None), "expires_at": getattr(p, "expires_at", None),
                         "protected_facts": getattr(p, "filtered", False), "structured_only": getattr(p, "bounded", False)}
    summary["raw_scopes"] = sorted(p.scopes)
    summary["effective_scopes"] = sorted(eff)
    schedule_cleanup = bool(
        sync_config and sync_config.get("applied_sync_scheduled") and not sync_config.get("sync_scheduled")
    )
    summary["allowed_tools"] = allowed_mcp_tools(p, schedule_cleanup=schedule_cleanup)
    summary["sync_policy"] = sync_config
    return summary
