"""管理后台的 REST 接口和 OpenRouter 登录回调。

身份:本机回环地址且没有转发头的请求是用户本人(owner),但 Host 必须是 localhost、127.0.0.1 或 [::1],
防止 DNS 重绑定(恶意网站把自己的域名解析到 127.0.0.1)。其他请求需要带 admin 范围的 Bearer 令牌。

写操作(POST)必须带 X-Locket-Admin: 1。跨站表单加不了自定义请求头,跨站 fetch 会触发预检,
而服务端不返回 CORS 头,所以别的网站无法替用户发起修改。Origin 存在时还必须与 Host 一致。
"""

from __future__ import annotations

import asyncio
import html
import json
import platform
import re
import secrets
import socket
import tempfile
import time
from pathlib import Path
from collections.abc import AsyncIterator, Callable
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import journal_projects
from .admin import _UNSET, OWNER, AdminService, OwnerOnly, UpstreamError
from .config import (
    SESSION_COOKIE,
    SESSION_TTL_S,
    ConsentRequired,
    UpdateConfig,
    make_session,
    verify_password,
    verify_session,
)
from .errors import Utf8JSONResponse, code_for_status, json_error
from .context.api import context_routes
from . import journal_tasks
from . import agent_access
from .pagination import DEFAULT_LIMIT, clamp_limit, clamp_offset, page
from .updater import apply_mirror
from .ingest import bearer_token
from .permissions import describe_permissions, has_any_read, has_scope
from .service import InvalidInput, MemoryService, PermissionDenied
from .store import Principal, Store
from .network import is_local_request

LOOPBACK_NAMES = {"localhost", "127.0.0.1", "[::1]"}
# 状态流每 2 秒推一次;同时开着的多个页面共用这份时间内的同一份快照,不各算一遍。
EVENTS_SNAPSHOT_TTL_S = 1.5
WEB_DIR = Path(__file__).resolve().parent / "web"
# 页面只加载自己的脚本和样式;录音页需要连接 WebSocket
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self' ws: wss:; media-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
PAGE_HEADERS = {"Content-Security-Policy": CSP, "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
WRITE_HEADER = "x-locket-admin"
MAX_BODY = 64 * 1024
MAX_ASK_BODY = 512 * 1024
OAUTH_COOKIE = "locket-openrouter-state"

Handler = Callable[[Principal, dict[str, Any]], Any]


class ApiError(Exception):
    """管理后台接口的错误。`code` 是稳定错误码;`extra` 里的旧字段(need_token 等)保留一个版本。"""

    def __init__(self, status: int, message: str, code: str | None = None, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.code = code or code_for_status(status)
        self.extra = extra


def host_name(host_header: str) -> str:
    """Host 头去掉端口。IPv6 保留方括号。"""
    host = host_header.strip().lower()
    if host.startswith("["):
        return host.split("]", 1)[0] + "]"
    return host.rsplit(":", 1)[0] if ":" in host else host


def _current_password_hash(request: Request) -> str:
    provider = getattr(request.app.state, "password_hash", None)
    try:
        return str(provider() if callable(provider) else (provider or ""))
    except Exception:  # noqa: BLE001
        return ""


def has_console_session(request: Request) -> bool:
    pw_hash = _current_password_hash(request)
    return bool(pw_hash and verify_session(request.cookies.get(SESSION_COOKIE, ""), pw_hash))


def resolve_admin(request: Request, store: Store) -> Principal:
    """解析管理后台身份(WP10a)。

    显式凭据优先，禁止无效令牌回退到控制台会话或本机本人身份。
    设过控制台密码后,本机回环也不再免密直接 owner(但 CLI/服务端直连不受影响);
    未设密码时允许本机回环直接作为 owner 完成首次初始化,避免锁死。
    """
    client = request.client.host if request.client else None
    token = bearer_token(request.headers.get("authorization"))
    require_token = getattr(request.app.state, "require_access_token", lambda: False)()
    pw_hash = _current_password_hash(request)
    if "authorization" in request.headers and not token:
        raise ApiError(401, "需要有效的 Bearer 令牌", "token_required", need_token=True)
    if token:
        found = store.verify_token(token)
        if found is None:
            raise ApiError(401, "令牌无效或已吊销", "token_required", need_token=True)
        if found.bounded or "admin" not in found.scopes:
            raise ApiError(403, f"令牌 {found.name} 没有 admin 权限", "permission_denied", params={"scope": "admin"})
        return found
    if has_console_session(request):
        return OWNER
    if pw_hash:
        raise ApiError(401, "请先登录控制台或使用 admin 令牌", "session_required", need_login=True)
    if not require_token and is_local_request(client, request.headers):
        if host_name(request.headers.get("host", "")) not in LOOPBACK_NAMES:
            raise ApiError(403, "请用 http://localhost:<端口>/ 打开管理后台", "host_not_allowed")
        return OWNER
    raise ApiError(401, "从其他设备访问管理后台需要带 admin 范围的令牌", "token_required", need_token=True)


def check_write(request: Request) -> None:
    if request.headers.get(WRITE_HEADER) != "1":
        raise ApiError(403, "缺少 X-Locket-Admin 请求头", "csrf_header_missing")
    origin = request.headers.get("origin")
    if origin and urlparse(origin).netloc.lower() != request.headers.get("host", "").lower():
        raise ApiError(403, "跨站请求被拒绝", "cross_origin_denied")


async def _body(request: Request, max_bytes: int = MAX_BODY) -> dict[str, Any]:
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > max_bytes:
            raise ApiError(413, "请求太大", "payload_too_large")
        raw.extend(chunk)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        raise ApiError(400, "请求体应为 JSON", "invalid_json") from None
    if not isinstance(data, dict):
        raise ApiError(400, "请求体应为 JSON 对象", "invalid_json")
    return data


def _error(status: int, message: str, code: str | None = None, **extra: Any) -> JSONResponse:
    """统一错误响应:`code` 稳定,`error` 字符串和旧字段保留一个版本(需求 28.1、28.2)。"""
    return json_error(status, code or code_for_status(status), message, extra=extra)


def _failure(err: Exception) -> JSONResponse:
    """把业务异常转成统一错误响应。"""
    if isinstance(err, ApiError):
        return _error(err.status, str(err), err.code, **err.extra)
    if isinstance(err, OwnerOnly):
        return _error(403, str(err), "owner_only", owner_only=True)
    if isinstance(err, PermissionDenied):
        return _error(403, str(err), getattr(err, "code", "permission_denied"))
    if isinstance(err, ConsentRequired):
        return _error(400, str(err), "consent_required", consent_required=True)
    if isinstance(err, UpstreamError):
        return _error(502, str(err), "upstream_error")
    if isinstance(err, InvalidInput):
        return _error(400, str(err), getattr(err, "code", None) or "invalid_input")
    return _error(400, str(err), "invalid_input")


async def _call(request: Request, store: Store, fn: Handler, write: bool, max_body: int = MAX_BODY) -> Response:
    async def run(p: Principal, body: dict[str, Any]) -> Any:
        return await run_in_threadpool(fn, p, body)

    return await _call_async(request, store, run, write, max_body=max_body)


async def _call_async(
    request: Request, store: Store, fn: Any, write: bool = True, max_body: int = MAX_BODY,
) -> Response:
    """鉴权、写操作检查、错误转换。fn(p, body) 是协程;二进制接口自己读取请求体。"""
    try:
        p = resolve_admin(request, store)
        if write:
            check_write(request)
            body = (
                {}
                if request.headers.get("content-type", "").startswith("application/octet-stream")
                else await _body(request, max_bytes=max_body)
            )
        else:
            body = dict(request.query_params)
        result = await fn(p, body)
    except (ApiError, OwnerOnly, UpstreamError, PermissionDenied, ConsentRequired, InvalidInput, ValueError, TypeError) as err:
        return _failure(err)
    if isinstance(result, Response):
        return result
    return Utf8JSONResponse(result if isinstance(result, dict) else {"items": result})


def _limit_offset(body: dict[str, Any]) -> tuple[int, int]:
    """列表接口统一的 limit / offset(需求 28.4):默认 20,上限 100。"""
    return clamp_limit(body.get("limit", DEFAULT_LIMIT)), clamp_offset(body.get("offset", 0))


def _ids(body: dict[str, Any]) -> list[str]:
    ids = body.get("ids")
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise InvalidInput("ids 应为字符串列表")
    return ids


def _bool(body: dict[str, Any], key: str) -> bool | None:
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, bool):
        raise InvalidInput(f"{key} 应为 true 或 false")
    return value


def _str(body: dict[str, Any], key: str) -> str | None:
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise InvalidInput(f"{key} 应为字符串")
    return value


def _int(body: dict[str, Any], key: str) -> int:
    value = body.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise InvalidInput(f"{key} 应为整数")
    return value


def _list(body: dict[str, Any], key: str) -> list[str] | None:
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise InvalidInput(f"{key} 应为字符串列表")
    return value


def _int_list(body: dict[str, Any], key: str) -> list[int] | None:
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, list) or any(not isinstance(v, int) or isinstance(v, bool) for v in value):
        raise InvalidInput(f"{key} 应为整数列表")
    return value


def _opt_int(body: dict[str, Any], key: str) -> int | None:
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise InvalidInput(f"{key} 应为整数")
    return value


