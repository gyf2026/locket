"""Direct structured MCP read/write/update tests for to-dos and commitments."""
from __future__ import annotations

import json
from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest
from mcp import Client

from locket_server import journal_tasks
from locket_server.mcp_server import build_mcp
from locket_server.service import MemoryService
from locket_server.store import Principal, Store, commitment_key
from locket_server.timeutil import utcnow

SH = ZoneInfo("Asia/Shanghai")
OWNER = Principal("owner", frozenset({"owner"}))


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


@pytest.fixture
def service(store: Store) -> MemoryService:
    return MemoryService(store, SH, status_fn=lambda: {"serve": {"running": True}})


def payload(result) -> dict:  # noqa: ANN001
    assert not result.is_error, result.content
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


def err_text(result) -> str:  # noqa: ANN001
    assert result.is_error, result.content
    return result.content[0].text


def make_project(service: MemoryService, name: str) -> int:
    now = service._now()
    with service.store._tx() as c:
        return service.context.repo.create_entity(c, kind="project", name=name, now=now, confirmed=True)


def seed_voice_tasks(store: Store, *, my_todos: list[str] | None = None, their: list[str] | None = None) -> int:
    dev = store.ensure_source("desk", "device")
    now = utcnow()
    return store.add_memory(
        dev,
        "summary",
        "例会纪要",
        created_at=now - timedelta(minutes=10),
        covers_from=now - timedelta(minutes=20),
        covers_to=now - timedelta(minutes=10),
        title="周会纪要",
        details={
            "my_todos": my_todos or [],
            "their_commitments": their or [],
        },
    )


@pytest.mark.asyncio
async def test_permission_matrix_and_tool_parity(service: MemoryService, store: Store) -> None:
    cases = [
        (frozenset({"work:read", "work:write"}), set(), {"list_todos", "create_todo", "update_todo"}),
        (frozenset({"commitments:read"}), {"list_todos"}, {"create_todo", "update_todo", "list_commitments"}),
        (frozenset({"commitments:write"}), {"create_todo"}, {"list_todos", "update_todo", "set_commitment_done"}),
        (
            frozenset({"commitments:read", "commitments:write"}),
            {"list_todos", "create_todo", "update_todo"},
            {"list_commitments", "set_commitment_done"},
        ),
    ]
    for scopes, expected, forbidden in cases:
        p = Principal("agent", scopes)
        async with Client(build_mcp(service, store.verify_token, p)) as c:
            listed = {t.name for t in (await c.list_tools()).tools}
            perms = payload(await c.call_tool("get_my_permissions", {}))
            assert listed == set(perms["allowed_tools"])
            assert expected <= listed
            assert not (forbidden & listed)


