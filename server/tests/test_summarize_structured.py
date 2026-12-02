import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from locket_server.llm import FakeChatClient
from locket_server.store import Store
from locket_server.summarize import Summarizer, parse_json_object, render_text

SH = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


def seg(store: Store, text: str, minutes_ago: int, speaker: str | None) -> None:
    src = store.ensure_source("desk", "device")
    at = NOW - timedelta(minutes=minutes_ago)
    store.add_segment(src, None, at, at + timedelta(seconds=5), "zh", text, speaker=speaker)


CONV_REPLY = {
    "title": "预算会议",
    "summary": "我和老王讨论下季度预算,老王建议压到五十万。",
    "decisions": ["预算上限五十万"],
    "my_todos": ["周五前出预算表"],
    "their_commitments": ["老王去问财务"],
    "topics": ["预算"],
    "people": ["老王"],
    "keywords": ["预算表", "财务"],
}


def test_conversation_detected_and_structured(store: Store) -> None:
    seg(store, "老王,下季度预算你怎么看", 30, "me")
    seg(store, "我觉得最多五十万,我回头去问问财务那边", 29, "other")
    fake = FakeChatClient([json.dumps(CONV_REPLY, ensure_ascii=False)])
    assert Summarizer(store, fake, SH).run_summary(NOW) == 1
    prompt = fake.requests[0]["messages"]
    assert "交谈" in prompt[0]["content"] and "their_commitments" in prompt[0]["content"]
    assert "[17:30 我] 老王" in prompt[1]["content"] and "[17:31 他人]" in prompt[1]["content"]
    m = store.memories(kinds=["conversation"])[0]
    assert m.title == "预算会议"
    assert m.details == {"decisions": ["预算上限五十万"], "my_todos": ["周五前出预算表"], "their_commitments": ["老王去问财务"]}
    assert m.tags == {"topic": ["预算"], "person": ["老王"], "keyword": ["预算表", "财务"]}
    assert "对方答应:老王去问财务" in m.text
    assert store.search("财务")[0].kind in {"conversation", "segment"}
    assert store.search(person="老王")[0].id == m.id


def test_self_talk_is_summary(store: Store) -> None:
    seg(store, "记得周五之前把演示视频剪好", 30, "me")
    seg(store, "嗯", 29, "other")  # 他人说话太少,不算交谈
    reply = {"title": "待办", "summary": "提醒自己剪视频。", "my_todos": ["剪视频"], "topics": ["演示"]}
    fake = FakeChatClient([json.dumps(reply, ensure_ascii=False)])
    Summarizer(store, fake, SH).run_summary(NOW)
    assert "their_commitments" not in fake.requests[0]["messages"][0]["content"]
    m = store.memories(kinds=["summary"])[0]
    assert m.tags == {"topic": ["演示"]} and m.details == {"my_todos": ["剪视频"]}


def test_existing_topics_offered(store: Store) -> None:
    src = store.ensure_source("locket", "system")
    store.add_memory(src, "summary", "旧", created_at=NOW - timedelta(days=1), tags={"topic": ["Kiroween 黑客松"]})
    seg(store, "黑客松的提交材料", 30, None)
    fake = FakeChatClient(['{"summary": "x"}'])
    Summarizer(store, fake, SH).run_summary(NOW)
    assert "Kiroween 黑客松" in fake.requests[0]["messages"][0]["content"]
    assert "[17:30 desk]" in fake.requests[0]["messages"][1]["content"]


def test_skip_and_code_fence(store: Store) -> None:
    seg(store, "嗯嗯啊", 30, None)
    fake = FakeChatClient(['```json\n{"skip": true}\n```'])
    assert Summarizer(store, fake, SH).run_summary(NOW) == 0
    assert store.memories(kinds=["summary"]) == []


def test_parse_json_object() -> None:
    assert parse_json_object('好的:\n```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_object('前缀 {"a": [1, 2]} 后缀') == {"a": [1, 2]}
    assert parse_json_object("not json") is None
    assert parse_json_object("[1, 2]") is None


def test_render_text() -> None:
    assert render_text("摘要", {"my_todos": ["a", "b"]}) == "摘要\n我的待办:a;b"


def test_profile_uses_conversations(store: Store) -> None:
    src = store.ensure_source("locket", "system")
    at = datetime(2026, 11, 23, 15, 0, tzinfo=SH)
    store.add_memory(src, "conversation", "和老王开了预算会", created_at=at, covers_from=at, covers_to=at)
    fake = FakeChatClient(["- 负责预算"])
    Summarizer(store, fake, SH).run_profile(NOW)
    assert "[15:00 交谈] 和老王开了预算会" in fake.requests[0]["messages"][-1]["content"]


def test_render_text_labels_follow_language() -> None:
    from locket_server.summarize import render_text

    assert render_text("讨论了外壳", {"my_todos": ["改图", "订会议室"]}) == "讨论了外壳\n我的待办:改图;订会议室"
    assert render_text("Talked about the case", {"decisions": ["ship Friday"], "my_todos": ["a", "b"]}) == (
        "Talked about the case\nDecisions: ship Friday\nMy to-dos: a; b"
    )
