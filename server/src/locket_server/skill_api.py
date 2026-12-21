"""Stateless HTTPS+JSON Skill compatibility API backed by the MCP tool registry.

Allows Skill-only Agents (clients without MCP support, such as Xiaodou) to discover
authorized tool schemas and invoke the exact same handlers, auth checks, permission
boundaries, access logging, policy updates, and health notices as `/mcp`.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from typing import Any

import anyio.to_thread
from fastapi import APIRouter, Request
from fastapi.responses import Response
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError

from . import agent_access
from .errors import Utf8JSONResponse, json_error
from .ingest import bearer_token
from .mcp_server import request_lang
from .service import MemoryService
from .store import Principal

log = logging.getLogger(__name__)

Verify = Callable[[str], Principal | None]

MAX_SKILL_BODY = 4 * 1024 * 1024
_COMMON_TOOLS = (
    "get_my_permissions",
    "get_handoff",
    "report",
    "query_facts",
    "recall",
    "get_evidence",
    "list_todos",
    "create_todo",
    "update_todo",
)
_CODE_RE = re.compile(r"\[([a-z0-9_]+)\]\s*(.*)", re.DOTALL)
_PREFIX_RE = re.compile(r"^Error executing tool [^:]+:\s*")
_SUFFIX_RE = re.compile(r"\s*\(get_my_permissions\)\s*$")
_AUTH_HEADERS = {"WWW-Authenticate": "Bearer"}


class _SkillContext:
    """Minimal request context compatible with mcp_server.py's tool wrapper."""

    def __init__(self, request: Request) -> None:
        self.headers = {str(k).lower(): str(v) for k, v in request.headers.items()}
        self.session = None
        self.request = request


async def _authenticate(request: Request, verify: Verify) -> tuple[Principal | None, Response | None]:
    token = bearer_token(request.headers.get("authorization"))
    if not token:
        return None, json_error(401, "token_required", "需要有效的 Bearer 令牌", headers=_AUTH_HEADERS)
    principal = await anyio.to_thread.run_sync(verify, token)
    if principal is None:
        return None, json_error(401, "token_invalid", "令牌无效或已吊销", headers=_AUTH_HEADERS)
    return principal, None


def _parse_tool_error(exc: ToolError) -> tuple[int, str, str]:
    raw = _PREFIX_RE.sub("", str(exc)).strip()
    match = _CODE_RE.search(raw)
    if match:
        code = match.group(1)
        message = _SUFFIX_RE.sub("", match.group(2)).strip() or code
    else:
        code = "invalid_input"
        message = raw or "参数不合法"
    if code in {"token_required", "token_invalid"}:
        status = 401
    elif code in {"permission_denied", "owner_only", "consent_required"}:
        status = 403
    elif code == "not_found":
        status = 404
    elif code in {"conflict", "version_conflict"}:
        status = 409
    else:
        status = 400
    return status, code, message


async def _read_json_object(request: Request) -> tuple[dict[str, Any] | None, Response | None]:
    raw = await request.body()
    if len(raw) > MAX_SKILL_BODY:
        return None, json_error(413, "payload_too_large", "请求体过大")
    if not raw or not raw.strip():
        return {}, None
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None, json_error(400, "invalid_input", "请求体必须是有效的 JSON 对象")
    if not isinstance(parsed, dict):
        return None, json_error(400, "invalid_input", "请求体必须是 JSON 对象")
    return parsed, None


