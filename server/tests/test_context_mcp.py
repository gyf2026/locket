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


async def test_user_inputs_attribution_isolation_pending_and_backfill(store):
    from datetime import timedelta
    from locket_server.timeutil import to_iso, utcnow

    agent = Principal("writer", RW)
    admin = Principal("boss", RW | {"admin", "sensitive:read", "sensitive:write"})
    svc = ContextService(store, SH)
    now = utcnow()
    with store._tx() as c:
        pid_a = svc.repo.create_entity(c, kind="project", name="Alpha", now=now, confirmed=True)
        pid_b = svc.repo.create_entity(c, kind="project", name="Beta", now=now, confirmed=True)
        pid_old = svc.repo.create_entity(c, kind="project", name="LegacyAlpha", now=now, confirmed=True)

    # 1. Explicit project on pending turn -> immediately searchable & in user_inputs review, not in handoff facts
    r_pending = payload(await call(store, agent, "report", {
        "report_kind": "conversation",
        "session_id": "s-alpha",
        "session_title": "Alpha 设计讨论",
        "project": "Alpha",
        "occurred_at": to_iso(now - timedelta(minutes=30)),
        "turn": {"source": "original", "user": "待整理阶段必须记住 TOKEN_PENDING_ONLY", "id": "t1"},
    }))
    assert r_pending["organize"] == "pending"

    # Unattributed private chat & Beta turn & conflicting project attribution & unresolved project
    await call(store, agent, "report", {
        "report_kind": "conversation",
        "session_id": "s-private",
        "session_title": "私聊",
        "occurred_at": to_iso(now - timedelta(minutes=25)),
        "turn": {"source": "original", "user": "私聊内容 PRIVATE_CHAT_SECRET", "id": "p1"},
    })
    await call(store, agent, "report", {
        "report_kind": "conversation",
        "session_id": "s-beta",
        "session_title": "Beta",
        "project": "Beta",
        "occurred_at": to_iso(now - timedelta(minutes=20)),
        "turn": {"source": "original", "user": "Beta 专属 BETA_ONLY_RULE", "id": "b1"},
    })
    conflict_res = payload(await call(store, agent, "report", {
        "report_kind": "conversation",
        "session_id": "s-conf",
        "session_title": "Conflict",
        "project": "Alpha",
        "items": [{"type": "decision", "statement": "冲突项", "entities": [{"id": pid_b}]}],
        "turn": {"source": "original", "user": "冲突项目输入 CONFLICT_TURN_WORD", "id": "c1"},
    }))
    assert any(w["code"] == "project_attribution_conflict" for w in conflict_res.get("warnings", []))
    unresolved_res = payload(await call(store, agent, "report", {
        "report_kind": "conversation",
        "session_id": "s-ghost",
        "session_title": "Ghost",
        "project": "NoSuchProject",
        "turn": {"source": "original", "user": "未命中项目输入 GHOST_TURN_WORD", "id": "g1"},
    }))
    assert any(w["code"] == "project_unresolved" for w in unresolved_res.get("warnings", []))

    # Mixed sensitive & missing-category materials
    await call(store, admin, "report", {
        "report_kind": "conversation",
        "session_id": "s-sens",
        "session_title": "敏感讨论",
        "project": "Alpha",
        "sensitivity": "sensitive",
        "occurred_at": to_iso(now - timedelta(minutes=15)),
        "turn": {"source": "original", "user": "Alpha 敏感规则 MIXED_SENSITIVE_KEY", "id": "s1"},
    })
    await call(store, agent, "report", {
        "report_kind": "conversation",
        "session_id": "s-mixcat",
        "session_title": "混合类别",
        "project": "Alpha",
        "occurred_at": to_iso(now - timedelta(minutes=12)),
        "items": [{"type": "todo", "statement": "发版前检查清单", "entities": [{"id": pid_a}]}],
        "turn": {"source": "original", "user": "Alpha 混合待办 MIXED_COMMITMENT_KEY", "id": "m1"},
    })

    # Pending input is immediately visible in Alpha for authorized reader, isolated from Beta/private/conflict/sensitive
    res_a = payload(await call(store, agent, "recall", {"project": "Alpha", "mode": "user_inputs"}))
    assert [u["text"] for u in res_a["user_inputs"]] == [
        "待整理阶段必须记住 TOKEN_PENDING_ONLY",
        "Alpha 混合待办 MIXED_COMMITMENT_KEY",
    ]
    assert res_a["user_inputs"][0]["organize_state"] == "pending"
    assert res_a["coverage"]["includes_user_inputs"] is True
    assert res_a["alignment_guidance"]["stage"] == "summarize_and_confirm"
    assert res_a["alignment_guidance"]["confirm_now"] is True
    handoff_a = payload(await call(store, agent, "get_handoff", {"project": "Alpha"}))
    assert "TOKEN_PENDING_ONLY" not in str(handoff_a)

    # Without commitments:read, mixed commitment+memory turn must not leak
    no_commit = Principal("no_commit", frozenset({"work:read", "memory:read"}))
    res_nc = payload(await call(store, no_commit, "recall", {"project": "Alpha", "mode": "user_inputs"}))
    assert [u["text"] for u in res_nc["user_inputs"]] == ["待整理阶段必须记住 TOKEN_PENDING_ONLY"]
    assert not payload(await call(store, agent, "recall", {"project": "Alpha", "query": "MIXED_SENSITIVE_KEY"})).get("user_inputs")
    assert not payload(await call(store, agent, "recall", {"project": "Alpha", "query": "BETA_ONLY_RULE"})).get("user_inputs")
    assert not payload(await call(store, agent, "recall", {"project": "Alpha", "query": "PRIVATE_CHAT_SECRET"})).get("user_inputs")
    assert not payload(await call(store, agent, "recall", {"project": "Alpha", "query": "CONFLICT_TURN_WORD"})).get("user_inputs")

    # work:read only & project-limited principal get structured fallback + user_inputs_unavailable
    work_only = Principal("work_only", frozenset({"work:read"}))
    limited = Principal("limited", RW, projects={str(pid_a): "read"})
    for p in (work_only, limited):
        fb = payload(await call(store, p, "recall", {"project": "Alpha", "mode": "user_inputs"}))
        assert fb["user_inputs"] == []
        assert fb["coverage"]["includes_user_inputs"] is False
        assert any(g["type"] == "user_inputs_unavailable" for g in fb["gaps"])

    # Project merge preserves attribution under keep project
    await call(store, agent, "report", {
        "report_kind": "conversation",
        "session_id": "s-legacy",
        "session_title": "Legacy",
        "project": "LegacyAlpha",
        "occurred_at": to_iso(now - timedelta(minutes=5)),
        "turn": {"source": "original", "user": "合并前旧项目原话 MERGED_PROJECT_INPUT", "id": "leg1"},
    })
    with store._tx() as c:
        svc.repo.merge_entities(c, pid_a, pid_old, now)
    after_merge = payload(await call(store, agent, "recall", {"project": "Alpha", "mode": "user_inputs"}))
    assert any("MERGED_PROJECT_INPUT" in u["text"] for u in after_merge["user_inputs"])

    # Legacy materials without ctx_user_inputs row get backfilled automatically on query
    with store._tx() as c:
        c.execute("DELETE FROM ctx_user_inputs WHERE material_id = ?", (r_pending["material_id"],))
        c.execute("DELETE FROM ctx_state WHERE key = 'user_inputs_backfilled_id'")
    backfilled = payload(await call(store, agent, "recall", {"project": "Alpha", "query": "TOKEN_PENDING_ONLY"}))
    assert backfilled["user_inputs"][0]["material_id"] == r_pending["material_id"]


