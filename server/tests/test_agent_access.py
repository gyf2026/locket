"""End-to-end checks with real credentials, the console API and a live MCP session."""
from contextlib import closing
import json
from datetime import timedelta

import pytest
from mcp import Client

from locket_server.mcp_server import build_mcp
from locket_server.timeutil import to_iso, utcnow
from test_admin_api import W, isolated, local, rt  # noqa: F401
from test_mcp_dynamic_policy import _payload

ACCESS = "/api/admin/agents/access"
SHARE = "/api/admin/agents/sharing"


def details(web, name="agent"):
    res = web.get(ACCESS, params={"name": name})
    assert res.status_code == 200, res.text
    return next(a for a in res.json()["items"] if a["name"] == name)


def change(web, **changes):
    a = details(web)
    body = dict(name="agent", revision=a["revision"], token_id=a["id"], **changes)
    res = web.post(ACCESS, headers=W, json=body)
    assert res.status_code == 200, res.text
    return body


def project(rt, name):
    with rt.store._tx() as c:
        return rt.service.context.repo.create_entity(c, kind="project", name=name, now=utcnow(), confirmed=True)


def item(pid, text):
    return {"items": [{"type": "progress", "statement": text, "entities": [{"kind": "project", "id": pid}]}]}


def test_lifecycle(rt, monkeypatch):
    secret = rt.store.add_token("agent", ["work:read"])
    now = utcnow()
    web = local(rt)
    stale = change(web, pause="hour")
    assert rt.store.verify_token(secret) is None
    assert web.post(ACCESS, headers=W, json=stale).status_code == 400
    monkeypatch.setattr("locket_server.agent_access.utcnow", lambda: now+timedelta(hours=2))
    assert rt.store.verify_token(secret)
    change(web, pause="manual")
    assert not rt.store.verify_token(secret)
    change(web, pause="resume", expires_at=to_iso(now+timedelta(days=1)))
    assert rt.store.verify_token(secret)
    monkeypatch.setattr("locket_server.agent_access.utcnow", lambda: now+timedelta(days=2))
    assert not rt.store.verify_token(secret)
    change(web, expires_at=None)
    assert rt.store.verify_token(secret)
    assert len(details(web)["history"]) == 4


@pytest.mark.asyncio
async def test_live_grants(rt):
    secret = rt.store.add_token("agent", ["work:read", "sync:initial"])
    mcp = build_mcp(rt.service, rt.store.verify_token, admin=rt.admin, stdio_token=secret)
    web = local(rt)
    async with Client(mcp, mode="legacy") as first, Client(mcp, mode="legacy") as second:
        for client in (first, second):
            policy = _payload(await client.call_tool("get_my_permissions", {}))
            assert policy["sync_policy"]["initial_sync_required"] and not policy["admin"]
        ack = {"mode":"initial_full", "initial_sync_completed":True}
        _payload(await first.call_tool("ack_sync_status", ack))
        assert "sync:initial" not in rt.store.verify_token(secret).scopes
        assert (await first.call_tool("ack_sync_status", ack)).is_error
        rt.store.update_token_scopes("agent", ["work:read", "work:write", "review:manage"])
        for client in (first, second):
            update = _payload(await client.call_tool("query_facts", {}))["_locket_update"]
            assert "confirm_fact" in update["allowed_tools"] and "report" in update["allowed_tools"]
            assert "_locket_update" not in _payload(await client.call_tool("query_facts", {}))
        change(web, pause="manual")
        assert (await first.call_tool("query_facts", {})).is_error
        change(web, pause="resume")
        rt.store.update_token_scopes("agent", ["work:read"])
        assert (await first.call_tool("report", {"text":"never-log-payload"})).is_error
        status = _payload(await first.call_tool("get_status", {}))
        assert set(status) == {"serve", "_locket_update"}
        assert "report" not in status["_locket_update"]["allowed_tools"]
        events = details(web)
        assert events["calls24"] and events["denied"] >= 2 and events["history"]
        assert "never-log-payload" not in json.dumps(events) and secret not in json.dumps(events)


