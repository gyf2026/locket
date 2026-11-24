import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from mcp import Client

from locket_server.mcp_server import build_mcp, http_routes, resolve_principal
from locket_server.service import MemoryService, PermissionDenied
from locket_server.store import Principal, Store
from locket_server.timeutil import utcnow

SH = ZoneInfo("Asia/Shanghai")


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


@pytest.fixture
def service(store: Store) -> MemoryService:
    src = store.ensure_source("desk", "device")
    now = utcnow()
    store.add_segment(src, None, now - timedelta(minutes=3), now, "zh", "下午三点交原型")
    return MemoryService(store, SH, status_fn=lambda: {"serve": {"running": False}})


def payload(result) -> dict:  # noqa: ANN001
    assert not result.is_error, result.content
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


def error_text(result) -> str:  # noqa: ANN001
    assert result.is_error
    return result.content[0].text


async def test_tools_listed(service: MemoryService, store: Store) -> None:
    mcp = build_mcp(service, store.verify_token, Principal("t", frozenset({"read"})))
    async with Client(mcp) as client:
        tools = {t.name for t in (await client.list_tools()).tools}
    assert tools == {
        "get_current_context",
        "search_memory",
        "get_profile",
        "get_status",
        "list_sources",
        "add_observation",
        "forget",
        "list_topics",
        "list_people",
        "get_day",
        "get_conversation",
    }


async def test_read_with_read_scope(service: MemoryService, store: Store) -> None:
    mcp = build_mcp(service, store.verify_token, Principal("cursor", frozenset({"read"})))
    async with Client(mcp) as client:
        ctx = payload(await client.call_tool("get_current_context", {"minutes": 10}))
        assert ctx["items"][0]["text"] == "下午三点交原型"
        hits = payload(await client.call_tool("search_memory", {"query": "原型"}))
        assert len(hits["items"]) == 1
        status = payload(await client.call_tool("get_status", {}))
        assert status == {"serve": {"running": False}}
        # 越权写入被拒绝
        err = error_text(await client.call_tool("add_observation", {"text": "x"}))
        assert "write" in err
        err = error_text(await client.call_tool("forget", {"ids": ["s:1"]}))
        assert "write" in err
    assert store.stats()["segments"] == 1


async def test_write_only_cannot_read(service: MemoryService, store: Store) -> None:
    mcp = build_mcp(service, store.verify_token, Principal("logger", frozenset({"write"})))
    async with Client(mcp) as client:
        assert "read" in error_text(await client.call_tool("search_memory", {"query": "原型"}))
        result = payload(await client.call_tool("add_observation", {"text": "用户在赶工", "confidence": 0.8}))
    item = store.get_items([result["id"]])[0]
    assert item.source == "logger" and item.source_kind == "agent"


async def test_observation_source_cannot_be_spoofed(service: MemoryService, store: Store) -> None:
    mcp = build_mcp(service, store.verify_token, Principal("claude", frozenset({"read", "write"})))
    async with Client(mcp) as client:
        result = await client.call_tool("add_observation", {"text": "x", "source": "desk"})
    if not result.is_error:
        item = store.get_items([payload(result)["id"]])[0]
        assert item.source == "claude"


async def test_no_principal_rejected(service: MemoryService, store: Store) -> None:
    mcp = build_mcp(service, store.verify_token, None)
    async with Client(mcp) as client:
        assert "令牌" in error_text(await client.call_tool("get_profile", {}))


async def test_invalid_input_reported(service: MemoryService, store: Store) -> None:
    mcp = build_mcp(service, store.verify_token, Principal("t", frozenset({"read", "write"})))
    async with Client(mcp) as client:
        assert "ISO 8601" in error_text(await client.call_tool("search_memory", {"query": "x", "since": "昨天"}))
        assert "无效" in error_text(await client.call_tool("forget", {"ids": ["42"]}))


def test_resolve_principal_prefers_header(store: Store) -> None:
    token = store.add_token("http-agent", ["read"])
    default = Principal("stdio", frozenset({"read", "write"}))
    p = resolve_principal({"authorization": f"Bearer {token}"}, store.verify_token, default)
    assert p.name == "http-agent"
    with pytest.raises(PermissionDenied):
        resolve_principal({"authorization": "Bearer wrong"}, store.verify_token, default)
    assert resolve_principal(None, store.verify_token, default) is default


# --- HTTP ---


def http_app(service: MemoryService, store: Store) -> FastAPI:
    mcp = build_mcp(service, store.verify_token, None)
    routes, session_cm = http_routes(mcp, store.verify_token, host="127.0.0.1")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with session_cm:
            yield

    app = FastAPI(lifespan=lifespan)
    app.router.routes.extend(routes)
    return app


async def test_http_requires_bearer(service: MemoryService, store: Store) -> None:
    app = http_app(service, store)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as http:
        r = await http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        assert r.status_code == 401
        r = await http.post("/mcp", json={}, headers={"Authorization": "Bearer nope"})
        assert r.status_code == 401


async def test_http_end_to_end_with_token(service: MemoryService, store: Store) -> None:
    from mcp.client.streamable_http import streamable_http_client

    token = store.add_token("remote", ["read"])
    app = http_app(service, store)
    async with app.router.lifespan_context(app):
        http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8765",
            headers={"Authorization": f"Bearer {token}"},
        )
        async with http, Client(streamable_http_client("http://127.0.0.1:8765/mcp", http_client=http)) as client:
            hits = payload(await client.call_tool("search_memory", {"query": "原型"}))
            assert hits["items"][0]["source"] == "desk"
            assert "write" in error_text(await client.call_tool("add_observation", {"text": "x"}))


def test_times_in_user_timezone(service: MemoryService) -> None:
    p = Principal("t", frozenset({"read"}))
    item = service.get_current_context(p, 10)["items"][0]
    assert item["time"].endswith("+08:00")
    assert datetime.fromisoformat(item["time"]) <= datetime.now(UTC)
