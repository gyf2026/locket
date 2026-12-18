import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from locket_server.agent import MemoryAgent
from locket_server.context.organizer import ContextOrganizer
from locket_server.llm import ChatReply, FakeChatClient, ToolCall
from locket_server.service import MemoryService
from locket_server.store import Principal, Store

SH = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)
OWNER = Principal("locket-ask", frozenset({"read", "write", "delete", "owner"}))


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


def make_agent(store: Store, replies: list) -> tuple[MemoryAgent, FakeChatClient]:
    fake = FakeChatClient(replies)
    svc = MemoryService(store, SH, now_fn=lambda: NOW)
    return MemoryAgent(svc, OWNER, fake, now_fn=lambda: NOW), fake


def call(name: str, **args: object) -> ChatReply:
    return ChatReply(None, [ToolCall(f"c-{name}", name, dict(args))])


class _EchoChat:
    def __init__(self, items: list[dict]) -> None:
        self.items = items

    def chat(self, messages, tools=None):  # noqa: ANN001
        return ChatReply(json.dumps({"items": self.items}, ensure_ascii=False))

    def describe(self) -> str:
        return "echo"


def add_seg(store: Store, text: str, at: datetime) -> int:
    src = store.ensure_source("desk", "device")
    return store.add_segment(src, None, at, at + timedelta(seconds=3), "zh", text)