@pytest.mark.asyncio
async def test_projects_and_privacy(rt):
    scopes = ["work:read", "work:write", "review:manage", "transcript:read"]
    secret = rt.store.add_token("agent", scopes)
    other = rt.store.add_token("other", scopes)
    a, b = project(rt, "Alpha"), project(rt, "Beta")
    mcp = build_mcp(rt.service, rt.store.verify_token, admin=rt.admin, stdio_token=secret)
    web = local(rt)
    change(web, projects={str(a):"write", str(b):"write"})
    async with Client(mcp) as client:
        assert "report" in {t.name for t in (await client.list_tools()).tools}
        for pid, text in ((a,"alpha-only"), (b,"beta-only")):
            report = _payload(await client.call_tool("report", item(pid,text)))
            fid = report["items"][0]["fact_id"]
            if pid == a:
                alpha = fid
            _payload(await client.call_tool("confirm_fact", {"fact_id":fid}))
            assert (await client.call_tool("confirm_fact", {"fact_id":fid,"action":"reject"})).is_error
        change(web, projects={str(a):"read"})
        tools = {t.name for t in (await client.list_tools()).tools}
        assert not tools & {"report", "update_fact", "confirm_fact", "list_project_history"}
        visible = _payload(await client.call_tool("query_facts", {}))
        assert "alpha-only" in str(visible) and "beta-only" not in str(visible)
        assert tools == set(visible["_locket_update"]["allowed_tools"])
        assert not visible["_locket_update"]["sync_policy"]["authorized_sync_scopes"]["write"]
        assert visible["_locket_update"]["access"]["project_names"] == {str(a):"Alpha"}
        for tool, args in [("list_changes",{}), ("get_handoff", {"entity_id":b}), ("query_facts",{"entity_id":b})]:
            result = await client.call_tool(tool, args)
            assert "beta-only" not in str(result) and "Beta" not in str(result)
        for tool, args in [("report",item(a,"no")), ("report",item(b,"no")),
                           ("report",{"text":"no"}), ("search_transcript",{}),
                           ("update_fact",{"fact_id":alpha,"statement":"no"})]:
            assert (await client.call_tool(tool,args)).is_error
        def share(tokens):
            response = web.post(SHARE, headers=W, json={"id":alpha,"tokens":tokens})
            assert response.status_code == 200, response.text
        share([])
        assert "alpha-only" not in str(_payload(await client.call_tool("query_facts", {})))
        share([details(web)["id"]])
        assert "alpha-only" in str(_payload(await client.call_tool("query_facts", {})))
        assert "alpha-only" not in str(rt.service.context.query_facts(rt.store.verify_token(other)))
        share(None)
        assert "alpha-only" in str(rt.service.context.query_facts(rt.store.verify_token(other)))
        share([])
        from locket_server.admin import OWNER
        rt.service.context.delete_fact(OWNER, alpha)
        assert "alpha-only" not in str(rt.service.context.list_changes(rt.store.verify_token(other)))


def test_http_and_reset(rt):
    secret = rt.store.add_token("agent", ["work:read"])
    web = local(rt)
    headers = {"Authorization": "Bearer "+secret}
    assert set(web.get("/api/status", headers=headers).json()) == {"serve"}
    assert web.get("/api/sources", headers=headers).json() == {"sources":[]}
    assert web.get("/api/admin/events", headers=headers).status_code == 403
    assert web.get(ACCESS, headers=headers).status_code == 403
    pid = project(rt, "Alpha")
    change(web, projects={str(pid): "read"})
    assert web.get("/api/memories", headers=headers).status_code == 403
    with pytest.raises(ValueError):
        rt.store.update_token_scopes("agent", ["admin","work:read"])
    rt.store.reset_context_tables()
    assert rt.store.verify_token(secret).projects == {}


@pytest.mark.asyncio
async def test_delegated_tools_and_retention(rt, monkeypatch):
    secret = rt.store.add_token("agent", ["work:read", "work:write", "project:manage", "device:manage", "system:read"])
    web = local(rt)
    mcp = build_mcp(rt.service, rt.store.verify_token, admin=rt.admin, stdio_token=secret)
    a, b = project(rt, "A"), project(rt, "B")
    async with Client(mcp) as client:
        policy = _payload(await client.call_tool("get_my_permissions", {}))
        assert {"list_devices","rename_project","merge_projects","get_status"} <= set(policy["allowed_tools"])
        assert not policy["admin"] and (await client.call_tool("get_settings", {})).is_error
        _payload(await client.call_tool("list_devices", {}))
        _payload(await client.call_tool("rename_project", {"project":f"entity:{a}", "name":"new"}))
        merge = {"source":f"entity:{a}", "target":f"entity:{b}"}
        assert (await client.call_tool("merge_projects", merge)).is_error
        _payload(await client.call_tool("merge_projects", {**merge, "confirm":True}))
        used = details(web)["last_used"]
        assert used
        future = utcnow()+timedelta(days=31)
        monkeypatch.setattr("locket_server.agent_access.utcnow", lambda: future)
        old = details(web)
        assert not old["calls30"] and old["last_used"] == used


