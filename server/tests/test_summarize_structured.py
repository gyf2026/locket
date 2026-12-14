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


def test_default_settle_one_minute_and_large_window_limit(store: Store) -> None:
    src = store.ensure_source("desk", "device")
    # 30 seconds since substantive speech end -> must wait for 1-minute default settle buffer.
    store.add_segment(src, None, NOW - timedelta(seconds=50), NOW - timedelta(seconds=30), "zh", "第一句")
    fake = FakeChatClient(['{"title":"会议","summary":"完整总结"}'])
    summarizer = Summarizer(store, fake, SH)
    assert summarizer.settle == timedelta(minutes=1)
    assert summarizer.max_chars == 50_000
    assert summarizer.run_summary(NOW) == 0
    assert fake.requests == []
    assert summarizer.run_summary(NOW + timedelta(seconds=30)) == 1

    # Trailing <=2-char fillers/noise do not reset the 1-minute quiet settle timer.
    mid = NOW + timedelta(minutes=10)
    store.add_segment(src, None, mid - timedelta(seconds=90), mid - timedelta(seconds=70), "zh", "下午三点开会")
    store.add_segment(src, None, mid - timedelta(seconds=20), mid - timedelta(seconds=15), "zh", "嗯。")
    store.add_segment(src, None, mid - timedelta(seconds=10), mid - timedelta(seconds=5), "zh", "好的！")
    fake_quiet = FakeChatClient(['{"title":"开会提醒","summary":"下午三点开会。"}'])
    assert Summarizer(store, fake_quiet, SH).run_summary(mid) == 1

    # A 12,000-char continuous conversation remains a single window under the 50,000-char default.
    later = NOW + timedelta(minutes=30)
    for i in range(40):
        at = later + timedelta(seconds=i * 15)
        store.add_segment(src, None, at, at + timedelta(seconds=10), "zh", "连续讨论项目细节" * 40)
    fake2 = FakeChatClient(['{"title":"长会议","summary":"四十分钟连续讨论。"}'])
    assert Summarizer(store, fake2, SH).run_summary(later + timedelta(minutes=20)) == 1
    assert len(fake2.requests) == 1


def test_same_source_continuation_merges_into_previous_memory(store: Store) -> None:
    src = store.ensure_source("desk", "device")
    store.add_segment(src, None, NOW - timedelta(minutes=50), NOW - timedelta(minutes=49), "zh", "先看下季度预算", speaker="me")
    store.add_segment(src, None, NOW - timedelta(minutes=48), NOW - timedelta(minutes=47), "zh", "我建议先把下季度研发预算的框架定下来", speaker="other")

    chat = FakeChatClient([
        json.dumps({
            "title": "Q3 预算讨论",
            "summary": "讨论了下季度研发预算框架。",
            "my_todos": ["整理研发预算"],
            "topics": ["预算"],
        }, ensure_ascii=False),
        json.dumps({
            "continuation": "merge",
            "title": "Q3 预算讨论（完整）",
            "summary": "讨论并敲定了下季度研发与市场预算上限。",
            "decisions": ["总预算上限一百万"],
            "my_todos": ["整理研发预算", "同步财务部"],
            "their_commitments": ["孟晴核对市场部报价"],
            "topics": ["预算"],
            "people": ["孟晴"],
        }, ensure_ascii=False),
    ])
    summarizer = Summarizer(store, chat, SH)
    assert summarizer.run_summary(NOW - timedelta(minutes=40)) == 1
    first_mem = store.memories(kinds=["conversation"])[0]

    # New segments on the same source 20 minutes later (> 15m gap, same day).
    store.add_segment(src, None, NOW - timedelta(minutes=25), NOW - timedelta(minutes=24), "zh", "接着刚才的预算，市场部报价也一起定掉", speaker="me")
    store.add_segment(src, None, NOW - timedelta(minutes=23), NOW - timedelta(minutes=22), "zh", "好，总预算一百万，我去找市场部确认", speaker="other", speaker_label="person:孟晴")

    assert summarizer.run_summary(NOW) == 1
    second_prompt = chat.requests[1]["messages"][1]["content"]
    assert "上一阶段整理（同一输入源" in second_prompt
    assert "Q3 预算讨论" in second_prompt

    all_mems = store.memories(kinds=["conversation", "summary"])
    assert len(all_mems) == 1
    merged = all_mems[0]
    assert merged.id == first_mem.id
    assert merged.title == "Q3 预算讨论（完整）"
    assert "总预算上限一百万" in merged.text
    assert datetime.fromisoformat(merged.ended_at) == NOW - timedelta(minutes=22)
    assert len(store.summary_transcript(merged.id)) == 4


