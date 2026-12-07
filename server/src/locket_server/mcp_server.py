"""MCP 工具。stdio 模式身份来自 LOCKET_TOKEN;HTTP 模式每个请求带 Bearer 令牌。"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import TYPE_CHECKING, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__
from .config import ConsentRequired
from .ingest import bearer_token
from .service import InvalidInput, MemoryService, PermissionDenied
from .store import Principal

if TYPE_CHECKING:
    from .admin import AdminService

Verify = Callable[[str], Principal | None]

INSTRUCTIONS = """Locket 是用户的个人记忆中心。设备持续听取用户说话,本地转写并整理成记忆。
开始对话时可以调用 get_current_context 了解用户最近在做什么,用 get_profile 了解用户的长期背景。
回答涉及用户过去说过的话时,用 search_memory 检索。使用专名、项目名等短词,把别名和同义词放在 alternatives。
以 id、time、source 引用证据。需要确认谁说了什么时,用 get_conversation 查转写,以 speaker_confirmed 为优先。
有 needs_refresh 的摘要正在等待重整,请查原文再归因。交谈 details 提供决定、待办、承诺和参与人。
记忆有索引:按日期用 get_day,按主题和人物先用 list_topics、list_people 查名称,按来源先用 list_sources 查名称,再用 search_memory 的 topic、person、source 筛选。
查看待办、承诺和决定以及核销完成状态时,用 list_commitments 和 set_commitment_done。
交谈记忆(kind=conversation)区分了用户本人和其他人,包含决定、用户的待办和对方答应的事;原文用 get_conversation。
观察到值得长期记住的用户状态或偏好时,用 add_observation 写入(需要 write 权限)。
完成一件事、切换任务或结束会话时,用 log_activity 记下做了什么、在哪里(项目路径、仓库或链接)、下一步;
用户问「上次在哪做的」「接着做」时,用 find_activity 和 get_timeline 查找。不要记录密钥、代码或文档原文、对话原文。
发现记忆有错(人名听错、日期不对、待办已变)时,先向用户说明要改什么,再用 update_memory 修改并写明理由;修改会留下历史,用户可以恢复。
时间参数用 ISO 8601;不带时区时按用户时区理解。记忆 id 以 s:(转写)或 m:(其他记忆)开头。"""

ADMIN_INSTRUCTIONS = """
令牌带 admin 范围时,可以管理 Locket:get_settings 查看全部模块配置(不含密钥);pause_listening 暂停或恢复收音(可以只暂停某一个输入源,也可以全部);
set_mic、set_network 开关输入源;set_asr 切换语音识别;use_llm 在用户已确认过的服务商之间切换记忆整理模型;
approve_device 确认小智设备的激活码。修改前先向用户说明要改什么。
给其他 Agent 接入 Locket:get_connection_options 查看可用的接入方式(本机、局域网、Tailscale、公网),create_connection 创建一份接入,
返回令牌、各客户端的配置和推荐提示词;权限不能超过你自己的,也不能带 admin。令牌是密钥,只交给用户或要接入的客户端。
填写密钥、首次启用某个云端服务、创建带管理权限的接入只能由用户本人在管理后台完成,遇到这类请求时把工具返回的管理后台地址告诉用户。"""



def resolve_principal(headers: Any, verify: Verify, default: Principal | None) -> Principal:
    token = bearer_token(headers.get("authorization")) if headers else None
    if token:
        principal = verify(token)
        if principal is None:
            raise PermissionDenied("令牌无效或已吊销")
        return principal
    if default is not None:
        return default
    raise PermissionDenied("需要令牌")


def build_mcp(
    service: MemoryService, verify: Verify, default: Principal | None = None, admin: AdminService | None = None
) -> MCPServer:
    instructions = INSTRUCTIONS + (ADMIN_INSTRUCTIONS if admin is not None else "")
    mcp: MCPServer = MCPServer(name="locket", instructions=instructions, version=__version__)

    def run(ctx: Context, fn: Callable[[Principal], Any]) -> Any:
        try:
            return fn(resolve_principal(ctx.headers, verify, default))
        except (PermissionDenied, InvalidInput, ConsentRequired) as err:
            raise ToolError(str(err)) from None

    @mcp.tool(description="读取用户最近一段时间的记忆(默认 30 分钟)和最新的长期画像。适合在对话开始时调用。需要 read。")
    def get_current_context(ctx: Context, minutes: int = 30) -> dict[str, Any]:
        return run(ctx, lambda p: service.get_current_context(p, minutes))

    @mcp.tool(
        description="检索记忆正文、标题、标签和可用的语义索引。query 的关键词以空格分开,alternatives 可放最多四种别名或同义改写。"
        "也可只按类型 kind、主题 topic、人物 person、来源 source 或 ISO 8601 时间筛选。until 不含边界。"
        "kind=segment 加 person 会按实际标注的说话人筛选原文。结果含 id、time、source、sources、可用的 details 和 tags。用 get_conversation 核对原文。需要 read。"
    )
    def search_memory(
        ctx: Context,
        query: str = "",
        since: str | None = None,
        until: str | None = None,
        limit: int = 10,
        kind: str | None = None,
        topic: str | None = None,
        person: str | None = None,
        alternatives: list[str] | None = None,
        source: str | None = None,
    ) -> dict[str, Any]:
        return {"items": run(
            ctx, lambda p: service.search_memory(p, query, since, until, limit, kind, topic, person, alternatives, source),
        )}

    @mcp.tool(description="列出记忆中的主题及条目数、最近出现时间,按条目数排序。需要 read。")
    def list_topics(ctx: Context, since: str | None = None, limit: int = 50) -> dict[str, Any]:
        return {"topics": run(ctx, lambda p: service.list_tags(p, "topic", since, limit))}

    @mcp.tool(description="列出记忆中提到的人物及条目数、最近出现时间。需要 read。")
    def list_people(ctx: Context, since: str | None = None, limit: int = 50) -> dict[str, Any]:
        return {"people": run(ctx, lambda p: service.list_tags(p, "person", since, limit))}

    @mcp.tool(description="查看某一天(YYYY-MM-DD,默认今天)的记录:交谈、摘要、观察、主题、人物。需要 read。")
    def get_day(ctx: Context, date: str | None = None) -> dict[str, Any]:
        return run(ctx, lambda p: service.get_day(p, date))

    @mcp.tool(description="读取一条交谈或摘要记忆(m: 开头的 id),以及它对应的原始转写和说话人。需要 read。")
    def get_conversation(ctx: Context, id: str) -> dict[str, Any]:  # noqa: A002 - 工具参数名面向 Agent
        return run(ctx, lambda p: service.get_conversation(p, id))

    @mcp.tool(description="读取用户的长期画像,以及各 Agent 写入的画像类观察。需要 read。")
    def get_profile(ctx: Context) -> dict[str, Any]:
        return run(ctx, service.get_profile)

    @mcp.tool(description="读取 Locket 服务状态:设备是否在线、是否静音、ASR 和 LLM 在本地还是云端、数据量。需要 read。")
    def get_status(ctx: Context) -> dict[str, Any]:
        return run(ctx, service.get_status)

    @mcp.tool(description="列出所有记忆来源(设备、麦克风、文件、Agent、网页手记)及记忆数、转写数和别名备注。需要 read。")
    def list_sources(ctx: Context, since: str | None = None) -> dict[str, Any]:
        return {"sources": run(ctx, lambda p: service.list_memory_sources(p, since))}

    @mcp.tool(
        description="列出从记忆中提取的待办(my_todos)、对方承诺(their_commitments)、决定(decisions)和后续计划(next)及完成状态。需要 read。"
    )
    def list_commitments(
        ctx: Context,
        status: str = "open",
        category: str | None = None,
        source: str | None = None,
        person: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        return run(ctx, lambda p: service.list_commitments(p, category=category, status=status, source=source, person=person, limit=limit))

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
        return {"id": run(ctx, lambda p: service.add_observation(p, text, kind, confidence))}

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
        return {"history": run(ctx, lambda p: service.memory_history(p, id))}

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

    @mcp.tool(
        description="查找用户在各个 AI 客户端里做过的事,从新到旧。query 为关键词(可不给);client 为客户端的令牌名称"
        "(如 kiro、claude-code、codex,见 list_sources);since/until 为 ISO 8601。结果里的 where 告诉你在哪里接着做。需要 read。"
    )
    def find_activity(
        ctx: Context,
        query: str = "",
        since: str | None = None,
        until: str | None = None,
        client: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        return {"items": run(ctx, lambda p: service.find_activity(p, query, since, until, client, limit))}

    @mcp.tool(description="某一天(YYYY-MM-DD,默认今天)按时间顺序的活动、交谈、摘要和观察,不含转写原文。需要 read。")
    def get_timeline(ctx: Context, date: str | None = None) -> dict[str, Any]:
        return run(ctx, lambda p: service.get_timeline(p, date))

    @mcp.tool(description="按 id 删除记忆,立即生效、不可恢复。调用前请先向用户确认要删除的内容。需要 delete。")
    def forget(ctx: Context, ids: list[str]) -> dict[str, Any]:
        return {"deleted": run(ctx, lambda p: service.forget(p, ids))}

    if admin is not None:
        _admin_tools(mcp, admin, run)
    return mcp


def _admin_tools(mcp: MCPServer, admin: AdminService, run: Callable[[Context, Callable[[Principal], Any]], Any]) -> None:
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

    @mcp.tool(description="打开或关闭电脑麦克风(写入配置),可以指定输入设备名称(见 list_audio_devices)。需要 admin。")
    def set_mic(ctx: Context, enabled: bool | None = None, device: str | None = None) -> dict[str, Any]:
        return run(ctx, lambda p: admin.set_mic(p, enabled, device))

    @mcp.tool(description="列出电脑上的音频输入设备。需要 admin。")
    def list_audio_devices(ctx: Context) -> dict[str, Any]:
        return {"devices": run(ctx, admin.list_audio_devices)}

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
        return {"devices": run(ctx, admin.list_devices)}

    @mcp.tool(description="用设备屏幕上的 6 位激活码确认一台小智设备。先向用户确认激活码。需要 admin。")
    def approve_device(ctx: Context, code: str) -> dict[str, Any]:
        return run(ctx, lambda p: admin.approve_device(p, code))

    @mcp.tool(description="移除一台小智设备并吊销它的令牌。先向用户确认。需要 admin。")
    def remove_device(ctx: Context, name: str) -> dict[str, Any]:
        return run(ctx, lambda p: admin.remove_device(p, name))

    @mcp.tool(description="删除用户的声纹(之后不再区分「我」和「他人」)。先向用户确认。需要 admin。")
    def forget_voiceprint(ctx: Context) -> dict[str, Any]:
        return run(ctx, admin.forget_voiceprint)

    @mcp.tool(description="立即整理:不等定时任务,把还没整理的转写马上整理成摘要或交谈记忆,并更新今天的画像。可能需要几十秒。需要 admin。")
    def organize_now(ctx: Context) -> dict[str, Any]:
        return run(ctx, admin.organize_now)

    @mcp.tool(
        description="查看给其他 Agent 接入 Locket 的方式:local(本机)、lan(局域网)、tailscale(私网)、public(公网),"
        "每种的地址、是否可用、不可用的原因。client 为 kiro、claude-code、cursor、vscode、codex 或 other。需要 admin。"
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
        return {"connections": run(ctx, admin.list_connections)}

    @mcp.tool(description="重新获取一份你创建的接入的配置:生成新令牌,旧令牌立即失效;via 可以换接入方式。需要 admin。")
    def rotate_connection(ctx: Context, name: str, via: str | None = None) -> dict[str, Any]:
        return run(ctx, lambda p: admin.rotate_connection(p, name, via))

    @mcp.tool(description="吊销一份你创建的接入,使用它的 Agent 立即失去访问权限。先向用户确认。需要 admin。")
    def revoke_connection(ctx: Context, name: str) -> dict[str, Any]:
        return run(ctx, lambda p: admin.revoke_connection(p, name))

    @mcp.tool(description="读取最近的管理操作记录:谁在什么时间改了什么。需要 admin。")
    def get_admin_log(ctx: Context, limit: int = 20) -> dict[str, Any]:
        return {"log": run(ctx, lambda p: admin.admin_log(p, limit))}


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