@pytest.mark.asyncio
async def test_read_only_merges_facts_and_voice_with_dedup_hidden_and_filters(
    service: MemoryService, store: Store,
) -> None:
    pid = make_project(service, "Locket")
    other_pid = make_project(service, "Other")
    # Voice tasks (one normal, one hidden by owner, one other's commitment, one duplicated by voice fact)
    mid = seed_voice_tasks(
        store,
        my_todos=["交季度报销单", "已隐藏的录音待办", "整理发布说明"],
        their=["小李周五发设计稿"],
    )
    hidden_key = f"todo:m:{mid}:my_todos:{commitment_key('已隐藏的录音待办')}"
    service.journal_hidden(OWNER, hidden_key, hidden=True)

    # Create confirmed fact linked to the same voice recording via summary_segments
    now = service._now()
    dev = store.ensure_source("desk", "device")
    seg_id = store.add_segment(dev, None, now - timedelta(minutes=15), now - timedelta(minutes=14), "zh", "整理发布说明")
    with store._tx() as c:
        c.execute("INSERT OR IGNORE INTO summary_state(memory_id, linked) VALUES (?, 1)", (mid,))
        c.execute("INSERT OR IGNORE INTO summary_segments(memory_id, segment_id) VALUES (?, ?)", (mid, seg_id))
        mat_id, _ = service.context.repo.insert_material(
            c, source_type="voice", source_client="desk", token_name="locket",
            occurred_at=now - timedelta(minutes=10), received_at=now - timedelta(minutes=10),
            sensitivity="normal", body="整理发布说明", organize_pending=False,
        )
        c.execute("INSERT INTO ctx_voice_segments(material_id, segment_id) VALUES (?, ?)", (mat_id, seg_id))
        service.context.repo.insert_fact(
            c, type="todo", statement="整理发布说明", topic_key="release-notes",
            event_at=now - timedelta(minutes=10), due_at=now + timedelta(days=2),
            received_at=now - timedelta(minutes=10), state="confirmed", origin="user_stated",
            sensitivity="normal", supersedes=None, conflict_of=None,
            owner_token="owner", source_client="desk", entity_ids=[pid],
            material_id=mat_id, organized=True, now=now, actor="owner", snippet="整理发布说明",
        )
        # Proposed todo (excluded by default)
        pmat_id, _ = service.context.repo.insert_material(
            c, source_type="agent", source_client="codex", token_name="codex",
            occurred_at=now - timedelta(minutes=5), received_at=now - timedelta(minutes=5),
            sensitivity="normal", body="[todo] 待核对的提议事项", organize_pending=False,
        )
        service.context.repo.insert_fact(
            c, type="todo", statement="待核对的提议事项", topic_key="",
            event_at=now - timedelta(minutes=5), due_at=None,
            received_at=now - timedelta(minutes=5), state="proposed", origin="organizer_inferred",
            sensitivity="normal", supersedes=None, conflict_of=None,
            owner_token="codex", source_client="codex", entity_ids=[other_pid],
            material_id=pmat_id, organized=True, now=now, actor="organizer", snippet="待核对的提议事项",
        )

    # Extra direct todo for pagination & project filter
    journal_tasks.create_task(
        service, OWNER, statement="检查 Windows 升级脚本", entity_id=pid,
        due_at=(now + timedelta(days=1)).isoformat(),
    )

    reader = Principal("reader", frozenset({"commitments:read"}))
    async with Client(build_mcp(service, store.verify_token, reader)) as c:
        page1 = payload(await c.call_tool("list_todos", {"category": "my_todos", "status": "open", "limit": 2}))
        assert page1["total"] == 3  # 报销单 + 整理发布说明(deduped) + Windows 升级脚本
        assert len(page1["items"]) == 2
        assert page1["next_cursor"] == "o:2"

        page2 = payload(await c.call_tool("list_todos", {
            "category": "my_todos", "status": "open", "limit": 2, "cursor": page1["next_cursor"],
        }))
        assert len(page2["items"]) == 1
        assert page2["next_cursor"] is None

        all_open = page1["items"] + page2["items"]
        texts = [it["text"] for it in all_open]
        assert "交季度报销单" in texts
        assert "整理发布说明" in texts
        assert texts.count("整理发布说明") == 1  # deduplicated
        assert "已隐藏的录音待办" not in texts
        assert "待核对的提议事项" not in texts

        # include_proposed=True exposes proposed fact
        with_prop = payload(await c.call_tool("list_todos", {"include_proposed": True}))
        assert any(it["text"] == "待核对的提议事项" and it["status"] == "proposed" for it in with_prop["items"])

        # category="all" includes their_commitments
        all_cats = payload(await c.call_tool("list_todos", {"category": "all", "status": "open"}))
        assert any(it["text"] == "小李周五发设计稿" and it["category"] == "their_commitments" for it in all_cats["items"])

        # project filter (resolved vs unmatched)
        by_proj = payload(await c.call_tool("list_todos", {"project": "Locket"}))
        assert {it["text"] for it in by_proj["items"]} == {"整理发布说明", "检查 Windows 升级脚本"}
        missing_proj = payload(await c.call_tool("list_todos", {"project": "NoSuchProject"}))
        assert missing_proj["items"] == [] and missing_proj["resolution"] == "unmatched"

        # query filter
        searched = payload(await c.call_tool("list_todos", {"query": "报销"}))
        assert [it["text"] for it in searched["items"]] == ["交季度报销单"]

        # Read-only cannot write or update
        assert "commitments:write" in err_text(await c.call_tool("create_todo", {"statement": "禁止写入"}))
        assert "commitments:write" in err_text(await c.call_tool("update_todo", {"id": all_open[0]["id"], "done": True}))


