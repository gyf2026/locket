from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from locket_server.llm import FakeChatClient
from locket_server.store import Store
from locket_server.summarize import Summarizer

SH = ZoneInfo("Asia/Shanghai")
# 上海时间 2026-11-24 18:00
NOW = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


def seg(store: Store, text: str, at: datetime, source: str = "mic") -> int:
    src = store.ensure_source(source, "mic")
    return store.add_segment(src, None, at, at + timedelta(seconds=5), "zh", text)


def summaries(store: Store) -> list[str]:
    return [m.text for m in reversed(store.memories(kinds=["summary"], limit=100))]


def test_skips_without_llm(store: Store) -> None:
    seg(store, "一句话", NOW - timedelta(minutes=30))
    s = Summarizer(store, None, SH)
    assert s.run_summary(NOW) is None
    assert summaries(store) == []


def test_summarizes_new_segments_once(store: Store) -> None:
    seg(store, "上午和设计团队讨论吊坠外壳", NOW - timedelta(minutes=30))
    seg(store, "下午三点前要交原型", NOW - timedelta(minutes=29))
    fake = FakeChatClient(["讨论了吊坠外壳,下午三点交原型。"])
    s = Summarizer(store, fake, SH)
    assert s.run_summary(NOW) == 1
    assert summaries(store) == ["讨论了吊坠外壳,下午三点交原型。"]
    prompt = fake.requests[0]["messages"][-1]["content"]
    assert "17:30" in prompt  # 用用户时区显示时间
    assert "上午和设计团队讨论吊坠外壳" in prompt and "下午三点前要交原型" in prompt
    assert s.run_summary(NOW + timedelta(minutes=10)) == 0
    assert len(fake.requests) == 1


def test_summary_records_coverage_and_system_source(store: Store) -> None:
    start = NOW - timedelta(minutes=30)
    seg(store, "内容", start)
    s = Summarizer(store, FakeChatClient(["摘要"]), SH)
    s.run_summary(NOW)
    m = store.memories(kinds=["summary"])[0]
    assert m.source == "locket" and m.source_kind == "system"
    assert datetime.fromisoformat(m.at) == start
    assert m.ended_at is not None


def test_splits_on_long_gap(store: Store) -> None:
    seg(store, "早上的事", NOW - timedelta(hours=3))
    seg(store, "傍晚的事", NOW - timedelta(minutes=30))
    fake = FakeChatClient(["早上摘要", "傍晚摘要"])
    assert Summarizer(store, fake, SH).run_summary(NOW) == 2
    assert summaries(store) == ["早上摘要", "傍晚摘要"]


def test_late_recordings_use_capture_order_without_advancing_past_pending_speech(store: Store) -> None:
    live = seg(store, "现在的对话", NOW - timedelta(seconds=30))
    late = seg(store, "离线录音的后一句", NOW - timedelta(minutes=25))
    seg(store, "离线录音的前一句", NOW - timedelta(minutes=26))
    fake = FakeChatClient(["离线对话摘要", "现在的对话摘要"])
    summarizer = Summarizer(store, fake, SH)

    assert summarizer.run_summary(NOW) == 1
    prompt = fake.requests[0]["messages"][-1]["content"]
    assert prompt.index("离线录音的前一句") < prompt.index("离线录音的后一句")
    assert "17:34:00–17:34:05" in prompt
    assert "现在的对话" not in prompt
    assert summarizer.pending() == 1
    assert int(store.get_job("summarize").cursor) < live
    assert summarizer.run_summary(NOW) == 0

    assert summarizer.run_summary(NOW + timedelta(minutes=5)) == 1
    assert summarizer.pending() == 0
    assert int(store.get_job("summarize").cursor) > late


def test_waits_for_ongoing_conversation(store: Store) -> None:
    seg(store, "还在说", NOW - timedelta(seconds=30))
    fake = FakeChatClient(["不应调用"])
    s = Summarizer(store, fake, SH)
    assert s.run_summary(NOW) == 0
    assert fake.requests == []
    assert s.run_summary(NOW + timedelta(minutes=5)) == 1


def test_llm_failure_keeps_cursor(store: Store) -> None:
    seg(store, "重要的内容", NOW - timedelta(minutes=30))
    s = Summarizer(store, FakeChatClient(fail=True), SH)
    assert s.run_summary(NOW) is None
    s.chat = FakeChatClient(["补上的摘要"])
    assert s.run_summary(NOW) == 1
    assert summaries(store) == ["补上的摘要"]


def test_long_window_is_chunked(store: Store) -> None:
    base = NOW - timedelta(minutes=50)
    for i in range(40):
        seg(store, "很长的一段话" * 30, base + timedelta(seconds=i * 30))
    fake = FakeChatClient(["一", "二", "三", "四", "五"])
    count = Summarizer(store, fake, SH, max_chars=3000).run_summary(NOW)
    assert count is not None and count >= 2
    assert all(len(r["messages"][-1]["content"]) < 4000 for r in fake.requests)


