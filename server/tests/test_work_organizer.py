"""WorkOrganizer 与跨客户端画像整合测试。"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from locket_server.app import build_runtime
from locket_server.asr import FakeASR
from locket_server.config import load_config
from locket_server.llm import ChatReply, FakeChatClient
from locket_server.store import Store
from locket_server.summarize import Summarizer
from locket_server.timeutil import to_iso
from locket_server.work_organizer import WorkOrganizer

SH = ZoneInfo("Asia/Shanghai")
T0 = datetime(2026, 12, 7, 2, 0, tzinfo=UTC)
T1 = datetime(2026, 12, 7, 6, 0, tzinfo=UTC)
T2 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


def test_skips_without_llm(store: Store) -> None:
    store.add_work_update(
        source_name="codex",
        project="Locket",
        summary="初始化项目结构",
        occurred_at=T0,
        ingested_at=T0,
    )
    wo = WorkOrganizer(store, None, SH)
    assert wo.organize_projects(T1) is None
    assert wo.suggest_project_merges(T1) == 0
    assert store.projects_needing_organize()


def test_chronological_summary_and_conflict_marking(store: Store) -> None:
    # 先入库 14:00 (T1) 的最新状态，后补录 10:00 (T0) 的早期状态
    later = store.add_work_update(
        source_name="claude-code",
        project="Locket",
        repo="git@github.com:u/locket.git",
        summary="已完成权限矩阵并切换到 SQLite WAL 模式",
        stage="testing",
        goal="完成 v11 共享记忆",
        decisions=[
            {"key": "db_mode", "text": "使用 SQLite WAL"},
            {"key": "ui_theme", "text": "使用暖色编辑风"},
        ],
        occurred_at=T1,
        ingested_at=T1,
    )
    store.add_work_update(
        source_name="codex",
        project="Locket",
        repo="https://github.com/u/locket.git",
        summary="早期规划：考虑用 JSON 文件存储",
        stage="planning",
        decisions=[{"key": "db_mode", "text": "使用本地 JSON 文件"}],
        occurred_at=T0,
        ingested_at=T2,
    )

    reply = json.dumps(
        {
            "current_summary": "项目处于测试阶段，已完成权限矩阵并确定使用 SQLite WAL 模式。",
            "conflicts": [{"decision_key": "ui_theme", "reason": "另一客户端同时提议深色极客风"}],
        },
        ensure_ascii=False,
    )
    fake = FakeChatClient([reply])
    wo = WorkOrganizer(store, fake, SH)
    assert wo.organize_projects(T2) == 1

    # 验证发给 LLM 的事件严格按 occurred_at 升序排列（T0 在 T1 之前，且标注了补录）
    user_msg = fake.requests[0]["messages"][1]["content"]
    pos_early = user_msg.index("早期规划")
    pos_late = user_msg.index("已完成权限矩阵")
    assert pos_early < pos_late
    assert "[补录]" in user_msg

    proj = store.get_project(later["project_id"])
    assert proj is not None
    assert proj["needs_organize"] is False
    assert "测试阶段" in proj["current_summary"]
    by_key = {d["key"]: d for d in proj["decisions"]}
    assert by_key["db_mode"]["status"] == "active"
    assert by_key["ui_theme"]["status"] == "conflict"
    assert "深色" in by_key["ui_theme"]["conflict_reason"]


def test_llm_error_preserves_needs_organize(store: Store) -> None:
    res = store.add_work_update(
        source_name="codex",
        project="Demo",
        summary="写好了核心逻辑",
        occurred_at=T0,
        ingested_at=T0,
    )
    wo = WorkOrganizer(store, FakeChatClient(fail=True), SH)
    assert wo.organize_projects(T1) is None
    proj = store.get_project(res["project_id"])
    assert proj is not None and proj["needs_organize"] is True
    assert store.list_project_updates(proj["id"])  # 已入库进展完好无损


def test_tick_skips_when_locked(store: Store) -> None:
    wo = WorkOrganizer(store, FakeChatClient([]), SH)
    assert wo.lock.acquire(blocking=False)
    try:
        assert wo.tick(T0) == {"organized": None, "suggestions": None, "busy": True}
    finally:
        wo.lock.release()


def test_merge_suggestions_never_auto_merge_and_cursor_caches(store: Store) -> None:
    p1 = store.add_work_update(
        source_name="claude-code",
        project="locket-hub",
        repo="git@github.com:u/locket-hub.git",
        summary="实现了后端 API",
        occurred_at=T0,
        ingested_at=T0,
    )
    p2 = store.add_work_update(
        source_name="cursor",
        project="Locket Hub",
        summary="调整了前端配色",
        occurred_at=T1,
        ingested_at=T1,
    )
    id1, id2 = p1["project_id"], p2["project_id"]
    assert id1 != id2

    llm_reply = json.dumps(
        {
            "suggestions": [
                {"source_id": id2, "target_id": id1, "confidence": 0.91, "reason": "名称与目标高度一致，一个有仓库指纹一个没有"},
                {"source_id": id1, "target_id": id1, "confidence": 0.99, "reason": "自环应被过滤"},
                {"source_id": id1, "target_id": 99999, "confidence": 0.95, "reason": "不存在的项目应被过滤"},
                {"source_id": id2, "target_id": id1, "confidence": 0.4, "reason": "低置信度应被过滤"},
            ]
        },
        ensure_ascii=False,
    )
    fake = FakeChatClient([llm_reply, llm_reply])
    wo = WorkOrganizer(store, fake, SH)

    # 只写建议，绝不自动合并
    assert wo.suggest_project_merges(T1) == 1
    assert len(store.list_projects(status="active")) == 2
    suggestions = store.list_merge_suggestions(status="pending")
    assert len(suggestions) == 1
    assert suggestions[0]["confidence"] == pytest.approx(0.91)

    # 项目未变更且未 force 时，跳过冗余 LLM 调用
    assert wo.suggest_project_merges(T1 + timedelta(minutes=5)) == 0
    assert len(fake.requests) == 1

    # force=True 时会重新检查；dismiss 后不再重复建同对建议
    store.resolve_merge_suggestion(suggestions[0]["id"], "dismiss")
    assert wo.suggest_project_merges(T2, force=True) == 0
    assert len(fake.requests) == 2
    assert store.list_merge_suggestions(status="pending") == []
    assert len(store.list_projects(status="active")) == 2


def test_merge_suggestion_accept_merges_projects(store: Store) -> None:
    p1 = store.add_work_update(
        source_name="claude-code",
        project="Alpha",
        repo="https://github.com/u/alpha.git",
        summary="后端完成",
        occurred_at=T0,
        ingested_at=T0,
    )
    p2 = store.add_work_update(
        source_name="codex",
        project="Alpha-UI",
        summary="前端完成",
        occurred_at=T1,
        ingested_at=T1,
    )
    fake = FakeChatClient([
        json.dumps(
            {"suggestions": [{"source_id": p2["project_id"], "target_id": p1["project_id"], "confidence": 0.88, "reason": "同一产品"}]},
            ensure_ascii=False,
        )
    ])
    wo = WorkOrganizer(store, fake, SH)
    assert wo.suggest_project_merges(T1) == 1
    sug = store.list_merge_suggestions(status="pending")[0]
    res = store.resolve_merge_suggestion(sug["id"], "accept")
    assert res["status"] == "accepted"
    assert len(store.list_projects(status="active")) == 1
    merged_updates = store.list_project_updates(res["project"]["id"])
    assert len(merged_updates) == 2


def test_summarizer_profile_input_includes_facts_and_active_projects(store: Store) -> None:
    store.upsert_profile_fact(
        category="preference",
        fact_key="lang",
        statement="技术讨论用中文",
        source_name="owner",
        is_owner=True,
        observed_at=T0,
    )
    store.upsert_profile_fact(
        category="tech_stack",
        fact_key="pkg",
        statement="Python 使用 uv",
        source_name="claude-code",
        is_owner=False,
        observed_at=T0,
    )
    proj_res = store.add_work_update(
        source_name="codex",
        project="Locket",
        summary="实现跨客户端项目记忆",
        stage="implementing",
        goal="打造统一记忆中心",
        occurred_at=T1,
        ingested_at=T1,
    )
    store.save_project_organization(
        proj_res["project_id"],
        current_summary="正在开发跨客户端项目记忆后端。",
        organized_at=T1,
    )
    sys_src = store.ensure_source("locket", "system")
    yesterday = datetime(2026, 12, 6, 15, 0, tzinfo=SH)
    store.add_memory(sys_src, "summary", "昨天讨论了架构", created_at=yesterday, covers_from=yesterday, covers_to=yesterday)

    fake = FakeChatClient(["- 技术讨论用中文\n- 正在做 Locket"])
    summarizer = Summarizer(store, fake, SH)
    assert summarizer.run_profile(datetime(2026, 12, 7, 10, 0, tzinfo=SH)) == 1
    user_input = fake.requests[0]["messages"][1]["content"]
    assert "[用户已确认权威] [preference] 技术讨论用中文" in user_input
    assert "[tech_stack] Python 使用 uv" in user_input
    assert "Locket (阶段:implementing, 最近客户端:codex): 正在开发跨客户端项目记忆后端。" in user_input


def test_runtime_apply_hotswaps_work_organizer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.app.in_container", lambda: False)
    (tmp_path / "locket.toml").write_text('timezone = "UTC"\n[speaker]\nenabled = false\n', encoding="utf-8")

    rt = build_runtime(load_config(), asr=FakeASR(), chat=None)
    try:
        assert rt.work_organizer is not None and rt.work_organizer.chat is None
        fake_chat = FakeChatClient([])
        rt.chat_factory = lambda c: fake_chat if c.llm.enabled else None
        (tmp_path / "locket.toml").write_text(
            'timezone = "Asia/Tokyo"\n[speaker]\nenabled = false\n'
            '[llm]\nprovider = "ollama"\nbase_url = "http://127.0.0.1:11434/v1"\nmodel = "qwen3:4b"\n',
            encoding="utf-8",
        )
        rt.apply(load_config(tmp_path / "locket.toml"))
        assert rt.work_organizer.chat is fake_chat
        assert str(rt.work_organizer.tz) == "Asia/Tokyo"
    finally:
        rt.store.close()
