"""立即整理(需求 3.8):不等定时任务,最后一段也整理;待整理句数;与定时整理互斥。"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from locket_server.admin import OWNER, AdminService
from locket_server.app import Runtime, build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.config import load_config
from locket_server.llm import ChatReply, FakeChatClient
from locket_server.service import InvalidInput
from locket_server.store import Principal
from locket_server.timeutil import utcnow

AGENT = Principal("claude", frozenset({"read", "admin"}))
SUMMARY = json.dumps({"title": "外壳", "summary": "讨论了吊坠外壳", "topics": ["原型"], "people": [], "keywords": []},
                     ensure_ascii=False)  # fmt: skip


class AlwaysReply(FakeChatClient):
    def chat(self, messages, tools=None):  # noqa: ANN001, ANN201
        self.requests.append({"messages": messages})
        system = messages[0]["content"] if messages else ""
        return ChatReply("- 正在做吊坠原型" if "画像" in system else SUMMARY)


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)
    monkeypatch.setattr("locket_server.app.in_container", lambda: False)
    yield


def runtime(chat: object | None) -> Runtime:
    rt = build_runtime(load_config(), asr=FakeASR(), chat=chat)  # type: ignore[arg-type]
    rt.admin = AdminService(rt.store, rt)
    return rt


def add_recent_segment(rt: Runtime, text: str = "周五之前把外壳定下来") -> None:
    src = rt.store.ensure_source("mic", "mic")
    now = utcnow()
    rt.store.add_segment(src, None, now - timedelta(seconds=20), now - timedelta(seconds=10), "zh", text, None)


def test_scheduled_run_waits_but_organize_now_does_not() -> None:
    rt = runtime(AlwaysReply())
    add_recent_segment(rt)
    assert rt.summarizer.run_summary(utcnow()) == 0  # 刚说完,定时整理还在等
    assert rt.summarizer.pending() == 1
    assert rt.admin is not None
    r = rt.admin.organize_now(AGENT)
    assert r["summaries"] == 1 and r["pending"] == 0 and r["profile"] in (0, 1)
    assert [m.kind for m in rt.store.memories(kinds=["summary"], limit=5)] == ["summary"]
    assert "organize_now" in [e["action"] for e in rt.admin.admin_log(OWNER)]
    rt.store.close()


def test_organize_without_model() -> None:
    rt = runtime(None)
    assert rt.admin is not None
    with pytest.raises(InvalidInput, match="模型"):
        rt.admin.organize_now(OWNER)
    rt.store.close()


def test_manual_and_scheduled_runs_do_not_overlap() -> None:
    started, release = threading.Event(), threading.Event()

    class Slow(AlwaysReply):
        def chat(self, messages, tools=None):  # noqa: ANN001, ANN201
            started.set()
            release.wait(5)
            return super().chat(messages, tools)

    rt = runtime(Slow())
    add_recent_segment(rt)
    assert rt.admin is not None
    t = threading.Thread(target=rt.admin.organize_now, args=(OWNER,))
    t.start()
    assert started.wait(5)
    assert rt.summarizer.tick(utcnow()) == {"summaries": None, "profiles": None, "busy": True}  # 定时任务本轮跳过
    release.set()
    t.join(5)
    assert len(rt.store.memories(kinds=["summary"], limit=5)) == 1
    rt.store.close()


def test_organize_over_http_and_mcp_tool_listed() -> None:
    rt = runtime(AlwaysReply())
    add_recent_segment(rt)
    c = TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 1))
    assert c.get("/api/admin/organize").json()["pending"] == 1
    r = c.post("/api/admin/organize", json={}, headers={"X-Locket-Admin": "1"})
    assert r.status_code == 200 and r.json()["summaries"] == 1
    from locket_server.mcp_server import build_mcp

    mcp = build_mcp(rt.service, rt.store.verify_token, AGENT, admin=rt.admin)
    import asyncio

    from mcp import Client

    async def tools() -> set[str]:
        async with Client(mcp) as client:
            return {t.name for t in (await client.list_tools()).tools}

    assert "organize_now" in asyncio.run(tools())
    rt.store.close()


def test_web_model_rules_save_hot_apply_and_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from locket_server.memory_rules import DEFAULT_MEMORY_RULES

    rt = runtime(AlwaysReply())
    client = TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 1))
    endpoint = "/api/admin/memory_rules"
    headers = {"X-Locket-Admin": "1"}
    try:
        assert client.get(endpoint).json() == {"rules": DEFAULT_MEMORY_RULES, "custom": []}
        updated = client.post(endpoint, headers=headers, json={"rules": {"summary": "整理时保持人名原文。"}})
        assert updated.status_code == 200
        assert updated.json()["custom"] == ["summary"]
        assert load_config().memory_rules["summary"] == "整理时保持人名原文。"
        assert "整理时保持人名原文。" in rt.summarizer._summary_prompt(False)
        assert rt.summarizer.rules["profile"] == DEFAULT_MEMORY_RULES["profile"]
        second = client.post(endpoint, headers=headers, json={"rules": {"profile": "网页验证画像规则。"}})
        assert second.json()["rules"]["summary"] == "整理时保持人名原文。"
        assert client.post(endpoint, headers=headers, json={"rules": {"summary": " "}}).status_code == 400

        def offline() -> dict[str, str]:
            raise httpx.ConnectError("offline")

        monkeypatch.setattr("locket_server.admin.fetch_repository_rules", offline)
        assert client.post(endpoint + "/reset", headers=headers, json={}).status_code == 400
        assert client.get(endpoint).json() == second.json()

        repository = DEFAULT_MEMORY_RULES | {"summary": "仓库新规则。"}
        monkeypatch.setattr("locket_server.admin.fetch_repository_rules", lambda: repository)
        restored = client.post(endpoint + "/reset", headers=headers, json={})
        assert restored.json() == {"rules": repository, "custom": []}
        assert load_config().memory_rules == repository
        assert "仓库新规则。" in rt.summarizer._summary_prompt(False)
    finally:
        rt.store.close()