@pytest.mark.asyncio
async def test_write_only_creates_immediately_and_is_idempotent(service: MemoryService, store: Store) -> None:
    make_project(service, "Locket")
    writer = Principal("writer", frozenset({"commitments:write"}))
    due = (service._now() + timedelta(days=3)).replace(microsecond=0).isoformat()
    async with Client(build_mcp(service, store.verify_token, writer)) as c:
        res1 = payload(await c.call_tool("create_todo", {
            "statement": "同步接口文档给客户端",
            "category": "my_todos",
            "due_at": due,
            "project": "Locket",
            "person": "张三",
            "topic_key": "sync-api-doc",
            "note": "含 MCP 新工具说明",
        }))
        assert res1["created"] is True and res1["duplicate"] is False
        todo = res1["todo"]
        assert todo["id"].startswith("fact:")
        assert todo["status"] == "open" and todo["done"] is False
        assert todo["origin"] == "agent_reported" and todo["source"] == "fact"
        assert todo["context"] == "Locket"

        # Duplicate call returns existing todo without creating another row
        res2 = payload(await c.call_tool("create_todo", {
            "statement": "同步接口文档给客户端",
            "category": "my_todos",
            "due_at": due,
            "project": "Locket",
            "person": "张三",
            "topic_key": "sync-api-doc",
        }))
        assert res2["created"] is False and res2["duplicate"] is True
        assert res2["todo"]["id"] == todo["id"]

        # Duplicate without topic_key is also idempotent while open
        r_a = payload(await c.call_tool("create_todo", {"statement": "买牛奶"}))
        r_b = payload(await c.call_tool("create_todo", {"statement": "买牛奶"}))
        assert r_a["created"] is True and r_b["duplicate"] is True and r_a["todo"]["id"] == r_b["todo"]["id"]

        # Write-only cannot read or update
        assert "commitments:read" in err_text(await c.call_tool("list_todos", {}))
        assert "commitments:read" in err_text(await c.call_tool("update_todo", {"id": todo["id"], "done": True}))

    # Immediately visible in Web UI journal_tasks.list_tasks without LLM organizer
    web_tasks = journal_tasks.list_tasks(service, OWNER, 20, 0, category="my_todos", status="open")
    assert {it["text"] for it in web_tasks["items"]} >= {"同步接口文档给客户端", "买牛奶"}


