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
    assert "[17:30:00–17:30:05 我] 老王" in prompt[1]["content"]
    assert "[17:31:00–17:31:05 他人]" in prompt[1]["content"]
    m = store.memories(kinds=["conversation"])[0]
    assert m.title == "预算会议"
    assert m.details == {"decisions": ["预算上限五十万"], "my_todos": ["周五前出预算表"], "their_commitments": ["老王去问财务"], "participants": ["me", "other"]}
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
    assert m.tags == {"topic": ["演示"]} and m.details == {"my_todos": ["剪视频"], "participants": ["me", "other"]}


def test_existing_topics_offered(store: Store) -> None:
    src = store.ensure_source("locket", "system")
    store.add_memory(src, "summary", "旧", created_at=NOW - timedelta(days=1), tags={"topic": ["Kiroween 黑客松"]})
    seg(store, "黑客松的提交材料", 30, None)
    fake = FakeChatClient(['{"summary": "x"}'])
    Summarizer(store, fake, SH).run_summary(NOW)
    assert "Kiroween 黑客松" in fake.requests[0]["messages"][0]["content"]
    assert "[17:30:00–17:30:05 desk]" in fake.requests[0]["messages"][1]["content"]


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


def test_relabels_existing_summary_in_place_with_exact_evidence(store: Store) -> None:
    from locket_server.service import MemoryService
    from locket_server.store import Principal

    start = NOW - timedelta(minutes=15)
    desk = store.ensure_source("desk", "device")
    first = store.add_segment(desk, None, start, start + timedelta(seconds=7), "zh", "预算建议保持现在的价格", "me")
    second = store.add_segment(desk, None, start + timedelta(seconds=8), start + timedelta(seconds=12),
                               "zh", "我会跟财务确认", "other", "speaker:2")
    chat = FakeChatClient(['{"summary":"等待确认。"}', '{"summary":"孟晴会向财务确认。","keywords":["收支审查"]}'])
    summarizer = Summarizer(store, chat, SH)
    svc = MemoryService(store, SH)
    reader = Principal("reader", frozenset({"read"}))
    assert summarizer.run_summary(NOW) == 1
    mid = store.memories()[0].id
    late = store.add_segment(desk, None, start + timedelta(seconds=3), start + timedelta(seconds=4), "zh", "迟来的转写")
    store.set_segment_speaker([f"s:{late}"], "迟到者")
    assert store.summary_refresh_count() == 0
    store.set_segment_speaker([f"s:{second}"], "孟晴")
    assert store.summary_refresh_count() == 1
    evidence = svc.get_conversation(reader, mid)
    assert evidence["memory"]["needs_refresh"]
    assert [item["id"] for item in evidence["transcript"]] == [f"s:{first}", f"s:{second}"]
    assert evidence["transcript"][1]["speaker_confirmed"]
    # Keep the newly arrived line pending while testing the existing summary refresh.
    assert summarizer.run_summary(NOW, settle=timedelta(hours=1)) == 1
    evidence = svc.get_conversation(reader, mid)
    assert "needs_refresh" not in evidence["memory"]
    assert evidence["memory"]["details"]["participants"] == ["me", "person:孟晴"]
    assert "孟晴" in chat.requests[1]["messages"][1]["content"]
    assert svc.search_memory(reader, query="无匹配", alternatives=["收支审查", "孟晴"])[0]["id"] == mid


def test_correcting_previously_skipped_line_requeues_without_rewinding(store: Store) -> None:
    start = NOW - timedelta(minutes=15)
    desk = store.ensure_source("desk", "device")
    row = store.add_segment(desk, None, start, start + timedelta(seconds=3), "en", "I will review the quote.")
    chat = FakeChatClient(['{"skip":true}', '{"summary":"Alex will review the quote."}'])
    summarize = Summarizer(store, chat, SH)
    assert summarize.run_summary(NOW) == 0
    store.set_segment_speaker([f"s:{row}"], "Alex")
    assert summarize.pending() == 1
    assert summarize.run_summary(NOW) == 1
    assert summarize.pending() == 0
    assert store.get_job("summarize").cursor == str(row)
    assert store.memories()[0].tags == {"person": ["Alex"]}


def test_phonetic_hints_use_known_names_and_places_without_rewriting_transcript(store: Store) -> None:
    source = store.ensure_source("desk", "device")
    system = store.ensure_source("locket", "system")
    for _ in range(2):
        store.add_memory(system, "summary", "讨论行程", tags={"person": ["周敏"], "topic": ["北海公园"]})
    start = NOW - timedelta(minutes=8)
    sid = store.add_segment(source, None, start, start + timedelta(seconds=4), "zh", "周闵明天去北海工园和中山广场")
    chat = FakeChatClient(['{"summary":"周敏明天去北海公园。","people":["周敏"]}'])
    summarizer = Summarizer(store, chat, SH, vocabulary=("钟山广场", "中山广场"))
    assert summarizer.run_summary(NOW) == 1
    prompt = chat.requests[0]["messages"][1]["content"]
    assert "周闵 → 周敏" in prompt and "北海工园 → 北海公园" in prompt
    assert "中山广场 → 钟山广场" not in prompt
    assert store.get_items([f"s:{sid}"])[0].text == "周闵明天去北海工园和中山广场"