async def test_lc_archive_missed_by_organizer_and_semantic_recall(store):
    from locket_server.timeutil import to_iso, utcnow

    class FakeEmbedder:
        name = "fake-bge"

        def embed(self, texts):
            out = []
            for text in texts:
                if any(k in text for k in ("LC_ARCHIVE", "文件名前缀", "文件命名规则", "敏感文件命名")):
                    out.append([1.0, 0.0])
                else:
                    out.append([0.0, 1.0])
            return out

    agent = Principal("writer", RW)
    admin = Principal("admin", RW | {"sensitive:write", "sensitive:read"})
    now = utcnow()
    svc = ContextService(store, SH)
    with store._tx() as c:
        pid = svc.repo.create_entity(c, kind="project", name="Exporter", now=now, confirmed=True)

    svc.report(
        agent,
        report_kind="conversation",
        session_id="s-exp",
        session_title="导出命名",
        project="Exporter",
        occurred_at=to_iso(now),
        turn={"source": "original", "user": "不要再自动添加文件名前缀 LC_ARCHIVE", "id": "exp-1"},
    )
    svc.report(
        admin,
        report_kind="conversation",
        session_id="s-exp-sens",
        session_title="敏感命名",
        project="Exporter",
        sensitivity="sensitive",
        occurred_at=to_iso(now),
        turn={"source": "original", "user": "敏感文件命名规则仅限本人", "id": "exp-s1"},
    )
    organize(store, [{"type": "progress", "statement": "已调整导出设置", "entities": [{"id": pid}]}])

    # Attach embedder on the live MemoryService context used by MCP
    service = MemoryService(store, SH)
    service.context.embedder = FakeEmbedder()
    mcp = build_mcp(service, store.verify_token, agent)
    async with Client(mcp) as client:
        # 1. Literal match finds original user input without material_id and without alignment_guidance
        lit = payload(await client.call_tool("recall", {"project": "Exporter", "query": "LC_ARCHIVE"}))
        assert lit["user_inputs"][0]["text"] == "不要再自动添加文件名前缀 LC_ARCHIVE"
        assert "alignment_guidance" not in lit

        # 2. Semantic match finds paraphrase "文件命名规则" and never leaks sensitive turn
        sem = payload(await client.call_tool("recall", {"project": "Exporter", "query": "文件命名规则"}))
        assert [u["text"] for u in sem["user_inputs"]] == ["不要再自动添加文件名前缀 LC_ARCHIVE"]

        # 3. Full project review finds it without keywords
        full = payload(await client.call_tool("recall", {"project": "Exporter", "mode": "user_inputs"}))
        assert [u["text"] for u in full["user_inputs"]] == ["不要再自动添加文件名前缀 LC_ARCHIVE"]


