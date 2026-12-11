"""分页、时区与运行时语言契约(需求 28.4、28.5、28.6)。"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mcp import Client

from locket_server.admin import AdminService
from locket_server.app import Runtime, build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.config import load_config
from locket_server.context.organizer import ContextOrganizer
from locket_server.llm import ChatReply
from locket_server.mcp_server import build_mcp
from locket_server.pagination import clamp_limit, clamp_offset, page
from locket_server.service import MemoryService
from locket_server.store import Principal, Store
from locket_server.timeutil import utcnow
from locket_server.work_store import compute_pending_actions

W = {"X-Locket-Admin": "1"}


class _EchoChat:
    def __init__(self, registry: dict[str, list[dict]]) -> None:
        self.registry = registry

    def chat(self, messages, tools=None):  # noqa: ANN001
        content = messages[-1]["content"]
        for body, items in self.registry.items():
            if body and body in content:
                return ChatReply(json.dumps({"items": items}, ensure_ascii=False))
        return ChatReply(json.dumps({"items": []}))

    def describe(self) -> str:
        return "echo"


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.admin.in_container", lambda: False)
    monkeypatch.setattr("locket_server.app.in_container", lambda: False)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)
    (tmp_path / "locket.toml").write_text("[speaker]\nenabled = false\n", encoding="utf-8")
    yield


@pytest.fixture
def rt() -> Iterator[Runtime]:
    runtime = build_runtime(load_config(), asr=FakeASR(), chat=None)
    runtime.admin = AdminService(runtime.store, runtime)  # type: ignore[arg-type]
    yield runtime
    runtime.store.close()


def local(rt: Runtime) -> TestClient:
    return TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 1))


def test_page_helper_shapes() -> None:
    assert clamp_limit("abc") == 20 and clamp_limit(500) == 100 and clamp_limit(0) == 1
    assert clamp_offset(-3) == 0 and clamp_offset("7") == 7
    first = page([1, 2, 3], 2, 0)
    assert first == {"items": [1, 2], "has_more": True, "next_offset": 2, "offset": 0}
    assert page([1], 2, 2) == {"items": [1], "has_more": False, "next_offset": None, "offset": 2}


def test_admin_lists_share_limit_offset_and_timezone(rt: Runtime) -> None:
    c = local(rt)
    for index in range(3):
        rt.store.add_admin_log("owner", "test", f"detail={index}")
    src = rt.store.ensure_source("desk", "device")
    now = utcnow()
    for index in range(3):
        rt.store.add_memory(src, "observation", f"原型第 {index} 版", created_at=now - timedelta(minutes=index))

    log = c.get("/api/admin/log?limit=2").json()
    assert len(log["items"]) == 2
    assert log["has_more"] is True and log["next_offset"] == 2
    assert log["timezone"]
    rest = c.get("/api/admin/log?limit=2&offset=2").json()
    assert len(rest["items"]) == 1 and rest["has_more"] is False and rest["next_offset"] is None

    found = c.get("/api/admin/search?q=原型&limit=2").json()
    assert len(found["items"]) == 2 and found["has_more"] is True and found["next_offset"] == 2
    assert found["timezone"]
    more = c.get("/api/admin/search?q=原型&limit=2&offset=2").json()
    assert len(more["items"]) == 1 and more["next_offset"] is None
    assert {i["id"] for i in found["items"]} & {i["id"] for i in more["items"]} == set()

    trash = c.get("/api/admin/trash").json()
    assert trash["has_more"] is False and trash["next_offset"] is None and trash["timezone"]

    memories = c.get("/api/memories?limit=1").json()
    assert len(memories["items"]) == 1 and memories["has_more"] is True and memories["next_offset"] == 1
    assert memories["timezone"]


async def test_mcp_tools_page_with_cursor(tmp_path: Path) -> None:
    store = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    try:
        service = MemoryService(store, utcnow().astimezone().tzinfo)  # type: ignore[arg-type]
        desk = store.ensure_source("desk", "device")
        pad = store.ensure_source("pad", "device")
        now = utcnow()
        for index in range(3):
            store.add_memory(
                desk, "observation", f"原型第 {index} 版", created_at=now - timedelta(minutes=index),
                tags={"topic": ["预算" if index < 2 else "招聘"]},
            )
        store.add_memory(pad, "observation", "平板上的记录", created_at=now)
        mcp = build_mcp(service, store.verify_token, Principal("t", frozenset({"read", "write", "work:read"})))
        async with Client(mcp) as client:
            for idx in range(3):
                await client.call_tool("report", {"items": [{"type": "note", "statement": f"原型第 {idx} 版"}]})
            registry = {
                f"[note] 原型第 {idx} 版": [{"type": "note", "statement": f"原型第 {idx} 版"}] for idx in range(3)
            }
            ContextOrganizer(service.context, _EchoChat(registry)).run_once()
            first = (await client.call_tool("query_facts", {"text": "原型", "limit": 2})).structured_content
            assert len(first["hits"]) == 2 and first["has_more"] is True and first["next_cursor"] == "o:2"
            second = (
                await client.call_tool("query_facts", {"text": "原型", "limit": 2, "cursor": first["next_cursor"]})
            ).structured_content
            assert len(second["hits"]) == 1 and second["has_more"] is False and second["next_cursor"] is None

            sources = (await client.call_tool("list_sources", {"limit": 1})).structured_content
            assert len(sources["items"]) == 1 and sources["has_more"] is True
            next_sources = (await client.call_tool("list_sources", {
                "limit": 1, "cursor": sources["next_cursor"],
            })).structured_content
            assert next_sources["items"] and next_sources["items"] != sources["items"]
            assert (await client.call_tool("list_sources", {"cursor": "s:1"})).is_error
    finally:
        store.close()


def test_runtime_messages_follow_lang() -> None:
    zh = compute_pending_actions({}, "Asia/Shanghai", scopes={"admin", "memory:read"}, lang="zh")
    en = compute_pending_actions({}, "Asia/Shanghai", scopes={"admin", "memory:read"}, lang="en")
    assert "首次接入 Locket MCP" in zh[0]["message"]
    assert "First time using Locket MCP" in en[0]["message"]
    assert "日常记忆与交谈摘要" in zh[0]["message"] and "daily memories" in en[0]["message"]
    assert compute_pending_actions({}, "Asia/Shanghai", scopes={"admin", "memory:read"})[0]["message"] == zh[0]["message"]

    scheduled = {
        "initial_sync_completed_at": "2026-01-01T00:00:00+00:00",
        "sync_scheduled": True,
        "schedule_times": ["12:00"],
    }
    assert "定时汇总同步" in compute_pending_actions(scheduled, "Asia/Shanghai", lang="zh")[0]["message"]
    assert "scheduled summary sync" in compute_pending_actions(scheduled, "Asia/Shanghai", lang="en")[0]["message"]
