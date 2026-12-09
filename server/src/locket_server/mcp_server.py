"""MCP 工具。stdio 模式身份来自 LOCKET_TOKEN;HTTP 模式每个请求带 Bearer 令牌。"""

from __future__ import annotations

import asyncio
import json
import threading
import weakref
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import TYPE_CHECKING, Any

import anyio.from_thread
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyUrl
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__
from .config import ConsentRequired
from .ingest import bearer_token
from .pagination import DEFAULT_LIMIT, clamp_limit, clamp_offset, page
from .service import InvalidInput, MemoryService, PermissionDenied
from .store import Principal

if TYPE_CHECKING:
    from .admin import AdminService

Verify = Callable[[str], Principal | None]

INSTRUCTIONS = """Locket 是用户的个人记忆中心。设备持续听取用户说话,本地转写并整理成记忆,同时也共享跨客户端的 AI 工作上下文与结构化画像。
每次开始新会话或权限/同步策略可能变更时,调用 get_handoff_context(传入 project/repo/path 和可选 known_policy_version)或 get_my_permissions,它们会自动下发最新的运行时 instructions、policy_version、sync_policy 与 pending_actions。
首次使用 Locket MCP 时(sync_policy.sync_mode='initial_full' 或 pending_actions 含 initial_full_sync),应当严格按当前令牌被授予的 read/write 数据范围先做一次全量基线同步,完成后调用 ack_sync_status(mode='initial_full', initial_sync_completed=True) 确认;之后按 sync_policy 配置切换为增量同步(基于 recommended_since/游标或每轮、定时同步)。
若任一 Locket MCP 工具返回里附带了 `_locket_update`,说明用户在后台修改了规则、同步策略或升级了服务端,请立刻调用 get_my_permissions 获取最新 instructions 并按 pending_actions 询问用户同步本地配置。
你也可以读取 MCP Resource `locket://instructions/{lang}` 或 `locket://policy/{lang}`（lang 为 zh 或 en）,或调用 MCP Prompt `locket_rules`。
回答涉及用户过去说过的话时,用 search_memory 检索。使用专名、项目名等短词,把别名和同义词放在 alternatives。
以 id、time、source 引用证据。需要确认谁说了什么时,用 get_conversation 查转写(需同时有 memory:read 与 transcript:read),以 speaker_confirmed 为优先。
有 needs_refresh 的摘要正在等待重整,请查原文再归因。交谈 details 提供决定、待办、承诺和参与人。
记忆有索引:按日期用 get_day,按主题和人物先用 list_topics、list_people 查名称,按来源先用 list_sources 查名称,再用 search_memory 的 topic、person、source 筛选。
查看待办、承诺和决定以及核销完成状态时,用 list_commitments 和 set_commitment_done。
观察到用户偏好、工作流、技术栈或约束时,优先用 report_user_profile(支持 category、key、statement、project、confidence、evidence、observed_at)或 add_observation 写入(需要 profile:write 或 memory:write)。
完成任务、达成里程碑、切换任务或每轮同步时,优先用 report_work_progress 记录项目进展(project/repo/path、summary、stage(建议枚举: planning/setup/implementing/testing/blocked/releasing/released/maintaining/done)、goal、decisions、completed、blockers、resolved_blockers、next_steps、where、occurred_at、event_id/session_id/turn_id),也可用 log_activity。
上报工作进展与画像时,occurred_at / observed_at 必须填真实发生时间(补录请填历史发生时间,严禁填未来时间),服务端按事件时间重放状态。按 sync_policy 开启定时补漏或每轮同步后,可用 ack_sync_status 回传确认状态与 applied_schedule_times。
用户问「上次在哪做的」「接着做」时,优先用 get_handoff_context、get_project_state,或 find_activity、get_timeline 查找。不要记录密钥、代码或文档原文、对话原文。
发现记忆有错(人名听错、日期不对、待办已变)时,先向用户说明要改什么,再用 update_memory 修改并写明理由;修改会留下历史,用户可以恢复。
删除前必须向用户确认:forget 把记忆移入回收站(可在管理后台「备份与回收站」恢复),delete_work_update、delete_profile_fact、forget_voiceprint 是永久删除、不可恢复;delete:own 只能删除当前令牌创建的记录,删除其他来源需 admin + delete:any。
时间参数用 ISO 8601;不带时区时按用户时区理解。记忆 id 以 s:(转写)或 m:(其他记忆)开头。"""