def test_answers_with_tool_results(store: Store) -> None:
    add_seg(store, "下午三点和设计团队开会", NOW - timedelta(minutes=5))
    agent, fake = make_agent(store, [call("recent", minutes=30), "你刚才说下午三点要和设计团队开会。"])
    result = agent.ask("我刚才说了什么")
    assert result.answer == "你刚才说下午三点要和设计团队开会。"
    assert result.pending_delete == []
    system = fake.requests[0]["messages"][0]["content"]
    assert "2026-11-24 18:00" in system and "Asia/Shanghai" in system
    tool_msg = fake.requests[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and tool_msg["tool_call_id"] == "c-recent"
    assert "设计团队" in tool_msg["content"]
    assistant = fake.requests[1]["messages"][-2]
    assert assistant["tool_calls"][0]["function"]["name"] == "recent"
    assert {t["function"]["name"] for t in fake.requests[0]["tools"]} == {
        "query_facts",
        "resolve_entity",
        "get_handoff",
        "recall",
        "get_evidence",
        "search_memory",
        "recent",
        "list_between",
        "get_profile",
        "propose_delete",
        "propose_delete_range",
        "keep_audio",
        "list_tags",
        "list_sources",
        "list_commitments",
        "get_day",
        "get_conversation",
    }


def test_search_tool_uses_local_time(store: Store) -> None:
    add_seg(store, "今天的会议纪要", datetime(2026, 11, 24, 9, 0, tzinfo=SH))
    add_seg(store, "昨天的会议纪要", datetime(2026, 11, 23, 9, 0, tzinfo=SH))
    agent, fake = make_agent(store, [call("search_memory", query="会议", since="2026-11-24"), "今天开了一个会。"])
    agent.ask("今天开了哪些会")
    content = json.loads(fake.requests[1]["messages"][-1]["content"])
    assert [i["text"] for i in content["items"]] == ["今天的会议纪要"]


def test_delete_is_two_step(store: Store) -> None:
    sid = add_seg(store, "不想留的话", NOW - timedelta(minutes=5))
    keep = add_seg(store, "要留着的话", NOW - timedelta(minutes=4))
    agent, _ = make_agent(
        store,
        [call("search_memory", query="不想留"), call("propose_delete", ids=[f"s:{sid}"]), "找到 1 条,确认后删除。"],
    )
    result = agent.ask("把我说的不想留的话删掉")
    assert [i["id"] for i in result.pending_delete] == [f"s:{sid}"]
    assert result.pending_delete[0]["text"] == "不想留的话"
    # 还没确认,数据仍在
    assert store.stats()["segments"] == 2
    counts = agent.confirm_delete(result.pending_delete)
    assert counts["segments"] == 1
    assert [i.id for i in store.recent(60, now=NOW)] == [f"s:{keep}"]


def test_propose_delete_ignores_unknown_ids(store: Store) -> None:
    agent, fake = make_agent(store, [call("propose_delete", ids=["s:999", "bad"]), "没有找到。"])
    result = agent.ask("删掉 999")
    assert result.pending_delete == []
    assert "error" in fake.requests[1]["messages"][-1]["content"]


def test_tool_error_returned_to_model(store: Store) -> None:
    agent, fake = make_agent(store, [call("search_memory", query="x", since="昨天"), "时间格式不对。"])
    assert agent.ask("昨天").answer == "时间格式不对。"
    assert "ISO 8601" in fake.requests[1]["messages"][-1]["content"]


def test_unknown_tool(store: Store) -> None:
    agent, fake = make_agent(store, [call("rm_rf"), "好的"])
    agent.ask("x")
    assert "未知" in fake.requests[1]["messages"][-1]["content"]


def test_step_limit(store: Store) -> None:
    agent, _ = make_agent(store, [call("recent", minutes=5)] * 20)
    result = agent.ask("一直调用工具")
    assert "步数" in result.answer


def test_history_kept_between_questions(store: Store) -> None:
    agent, fake = make_agent(store, ["第一答", "第二答"])
    agent.ask("第一问")
    agent.ask("第二问")
    roles = [m["role"] for m in fake.requests[1]["messages"]]
    assert roles == ["system", "user", "assistant", "user"]


def test_ask_queries_context_facts_and_records_citations(store: Store) -> None:
    svc = MemoryService(store, SH, now_fn=lambda: NOW)
    item = {
        "type": "decision",
        "statement": "Locket 下一步用 FastMCP",
        "entities": [{"name": "Locket", "kind": "project"}],
    }
    svc.context.report(OWNER, items=[item])
    ContextOrganizer(svc.context, _EchoChat([item])).run_once()
    fake = FakeChatClient([call("query_facts", entity="Locket"), "决定用 FastMCP [ctx:1]。"])
    agent = MemoryAgent(svc, OWNER, fake, now_fn=lambda: NOW)
    result = agent.ask("Locket 做了什么决定")
    assert "FastMCP" in result.answer
    assert [c["id"] for c in result.citations] == ["ctx:1"]
    assert "Locket 下一步用 FastMCP" in fake.requests[1]["messages"][-1]["content"]


def test_recall_tool_paginates_project_user_inputs_and_replies(store: Store) -> None:
    svc = MemoryService(store, SH, now_fn=lambda: NOW)
    with store._tx() as c:
        svc.context.repo.create_entity(c, kind="project", name="Cedar", now=NOW, confirmed=True)
    svc.context.report(
        OWNER,
        project="Cedar",
        report_kind="conversation",
        session_id="s-cedar",
        session_title="Cedar 对齐",
        occurred_at=(NOW - timedelta(minutes=10)).isoformat(),
        turn={"source": "original", "user": "离线时不要自动备份", "reply": "收到", "id": "c-1"},
    )
    svc.context.report(
        OWNER,
        project="Cedar",
        report_kind="conversation",
        session_id="s-cedar",
        session_title="Cedar 对齐",
        occurred_at=(NOW - timedelta(minutes=5)).isoformat(),
        turn={"source": "original", "user": "继续", "reply": "已完成离线备份开关", "id": "c-2"},
    )

    from locket_server.context.retrieval import recall as direct_recall
    first_page = direct_recall(svc, OWNER, project="Cedar", mode="user_inputs", limit=1)
    cursor1 = first_page["next_cursor"]
    assert cursor1

    agent, fake = make_agent(
        store,
        [
            call("recall", project="Cedar", mode="user_inputs", limit=1),
            call("recall", project="Cedar", mode="user_inputs", limit=1, cursor=cursor1),
            "已读完两轮历史输入：需求为离线时不自动备份，已完成开关。",
        ],
    )
    res = agent.ask("重读 Cedar 的历史输入并核对需求")
    assert "离线时不自动备份" in res.answer
    tool1 = json.loads(fake.requests[1]["messages"][-1]["content"])
    tool2 = json.loads(fake.requests[2]["messages"][-1]["content"])
    assert tool1["has_more"] is True and tool1["alignment_guidance"]["stage"] == "continue_reading"
    assert [(u["text"], u.get("reply")) for u in tool1["user_inputs"]] == [("离线时不要自动备份", "收到")]
    assert tool2["has_more"] is False and tool2["alignment_guidance"]["stage"] == "summarize_and_confirm"
    assert tool2["alignment_guidance"]["confirm_now"] is True
    assert [(u["text"], u.get("reply")) for u in tool2["user_inputs"]] == [("继续", "已完成离线备份开关")]

    work_only = Principal("work-reader", frozenset({"work:read"}))
    fake_restricted = FakeChatClient([call("recall", project="Cedar", mode="user_inputs"), "当前没有原文读取权限。"])
    restricted_agent = MemoryAgent(svc, work_only, fake_restricted, now_fn=lambda: NOW)
    restricted_agent.ask("查 Cedar 历史输入")
    tool_r = json.loads(fake_restricted.requests[1]["messages"][-1]["content"])
    assert tool_r["user_inputs"] == []
    assert any(g["type"] == "user_inputs_unavailable" for g in tool_r["gaps"])
    assert "离线时不要自动备份" not in json.dumps(tool_r, ensure_ascii=False)
