"""八项前后端改进的后端测试：待办状态、网页手记、流式问答与引用、分页批量标签、快照备份与回收站、重启模式、来源别名、整理规则。"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from mcp import Client

from locket_server.app import Runtime, build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.config import load_config
from locket_server.context.organizer import ContextOrganizer
from locket_server.llm import ChatReply, FakeChatClient, ToolCall
from locket_server.mcp_server import build_mcp
from locket_server.portable import export_archive, import_records, read_archive, settings_changes
from locket_server.service import MemoryService
from locket_server.status import build_status
from locket_server.store import SCHEMA_VERSION, Principal, Store
from locket_server.summarize import Summarizer

W = {"X-Locket-Admin": "1"}


class _EchoChat:
    def __init__(self, items: list[dict]) -> None:
        self.items = items

    def chat(self, messages, tools=None):  # noqa: ANN001
        return ChatReply(json.dumps({"items": self.items}, ensure_ascii=False))

    def describe(self) -> str:
        return "echo"


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)
    monkeypatch.setattr("locket_server.app.in_container", lambda: False)
    yield


@pytest.fixture
def rt() -> Iterator[Runtime]:
    runtime = build_runtime(load_config(), asr=FakeASR(), chat=None)
    yield runtime
    runtime.store.close()


def local(rt: Runtime) -> TestClient:
    return TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 1))


def test_migrate_v8_to_v9_preserves_data(tmp_path: Path) -> None:
    db = tmp_path / "v8.sqlite3"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        PRAGMA user_version = 8;
        CREATE TABLE sources (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, kind TEXT NOT NULL);
        CREATE TABLE audio (
            id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id),
            path TEXT NOT NULL, started_at TEXT NOT NULL, duration_s REAL NOT NULL,
            voice_source TEXT NOT NULL DEFAULT '', keep INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE recording_receipts (source_id INTEGER NOT NULL, recording_id TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY (source_id, recording_id));
        CREATE TABLE segments (
            id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id),
            audio_id INTEGER REFERENCES audio(id) ON DELETE SET NULL,
            started_at TEXT NOT NULL, ended_at TEXT NOT NULL, language TEXT, text TEXT NOT NULL,
            speaker TEXT, speaker_label TEXT, speaker_confirmed INTEGER NOT NULL DEFAULT 0, heard_by TEXT
        );
        CREATE TABLE memories (
            id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id),
            created_at TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL,
            covers_from TEXT, covers_to TEXT, confidence REAL, title TEXT, details TEXT,
            edited_at TEXT, edited_by TEXT
        );
        CREATE TABLE memory_sources (
            memory_id INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
            source_id INTEGER NOT NULL REFERENCES sources(id),
            PRIMARY KEY (memory_id, source_id)
        );
        INSERT INTO sources(id, name, kind) VALUES (1, 'mic', 'mic');
        INSERT INTO memories(id, source_id, created_at, kind, text, details)
            VALUES (1, 1, '2026-12-01T10:00:00+00:00', 'summary', '旧摘要', '{"my_todos":["提交周报"]}');
        INSERT INTO memory_sources(memory_id, source_id) VALUES (1, 1);
        """
    )
    conn.close()

    store = Store(db, tmp_path / "audio")
    try:
        assert int(store._query("PRAGMA user_version")[0][0]) == SCHEMA_VERSION
        res = store.list_commitments()
        assert len(res["items"]) == 1
        assert res["items"][0]["text"] == "提交周报"
        assert res["items"][0]["done"] is False
    finally:
        store.close()


