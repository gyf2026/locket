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
    assert m.tags == {"topic": ["演示"]} and m.details == {"participants": ["me", "other"]}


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
    # 30 seconds since substantive speech end -> must wait for 3-minute default settle buffer.
    store.add_segment(src, None, NOW - timedelta(seconds=50), NOW - timedelta(seconds=30), "zh", "第一句")
    fake = FakeChatClient(['{"title":"会议","summary":"完整总结"}'])
    summarizer = Summarizer(store, fake, SH)
    assert summarizer.settle == timedelta(minutes=3)
    assert summarizer.max_chars == 50_000
    assert summarizer.run_summary(NOW) == 0
    assert fake.requests == []
    assert summarizer.run_summary(NOW + timedelta(minutes=2, seconds=30)) == 1

    # Trailing <=2-char fillers/noise do not reset the 3-minute quiet settle timer.
    mid = NOW + timedelta(minutes=10)
    store.add_segment(src, None, mid - timedelta(seconds=210), mid - timedelta(seconds=190), "zh", "下午三点开会")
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
    assert "上一阶段整理（来源：desk" in second_prompt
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
    assert "上一阶段整理（来源：" not in chat.requests[2]["messages"][1]["content"]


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


def test_overlapping_sources_with_different_scenes_split_by_source(store: Store) -> None:
    mac = store.ensure_source("macos", "device")
    esp = store.ensure_source("xiaozhi", "device")
    m1 = store.add_segment(mac, None, NOW - timedelta(minutes=30), NOW - timedelta(minutes=29), "zh", "16 号发起付款", speaker="other")
    e1 = store.add_segment(esp, None, NOW - timedelta(minutes=29), NOW - timedelta(minutes=28), "zh", "丰雅快吃饭", speaker="other")
    m2 = store.add_segment(mac, None, NOW - timedelta(minutes=28), NOW - timedelta(minutes=27), "zh", "单价按 1 填", speaker="me")
    e2 = store.add_segment(esp, None, NOW - timedelta(minutes=27), NOW - timedelta(minutes=26), "zh", "作业 143 写成 134 了", speaker="me")
    reply = {"items": [
        {"sources": ["macos"], "title": "财务付款沟通", "summary": "确认付款和填报口径。",
         "polished_transcript": [{"speaker": "我", "start_line": 3, "end_line": 3, "text": "单价按 1 填。"}]},
        {"sources": ["xiaozhi"], "start_line": 2, "end_line": 4, "title": "晚饭与作业", "summary": "家里吃饭并检查作业。"},
    ]}
    chat = FakeChatClient([json.dumps(reply, ensure_ascii=False)])
    assert Summarizer(store, chat, SH).run_summary(NOW) == 2
    assert "sources" in chat.requests[0]["messages"][0]["content"]
    by_title = {m.title: m for m in store.memories()}
    assert [int(i.id[2:]) for i in store.summary_transcript(by_title["财务付款沟通"].id)] == [m1, m2]
    assert [int(i.id[2:]) for i in store.summary_transcript(by_title["晚饭与作业"].id)] == [e1, e2]
    polished = by_title["财务付款沟通"].details["polished_transcript"]
    assert polished[0]["segment_ids"] == [f"s:{m2}"]