async def test_handoff_chronological_requirements_and_negation_preserved(store):
    from datetime import timedelta
    from locket_server.timeutil import to_iso, utcnow

    agent = Principal("kiro", RW)
    svc = ContextService(store, SH)
    now = utcnow()
    with store._tx() as c:
        pid = svc.repo.create_entity(c, kind="project", name="ConsoleApp", now=now, confirmed=True)

    # 11 historical requirements; rule0 is older and initially pushed to page 2
    for i in range(11):
        at = to_iso(now - timedelta(days=20 - i))
        item = {
            "type": "decision", "topic_key": f"requirement:rule{i}",
            "statement": f"规则 {i} 默认允许自动备份", "event_at": at, "entities": [{"id": pid}],
        }
        svc.report(agent, items=[item])
        organize(store, [item])

    # Newer explicit correction with negation ("不要启用自动备份") supersedes rule0 and moves it to top of page 1
    fix_at = to_iso(now - timedelta(minutes=2))
    fix_item = {
        "type": "decision", "topic_key": "requirement:rule0",
        "statement": "不要启用自动备份", "event_at": fix_at, "entities": [{"id": pid}],
    }
    svc.report(
        agent,
        report_kind="conversation",
        session_id="s-fix",
        session_title="规则调整",
        project="ConsoleApp",
        occurred_at=fix_at,
        items=[fix_item],
        turn={"source": "original", "user": "不要启用自动备份，明白了吗？", "reply": "已关闭自动备份", "id": "fix-1"},
    )
    organize(store, [fix_item])
    ho = payload(await call(store, agent, "get_handoff", {"project": "ConsoleApp"}))
    top = ho["requirements"][0]
    assert top["topic_key"] == "requirement:rule0"
    assert top["statement"] == "不要启用自动备份"
    assert "规则 0 默认允许自动备份" not in str(ho["requirements"])
    page2 = payload(await call(store, agent, "get_handoff", {"project": "ConsoleApp", "requirement_offset": 10}))
    assert len(ho["requirements"]) + len(page2["requirements"]) == 11
    # Routine single lookup does not attach confirmation prompts
    single = payload(await call(store, agent, "recall", {"project": "ConsoleApp", "query": "自动备份"}))
    assert "alignment_guidance" not in single
    assert any(u["text"] == "不要启用自动备份，明白了吗？" and u.get("reply") == "已关闭自动备份" for u in single["user_inputs"])

    # Same-timestamp highly similar opposite-polarity requirements must NOT fuzzy-merge; exact duplicate DOES merge
    same_ts = to_iso(now - timedelta(minutes=1))
    opp_a = {"type": "decision", "topic_key": "requirement:backupmode", "statement": "启用自动备份",
             "event_at": same_ts, "entities": [{"id": pid}]}
    opp_b = {"type": "decision", "topic_key": "requirement:backupmode", "statement": "不要启用自动备份",
             "event_at": same_ts, "entities": [{"id": pid}]}
    dup_b = {"type": "decision", "topic_key": "requirement:backupmode", "statement": "不要启用自动备份",
             "event_at": same_ts, "entities": [{"id": pid}]}
    for idx, entry in enumerate((opp_a, opp_b)):
        svc.report(agent, report_kind="conversation", session_id=f"s-opp-{idx}", session_title="冲突测试",
                   project="ConsoleApp", occurred_at=same_ts, items=[entry],
                   turn={"source": "original", "user": entry["statement"], "id": f"opp-{idx}"})
        organize(store, [entry])
    svc.report(agent, report_kind="conversation", session_id="s-opp-dup", session_title="重复测试",
               project="ConsoleApp", occurred_at=same_ts, items=[dup_b],
               turn={"source": "original", "user": "不要启用自动备份（重复）", "id": "opp-dup"})
    organize(store, [dup_b])
    ho_opp = payload(await call(store, agent, "get_handoff", {"project": "ConsoleApp"}))
    backup_stmts = [r["statement"] for r in ho_opp["requirements"] if r["topic_key"] == "requirement:backupmode"]
    assert backup_stmts == ["不要启用自动备份", "启用自动备份"]