@pytest.mark.asyncio
async def test_rw_agent_updates_own_and_toggles_voice_and_user_todos(service: MemoryService, store: Store) -> None:
    mid = seed_voice_tasks(store, my_todos=["给房东发消息"])
    voice_id = f"todo:m:{mid}:my_todos:{commitment_key('给房东发消息')}"
    owner_todo = journal_tasks.create_task(service, OWNER, statement="本人创建的待办")["todo"]

    # Create a proposed todo so we verify non-admin cannot confirm it via done=False
    now = service._now()
    with store._tx() as c:
        prop_fid = service.context.repo.insert_fact(
            c, type="todo", statement="未确认提议", topic_key="",
            event_at=now, due_at=None, received_at=now, state="proposed", origin="organizer_inferred",
            sensitivity="normal", supersedes=None, conflict_of=None,
            owner_token="other", source_client="other", entity_ids=[],
            material_id=None, organized=True, now=now, actor="organizer", snippet="未确认提议",
        )

    rw = Principal("assistant", frozenset({"commitments:read", "commitments:write"}))
    async with Client(build_mcp(service, store.verify_token, rw)) as c:
        own = payload(await c.call_tool("create_todo", {
            "statement": "草拟发布说明",
            "due_at": (now + timedelta(days=2)).replace(microsecond=0).isoformat(),
        }))["todo"]

        # Edit content and clear due_at on own agent_reported todo
        edited = payload(await c.call_tool("update_todo", {
            "id": own["id"], "statement": "草拟 v1.7.57 发布说明", "due_at": "", "reason": "补充版本号",
        }))["todo"]
        assert edited["text"] == "草拟 v1.7.57 发布说明"
        assert edited["due_at"] is None and edited["due"] is None

        # Mark own todo done & verify in status=done and status=all
        done_own = payload(await c.call_tool("update_todo", {"id": own["id"], "done": True}))["todo"]
        assert done_own["done"] is True and done_own["status"] == "done"
        all_items = payload(await c.call_tool("list_todos", {"status": "all"}))["items"]
        assert any(it["id"] == own["id"] and it["done"] is True for it in all_items)

        # Toggle voice todo done & reopen
        v_done = payload(await c.call_tool("update_todo", {"id": voice_id, "done": True}))["todo"]
        assert v_done["done"] is True and v_done["source"] == "voice"
        assert err_text(await c.call_tool("update_todo", {"id": voice_id, "statement": "改名"}))
        v_reopen = payload(await c.call_tool("update_todo", {"id": voice_id, "done": False}))["todo"]
        assert v_reopen["done"] is False and v_reopen["status"] == "open"

        # Cannot edit statement of owner's confirmed todo, but CAN mark done & reopen
        assert "confirmed_readonly" in err_text(
            await c.call_tool("update_todo", {"id": owner_todo["id"], "statement": "篡改"})
        )
        toggled_done = payload(await c.call_tool("update_todo", {"id": owner_todo["id"], "done": True}))["todo"]
        assert toggled_done["done"] is True
        toggled_open = payload(await c.call_tool("update_todo", {"id": owner_todo["id"], "done": False}))["todo"]
        assert toggled_open["done"] is False and toggled_open["status"] == "open"

        # Cannot confirm proposed todo as non-admin via update_todo(done=False)
        assert "confirm_denied" in err_text(
            await c.call_tool("update_todo", {"id": f"fact:{prop_fid}", "done": False})
        )


@pytest.mark.asyncio
async def test_sensitive_isolation(service: MemoryService, store: Store) -> None:
    normal_rw = Principal("norm", frozenset({"commitments:read", "commitments:write"}))
    sens_rw = Principal("sw", frozenset({"commitments:read", "commitments:write", "sensitive:read", "sensitive:write"}))
    sens_edit = Principal(
        "se", frozenset({"commitments:read", "commitments:write", "sensitive:read", "sensitive:write", "sensitive:edit"}),
    )

    async with Client(build_mcp(service, store.verify_token, normal_rw)) as c:
        assert "sensitive_not_allowed" in err_text(
            await c.call_tool("create_todo", {"statement": "预约体检", "sensitivity": "sensitive"})
        )

    async with Client(build_mcp(service, store.verify_token, sens_rw)) as c:
        created = payload(await c.call_tool("create_todo", {"statement": "预约体检", "sensitivity": "sensitive"}))["todo"]
        assert created["sensitivity"] == "sensitive"
        # Updating sensitive fact without sensitive:edit is denied
        assert "sensitive_not_allowed" in err_text(
            await c.call_tool("update_todo", {"id": created["id"], "done": True})
        )

    # Normal reader cannot see or probe the sensitive todo
    async with Client(build_mcp(service, store.verify_token, normal_rw)) as c:
        assert payload(await c.call_tool("list_todos", {"status": "all"}))["items"] == []
        assert "not_found" in err_text(await c.call_tool("update_todo", {"id": created["id"], "done": True}))

    async with Client(build_mcp(service, store.verify_token, sens_edit)) as c:
        items = payload(await c.call_tool("list_todos", {}))["items"]
        assert [it["text"] for it in items] == ["预约体检"]
        updated = payload(await c.call_tool("update_todo", {"id": created["id"], "done": True}))["todo"]
        assert updated["done"] is True