def test_overlapping_source_item_can_continue_previous_scene(store: Store) -> None:
    mac = store.ensure_source("macos", "device")
    esp = store.ensure_source("xiaozhi", "device")
    store.add_segment(esp, None, NOW - timedelta(minutes=60), NOW - timedelta(minutes=59), "zh", "丰雅先洗手吃饭", speaker="other")
    store.add_segment(esp, None, NOW - timedelta(minutes=59), NOW - timedelta(minutes=58), "zh", "好的我去洗手", speaker="me")
    chat = FakeChatClient([
        json.dumps({"title": "晚饭", "summary": "准备吃饭。"}, ensure_ascii=False),
        json.dumps({"items": [
            {"sources": ["xiaozhi"], "merge_previous": True, "title": "晚饭与作业", "summary": "吃饭后检查作业。"},
            {"sources": ["macos"], "title": "财务付款沟通", "summary": "确认付款口径。"},
        ]}, ensure_ascii=False),
    ])
    summarizer = Summarizer(store, chat, SH)
    assert summarizer.run_summary(NOW - timedelta(minutes=50)) == 1
    first = store.memories()[0]
    store.add_segment(mac, None, NOW - timedelta(minutes=30), NOW - timedelta(minutes=29), "zh", "16 号发起付款", speaker="other")
    store.add_segment(esp, None, NOW - timedelta(minutes=29), NOW - timedelta(minutes=28), "zh", "作业写错了", speaker="me")
    store.add_segment(mac, None, NOW - timedelta(minutes=28), NOW - timedelta(minutes=27), "zh", "单价按 1 填", speaker="me")
    store.add_segment(esp, None, NOW - timedelta(minutes=27), NOW - timedelta(minutes=26), "zh", "我改一下", speaker="other")
    assert summarizer.run_summary(NOW) == 2
    mems = {m.id: m for m in store.memories()}
    assert len(mems) == 2 and mems[first.id].title == "晚饭与作业"
    assert len(store.summary_transcript(first.id)) == 4


def test_multi_device_small_window_splits_and_filters_heard_by(store: Store) -> None:
    mac = store.ensure_source("macos", "device")
    esp = store.ensure_source("xiaozhi-1", "device")
    # Only 2 segments (< 4), yet multi-source must enable splitting prompt and exact source badges.
    m1 = store.add_segment(mac, None, NOW - timedelta(minutes=30), NOW - timedelta(minutes=29), "zh", "利润内容抄送潘老师", speaker="other")
    e1 = store.add_segment(esp, None, NOW - timedelta(minutes=29), NOW - timedelta(minutes=28), "zh", "丰雅快去洗漱写日记", speaker="me")
    # Simulate a legacy/stray heard_by tag that must NOT leak across explicitly scoped split items.
    store.merge_heard_by([m1], ["xiaozhi-1"])
    reply = {"items": [
        {"sources": ["macos"], "start_line": 1, "end_line": 1, "title": "利润抄送", "summary": "工作沟通利润内容。"},
        {"sources": ["xiaozhi-1"], "start_line": 2, "end_line": 2, "title": "晚间洗漱", "summary": "在家洗漱写日记。"},
    ]}
    chat = FakeChatClient([json.dumps(reply, ensure_ascii=False)])
    assert Summarizer(store, chat, SH).run_summary(NOW) == 2
    sys_prompt = chat.requests[0]["messages"][0]["content"]
    user_prompt = chat.requests[0]["messages"][1]["content"]
    assert "多设备来源拆分规则" in sys_prompt
    assert "macos" in user_prompt and "xiaozhi-1" in user_prompt
    by_title = {m.title: m for m in store.memories()}
    assert {s["name"] for s in by_title["利润抄送"].sources} == {"macos"}
    assert {s["name"] for s in by_title["晚间洗漱"].sources} == {"xiaozhi-1"}
    assert [int(i.id[2:]) for i in store.summary_transcript(by_title["利润抄送"].id)] == [m1]
    assert [int(i.id[2:]) for i in store.summary_transcript(by_title["晚间洗漱"].id)] == [e1]


def test_slice_items_does_not_leak_unclaimed_source() -> None:
    from locket_server.store import Segment

    segs = [
        Segment(1, "macos", NOW.isoformat(), NOW.isoformat(), "zh", "工作沟通", "me"),
        Segment(2, "xiaozhi-1", NOW.isoformat(), NOW.isoformat(), "zh", "家里吃饭", "other"),
        Segment(3, "phone", NOW.isoformat(), NOW.isoformat(), "zh", "路边通话", "me"),
    ]
    sliced = Summarizer._slice_items_with_sources(segs, 0, [
        {"sources": ["macos"], "title": "工作"},
        {"sources": ["xiaozhi-1"], "title": "家庭"},
    ])
    assert [(item["title"], [s.source for s in s_segs], decl) for s_segs, item, _l, decl in sliced] == [
        ("工作", ["macos"], {"macos"}),
        ("家庭", ["xiaozhi-1"], {"xiaozhi-1"}),
    ]
    single = Summarizer._slice_items_with_sources(segs, 0, [{"sources": ["macos"], "title": "仅工作"}])
    assert len(single) == 1 and [s.source for s in single[0][0]] == ["macos"] and single[0][3] == {"macos"}