async def test_user_inputs_pagination_dedup_and_cursor_revocation(store):
    from datetime import timedelta
    from locket_server.timeutil import to_iso, utcnow

    store.add_token("reader", sorted(RW), client="kiro", via="local")
    svc = ContextService(store, SH)
    now = utcnow()
    with store._tx() as c:
        svc.repo.create_entity(c, kind="project", name="PaginateProj", now=now, confirmed=True)

    p_reader = store.verify_token(store.add_token("pager", sorted(RW), client="codex", via="local"))
    assert p_reader is not None
    turns = [
        ("structured", "第一条要求：保持兼容", "t1", 50, "收到兼容要求"),
        ("original", "第一条要求：保持兼容", "t2", 40, "再次确认兼容"),
        ("original", "继续", "t3", 30, "编译失败"),
        ("original", "继续", "t4", 20, "修复后通过"),
    ]
    for src, text, tid, mins, reply in turns:
        svc.report(
            p_reader,
            report_kind="conversation",
            session_id="s-page",
            session_title="分页对齐",
            project="PaginateProj",
            occurred_at=to_iso(now - timedelta(minutes=mins)),
            turn={"source": src, "user": text, "reply": reply, "id": tid},
        )

    p1 = payload(await call(store, p_reader, "recall", {"project": "PaginateProj", "mode": "user_inputs", "limit": 2}))
    assert p1["has_more"] is True and p1["next_cursor"]
    assert p1["alignment_guidance"]["stage"] == "continue_reading"
    assert p1["alignment_guidance"]["confirm_now"] is False
    assert any(g["type"] == "incomplete_review" for g in p1["gaps"])
    # mode="user_inputs" returns each chronological turn unmerged so distinct replies are never lost
    assert [(u["input_source"], u["text"], u["reply"]) for u in p1["user_inputs"]] == [
        ("structured", "第一条要求：保持兼容", "收到兼容要求"),
        ("original", "第一条要求：保持兼容", "再次确认兼容"),
    ]

    p2 = payload(await call(store, p_reader, "recall", {
        "project": "PaginateProj", "mode": "user_inputs", "limit": 2, "cursor": p1["next_cursor"],
    }))
    assert p2["has_more"] is False and p2["next_cursor"] is None
    assert p2["alignment_guidance"]["stage"] == "summarize_and_confirm"
    assert p2["alignment_guidance"]["confirm_now"] is True
    assert [(u["text"], u["reply"]) for u in p2["user_inputs"]] == [
        ("继续", "编译失败"),
        ("继续", "修复后通过"),
    ]

    # mode="default" search still deduplicates identical turns and prefers original
    default_search = payload(await call(store, p_reader, "recall", {"project": "PaginateProj", "query": "第一条要求"}))
    assert len(default_search["user_inputs"]) == 1
    assert default_search["user_inputs"][0]["input_source"] == "original"
    assert len(default_search["user_inputs"][0]["occurrences"]) == 2

    # Revoking memory:read invalidates the old cursor
    revoked = Principal("pager", frozenset({"work:read"}), token_id=p_reader.token_id, revision=p_reader.revision + 1)
    bad = await call(store, revoked, "recall", {
        "project": "PaginateProj", "mode": "user_inputs", "limit": 2, "cursor": p1["next_cursor"],
    })
    assert bad.is_error and "cursor_invalid" in bad.content[0].text


