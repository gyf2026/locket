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


def test_organize_now_scoped_materials_transcripts_and_invalid() -> None:
    rt = runtime(AlwaysReply())
    try:
        from locket_server.context.organizer import ContextOrganizer
        from test_context_organizer import A, FakeChat

        rt.context_organizer = ContextOrganizer(rt.service.context, FakeChat({"items": []}))
        rt.service.context.report(A, text="一条待整理材料")
        add_recent_segment(rt, "一段待整理录音")

        c = TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 1))
        h = {"X-Locket-Admin": "1"}
        assert c.post("/api/admin/organize", json={"scope": "invalid"}, headers=h).status_code == 400

        r_mat = c.post("/api/admin/organize", json={"scope": "materials"}, headers=h)
        assert r_mat.status_code == 200
        body_mat = r_mat.json()
        assert body_mat["scope"] == "materials"
        assert body_mat["context_materials"] == 1
        assert body_mat["summaries"] == 0
        assert body_mat["pending"] == 1
        assert body_mat["materials_pending"] == 0

        r_tr = c.post("/api/admin/organize", json={"scope": "transcripts"}, headers=h)
        assert r_tr.status_code == 200
        body_tr = r_tr.json()
        assert body_tr["scope"] == "transcripts"
        assert body_tr["summaries"] == 1
        assert body_tr["pending"] == 0
    finally:
        rt.store.close()


def test_reorganize_memory_splits_multi_device_and_preserves_history() -> None:
    class SplitChat(FakeChatClient):
        def chat(self, messages, tools=None):  # noqa: ANN001, ANN201
            self.requests.append({"messages": messages})
            system = messages[0]["content"] if messages else ""
            if "画像" in system:
                return ChatReply("- 测试画像")
            if "单条录音记忆重新整理" in system:
                return ChatReply(json.dumps({
                    "items": [
                        {
                            "sources": ["macos"],
                            "start_line": 1,
                            "end_line": 2,
                            "title": "财务沟通",
                            "summary": "在电脑端沟通工程数据上传",
                            "topics": ["工作"],
                            "people": [],
                            "keywords": ["财务"],
                            "scene": "工作交流",
                        },
                        {
                            "sources": ["xiaozhi-1"],
                            "start_line": 2,
                            "end_line": 3,
                            "title": "晚间家庭",
                            "summary": "在家检查作业",
                            "topics": ["家庭"],
                            "people": [],
                            "keywords": ["作业"],
                            "scene": "家庭",
                        },
                    ],
                }, ensure_ascii=False))
            return ChatReply(json.dumps({
                "title": "混合片段",
                "summary": "混合了工作和家庭",
                "topics": ["混合"],
                "people": [],
                "keywords": ["混合"],
                "scene": "工作交流",
            }, ensure_ascii=False))

    rt = runtime(SplitChat())
    try:
        now = utcnow()
        mac = rt.store.ensure_source("macos", "device")
        esp = rt.store.ensure_source("xiaozhi-1", "device")
        rt.store.add_segment(mac, None, now - timedelta(minutes=20), now - timedelta(minutes=19), "zh", "只上传工程数据", "me")
        rt.store.add_segment(esp, None, now - timedelta(minutes=18), now - timedelta(minutes=17), "zh", "检查数学作业", "other")
        rt.store.add_segment(mac, None, now - timedelta(minutes=16), now - timedelta(minutes=15), "zh", "费用填正数", "me")
        assert rt.summarizer.organize_now(now)["summaries"] == 1
        orig = rt.store.memories(kinds=["summary", "conversation"], limit=5)[0]

        c = TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 1))
        h = {"X-Locket-Admin": "1"}
        r = c.post("/api/admin/memories/reorganize", json={"id": orig.id}, headers=h)
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["split"] is True
        assert body["count"] == 2
        assert body["memory_ids"][0] == orig.id
        assert len(body["memory_ids"]) == 2
        assert rt.store._query("PRAGMA foreign_key_check") == []

        m1_id = int(body["memory_ids"][0][2:])
        m2_id = int(body["memory_ids"][1][2:])
        s1 = {int(x[0]) for x in rt.store._query("SELECT segment_id FROM summary_segments WHERE memory_id = ?", (m1_id,))}
        s2 = {int(x[0]) for x in rt.store._query("SELECT segment_id FROM summary_segments WHERE memory_id = ?", (m2_id,))}
        assert s1 and s2 and s1.isdisjoint(s2)

        src1 = {str(x[0]) for x in rt.store._query(
            "SELECT src.name FROM memory_sources ms JOIN sources src ON src.id = ms.source_id WHERE ms.memory_id = ?",
            (m1_id,),
        )}
        src2 = {str(x[0]) for x in rt.store._query(
            "SELECT src.name FROM memory_sources ms JOIN sources src ON src.id = ms.source_id WHERE ms.memory_id = ?",
            (m2_id,),
        )}
        assert src1 == {"macos"}
        assert src2 == {"xiaozhi-1"}

        mat1 = {int(x[0]) for x in rt.store._query(
            f"SELECT DISTINCT material_id FROM ctx_voice_segments WHERE segment_id IN ({','.join('?' * len(s1))})",
            tuple(s1),
        )}
        mat2 = {int(x[0]) for x in rt.store._query(
            f"SELECT DISTINCT material_id FROM ctx_voice_segments WHERE segment_id IN ({','.join('?' * len(s2))})",
            tuple(s2),
        )}
        assert mat1 and mat2 and mat1.isdisjoint(mat2)

        history = rt.store.memory_history(orig.id)
        assert len(history) == 1
        assert "混合" in (history[0]["before"]["title"] or "")
    finally:
        rt.store.close()


def test_reorganize_memory_single_edited_and_errors() -> None:
    rt = runtime(AlwaysReply())
    try:
        add_recent_segment(rt, "周五之前把外壳定下来")
        assert rt.admin is not None
        assert rt.admin.organize_now(OWNER)["summaries"] == 1
        orig = rt.store.memories(kinds=["summary", "conversation"], limit=5)[0]
        rt.store.update_memory(orig.id, "owner", "手动编辑", text="旧的手动摘要")
        note = rt.service.create_note(OWNER, "独立手记", kind="observation")

        c = TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 1))
        h = {"X-Locket-Admin": "1"}
        assert c.post("/api/admin/memories/reorganize", json={"id": "bad"}, headers=h).status_code == 400
        assert c.post("/api/admin/memories/reorganize", json={"id": "m:99999"}, headers=h).status_code == 400
        assert c.post("/api/admin/memories/reorganize", json={"id": note["id"]}, headers=h).status_code == 400

        remote_client = TestClient(create_app(rt), base_url="http://example.com", client=("203.0.113.10", 1))
        assert remote_client.post("/api/admin/memories/reorganize", json={"id": orig.id}, headers=h).status_code in (401, 403)

        with rt.summarizer._memory_lock(int(orig.id[2:])):
            assert c.post("/api/admin/memories/reorganize", json={"id": orig.id}, headers=h).status_code == 400

        r = c.post("/api/admin/memories/reorganize", json={"id": orig.id}, headers=h)
        assert r.status_code == 200
        body = r.json()
        assert body["split"] is False and body["count"] == 1
        updated = rt.store.get_items([orig.id])[0]
        assert updated.edited_at is None and updated.edited_by is None
        assert "吊坠外壳" in updated.text
        assert len(rt.store.memory_history(orig.id)) >= 2
    finally:
        rt.store.close()
