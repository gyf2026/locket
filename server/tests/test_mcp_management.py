"""Exercise management through the SDK with independent, live, authenticated clients."""
from __future__ import annotations

import pytest
from mcp import Client

from locket_server.admin import OWNER
from locket_server.agent_access import sharing
from locket_server.mcp_server import build_mcp
from test_admin_api import isolated, rt  # noqa: F401
from test_connections import make_admin
from test_memory_edit import add_conv
from test_mcp_dynamic_policy import _payload

GRANTS = ["admin", "memory:read", "memory:write", "work:read", "work:write",
          "profile:read", "profile:write", "commitments:read", "commitments:write", "delete:own"]


def connect(rt, token):
    return Client(build_mcp(rt.service, rt.store.verify_token, admin=rt.admin, stdio_token=token), mode="legacy")


@pytest.fixture
def manager(rt):
    rt.admin = make_admin(rt)
    return connect(rt, rt.store.add_token("manager", GRANTS, client="codex"))


async def call(c, tool, **kwargs):
    return _payload(await c.call_tool(tool, kwargs))


@pytest.mark.asyncio
async def test_runtime_settings(rt, manager):
    async with manager as c:
        tools = set((await call(c, "get_my_permissions"))["allowed_tools"])
        assert tools <= {t.name for t in (await c.list_tools()).tools}
        assert {"set_general", "get_organize_status", "update_connection", "update_memory"} <= tools
        await call(c, "set_general", summarize_interval_minutes=43, timezone="Asia/Shanghai")
        await call(c, "set_summarize_rules", vocabulary=["Locket"], focus="交接", window_gap_minutes=16)
        await call(c, "set_merge", min_similarity=0.77)
        await call(c, "set_search", enabled=False)
        await call(c, "set_speaker", threshold=0.73)
        assert (await c.call_tool("set_general", {"summarize_interval_minutes":0})).is_error
        state = await call(c, "get_settings")
        assert state["general"]["summarize_interval_minutes"] == 43
        assert state["summarize"]["focus"] == "交接" and state["summarize"]["vocabulary"] == ["Locket"]
        assert state["speaker"]["threshold"] == 0.73 and state["sources"]["merge"]["min_similarity"] == 0.77
        assert not state["search"]["semantic"]
        for kind in ("memory", "context"):
            rules = (await call(c, "get_organization_rules", kind=kind))["rules"]
            key = next(iter(rules))
            changes = {key:rules[key]+"\n保留时间。"}
            assert (await c.call_tool("save_organization_rules", {"kind":kind,"rules":changes})).is_error
            saved = await call(c, "save_organization_rules", kind=kind, rules=changes, confirm=True)
            assert "保留时间" in saved["rules"][key]


@pytest.mark.asyncio
async def test_grant_existing_and_new(rt, manager):
    existing = rt.admin.create_connection(OWNER, "codex", ["work:read"], custom_prompt={"zh":"PRIVATE_PROMPT"})
    rt.store.add_token("superior", ["admin","work:read"], client="kiro")
    rt.store.add_token("audio", ["transcript:read"], client="cursor")
    async with manager as c, connect(rt, existing["token"]) as agent:
        initial = await call(agent, "get_my_permissions")
        assert "report" not in initial["allowed_tools"]
        grants = await call(c,"list_agent_grants")
        assert [a["name"] for a in grants["items"]] == ["codex"]
        change = dict(name="codex", version=grants["items"][0]["version"])
        for scopes in (["owner"], ["admin"], ["transcript:read"], ["device:manage"], ["work:read","sync:initial"]):
            assert (await c.call_tool("update_connection", dict(change, scopes=scopes, confirm=True))).is_error
        assert (await c.call_tool("update_connection", dict(change, confirm=True, custom_prompt={"zh":"injected"}))).is_error
        assert (await c.call_tool("update_connection", dict(change, scopes=["work:write"]))).is_error
        updated = await call(c, "update_connection", **change, scopes=["work:read","work:write"],
                             sync_policy={"sync_on_turn":True}, confirm=True)
        assert "PRIVATE_PROMPT" not in str([grants,updated]) and existing["token"] not in str([grants,updated])
        update = (await call(agent, "query_facts"))["_locket_update"]
        assert "report" in update["allowed_tools"] and update["sync_policy"]["sync_on_turn"]
        assert (await c.call_tool("update_connection", dict(change, confirm=True, scopes=["work:read"]))).is_error
        new = (await call(c,"list_agent_grants"))["items"][0]
        await call(c, "update_connection", name="codex", version=new["version"], scopes=["work:read"], confirm=True)
        assert (await agent.call_tool("report", {"text":"forbidden"})).is_error
        assert (await c.call_tool("rotate_connection", {"name":"codex"})).is_error
        assert (await c.call_tool("revoke_connection", {"name":"codex"})).is_error
        created = await call(c, "create_connection", name="junior", client="kiro", scopes=["work:read","work:write"],
                             sync_policy={"sync_on_turn":True},custom_prompt={"zh":"简短回答"})
        async with connect(rt, created["token"]) as junior:
            policy = await call(junior, "get_my_permissions")
            assert policy["sync_policy"]["sync_on_turn"] and "简短回答" in policy["instructions"]
            assert (await junior.call_tool("set_general", {"audio_hours":1,"confirm":True})).is_error
        await call(c, "revoke_connection", name="junior")
        assert not rt.store.verify_token(created["token"])


