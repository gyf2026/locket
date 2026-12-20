"""状态看板:单页 HTML 加 JSON 接口。本机回环地址免令牌,其他地址需要 read 令牌。

看板只显示摘要、观察和画像,不显示原始转写全文。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from .admin_api import has_console_session
from .ingest import bearer_token
from .pagination import with_next_offset
from .permissions import has_any_read
from .service import InvalidInput, MemoryService, PermissionDenied
from .xiaozhi import is_local_request
from .store import Principal, Store

OWNER = Principal("dashboard", frozenset({"read"}))
DASHBOARD_KINDS = ("conversation", "summary", "activity", "observation", "profile")


def dashboard_router(
    store: Store, service: MemoryService, status_fn: Callable[[], dict[str, Any]]
) -> APIRouter:
    router = APIRouter()

    def principal(request: Request, token: str | None) -> Principal:
        if has_console_session(request):
            return OWNER
        given = bearer_token(request.headers.get("authorization")) or token
        require_token = getattr(request.app.state, "require_access_token", lambda: False)()
        has_password = bool(getattr(request.app.state, "password_hash", lambda: "")())
        if not require_token and not has_password and not given and request.url.hostname in {"localhost", "127.0.0.1", "::1"}:
            if is_local_request(request.client.host if request.client else None, request.headers):
                return OWNER
        found = store.verify_token(given) if given else None
        if found is not None and found.bounded and request.url.path != "/api/status":
            raise HTTPException(403, "请通过 MCP 查询授权范围内的结构化事实")
        if found is None or not (has_any_read(found) or ("system:read" in found.scopes and request.url.path == "/api/status")):
            raise HTTPException(401, "从其他设备访问看板需要带 read 权限的令牌:在地址后加 ?token=...")
        return found

    @router.get("/api/status")
    def api_status(request: Request, token: str | None = Query(default=None)) -> dict[str, Any]:
        p = principal(request, token)
        return status_fn() if p is OWNER or "owner" in p.scopes else service.get_status(p)

    @router.get("/api/memories")
    def api_memories(
        request: Request,
        token: str | None = Query(default=None),
        limit: int = Query(default=20, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        topic: str | None = Query(default=None),
        person: str | None = Query(default=None),
        source: str | None = Query(default=None),
    ) -> dict[str, Any]:
        """摘要、交谈、观察、画像;不返回原始转写。"""
        p = principal(request, token)
        if topic or person or source:
            res = service.search_memory_page(p, limit=limit, topic=topic, person=person, source=source, offset=offset)
        else:
            raw = store.memories(kinds=list(DASHBOARD_KINDS), limit=limit + 1, offset=offset)
            has_more = len(raw) > limit
            items = raw[:limit]
            by_id = {d["id"]: d for d in service.get_items(p, [i.id for i in items])}
            res = {"items": [by_id[i.id] for i in items if i.id in by_id], "has_more": has_more}  # 保持从新到旧
        return {**with_next_offset(res, offset), "timezone": service.tz_name()}

    @router.get("/api/commitments")
    def api_commitments(
        request: Request,
        token: str | None = Query(default=None),
        category: str | None = Query(default=None),
        status: str = Query(default="all"),
        source: str | None = Query(default=None),
        person: str | None = Query(default=None),
        limit: int = Query(default=20, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        p = principal(request, token)
        try:
            res = service.list_commitments(
                p, category=category, status=status, source=source, person=person, limit=limit, offset=offset,
            )
        except InvalidInput as err:
            raise HTTPException(400, str(err)) from None
        except PermissionDenied as err:
            raise HTTPException(403, str(err)) from None
        return {**res, "timezone": service.tz_name()}

    @router.get("/api/sources")
    def api_sources(request: Request, token: str | None = Query(default=None)) -> dict[str, Any]:
        p = principal(request, token)
        return {"sources": service.list_memory_sources(p)}

    @router.get("/api/tags")
    def api_tags(
        request: Request,
        token: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=200),
    ) -> dict[str, Any]:
        p = principal(request, token)
        try:
            return {"topics": service.list_topic_directory(p, limit), "people": service.list_tags(p, "person", limit=limit)}
        except PermissionDenied as err:
            raise HTTPException(403, str(err)) from None

    @router.get("/api/day")
    def api_day(request: Request, token: str | None = Query(default=None), date: str | None = None) -> dict[str, Any]:
        p = principal(request, token)
        try:
            return service.get_day(p, date)
        except InvalidInput as err:
            raise HTTPException(400, str(err)) from None
        except PermissionDenied as err:
            raise HTTPException(403, str(err)) from None

    @router.get("/api/days")
    def api_days(
        request: Request, token: str | None = Query(default=None), month: str | None = None, source: str | None = None,
    ) -> dict[str, Any]:
        p = principal(request, token)
        try:
            return service.get_days(p, month, source=source)
        except InvalidInput as err:
            raise HTTPException(400, str(err)) from None
        except PermissionDenied as err:
            raise HTTPException(403, str(err)) from None

    return router