async def test_commitments_api_mcp_and_portable_roundtrip(rt: Runtime, tmp_path: Path) -> None:
    t0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    s_mic = rt.store.ensure_source("mic", "mic")
    s_kiro = rt.store.ensure_source("kiro", "agent")
    mid1 = rt.store.add_memory(
        s_mic,
        "conversation",
        "讨论发布计划",
        created_at=t0,
        title="发布讨论",
        details={"my_todos": ["整理发布清单", "写测试"], "their_commitments": ["周五给设计稿"], "decisions": ["周六上线"]},
        tags={"person": ["老李"]},
    )
    rt.store.add_memory(
        s_kiro,
        "activity",
        "修完前端打包",
        created_at=t0 + timedelta(minutes=10),
        title="修复构建",
        details={"where": "web-ui", "next": ["验证 Safari"]},
    )
    rt.store.set_source_meta("mic", "书房麦克风", "桌面 USB 麦", at=t0)

    c = local(rt)
    all_res = c.get("/api/commitments").json()
    assert all_res["counts"] == {"open": 5, "done": 0}
    todo = next(i for i in all_res["items"] if i["text"] == "整理发布清单")

    tog = c.post(
        "/api/admin/commitments/toggle",
        json={"memory_id": f"m:{mid1}", "category": todo["category"], "item_key": todo["item_key"], "done": True},
        headers=W,
    )
    assert tog.status_code == 200 and tog.json()["done"] is True

    open_res = c.get("/api/commitments?status=open&person=老李").json()
    assert open_res["counts"] == {"open": 3, "done": 1}
    assert all(i["text"] != "整理发布清单" for i in open_res["items"])

    done_res = c.get("/api/commitments?status=done").json()
    assert [i["text"] for i in done_res["items"]] == ["整理发布清单"]

    page1 = c.get("/api/commitments?limit=2&offset=0").json()
    assert len(page1["items"]) == 2 and page1["has_more"] is True

    # Also toggle second old commitment via service before portable roundtrip check
    old_open = rt.service.list_commitments(Principal("kiro", frozenset({"read"})), status="open")["items"]
    rt.service.set_commitment_done(
        Principal("kiro", frozenset({"write"})),
        old_open[0]["memory_id"], old_open[0]["category"], old_open[0]["item_key"], True,
    )

    # MCP tools for commitments / facts
    mcp = build_mcp(rt.service, rt.store.verify_token, Principal("kiro", frozenset({"read", "write"})))
    async with Client(mcp) as client:
        item = {"type": "todo", "statement": "检查发布脚本"}
        rep = json.loads((await client.call_tool("report", {"items": [item]})).content[0].text)
        assert rep["organize"] == "pending"
        ContextOrganizer(rt.service.context, _EchoChat([item])).run_once()
        listed = json.loads((await client.call_tool("query_facts", {"types": ["todo"]})).content[0].text)
        fid = listed["hits"][0]["id"]
        assert [h["id"] for h in listed["hits"]] == [fid]
        toggled = json.loads(
            (await client.call_tool("update_fact", {"fact_id": fid, "state": "done", "reason": "已完成"})).content[0].text
        )
        assert toggled["fact"]["state"] == "done"

    # Portable export/import preserves commitment_states, source_meta, and summarize rules
    rt.cfg = load_config()
    c.post(
        "/api/admin/summarize_rules",
        json={"vocabulary": ["Locket"], "focus": "项目排期", "ignore": "测试杂音", "window_gap_minutes": 25},
        headers=W,
    )
    archive = export_archive(rt.store, rt.cfg, ["memories", "settings"])
    sections = read_archive(json.dumps(archive, ensure_ascii=False).encode("utf-8"))
    store2 = Store(tmp_path / "copy.sqlite3", tmp_path / "audio2")
    try:
        import_records(store2, sections, ["memories"])
        done2 = store2.list_commitments(status="done")
        assert len(done2["items"]) == 2
        src_map = {s["name"]: s for s in store2.source_counts()}
        assert src_map["mic"]["alias"] == "书房麦克风"
        fresh_cfg = load_config(tmp_path / "fresh.toml")
        changes, _ = settings_changes(fresh_cfg, sections["settings"])
        assert changes["summarize.focus"] == "项目排期"
        assert changes["summarize.ignore"] == "测试杂音"
        assert changes["summarize.window_gap_minutes"] == 25
    finally:
        store2.close()


