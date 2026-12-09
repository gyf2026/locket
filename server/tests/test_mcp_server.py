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
        "get_my_permissions",
        "get_handoff_context",
        "get_current_context",
        "search_memory",
        "get_profile",
        "report_user_profile",
        "get_status",
        "list_sources",
        "list_commitments",
        "set_commitment_done",
        "add_observation",
        "forget",
        "delete_work_update",
        "delete_profile_fact",
        "list_topics",
        "list_people",
        "get_day",
        "get_conversation",
        "update_memory",
        "get_memory_history",
        "revert_memory",
        "list_projects",
        "get_project_state",
        "report_work_progress",
        "log_activity",
        "find_activity",
        "get_timeline",
        "ack_sync_status",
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
        assert "delete" in err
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
    mcp = build_mcp(service, store.verify_token, Principal("t", frozenset({"read", "write", "delete"})))
    async with Client(mcp) as client:
        assert "ISO 8601" in error_text(await client.call_tool("search_memory", {"query": "x", "since": "昨天"}))
        assert "无效" in error_text(await client.call_tool("forget", {"ids": ["42"]}))


async def test_revert_memory_undoes_an_edit(service: MemoryService, store: Store) -> None:
    mcp = build_mcp(service, store.verify_token, Principal("kiro", frozenset({"read", "write"})))
    async with Client(mcp) as client:
        mid = payload(await client.call_tool("add_observation", {"text": "用户在赶工"}))["id"]
        payload(await client.call_tool("update_memory", {"id": mid, "text": "用户在赶工,周五交原型", "reason": "补充"}))
        history = payload(await client.call_tool("get_memory_history", {"id": mid}))["history"]
        assert history[0]["editor"] == "kiro"
        restored = payload(await client.call_tool("revert_memory", {"id": mid, "edit_id": history[0]["id"]}))
        assert restored["text"] == "用户在赶工"
        assert "没有修改记录" in error_text(await client.call_tool("revert_memory", {"id": mid, "edit_id": 999}))
    reader = build_mcp(service, store.verify_token, Principal("viewer", frozenset({"read"})))
    async with Client(reader) as client:
        assert "write" in error_text(await client.call_tool("revert_memory", {"id": mid, "edit_id": history[0]["id"]}))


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


# ---- 管理工具(需求 17) ----


@pytest.fixture
def admin_mcp(service: MemoryService, store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    import os

    from locket_server.admin import AdminService, ConfigOnlyRuntime
    from locket_server.config import load_config

    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "locket.toml").write_text("# 注释\n", encoding="utf-8")
    admin = AdminService(store, ConfigOnlyRuntime(load_config()))
    return lambda principal: build_mcp(service, store.verify_token, principal, admin=admin)


async def test_admin_tools_only_with_admin_service(service: MemoryService, store: Store, admin_mcp) -> None:  # noqa: ANN001
    plain = build_mcp(service, store.verify_token, Principal("t", frozenset({"read"})))
    async with Client(plain) as client:
        assert "get_settings" not in {t.name for t in (await client.list_tools()).tools}
    async with Client(admin_mcp(Principal("a", frozenset({"read", "admin"})))) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert {"get_settings", "pause_listening", "set_mic", "set_asr", "use_llm", "approve_device"} <= names
    assert not {"configure_llm", "add_token", "test_llm"} & names  # 本人专属操作不暴露给 Agent


async def test_admin_tools_permissions(admin_mcp, tmp_path: Path) -> None:  # noqa: ANN001
    async with Client(admin_mcp(Principal("reader", frozenset({"read"})))) as client:
        assert "admin" in error_text(await client.call_tool("get_settings", {}))
    async with Client(admin_mcp(Principal("claude", frozenset({"read", "admin"})))) as client:
        settings = payload(await client.call_tool("get_settings", {}))
        assert settings["modules"][1] == {"id": "image", "name": "图片", "state": "planned", "detail": "暂未开放"}
        err = error_text(await client.call_tool("use_llm", {"provider": "openai", "model": "gpt-x"}))
        assert "管理后台" in err
        result = payload(await client.call_tool("set_mic", {"enabled": False}))
        assert "重启" in result["restart_needed"][0]
        assert "serve" in error_text(await client.call_tool("pause_listening", {"paused": True}))
        log = payload(await client.call_tool("get_admin_log", {}))["log"]
    assert log[0]["actor"] == "claude" and log[0]["action"] == "set_mic"
    assert "# 注释" in (tmp_path / "locket.toml").read_text(encoding="utf-8")


async def test_auto_approved_tools_exist_and_only_read(admin_mcp) -> None:  # noqa: ANN001
    """一键接入里自动批准的工具都真实存在,而且都只需要 read 范围。"""
    from locket_server.connect import READ_TOOLS

    async with Client(admin_mcp(Principal("r", frozenset({"read"})))) as client:
        read_names = {t.name for t in (await client.list_tools()).tools}
    assert set(READ_TOOLS) <= read_names
    assert not {"forget", "add_observation", "pause_listening"} & set(READ_TOOLS)


async def test_agent_updates_memory(service: MemoryService, store: Store) -> None:
    """需求 21.2:带 write 的 Agent 可以修改记忆,修改者记为令牌名称;只读令牌不行。"""
    mid = service.add_observation(Principal("claude", frozenset({"write"})), "用户住在北京")
    reader = build_mcp(service, store.verify_token, Principal("viewer", frozenset({"read"})))
    async with Client(reader) as client:
        assert "write" in error_text(await client.call_tool("update_memory", {"id": mid, "text": "x"}))
    writer = build_mcp(service, store.verify_token, Principal("kiro", frozenset({"read", "write"})))
    async with Client(writer) as client:
        out = payload(await client.call_tool("update_memory", {"id": mid, "text": "用户住在上海", "reason": "搬家了"}))
        assert out["text"] == "用户住在上海" and out["edited_by"] == "kiro"
        history = payload(await client.call_tool("get_memory_history", {"id": mid}))["history"]
        assert history[0]["reason"] == "搬家了" and history[0]["before"]["text"] == "用户住在北京"
        assert "转写原文不能修改" in error_text(await client.call_tool("update_memory", {"id": "s:1", "text": "x"}))


@pytest.mark.parametrize("base", ["https://mac.tailnet.ts.net:8443", "http://192.168.1.5:8765", "https://locket.example.com"])
async def test_http_works_through_tailscale_lan_and_public(service: MemoryService, store: Store, base: str) -> None:
    """需求 25.7:服务只监听本机时,经 Tailscale、局域网和公网隧道来的请求(Host 不是 localhost)也能用,令牌把关。"""
    from mcp.client.streamable_http import streamable_http_client

    token = store.add_token("remote", ["read"])
    app = http_app(service, store)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=base) as anon:
            assert (await anon.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})).status_code == 401
        http = httpx.AsyncClient(transport=transport, base_url=base, headers={"Authorization": f"Bearer {token}"})
        async with http, Client(streamable_http_client(f"{base}/mcp", http_client=http)) as client:
            hits = payload(await client.call_tool("search_memory", {"query": "原型"}))
            assert hits["items"][0]["source"] == "desk"