ADMIN_INSTRUCTIONS = """
令牌带 admin 范围时,可以管理 Locket:get_settings 查看全部模块配置(不含密钥);pause_listening 暂停或恢复收音(可以只暂停某一个输入源,也可以全部);
set_mic、set_network 开关输入源;set_asr 切换语音识别;use_llm 在用户已确认过的服务商之间切换记忆整理模型;
approve_device 确认小智设备的激活码。修改前先向用户说明要改什么。
给其他 Agent 接入 Locket:get_connection_options 查看可用的接入方式(本机、局域网、Tailscale、公网),create_connection 创建一份接入,
返回令牌、各客户端的配置和推荐提示词;权限不能超过你自己的,也不能带 admin 或 delete:any。令牌是密钥,只交给用户或要接入的客户端。
填写密钥、首次启用某个云端服务、创建带管理权限或 delete:any 的接入只能由用户本人在管理后台完成,遇到这类请求时把工具返回的管理后台地址告诉用户。"""



def resolve_principal(headers: Any, verify: Verify, default: Principal | None) -> Principal:
    token = bearer_token(headers.get("authorization")) if headers else None
    if token:
        principal = verify(token)
        if principal is None:
            raise PermissionDenied("令牌无效或已吊销", code="token_invalid")
        return principal
    if default is not None:
        return default
    raise PermissionDenied("需要令牌", code="token_required")


def request_lang(headers: Any) -> str:
    """运行时消息的语言:HTTP 传输看 Accept-Language,stdio 没有请求头,默认中文。"""
    if not headers:
        return "zh"
    try:
        items = headers.items()
    except AttributeError:
        return "zh"
    for key, value in items:
        if str(key).lower() == "accept-language":
            return "en" if str(value).strip().lower().startswith("en") else "zh"
    return "zh"


def error_code(err: Exception) -> str:
    """业务异常对应的稳定错误码。"""
    if isinstance(err, ConsentRequired):
        return "consent_required"
    return str(getattr(err, "code", "") or "invalid_input")