async def test_acceptance_fixes_conflict_dedup_case_time_volume_and_empty(tmp_path):
    from contextlib import closing
    from datetime import timedelta
    from locket_server.timeutil import to_iso, utcnow

    db = tmp_path / "accept.sqlite3"
    audio = tmp_path / "audio"
    now = utcnow()
    agent = Principal("writer", RW)
    owner = Principal("console", RW | {"owner"})
    work_only = Principal("work_only", frozenset({"work:read"}))

    with closing(Store(db, audio)) as s:
        svc = ContextService(s, SH)
        with s._tx() as c:
            pid_a = svc.repo.create_entity(c, kind="project", name="Alpha", now=now, confirmed=True)
            pid_b = svc.repo.create_entity(c, kind="project", name="Beta", now=now, confirmed=True)
            pid_empty = svc.repo.create_entity(c, kind="project", name="EmptyProj", now=now, confirmed=True)
            pid_scale = svc.repo.create_entity(c, kind="project", name="ScaleProj", now=now, confirmed=True)

        # P0-1: explicit Alpha + items pointing to Beta -> stays isolated even after backfill, organize, and reopen
        conf = payload(await call(s, agent, "report", {
            "report_kind": "conversation",
            "session_id": "s-p01",
            "session_title": "归属冲突",
            "project": "Alpha",
            "occurred_at": to_iso(now - timedelta(minutes=40)),
            "items": [{"type": "decision", "statement": "误指 Beta 条目", "entities": [{"kind": "project", "id": pid_b}]}],
            "turn": {"source": "original", "user": "Alpha 冲突原话 P01_CONFLICT_TEXT", "id": "p01-1"},
        }))
        assert any(w["code"] == "project_attribution_conflict" for w in conf.get("warnings", []))
        # Force backfill check & organize under Beta
        assert "P01_CONFLICT_TEXT" not in str(payload(await call(s, agent, "recall", {"project": "Beta", "mode": "user_inputs"})))
        organize(s, [{"type": "decision", "statement": "误指 Beta 条目", "entities": [{"kind": "project", "id": pid_b}]}])
        assert "P01_CONFLICT_TEXT" not in str(payload(await call(s, agent, "recall", {"project": "Beta", "mode": "user_inputs"})))
        assert "P01_CONFLICT_TEXT" not in str(payload(await call(s, agent, "recall", {"project": "Alpha", "mode": "user_inputs"})))

    with closing(Store(db, audio)) as reopened:
        assert "P01_CONFLICT_TEXT" not in str(payload(await call(reopened, agent, "recall", {"project": "Beta", "mode": "user_inputs"})))
        assert "P01_CONFLICT_TEXT" not in str(payload(await call(reopened, agent, "recall", {"project": "Alpha", "mode": "user_inputs"})))

        # Legacy unindexed conflict material must also stay isolated after sync_user_inputs
        svc = ContextService(reopened, SH)
        same_ts = to_iso(now - timedelta(minutes=35))
        # P0-2: same content/time/session without turn.id reported to Alpha then Beta -> distinct records; same project retries dedup
        r_a1 = payload(await call(reopened, agent, "report", {
            "report_kind": "conversation",
            "session_id": "s-shared",
            "session_title": "共享会话",
            "project": "Alpha",
            "occurred_at": same_ts,
            "turn": {"source": "original", "user": "通用基线要求 P02_SHARED_TEXT"},
        }))
        r_b1 = payload(await call(reopened, agent, "report", {
            "report_kind": "conversation",
            "session_id": "s-shared",
            "session_title": "共享会话",
            "project": "Beta",
            "occurred_at": same_ts,
            "turn": {"source": "original", "user": "通用基线要求 P02_SHARED_TEXT"},
        }))
        r_a_retry = payload(await call(reopened, agent, "report", {
            "report_kind": "conversation",
            "session_id": "s-shared",
            "session_title": "共享会话",
            "entity_id": pid_a,
            "occurred_at": same_ts,
            "turn": {"source": "original", "user": "通用基线要求 P02_SHARED_TEXT"},
        }))
        assert r_a1["duplicate"] is False and r_b1["duplicate"] is False
        assert r_a1["material_id"] != r_b1["material_id"]
        assert r_a_retry["duplicate"] is True and r_a_retry["material_id"] == r_a1["material_id"]
        assert any("P02_SHARED_TEXT" in u["text"] for u in payload(await call(reopened, agent, "recall", {"project": "Alpha", "mode": "user_inputs"}))["user_inputs"])
        assert any("P02_SHARED_TEXT" in u["text"] for u in payload(await call(reopened, agent, "recall", {"project": "Beta", "mode": "user_inputs"}))["user_inputs"])

        # P0-3: case/punctuation variants ("Foo" vs "FOO") are never merged away regardless of page size
        for offset_m, text in ((30, "环境变量名用 Foo"), (29, "环境变量名用 FOO")):
            payload(await call(reopened, agent, "report", {
                "report_kind": "conversation",
                "session_id": "s-case",
                "session_title": "大小写",
                "project": "Alpha",
                "occurred_at": to_iso(now - timedelta(minutes=offset_m)),
                "turn": {"source": "original", "user": text, "id": f"case-{offset_m}"},
            }))
        all_alpha = payload(await call(reopened, agent, "recall", {"project": "Alpha", "mode": "user_inputs", "limit": 20}))
        texts_alpha = [u["text"] for u in all_alpha["user_inputs"]]
        assert "环境变量名用 Foo" in texts_alpha and "环境变量名用 FOO" in texts_alpha
        p_case1 = payload(await call(reopened, agent, "recall", {"project": "Alpha", "query": "环境变量名", "mode": "user_inputs", "limit": 1}))
        p_case2 = payload(await call(reopened, agent, "recall", {"project": "Alpha", "query": "环境变量名", "mode": "user_inputs", "limit": 1, "cursor": p_case1["next_cursor"]}))
        assert [p_case1["user_inputs"][0]["text"], p_case2["user_inputs"][0]["text"]] == ["环境变量名用 Foo", "环境变量名用 FOO"]

        # P0-4 & P0-5: explicit-time requirements supersede older ones, undated backfills never override or crowd them out
        for i in range(11):
            at = to_iso(now - timedelta(days=20 - i))
            it = {
                "type": "decision", "topic_key": f"requirement:r{i}",
                "statement": f"原始条款 {i}", "event_at": at, "entities": [{"id": pid_scale}],
            }
            svc.report(agent, items=[it])
            organize(reopened, [it])

        # Undated backfill on r1 must NOT supersede or outrank explicit requirement:r1
        payload(await call(reopened, agent, "report", {
            "report_kind": "conversation",
            "session_id": "s-undated",
            "session_title": "补报无时间",
            "project": "ScaleProj",
            "items": [{"type": "decision", "topic_key": "requirement:r1", "statement": "没有提供发生时间的旧补充 P04_NO_TIME", "entities": [{"id": pid_scale}]}],
            "turn": {"source": "original", "user": "没有提供发生时间的旧补充 P04_NO_TIME", "id": "p04-notime"},
        }))
        organize(reopened, [{
            "type": "decision", "topic_key": "requirement:r1",
            "statement": "没有提供发生时间的旧补充 P04_NO_TIME", "entities": [{"id": pid_scale}],
        }])
        ho_notime = payload(await call(reopened, agent, "get_handoff", {"project": "ScaleProj"}))
        assert [r["statement"] for r in ho_notime["requirements"] if r["topic_key"] == "requirement:r1"] == ["原始条款 1"]

        # P0-5: explicit correction on oldest r0 followed by 55 unrelated pending turns stays at top of page 1
        fix_at = to_iso(now - timedelta(minutes=15))
        fix_it = {
            "type": "decision", "topic_key": "requirement:r0",
            "statement": "r0 最新明确纠正 P05_EXPLICIT_FIX", "event_at": fix_at, "entities": [{"id": pid_scale}],
        }
        payload(await call(reopened, agent, "report", {
            "report_kind": "conversation",
            "session_id": "s-r0-fix",
            "session_title": "修正 r0",
            "project": "ScaleProj",
            "occurred_at": fix_at,
            "items": [fix_it],
            "turn": {"source": "original", "user": "r0 明确最新纠正 P05_EXPLICIT_FIX", "id": "p05-fix"},
        }))
        organize(reopened, [fix_it])
        for j in range(55):
            svc.report(
                agent,
                report_kind="conversation",
                session_id="s-noise",
                session_title="大量无关输入",
                project="ScaleProj",
                occurred_at=to_iso(now - timedelta(minutes=10) + timedelta(seconds=j)),
                turn={"source": "original", "user": f"无关闲聊第 {j} 条", "id": f"noise-{j}"},
            )
        ho_flood = payload(await call(reopened, agent, "get_handoff", {"project": "ScaleProj"}))
        assert ho_flood["requirements"][0]["topic_key"] == "requirement:r0"
        assert ho_flood["requirements"][0]["statement"] == "r0 最新明确纠正 P05_EXPLICIT_FIX"
        # All 55 unrelated inputs + explicit turn remain readable chronologically via recall(mode='user_inputs')
        ui_p1 = payload(await call(reopened, agent, "recall", {"project": "ScaleProj", "mode": "user_inputs", "limit": 20}))
        assert ui_p1["has_more"] is True and ui_p1["alignment_guidance"]["stage"] == "continue_reading"

        # P1-1: empty project / empty filtered / fallback empty must NOT set confirm_now=True
        assert pid_empty
        empty_res = payload(await call(reopened, agent, "recall", {"project": "EmptyProj", "mode": "user_inputs"}))
        assert empty_res["alignment_guidance"]["stage"] == "no_history"
        assert empty_res["alignment_guidance"]["confirm_now"] is False

        filtered_empty = payload(await call(reopened, agent, "recall", {
            "project": "Alpha", "mode": "user_inputs", "query": "ABSOLUTELY_NON_EXISTENT_999",
        }))
        assert filtered_empty["alignment_guidance"]["stage"] == "no_history"
        assert filtered_empty["alignment_guidance"]["confirm_now"] is False

        work_empty = payload(await call(reopened, work_only, "recall", {"project": "EmptyProj", "mode": "user_inputs"}))
        assert work_empty["alignment_guidance"]["stage"] == "no_history"
        assert work_empty["alignment_guidance"]["confirm_now"] is False
        assert any(g["type"] == "user_inputs_unavailable" for g in work_empty["gaps"])

        default_empty = payload(await call(reopened, agent, "recall", {"project": "EmptyProj", "query": "任何词"}))
        assert "alignment_guidance" not in default_empty