def _query_opt_int(body: dict[str, Any], key: str) -> int | None:
    value = body.get(key)
    if value is None or value == "":
        return None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    raise InvalidInput(f"{key} 应为整数")


def _opt_float(body: dict[str, Any], key: str) -> float | None:
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise InvalidInput(f"{key} 应为数字")
    return float(value)


def _bool_req(body: dict[str, Any], key: str) -> bool:
    value = body.get(key)
    if not isinstance(value, bool):
        raise InvalidInput(f"{key} 应为 true 或 false")
    return value


def _opt_fallback(body: dict[str, Any]) -> Any:
    if "fallback" not in body:
        return _UNSET
    value = body.get("fallback")
    if value is not None and not isinstance(value, dict):
        raise InvalidInput("fallback 应为对象或 null")
    return value


def _decisions_list(body: dict[str, Any], key: str) -> list[dict[str, Any]] | None:
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise InvalidInput(f"{key} 应为决定对象列表")
    return value


def _update_memory(service: MemoryService, p: Principal, b: dict[str, Any]) -> dict[str, Any]:
    return service.update_memory(
        p, str(b.get("id", "")), _str(b, "text"), _str(b, "title"), _list(b, "decisions"), _list(b, "my_todos"),
        _list(b, "their_commitments"), _list(b, "topics"), _list(b, "people"), _str(b, "reason") or "",
        where=_str(b, "where"), next_steps=_list(b, "next_steps"), user_edit=True,
    )  # fmt: skip


def _require_owner(p: Principal, what: str) -> None:
    if "owner" not in p.scopes:
        raise OwnerOnly(f"{what}只能由用户本人在管理后台完成")


def _auto_decide_reviews(admin: AdminService, service: MemoryService, p: Principal, b: dict[str, Any]) -> dict[str, Any]:
    from .context.review import auto_decide_reviews
    admin._admin(p)
    org = getattr(admin.rt, "context_organizer", None)
    chat = (getattr(org, "chat", None) if org is not None else None) or getattr(admin.rt, "chat", None)
    limit = _opt_int(b, "limit") or 30
    res = auto_decide_reviews(service.context, p, chat, limit=limit)
    admin.store.add_admin_log(
        p.name, "auto_decide_reviews",
        f"processed={res['processed']} confirmed={res['confirmed']} rejected={res['rejected']} kept={res['kept']}",
    )
    return {"ok": True, **res}