def test_same_source_continuation_splits_at_llm_boundary(store: Store) -> None:
    src = store.ensure_source("desk", "device")
    store.add_segment(src, None, NOW - timedelta(minutes=50), NOW - timedelta(minutes=49), "zh", "讨论产品发布节奏", speaker="me")
    store.add_segment(src, None, NOW - timedelta(minutes=48), NOW - timedelta(minutes=47), "zh", "先定在周三发版", speaker="other")

    split_reply = {
        "continuation": "split",
        "split_before_line": 3,
        "merged": {
            "title": "产品发版确认",
            "summary": "补充确认了周三发版由测试团队最终把关。",
            "decisions": ["周三下午正式发版"],
            "topics": ["产品发版"],
        },
        "new_items": [
            {
                "start_line": 3,
                "end_line": 4,
                "title": "秋招面试安排",
                "summary": "我和 HR 确定了下周安排三场前端候选人面试。",
                "my_todos": ["周日前输出面试题"],
                "topics": ["招聘"],
            },
        ],
    }
    chat = FakeChatClient([
        json.dumps({"title": "产品发版讨论", "summary": "初步定周三发版。", "topics": ["产品发版"]}, ensure_ascii=False),
        json.dumps(split_reply, ensure_ascii=False),
    ])
    summarizer = Summarizer(store, chat, SH)
    assert summarizer.run_summary(NOW - timedelta(minutes=40)) == 1
    first_mem = store.memories()[0]

    s1 = store.add_segment(src, None, NOW - timedelta(minutes=25), NOW - timedelta(minutes=24), "zh", "顺便补充，周三发版测试把关", speaker="me")
    s2 = store.add_segment(src, None, NOW - timedelta(minutes=23), NOW - timedelta(minutes=22), "zh", "没问题，测试全权负责", speaker="other")
    s3 = store.add_segment(src, None, NOW - timedelta(minutes=21), NOW - timedelta(minutes=20), "zh", "换个事，下周秋招前端面试怎么排", speaker="me")
    s4 = store.add_segment(src, None, NOW - timedelta(minutes=19), NOW - timedelta(minutes=18), "zh", "下周先安排三场，我发你日程", speaker="other")

    assert summarizer.run_summary(NOW) == 2
    mems = store.memories()
    assert len(mems) == 2
    by_id = {m.id: m for m in mems}
    updated_first = by_id[first_mem.id]
    assert updated_first.title == "产品发版确认"
    assert [int(item.id[2:]) for item in store.summary_transcript(updated_first.id)][-2:] == [s1, s2]
    assert datetime.fromisoformat(updated_first.ended_at) == NOW - timedelta(minutes=22)

    new_mem = next(m for m in mems if m.id != first_mem.id)
    assert new_mem.title == "秋招面试安排"
    assert [int(item.id[2:]) for item in store.summary_transcript(new_mem.id)] == [s3, s4]
    assert datetime.fromisoformat(new_mem.at) == NOW - timedelta(minutes=21)
    assert datetime.fromisoformat(new_mem.ended_at) == NOW - timedelta(minutes=18)