def test_empty_llm_reply_not_stored(store: Store) -> None:
    seg(store, "内容", NOW - timedelta(minutes=30))
    s = Summarizer(store, FakeChatClient(["   "]), SH)
    assert s.run_summary(NOW) == 0
    assert summaries(store) == []


# --- 每日画像 ---


def add_summary(store: Store, text: str, at: datetime) -> None:
    src = store.ensure_source("locket", "system")
    store.add_memory(src, "summary", text, created_at=at, covers_from=at, covers_to=at)


def test_daily_profile_from_yesterday(store: Store) -> None:
    yesterday_local = datetime(2026, 11, 23, 15, 0, tzinfo=SH)
    add_summary(store, "在做 Locket 黑客松项目", yesterday_local)
    add_summary(store, "今天的事不该进入昨天的画像", datetime(2026, 11, 24, 9, 0, tzinfo=SH))
    agent = store.ensure_source("claude", "agent")
    store.add_memory(agent, "observation", "用户偏好简短回答", created_at=yesterday_local)
    fake = FakeChatClient(["- 正在做 Locket\n- 偏好简短回答"])
    s = Summarizer(store, fake, SH)
    assert s.run_profile(NOW) == 1
    prompt = fake.requests[0]["messages"][-1]["content"]
    assert "Locket 黑客松" in prompt and "简短回答" in prompt
    assert "今天的事" not in prompt
    profile = store.memories(kinds=["profile"])[0]
    assert profile.text.startswith("- 正在做 Locket")
    # 同一天不重复提炼
    assert s.run_profile(NOW + timedelta(hours=1)) == 0
    assert len(fake.requests) == 1


def test_profile_includes_previous_profile(store: Store) -> None:
    sys_src = store.ensure_source("locket", "system")
    store.add_memory(sys_src, "profile", "旧画像:住在上海", created_at=datetime(2026, 11, 20, tzinfo=UTC))
    add_summary(store, "新内容", datetime(2026, 11, 23, 15, 0, tzinfo=SH))
    fake = FakeChatClient(["新画像"])
    Summarizer(store, fake, SH).run_profile(NOW)
    assert "旧画像:住在上海" in fake.requests[0]["messages"][-1]["content"]


def test_profile_nothing_new(store: Store) -> None:
    fake = FakeChatClient(["x"])
    assert Summarizer(store, fake, SH).run_profile(NOW) == 0
    assert fake.requests == []


def test_manual_profile_for_today(store: Store) -> None:
    add_summary(store, "今天上午的摘要", datetime(2026, 11, 24, 9, 0, tzinfo=SH))
    fake = FakeChatClient(["今天的画像"])
    assert Summarizer(store, fake, SH).run_profile(NOW, day=date(2026, 11, 24)) == 1
    assert "今天上午的摘要" in fake.requests[0]["messages"][-1]["content"]


def test_tick_runs_both(store: Store) -> None:
    seg(store, "内容", NOW - timedelta(minutes=30))
    add_summary(store, "昨天", datetime(2026, 11, 23, 15, 0, tzinfo=SH))
    fake = FakeChatClient(["摘要", "画像"])
    result = Summarizer(store, fake, SH).tick(NOW)
    assert result == {"summaries": 1, "profiles": 1}


def test_profile_uses_corrections(store: Store) -> None:
    """当天修改过的旧记忆也作为材料,标注已更正;提示词要求以更正为准(需求 21.4)。"""
    add_summary(store, "昨天的新内容", datetime(2026, 11, 23, 15, 0, tzinfo=SH))
    src = store.ensure_source("locket", "system")
    old = store.add_memory(src, "conversation", "和老王吃饭", created_at=datetime(2026, 11, 1, tzinfo=UTC))
    store.update_memory(f"m:{old}", "kiro", "名字听错了", text="和老李吃饭", at=datetime(2026, 11, 23, 8, 0, tzinfo=UTC))
    fake = FakeChatClient(["- 认识老李"])
    Summarizer(store, fake, SH).run_profile(NOW)
    system, user = (m["content"] for m in fake.requests[0]["messages"])
    assert "已更正" in system
    line = next(x for x in user.splitlines() if "老李" in x)
    assert "已更正" in line and "名字听错了" in line