def test_single_object_subset_sources_leaves_other_device_for_next_card(store: Store) -> None:
    mac = store.ensure_source("macos", "device")
    esp = store.ensure_source("xiaozhi-1", "device")
    m1 = store.add_segment(mac, None, NOW - timedelta(minutes=30), NOW - timedelta(minutes=29), "zh", "确认财务报表和利润数据", speaker="me")
    e1 = store.add_segment(esp, None, NOW - timedelta(minutes=29), NOW - timedelta(minutes=28), "zh", "晚上陪孩子读春游作文", speaker="other")
    chat = FakeChatClient([
        json.dumps({"sources": ["macos"], "title": "财务报表", "summary": "确认财务利润数据。"}, ensure_ascii=False),
        json.dumps({"sources": ["xiaozhi-1"], "title": "亲子阅读", "summary": "陪孩子读春游作文。"}, ensure_ascii=False),
    ])
    assert Summarizer(store, chat, SH).run_summary(NOW) == 2
    by_title = {m.title: m for m in store.memories()}
    assert {s["name"] for s in by_title["财务报表"].sources} == {"macos"}
    assert {s["name"] for s in by_title["亲子阅读"].sources} == {"xiaozhi-1"}
    assert [int(i.id[2:]) for i in store.summary_transcript(by_title["财务报表"].id)] == [m1]
    assert [int(i.id[2:]) for i in store.summary_transcript(by_title["亲子阅读"].id)] == [e1]


def test_refresh_rebuild_splits_merged_multi_device_memory(store: Store) -> None:
    mac = store.ensure_source("macos", "device")
    esp = store.ensure_source("xiaozhi-1", "device")
    m1 = store.add_segment(mac, None, NOW - timedelta(minutes=30), NOW - timedelta(minutes=29), "zh", "确认模型定价", speaker="me")
    e1 = store.add_segment(esp, None, NOW - timedelta(minutes=29), NOW - timedelta(minutes=28), "zh", "丰雅练字吃药", speaker="other")
    chat = FakeChatClient([
        json.dumps({"title": "旧混合", "summary": "工作与家庭混在一起。"}, ensure_ascii=False),
        json.dumps({"items": [
            {"sources": ["macos"], "start_line": 1, "end_line": 1, "title": "模型定价", "summary": "工作沟通模型定价。"},
            {"sources": ["xiaozhi-1"], "start_line": 2, "end_line": 2, "title": "晚间陪读", "summary": "陪丰雅练字提醒吃药。"},
        ]}, ensure_ascii=False),
    ])
    summarizer = Summarizer(store, chat, SH)
    assert summarizer.run_summary(NOW) == 1
    old = store.memories()[0]
    assert len(old.sources) == 2
    with store._tx() as c:
        summarizer.prepare_rebuild(c, mode="preserve_user")
    assert summarizer.run_summary(NOW) == 2
    by_title = {m.title: m for m in store.memories()}
    assert {s["name"] for s in by_title["模型定价"].sources} == {"macos"}
    assert {s["name"] for s in by_title["晚间陪读"].sources} == {"xiaozhi-1"}
    assert [int(i.id[2:]) for i in store.summary_transcript(by_title["模型定价"].id)] == [m1]
    assert [int(i.id[2:]) for i in store.summary_transcript(by_title["晚间陪读"].id)] == [e1]
    assert store._query("PRAGMA foreign_key_check") == []


def test_previous_context_names_actual_source(store: Store) -> None:
    mac = store.ensure_source("macos", "device")
    store.add_segment(mac, None, NOW - timedelta(minutes=60), NOW - timedelta(minutes=59), "zh", "讨论财务表", speaker="me")
    chat = FakeChatClient([
        json.dumps({"title": "财务表", "summary": "讨论财务表。"}, ensure_ascii=False),
        json.dumps({"continuation": "none", "title": "新话题", "summary": "新话题内容。"}, ensure_ascii=False),
    ])
    summarizer = Summarizer(store, chat, SH)
    assert summarizer.run_summary(NOW - timedelta(minutes=50)) == 1
    store.add_segment(mac, None, NOW - timedelta(minutes=10), NOW - timedelta(minutes=9), "zh", "接着聊预算", speaker="me")
    assert summarizer.run_summary(NOW) == 1
    assert "上一阶段整理（来源：macos" in chat.requests[1]["messages"][1]["content"]


