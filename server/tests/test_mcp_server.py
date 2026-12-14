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

from locket_server.context.organizer import ContextOrganizer
from locket_server.llm import ChatReply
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


class _EchoChat:
    """回显 items 的假整理模型。"""

    def __init__(self, items: list[dict]) -> None:
        self.items = items

    def chat(self, messages, tools=None):  # noqa: ANN001
        return ChatReply(json.dumps({"items": self.items}, ensure_ascii=False))

    def describe(self) -> str:
        return "echo"


def _organize(service: MemoryService, items: list[dict]) -> None:
    ContextOrganizer(service.context, _EchoChat(items)).run_once()


def _latest_fact(service: MemoryService):  # noqa: ANN202
    return service.context.repo.one("SELECT * FROM ctx_facts ORDER BY id DESC LIMIT 1")


def error_text(result) -> str:  # noqa: ANN001
    assert result.is_error
    return result.content[0].text


async def test_tools_listed(service: MemoryService, store: Store) -> None:
    mcp = build_mcp(service, store.verify_token, Principal("t", frozenset({"read"})))
    async with Client(mcp) as client:
        tools = {t.name for t in (await client.list_tools()).tools}
    assert tools == {
        "get_my_permissions",
        "search_transcript",
        "get_conversation",
        "get_status",
        "list_sources",
        "list_input_events",
        "read_input_original",
        "submit_reference",
        "link_evidence",
        "list_linked_evidence",
        "ack_sync_status",
        "report",
        "query_facts",
        "resolve_entity",
        "get_evidence",
        "get_handoff",
        "list_project_history",
        "list_agent_conversations",
        "list_changes",
        "confirm_fact",
        "update_fact",
        "delete_fact",
        "get_insights",
        "respond_insight",
    }


async def test_handoff_is_advertised_only_for_work_read(service: MemoryService, store: Store) -> None:
    for scopes, granted in (({"work:read"}, True), ({"profile:read"}, False), ({"work:write"}, False)):
        principal = Principal("bot", frozenset(scopes))
        async with Client(build_mcp(service, store.verify_token, principal)) as client:
            permissions = payload(await client.call_tool("get_my_permissions", {}))
            assert ("get_handoff" in permissions["allowed_tools"]) is granted
            response = await client.call_tool("get_handoff", {"project": "missing"})
            if granted:
                assert payload(response)["gaps"][0]["type"] == "entity_unmatched"
            else:
                assert "work:read" in error_text(response)


async def test_read_with_read_scope(service: MemoryService, store: Store) -> None:
    mcp = build_mcp(service, store.verify_token, Principal("cursor", frozenset({"read"})))
    async with Client(mcp) as client:
        hits = payload(await client.call_tool("search_transcript", {"query": "原型"}))
        assert len(hits["items"]) == 1
        assert "instructions" in hits["_locket_update"]
        assert hits["_locket_update"]["initial_sync_required"] is False
        assert payload(await client.call_tool("query_facts", {}))["hits"] == []
        status = payload(await client.call_tool("get_status", {}))
        assert status["serve"] == {"running": False}
        assert "_locket_update" not in status
        # 越权写入被拒绝
        err = error_text(await client.call_tool("report", {"items": [{"type": "note", "statement": "x"}]}))
        assert "write" in err
        err = error_text(await client.call_tool("delete_fact", {"fact_id": 1}))
        assert "not_found" in err or "delete" in err
    assert store.stats()["segments"] == 1


async def test_write_only_cannot_read(service: MemoryService, store: Store) -> None:
    mcp = build_mcp(service, store.verify_token, Principal("logger", frozenset({"write"})))
    async with Client(mcp) as client:
        assert "读取权限" in error_text(await client.call_tool("query_facts", {"text": "原型"}))
        result = payload(await client.call_tool("report", {"items": [{"type": "note", "statement": "用户在赶工"}]}))
        assert result["organize"] == "pending"
    _organize(service, [{"type": "note", "statement": "用户在赶工"}])
    fact = _latest_fact(service)
    assert fact is not None and fact["owner_token"] == "logger"