def test_six_hour_review_uses_recent_agent_evidence(store: Store) -> None:
    source = store.ensure_source("owner-note", "system")
    todo = store.add_memory(
        source, "observation", "待提交报告", details={"my_todos": ["提交报告"]},
        created_at=NOW - timedelta(hours=8),
    )
    initial = FakeChatClient(["- 正在准备报告", '{"reviews":[]}'])
    summarizer = Summarizer(store, initial, SH)
    assert summarizer.review_tick(NOW) == 1
    evidence = store.add_work_update(
        source_name="codex", project="报告", summary="已提交最终报告", completed=["提交报告"],
        occurred_at=NOW + timedelta(hours=1), ingested_at=NOW + timedelta(hours=2),
    )["memory_id"]
    fake = FakeChatClient([
        '{"items":[]}', f'{{"reviews":[{{"item":1,"status":"completed","evidence":"{evidence}"}}]}}',
    ])
    summarizer.chat = fake
    assert summarizer.review_tick(NOW + timedelta(hours=5)) == 0
    assert fake.requests == []
    assert summarizer.review_tick(NOW + timedelta(hours=6)) == 0
    assert "已提交最终报告" in fake.requests[0]["messages"][-1]["content"]
    item = store.list_commitments(status="open")["items"][0]
    assert item["review"] == {"status": "completed", "evidence_id": evidence} and not item["done"]
    store.set_commitment_done(f"m:{todo}", item["category"], item["item_key"], False, "owner")
    assert store.list_commitments(status="open")["items"][0]["review"] is None


def test_reported_profile_requires_model_review(store: Store) -> None:
    import json

    from locket_server.llm import LLMError
    from locket_server.service import MemoryService, PermissionDenied
    from locket_server.store import Principal

    service = MemoryService(store, SH, now_fn=lambda: NOW)
    agent = Principal("agent", frozenset({"profile:read", "profile:write", "work:write"}))
    service.report_work_progress(agent, project="Locket", summary="测试发布", occurred_at=NOW)
    fact = {"category": "workflow", "key": "package_manager", "statement": "该项目通常用 uv",
            "project": "Locket", "observed_at": NOW.isoformat()}
    pending = service.report_user_profile(agent, [fact])["results"][0]
    assert pending["status"] == "pending"
    assert service.report_user_profile(agent, [fact])["results"][0] == pending
    assert service.get_profile(agent, project="Locket")["facts"] == []

    class Offline(FakeChatClient):
        def chat(self, messages, tools=None):  # noqa: ANN001, ANN201
            raise LLMError("offline")

    summarizer = Summarizer(store, Offline([]), SH)
    assert summarizer.run_profile(NOW, day=NOW.date()) is None
    assert len(store.pending_profile_observations(NOW)) == 1

    summarizer.chat = FakeChatClient([json.dumps({
        "narrative": "工作中重视可复现的验证。",
        "facts": [
            {"observation_id": pending["observation_id"], "statement": "Locket 使用 uv 管理依赖"},
            {"observation_id": 9999, "statement": "伪造事实"},
        ],
    })])
    assert summarizer.run_profile(NOW, day=NOW.date()) == 1
    assert not store.pending_profile_observations(NOW)
    refined = service.get_profile(agent, project="Locket")
    assert [item["statement"] for item in refined["facts"]] == ["Locket 使用 uv 管理依赖"]
    profile_id = store.memories(kinds=["profile"], source_kind="system")[0].id
    with pytest.raises(PermissionDenied):
        service.update_memory(agent, profile_id, text="绕过整理", reason="测试")


def test_recent_focus_validates_reports_scopes_and_expiration(store: Store) -> None:
    import json

    from locket_server.service import MemoryService, PermissionDenied
    from locket_server.store import Principal

    update = store.add_work_update(
        source_name="codex", project="Locket", summary="重试构建前先检查签名",
        occurred_at=NOW - timedelta(days=2), ingested_at=NOW,
    )
    fake = FakeChatClient([json.dumps({"items": [
        {"report_id": update["update_id"], "summary": "核对安装包签名"},
        {"report_id": 9999, "summary": "伪造来源"},
    ]})])
    summarizer = Summarizer(store, fake, SH)
    assert summarizer.organize_now(NOW)["recent_focus"] == 1
    service = MemoryService(store, SH, now_fn=lambda: NOW)
    reader = Principal("reader", frozenset({"work:read"}))
    assert "get_handoff" in service.get_my_permissions(reader)["allowed_tools"]
    with pytest.raises(PermissionDenied):
        service.get_recent_focus(Principal("profile-only", frozenset({"profile:read"})))
    result = service.get_recent_focus(reader, project="Locket")
    assert [(i["summary"], i["source"]) for i in result["items"]] == [("核对安装包签名", "codex")]
    assert service.get_recent_focus(reader, project="Unknown")["items"] == []
    assert result["items"][0]["memory_id"] == update["memory_id"]
    summarizer.chat = FakeChatClient(['{"items":[{"report_id":9999,"summary":"无效"}]}'])
    assert summarizer.organize_now(NOW + timedelta(hours=1))["recent_focus"] is None
    assert service.get_recent_focus(reader, project="Locket") == result
    store.update_project_fields(update["project_id"], display_name="Locket项目", at=NOW)
    assert service.get_recent_focus(reader, project="Locket")["items"][0]["project"] == "Locket项目"
    expired = MemoryService(store, SH, now_fn=lambda: NOW + timedelta(days=14))
    assert expired.get_recent_focus(reader)["items"] == []