def test_create_web_note_pagination_and_batch_tag(rt: Runtime) -> None:
    c = local(rt)
    created_ids: list[str] = []
    for idx in range(4):
        r = c.post(
            "/api/admin/memories/create",
            json={
                "kind": "observation" if idx % 2 == 0 else "activity",
                "title": f"随手记 {idx}",
                "text": f"这是第 {idx} 条网页笔记",
                "topics": ["规划"],
                "people": ["小王"],
                "my_todos": ["跟进确认"] if idx % 2 == 0 else [],
                "where": "web-ui" if idx % 2 == 1 else "",
                "next_steps": ["下一步测试"] if idx % 2 == 1 else [],
            },
            headers=W,
        )
        assert r.status_code == 200
        item = r.json()
        assert item["source"] == "web"
        created_ids.append(item["id"])

    # /api/memories pagination
    m_page1 = c.get("/api/memories?limit=2&offset=0").json()
    m_page2 = c.get("/api/memories?limit=2&offset=2").json()
    assert len(m_page1["items"]) == 2 and m_page1["has_more"] is True
    assert len(m_page2["items"]) == 2 and m_page2["has_more"] is False

    # /api/admin/search pagination
    s_page1 = c.get("/api/admin/search?source=web&limit=2&offset=0").json()
    s_page2 = c.get("/api/admin/search?source=web&limit=2&offset=2").json()
    assert len(s_page1["items"]) == 2 and s_page1["has_more"] is True
    assert len(s_page2["items"]) == 2 and s_page2["has_more"] is False

    # /api/admin/items lookup
    fetched = c.get(f"/api/admin/items?ids={created_ids[0]},{created_ids[1]}").json()
    assert len(fetched["items"]) == 2

    # batch_tag
    tagged = c.post(
        "/api/admin/memories/batch_tag",
        json={"ids": created_ids[:2], "add_topics": ["重点"], "remove_people": ["小王"], "add_people": ["老张"]},
        headers=W,
    )
    assert tagged.status_code == 200 and tagged.json()["updated"] == 2
    for item in tagged.json()["items"]:
        assert "重点" in item["tags"]["topic"]
        assert item["tags"]["person"] == ["老张"]


def test_ask_stream_and_citations_and_source_filter(rt: Runtime) -> None:
    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    s_kiro = rt.store.ensure_source("kiro", "agent")
    mid = rt.store.add_memory(s_kiro, "activity", "完成了 Locket 架构重构", created_at=t0, title="架构重构")

    rt.chat = FakeChatClient([
        ChatReply(None, [ToolCall("c1", "list_sources", {}), ToolCall("c2", "search_memory", {"source": "kiro"})]),
        f"根据记录 [m:{mid}]，Kiro 完成了 Locket 架构重构。",
    ])
    c = local(rt)
    resp = c.post("/api/admin/ask/stream", json={"question": "Kiro 做了什么？"}, headers=W)
    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers["content-type"]
    events = [
        json.loads(line[6:])
        for line in resp.text.splitlines()
        if line.startswith("data: ")
    ]
    types = [ev["type"] for ev in events]
    assert "step" in types and "delta" in types and types[-1] == "done"
    done = events[-1]
    assert done["answer"] == f"根据记录 [m:{mid}]，Kiro 完成了 Locket 架构重构。"
    assert [cit["id"] for cit in done["citations"]] == [f"m:{mid}"]


def test_auto_backup_rotation_and_trash_restore_purge(rt: Runtime) -> None:
    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    src = rt.store.ensure_source("mic", "mic")
    mid = rt.store.add_memory(src, "observation", "一条测试记忆", created_at=t0, title="测试标题", tags={"topic": ["备忘"]})
    audio_path = rt.cfg.audio_dir / "temp.wav"
    audio_path.write_bytes(b"RIFF")
    aid = rt.store.add_audio(src, "temp.wav", t0, 2.0)
    sid = rt.store.add_segment(src, aid, t0, t0 + timedelta(seconds=2), "zh", "原始录音文本")

    c = local(rt)
    # Forget snapshots into trash and immediately removes from active store + unlinks audio
    del_res = c.post("/api/admin/forget", json={"ids": [f"m:{mid}", f"s:{sid}"]}, headers=W)
    assert del_res.status_code == 200 and del_res.json()["deleted"] == {"segments": 1, "memories": 1}
    assert not audio_path.exists()
    assert rt.store.get_items([f"m:{mid}", f"s:{sid}"]) == []

    trash = c.get("/api/admin/trash").json()
    assert trash["total"] == 2
    trash_ids = [item["id"] for item in trash["items"]]

    # Restore memory only, purge segment
    mem_trash_id = next(i["id"] for i in trash["items"] if i["kind"] == "memory")
    seg_trash_id = next(i["id"] for i in trash["items"] if i["kind"] == "segment")
    restored = c.post("/api/admin/trash/restore", json={"ids": [mem_trash_id]}, headers=W).json()
    assert restored["memories"] == 1 and len(restored["ids"]) == 1
    restored_mem = rt.store.get_items(restored["ids"])[0]
    assert restored_mem.text == "一条测试记忆" and restored_mem.tags == {"topic": ["备忘"]}

    purged = c.post("/api/admin/trash/purge", json={"ids": [seg_trash_id]}, headers=W).json()
    assert purged["purged"] == 1
    assert c.get("/api/admin/trash").json()["total"] == 0

    # Auto backup rotation (keep=7)
    for d in range(1, 10):
        day = datetime(2026, 12, d, 1, 0, tzinfo=UTC)
        rt.store.auto_backup(rt.cfg.backups_dir, keep=7, now=day, tz=ZoneInfo("UTC"))
    auto_files = sorted(rt.cfg.backups_dir.glob("auto-*.sqlite3"))
    assert len(auto_files) == 7

    # Manual backup list + create + download + path traversal rejection
    created = c.post("/api/admin/backups/create", json={}, headers=W)
    assert created.status_code == 200
    name = created.json()["name"]
    dl = c.get(f"/api/admin/backups/download?name={name}")
    assert dl.status_code == 200 and dl.content.startswith(b"SQLite format 3")
    assert c.get("/api/admin/backups/download?name=../locket.sqlite3").status_code == 400