def test_different_source_and_edited_memory_skip_continuation(store: Store) -> None:
    mac = store.ensure_source("macbook", "device")
    win = store.ensure_source("windows-home", "device")
    store.add_segment(mac, None, NOW - timedelta(minutes=40), NOW - timedelta(minutes=39), "zh", "Mac 端记录的工作讨论")
    chat = FakeChatClient([
        json.dumps({"title": "Mac 工作", "summary": "工作讨论。"}, ensure_ascii=False),
        json.dumps({"title": "Win 场景", "summary": "Windows 端独立记录。"}, ensure_ascii=False),
        json.dumps({"title": "Mac 新话题", "summary": "编辑后不再自动覆盖。"}, ensure_ascii=False),
    ])
    summarizer = Summarizer(store, chat, SH)
    assert summarizer.run_summary(NOW - timedelta(minutes=30)) == 1
    mac_mem = store.memories()[0]

    # Different source must not receive macbook's summary as previous context.
    store.add_segment(win, None, NOW - timedelta(minutes=20), NOW - timedelta(minutes=19), "zh", "Windows 端录的一句话")
    assert summarizer.run_summary(NOW) == 1
    assert "上一阶段整理（同一输入源" not in chat.requests[1]["messages"][1]["content"]

    # Edited memory on the same source must never be auto-merged/overwritten.
    store.update_memory(mac_mem.id, "owner", "手动修改标题", title="用户已锁定标题")
    store.add_segment(mac, None, NOW - timedelta(minutes=10), NOW - timedelta(minutes=9), "zh", "Mac 端之后的补充")
    assert summarizer.run_summary(NOW) == 1
    assert "上一阶段整理（同一输入源" not in chat.requests[2]["messages"][1]["content"]


def test_multi_scene_items_split_within_single_window(store: Store) -> None:
    src = store.ensure_source("desk", "device")
    s1 = store.add_segment(src, None, NOW - timedelta(minutes=30), NOW - timedelta(minutes=29), "zh", "先对一下周报数据")
    s2 = store.add_segment(src, None, NOW - timedelta(minutes=28), NOW - timedelta(minutes=27), "zh", "本周留存提升了 3%")
    s3 = store.add_segment(src, None, NOW - timedelta(minutes=25), NOW - timedelta(minutes=24), "zh", "对了，晚上回家买点牛奶")
    s4 = store.add_segment(src, None, NOW - timedelta(minutes=23), NOW - timedelta(minutes=22), "zh", "顺便去拿快递")
    reply = {
        "items": [
            {"start_line": 1, "end_line": 2, "title": "周报数据", "summary": "本周留存提升 3%。"},
            {"start_line": 3, "end_line": 4, "title": "下班采购", "summary": "晚上买牛奶并取快递。", "my_todos": ["买牛奶", "拿快递"]},
        ],
    }
    chat = FakeChatClient([json.dumps(reply, ensure_ascii=False)])
    summarizer = Summarizer(store, chat, SH)
    assert summarizer.run_summary(NOW) == 2
    mems = list(reversed(store.memories()))
    assert [m.title for m in mems] == ["周报数据", "下班采购"]
    assert [int(item.id[2:]) for item in store.summary_transcript(mems[0].id)] == [s1, s2]
    assert [int(item.id[2:]) for item in store.summary_transcript(mems[1].id)] == [s3, s4]
    assert int(store.get_job("summarize").cursor) >= s4


def test_personal_tasks_require_matching_speaker_evidence(store: Store) -> None:
    seg(store, "我来参加联调", 30, "me")
    seg(store, "我来建仓库，安排业务侧排查问题", 29, "other")
    data = {"summary": "联调", "my_todos": ["参加联调", "建仓库", "负责人安排排查", "开发同事（小李）：提交代码"],
            "my_todo_lines": [1, 2, 1, 1]}
    chat = FakeChatClient([json.dumps(data, ensure_ascii=False)])
    assert Summarizer(store, chat, SH).run_summary(NOW) == 1
    assert store.memories()[0].details["my_todos"] == ["参加联调"]