async def test_handoff_explicit_requirements_not_crowded_by_undated_or_notes(store):
    from datetime import timedelta
    from locket_server.timeutil import to_iso, utcnow

    agent = Principal("kiro", RW)
    svc = ContextService(store, SH)
    now = utcnow()
    with store._tx() as c:
        pid = svc.repo.create_entity(c, kind="project", name="CrowdingProj", now=now, confirmed=True)

    # 11 explicit requirements; r0 is updated to newest
    for i in range(11):
        at = to_iso(now - timedelta(days=20 - i))
        it = {
            "type": "decision", "topic_key": f"requirement:r{i}",
            "statement": f"基线条款 {i}", "event_at": at, "entities": [{"id": pid}],
        }
        svc.report(agent, items=[it])
        organize(store, [it])

    exp_at = to_iso(now - timedelta(minutes=30))
    exp_it = {
        "type": "decision", "topic_key": "requirement:r0",
        "statement": "明确新要求：导出保留原名", "event_at": exp_at, "entities": [{"id": pid}],
    }
    svc.report(
        agent,
        report_kind="conversation",
        session_id="s-r0-explicit",
        session_title="明确纠正",
        project="CrowdingProj",
        occurred_at=exp_at,
        items=[exp_it],
        turn={"source": "original", "user": "明确新要求：导出保留原名", "id": "r0-exp-1"},
    )
    organize(store, [exp_it])

    # 31 undated backfills on requirement:r0 must NOT supersede or outrank explicit requirement:r0
    for k in range(1, 32):
        bf_it = {
            "type": "decision", "topic_key": "requirement:r0",
            "statement": f"历史补报无时间说法 {k}", "entities": [{"id": pid}],
        }
        svc.report(
            agent,
            report_kind="conversation",
            session_id=f"s-backfill-{k}",
            session_title=f"补报 {k}",
            project="CrowdingProj",
            items=[bf_it],
            turn={"source": "original", "user": f"历史补报无时间说法 {k}", "id": f"bf-{k}"},
        )
        organize(store, [bf_it])
    ho_bf = payload(await call(store, agent, "get_handoff", {"project": "CrowdingProj"}))
    assert ho_bf["requirements"][0]["statement"] == "明确新要求：导出保留原名"

    # 35 non-requirement notes/suggestions with newer timestamps must NOT crowd out requirements
    for m in range(35):
        note_at = to_iso(now - timedelta(minutes=25) + timedelta(seconds=m))
        note_it = {
            "type": "note", "topic_key": f"suggestion:s{m}",
            "statement": f"Agent 建议方案 {m}", "event_at": note_at, "entities": [{"id": pid}],
        }
        svc.report(agent, items=[note_it])
        organize(store, [note_it])
    ho_notes = payload(await call(store, agent, "get_handoff", {"project": "CrowdingProj"}))
    assert ho_notes["requirements"][0]["statement"] == "明确新要求：导出保留原名"