def test_source_meta_restart_mode_and_summarize_rules(rt: Runtime) -> None:
    src = rt.store.ensure_source("phone-1", "device")
    rt.store.add_segment(src, None, datetime(2026, 12, 1, 10, 0, tzinfo=UTC), datetime(2026, 12, 1, 10, 1, tzinfo=UTC), "zh", "你好")

    c = local(rt)
    meta = c.post(
        "/api/admin/sources/meta",
        json={"name": "phone-1", "alias": "随身手机", "note": "日常外出录音"},
        headers=W,
    )
    assert meta.status_code == 200
    listed = c.get("/api/sources").json()["sources"]
    assert listed[0]["alias"] == "随身手机" and listed[0]["note"] == "日常外出录音"

    # Restart mode validation
    assert c.post("/api/admin/restart", json={"mode": "bogus"}, headers=W).status_code == 400
    seen_modes: list[str] = []
    rt.restart_hook = lambda: seen_modes.append(rt.restart_mode)
    ok_proc = c.post("/api/admin/restart", json={"mode": "process"}, headers=W)
    assert ok_proc.status_code == 200 and ok_proc.json()["mode"] == "process"
    assert seen_modes == ["process"]

    st = build_status(rt.store, rt.cfg)
    assert isinstance(st["serve"]["pid"], int)
    assert "git_commit" in st["serve"]

    # Summarize rules hot reload & prompt injection
    res = c.post(
        "/api/admin/summarize_rules",
        json={"vocabulary": ["Locket", "SenseVoice"], "focus": "会议结论", "ignore": "天气寒暄", "window_gap_minutes": 30},
        headers=W,
    )
    assert res.status_code == 200
    assert res.json()["restart_needed"] == []
    assert rt.summarizer.focus == "会议结论"
    assert rt.summarizer.ignore == "天气寒暄"
    assert rt.summarizer.gap == timedelta(minutes=30)
    prompt = rt.summarizer._summary_prompt(False)
    assert "重点关注：会议结论" in prompt and "忽略不整理：天气寒暄" in prompt


def test_shutdown_requires_local_owner_and_write_header(rt: Runtime, monkeypatch) -> None:
    monkeypatch.setattr("locket_server.admin.in_container", lambda: False)
    c = local(rt)
    route = "/api/admin/desktop/shutdown"
    modes = []
    rt.restart_hook = lambda: modes.append(rt.restart_mode)
    assert c.post(route).status_code == 403
    assert c.post(route, headers={**W, "Host": "remote.example"}).status_code == 403
    assert c.post(route, headers={**W, "Authorization": "Bearer invalid"}).status_code == 401
    remote = TestClient(create_app(rt), base_url="http://localhost:8765", client=("192.0.2.1", 1))
    assert remote.post(route, headers=W).status_code == 403
    assert not modes
    assert c.post(route, headers=W).json() == {"stopping": True}
    assert modes == ["exit"]
