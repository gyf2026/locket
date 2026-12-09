import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from mcp import Client

from locket_server.mcp_server import build_mcp
from locket_server.service import InvalidInput, MemoryService
from locket_server.store import Principal, Store

SH = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)  # 上海 18:00
READER = Principal("r", frozenset({"read"}))


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


@pytest.fixture
def svc(store: Store) -> MemoryService:
    dev = store.ensure_source("desk", "device")
    sys_src = store.ensure_source("locket", "system")
    start = datetime(2026, 11, 24, 14, 0, tzinfo=SH)
    store.add_segment(dev, None, start, start, "zh", "老王预算怎么看", speaker="me")
    store.add_segment(dev, None, start + timedelta(minutes=1), start, "zh", "最多五十万", speaker="other")
    store.add_segment(dev, None, start + timedelta(hours=2), start, "zh", "不相关的话", speaker="me")
    store.add_memory(sys_src, "conversation", "预算会议纪要", created_at=start, covers_from=start,
                     covers_to=start + timedelta(minutes=2), title="预算会议",
                     details={"my_todos": ["出预算表"]}, tags={"topic": ["预算"], "person": ["老王"]})  # fmt: skip
    yesterday = datetime(2026, 11, 23, 9, 0, tzinfo=SH)
    store.add_memory(sys_src, "summary", "昨天想了想演示", created_at=yesterday, covers_from=yesterday,
                     covers_to=yesterday, tags={"topic": ["演示", "预算"]})  # fmt: skip
    return MemoryService(store, SH, now_fn=lambda: NOW)


def test_search_by_filters(svc: MemoryService) -> None:
    assert [i["text"] for i in svc.search_memory(READER, topic="预算")] == ["预算会议纪要", "昨天想了想演示"]
    assert [i["title"] for i in svc.search_memory(READER, person="老王")] == ["预算会议"]
    assert [i["kind"] for i in svc.search_memory(READER, kind="conversation")] == ["conversation"]
    assert [i["text"] for i in svc.search_memory(READER, topic="预算", since="2026-11-24")] == ["预算会议纪要"]
    speakers = {i["text"]: i["speaker"] for i in svc.search_memory(READER, kind="segment")}
    assert speakers["最多五十万"] == "other"
    with pytest.raises(InvalidInput):
        svc.search_memory(READER)
    with pytest.raises(InvalidInput):
        svc.search_memory(READER, kind="rumor")


def test_list_tags(svc: MemoryService) -> None:
    topics = svc.list_tags(READER, "topic")
    assert topics[0]["name"] == "预算" and topics[0]["count"] == 2
    assert topics[0]["last"].endswith("+08:00")
    assert [t["name"] for t in svc.list_tags(READER, "person")] == ["老王"]
    with pytest.raises(InvalidInput):
        svc.list_tags(READER, "color")


def test_get_day_default_today(svc: MemoryService) -> None:
    day = svc.get_day(READER)
    assert day["date"] == "2026-11-24"
    assert [c["title"] for c in day["conversations"]] == ["预算会议"]
    assert day["summaries"] == []
    assert day["topics"] == [{"name": "预算", "count": 1}]
    assert day["utterances"] == {"me": 2, "other": 1}
    yesterday = svc.get_day(READER, "2026-11-23")
    assert [t["name"] for t in yesterday["topics"]] == ["演示", "预算"]
    with pytest.raises(InvalidInput):
        svc.get_day(READER, "昨天")


def test_get_conversation_transcript(svc: MemoryService, store: Store) -> None:
    mid = svc.search_memory(READER, kind="conversation")[0]["id"]
    conv = svc.get_conversation(READER, mid)
    assert conv["memory"]["details"] == {"my_todos": ["出预算表"]}
    assert [(t["speaker"], t["text"]) for t in conv["transcript"]] == [("me", "老王预算怎么看"), ("other", "最多五十万")]
    with pytest.raises(InvalidInput):
        svc.get_conversation(READER, "m:999")


async def test_index_tools_over_mcp(svc: MemoryService, store: Store) -> None:
    mcp = build_mcp(svc, store.verify_token, READER)
    async with Client(mcp) as client:
        topics = (await client.call_tool("list_topics", {})).structured_content
        assert topics["items"][0]["name"] == "预算" and topics["has_more"] is False
        hits = (await client.call_tool("search_memory", {"person": "老王"})).structured_content
        assert hits["items"][0]["kind"] == "conversation"
        day = (await client.call_tool("get_day", {"date": "2026-11-24"})).structured_content
        assert day["utterances"]["other"] == 1
        conv = await client.call_tool("get_conversation", {"id": hits["items"][0]["id"]})
        assert len(json.loads(conv.content[0].text)["transcript"]) == 2