def test_personal_tasks_require_matching_speaker_evidence(store: Store) -> None:
    seg(store, "我来参加联调", 30, "me")
    seg(store, "我来建仓库，安排业务侧排查问题", 29, "other")
    data = {"summary": "联调", "my_todos": ["参加联调", "建仓库", "负责人安排排查", "开发同事（小李）：提交代码"],
            "my_todo_lines": [1, 2, 1, 1]}
    chat = FakeChatClient([json.dumps(data, ensure_ascii=False)])
    assert Summarizer(store, chat, SH).run_summary(NOW) == 1
    assert store.memories()[0].details["my_todos"] == ["参加联调"]


def test_active_upload_burst_delays_settle_until_quiet_or_flush(store: Store) -> None:
    src = store.ensure_source("xiaozhi-01", "device")
    # Speech ended 5 minutes ago (older than 3-minute settle), but a receipt arrived 1 minute ago.
    store.add_segment(src, None, NOW - timedelta(minutes=6), NOW - timedelta(minutes=5), "zh", "舅舅在医院观察")
    with store._tx() as c:
        c.execute(
            "INSERT INTO recording_receipts(source_id, recording_id, digest, created_at) VALUES (?, ?, ?, ?)",
            (src, "r1", "d1", (NOW - timedelta(minutes=1)).isoformat()),
        )
    chat = FakeChatClient(['{"title":"医院情况","summary":"舅舅在医院观察。"}'])
    summarizer = Summarizer(store, chat, SH)
    # Within settle of latest receipt -> wait.
    assert summarizer.run_summary(NOW) == 0
    assert chat.requests == []
    # Explicit flush (settle=0) bypasses receipt wait.
    assert summarizer.run_summary(NOW, settle=timedelta(0)) == 1
    assert len(chat.requests) == 1

    # Add another segment with a recent receipt; after settle elapses from receipt it flushes automatically.
    store.add_segment(src, None, NOW - timedelta(minutes=4), NOW - timedelta(minutes=3), "zh", "明天再去复查一下")
    with store._tx() as c:
        c.execute(
            "INSERT INTO recording_receipts(source_id, recording_id, digest, created_at) VALUES (?, ?, ?, ?)",
            (src, "r2", "d2", (NOW + timedelta(seconds=30)).isoformat()),
        )
    chat2 = FakeChatClient(['{"title":"复查安排","summary":"明天再去复查。"}'])
    summarizer2 = Summarizer(store, chat2, SH)
    assert summarizer2.run_summary(NOW + timedelta(minutes=2)) == 0
    assert summarizer2.run_summary(NOW + timedelta(minutes=3, seconds=31)) == 1