@pytest.mark.asyncio
async def test_memory_lifecycle(rt, manager):
    mid = add_conv(rt.store)
    async with manager as c:
        results = await call(c, "search_memories", kind="conversation")
        assert results["items"][0]["id"] == mid
        edited = await call(c,"update_memory",memory_id=mid, my_todos=["周三核对"],reason="修改时间")
        assert "周三核对" in edited["text"]
        tasks = (await call(c, "list_commitments"))["items"]
        task = next(t for t in tasks if t["memory_id"] == mid and "周三核对" in str(t))
        await call(c, "set_commitment_done", **{k:task[k] for k in ("category","item_key","memory_id")},done=True)
        edits = (await call(c, "memory_history",memory_id=mid))["edits"]
        reverted = await call(c, "revert_memory", memory_id=mid, edit_id=edits[0]["id"],confirm=True)
        assert "周三核对" not in reverted["text"]
        assert (await c.call_tool("delete_memory", {"memory_id":mid,"confirm":True})).is_error
        own = rt.store.ensure_source("manager","agent")
        created = rt.store.add_memory(own, "observation","自己的笔记")
        assert (await c.call_tool("delete_memory", {"memory_id":f"m:{created}"})).is_error
        await call(c, "delete_memory", memory_id=f"m:{created}", confirm=True)
        assert not rt.store.get_items([f"m:{created}"])


@pytest.mark.asyncio
async def test_material_actions(rt, manager):
    material = rt.service.context.report(OWNER, text="PRIVATE_BODY")["material_id"]
    with rt.store._tx() as db:
        db.execute("UPDATE ctx_materials SET organize_state='failed',organize_error='PRIVATE_ERROR' WHERE id=?", (material,))
    async with manager as c:
        status = await call(c,"get_organize_status")
        assert status["materials"]["failed"] == 1
        failures = await call(c,"list_failed_materials")
        assert failures["failed_samples"][0]["id"] == material and "PRIVATE_" not in str(failures)
        await call(c,"manage_failed_material",material_id=material,action="ignore")
        assert not (await call(c,"manage_failed_material",material_id=material,action="retry"))["retried"]
        await call(c,"manage_failed_material",material_id=material,action="restore")
        assert (await call(c,"manage_failed_material",material_id=material,action="retry"))["retried"] == 1


@pytest.mark.asyncio
async def test_private_fact_does_not_disable_settings(rt, manager):
    from test_agent_access import change, item, local, project
    pid = project(rt, "Private")
    secret = rt.store.add_token("agent", ["work:read","work:write"], client="kiro")
    change(local(rt), projects={str(pid):"write"})
    report = rt.service.context.report(rt.store.verify_token(secret), **item(pid,"PRIVATE_FACT"))
    async with manager as c:
        await call(c,"get_my_permissions")
        sharing(rt.admin, OWNER, {"id":report["items"][0]["fact_id"], "tokens":[]},write=True)
        settings = await call(c,"get_settings")
        tools = settings["_locket_update"]["allowed_tools"]
        assert "set_general" in tools and "search_memories" not in tools
        assert "PRIVATE_FACT" not in str(await call(c,"query_facts"))
        assert (await c.call_tool("search_memories",{"kind":"conversation"})).is_error
        await call(c,"set_general",summarize_interval_minutes=44)
        grants = await call(c, "list_agent_grants")
        assert any(g["name"] == "agent" for g in grants["items"])
        sharing(rt.admin, OWNER, {"id": report["items"][0]["fact_id"],
                                  "tokens": [rt.store.verify_token(secret).token_id]}, write=True)
        assert not (await call(c, "list_agent_grants"))["items"]
        assert (await c.call_tool("update_connection", {"name":"agent","version":grants["items"][0]["version"],
                                                        "confirm":True,"scopes":["work:read"]})).is_error


