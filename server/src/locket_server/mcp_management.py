"""Management through typed MCP tools, using the same services as the console."""
from __future__ import annotations

from typing import Any, Literal

from mcp.server.mcpserver import Context, MCPServer

from .permissions import allowed_mcp_tools
from .service import KIND_READ_SCOPE, InvalidInput, MemoryService, PermissionDenied
from .store import Principal


def register_management(mcp: MCPServer, admin, service: MemoryService, run, run_page) -> None:
    def manage(ctx, tool, fn):
        def invoke(p):
            admin._admin(p)
            if tool not in allowed_mcp_tools(p):
                raise PermissionDenied("请核对分类、项目、隐私和管理权限")
            return fn(p)
        return run(ctx, tool, invoke)

    @mcp.tool(description="只读预览场景所缺组件、下载和重启范围。安装需本人授权，不改变采集开关。")
    def plan_components(ctx: Context, scenes: list[str] | None = None, enabled: list[str] | None = None,
                        semantic: bool = False) -> dict[str, Any]:
        from .preparation import preview
        return manage(ctx, "plan_components", lambda p: preview(admin, scenes, enabled, semantic))

    @mcp.tool(description="查看可调整的普通 Agent、当前 scopes、同步策略和更新所需 version。不会返回凭据或提示词。")
    def list_agent_grants(ctx: Context) -> dict[str, Any]:
        return manage(ctx, "list_agent_grants", admin.list_agent_grants)

    @mcp.tool(description="原地修改普通 Agent，不换令牌。先用 list_agent_grants 读取 version，向用户列明差异并确认。"
              "scopes 为完整替换，省略则保留。sync_policy 支持 sync_on_turn、sync_scheduled、schedule_times、"
              "sync_profile_auto、history_backfill_days。custom_prompt 仅适用于自己创建的接入，键为 zh/en。")
    def update_connection(
        ctx: Context, name: str, version: str, confirm: bool = False, scopes: list[str] | None = None,
        sync_policy: dict[str, Any] | None = None, custom_prompt: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        def update(p):
            if not confirm:
                raise InvalidInput("向用户确认授权变更后传入 confirm=true")
            return admin.update_connection(p, name, scopes, sync_policy, custom_prompt, grant_version=version)
        return manage(ctx, "update_connection", update)

    @mcp.tool(description="修改整理周期(1–1440分钟)、原始音频保留小时数、时区。缩短保留时长会清理过期音频，需确认。")
    def set_general(ctx: Context, summarize_interval_minutes: int | None = None, audio_hours: int | None = None,
                    timezone: str | None = None, confirm: bool = False, expected_version: str | None = None) -> dict[str, Any]:
        def change(p):
            if audio_hours is not None and audio_hours < admin.rt.cfg.audio_hours and not confirm:
                raise InvalidInput("缩短保留时间可能清除音频，先向用户确认，再传 confirm=true")
            return admin.change_general(p, summarize_interval_minutes, audio_hours, timezone, expected_version)
        return manage(ctx, "set_general", change)

    @mcp.tool(description="修改摘要词表、关注点、忽略内容、静默分段间隔(5–120分钟)。仅提交要修改的字段。")
    def set_summarize_rules(ctx: Context, vocabulary: list[str] | None = None, focus: str | None = None,
                            ignore: str | None = None, window_gap_minutes: int | None = None) -> dict[str, Any]:
        return manage(ctx, "set_summarize_rules",
                      lambda p: admin.set_summarize_rules(p, vocabulary, focus, ignore, window_gap_minutes))

    @mcp.tool(description="读取记忆摘要(memory)或结构化事实(context)的整理规则。")
    def get_organization_rules(ctx: Context, kind: Literal["memory", "context"]) -> dict[str, Any]:
        return manage(ctx, "get_organization_rules", admin.model_rules if kind == "memory" else admin.context_rules)

    @mcp.tool(description="先读取整理规则并向用户展示修改，确认后按规则键更新。不会执行代码。")
    def save_organization_rules(ctx: Context, kind: Literal["memory", "context"], rules: dict[str, str],
                                confirm: bool = False) -> dict[str, Any]:
        def save(p):
            if not confirm or not rules:
                raise InvalidInput("请提供规则并向用户确认后传入 confirm=true")
            return (admin.save_model_rules if kind == "memory" else admin.save_context_rules)(p, rules)
        return manage(ctx, "save_organization_rules", save)

    @mcp.tool(description="修改多个收音源之间的重复语音合并策略。")
    def set_merge(ctx: Context, enabled: bool | None = None, min_similarity: float | None = None) -> dict[str, Any]:
        return manage(ctx, "set_merge", lambda p: admin.set_merge(p, enabled, min_similarity))

    @mcp.tool(description="开关语义检索。开启时可能下载本地模型。")
    def set_search(ctx: Context, enabled: bool) -> dict[str, Any]:
        return manage(ctx, "set_search", lambda p: admin.set_search(p, enabled))

    @mcp.tool(description="修改说话人识别开关和匹配阈值(0.3–0.95)。")
    def set_speaker(ctx: Context, enabled: bool | None = None, threshold: float | None = None) -> dict[str, Any]:
        return manage(ctx, "set_speaker", lambda p: admin.set_speaker(p, threshold, enabled))

    @mcp.tool(description="检查整理是否启用、运行中、待整理、失败、忽略数量与运行方式。立即整理使用 organize_now。")
    def get_organize_status(ctx: Context) -> dict[str, Any]:
        def status(p):
            result = admin.organize_status(p)
            failed = result.pop("error", None)
            result["summary_state"] = ("running" if result["busy"] else "failed" if failed else
                                       "missing_model" if not result["enabled"] else
                                       "waiting" if result["pending"] or result["refresh_pending"] else "idle")
            result["next_action"] = {"failed":"check_model", "missing_model":"configure_summary_model",
                                     "waiting":"organize_now"}.get(result["summary_state"])
            result["runtime_available"] = getattr(admin.rt, "summarizer", None) is not None
            result["materials"] = service.context.material_stats(p, counts_only=True)
            return result
        return manage(ctx, "get_organize_status", status)

    @mcp.tool(description="分页查看整理失败或已忽略的材料编号与时间，每页10条，不返回原文。")
    def list_failed_materials(ctx: Context, ignored: bool = False, offset: int = 0) -> dict[str, Any]:
        return manage(ctx, "list_failed_materials", lambda p: admin.failed_materials(service, p, ignored, offset))

    @mcp.tool(description="按 list_failed_materials 的编号和版本重试单条。用同一 operation_id 单独查询实际状态。")
    def retry_material(ctx: Context, operation_id: str, material_id: int | None = None,
                       version: int | None = None) -> dict[str, Any]:
        from .health import retry
        return manage(ctx, "retry_material", lambda p: retry(admin.store, p, operation_id, material_id, version))

    @mcp.tool(description="按指定材料 ID 单条重试、忽略或恢复提醒。忽略和恢复均不重试，不删除原始材料。")
    def manage_failed_material(ctx: Context, material_id: int, action: Literal["retry", "ignore", "restore"]) -> dict[str, Any]:
        def apply(p):
            if not 0 < material_id < 2**63:
                raise InvalidInput("请提供一条有效材料编号")
            result = (service.context.retry_failed_materials(p, material_id) if action == "retry" else
                      service.context.set_material_ignored(p, material_id, ignored=action == "ignore"))
            if any(result.values()):
                admin.store.add_admin_log(p.name, "material_" + action, f"id={material_id}")
            return result
        return manage(ctx, "manage_failed_material", apply)

    @mcp.tool(description="按关键字、时间、类型或来源查询旧记忆。filters 可按 available_dimensions 组合筛选。m: 为记忆，s: 为只读转写。结构化记忆使用 query_facts。")
    def search_memories(ctx: Context, query: str = "", kind: str = "", since: str = "", until: str = "",
                        source: str = "", limit: int = 10, cursor: str = "",
                        filters: dict[str, Any] | None = None) -> dict[str, Any]:
        def search(p, lim, off):
            admin._admin(p)
            return service.search_memory_page(p, query, since or None, until or None, lim,
                                              kind or None, source=source or None, offset=off, filters=filters)
        return run_page(ctx, "search_memories", cursor, limit, search)

    def editable(p: Principal, memory_id: str):
        item = service._memory(memory_id)
        if item.kind not in {"activity", "conversation", "summary", "observation"}:
            raise PermissionDenied("仅支持活动、会话、摘要和观察记录")
        service._require(p, KIND_READ_SCOPE[item.kind])
        return item

    @mcp.tool(description="按 m:编号修订摘要、活动、观察或会话。先说明修改，提供原因。仅提交需要更新的字段。")
    def update_memory(
        ctx: Context, memory_id: str, reason: str, text: str | None = None, title: str | None = None,
        decisions: list[str] | None = None, my_todos: list[str] | None = None,
        their_commitments: list[str] | None = None, topics: list[str] | None = None, people: list[str] | None = None,
        keywords: list[str] | None = None, next_steps: list[str] | None = None, where: str | None = None,
    ) -> dict[str, Any]:
        def edit(p):
            if not reason.strip():
                raise InvalidInput("请提供修改原因")
            item = editable(p, memory_id)
            return service.update_memory(p, memory_id, text, title, decisions, my_todos, their_commitments, topics,
                                         people, reason, where=where, next_steps=next_steps, keywords=keywords,
                                         expected=item)
        return manage(ctx, "update_memory", edit)

    @mcp.tool(description="按 m:编号查看历史版本，返回可回退的编辑编号。")
    def memory_history(ctx: Context, memory_id: str) -> dict[str, Any]:
        def history(p):
            editable(p, memory_id)
            return {"edits": service.memory_history(p, memory_id)}
        return manage(ctx, "memory_history", history)

    @mcp.tool(description="用户确认后将指定 m:记忆回退到历史版本。")
    def revert_memory(ctx: Context, memory_id: str, edit_id: int, confirm: bool = False) -> dict[str, Any]:
        def revert(p):
            if not confirm:
                raise InvalidInput("请向用户确认后传入 confirm=true")
            editable(p, memory_id)
            return service.revert_memory(p, memory_id, edit_id)
        return manage(ctx, "revert_memory", revert)

    @mcp.tool(description="仅删除一条指定 m:记忆，需对应读写和删除权限。先向用户确认具体记录。")
    def delete_memory(ctx: Context, memory_id: str, confirm: bool = False) -> dict[str, Any]:
        def remove(p):
            if not confirm:
                raise InvalidInput("请向用户确认后传入 confirm=true")
            item = editable(p, memory_id)
            service._require_write_for_kind(p, item.kind)
            result = service.forget(p, [memory_id])
            admin.store.add_admin_log(p.name, "delete_memory", memory_id)
            return result
        return manage(ctx, "delete_memory", remove)

    @mcp.tool(description="查询已整理记忆中的待办、承诺和决定。结构化事实另用 query_facts。")
    def list_commitments(ctx: Context, category: str = "", status: str = "all", limit: int = 50,
                         offset: int = 0) -> dict[str, Any]:
        return manage(ctx, "list_commitments",
                      lambda p: service.list_commitments(p, category, status, limit=limit, offset=offset))

    @mcp.tool(description="用 list_commitments 返回的 memory_id、category 和 item_key 完成或重新打开事项。")
    def set_commitment_done(ctx: Context, memory_id: str, category: str, item_key: str, done: bool) -> dict[str, Any]:
        return manage(ctx, "set_commitment_done",
                      lambda p: service.set_commitment_done(p, memory_id, category, item_key, done))

    @mcp.tool(
        description="先自动备份当前数据库，再按当前规则重建，默认保留已有事实和录音摘要直到新结果保存。"
        "mode='preserve_user' 为「重建记忆库（保留手动修改和确认内容）」，保留用户手动修改与确认内容，由整理模型自行判断在不冲突前提下补充融合、冲突以用户版本为准；"
        "mode='full' 为「完全重建（重新对原始材料做完整重建）」，清空全部自动整理结果后从原始材料完整重建。"
        "此操作可能产生较多模型调用，必须先向用户说明重建范围与影响、征得用户明确同意后再传入 confirm=true。"
    )
    def rebuild_memory(
        ctx: Context,
        mode: Literal["preserve_user", "full"] = "preserve_user",
        confirm: bool = False,
    ) -> dict[str, Any]:
        def rebuild(p):
            if not confirm:
                raise InvalidInput(
                    "重建记忆库会重新调用模型，完全重建会清空旧整理结果，请先向用户说明重建模式与影响、征得用户明确同意后再传入 confirm=true"
                )
            return admin.reorganize_all(p, mode=mode)
        return manage(ctx, "rebuild_memory", rebuild)