async def test_client_limited_compressed_and_session_turns_indexed_chronologically(store):
    from datetime import timedelta
    from locket_server.timeutil import to_iso, utcnow

    agent = Principal("limited_client", RW)
    svc = ContextService(store, SH)
    now = utcnow()
    with store._tx() as c:
        svc.repo.create_entity(c, kind="project", name="LimitedProj", now=now, confirmed=True)

    # Client cannot read verbatim history; submits compressed/session digests with optional reply
    svc.report(
        agent,
        report_kind="conversation",
        session_id="s-lim",
        session_title="受限端接续",
        project="LimitedProj",
        occurred_at=to_iso(now - timedelta(minutes=10)),
        turn={"source": "compressed", "summary": "用户要求导出保留原文件名并跳过归档", "reply": "已完成规则调整", "id": "lim-1"},
    )
    svc.report(
        agent,
        report_kind="conversation",
        session_id="s-lim",
        session_title="受限端接续",
        project="LimitedProj",
        occurred_at=to_iso(now - timedelta(minutes=5)),
        turn={"source": "session", "summary": "用户要求补充 Windows 实机回归", "reply": "待执行", "id": "lim-2"},
    )
    svc.report(
        agent,
        report_kind="conversation",
        session_id="s-lim",
        session_title="受限端接续",
        project="LimitedProj",
        occurred_at=to_iso(now - timedelta(minutes=1)),
        turn={"source": "original", "user": "用户要求导出保留原文件名并跳过归档", "reply": "已二次确认", "id": "lim-3"},
    )
    res = payload(await call(store, agent, "recall", {"project": "LimitedProj", "mode": "user_inputs"}))
    entries = res["user_inputs"]
    assert [(e["input_source"], e["text"], e.get("reply")) for e in entries] == [
        ("compressed", "用户要求导出保留原文件名并跳过归档", "已完成规则调整"),
        ("session", "用户要求补充 Windows 实机回归", "待执行"),
        ("original", "用户要求导出保留原文件名并跳过归档", "已二次确认"),
    ]
    assert res["alignment_guidance"]["stage"] == "summarize_and_confirm"
    assert res["alignment_guidance"]["confirm_now"] is True