def test_continuation_merge_reuses_one_voice_material_and_supersedes_cross_type(store: Store) -> None:
    from locket_server.context.organizer import ContextOrganizer
    from locket_server.context.service import ContextService

    svc = ContextService(store, SH)
    src = store.ensure_source("desk", "device")
    store.add_segment(src, None, NOW - timedelta(minutes=50), NOW - timedelta(minutes=49), "zh", "舅舅晚上睡不着很不舒服", speaker="me")
    store.add_segment(src, None, NOW - timedelta(minutes=48), NOW - timedelta(minutes=47), "zh", "先带去测一下血糖吧", speaker="other")

    sum_chat = FakeChatClient([
        json.dumps({"title": "舅舅不适", "summary": "舅舅晚上睡不着，计划先测血糖。"}, ensure_ascii=False),
        json.dumps({
            "continuation": "merge",
            "title": "舅舅住院检查",
            "summary": "舅舅昨晚睡不着，今天已住院并准备先测血糖再挂水。",
        }, ensure_ascii=False),
    ])
    summarizer = Summarizer(store, sum_chat, SH)
    assert summarizer.run_summary(NOW - timedelta(minutes=40)) == 1
    mats = store._query("SELECT id, body, organize_state FROM ctx_materials WHERE source_type='voice'")
    assert len(mats) == 1
    assert "舅舅晚上睡不着" in mats[0][1]
    assert mats[0][2] == "pending"
    first_mid = int(mats[0][0])

    # First organize creates one automatic note AND one user-edited/confirmed fact.
    org_chat1 = FakeChatClient([
        json.dumps({"items": [
            {
                "type": "note", "statement": "舅舅晚上睡不着不舒服", "snippet": "舅舅晚上睡不着很不舒服",
                "entities": [{"name": "舅舅", "kind": "person"}],
                "sensitivity": "normal", "confidence": 0.9, "evidence_kind": "direct",
            },
            {
                "type": "event", "statement": "用户确认保留的事实", "snippet": "先带去测一下血糖吧",
                "sensitivity": "normal", "confidence": 0.9,
            },
        ]}, ensure_ascii=False),
    ])
    organizer1 = ContextOrganizer(svc, org_chat1)
    assert organizer1.run_once()["organized"] == 1
    facts = {r["statement"]: r for r in store._query("SELECT id, type, state, statement FROM ctx_facts")}
    assert facts["舅舅晚上睡不着不舒服"]["state"] == "confirmed"
    edited_id = int(facts["用户确认保留的事实"]["id"])
    with store._tx() as c:
        c.execute(
            "INSERT INTO ctx_fact_edits(fact_id, actor, field, before, after, reason, at) VALUES (?, 'owner', 'statement', 'a', 'b', 'manual', ?)",
            (edited_id, NOW.isoformat()),
        )

    # New segments merge into the same memory -> same ctx_material reused, body updated, state reset to pending.
    store.add_segment(src, None, NOW - timedelta(minutes=25), NOW - timedelta(minutes=24), "zh", "今天已经住院观察了", speaker="me")
    store.add_segment(src, None, NOW - timedelta(minutes=23), NOW - timedelta(minutes=22), "zh", "医生说先测血糖再挂水", speaker="other")
    assert summarizer.run_summary(NOW) == 1
    mats_after = store._query("SELECT id, body, organize_state, organized_at FROM ctx_materials WHERE source_type='voice'")
    assert len(mats_after) == 1
    assert int(mats_after[0][0]) == first_mid
    assert "今天已住院并准备先测血糖再挂水" in mats_after[0][1]
    assert mats_after[0][2] == "pending"
    assert mats_after[0][3] is not None
    assert store._query("SELECT COUNT(*) FROM ctx_voice_segments WHERE material_id = ?", (first_mid,))[0][0] == 4

    # Re-organize emits consolidated event (different type from old note) -> old unedited note superseded, edited kept.
    org_chat2 = FakeChatClient([
        json.dumps({"items": [
            {"type": "event", "statement": "舅舅因昨晚睡不着今日住院，医生安排先测血糖再挂水", "snippet": "今天已经住院观察了", "sensitivity": "sensitive", "confidence": 0.9},
        ]}, ensure_ascii=False),
    ])
    organizer2 = ContextOrganizer(svc, org_chat2)
    assert organizer2.run_once()["organized"] == 1
    sent_prompt = org_chat2.requests[0]["messages"][0]["content"]
    sent_user = org_chat2.requests[0]["messages"][1]["content"]
    assert "合并为 1 条完整事实" in sent_prompt
    assert "录音阶段摘要" in sent_user
    assert "录音逐句依据" in sent_user
    after = {r["statement"]: r for r in store._query("SELECT statement, state, sensitivity FROM ctx_facts")}
    assert after["舅舅晚上睡不着不舒服"]["state"] == "superseded"
    assert after["用户确认保留的事实"]["state"] == "confirmed"
    consolidated = after["舅舅因昨晚睡不着今日住院，医生安排先测血糖再挂水"]
    assert consolidated["state"] == "confirmed"
    assert consolidated["sensitivity"] == "sensitive"