@pytest.mark.asyncio
async def test_http_organize_and_runtime_permission_loss(tmp_path):
    import httpx
    from mcp.client.streamable_http import streamable_http_client

    from locket_server.app import create_app
    from test_organize import AlwaysReply, add_recent_segment, runtime

    runtime_instance = runtime(AlwaysReply())
    token = runtime_instance.store.add_token("assistant", GRANTS, client="kiro")
    app = create_app(runtime_instance)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}
    ) as http, Client(streamable_http_client("http://localhost:8765/mcp", http_client=http)) as c:
        add_recent_segment(runtime_instance)
        assert (await call(c,"get_organize_status"))["pending"] == 1
        organized = await call(c, "organize_now")
        assert organized["summaries"] == 1 and organized["pending"] == 0
        assert (await call(c,"search_memories",kind="summary"))["items"]
        found = await call(c, "search_memories", filters={"kind": "summary"})
        assert found["items"][0]["dimensions"]["kind"] == "summary"
        assert not (await call(c, "search_memories", filters={"kind": "activity"}))["items"]
        await call(c, "set_summarize_rules", focus="交付节点")
        assert runtime_instance.summarizer.focus == "交付节点"
        runtime_instance.store.update_token_scopes("assistant", ["memory:read"])
        assert (await c.call_tool("set_summarize_rules", {"focus":"forbidden"})).is_error
        assert (await c.call_tool("search_memories", {"kind":"summary"})).is_error
        assert (await c.call_tool("list_agent_grants", {})).is_error
        assert runtime_instance.summarizer.focus == "交付节点"
        refreshed = (await call(c,"query_facts"))["_locket_update"]
        assert "set_summarize_rules" not in refreshed["allowed_tools"]


@pytest.mark.asyncio
async def test_config_only_reports_runtime_boundary(rt):
    from locket_server.admin import AdminService, ConfigOnlyRuntime
    rt.admin = AdminService(rt.store, ConfigOnlyRuntime(rt.cfg))
    token = rt.store.add_token("offline", ["admin"], client="codex")
    async with connect(rt, token) as c:
        assert (await call(c, "get_settings"))["runtime"]["mode"] == "config_only"
        assert not (await call(c, "get_organize_status"))["runtime_available"]
        change = await call(c, "set_general", summarize_interval_minutes=39)
        assert change["restart_needed"]
        assert rt.cfg.summarize_interval_minutes != 39
        result = await c.call_tool("organize_now", {})
        assert result.is_error and "HTTP MCP" in result.content[0].text
        assert (await c.call_tool("search_memories", {"kind":"summary"})).is_error


@pytest.mark.asyncio
async def test_rebuild_memory_mcp_requires_consent_and_runs_both_modes(rt, manager):
    from locket_server.llm import FakeChatClient
    from test_context_organizer import FakeChat

    rt.summarizer.chat = FakeChatClient(["新摘要"])
    rt.context_organizer.chat = FakeChat({"items": []})
    async with manager as c:
        tools = set((await call(c, "get_my_permissions"))["allowed_tools"])
        assert "rebuild_memory" in tools
        denied = await c.call_tool("rebuild_memory", {"mode": "preserve_user"})
        assert denied.is_error and "同意" in denied.content[0].text
        res1 = await call(c, "rebuild_memory", mode="preserve_user", confirm=True)
        assert res1["ok"] and res1["mode"] == "preserve_user" and (rt.cfg.backups_dir / res1["backup"]).is_file()
        res2 = await call(c, "rebuild_memory", mode="full", confirm=True)
        assert res2["ok"] and res2["mode"] == "full" and (rt.cfg.backups_dir / res2["backup"]).is_file()

    non_admin = connect(rt, rt.store.add_token("reader", ["memory:read"], client="cursor"))
    async with non_admin as rc:
        assert "rebuild_memory" not in (await call(rc, "get_my_permissions"))["allowed_tools"]
        assert (await rc.call_tool("rebuild_memory", {"mode": "preserve_user", "confirm": True})).is_error
