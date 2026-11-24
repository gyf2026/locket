"""MCP 工具。stdio 模式身份来自 LOCKET_TOKEN;HTTP 模式每个请求带 Bearer 令牌。"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__
from .ingest import bearer_token
from .service import InvalidInput, MemoryService, PermissionDenied
from .store import Principal

Verify = Callable[[str], Principal | None]

INSTRUCTIONS = """Locket 是用户的个人记忆中心。设备持续听取用户说话,本地转写并整理成记忆。
开始对话时可以调用 get_current_context 了解用户最近在做什么,用 get_profile 了解用户的长期背景。
回答涉及用户过去说过的话时,用 search_memory 检索,并说明时间和来源。
记忆有索引:按日期用 get_day,按主题和人物先用 list_topics、list_people 查名称,再用 search_memory 的 topic、person 筛选。
交谈记忆(kind=conversation)区分了用户本人和其他人,包含决定、用户的待办和对方答应的事;原文用 get_conversation。
观察到值得长期记住的用户状态或偏好时,用 add_observation 写入(需要 write 权限)。
时间参数用 ISO 8601;不带时区时按用户时区理解。记忆 id 以 s:(转写)或 m:(其他记忆)开头。"""

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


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


def build_mcp(service: MemoryService, verify: Verify, default: Principal | None = None) -> MCPServer:
    mcp: MCPServer = MCPServer(name="locket", instructions=INSTRUCTIONS, version=__version__)

    def run(ctx: Context, fn: Callable[[Principal], Any]) -> Any:
        try:
            return fn(resolve_principal(ctx.headers, verify, default))
        except (PermissionDenied, InvalidInput) as err:
            raise ToolError(str(err)) from None

    @mcp.tool(description="读取用户最近一段时间的记忆(默认 30 分钟)和最新的长期画像。适合在对话开始时调用。需要 read。")
    def get_current_context(ctx: Context, minutes: int = 30) -> dict[str, Any]:
        return run(ctx, lambda p: service.get_current_context(p, minutes))

    @mcp.tool(
        description="检索记忆,结果从新到旧。query 为关键词,多个词用空格分开表示都要出现;可以不给 query,"
        "只按 kind(segment/summary/conversation/observation/profile)、topic、person 筛选。"
        "topic 和 person 的取值见 list_topics、list_people。since/until 为 ISO 8601。"
        "转写分段带 speaker:me 是用户本人,other 是其他人。需要 read。"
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
    ) -> dict[str, Any]:
        return {
            "items": run(ctx, lambda p: service.search_memory(p, query, since, until, limit, kind, topic, person))
        }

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

    @mcp.tool(description="列出所有记忆来源(设备、麦克风、文件、Agent)及条目数。需要 read。")
    def list_sources(ctx: Context) -> dict[str, Any]:
        return {"sources": run(ctx, service.list_sources)}

    @mcp.tool(
        description="写入你观察到的用户状态或偏好。kind 为 observation(一般观察)或 profile(长期画像)。"
        "来源自动记为你的令牌名称。confidence 为 0 到 1。需要 write。"
    )
    def add_observation(
        ctx: Context, text: str, kind: str = "observation", confidence: float | None = None
    ) -> dict[str, Any]:
        return {"id": run(ctx, lambda p: service.add_observation(p, text, kind, confidence))}

    @mcp.tool(description="按 id 删除记忆,立即生效、不可恢复。调用前请先向用户确认要删除的内容。需要 write。")
    def forget(ctx: Context, ids: list[str]) -> dict[str, Any]:
        return {"deleted": run(ctx, lambda p: service.forget(p, ids))}

    return mcp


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

    监听回环地址时启用 SDK 的 DNS 重绑定防护;监听局域网时关闭它(Host 头是局域网 IP),由令牌保护。
    """
    security = (
        None
        if host in LOOPBACK_HOSTS
        else TransportSecuritySettings(enable_dns_rebinding_protection=False)
    )
    sub = mcp.streamable_http_app(streamable_http_path="/mcp", transport_security=security, host=host)
    routes = [
        Route(r.path, endpoint=BearerGuard(r.endpoint, verify), methods=r.methods)  # type: ignore[attr-defined]
        for r in sub.routes
        if isinstance(r, Route)
    ]
    return routes, mcp.session_manager.run()