def test_split_creates_one_material_per_scene_and_skip_creates_none(store: Store) -> None:
    src = store.ensure_source("desk", "device")
    store.add_segment(src, None, NOW - timedelta(minutes=40), NOW - timedelta(minutes=39), "zh", "嗯嗯啊啊")
    skip_chat = FakeChatClient(['{"skip": true}'])
    summarizer = Summarizer(store, skip_chat, SH)
    assert summarizer.run_summary(NOW - timedelta(minutes=30)) == 0
    assert store._query("SELECT COUNT(*) FROM ctx_materials WHERE source_type='voice'")[0][0] == 0

    s1 = store.add_segment(src, None, NOW - timedelta(minutes=25), NOW - timedelta(minutes=24), "zh", "先看项目进度")
    s2 = store.add_segment(src, None, NOW - timedelta(minutes=23), NOW - timedelta(minutes=22), "zh", "后端接口已联调完")
    s3 = store.add_segment(src, None, NOW - timedelta(minutes=21), NOW - timedelta(minutes=20), "zh", "晚上买点苹果回家")
    s4 = store.add_segment(src, None, NOW - timedelta(minutes=19), NOW - timedelta(minutes=18), "zh", "顺便带袋牛奶")
    reply = {
        "items": [
            {"start_line": 1, "end_line": 2, "title": "项目进度", "summary": "后端接口已联调完。"},
            {"start_line": 3, "end_line": 4, "title": "晚餐采购", "summary": "晚上买苹果和牛奶。"},
        ],
    }
    assert Summarizer(store, FakeChatClient([json.dumps(reply, ensure_ascii=False)]), SH).run_summary(NOW) == 2
    mats = store._query("SELECT id, body FROM ctx_materials WHERE source_type='voice' ORDER BY id")
    assert len(mats) == 2
    assert "后端接口已联调完" in mats[0][1]
    assert "晚上买苹果和牛奶" in mats[1][1]
    seg_map = dict(store._query("SELECT segment_id, material_id FROM ctx_voice_segments"))
    assert seg_map[s1] == seg_map[s2] == mats[0][0]
    assert seg_map[s3] == seg_map[s4] == mats[1][0]


def test_legacy_fragmented_voice_materials_consolidate_on_merge(store: Store) -> None:
    from locket_server.context.repo import ContextRepo
    from locket_server.context.review import queue_voice_memory

    src = store.ensure_source("desk", "device")
    s1 = store.add_segment(src, None, NOW - timedelta(minutes=50), NOW - timedelta(minutes=49), "zh", "第一段录音内容")
    s2 = store.add_segment(src, None, NOW - timedelta(minutes=45), NOW - timedelta(minutes=44), "zh", "第二段录音内容")
    sum_chat = FakeChatClient([json.dumps({"title": "合集", "summary": "完整摘要内容。"}, ensure_ascii=False)])
    assert Summarizer(store, sum_chat, SH).run_summary(NOW) == 1
    mem_id = int(store.memories()[0].id[2:])

    # Simulate legacy state: two separate voice materials each owning one segment and one fact evidence.
    repo = ContextRepo(store)
    with store._tx() as c:
        c.execute("DELETE FROM ctx_voice_segments")
        c.execute("DELETE FROM ctx_materials WHERE source_type='voice'")
        m1, _ = ContextRepo.insert_material(
            c, source_type="voice", source_client="desk", token_name="voice",
            occurred_at=NOW - timedelta(minutes=50), received_at=NOW - timedelta(minutes=48),
            sensitivity="normal", body="", organize_pending=False, dedup_extra="legacy:1",
        )
        m2, _ = ContextRepo.insert_material(
            c, source_type="voice", source_client="desk", token_name="voice",
            occurred_at=NOW - timedelta(minutes=45), received_at=NOW - timedelta(minutes=43),
            sensitivity="normal", body="", organize_pending=False, dedup_extra="legacy:2",
        )
        c.execute("UPDATE ctx_materials SET organized_at = ? WHERE id = ?", ((NOW - timedelta(minutes=42)).isoformat(), m2))
        c.execute("INSERT INTO ctx_voice_segments VALUES (?, ?), (?, ?)", (s1, m1, s2, m2))
        f1 = repo.insert_fact(
            c, type="note", statement="旧碎片事实", topic_key="", event_at=NOW - timedelta(minutes=45),
            due_at=None, received_at=NOW - timedelta(minutes=43), state="confirmed", origin="organizer_inferred",
            sensitivity="normal", supersedes=None, conflict_of=None, owner_token="voice",
            source_client="desk", entity_ids=[], material_id=m2, organized=True, now=NOW - timedelta(minutes=42),
            actor="locket-organizer", snippet="第二段录音内容",
        )
        merged_mid = queue_voice_memory(c, mem_id, [], NOW, summary_text="合并后的完整摘要。")

    assert merged_mid == m1
    remaining_mats = store._query("SELECT id, body, organize_state, organized_at FROM ctx_materials WHERE source_type='voice'")
    assert len(remaining_mats) == 1
    assert remaining_mats[0][0] == m1
    assert remaining_mats[0][1] == "合并后的完整摘要。"
    assert remaining_mats[0][2] == "pending"
    assert remaining_mats[0][3] is not None
    # Evidence from m2 was re-homed onto m1 without data loss.
    ev = store._query("SELECT material_id, snippet FROM ctx_evidence WHERE fact_id = ?", (f1,))
    assert len(ev) == 1 and ev[0][0] == m1 and ev[0][1] == "第二段录音内容"
    assert [r[0] for r in store._query("SELECT DISTINCT material_id FROM ctx_voice_segments")] == [m1]