def admin_routes(admin: AdminService, service: MemoryService) -> list[tuple[str, str, Handler]]:
    """(方法, 路径, 处理函数)。GET 的参数来自查询字符串,POST 来自 JSON。"""
    from . import health
    from .permissions import MANAGER_SCOPES

    a, s = admin, service

    def creation_scopes(p, b):
        scopes = _list(b, "scopes")
        if "preset" not in b:
            return scopes or []
        if b["preset"] != "manager":
            raise InvalidInput("未知权限预设")
        a._owner(p, "指定管理 Agent")
        if "scopes" in b:
            raise InvalidInput("权限预设和自定义权限不能同时传入")
        return sorted(MANAGER_SCOPES)

    def settings(p, _):
        with a._model_lock:
            return {**a.get_settings(p), "settings_version": a.settings_version()}


    def log(p: Principal, b: dict[str, Any]) -> dict[str, Any]:
        limit, offset = _limit_offset(b)
        return {**page(a.admin_log(p, limit + 1, offset), limit, offset), "timezone": s.tz_name()}

    def trash(p: Principal, b: dict[str, Any]) -> dict[str, Any]:
        limit, offset = _limit_offset(b)
        return {**s.list_trash(p, limit, offset), "timezone": s.tz_name()}

    def search(p: Principal, b: dict[str, Any]) -> dict[str, Any]:
        from .input_dimensions import parse_filters
        limit, offset = _limit_offset(b)
        res = s.search_memory_page(
            p, b.get("q", ""), b.get("since"), b.get("until"), limit, b.get("kind") or None,
            b.get("topic") or None, b.get("person") or None, source=b.get("source") or None, offset=offset,
            filters=parse_filters(b.get("filters")),
        )
        return {**res, "timezone": s.tz_name()}

    def source_search(p: Principal, b: dict[str, Any]) -> dict[str, Any]:
        from . import input_access
        from .journal_browse import _can_read_materials

        a._admin(p)
        query = (_str(b, "q") or "").strip()[:500]
        limit, offset = _limit_offset(b)
        if not query or p.bounded:
            return {"items": [], "has_more": False}
        sections = []
        if _can_read_materials(p):
            sections.append("""SELECT 'material:'||m.id id, m.source_client source, m.body,
                m.occurred_at event_at FROM ctx_materials m WHERE m.source_type<>'voice' AND
                (? OR (m.sensitivity='normal' AND NOT EXISTS (
                    SELECT 1 FROM ctx_evidence v JOIN ctx_facts f ON f.id=v.fact_id
                    WHERE v.material_id=m.id AND f.sensitivity<>'normal')))""")
        params = [s.context.visibility(p).sensitive] if sections else []
        if a._images_enabled() and "owner" in p.scopes:
            sections.append("SELECT 'input:'||e.id, a.path, e.body, coalesce(e.occurred_at,e.received_at)"
                            + input_access.ACTIVE + " JOIN input_events e ON e.version=v.id WHERE "
                            + input_access.CURRENT)
        if not sections:
            return {"items": [], "has_more": False}
        sql = "WITH records(id,source,body,event_at) AS (" + " UNION ALL ".join(sections) + """)
            SELECT * FROM records WHERE instr(lower(body),lower(?)) OR instr(lower(source),lower(?))
            ORDER BY event_at DESC,id DESC LIMIT ? OFFSET ?"""
        rows = s.store._query(sql, [*params, query, query, limit + 1, offset])
        return {"items": [dict(row) for row in rows[:limit]], "has_more": len(rows) > limit}

    def journal_timeline(p: Principal, b: dict[str, Any]) -> dict[str, Any]:
        from .journal_browse import timeline

        limit, offset = _limit_offset(b)
        return timeline(
            s, p, min(limit, 100), offset, date=_str(b, "date") or "", query=(_str(b, "q") or "")[:200],
            kind=_str(b, "kind") or "", topic=_str(b, "topic") or "", person=_str(b, "person") or "",
            source=_str(b, "source") or "", recordings=_str(b, "recordings") == "1",
            include_done=_str(b, "include_done") == "1",
        )

    def journal_agents(p: Principal, b: dict[str, Any]) -> dict[str, Any]:
        from .journal_browse import agent_index

        limit, offset = _limit_offset(b)
        return agent_index(
            s, p, min(limit, 100), offset, agent=_str(b, "agent") or "", kind=_str(b, "kind") or "",
            topic=(_str(b, "topic") or "") if "topic" in b else None,
            exclude_projects=str(b.get("exclude_projects", "")) == "1",
        )

    def agent_materials(p: Principal, b: dict[str, Any]) -> dict[str, Any]:
        limit, offset = _limit_offset(b)
        return s.journal_agent_materials(
            p, limit, offset, date=_str(b, "date") or "", modern=str(b.get("modern", "")) == "1",
        )

    def project_history(p: Principal, b: dict[str, Any]) -> dict[str, Any]:
        from .journal_browse import project_timeline

        limit, offset = _limit_offset(b)
        entity_id = _query_opt_int(b, "id")
        if entity_id is None:
            raise InvalidInput("请提供项目 id")
        return project_timeline(s, p, entity_id, limit, offset)

    def project_detail(p: Principal, b: dict[str, Any]) -> dict[str, Any]:
        limit, offset = _limit_offset({"limit": 100, **b})
        return a.get_project_detail(p, b.get("id"), limit=limit, offset=offset)

    def journal_project_detail(p: Principal, b: dict[str, Any]) -> dict[str, Any]:
        limit, offset = _limit_offset(b)
        return journal_projects.detail(
            s, p, _str(b, "id") or "", limit, offset,
            session=_str(b, "session") or None,
            session_agent=_str(b, "agent") if "agent" in b else None,
        )

    def segments(p: Principal, b: dict[str, Any]) -> dict[str, Any]:
        res = s.transcript_page(
            p, str(b.get("since", "")), str(b.get("until", "")), clamp_offset(b.get("offset", 0)),
            source=_str(b, "source") or None, newest_first=_str(b, "newest") == "1",
        )
        return {**res, "timezone": s.tz_name()}

    def forget_ids(p: Principal, b: dict[str, Any]) -> dict[str, Any]:
        ids = _ids(b)
        a._require_batch_password(p, b, len(ids))
        return {"deleted": s.forget(p, ids)}

    def purge_trash(p: Principal, b: dict[str, Any]) -> dict[str, Any]:
        ids = _int_list(b, "ids")
        return s.purge_trash(p, ids, check_count=lambda count: a._require_batch_password(p, b, count))

    def forget_range(p: Principal, b: dict[str, Any]) -> dict[str, Any]:
        _require_owner(p, "按时间范围删除")
        preview = s.preview_delete_range(p, str(b.get("since", "")), str(b.get("until", "")))
        counts = preview.get("counts") or {}
        a._require_batch_password(p, b, sum(int(v) for v in counts.values()))
        return {"deleted": s.delete_range(p, str(b.get("since", "")), str(b.get("until", "")))}

    return context_routes(s) + [
        ("GET", "/agents/access", lambda p, b: agent_access.controls(a, p, b)),
        ("POST", "/agents/access", lambda p, b: agent_access.controls(a, p, b, write=True)),
        ("GET", "/agents/sharing", lambda p, b: agent_access.sharing(a, p, b)),
        ("POST", "/agents/sharing", lambda p, b: agent_access.sharing(a, p, b, write=True)),
        ("GET", "/session", lambda p, b: {
            "can_delete_day": {"owner", "delete"} <= p.scopes,
            "can_set_password": "owner" in p.scopes,
            "password_set": bool(getattr(a.rt.cfg, "password_hash", "")),
        }),
        ("GET", "/settings", settings),
        ("GET", "/management", lambda p, b: {
            "name": p.name, "scopes": sorted(p.scopes), "owner": "owner" in p.scopes,
            "mode": "serve", "restart_needed": a.rt.pending_restart(),
            "manager_scopes": sorted(MANAGER_SCOPES),
            **({"server": {"name": socket.gethostname(), "platform": platform.system()}}
               if "owner" in p.scopes else {}),
        }),
        ("GET", "/health", lambda p, b: health.read(
            a.store, p, int(b["after"]) if "after" in b else None, int(b.get("limit", 30)))),
        ("POST", "/health/respond", lambda p, b: health.respond(
            a.store, p, _int(b, "id"), _int(b, "version"), _str(b, "action"),
            _int(b, "seconds") if "seconds" in b else 3600)),
        ("GET", "/organize/failures", lambda p, b: a.failed_materials(s, p, offset=clamp_offset(b.get("offset", 0)))),
        ("POST", "/organize/retry", lambda p, b: health.retry(
            a.store, p, _str(b, "operation_id") or "", _opt_int(b, "material_id"), _opt_int(b, "version"))),
        ("GET", "/connections/grants", lambda p, b: a.list_agent_grants(p)),
        ("GET", "/overview", lambda p, b: a.console_overview(p)),
        ("GET", "/doctor", lambda p, b: a.doctor(p, probe=str(b.get("probe", "")).lower() in {"1", "true", "yes"})),
        ("GET", "/log", log),
        # 输入源
        ("GET", "/audio/devices", lambda p, b: a.list_audio_devices(p)),
        ("POST", "/mic", lambda p, b: a.set_mic(p, _bool(b, "enabled"), _str(b, "device"), _bool(b, "auto_start"))),
        ("POST", "/listening", lambda p, b: a.pause_listening(p, bool(_bool(b, "paused")), _str(b, "source"))),
        ("POST", "/features/search-model", lambda p, b: a.switch_search_model(
            p, _str(b, "directory"), _str(b, "version"))),
        ("GET", "/features", lambda p, b: a.feature_status(p)),
        ("POST", "/features/prepare", lambda p, b: a.preparation.request(
            p, _str(b, "action") or "preview", _str(b, "version") or "", _str(b, "operation_id") or "",
            scenes=_list(b, "scenes"), enabled=_list(b, "enabled"), disabled=_list(b, "disabled"), semantic=bool(_bool(b, "semantic")),
            recommended=bool(_bool(b, "recommended")))),
        ("POST", "/features", lambda p, b: a.set_features(
            p, _list(b, "scenes"), _list(b, "enabled"), _list(b, "narrators"), _bool(b, "insights"), _list(b, "disabled"))),
        ("POST", "/narrate", lambda p, b: a.narrate(p, _str(b, "text"))),
        ("GET", "/inputs", lambda p, b: a.list_input_roots(p)),
        ("POST", "/inputs", lambda p, b: a.register_input_root(p, _str(b, "path") or "")),
        ("GET", "/evidence/links", lambda p, b: a.list_evidence_links(p, _str(b, "kind") or "", _str(b, "id") or "")),
        ("POST", "/evidence/links", lambda p, b: a.create_evidence_link(
            p,
            _str(b, "src_kind") or "",
            _str(b, "src_id") or "",
            _str(b, "dst_kind") or "",
            _str(b, "dst_id") or "",
            relation=_str(b, "relation") or "references",
            note=_str(b, "note") or "",
        )),
        ("GET", "/insights", lambda p, b: a.list_insights(
            p, offset=_query_opt_int(b, "offset") or 0, overview_tz=s.tz if b.get("view") == "overview" else None,
            entity_id=_query_opt_int(b, "entity_id"), limit=_query_opt_int(b, "limit") or 10,
        )),
        ("POST", "/insights/refresh", lambda p, b: a.refresh_insights(p, async_mode=bool(_bool(b, "async")))),
        ("POST", "/context/review/auto_decide", lambda p, b: _auto_decide_reviews(a, s, p, b)),
        ("POST", "/merge", lambda p, b: a.set_merge(p, _bool(b, "enabled"), b.get("min_similarity"))),
        ("POST", "/network", lambda p, b: a.set_network(p, bool(_bool(b, "enabled")))),
        # 语音识别
        ("GET", "/asr/recommend", lambda p, b: a.asr_recommendation(p, str(b.get("language", "")))),
        ("POST", "/asr/local", lambda p, b: a.set_asr_local(
            p, str(b.get("model", "")), _str(b, "language"), _str(b, "mirror"))),  # fmt: skip
        ("POST", "/asr/use", lambda p, b: a.use_asr(p, str(b.get("provider", "")))),
        ("POST", "/asr/mirror", lambda p, b: a.set_asr_mirror(p, str(b.get("mirror", "")))),
        ("POST", "/asr/cloud", lambda p, b: a.configure_asr_cloud(
            p, str(b.get("provider", "")), str(b.get("model", "")), _str(b, "base_url"), _str(b, "api_key"),
            bool(_bool(b, "consent")))),  # fmt: skip
        # 记忆整理
        ("POST", "/llm/models", lambda p, b: a.list_llm_models(
            p, str(b.get("provider", "")), _str(b, "base_url"), _str(b, "api_key"),
            reuse_endpoint=_str(b, "reuse_endpoint"), fallback=bool(_bool(b, "fallback")))),  # fmt: skip
        ("POST", "/llm/test", lambda p, b: a.test_llm(
            p, str(b.get("provider", "")), str(b.get("model", "")), _str(b, "base_url"), _str(b, "api_key"),
            reuse_endpoint=_str(b, "reuse_endpoint"), fallback=bool(_bool(b, "fallback")))),  # fmt: skip
        ("POST", "/llm", lambda p, b: a.configure_llm(
            p, str(b.get("provider", "")), str(b.get("model", "")), _str(b, "base_url"), _str(b, "api_key"),
            bool(_bool(b, "consent")), fallback=_opt_fallback(b),
            context_window=_opt_int(b, "context_window"), output_tokens=_opt_int(b, "output_tokens"))),  # fmt: skip
        ("POST", "/llm/use", lambda p, b: a.use_llm(p, str(b.get("provider", "")), _str(b, "model"))),
        ("POST", "/llm/disable", lambda p, b: a.disable_llm(p)),
        ("POST", "/routes", lambda p, b: a.configure_model_route(
            p,
            str(b.get("task", "")),
            str(b.get("mode", "")),
            provider=str(b.get("provider", "")),
            model=str(b.get("model", "")),
            base_url=_str(b, "base_url"),
            api_key=_str(b, "api_key"),
            consent=bool(_bool(b, "consent")),
            context_window=_opt_int(b, "context_window") or 0,
            output_tokens=_opt_int(b, "output_tokens") or 0,
            fallback=_opt_fallback(b),
        )),
        ("POST", "/routes/models", lambda p, b: a.list_route_models(
            p,
            str(b.get("task", "")),
            str(b.get("mode", "same_endpoint")),
            provider=str(b.get("provider", "")),
            base_url=_str(b, "base_url"),
            api_key=_str(b, "api_key"),
            reuse_endpoint=_str(b, "reuse_endpoint"),
            fallback=bool(_bool(b, "fallback")),
        )),
        ("POST", "/routes/test", lambda p, b: a.test_route_model(
            p,
            str(b.get("task", "")),
            str(b.get("mode", "same_endpoint")),
            str(b.get("model", "")),
            provider=str(b.get("provider", "")),
            base_url=_str(b, "base_url"),
            api_key=_str(b, "api_key"),
            reuse_endpoint=_str(b, "reuse_endpoint"),
            fallback=bool(_bool(b, "fallback")),
        )),
        # 令牌、设备、声纹、通用
        ("GET", "/tokens", lambda p, b: a.list_tokens(p)),
        ("POST", "/tokens", lambda p, b: a.add_token(p, str(b.get("name", "")), list(b.get("scopes") or []))),
        ("POST", "/tokens/revoke", lambda p, b: a.revoke_token(p, str(b.get("name", "")))),
        ("GET", "/connections/options", lambda p, b: a.connection_options(p, _str(b, "client"))),
        ("GET", "/connections/detect_local", lambda p, b: a.detect_local_clients(p)),
        ("POST", "/connections/apply_local", lambda p, b: a.apply_local_connection(
            p,
            str(b.get("client", "")),
            name=_str(b, "name") or "",
            scopes=_list(b, "scopes"),
            sync_policy=b.get("sync_policy"),
            projects=b.get("projects"), new_project=_str(b, "new_project") or "",
            display_name=_str(b, "display_name"),
            install_skill=_bool(b, "install_skill") is not False,
            via=_str(b, "via") or "local",
            confirm=bool(_bool(b, "confirm")),
        )),  # fmt: skip
        ("POST", "/connections/remove_local", lambda p, b: a.remove_local_connection(
            p,
            str(b.get("client", "")),
            revoke_tokens=_bool(b, "revoke_tokens") is not False,
            remove_skill=bool(_bool(b, "remove_skill")),
        )),  # fmt: skip
        ("GET", "/agents/global_instructions", lambda p, b: a.get_global_instructions(p)),
        ("POST", "/agents/global_instructions", lambda p, b: a.set_global_instructions(p, _str(b, "zh"), _str(b, "en"))),
        ("GET", "/connections/progress", lambda p, b: a.connection_progress(p, _str(b, "name") or "")),
        ("GET", "/connections/detail", lambda p, b: a.get_connection_detail(p, _str(b, "name") or "")),
        ("POST", "/connections", lambda p, b: a.create_connection(
            p, str(b.get("client", "")), creation_scopes(p, b), str(b.get("via") or "local"), _str(b, "name") or "",
            bool(_bool(b, "confirm")), sync_policy=b.get("sync_policy"), custom_prompt=b.get("custom_prompt"),
            projects=b.get("projects"), new_project=_str(b, "new_project") or "",
            display_name=_str(b, "display_name"))),  # fmt: skip
        ("POST", "/connections/update", lambda p, b: a.update_connection(
            p, str(b.get("name", "")), _list(b, "scopes"),
            sync_policy=b.get("sync_policy"), custom_prompt=b.get("custom_prompt"), new_name=_str(b, "new_name"),
            display_name=_str(b, "display_name"),
            grant_version=_str(b, "grant_version"))),  # fmt: skip
        ("POST", "/connections/preview_prompt", lambda p, b: a.preview_connection_prompt(
            p, _list(b, "scopes") or [], sync_policy=b.get("sync_policy"),
            client=_str(b, "client"), via=_str(b, "via"), name=_str(b, "name"))),  # fmt: skip
        ("POST", "/connections/rotate", lambda p, b: a.rotate_connection(p, str(b.get("name", "")), _str(b, "via"))),
        ("POST", "/connections/revoke", lambda p, b: a.revoke_connection(p, str(b.get("name", "")))),
        ("GET", "/connections/verify", lambda p, b: a.verify_connection(p)),
        ("POST", "/connections/verify", lambda p, b: a.verify_connection(p, _str(b, "token"))),
        ("POST", "/connections/cleanup_orphans", lambda p, b: a.cleanup_orphan_tokens(p)),
        # 跨客户端工作项目与结构化画像
        ("GET", "/projects", lambda p, b: a.list_projects(p, _str(b, "status"), _str(b, "q") or "")),
        ("GET", "/projects/detail", project_detail),
        ("POST", "/projects/update", lambda p, b: a.update_project(
            p, _int(b, "id"), name=_str(b, "name"), display_name=_str(b, "display_name"), goal=_str(b, "goal"), status=_str(b, "status"),
            stage=_str(b, "stage"), where_to_resume=_str(b, "where_to_resume"), next_steps=_list(b, "next_steps"),
            blockers=_list(b, "blockers"), decisions=_decisions_list(b, "decisions"),
            current_summary=_str(b, "current_summary"), aliases=_list(b, "aliases"))),  # fmt: skip
        ("POST", "/projects/merge", lambda p, b: a.merge_projects(p, _int(b, "source_id"), _int(b, "target_id"))),
        ("GET", "/projects/merges", lambda p, b: a.list_project_merges(p)),
        ("POST", "/projects/merges/undo", lambda p, b: a.undo_project_merge(p, _int(b, "id"))),
        ("GET", "/journal/review", lambda p, b: a.journal_review_status(p)),
        ("GET", "/projects/merge_suggestions", lambda p, b: a.list_merge_suggestions(
            p, _str(b, "status") or "pending")),  # fmt: skip
        ("POST", "/projects/merge_suggestions/resolve", lambda p, b: a.resolve_merge_suggestion(
            p, _int(b, "id"), str(b.get("action", "")), _opt_int(b, "target_id"))),  # fmt: skip
        ("POST", "/projects/organize", lambda p, b: a.organize_projects_now(p, async_mode=bool(_bool(b, "async")))),
        ("GET", "/profile/facts", lambda p, b: a.list_profile_facts(
            p, _str(b, "category"), _str(b, "status") or "active", _query_opt_int(b, "project_id"))),  # fmt: skip
        ("POST", "/profile/facts/upsert", lambda p, b: a.upsert_profile_fact(
            p, fact_id=_opt_int(b, "id"), category=str(b.get("category", "")),
            statement=str(b.get("statement", "")), fact_key=_str(b, "fact_key") or "",
            scope_project_id=_opt_int(b, "scope_project_id"), confidence=_opt_float(b, "confidence"),
            verified_by_owner=_bool(b, "verified_by_owner"))),  # fmt: skip
        ("POST", "/profile/facts/verify", lambda p, b: a.verify_profile_fact(
            p, _int(b, "id"), _bool_req(b, "verified"))),  # fmt: skip
        ("POST", "/profile/facts/resolve_conflict", lambda p, b: a.resolve_profile_conflict(
            p, _int(b, "conflict_id"), str(b.get("action", "")))),  # fmt: skip
        ("POST", "/profile/facts/delete", lambda p, b: a.delete_profile_fact(p, _int(b, "id"))),
        ("GET", "/devices", lambda p, b: a.list_devices(p)),
        ("POST", "/devices/setup/status", lambda p, b: a.device_setup_status(p, _str(b, "setup_id") or "")),
        ("POST", "/devices/remove", lambda p, b: a.remove_device(p, str(b.get("name", "")))),
        ("GET", "/voice", lambda p, b: a.voice_status(p)),
        ("POST", "/voice/capture/start", lambda p, b: a.start_voice_capture(p, str(b.get("device") or ""))),
        ("POST", "/voice/pending/confirm", lambda p, b: a.confirm_pending_voiceprint(
            p, b.get("id"), str(b.get("owner_type") or ""), str(b.get("person") or ""), str(b.get("label") or ""))),
        ("POST", "/voice/pending/dismiss", lambda p, b: a.dismiss_pending_voiceprint(p, b.get("id"))),
        ("POST", "/voice/enroll_recording", lambda p, b: a.enroll_voice_recording(
            p, b.get("audio_id"), str(b.get("label") or ""), str(b.get("person") or ""),
            audio_ids=b.get("audio_ids"))),
        ("POST", "/voice/enroll_segments", lambda p, b: a.enroll_voice_segments(
            p, _ids(b), _str(b, "person") or "", bool(_bool(b, "consent")))),
        ("POST", "/segments/speaker", lambda p, b: a.label_segments(p, _ids(b), _str(b, "person") or "")),
        ("POST", "/voice/forget", lambda p, b: a.forget_voiceprint(p)),
        ("POST", "/voice/samples/delete", lambda p, b: a.delete_voice_sample(p, b.get("id"))),
        ("POST", "/speaker", lambda p, b: a.set_speaker(
            p, b.get("threshold"), _bool(b, "enabled"), _str(b, "model"))),
        ("POST", "/general", lambda p, b: a.change_general(
            p, b.get("summarize_interval_minutes"), b.get("audio_hours"), _str(b, "timezone"),
            _str(b, "expected_version"))),  # fmt: skip
        ("GET", "/memory_rules", lambda p, b: a.model_rules(p)),
        ("POST", "/memory_rules", lambda p, b: a.save_model_rules(
            p, b.get("rules"), reorganize_history=bool(_bool(b, "reorganize_history")))),
        ("POST", "/memory_rules/reset", lambda p, b: a.reset_model_rules(p, section=(_str(b, "section") or "") if "section" in b else None)),
        ("GET", "/context_rules", lambda p, b: a.context_rules(p)),
        ("POST", "/context_rules", lambda p, b: a.save_context_rules(
            p, b.get("rules"), reorganize_history=bool(_bool(b, "reorganize_history")))),
        ("POST", "/context_rules/refresh", lambda p, b: a.reset_context_rules(p, keep_custom=True)),
        ("POST", "/context_rules/mcp", lambda p, b: a.refresh_mcp_rules(p)),
        ("POST", "/context_rules/reset", lambda p, b: a.reset_context_rules(p, section=(_str(b, "section") or "") if "section" in b else None)),
        ("GET", "/journal/recent-focus", lambda p, b: s.get_recent_focus(p, _str(b, "project") or "")),
        ("GET", "/journal/tasks", lambda p, b: journal_tasks.list_tasks(
            s, p, *_limit_offset(b), category=_str(b, "category") or "my_todos", status=_str(b, "status") or "open",
            preview=b.get("preview") == "1")),
        ("POST", "/journal/tasks/toggle", lambda p, b: journal_tasks.toggle(
            s, p, _str(b, "id") or "", _bool_req(b, "done"))),
        ("GET", "/journal/hidden", lambda p, b: s.journal_hidden(p)),
        ("POST", "/journal/hidden", lambda p, b: s.journal_hidden(
            p, _str(b, "id") or "", hidden=_bool_req(b, "hidden"), label=_str(b, "label") or "")),
        ("GET", "/journal/agent-materials", agent_materials),
        ("GET", "/journal/timeline", journal_timeline),
        ("GET", "/journal/agents", journal_agents),
        ("GET", "/journal/project-history", project_history),
        ("GET", "/journal/projects", lambda p, b: journal_projects.catalog(s, p)),
        ("GET", "/journal/projects/detail", journal_project_detail),
        ("GET", "/journal/projects/merge-preview", lambda p, b: journal_projects.preview(
            s, p, _str(b, "source") or "", _str(b, "target") or "")),
        ("POST", "/journal/projects/merge", lambda p, b: journal_projects.merge(
            s, p, _str(b, "source") or "", _str(b, "target") or "")),
        ("POST", "/journal/projects/rename", lambda p, b: journal_projects.rename(
            s, p, _str(b, "id") or "", _str(b, "name") or "")),
        ("POST", "/summarize_rules", lambda p, b: a.set_summarize_rules(
            p, _list(b, "vocabulary"), _str(b, "focus"), _str(b, "ignore"), b.get("window_gap_minutes"),
            b.get("settle_minutes"), b.get("interval_minutes"),
            reorganize_history=bool(_bool(b, "reorganize_history")))),
        ("GET", "/transcription/failures", lambda p, b: a.failed_transcriptions(p)),
        ("POST", "/transcription/retry", lambda p, b: a.retry_transcription(p, _int(b, "audio_id"))),
        ("GET", "/organize", lambda p, b: a.organize_status(p)),
        ("GET", "/search_settings", lambda p, b: a.search_status(p)),
        ("GET", "/autostart", lambda p, b: a.autostart_status(p)),
        ("POST", "/autostart", lambda p, b: a.set_autostart(p, bool(_bool(b, "enabled")))),
        ("POST", "/search_settings", lambda p, b: a.set_search(p, bool(_bool(b, "enabled")))),
        ("POST", "/audio_model/download", lambda p, b: a.audio_model_download(
            p, _str(b, "kind") or "", background=bool(_bool(b, "background")))),
        ("POST", "/search_settings/download", lambda p, b: a.download_search_model(p)),
        ("POST", "/organize/history", lambda p, b: a.reorganize_all(
            p, mode="preserve_user" if _str(b, "mode") is None else (_str(b, "mode") or ""),
            async_mode=bool(_bool(b, "async")))),
        ("POST", "/organize", lambda p, b: a.organize_now(
            p, scope="all" if _str(b, "scope") is None else (_str(b, "scope") or ""),
            async_mode=bool(_bool(b, "async")))),
        ("POST", "/organize/queue/pause", lambda p, b: a.pause_organize_queue(
            p, task_id=_str(b, "id"), all_tasks=bool(_bool(b, "all") or not _str(b, "id")))),
        ("POST", "/organize/queue/resume", lambda p, b: a.resume_organize_queue(
            p, task_id=_str(b, "id"), all_tasks=bool(_bool(b, "all") or not _str(b, "id")))),
        ("POST", "/organize/queue/cancel", lambda p, b: a.cancel_organize_queue(
            p, task_id=_str(b, "id"), all_tasks=bool(_bool(b, "all") or not _str(b, "id")))),
        ("POST", "/memories/reorganize", lambda p, b: a.reorganize_memory(
            p, _str(b, "id") or "", async_mode=bool(_bool(b, "async")))),
        # 备份与回收站
        ("GET", "/backups", lambda p, b: a.list_backups(p)),
        ("POST", "/backups/create", lambda p, b: a.create_backup(p)),
        ("GET", "/trash", trash),
        ("POST", "/trash/restore", lambda p, b: s.restore_trash(p, _int_list(b, "ids") or [])),
        ("POST", "/trash/purge", purge_trash),
        # 网络接入
        ("GET", "/access", lambda p, b: a.access_status(p)),
        ("POST", "/devices/esp32_cache", lambda p, b: a.set_esp32_cache_minutes(p, _int(b, "minutes"))),
        ("POST", "/access/lan", lambda p, b: a.set_lan_access(p, bool(_bool(b, "enabled")))),
        ("POST", "/access/tailscale", lambda p, b: a.set_tailscale(p, str(b.get("mode", "")), bool(_bool(b, "confirm")))),
        ("POST", "/access/docker_lan_url", lambda p, b: a.set_docker_lan_url(p, _str(b, "url") or "")),
        ("POST", "/desktop/revoke", lambda p, b: a.revoke_desktop_recorder(p, _str(b, "name") or "")),
        ("POST", "/access/public_url", lambda p, b: a.set_public_url(p, str(b.get("url", "")))),
        ("POST", "/phone/return", lambda p, b: a.phone_return_qr(p, _str(b, "base") or "")),
        ("POST", "/phone/cancel", lambda p, b: a.cancel_phone(p, str(b.get("secret", "")))),
        ("POST", "/phone", lambda p, b: a.add_phone(p, str(b.get("name", "")), _str(b, "base") or "")),
        ("POST", "/restart", lambda p, b: a.restart(p, _str(b, "mode") or "reload")),
        # 版本与在线更新
        ("GET", "/update", lambda p, b: a.update_status(p)),
        ("POST", "/update/check", lambda p, b: a.check_update(p)),
        ("POST", "/update/rules", lambda p, b: a.apply_cloud_rules(p, _list(b, "kinds") if "kinds" in b else None)),
        ("POST", "/update/apply", lambda p, b: a.apply_update(p, scope=_str(b, "scope") or "all")),
        ("POST", "/update/cancel", lambda p, b: a.cancel_update(p)),
        ("POST", "/update/rollback", lambda p, b: a.rollback_update(p)),
        ("POST", "/update/settings", lambda p, b: a.set_update_settings(p, _bool(b, "check_enabled"), _str(b, "mirror"))),
        # 记忆(本人查看原始转写、删除、保存录音)
        ("GET", "/search", search),
        ("GET", "/search/sources", source_search),
        ("GET", "/items", lambda p, b: {"items": s.get_items(
            p, [x.strip() for x in str(b.get("ids", "")).split(",") if x.strip()][:50])}),  # fmt: skip
        ("GET", "/segments", segments),
        ("GET", "/segments/latest", lambda p, b: s.latest_transcript_date(p, _str(b, "source") or None)),
        ("GET", "/conversation", lambda p, b: s.get_conversation(p, str(b.get("id", "")))),
        ("GET", "/conversation/transcript", lambda p, b: s.conversation_transcript_page(
            p, _str(b, "id") or "", clamp_limit(b.get("limit", 80)), _str(b, "cursor") or "")),
        ("POST", "/topics/delete", lambda p, b: s.delete_topic(
            p, _str(b, "name") or "", _str(b, "action") or "")),
        ("POST", "/forget", forget_ids),
        ("POST", "/ask", lambda p, b: a.ask(p, s, _str(b, "question") or "", b.get("history"))),
        ("POST", "/commitments/toggle", lambda p, b: s.set_commitment_done(
            p, str(b.get("memory_id", "")), str(b.get("category", "")), str(b.get("item_key", "")),
            bool(_bool(b, "done")))),  # fmt: skip
        ("POST", "/sources/meta", lambda p, b: s.set_source_meta(
            p, str(b.get("name", "")), _str(b, "alias") or "", _str(b, "note") or "")),  # fmt: skip
        ("POST", "/memories/create", lambda p, b: s.create_note(
            p, _str(b, "text") or "", title=_str(b, "title") or "", kind=_str(b, "kind") or "observation",
            topics=_list(b, "topics"), people=_list(b, "people"), where=_str(b, "where") or "",
            next_steps=_list(b, "next_steps"), my_todos=_list(b, "my_todos"))),  # fmt: skip
        ("POST", "/memories/batch_tag", lambda p, b: s.batch_tag(
            p, _ids(b), add_topics=_list(b, "add_topics"), add_people=_list(b, "add_people"),
            remove_topics=_list(b, "remove_topics"), remove_people=_list(b, "remove_people"))),  # fmt: skip
        ("POST", "/memories/correct", lambda p, b: a.correct_memory(
            p, s, _str(b, "id") or "", _str(b, "note") or "")),
        ("POST", "/memories/update", lambda p, b: _update_memory(s, p, b)),
        ("GET", "/memories/history", lambda p, b: {"history": s.memory_history(p, str(b.get("id", "")))}),
        ("POST", "/memories/revert", lambda p, b: s.revert_memory(p, str(b.get("id", "")), _int(b, "edit_id"), user_edit=True)),
        ("POST", "/keep", lambda p, b: s.keep_audio(p, _ids(b), _bool(b, "keep") is not False)),
        ("POST", "/forget_range/preview", lambda p, b: s.preview_delete_range(
            p, str(b.get("since", "")), str(b.get("until", "")))),  # fmt: skip
        ("POST", "/forget_range", forget_range),
    ]