async def test_observation_source_cannot_be_spoofed(service: MemoryService, store: Store) -> None:
    mcp = build_mcp(service, store.verify_token, Principal("claude", frozenset({"read", "write"})))
    async with Client(mcp) as client:
        result = await client.call_tool("report", {"items": [{"type": "note", "statement": "x"}]})
    assert payload(result)["organize"] == "pending"
    _organize(service, [{"type": "note", "statement": "x"}])
    assert _latest_fact(service)["owner_token"] == "claude"  # type: ignore[index]


async def test_no_principal_rejected(service: MemoryService, store: Store) -> None:
    mcp = build_mcp(service, store.verify_token, None)
    async with Client(mcp) as client:
        assert "令牌" in error_text(await client.call_tool("query_facts", {}))


async def test_invalid_input_reported(service: MemoryService, store: Store) -> None:
    mcp = build_mcp(service, store.verify_token, Principal("t", frozenset({"read", "write", "delete"})))
    async with Client(mcp) as client:
        assert "ISO 8601" in error_text(await client.call_tool("query_facts", {"text": "x", "since": "昨天"}))
        assert payload(await client.call_tool("report", {"items": [{"type": "note", "statement": "测试"}]}))["organize"] == "pending"
        _organize(service, [{"type": "note", "statement": "测试"}])
        fid = _latest_fact(service)["id"]
        assert "invalid_transition" in error_text(await client.call_tool("update_fact", {"fact_id": fid, "state": "bogus"}))


async def test_update_fact_records_edits_and_requires_write(service: MemoryService, store: Store) -> None:
    mcp = build_mcp(service, store.verify_token, Principal("kiro", frozenset({"read", "write"})))
    async with Client(mcp) as client:
        assert payload(await client.call_tool("report", {"items": [{"type": "note", "statement": "用户在赶工"}]}))["organize"] == "pending"
        _organize(service, [{"type": "note", "statement": "用户在赶工"}])
        fid = _latest_fact(service)["id"]
        updated = payload(await client.call_tool("update_fact", {
            "fact_id": fid, "statement": "用户在赶工,周五交原型", "reason": "补充",
        }))
        assert updated["fact"]["statement"] == "用户在赶工,周五交原型"
        edits = service.context.get_fact_edits(Principal("kiro", frozenset({"read"})), fid)["edits"]
        assert edits[0]["actor"] == "kiro" and edits[0]["before"] == "用户在赶工"
    reader = build_mcp(service, store.verify_token, Principal("viewer", frozenset({"read"})))
    async with Client(reader) as client:
        assert "write" in error_text(await client.call_tool("update_fact", {"fact_id": fid, "statement": "x"}))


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
            hits = payload(await client.call_tool("search_transcript", {"query": "原型"}))
            assert hits["items"][0]["source"] == "desk"
            assert "write" in error_text(await client.call_tool("report", {"items": [{"type": "note", "statement": "x"}]}))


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
    assert not {"delete_fact", "report", "pause_listening"} & set(READ_TOOLS)


async def test_agent_updates_fact(service: MemoryService, store: Store) -> None:
    """需求 21.2:带 write 的 Agent 可以修改未确认事实,修改者记为令牌名称;只读令牌不行。"""
    service.context.report(
        Principal("claude", frozenset({"memory:write"})), items=[{"type": "note", "statement": "用户住在北京"}],
    )
    _organize(service, [{"type": "note", "statement": "用户住在北京"}])
    fid = _latest_fact(service)["id"]
    reader = build_mcp(service, store.verify_token, Principal("viewer", frozenset({"read"})))
    async with Client(reader) as client:
        assert "write" in error_text(await client.call_tool("update_fact", {"fact_id": fid, "statement": "x"}))
    writer = build_mcp(service, store.verify_token, Principal("kiro", frozenset({"read", "write"})))
    async with Client(writer) as client:
        out = payload(await client.call_tool("update_fact", {"fact_id": fid, "statement": "用户住在上海", "reason": "搬家了"}))
        assert out["fact"]["statement"] == "用户住在上海"
        edits = service.context.get_fact_edits(Principal("kiro", frozenset({"read"})), fid)["edits"]
        assert edits[0]["actor"] == "kiro" and edits[0]["reason"] == "搬家了" and edits[0]["before"] == "用户住在北京"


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
            hits = payload(await client.call_tool("search_transcript", {"query": "原型"}))
            assert hits["items"][0]["source"] == "desk"