@pytest.mark.asyncio
async def test_project_restricted_bounded_isolation(service: MemoryService, store: Store) -> None:
    allowed_pid = make_project(service, "Allowed")
    other_pid = make_project(service, "Blocked")
    mid = seed_voice_tasks(store, my_todos=["私密录音待办"])
    voice_id = f"todo:m:{mid}:my_todos:{commitment_key('私密录音待办')}"
    journal_tasks.create_task(service, OWNER, statement="其他项目待办", entity_id=other_pid)
    journal_tasks.create_task(service, OWNER, statement="无项目待办")

    tok = store.add_token("scoped", ["commitments:read", "commitments:write"], client="codex")
    p_raw = store.verify_token(tok)
    assert p_raw is not None and p_raw.token_id is not None
    with store._tx() as c:
        c.execute(
            "INSERT INTO agent_access(token_id, projects, revision) VALUES (?, ?, 1)"
            " ON CONFLICT(token_id) DO UPDATE SET projects=excluded.projects, revision=revision+1",
            (p_raw.token_id, json.dumps({str(allowed_pid): "write"})),
        )
    scoped = store.verify_token(tok)
    assert scoped is not None and scoped.bounded

    async with Client(build_mcp(service, store.verify_token, scoped)) as c:
        # Cannot create without authorized project or with person
        assert err_text(await c.call_tool("create_todo", {"statement": "未指定项目"}))
        assert err_text(await c.call_tool("create_todo", {"statement": "越权项目", "entity_id": other_pid}))
        assert err_text(await c.call_tool("create_todo", {
            "statement": "带人物", "entity_id": allowed_pid, "person": "张三",
        }))

        # Create in authorized project succeeds
        created = payload(await c.call_tool("create_todo", {
            "statement": "授权项目待办", "entity_id": allowed_pid,
        }))["todo"]
        assert created["project_id"] == allowed_pid

        # list_todos returns partial=True with ONLY authorized project fact (no voice, no other/unassigned)
        listed = payload(await c.call_tool("list_todos", {"status": "all"}))
        assert listed["partial"] is True
        assert [it["text"] for it in listed["items"]] == ["授权项目待办"]

        # Cannot toggle voice todo
        assert err_text(await c.call_tool("update_todo", {"id": voice_id, "done": True}))


@pytest.mark.asyncio
async def test_hidden_todo_cannot_be_updated_and_person_dup_is_distinct(
    service: MemoryService, store: Store,
) -> None:
    agent = Principal("agent", frozenset({"commitments:read", "commitments:write"}))
    async with Client(build_mcp(service, store.verify_token, agent)) as c:
        made = payload(await c.call_tool("create_todo", {"statement": "整理发布清单"}))
        key = made["todo"]["id"]
        again = payload(await c.call_tool("create_todo", {"statement": "整理发布清单"}))
        assert again["duplicate"] is True and again["todo"]["id"] == key
        service.journal_hidden(OWNER, key, hidden=True)
        listed = payload(await c.call_tool("list_todos", {"status": "all"}))
        assert key not in {t["id"] for t in listed["items"]}
        res = await c.call_tool("update_todo", {"id": key, "done": True})
        assert res.is_error
        # Hidden dup is not echoed back to the creator either.
        third = payload(await c.call_tool("create_todo", {"statement": "整理发布清单"}))
        assert third["todo"]["id"] != key