def test_manual_project_is_available_for_grants(rt):
    web = local(rt)
    result = web.post("/api/admin/context/fact", headers=W, json={
        "type": "goal", "statement": "保留标题", "entities": [{"kind": "project", "name": "Demo"}],
    })
    assert result.status_code == 200
    assert any(p["name"] == "Demo" for p in web.get(ACCESS).json()["projects"])


def test_create_scoped_and_verify_actual_tools(rt):
    web = local(rt)
    path = "/api/admin/connections"
    body = dict(client="kiro", name="agent", scopes=["work:read", "work:write"], via="local")
    assert web.post(path, headers=W, json={**body, "projects": {"9999": "read"}}).status_code == 400
    assert not any(t.name == "agent" for t in rt.store.list_tokens())
    r = web.post(path, headers=W, json={**body, "projects": {}, "new_project": "Album"})
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    p = rt.store.verify_token(token)
    assert len(p.projects) == 1 and list(p.projects.values()) == ["write"]
    pid = next(iter(p.projects))
    change(web, projects={pid: "read"})
    result = web.post(path + "/verify", headers=W, json={"token": token}).json()
    assert result["allowed_tools"] == rt.service.mcp_permissions(rt.store.verify_token(token))["allowed_tools"]
    assert "report" not in result["allowed_tools"]
    assert result["access"]["project_names"][pid] == "Album"


def test_repository_refresh_retains_custom_and_propagates(rt, monkeypatch):
    from locket_server import context_rules as rules
    from locket_server.config import load_config
    from locket_server.service import MemoryService
    from locket_server.store import Store
    web = local(rt)
    path = "/api/admin/context_rules"
    secret = rt.store.add_token("agent", ["work:read", "work:write"])
    p = rt.store.verify_token(secret)
    assert web.post(path, headers=W, json={"rules": {"project_guidance": "优先保留阶段依据"}}).status_code == 200
    remote = {**rules.DEFAULT_CONTEXT_RULES, "snippet_guidance": "取原话"}
    monkeypatch.setattr(rules, "_download", lambda url: remote)
    r = web.post(path + "/refresh", headers=W, json={})
    assert r.status_code == 200, r.text
    assert r.json()["custom"] == ["project_guidance"]
    assert load_config().project_guidance == "优先保留阶段依据"
    assert "优先保留阶段依据" in rt.work_organizer.project_guidance
    assert "取原话" in rt.context_organizer._system_prompt()
    old = rt.service.get_my_permissions(p)["policy_version"]
    remote = {**rules.DEFAULT_MCP_RULES, "handoff": {"zh": "get_handoff 新指引", "en": "get_handoff updated"},
              "topic_aliases": {"check": "verification"}, "guidance": {"zh": "优先记录进展", "en": "Prefer progress"}}
    with closing(Store(rt.cfg.db_path, rt.cfg.audio_dir)) as store:
        second = MemoryService(store, rt.cfg.tzinfo())
        r = web.post(path + "/mcp", headers=W, json={})
        assert r.status_code == 200, r.text
        update = second.check_policy_update(p, session_seen=old)
        assert update["reporting_guidance"] == "优先记录进展"
        assert "get_handoff 新指引" in update["instructions"]
        pid = project(rt, "Test")
        change(web, projects={str(pid): "write"})
        scoped = store.verify_token(secret)
        for topic in ("check:sample", "other:sample"):
            second.context.report(scoped, items=[{**item(pid, topic)["items"][0], "topic_key": topic}])
        handoff = second.context.get_handoff(scoped, entity_id=pid)
        assert [v["statement"] for v in handoff["verification"]] == ["check:sample"]
        assert "other:sample" in str(handoff["recent_progress"])
        remote = {"schema": 2}
        for route in ("/mcp", "/refresh"):
            assert web.post(path + route, headers=W, json={}).status_code == 400
        assert second.check_policy_update(p, session_seen=update["policy_version"]) is None
        assert "取原话" in rt.context_organizer._system_prompt()
