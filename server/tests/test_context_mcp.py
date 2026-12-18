"""上下文工具经 MCP 调用:参数、错误码、权限。上报后由整理器生成事实(异步语义)。"""

from __future__ import annotations

import json
from zoneinfo import ZoneInfo

import pytest
from mcp import Client

from locket_server.context import ContextService
from locket_server.context.organizer import ContextOrganizer
from locket_server.llm import ChatReply
from locket_server.mcp_server import build_mcp
from locket_server.service import MemoryService
from locket_server.store import Principal, Store

SH = ZoneInfo("Asia/Shanghai")
RW = frozenset({f"{c}:{a}" for c in ("work", "commitments", "profile", "memory") for a in ("read", "write")})


class FakeChat:
    """回显给定的 items,模拟整理模型。"""

    def __init__(self, items: list[dict]) -> None:
        self.items = items

    def chat(self, messages, tools=None):  # noqa: ANN001
        return ChatReply(json.dumps({"items": self.items}, ensure_ascii=False))

    def describe(self) -> str:
        return "fake"


def organize(store: Store, items: list[dict]) -> dict:
    """把 store 里待整理的材料用假模型整理成事实。"""
    return ContextOrganizer(ContextService(store, SH), FakeChat(items)).run_once()


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


def payload(result) -> dict:  # noqa: ANN001
    assert not result.is_error, result.content
    return result.structured_content if result.structured_content is not None else json.loads(result.content[0].text)


async def call(store, principal, tool, args):  # noqa: ANN001
    mcp = build_mcp(MemoryService(store, SH), store.verify_token, principal)
    async with Client(mcp) as client:
        return await client.call_tool(tool, args)


async def test_report_query_confirm_flow(store):
    agent = Principal("kiro", RW)
    admin = Principal("boss", RW | {"admin"})
    r = payload(await call(store, agent, "report", {"items": [
        {"type": "appointment", "statement": "周五和王总吃饭", "entities": ["王总"], "due_at": "2026-12-11T19:00"}]}))
    assert r["organize"] == "pending" and r["material_id"] is not None
    organize(store, [{"type": "appointment", "statement": "周五和王总吃饭",
                      "entities": [{"name": "王总", "kind": "person"}], "due_at": "2026-12-11T19:00"}])
    q = payload(await call(store, agent, "query_facts", {"entity": "王总"}))
    fid = q["hits"][0]["id"]
    assert q["hits"][0]["state"] == "proposed" and q["resolution"]["status"] == "resolved"
    denied = await call(store, agent, "confirm_fact", {"fact_id": fid})
    assert denied.is_error and "confirm_denied" in denied.content[0].text
    assert payload(await call(store, admin, "confirm_fact", {"fact_id": fid}))["state"] == "confirmed"
    h = payload(await call(store, agent, "get_evidence", {"material_id": q["hits"][0]["evidence_ids"][0]}))
    assert "王总" in h["body"]


async def test_sensitive_rejected_without_scope_and_error_code(store):
    agent = Principal("kiro", RW)
    res = await call(store, agent, "report", {"items": [
        {"type": "event", "statement": "体检异常", "sensitivity": "sensitive"}]})
    assert res.is_error and "sensitive_not_allowed" in res.content[0].text
    ok = await call(store, Principal("w", RW | {"sensitive:write"}), "report", {"items": [
        {"type": "event", "statement": "体检异常", "sensitivity": "sensitive"}]})
    assert payload(ok)["organize"] == "pending"


async def test_not_found_is_uniform(store):
    agent = Principal("kiro", RW)
    res = await call(store, agent, "get_evidence", {"material_id": 999})
    assert res.is_error and "not_found" in res.content[0].text
    res = await call(store, agent, "update_fact", {"fact_id": 999, "state": "done"})
    assert res.is_error and "not_found" in res.content[0].text