async def _invoke_tool(
    request: Request,
    mcp: MCPServer,
    service: MemoryService,
    principal: Principal,
    tool_name: str,
    arguments: dict[str, Any],
) -> Response:
    tool_manager = mcp._tool_manager  # noqa: SLF001 - reuse the single MCP tool registry
    if tool_manager.get_tool(tool_name) is None:
        return json_error(404, "tool_not_found", f"未知工具: {tool_name}")
    perms = await anyio.to_thread.run_sync(service.mcp_permissions, principal)
    allowed = perms["allowed_tools"]
    if tool_name not in allowed:
        await anyio.to_thread.run_sync(agent_access.record, service.store, principal, tool_name, "denied")
        return json_error(
            403,
            "permission_denied",
            f"当前令牌无权调用工具 {tool_name}，请先调用 get_my_permissions 查看 allowed_tools",
        )
    try:
        result = await tool_manager.call_tool(
            tool_name,
            arguments,
            context=_SkillContext(request),  # type: ignore[arg-type]
            convert_result=False,
        )
    except UnexpectedToolError:
        log.exception("Skill API tool %s crashed", tool_name)
        return json_error(500, "internal_error", "工具执行失败")
    except ToolError as exc:
        status, code, message = _parse_tool_error(exc)
        headers = _AUTH_HEADERS if status == 401 else None
        return json_error(status, code, message, headers=headers)
    return Utf8JSONResponse(result)


def skill_router(mcp: MCPServer, service: MemoryService, verify: Verify) -> APIRouter:
    """Mount stateless HTTPS+JSON routes at /api/skill/* (Bearer token only)."""
    router = APIRouter(prefix="/api/skill")

    @router.get("/tools", include_in_schema=False)
    async def list_skill_tools(request: Request) -> Response:
        principal, err = await _authenticate(request, verify)
        if err is not None or principal is None:
            return err or json_error(401, "token_required", "需要有效的 Bearer 令牌", headers=_AUTH_HEADERS)
        perms = await anyio.to_thread.run_sync(service.mcp_permissions, principal)
        allowed = perms["allowed_tools"]
        available = {t.name: t for t in mcp._tool_manager.list_tools()}  # noqa: SLF001
        ordered = [
            available[name]
            for name in dict.fromkeys((*_COMMON_TOOLS, *allowed))
            if name in allowed and name in available
        ]
        return Utf8JSONResponse({
            "principal": principal.name,
            "api_base": "/api/skill",
            "allowed_tools": allowed,
            "tools": [
                {
                    "name": tool.name,
                    "description": tool.description or "",
                    "parameters": tool.parameters,
                }
                for tool in ordered
            ],
        })

    @router.get("/permissions", include_in_schema=False)
    async def skill_permissions(
        request: Request,
        lang: str = "",
        known_policy_version: str = "",
    ) -> Response:
        principal, err = await _authenticate(request, verify)
        if err is not None or principal is None:
            return err or json_error(401, "token_required", "需要有效的 Bearer 令牌", headers=_AUTH_HEADERS)
        chosen_lang = lang.strip() or request_lang(request.headers)
        return await _invoke_tool(
            request,
            mcp,
            service,
            principal,
            "get_my_permissions",
            {"lang": chosen_lang, "known_policy_version": known_policy_version},
        )

    @router.post("/tools/{tool_name}", include_in_schema=False)
    async def call_skill_tool(tool_name: str, request: Request) -> Response:
        principal, err = await _authenticate(request, verify)
        if err is not None or principal is None:
            return err or json_error(401, "token_required", "需要有效的 Bearer 令牌", headers=_AUTH_HEADERS)
        body, body_err = await _read_json_object(request)
        if body_err is not None or body is None:
            return body_err or json_error(400, "invalid_input", "请求体必须是 JSON 对象")
        return await _invoke_tool(request, mcp, service, principal, tool_name, body)

    @router.post("/call", include_in_schema=False)
    async def call_skill_alias(request: Request) -> Response:
        principal, err = await _authenticate(request, verify)
        if err is not None or principal is None:
            return err or json_error(401, "token_required", "需要有效的 Bearer 令牌", headers=_AUTH_HEADERS)
        body, body_err = await _read_json_object(request)
        if body_err is not None or body is None:
            return body_err or json_error(400, "invalid_input", "请求体必须是 JSON 对象")
        tool_name = body.get("tool")
        if not isinstance(tool_name, str) or not tool_name.strip():
            return json_error(400, "invalid_input", "缺少有效的 tool 字段")
        arguments = body.get("arguments", {})
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return json_error(400, "invalid_input", "arguments 必须是 JSON 对象")
        return await _invoke_tool(request, mcp, service, principal, tool_name.strip(), arguments)

    return router