async def test_top_level_project_turn_propagates_to_single_and_batch_organization(store):
    from datetime import timedelta
    from locket_server.timeutil import to_iso, utcnow

    owner = Principal("console", RW | {"owner"})
    agent = Principal("kiro", RW)
    svc = ContextService(store, SH)
    now = utcnow()
    with store._tx() as c:
        pid = svc.repo.create_entity(c, kind="project", name="Cedar", now=now, confirmed=True)
        oak_id = svc.repo.create_entity(c, kind="project", name="Oak", now=now, confirmed=True)

    # 1. Single-material organization: top-level project="Cedar" + turn without items
    svc.report(
        agent,
        project="Cedar",
        report_kind="conversation",
        session_id="abc",
        session_title="设置调整",
        occurred_at=to_iso(now - timedelta(minutes=30)),
        turn={"source": "original", "user": "离线时不要自动备份", "reply": "收到", "id": "cedar-1"},
    )
    single_prompts: list[str] = []

    class CapturingSingleChat:
        def chat(self, messages, tools=None):  # noqa: ANN001
            single_prompts.append(str(messages[-1]["content"]))
            return ChatReply(json.dumps({
                "items": [{
                    "type": "decision",
                    "topic_key": "requirement:backup",
                    "statement": "离线时不要自动备份",
                    "snippet": "离线时不要自动备份",
                    "entities": [],
                    "confidence": 0.95,
                    "evidence_kind": "direct",
                }],
            }, ensure_ascii=False))

        def describe(self) -> str:
            return "capture-single"

    ContextOrganizer(ContextService(store, SH), CapturingSingleChat()).run_once()
    assert single_prompts and "Cedar" in single_prompts[0]

    ui_single = payload(await call(store, agent, "recall", {"project": "Cedar", "mode": "user_inputs"}))
    assert [(u["text"], u.get("reply")) for u in ui_single["user_inputs"]] == [("离线时不要自动备份", "收到")]
    ho_mcp = payload(await call(store, agent, "get_handoff", {"project": "Cedar"}))
    assert [r["statement"] for r in ho_mcp["requirements"]] == ["离线时不要自动备份"]
    ho_web = svc.get_handoff(owner, project="Cedar")
    assert [r["statement"] for r in ho_web["requirements"]] == ["离线时不要自动备份"]
    rec_q = payload(await call(store, agent, "recall", {"project": "Cedar", "query": "自动备份"}))
    assert [h["statement"] for h in rec_q["hits"]] == ["离线时不要自动备份"]
    qf = payload(await call(store, agent, "query_facts", {"entity": "Cedar", "text": "自动备份"}))
    assert [h["statement"] for h in qf["hits"]] == ["离线时不要自动备份"]

    # 2. Batch organization: 2 pending turns with top-level entity_id and entities=[]
    r1 = payload(await call(store, agent, "report", {
        "entity_id": pid,
        "report_kind": "conversation",
        "session_id": "cedar-batch",
        "session_title": "批量整理",
        "occurred_at": to_iso(now - timedelta(minutes=20)),
        "turn": {"source": "original", "user": "导出保持原始路径", "reply": "好的", "id": "cb-1"},
    }))
    r2 = payload(await call(store, agent, "report", {
        "entity_id": pid,
        "report_kind": "conversation",
        "session_id": "cedar-batch",
        "session_title": "批量整理",
        "occurred_at": to_iso(now - timedelta(minutes=10)),
        "turn": {"source": "original", "user": "已完成备份接口适配", "reply": "待实测", "id": "cb-2"},
    }))
    m1, m2 = r1["material_id"], r2["material_id"]
    batch_payloads: list[str] = []

    class CapturingBatchChat:
        def chat(self, messages, tools=None):  # noqa: ANN001
            batch_payloads.append(str(messages[-1]["content"]))
            return ChatReply(json.dumps({
                "results": [
                    {
                        "material_id": m1,
                        "items": [{
                            "type": "decision",
                            "topic_key": "requirement:export",
                            "statement": "导出保持原始路径",
                            "snippet": "导出保持原始路径",
                            "entities": [],
                            "confidence": 0.95,
                            "evidence_kind": "direct",
                        }],
                    },
                    {
                        "material_id": m2,
                        "items": [
                            {
                                "type": "progress",
                                "topic_key": "progress:backup",
                                "statement": "已完成备份接口适配",
                                "snippet": "已完成备份接口适配",
                                "entities": [],
                                "confidence": 0.95,
                                "evidence_kind": "direct",
                            },
                            {
                                "type": "note",
                                "statement": "已完成备份接口适配（个人备忘）",
                                "snippet": "已完成备份接口适配",
                                "entities": [],
                            },
                        ],
                    },
                ],
            }, ensure_ascii=False))

        def describe(self) -> str:
            return "capture-batch"

    ContextOrganizer(ContextService(store, SH), CapturingBatchChat()).run_once(limit=10)
    assert batch_payloads and f'"id": {pid}' in batch_payloads[0] and '"name": "Cedar"' in batch_payloads[0]

    ho_batch = payload(await call(store, agent, "get_handoff", {"entity_id": pid}))
    assert {"导出保持原始路径", "离线时不要自动备份"} <= {r["statement"] for r in ho_batch["requirements"]}
    assert [p["statement"] for p in ho_batch["recent_progress"]] == ["已完成备份接口适配"]
    all_cedar = payload(await call(store, agent, "query_facts", {"entity_id": pid}))
    assert all(h["statement"] != "已完成备份接口适配（个人备忘）" for h in all_cedar["hits"])

    # 3. Attribution conflict must NOT bind Cedar during organization
    conf = payload(await call(store, agent, "report", {
        "project": "Cedar",
        "report_kind": "conversation",
        "session_id": "cedar-conflict",
        "session_title": "冲突隔离",
        "occurred_at": to_iso(now - timedelta(minutes=5)),
        "items": [{"type": "decision", "topic_key": "requirement:conf", "statement": "Oak 冲突条款", "entities": [{"kind": "project", "id": oak_id}]}],
        "turn": {"source": "original", "user": "Oak 冲突原话", "id": "conf-1"},
    }))
    assert any(w["code"] == "project_attribution_conflict" for w in conf.get("warnings", []))
    organize(store, [{
        "type": "decision", "topic_key": "requirement:conf", "statement": "Oak 冲突条款",
        "snippet": "Oak 冲突原话", "entities": [],
    }])
    ho_after_conf = payload(await call(store, agent, "get_handoff", {"project": "Cedar"}))
    assert all(r["statement"] != "Oak 冲突条款" for r in ho_after_conf["requirements"])


async def test_project_receipt_workspace_and_scoped_write_access(store):
    from locket_server.timeutil import utcnow

    svc = ContextService(store, SH)
    with store._tx() as c:
        project = svc.repo.create_entity(c, kind="project", name="River", now=utcnow())
        other = svc.repo.create_entity(c, kind="project", name="Hill", now=utcnow())
    ws = {"workspace_path": "/Users/example/river", "device_id": "laptop"}
    agent = Principal("one", RW)
    r = payload(await call(store, agent, "report", {
        **ws, "report_kind": "conversation", "session_title": "交接", "entity_id": project,
        "turn": {"user": "需要核对交付情况", "source": "original"},
    }))
    assert r["project_id"] == project and r["project_name"] == "River"
    assert r["organize"] == "pending" and ws["workspace_path"] not in str(r)
    item = {"type": "progress", "statement": "已在本机验证"}
    followup = payload(await call(store, Principal("two", RW), "report", {**ws, "items": [item]}))
    assert followup["project_id"] == project and followup["organize"] == "done"
    assert followup["items"][0]["state"] == "proposed"
    limited = Principal("limited", RW, projects={str(other): "write"})
    denied = await call(store, limited, "report", {**ws, "items": [item]})
    assert denied.is_error
    allowed = payload(await call(store, limited, "report", {
        **ws, "items": [dict(item, entities=[{"kind": "project", "id": other}])]}))
    assert allowed["project_id"] == other