async def test_handoff_requires_work_read(store):
    res = await call(store, Principal("p", frozenset({"memory:read"})), "get_handoff", {"project": "x"})
    assert res.is_error and "work:read" in res.content[0].text


async def test_permissions_matrix_and_allowed_tools(store):
    p = Principal("agent", RW | {"sensitive:read", "sensitive:write"})
    perms = payload(await call(store, p, "get_my_permissions", {}))
    assert perms["sensitive"] == {"read": True, "write": True, "edit": False}
    assert set(perms["allowed_tools"]) >= {
        "get_my_permissions", "query_facts", "resolve_entity", "get_evidence", "get_handoff",
        "list_changes", "report", "update_fact", "ack_sync_status",
    }
    assert "search_memory" not in perms["allowed_tools"]


async def test_transcript_and_conversation_tools(store):
    dev = store.ensure_source("desk", "device")
    from datetime import timedelta

    from locket_server.timeutil import utcnow
    now = utcnow()
    store.add_segment(dev, None, now - timedelta(minutes=2), now, "zh", "周三下午三点开会")
    mid = store.add_memory(dev, "conversation", "讨论了周三开会", created_at=now)
    only_work = Principal("w", frozenset({"work:read"}))
    assert (await call(store, only_work, "search_transcript", {"query": "周三"})).is_error
    only_tr = Principal("t", frozenset({"transcript:read"}))
    assert (await call(store, only_tr, "get_conversation", {"id": f"m:{mid}"})).is_error
    both = Principal("mt", frozenset({"memory:read", "transcript:read"}))
    tr = payload(await call(store, both, "search_transcript", {"query": "周三"}))
    assert tr["items"]
    conv = payload(await call(store, both, "get_conversation", {"id": f"m:{mid}"}))
    assert conv["memory"]["id"] == f"m:{mid}"


async def test_resolve_changes_delete_and_policy_piggyback(store):
    store.add_token("kiro", sorted(RW | {"delete:own"}), client="kiro", via="local")
    store.upsert_sync_config("kiro", sync_on_turn=False, sync_scheduled=False)
    kiro = Principal("kiro", RW | {"delete:own"})
    r = payload(await call(store, kiro, "report", {"items": [
        {"type": "progress", "statement": "完成了 MCP 精简", "entities": [{"name": "Locket", "kind": "project"}]}]}))
    assert r["organize"] == "pending"
    assert r["_locket_update"]["initial_sync_required"] is False
    organize(store, [{"type": "progress", "statement": "完成了 MCP 精简",
                      "entities": [{"name": "Locket", "kind": "project"}]}])
    q = payload(await call(store, kiro, "query_facts", {"entity": "Locket"}))
    assert "_locket_update" not in q
    fid = q["hits"][0]["id"]
    res = payload(await call(store, kiro, "resolve_entity", {"name": "Locket"}))
    assert res["resolution"]["status"] == "resolved"
    ch = payload(await call(store, kiro, "list_changes", {}))
    assert ch["changes"] and ch["next_cursor"].startswith("s:")
    tail = payload(await call(store, kiro, "list_changes", {"cursor": ch["next_cursor"]}))
    assert tail["changes"] == [] and tail["next_cursor"] == ch["next_cursor"]
    ho = payload(await call(store, kiro, "get_handoff", {"project": "Locket"}))
    assert ho["recent_progress"][0]["id"] == fid
    dl = payload(await call(store, kiro, "delete_fact", {"fact_id": fid}))
    assert dl["deleted"] == fid