class McpNotifier:
    """记录活跃的 MCP 会话并在后台配置/权限/规则变动时主动推送通知。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: list[tuple[weakref.ref[Any], asyncio.AbstractEventLoop, str]] = []

    def register(self, ctx: Context, token_name: str) -> None:
        session = getattr(ctx, "session", None)
        if session is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            tok = getattr(anyio.from_thread.threadlocals, "current_token", None)
            loop = getattr(tok, "native_token", None)
            if not isinstance(loop, asyncio.AbstractEventLoop):
                return
        with self._lock:
            alive: list[tuple[weakref.ref[Any], asyncio.AbstractEventLoop, str]] = []
            seen_same = False
            for ref, ref_loop, name in self._sessions:
                obj = ref()
                if obj is None or ref_loop.is_closed():
                    continue
                if obj is session:
                    alive.append((ref, loop, token_name))
                    seen_same = True
                else:
                    alive.append((ref, ref_loop, name))
            if not seen_same:
                alive.append((weakref.ref(session), loop, token_name))
            self._sessions = alive

    def notify_changed(self, token_name: str | None = None) -> int:
        with self._lock:
            targets: list[tuple[Any, asyncio.AbstractEventLoop]] = []
            alive: list[tuple[weakref.ref[Any], asyncio.AbstractEventLoop, str]] = []
            for ref, loop, name in self._sessions:
                obj = ref()
                if obj is None or loop.is_closed():
                    continue
                alive.append((ref, loop, name))
                if token_name is None or name == token_name:
                    targets.append((obj, loop))
            self._sessions = alive

        notified = 0
        for session, loop in targets:
            async def _push(s: Any = session) -> None:
                try:
                    await s.send_tool_list_changed()
                except Exception:  # noqa: BLE001
                    pass
                for uri in ("locket://policy/zh", "locket://instructions/zh"):
                    try:
                        await s.send_resource_updated(AnyUrl(uri))
                    except Exception:  # noqa: BLE001
                        pass

            def _schedule(coro_fn: Callable[[], Any] = _push, target_loop: asyncio.AbstractEventLoop = loop) -> None:
                try:
                    target_loop.create_task(coro_fn())
                except Exception:  # noqa: BLE001
                    pass

            try:
                loop.call_soon_threadsafe(_schedule)
                notified += 1
            except RuntimeError:
                continue
        return notified


def build_mcp(
    service: MemoryService, verify: Verify, default: Principal | None = None, admin: AdminService | None = None
) -> MCPServer:
    instructions = INSTRUCTIONS + (ADMIN_INSTRUCTIONS if admin is not None else "")
    mcp: MCPServer = MCPServer(name="locket", instructions=instructions, version=__version__)
    notifier = McpNotifier()
    mcp.locket_notifier = notifier  # type: ignore[attr-defined]

    def run(ctx: Context, fn: Callable[[Principal], Any], *, piggyback: bool = True, lang: str = "") -> Any:
        try:
            principal = resolve_principal(ctx.headers, verify, default)
            notifier.register(ctx, principal.name)
            res = fn(principal)
        except (PermissionDenied, InvalidInput, ConsentRequired) as err:
            raise ToolError(f"[{error_code(err)}] {err}") from None
        if piggyback and isinstance(res, dict):
            notice = service.check_policy_update(principal, lang or request_lang(ctx.headers))
            if notice is not None:
                res = {**res, "_locket_update": notice}
        return res

    def run_wrapped(ctx: Context, key: str, fn: Callable[[Principal], Any]) -> dict[str, Any]:
        return run(ctx, lambda p: {key: fn(p)})

    @mcp.resource("locket://instructions/{lang}", mime_type="text/markdown")
    def instructions_resource(lang: str, ctx: Context) -> str:
        """动态获取当前令牌的最新 Locket 运行时指令（zh 或 en）。"""
        return str(run(ctx, lambda p: service.get_runtime_instructions(p, lang), piggyback=False))

    @mcp.resource("locket://policy/{lang}", mime_type="application/json")
    def policy_resource(lang: str, ctx: Context) -> str:
        """动态获取当前令牌的权限、sync_policy、pending_actions 与 instructions JSON。"""
        data = run(ctx, lambda p: service.get_runtime_policy(p, lang), piggyback=False)
        return json.dumps(data, ensure_ascii=False, indent=2)

    @mcp.prompt("locket_rules", description="获取当前 Locket 令牌最新的全局指令、权限规则与同步策略")
    def locket_rules_prompt(ctx: Context, lang: str = "zh") -> str:
        return str(run(ctx, lambda p: service.get_runtime_instructions(p, lang), piggyback=False))

    @mcp.tool(
        description="查询当前令牌的细粒度权限矩阵、可用工具列表、同步策略(sync_policy)、待处理同步动作(pending_actions)以及最新运行时指令(instructions)。"
        "可传 known_policy_version 做增量校验，未变更时跳过下发 instructions。无需额外权限。"
    )
    def get_my_permissions(ctx: Context, lang: str = "zh", known_policy_version: str = "") -> dict[str, Any]:
        return run(ctx, lambda p: service.get_my_permissions(p, lang=lang, known_policy_version=known_policy_version), piggyback=False)

    @mcp.tool(
        description="会话开始或切换工作区时一次性拉取交接上下文:返回精简权限、sync_policy、policy_version、待确认动作(pending_actions)、最新 instructions(传 known_policy_version 未变更时省略),以及长期画像与项目进展。需要任意 read 权限。"
    )
    def get_handoff_context(
        ctx: Context,
        project: str = "",
        repo: str = "",
        path: str = "",
        include_profile: bool = True,
        include_work: bool = True,
        include_recent_memory: bool = False,
        limit: int = 5,
        known_policy_version: str = "",
        lang: str = "zh",
    ) -> dict[str, Any]:
        return run(
            ctx,
            lambda p: service.get_handoff_context(
                p,
                project=project,
                repo=repo,
                path=path,
                include_profile=include_profile,
                include_work=include_work,
                include_recent_memory=include_recent_memory,
                limit=limit,
                known_policy_version=known_policy_version,
                lang=lang,
            ),
            piggyback=False,
        )

    @mcp.tool(description="读取用户最近一段时间的记忆(默认 30 分钟)和最新的长期画像。适合在对话开始时调用。需要 read。")
    def get_current_context(ctx: Context, minutes: int = 30) -> dict[str, Any]:
        return run(ctx, lambda p: service.get_current_context(p, minutes))

    @mcp.tool(
        description="检索记忆正文、标题、标签和可用的语义索引。query 的关键词以空格分开,alternatives 可放最多四种别名或同义改写。"
        "也可只按类型 kind、主题 topic、人物 person、来源 source 或 ISO 8601 时间筛选。until 不含边界。"
        "kind=segment 加 person 会按实际标注的说话人筛选原文。结果含 id、time、source、sources、可用的 details 和 tags,"
        "以及 has_more 和 next_offset:还有下一页时把 next_offset 原样传给 offset 继续取。用 get_conversation 核对原文。需要 read。"
    )
    def search_memory(
        ctx: Context,
        query: str = "",
        since: str | None = None,
        until: str | None = None,
        limit: int = 10,
        offset: int = 0,
        kind: str | None = None,
        topic: str | None = None,
        person: str | None = None,
        alternatives: list[str] | None = None,
        source: str | None = None,
    ) -> dict[str, Any]:
        return run(
            ctx,
            lambda p: service.search_memory_page(
                p, query, since, until, limit, kind, topic, person, alternatives, source, offset=clamp_offset(offset),
            ),
        )

    @mcp.tool(description="列出记忆中的主题及条目数、最近出现时间,按条目数排序。返回 has_more 和 next_offset,翻页时把 next_offset 传给 offset。需要 read。")
    def list_topics(ctx: Context, since: str | None = None, limit: int = DEFAULT_LIMIT, offset: int = 0) -> dict[str, Any]:
        lim, off = clamp_limit(limit), clamp_offset(offset)
        return run(ctx, lambda p: page(service.list_tags(p, "topic", since, lim + 1, off), lim, off))

    @mcp.tool(description="列出记忆中提到的人物及条目数、最近出现时间。返回 has_more 和 next_offset,翻页时把 next_offset 传给 offset。需要 read。")
    def list_people(ctx: Context, since: str | None = None, limit: int = DEFAULT_LIMIT, offset: int = 0) -> dict[str, Any]:
        lim, off = clamp_limit(limit), clamp_offset(offset)
        return run(ctx, lambda p: page(service.list_tags(p, "person", since, lim + 1, off), lim, off))

    @mcp.tool(description="查看某一天(YYYY-MM-DD,默认今天)的记录:交谈、摘要、观察、主题、人物。需要 read。")
    def get_day(ctx: Context, date: str | None = None) -> dict[str, Any]:
        return run(ctx, lambda p: service.get_day(p, date))

    @mcp.tool(description="读取一条交谈或摘要记忆(m: 开头的 id),以及它对应的原始转写和说话人。需要 read。")
    def get_conversation(ctx: Context, id: str) -> dict[str, Any]:  # noqa: A002 - 工具参数名面向 Agent
        return run(ctx, lambda p: service.get_conversation(p, id))

    @mcp.tool(description="读取用户的长期画像、结构化偏好条目,以及各 Agent 写入的画像类观察。需要 profile:read。")
    def get_profile(
        ctx: Context,
        category: str | None = None,
        project: str = "",
        include_conflicts: bool = False,
    ) -> dict[str, Any]:
        return run(
            ctx,
            lambda p: service.get_profile(
                p, category=category, project=project, include_conflicts=include_conflicts,
            ),
        )

    @mcp.tool(
        description="批量上报结构化用户画像与偏好条目。facts 为对象列表,每项含 category(identity/preference/workflow/tech_stack/constraint/goal)、statement,可选 key、confidence(0-1)、project、evidence、observed_at(ISO 8601,不能超过当前时间 5 分钟)。需要 profile:write。"
    )
    def report_user_profile(ctx: Context, facts: list[dict[str, Any]]) -> dict[str, Any]:
        return run(ctx, lambda p: service.report_user_profile(p, facts))

    @mcp.tool(description="读取 Locket 服务状态:设备是否在线、是否静音、ASR 和 LLM 在本地还是云端、数据量。需要 read。")
    def get_status(ctx: Context) -> dict[str, Any]:
        return run(ctx, service.get_status, piggyback=False)

    @mcp.tool(description="列出所有记忆来源(设备、麦克风、文件、Agent、网页手记)及记忆数、转写数和别名备注。返回 has_more 和 next_offset,翻页时把 next_offset 传给 offset。需要 read。")
    def list_sources(
        ctx: Context, since: str | None = None, limit: int = DEFAULT_LIMIT, offset: int = 0,
    ) -> dict[str, Any]:
        lim, off = clamp_limit(limit), clamp_offset(offset)
        return run(ctx, lambda p: page(service.list_memory_sources(p, since, limit=lim + 1, offset=off), lim, off))

    @mcp.tool(
        description="列出从记忆中提取的待办(my_todos)、对方承诺(their_commitments)、决定(decisions)和后续计划(next)及完成状态。"
        "返回 has_more 和 next_offset,翻页时把 next_offset 传给 offset。需要 read。"
    )
    def list_commitments(
        ctx: Context,
        status: str = "open",
        category: str | None = None,
        source: str | None = None,
        person: str | None = None,
        limit: int = DEFAULT_LIMIT,
        offset: int = 0,
    ) -> dict[str, Any]:
        return run(ctx, lambda p: service.list_commitments(
            p, category=category, status=status, source=source, person=person,
            limit=clamp_limit(limit), offset=clamp_offset(offset),
        ))

    @mcp.tool(description="标记或取消标记一条待办/承诺/决定为已完成。参数来自 list_commitments 返回的 memory_id、category、item_key。需要 write。")
    def set_commitment_done(
        ctx: Context, memory_id: str, category: str, item_key: str, done: bool = True,
    ) -> dict[str, Any]:
        return run(ctx, lambda p: service.set_commitment_done(p, memory_id, category, item_key, done))

    @mcp.tool(
        description="写入你观察到的用户状态或偏好。kind 为 observation(一般观察)或 profile(长期画像)。"
        "来源自动记为你的令牌名称。confidence 为 0 到 1。需要 write。"
    )
    def add_observation(
        ctx: Context, text: str, kind: str = "observation", confidence: float | None = None
    ) -> dict[str, Any]:
        return run_wrapped(ctx, "id", lambda p: service.add_observation(p, text, kind, confidence))

    @mcp.tool(
        description="修改一条记忆(m: 开头的 id;转写原文不能改)。只改给出的字段:text 为正文"
        "(交谈和摘要不含决定、待办行,它们用 decisions、my_todos、their_commitments 整体替换),title 标题,"
        "topics、people 整体替换;活动用 where 和 next_steps。reason 写明为什么改。修改前先向用户说明。修改者记为你的令牌名称,"
        "旧内容进入修改历史,用户可以恢复。需要 write。"
    )
    def update_memory(
        ctx: Context,
        id: str,  # noqa: A002 - 工具参数名面向 Agent
        text: str | None = None,
        title: str | None = None,
        decisions: list[str] | None = None,
        my_todos: list[str] | None = None,
        their_commitments: list[str] | None = None,
        topics: list[str] | None = None,
        people: list[str] | None = None,
        reason: str = "",
        where: str | None = None,
        next_steps: list[str] | None = None,
    ) -> dict[str, Any]:
        return run(ctx, lambda p: service.update_memory(
            p, id, text, title, decisions, my_todos, their_commitments, topics, people, reason,
            where=where, next_steps=next_steps))  # fmt: skip

    @mcp.tool(description="读取一条记忆的修改历史(从新到旧):谁、什么时候、为什么改,以及改之前的内容。需要 read。")
    def get_memory_history(ctx: Context, id: str) -> dict[str, Any]:  # noqa: A002
        return run_wrapped(ctx, "history", lambda p: service.memory_history(p, id))

    @mcp.tool(
        description="把一条记忆恢复到某次修改之前。id 为 m: 开头的记忆 id;edit_id 是 get_memory_history 里某条历史的 id,"
        "那条历史记录的就是那次修改之前的内容。恢复本身也会记入历史,可以再恢复回来。调用前请先向用户确认。需要 write。"
    )
    def revert_memory(ctx: Context, id: str, edit_id: int) -> dict[str, Any]:  # noqa: A002
        return run(ctx, lambda p: service.revert_memory(p, id, edit_id))

    @mcp.tool(
        description="记录你和用户刚完成的一件事。what 用一两句话写做了什么和结果;where 写在哪里能接着做"
        "(项目路径、仓库和分支、文档链接或会话名称);next_steps 是下一步;started/ended 为 ISO 8601,"
        "不给时为现在。来源自动记为你的令牌名称。不要写密钥、代码或文档原文、对话原文。需要 write。"
    )
    def log_activity(
        ctx: Context,
        what: str,
        title: str | None = None,
        where: str | None = None,
        next_steps: list[str] | None = None,
        started: str | None = None,
        ended: str | None = None,
        topics: list[str] | None = None,
    ) -> dict[str, Any]:
        return run(ctx, lambda p: service.log_activity(p, what, title, where, next_steps, started, ended, topics))

    @mcp.tool(description="列出共享工作项目(按最近发生时间排序)。status 可选 active/paused/done/archived/all。返回 has_more 和 next_offset,翻页时把 next_offset 传给 offset。需要 work:read。")
    def list_projects(
        ctx: Context, status: str = "active", query: str = "", limit: int = DEFAULT_LIMIT, offset: int = 0,
    ) -> dict[str, Any]:
        lim, off = clamp_limit(limit), clamp_offset(offset)
        return run(ctx, lambda p: page(service.list_projects(p, status=status, query=query, limit=lim + 1, offset=off), lim, off))

    @mcp.tool(description="读取单个共享项目的当前状态(目标、阶段、有效决定、阻塞、下一步、恢复位置)及严格按发生时间排序的工作进展时间线。需要 work:read。")
    def get_project_state(
        ctx: Context,
        project: str,
        include_timeline: bool = True,
        timeline_limit: int = 20,
        include_superseded: bool = False,
    ) -> dict[str, Any]:
        return run(
            ctx,
            lambda p: service.get_project_state(
                p,
                project,
                include_timeline=include_timeline,
                timeline_limit=timeline_limit,
                include_superseded=include_superseded,
            ),
        )

    @mcp.tool(
        description="上报跨客户端共享的项目工作进展(支持事件时间重放与幂等去重)。summary 简明写做了什么与结果;尽量提供 project/repo/path、stage(建议枚举: planning/setup/implementing/testing/blocked/releasing/released/maintaining/done, 版本号等写到 summary/where)、goal、decisions(字符串或{key,text,supersedes})、completed、blockers、resolved_blockers、next_steps、where、report_kind(checkpoint/turn/digest/handoff)、event_id/session_id/turn_id 与 occurred_at(真实发生时间 ISO 8601,严禁未来时间)。不要写密钥或代码原文。需要 work:write。"
    )
    def report_work_progress(
        ctx: Context,
        summary: str,
        project: str = "",
        repo: str = "",
        path: str = "",
        title: str = "",
        stage: str = "",
        goal: str = "",
        decisions: list[Any] | None = None,
        completed: list[str] | None = None,
        blockers: list[str] | None = None,
        resolved_blockers: list[str] | None = None,
        next_steps: list[str] | None = None,
        where: str = "",
        report_kind: str = "checkpoint",
        event_id: str = "",
        session_id: str = "",
        turn_id: str = "",
        occurred_at: str | None = None,
        topics: list[str] | None = None,
    ) -> dict[str, Any]:
        return run(
            ctx,
            lambda p: service.report_work_progress(
                p,
                summary=summary,
                project=project,
                repo=repo,
                path=path,
                title=title,
                stage=stage,
                goal=goal,
                decisions=decisions,
                completed=completed,
                blockers=blockers,
                resolved_blockers=resolved_blockers,
                next_steps=next_steps,
                where=where,
                report_kind=report_kind,
                event_id=event_id,
                session_id=session_id,
                turn_id=turn_id,
                occurred_at=occurred_at,
                topics=topics,
            ),
        )

    @mcp.tool(
        description="查找用户在各个 AI 客户端里做过的事,从新到旧。query 为关键词(可不给);client 为客户端的令牌名称"
        "(如 kiro、claude-code、codex,见 list_sources);project 可按项目筛选;since/until 为 ISO 8601。结果里的 where 告诉你在哪里接着做。需要 work:read。"
    )
    def find_activity(
        ctx: Context,
        query: str = "",
        since: str | None = None,
        until: str | None = None,
        client: str | None = None,
        limit: int = 10,
        project: str | None = None,
        offset: int = 0,
    ) -> dict[str, Any]:
        return run(
            ctx,
            lambda p: service.find_activity_page(
                p, query, since, until, client, limit, project=project, offset=clamp_offset(offset),
            ),
        )

    @mcp.tool(description="某一天(YYYY-MM-DD,默认今天)按时间顺序的活动、交谈、摘要和观察,不含转写原文。需要 read。")
    def get_timeline(ctx: Context, date: str | None = None) -> dict[str, Any]:
        return run(ctx, lambda p: service.get_timeline(p, date))

    @mcp.tool(
        description="确认或回传客户端同步策略执行状态(首次全量基线同步完成后传 mode='initial_full' 与 initial_sync_completed=true 切换为增量模式；"
        "或确认定时任务 schedule_confirmed=true、实际应用的定时时间列表 applied_schedule_times、同步游标 cursor 或说明 note)。需要任意 read 或 write 权限(定时确认需 work:write 或 profile:write)。"
    )
    def ack_sync_status(
        ctx: Context,
        mode: str = "",
        schedule_confirmed: bool | None = None,
        applied_schedule_times: list[str] | None = None,
        initial_sync_completed: bool | None = None,
        cursor: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        return run(
            ctx,
            lambda p: service.ack_sync_status(
                p,
                mode=mode,
                schedule_confirmed=schedule_confirmed,
                applied_schedule_times=applied_schedule_times,
                initial_sync_completed=initial_sync_completed,
                cursor=cursor,
                note=note,
            ),
            piggyback=False,
        )

    @mcp.tool(description="按 id 把记忆移入回收站,可在管理后台「备份与回收站」恢复;原始录音文件会在删除时立即清除。调用前请先向用户确认要删除的内容。需要 delete:own(仅删自己)或 admin+delete:any。")
    def forget(ctx: Context, ids: list[str]) -> dict[str, Any]:
        return run_wrapped(ctx, "deleted", lambda p: service.forget(p, ids))

    @mcp.tool(description="按 update_id 永久删除一条工作进展记录并重算项目状态,不可恢复;它关联的记忆会移入回收站。调用前请向用户确认。需要 delete:own(仅删自己)或 admin+delete:any。")
    def delete_work_update(ctx: Context, update_id: int) -> dict[str, Any]:
        return run(ctx, lambda p: service.delete_work_update(p, update_id))

    @mcp.tool(description="按 fact_id 永久删除一条结构化画像条目,不可恢复。调用前请向用户确认。需要 delete:own(仅删自己)或 admin+delete:any。")
    def delete_profile_fact(ctx: Context, fact_id: int) -> dict[str, Any]:
        return run(ctx, lambda p: service.delete_profile_fact(p, fact_id))

    if admin is not None:
        _admin_tools(mcp, admin, run, run_wrapped)
    return mcp


def _admin_tools(
    mcp: MCPServer,
    admin: AdminService,
    run: Callable[[Context, Callable[[Principal], Any]], Any],
    run_wrapped: Callable[[Context, str, Callable[[Principal], Any]], dict[str, Any]],
) -> None:
    """管理工具,都需要 admin 范围。只做 Agent 可以做的事;本人专属的操作会返回管理后台地址。"""

    @mcp.tool(description="读取 Locket 各模块的配置:输入源、语音识别、记忆整理模型和可选服务商、设备、声纹。不含密钥。需要 admin。")
    def get_settings(ctx: Context) -> dict[str, Any]:
        return run(ctx, admin.get_settings)

    @mcp.tool(
        description="暂停(paused=true)或恢复(paused=false)收音。不给 source 时是全部输入源;"
        "source 可以是 mic(电脑麦克风)或某个手机、设备的名字(见 get_settings 的 sources.inputs),只暂停那一个,其他不受影响。"
        "暂停后服务端不再接收它的音频;重启服务后恢复。需要 admin。"
    )
    def pause_listening(ctx: Context, paused: bool, source: str | None = None) -> dict[str, Any]:
        return run(ctx, lambda p: admin.pause_listening(p, paused, source))

    @mcp.tool(description="打开或关闭电脑麦克风及开机自启监听(写入配置),可以指定输入设备名称(见 list_audio_devices)。需要 admin。")
    def set_mic(
        ctx: Context,
        enabled: bool | None = None,
        device: str | None = None,
        auto_start: bool | None = None,
    ) -> dict[str, Any]:
        return run(ctx, lambda p: admin.set_mic(p, enabled, device, auto_start))

    @mcp.tool(description="列出电脑上的音频输入设备。需要 admin。")
    def list_audio_devices(ctx: Context) -> dict[str, Any]:
        return run_wrapped(ctx, "devices", admin.list_audio_devices)

    @mcp.tool(description="打开或关闭流式音频接入(ESP32、手机通过 /ws/audio 上传)。需要 admin。")
    def set_network(ctx: Context, enabled: bool) -> dict[str, Any]:
        return run(ctx, lambda p: admin.set_network(p, enabled))

    @mcp.tool(
        description="切换语音识别。provider=local 时可选 sensevoice-small-int8（默认），或 Whisper 的 tiny/base/small/medium/large-v3-turbo/large-v3"
        "和 language(如 zh,留空自动识别);provider=cloud 切到用户已配置好的云端 ASR。需要 admin。"
    )
    def set_asr(ctx: Context, provider: str, model: str | None = None, language: str | None = None) -> dict[str, Any]:
        if provider == "local" and (model or language is not None):
            cfg_model = model or admin.rt.cfg.asr.model
            return run(ctx, lambda p: admin.set_asr_local(p, cfg_model, language))
        return run(ctx, lambda p: admin.use_asr(p, provider))

    @mcp.tool(
        description="切换记忆整理用的大模型服务商:glm、deepseek、openai、openrouter、ollama、custom。"
        "云端服务商必须是用户已确认隐私风险、且已有密钥的;model 不给时使用推荐模型。需要 admin。"
    )
    def use_llm(ctx: Context, provider: str, model: str | None = None) -> dict[str, Any]:
        return run(ctx, lambda p: admin.use_llm(p, provider, model))

    @mcp.tool(description="列出某个服务商可用的模型(使用已保存的密钥)。需要 admin。")
    def list_llm_models(ctx: Context, provider: str) -> dict[str, Any]:
        return run(ctx, lambda p: admin.list_llm_models(p, provider))

    @mcp.tool(description="列出已接入和待确认的小智设备。需要 admin。")
    def list_devices(ctx: Context) -> dict[str, Any]:
        return run_wrapped(ctx, "devices", admin.list_devices)

    @mcp.tool(description="用设备屏幕上的 6 位激活码确认一台小智设备。先向用户确认激活码。需要 admin。")
    def approve_device(ctx: Context, code: str) -> dict[str, Any]:
        return run(ctx, lambda p: admin.approve_device(p, code))

    @mcp.tool(description="移除一台小智设备并吊销它的令牌。先向用户确认。需要 admin。")
    def remove_device(ctx: Context, name: str) -> dict[str, Any]:
        return run(ctx, lambda p: admin.remove_device(p, name))

    @mcp.tool(description="永久删除用户的声纹(之后不再区分「我」和「他人」),不可恢复。先向用户确认。需要 admin。")
    def forget_voiceprint(ctx: Context) -> dict[str, Any]:
        return run(ctx, admin.forget_voiceprint)

    @mcp.tool(description="立即整理:不等定时任务,把还没整理的转写马上整理成摘要或交谈记忆,并更新今天的画像。可能需要几十秒。需要 admin。")
    def organize_now(ctx: Context) -> dict[str, Any]:
        return run(ctx, admin.organize_now)

    @mcp.tool(
        description="查看给其他 Agent 接入 Locket 的方式:local(本机)、lan(局域网)、tailscale(私网)、public(公网),"
        "每种的地址、是否可用、不可用的原因。client 可选 kiro、claude-code、cursor、vscode、codex、"
        "antigravity、workbuddy、doubao-work、xiaodou、muse、openclaw、windsurf、trae、gemini-cli、cherry-studio 或 other。需要 admin。"
    )
    def get_connection_options(ctx: Context, client: str | None = None) -> dict[str, Any]:
        return run(ctx, lambda p: admin.connection_options(p, client))

    @mcp.tool(
        description="为一个 Agent 客户端创建一份接入:scopes 是 read、write、delete 的组合(不能超过你自己的权限,不能含 admin),"
        "via 是接入方式。返回令牌、这个客户端的安装链接或命令(setup)、推荐提示词(prompt,中英文)。令牌只显示这一次。需要 admin。"
    )
    def create_connection(
        ctx: Context, client: str, scopes: list[str], via: str = "local", name: str = ""
    ) -> dict[str, Any]:
        return run(ctx, lambda p: admin.create_connection(p, client, scopes, via, name))

    @mcp.tool(description="列出你创建的接入:名称、客户端、接入方式、权限。不含令牌。需要 admin。")
    def list_connections(ctx: Context) -> dict[str, Any]:
        return run_wrapped(ctx, "connections", admin.list_connections)

    @mcp.tool(description="重新获取一份你创建的接入的配置:生成新令牌,旧令牌立即失效;via 可以换接入方式。需要 admin。")
    def rotate_connection(ctx: Context, name: str, via: str | None = None) -> dict[str, Any]:
        return run(ctx, lambda p: admin.rotate_connection(p, name, via))

    @mcp.tool(description="吊销一份你创建的接入,使用它的 Agent 立即失去访问权限。先向用户确认。需要 admin。")
    def revoke_connection(ctx: Context, name: str) -> dict[str, Any]:
        return run(ctx, lambda p: admin.revoke_connection(p, name))

    @mcp.tool(description="读取最近的管理操作记录:谁在什么时间改了什么。需要 admin。")
    def get_admin_log(ctx: Context, limit: int = 20) -> dict[str, Any]:
        return run_wrapped(ctx, "log", lambda p: admin.admin_log(p, limit))


# ---- HTTP 挂载 ----


class BearerGuard:
    """在进入 MCP 之前拒绝没有有效令牌的请求。"""

    def __init__(self, app: ASGIApp, verify: Verify) -> None:
        self.app = app
        self.verify = verify

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
            token = bearer_token(headers.get("authorization"))
            if not token or self.verify(token) is None:
                await _json_response(send, 401, {"error": "需要有效的 Bearer 令牌"})
                return
        await self.app(scope, receive, send)


async def _json_response(send: Send, status: int, body: dict[str, Any]) -> None:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json; charset=utf-8"), (b"www-authenticate", b"Bearer")],
        }
    )
    await send({"type": "http.response.body", "body": data})


def http_routes(mcp: MCPServer, verify: Verify, host: str) -> tuple[list[Route], AbstractAsyncContextManager[None]]:
    """返回挂到主应用上的 /mcp 路由,以及需要放进主应用生命周期的 session manager。

    关闭 SDK 按 Host 头的 DNS 重绑定检查:服务只监听本机时它只接受 localhost,经 Tailscale、局域网和公网隧道
    来的请求会被拒绝(421)。改由 BearerGuard 要求每个请求带有效令牌;重绑定攻击的网页拿不到令牌(需求 25.7)。
    """
    security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    sub = mcp.streamable_http_app(streamable_http_path="/mcp", transport_security=security, host=host)
    routes = [
        Route(r.path, endpoint=BearerGuard(r.endpoint, verify), methods=r.methods)  # type: ignore[attr-defined]
        for r in sub.routes
        if isinstance(r, Route)
    ]
    return routes, mcp.session_manager.run()