def test_polished_transcript_merges_fragments_and_enriches_audio(store: Store) -> None:
    from locket_server.service import MemoryService
    from locket_server.store import Principal

    src = store.ensure_source("desk", "device")
    aid = store.add_audio(src, "seg1.wav", NOW - timedelta(minutes=50), 20.0)
    s1 = store.add_segment(src, None, NOW - timedelta(minutes=50), NOW - timedelta(minutes=49, seconds=50), "zh", "我们明天先去", speaker="me")
    s2 = store.add_segment(src, aid, NOW - timedelta(minutes=49, seconds=50), NOW - timedelta(minutes=49, seconds=40), "zh", "医院拿检查报告。", speaker="me")

    chat = FakeChatClient([
        json.dumps({
            "title": "拿报告",
            "summary": "明天去医院拿报告。",
            "polished_transcript": [
                {"speaker": "我", "start_line": 1, "end_line": 2, "text": "我们明天先去医院拿检查报告。"},
            ],
        }, ensure_ascii=False),
        json.dumps({
            "continuation": "merge",
            "title": "拿报告与复查",
            "summary": "明天去医院拿报告并联系医生。",
            "polished_transcript": [
                {"speaker": "他人", "start_line": 1, "end_line": 1, "text": "好的，拿到后发我一份。"},
            ],
        }, ensure_ascii=False),
    ])
    summarizer = Summarizer(store, chat, SH)
    assert summarizer.run_summary(NOW - timedelta(minutes=40)) == 1
    mem = store.memories()[0]
    blocks = mem.details["polished_transcript"]
    assert len(blocks) == 1
    assert blocks[0]["text"] == "我们明天先去医院拿检查报告。"
    assert blocks[0]["start_segment_id"] == f"s:{s1}"
    assert blocks[0]["end_segment_id"] == f"s:{s2}"
    assert blocks[0]["segment_ids"] == [f"s:{s1}", f"s:{s2}"]

    s3 = store.add_segment(src, None, NOW - timedelta(minutes=25), NOW - timedelta(minutes=24, seconds=50), "zh", "好的拿到后发我一份", speaker="other")
    assert summarizer.run_summary(NOW) == 1
    merged = store.memories()[0]
    merged_blocks = merged.details["polished_transcript"]
    assert len(merged_blocks) == 2
    assert merged_blocks[1]["start_segment_id"] == f"s:{s3}"

    svc = MemoryService(store, SH)
    owner = Principal("owner", frozenset({"owner"}))
    page = svc.conversation_transcript_page(owner, merged.id)
    enriched = page["memory"]["details"]["polished_transcript"]
    # s1 lacks audio, s2 has audio -> audio_segment_id resolves to s2; s3 lacks audio -> False.
    assert enriched[0]["has_audio"] is True and enriched[0]["audio_segment_id"] == f"s:{s2}"
    assert enriched[1]["has_audio"] is False and enriched[1]["audio_segment_id"] is None