async def test_recall_intent_scope_and_exact_phrase(store):
    agent = Principal("reader", RW)
    svc = ContextService(store, SH)
    with store._tx() as c:
        project = svc.repo.create_entity(c, kind="project", name="Alpha", now=svc._now())
        other = svc.repo.create_entity(c, kind="project", name="Beta", now=svc._now())
    items = [
        {"type": "decision", "statement": "按授权动态暴露工具", "entities": [{"id": project}],
         "topic_key": "requirement:工具"},
        {"type": "progress", "statement": "Agent 工具接入测试", "entities": [{"id": project}]},
        {"type": "decision", "statement": "另一个项目的工具", "entities": [{"id": other}]},
    ]
    svc.report(agent, items=items)
    organize(store, items)
    args = {"query": "我之前为什么要求限制智能体的工具权限？", "project": "Alpha", "limit": 1}
    result = payload(await call(store, agent, "recall", args))
    assert result["scope"]["intent"] == "decision"
    assert result["hits"][0]["statement"] == items[0]["statement"]
    assert result["hits"][0]["requirement_status"] == "review"
    assert result["hits"][0]["evidence_ids"]
    assert result["next_cursor"]
    more = payload(await call(store, agent, "recall", {**args, "cursor": result["next_cursor"]}))
    assert more["hits"][0]["statement"] == items[1]["statement"]
    assert not more["has_more"]
    overview = payload(await call(store, agent, "recall", {"project": "Alpha", "query": "现在做到哪了？"}))
    assert [r["statement"] for r in overview["hits"]] == [items[1]["statement"]]
    assert svc.metrics_summary(Principal("admin", RW | {"admin"}))["tools"]["recall"]["count"] == 3
    exact = payload(await call(store, agent, "recall", {"query": '"Agent 工具"', "entity_id": project}))
    assert [r["statement"] for r in exact["hits"]] == [items[1]["statement"]]
    miss = payload(await call(store, agent, "recall", {**args, "project": "Ghost"}))
    assert not miss["hits"] and "conversations" not in miss
    limited = Principal("restricted", RW, projects={str(project): "read"})
    limited_result = payload(await call(store, limited, "recall", {"query": "工具", "intent": "history"}))
    assert len(limited_result["hits"]) == 2 and "conversations" not in limited_result
    assert (await call(store, agent, "recall", {**args, "intent": "unknown"})).is_error
    writer = Principal("writer", frozenset({"work:write"}))
    assert (await call(store, writer, "recall", args)).is_error
    for p, allowed in [(writer, False), (limited, True), (agent, True)]:
        permissions = payload(await call(store, p, "get_my_permissions", {}))
        assert ("recall" in permissions["allowed_tools"]) == allowed


async def test_recall_conversation_preview_and_grounded_terms(store):
    agent = Principal("reader", RW)
    svc = ContextService(store, SH)
    original = "Windows 1.7.12 改用 pythonw 启动，解决窗口问题"
    report = svc.report(agent, text=original)
    organize(store, [{"type": "progress", "statement": "解决启动问题", "snippet": original,
                      "keywords": ["pythonw", "1.7.12", "invented", "not a term"]}])
    result = payload(await call(store, agent, "recall", {"query": "pythonw"}))
    fid = result["hits"][0]["id"]
    row = svc.repo.one("SELECT * FROM ctx_fact_search WHERE fact_id=?", (fid,))
    assert row["terms"].splitlines() == ["pythonw", "1.7.12"] and row["rules_hash"] and row["model_hash"]
    with store._tx() as c:
        svc.repo.update_statement(c, fid, "重新校对后的记录")
        c.execute("INSERT OR REPLACE INTO ctx_agent_conversations VALUES(?,?,?,?)",
                  (report["material_id"], "chat01", "项目讨论", "仅会话含有独特线索"))
    assert not svc.query_facts(agent, text="pythonw")["hits"]
    args = {"query": "独特线索", "intent": "conversation"}
    result = payload(await call(store, agent, "recall", args))
    assert result["conversations"][0]["topic"] == "chat01"
    assert original not in str(result)
    for category in ("work", "memory"):
        restricted = Principal("limited", frozenset({category + ":read"}))
        assert "独特线索" not in str(payload(await call(store, restricted, "recall", args)).get("conversations"))