def _forget_range(service: MemoryService, p: Principal, body: dict[str, Any]) -> dict[str, Any]:
    _require_owner(p, "按时间范围删除")  # 需求 4.7:Agent 和 MCP 不能按范围删除
    return {"deleted": service.delete_range(p, str(body.get("since", "")), str(body.get("until", "")))}


def admin_router(admin: AdminService, store: Store, service: MemoryService) -> APIRouter:
    router = APIRouter()
    shared_snapshot: dict[str, Any] = {"at": -1.0, "json": ""}  # 所有状态流共用;内容与调用方身份无关
    llm_queue = getattr(admin.rt, "llm_queue", None)
    if llm_queue is not None:
        llm_queue.set_on_change(lambda: shared_snapshot.__setitem__("at", -1.0))
    for method, path, fn in admin_routes(admin, service):
        _add(router, store, method, "/api/admin" + path, fn, max_body=MAX_ASK_BODY if path == "/ask" else MAX_BODY)

    async def merge_candidate_confirm(request: Request) -> Response:
        try:
            cid = int(request.path_params.get("candidate_id", ""))
        except (TypeError, ValueError):
            return _error(400, "候选 id 无效", "invalid_input")

        async def run(p: Principal, body: dict[str, Any]) -> Any:
            return await run_in_threadpool(service.context.confirm_merge_candidate, p, cid)

        return await _call_async(request, store, run, write=True)

    async def merge_candidate_reject(request: Request) -> Response:
        try:
            cid = int(request.path_params.get("candidate_id", ""))
        except (TypeError, ValueError):
            return _error(400, "候选 id 无效", "invalid_input")

        async def run(p: Principal, body: dict[str, Any]) -> Any:
            note = body.get("note")
            return await run_in_threadpool(
                service.context.reject_merge_candidate, p, cid, str(note) if note else "")

        return await _call_async(request, store, run, write=True)

    router.add_api_route("/api/admin/context/merge_candidates/{candidate_id}/confirm",
                         merge_candidate_confirm, methods=["POST"], include_in_schema=False)
    router.add_api_route("/api/admin/context/merge_candidates/{candidate_id}/reject",
                         merge_candidate_reject, methods=["POST"], include_in_schema=False)

    @router.post("/api/admin/inputs/events/{event_id}/confirm", include_in_schema=False)
    async def input_event_confirm(request: Request, event_id: str) -> Response:
        return await _call(
            request, store,
            lambda p, b: admin.confirm_input_event(p, event_id, _str(b, "text") or "", occurred_at=_str(b, "occurred_at")),
            True,
        )

    @router.post("/api/admin/inputs/{root_id}/scan", include_in_schema=False)
    async def input_root_scan(request: Request, root_id: str) -> Response:
        return await _call(request, store, lambda p, _: admin.scan_input_root(p, root_id), True)

    @router.post("/api/admin/inputs/{root_id}/toggle", include_in_schema=False)
    async def input_root_toggle(request: Request, root_id: str) -> Response:
        return await _call(
            request, store, lambda p, b: admin.toggle_input_root(p, root_id, _bool_req(b, "enabled")), True,
        )

    @router.post("/api/admin/inputs/{root_id}/grant", include_in_schema=False)
    async def input_root_grant(request: Request, root_id: str) -> Response:
        def run(p: Principal, b: dict[str, Any]) -> dict[str, Any]:
            actions = _list(b, "actions")
            if actions is None:
                raise InvalidInput("actions 应为字符串列表")
            return admin.grant_input_root(p, root_id, _int(b, "token_id"), actions)

        return await _call(request, store, run, True)

    @router.delete("/api/admin/inputs/{root_id}", include_in_schema=False)
    async def input_root_remove(request: Request, root_id: str) -> Response:
        return await _call(request, store, lambda p, _: admin.remove_input_root(p, root_id), True)

    @router.get("/api/admin/inputs/{root_id}/events", include_in_schema=False)
    async def input_root_events(request: Request, root_id: str) -> Response:
        return await _call(
            request, store,
            lambda p, b: admin.list_input_root_events(p, root_id, limit=clamp_limit(b.get("limit", 50))),
            False,
        )

    @router.delete("/api/admin/evidence/links/{link_id}", include_in_schema=False)
    async def evidence_link_delete(request: Request, link_id: str) -> Response:
        return await _call(request, store, lambda p, _: admin.delete_evidence_link(p, link_id), True)

    @router.post("/api/admin/insights/{insight_id}/respond", include_in_schema=False)
    async def insight_respond(request: Request, insight_id: str) -> Response:
        return await _call(
            request, store,
            lambda p, b: admin.respond_insight(
                p,
                insight_id,
                _str(b, "action") or "",
                reason=_str(b, "reason") or "",
                suppressed_until=_str(b, "suppressed_until"),
            ),
            True,
        )

    _add_binary(router, store, "/api/admin/voice/enroll", lambda p, raw, q: admin.enroll_voice(
        p, raw, q.get("label", ""), q.get("person", "")))
    _add_binary(router, store, "/api/admin/voice/test", lambda p, raw, q: admin.test_voice(p, raw, q.get("source", "")))

    @router.get("/api/admin/voice/recording/{audio_id}", include_in_schema=False)
    async def voice_recording_audio(request: Request, audio_id: str) -> Response:
        async def serve(p: Principal, _: dict[str, Any]) -> Response:
            if not re.fullmatch(r"[0-9]+", audio_id):
                raise InvalidInput("录音编号应为整数")
            path = await run_in_threadpool(admin.voice_recording_audio, p, int(audio_id))
            return FileResponse(
                path,
                media_type="audio/wav",
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )

        return await _call_async(request, store, serve, write=False)

    @router.get("/api/admin/conversation/audio", include_in_schema=False)
    async def conversation_audio(request: Request) -> Response:
        from .conversation_audio import RecordingUnavailable, assemble

        async def serve(p: Principal, body: dict[str, Any]) -> Response:
            mid = str(body.get("id", ""))
            if not re.fullmatch(r"m:[0-9]{1,19}", mid) or int(mid[2:]) >= 2**63:
                raise InvalidInput("摘要编号应为 m:<数字>")
            await run_in_threadpool(service._conversation_memory, p, mid)
            try:
                audio = await run_in_threadpool(assemble, store, mid, admin.rt.cfg.audio_hours)
            except RecordingUnavailable:
                raise ApiError(410, "原音已过期、缺失或损坏，无法完整导出", "recording_unavailable") from None
            try:
                await run_in_threadpool(store.add_admin_log, p.name, "export_conversation_audio", mid)
                size = audio.seek(0, 2)
                audio.seek(0)
            except BaseException:
                audio.close()
                raise

            async def chunks() -> AsyncIterator[bytes]:
                with audio:
                    while chunk := await run_in_threadpool(audio.read, 131072):
                        yield chunk

            return StreamingResponse(chunks(), media_type="audio/wav", headers={
                "Content-Length": str(size), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                "Content-Disposition": f'attachment; filename="locket-{mid[2:]}.wav"',
            })

        return await _call_async(request, store, serve, write=False)

    @router.get("/api/admin/audio/{segment_id}", include_in_schema=False)
    async def segment_audio(request: Request, segment_id: str) -> Response:
        async def serve(p: Principal, _: dict[str, Any]) -> Response:
            path = await run_in_threadpool(service.segment_audio, p, segment_id)
            return FileResponse(
                path,
                media_type="audio/wav",
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )

        return await _call_async(request, store, serve, write=False)

    @router.post("/api/admin/ingest", include_in_schema=False)
    async def ingest_upload(request: Request) -> Response:
        async def upload(p: Principal, _: dict[str, Any]) -> dict[str, Any]:
            if not has_scope(p, "transcript:write"):
                raise PermissionDenied(f"{p.name} 没有 write 权限")
            if not request.headers.get("content-type", "").startswith("application/octet-stream"):
                raise ApiError(415, "请使用 application/octet-stream 上传音频文件", "unsupported_media_type")
            raw_name = request.query_params.get("filename", "")
            base = Path(raw_name.replace("\\", "/")).name.strip()
            ext = Path(base).suffix.lower()
            if ext not in ALLOWED_AUDIO_EXTS:
                ext = ".wav"
            stem = re.sub(r"[^\w.-]+", "_", Path(base).stem).strip("._-") or "upload"
            safe_name = f"{stem[:80]}{ext}"
            tmp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(prefix="locket-ingest-", suffix=ext, delete=False) as tmp:
                    tmp_path = Path(tmp.name)
                    total = 0
                    async for chunk in request.stream():
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > MAX_INGEST_BYTES:
                            raise ApiError(413, "音频文件超过 50 MB 上限", "payload_too_large")
                        tmp.write(chunk)
                if total == 0:
                    raise InvalidInput("音频内容不能为空")
                from .ingest import FileSource, SourceUnavailable

                ingest = getattr(admin.rt, "ingest", None)
                if ingest is None:
                    raise ApiError(503, "转写服务尚未就绪，请稍后重试", "service_unavailable")
                try:
                    session = await ingest.run_source(FileSource(
                        tmp_path, display_name=safe_name, max_pcm_bytes=MAX_INGEST_PCM_BYTES,
                    ))
                except SourceUnavailable as err:
                    raise InvalidInput(str(err)) from None
                except Exception as err:
                    raise InvalidInput(f"无法解码音频文件: {err}") from None
                first = session.first_segment_at
                return {
                    "queued": session.queued_segments > 0,
                    "queued_segments": session.queued_segments,
                    "filename": safe_name,
                    "transcript_date": first.astimezone(service.tz).date().isoformat() if first else None,
                }
            finally:
                if tmp_path is not None:
                    tmp_path.unlink(missing_ok=True)

        return await _call_async(request, store, upload, write=True)

    @router.get("/api/admin/events", include_in_schema=False)
    async def admin_events(request: Request) -> Response:
        try:
            p = resolve_admin(request, store)
            if not has_any_read(p):
                raise PermissionDenied(f"令牌 {p.name} 没有 read 权限")
        except (ApiError, PermissionDenied) as err:
            return _failure(err)

        def snapshot() -> str:
            p = resolve_admin(request, store)  # 每条连接每轮都重新验令牌:吊销后立即断开
            if not has_any_read(p):
                raise PermissionDenied(f"令牌 {p.name} 没有 read 权限")
            now = time.monotonic()
            if now - shared_snapshot["at"] < EVENTS_SNAPSHOT_TTL_S:
                return shared_snapshot["json"]
            payload = {
                "status": service.get_status(p),
                "organize": admin.organize_status(p),
                "asr_downloads": admin.downloads.states(),
                "search": admin.search_status(p),
            }
            shared_snapshot["at"] = now
            shared_snapshot["json"] = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            return shared_snapshot["json"]

        async def stream() -> AsyncIterator[str]:
            last_json: str | None = None
            last_sent = time.monotonic()
            while True:
                if await request.is_disconnected():
                    break
                try:
                    snap = await run_in_threadpool(snapshot)
                except (ApiError, PermissionDenied):
                    break
                now = time.monotonic()
                if snap != last_json:
                    last_json = snap
                    last_sent = now
                    yield f"data: {snap}\n\n"
                elif now - last_sent >= 15.0:
                    last_sent = now
                    yield ": keepalive\n\n"
                await asyncio.sleep(2.0)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post("/api/admin/ask/stream", include_in_schema=False)
    async def ask_stream_endpoint(request: Request) -> Response:
        try:
            p = resolve_admin(request, store)
            check_write(request)
            body = await _body(request, max_bytes=MAX_ASK_BODY)
            question = body.get("question")
            q_str = question if isinstance(question, str) else ""
            if question is not None and not isinstance(question, str):
                raise InvalidInput("question 应为字符串")
            iterator = await run_in_threadpool(admin.ask_stream, p, service, q_str, body.get("history"))
        except (ApiError, OwnerOnly, UpstreamError, PermissionDenied, ConsentRequired, InvalidInput, ValueError, TypeError) as err:
            return _failure(err)

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

        def produce() -> None:
            try:
                for event in iterator:
                    loop.call_soon_threadsafe(queue.put_nowait, event)
            except Exception as err:  # noqa: BLE001
                loop.call_soon_threadsafe(queue.put_nowait, {"type": "error", "message": str(err)})
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        async def event_stream() -> AsyncIterator[str]:
            producer = asyncio.create_task(run_in_threadpool(produce))
            try:
                while True:
                    item = await queue.get()
                    if item is None:
                        break
                    yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
            finally:
                if not producer.done():
                    producer.cancel()

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.get("/api/admin/backups/download", include_in_schema=False)
    async def download_backup(request: Request, name: str = "") -> Response:
        async def serve(p: Principal, _: dict[str, Any]) -> Response:
            path = await run_in_threadpool(admin.backup_file, p, name)
            return FileResponse(
                path,
                media_type="application/octet-stream",
                filename=path.name,
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )

        return await _call_async(request, store, serve, write=False)

    @router.get("/api/admin/archive/export")
    async def archive_export(request: Request) -> Response:
        from .portable import MAX_ARCHIVE, selected_scopes
        from .service import parse_user_time
        from .timeutil import to_iso

        async def export(p: Principal, query: dict[str, Any]) -> Response:
            check_write(request)
            scopes = selected_scopes(query.get("scopes", ""))
            times = [parse_user_time(query.get(k), service.tz) for k in ("since", "until")]
            archive = await run_in_threadpool(
                admin.archive_export, p, scopes, *(to_iso(dt) if dt else "" for dt in times),
            )
            encoded = await run_in_threadpool(lambda: json.dumps(archive, ensure_ascii=False).encode("utf-8"))
            if len(encoded) > MAX_ARCHIVE:
                raise ApiError(413, "档案超过 64 MB，请缩小记忆导出的日期范围", "payload_too_large")
            return Response(encoded, media_type="application/json; charset=utf-8", headers={
                "Cache-Control": "no-store", "Content-Disposition": 'attachment; filename="locket-archive.json"',
                "X-Content-Type-Options": "nosniff",
            })

        return await _call_async(request, store, export, write=False)

    @router.post("/api/admin/archive/import")
    async def archive_import(request: Request) -> Response:
        from .portable import MAX_ARCHIVE, selected_scopes

        async def restore(p: Principal, _: dict[str, Any]) -> dict:
            admin._owner(p, "导入迁移档案")
            if request.headers.get("content-type") != "application/octet-stream":
                raise ApiError(415, "请上传 Locket 导出的档案", "unsupported_media_type")
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > MAX_ARCHIVE:
                    raise ApiError(413, "档案超过 64 MB", "payload_too_large")
                body.extend(chunk)
            params = request.query_params
            scopes = None if params.get("preview") == "1" else selected_scopes(params.get("scopes", ""))
            return await run_in_threadpool(
                admin.archive_import, p, bytes(body), scopes, params.get("confirm_cloud") == "1",
                params.get("consent_voice") == "1",
            )

        response = await _call_async(request, store, restore)
        response.headers["Cache-Control"] = "no-store"
        return response

    @router.post("/api/admin/recorders/pair", include_in_schema=False)
    async def recorder_pair(request: Request) -> Response:
        response = await _call(
            request, store, lambda p, b: admin.create_recorder_pairing(p, _str(b, "name") or "", _str(b, "base") or ""), True,
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @router.post("/api/admin/devices/setup", include_in_schema=False)
    async def device_setup(request: Request) -> Response:
        response = await _call(
            request, store, lambda p, b: admin.create_device_setup(p, str(b.get("base", ""))), True,
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @router.get("/api/admin/oauth/clients", include_in_schema=False)
    async def oauth_clients_list(request: Request) -> Response:
        response = await _call(request, store, lambda p, _: admin.list_oauth_clients(p), False)
        response.headers["Cache-Control"] = "no-store"
        return response

    @router.post("/api/admin/oauth/clients", include_in_schema=False)
    async def oauth_clients_create(request: Request) -> Response:
        response = await _call(
            request, store,
            lambda p, b: admin.create_oauth_client(p, _str(b, "name") or "", _list(b, "redirect_uris") or []),
            True,
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @router.post("/api/admin/oauth/clients/delete", include_in_schema=False)
    async def oauth_clients_delete(request: Request) -> Response:
        response = await _call(
            request, store,
            lambda p, b: admin.delete_oauth_client(p, _str(b, "client_id") or ""),
            True,
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @router.post("/api/admin/desktop/config", include_in_schema=False)
    async def desktop_config(request: Request) -> Response:
        response = await _call(
            request, store,
            lambda p, b: admin.add_desktop_recorder(
                p, _str(b, "platform") or "", _str(b, "name") or "", _str(b, "base") or "",
                console=bool(_bool(b, "console")),
            ),
            True,
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @router.post("/api/admin/desktop/pair", include_in_schema=False)
    async def desktop_pair(request: Request) -> Response:
        response = await _call(
            request, store,
            lambda p, b: admin.create_desktop_pairing(
                p, _str(b, "platform") or "", _str(b, "name") or "", _str(b, "base") or "",
                console=bool(_bool(b, "console")),
            ),
            True,
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @router.post("/api/admin/desktop/shutdown", include_in_schema=False)
    async def shutdown_local(request: Request) -> Response:
        client = request.client.host if request.client else None
        if not is_local_request(client, request.headers) or host_name(request.headers.get("host", "")) not in LOOPBACK_NAMES:
            return _error(403, "仅允许在本机关闭服务", "local_only")
        return await _call(request, store, lambda p, _: admin.shutdown_local(p), True)

    @router.post("/api/admin/access/enable_protection", include_in_schema=False)
    async def enable_access_protection(request: Request) -> Response:
        client = request.client.host if request.client else None
        if not is_local_request(client, request.headers) or host_name(request.headers.get("host", "")) not in LOOPBACK_NAMES:
            return _error(403, "一键开启访问令牌鉴权仅支持在本机浏览器操作", "local_only")
        response = await _call(request, store, lambda p, _: admin.enable_access_protection(p), True)
        response.headers["Cache-Control"] = "no-store"
        return response

    @router.post("/api/admin/access/require_token", include_in_schema=False)
    async def require_access_token(request: Request) -> Response:
        if not bearer_token(request.headers.get("authorization")):
            return _error(401, "请提供 owner 令牌，以便启用鉴权后继续使用控制台", "token_required")
        return await _call(request, store, lambda p, _: admin.require_access_authentication(p), True)

    @router.post("/api/admin/llm/openrouter/start")
    async def openrouter_start(request: Request) -> Response:
        callback = f"{request.url.scheme}://{request.headers.get('host', 'localhost')}/oauth/openrouter/callback"

        async def start(p: Principal, _: dict[str, Any]) -> Response:
            login = await run_in_threadpool(admin.openrouter_start, p, callback)
            response = Utf8JSONResponse({"url": login["url"]}, headers={"Cache-Control": "no-store"})
            response.set_cookie(
                OAUTH_COOKIE, login["state"], max_age=600, httponly=True, samesite="lax",
                secure=request.url.scheme == "https", path="/oauth/openrouter/callback",
            )
            return response

        return await _call_async(request, store, start)

    @router.get("/oauth/openrouter/callback")
    async def openrouter_callback(request: Request, code: str = "", state: str = "") -> Response:
        try:
            previous = request.cookies.get(OAUTH_COOKIE, "")
            p = OWNER if previous and secrets.compare_digest(previous.encode(), state.encode()) else resolve_admin(request, store)
            await run_in_threadpool(admin.openrouter_finish, p, state, code)
        except (ApiError, PermissionDenied, InvalidInput) as err:
            return HTMLResponse(_callback_error(str(err)), status_code=400)
        response = RedirectResponse("/#/llm?openrouter=ok", status_code=303)
        response.delete_cookie(OAUTH_COOKIE, path="/oauth/openrouter/callback")
        return response

    # ---- WP10(a):控制台访问密码与会话 ----

    @router.post("/api/admin/session/login", include_in_schema=False)
    async def session_login(request: Request) -> Response:
        try:
            body = await _body(request)
        except ApiError as err:
            return _failure(err)
        pw_hash = _current_password_hash(request)
        if not pw_hash:
            return _error(400, "尚未设置控制台密码,请先在本机初始化", "password_not_set")
        if not verify_password(str(body.get("password") or ""), pw_hash):
            return _error(401, "密码错误", "invalid_password")
        response = Utf8JSONResponse({"ok": True})
        response.set_cookie(
            SESSION_COOKIE, make_session(pw_hash), max_age=SESSION_TTL_S, httponly=True,
            samesite="lax", secure=request.url.scheme == "https", path="/",
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @router.post("/api/admin/session/logout", include_in_schema=False)
    async def session_logout(request: Request) -> Response:
        response = Utf8JSONResponse({"ok": True})
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    @router.post("/api/admin/session/set-password", include_in_schema=False)
    async def session_set_password(request: Request) -> Response:
        try:
            check_write(request)
            body = await _body(request)
        except ApiError as err:
            return _failure(err)
        pw_hash = _current_password_hash(request)
        if pw_hash:
            try:
                p = resolve_admin(request, store)
            except (ApiError, OwnerOnly, PermissionDenied) as err:
                return _failure(err)
            if "owner" not in p.scopes:
                return _error(403, "只有用户本人可以设置控制台密码", "owner_only")
            old = body.get("old_password")
            if old is not None and not verify_password(str(old), pw_hash):
                return _error(401, "原密码错误", "invalid_password")
        else:
            client = request.client.host if request.client else None
            if not is_local_request(client, request.headers) or host_name(
                request.headers.get("host", "")
            ) not in LOOPBACK_NAMES:
                return _error(403, "首次设置控制台密码只能在本机浏览器操作", "local_only")
            p = OWNER
        try:
            admin.set_access_password(p, str(body.get("password") or ""))
        except (InvalidInput, OwnerOnly, PermissionDenied) as err:
            return _failure(err)
        response = Utf8JSONResponse({"ok": True, "password_set": True})
        new_hash = _current_password_hash(request)
        if new_hash:
            response.set_cookie(
                SESSION_COOKIE, make_session(new_hash), max_age=SESSION_TTL_S, httponly=True,
                samesite="lax", secure=request.url.scheme == "https", path="/",
            )
        response.headers["Cache-Control"] = "no-store"
        return response

    @router.get("/api/admin/connections/{name}/token", include_in_schema=False)
    async def connection_token(request: Request, name: str) -> Response:
        try:
            client = request.client.host if request.client else None
            if not is_local_request(client, request.headers) or host_name(
                request.headers.get("host", "")
            ) not in LOOPBACK_NAMES:
                raise ApiError(403, "令牌明文只允许在本机浏览器查看", "local_only")
            if request.headers.get(WRITE_HEADER) != "1":
                raise ApiError(403, "缺少 X-Locket-Admin 请求头", "csrf_header_missing")
            p = resolve_admin(request, store)
            return Utf8JSONResponse(admin.get_connection_token(p, name))
        except (ApiError, OwnerOnly, PermissionDenied, InvalidInput) as err:
            return _failure(err)

    return router


MAX_AUDIO_BODY = 4 * 1024 * 1024
MAX_INGEST_BYTES = 50 * 1024 * 1024
MAX_INGEST_PCM_BYTES = 256 * 1024 * 1024
ALLOWED_AUDIO_EXTS = frozenset({".wav", ".mp3", ".m4a", ".ogg", ".flac", ".webm", ".mp4", ".aac"})


def _add_binary(
    router: APIRouter, store: Store, path: str, fn: Callable[[Principal, bytes, dict[str, str]], Any]
) -> None:
    """请求体是原始 PCM(application/octet-stream),用于网页录入和测试声纹;其他参数在查询字符串里。"""

    async def endpoint(request: Request) -> Response:
        async def read(p: Principal, _: dict[str, Any]) -> Any:
            raw = await request.body()
            if len(raw) > MAX_AUDIO_BODY:
                raise ApiError(413, "录音太长,请控制在 2 分钟以内", "payload_too_large")
            return await run_in_threadpool(fn, p, raw, dict(request.query_params))

        return await _call_async(request, store, read)

    router.add_api_route(path, endpoint, methods=["POST"], include_in_schema=False)


def _add(
    router: APIRouter, store: Store, method: str, path: str, fn: Handler, max_body: int = MAX_BODY,
) -> None:
    write = method != "GET"

    async def endpoint(request: Request) -> Response:
        return await _call(request, store, fn, write, max_body=max_body)

    router.add_api_route(path, endpoint, methods=[method], include_in_schema=False)


def _callback_error(message: str) -> str:
    return (
        '<!doctype html><meta charset="utf-8"><title>Locket</title>'
        f"<p>OpenRouter 登录没有完成:{html.escape(message)}</p>"
        '<p><a href="/#/llm">回到管理后台</a></p>'
    )


def web_router(get_update_config: Callable[[], UpdateConfig] | None = None) -> APIRouter:
    """管理后台和手机录音页。页面本身不含数据,数据接口另有鉴权,所以页面对所有来源返回。"""
    router = APIRouter()
    allowed_release_assets = {
        "recorder-locket-macos-arm64.zip",
        "recorder-locket-macos-x64.zip",
        "recorder-locket-windows-x64.zip",
        "recorder-locket-windows-x64-setup.exe",
        "recorder-locket-linux-arm64.tar.gz",
        "recorder-locket-linux-x64.tar.gz",
        "recorder-locket-app.asar",
        "recorder-locket-manifest.json",
        "SHA256SUMS.txt",
    }
    allowed_scripts = {"install-recorder.sh", "install-recorder.ps1"}
    allowed_skills = {"locket-http", "locket", "locket-admin"}

    @router.get("/skills/{skill_name}/SKILL.md", include_in_schema=False)
    async def skill_document(skill_name: str) -> Response:
        if skill_name not in allowed_skills:
            return Response(status_code=404)
        repo = "gyf2026/locket-memory"
        mirror = ""
        if get_update_config is not None:
            cfg = get_update_config()
            repo = (getattr(cfg, "repo", "") or repo).strip()
            mirror = (getattr(cfg, "mirror", "") or "").strip()
        repo_root = Path(__file__).resolve().parents[3]
        local_skill = repo_root / "skills" / skill_name / "SKILL.md"
        if local_skill.is_file():
            return FileResponse(
                local_skill,
                media_type="text/markdown; charset=utf-8",
                headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"},
            )
        raw_url = f"https://raw.githubusercontent.com/{repo}/main/skills/{skill_name}/SKILL.md"
        return RedirectResponse(apply_mirror(raw_url, mirror))

    @router.get("/downloads/{filename}", include_in_schema=False)
    async def recorder_download(filename: str) -> Response:
        repo = "gyf2026/locket-memory"
        mirror = ""
        if get_update_config is not None:
            cfg = get_update_config()
            repo = (getattr(cfg, "repo", "") or repo).strip()
            mirror = (getattr(cfg, "mirror", "") or "").strip()

        repo_root = Path(__file__).resolve().parents[3]
        if filename in allowed_scripts:
            local_script = repo_root / filename
            if local_script.is_file():
                return FileResponse(local_script, filename=filename, media_type="text/plain; charset=utf-8")
            raw_url = f"https://raw.githubusercontent.com/{repo}/main/{filename}"
            return RedirectResponse(apply_mirror(raw_url, mirror))

        if filename not in allowed_release_assets:
            return Response(status_code=404)

        local = repo_root / "desktop" / "dist" / filename
        if local.is_file():
            if filename.endswith(".zip"):
                media_type = "application/zip"
            elif filename.endswith(".tar.gz"):
                media_type = "application/gzip"
            elif filename.endswith(".json"):
                media_type = "application/json"
            elif filename.endswith(".txt"):
                media_type = "text/plain; charset=utf-8"
            else:
                media_type = "application/octet-stream"
            return FileResponse(local, filename=filename, media_type=media_type)

        release_url = f"https://github.com/{repo}/releases/latest/download/{filename}"
        return RedirectResponse(apply_mirror(release_url, mirror))

    @router.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html", headers=PAGE_HEADERS)

    @router.get("/record", include_in_schema=False)
    def record() -> FileResponse:
        return FileResponse(WEB_DIR / "record.html", headers=PAGE_HEADERS)

    return router


class _NoCacheStatic(StaticFiles):
    """每次都向服务端确认(ETag),升级后浏览器不会用旧脚本。"""

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp


def web_static() -> StaticFiles:
    return _NoCacheStatic(directory=WEB_DIR)
