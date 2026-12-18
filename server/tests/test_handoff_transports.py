"""Two MCP clients sharing only an isolated on-disk project."""
import hashlib
import sys
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client

from locket_server.app import build_runtime, create_app
from locket_server.config import load_config
from locket_server.status import heartbeat
from locket_server.timeutil import to_iso, utcnow
from test_agent_access import ACCESS, W, project
from test_mcp_dynamic_policy import _payload

BASE = "http://localhost:8765"


def stdio(path, token):
    return Client(stdio_client(StdioServerParameters(
        command=sys.executable, args=["-m", "locket_server", "mcp"], cwd=path.parent,
        env={"LOCKET_CONFIG": str(path), "LOCKET_TOKEN": token,
             "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
    )))


async def call(client, name, **args):
    return _payload(await client.call_tool(name, args))


async def check(client, pid, enabled):
    tools = {t.name for t in (await client.list_tools()).tools}
    policy = await call(client, "get_my_permissions")
    assert set(policy["allowed_tools"]) == tools
    for name in ("get_insights", "respond_insight"):
        assert (name in policy["allowed_tools"]) == enabled
        assert (name in tools) == enabled
    handoff = await call(client, "get_handoff", entity_id=pid)
    assert ("clues" in handoff) == enabled
    if enabled:
        items = (await call(client, "get_insights", entity_id=pid))["items"]
        assert items and items[0]["id"] == handoff["clues"][0]["id"]
        return items[0]["id"]
    for name, args in (("get_insights", {}), ("respond_insight", {"insight_id": "old", "action": "dismiss"})):
        response = await client.call_tool(name, args)
        assert response.is_error and "feature_disabled" in response.content[0].text


@pytest.mark.asyncio
async def test_switch(tmp_path):
    path = tmp_path / "locket.toml"
    path.write_text(f'data_dir="{tmp_path.as_posix()}"\n[features]\nscenes=["agent"]\n')
    rt = build_runtime(load_config(path))
    app = create_app(rt)
    pid = project(rt, "Album")
    a, b = [rt.store.add_token(name, ["work:read", "work:write"]) for name in ("alpha", "beta")]
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE, headers=W,
    ) as web, httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), headers={"Authorization": f"Bearer {a}"},
    ) as http, Client(streamable_http_client(f"{BASE}/mcp", http_client=http)) as first, stdio(path, b) as second:
        await restrict(web, "alpha", pid, "write")
        await restrict(web, "beta", pid, "write")
        await call(first, "report", items=[{
            "type": "blocker", "statement": "等待测试文件", "entities": [{"kind": "project", "id": pid}],
        }])
        for index, enabled in enumerate((True, False, True)):
            if index:
                res = await web.post("/api/admin/features", json={"insights": enabled})
                assert res.status_code == 200, res.text
                assert res.json()["components"]["insights"]["enabled"] == enabled
            first_id = await check(first, pid, enabled)
            assert first_id == await check(second, pid, enabled)
            assert (await web.get("/api/admin/insights")).json()["available"] == enabled
            overview = await web.get("/api/admin/insights?view=overview&limit=3")
            assert overview.json()["available"] == enabled
            assert all("type=" not in item["detail"] for item in overview.json()["items"])
            if not enabled:
                async with stdio(path, b) as restarted:
                    await check(restarted, pid, False)
                assert not load_config(path).features.insights
            assert not rt.semantic.loaded and not rt.narration.loaded


async def restrict(web, name, pid, level):
    data = (await web.get(ACCESS, params={"name": name})).json()["items"]
    agent = next(row for row in data if row["name"] == name)
    res = await web.post(ACCESS, json={
        "name": name, "revision": agent["revision"], "token_id": agent["id"], "projects": {str(pid): level},
    })
    assert res.status_code == 200, res.text


@pytest.mark.asyncio
@pytest.mark.parametrize("writer_stdio", [True, False])
async def test_project_resume(tmp_path, writer_stdio):
    path = tmp_path / "locket.toml"
    path.write_text(f'data_dir="{tmp_path.as_posix()}"\n[features]\nscenes=["agent"]\n')
    rt = build_runtime(load_config(path))
    app = create_app(rt)
    pid = project(rt, "Album")
    a, b = [rt.store.add_token(name, ["work:read", "work:write"]) for name in ("alpha", "beta")]
    old = to_iso(utcnow() - timedelta(days=21))
    now = to_iso(utcnow())

    def item(kind, topic, text, time=old):
        return dict(type=kind, topic_key=topic, statement=text, event_at=time,
                    entities=[{"kind": "project", "id": pid}])

    requirements = [item("decision", "requirement:camera", "用户纠正（转述）：图片入库无需相机"),
                    item("decision", "requirement:model", "用户补充（转述）：模型下载可跳过")]
    failure = item("progress", "failure:camera", "仅保存文件时，强制配对会阻断无相机导入，用户已否定")
    workspace = tmp_path / "importer.py"
    workspace.write_text("mode = 'local'")
    revision = hashlib.sha256(workspace.read_bytes()).hexdigest()[:12]
    verified = item("progress", "verification:import", f"A 自测 {revision} 本地导入通过，MCP 未测，未获用户验收", now)
    todo = item("next", "test:mcp", "验证 MCP 提交", now)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE, headers=W,
    ) as web, httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), headers={"Authorization": f"Bearer {b if writer_stdio else a}"},
    ) as http:
        def client(is_writer):
            if writer_stdio == is_writer:
                return stdio(path, a if is_writer else b)
            return Client(streamable_http_client(f"{BASE}/mcp", http_client=http))

        async with client(False) as reader:
            pending = await call(reader, "report", items=[item("decision", "draft", "待整理草稿")])
            assert pending["organize"] == "pending"
            before = await call(reader, "get_handoff", entity_id=pid)
            assert not before["decisions"] and any(g["type"] == "pending_organize" for g in before["gaps"])
            await restrict(web, "alpha", pid, "write")
            await restrict(web, "beta", pid, "read")
            async with client(True) as writer:
                policy = await call(writer, "get_my_permissions")
                assert "requirement:" in policy["instructions"] and "verification:" in policy["instructions"]
                for lang in ("zh", "en"):
                    rules = await call(writer, "get_my_permissions", lang=lang)
                    assert "session_title" not in rules["instructions"] + rules["reporting_guidance"]
                    assert "report_kind=conversation" not in rules["reporting_guidance"]
                    assert "general" in rules["reporting_guidance"]
                rt.store.set_status("organizer_model", "failed")
                rt.service.context.organizer_ready = True
                heartbeat(rt.store, {"organizer_ready": True})
                src = await call(writer, "report", items=[*requirements, failure])
                assert src["organizer_model"]["status"] == "failed"
                assert set(src["organizer_model"]) == {"status", "at"}
                result = await call(writer, "report", items=[verified, todo])
                assert all(r["state"] == "proposed" for r in result["items"])
            async with client(True) as writer:
                retry = await call(writer, "report", items=[verified, todo])
                assert retry["duplicate"] and retry["material_id"] == result["material_id"]
                assert all(r["organize"] == "done" for r in retry["items"])
                await call(writer, "report", items=[
                    item(kind, f"{kind}:{i}", f"{kind} {i}", now)
                    for kind in ("progress", "decision") for i in range(17)
                ])
            workspace.write_text("mode = 'local-and-mcp'")
            policy = await call(reader, "get_my_permissions")
            assert "failed_attempts" in policy["instructions"] and "工作区" in policy["instructions"]
            handoff = await call(reader, "get_handoff", entity_id=pid)
            assert {h["statement"] for h in handoff["requirements"]} == {i["statement"] for i in requirements}
            assert handoff["failed_attempts"][0]["statement"] == failure["statement"]
            assert "recall" in policy["allowed_tools"] and "recall" in policy["instructions"]
            matches = await call(reader, "recall", entity_id=pid, query=revision, intent="progress")
            assert any(hit["statement"] == verified["statement"] for hit in matches["hits"])
            assert "conversations" not in matches
            assert [h["statement"] for h in handoff["verification"]] == [verified["statement"]]
            assert [h["statement"] for h in handoff["next"]] == [todo["statement"]]
            checkpoint = handoff["verification"][0]
            assert checkpoint["state"] == "proposed" and checkpoint["origin"] == "agent_reported"
            current = hashlib.sha256(workspace.read_bytes()).hexdigest()[:12]
            assert revision in checkpoint["statement"] and current not in checkpoint["statement"]
            assert not handoff["completed"]
            assert "待整理草稿" not in str(handoff)
            assert not any(h["statement"] == verified["statement"] for h in handoff["recent_progress"])
            assert retry["received_at"] == result["received_at"]
            evidence = await call(reader, "get_evidence", material_id=src["material_id"])
            assert handoff["requirements"][0]["id"] in evidence["fact_ids"] and "body" not in evidence
            assert (await reader.call_tool("report", {"items": [verified]})).is_error
            async with client(True) as writer:
                latest = item("decision", "requirement:title", "缺标题接收并提醒", now)
                earlier = item("decision", "requirement:title", "缺标题拒收", old)
                first = await call(writer, "report", items=[latest])
                second = await call(writer, "report", items=[earlier])
                assert (await call(writer, "report", items=[earlier]))["duplicate"]
                await call(writer, "report", items=[
                    item("decision", f"requirement:extra{i}", f"无关要求 {i}", now) for i in range(11)])
            page = await call(reader, "get_handoff", entity_id=pid)
            assert page["next_requirement_offset"] == 10
            tail = await call(reader, "get_handoff", entity_id=pid, requirement_offset=10)
            assert all(x["requirement_status"] == "review" for x in tail["requirements"])
            assert {latest["statement"], earlier["statement"]} <= {x["statement"] for x in tail["requirements"]}

            async def verify(result, entry, condition="普通会话"):
                response = await web.post("/api/admin/context/requirement/review", json={
                    "project_id": pid, "fact_id": result["items"][0]["fact_id"], "expected": entry["statement"],
                    "condition": condition, "expressed_at": entry["event_at"], "reason": "本人核对时间和原意",
                })
                assert response.status_code == 200, response.text
                return response.json()["fact"]

            assert (await verify(first, latest))["requirement_status"] == "current"
            assert (await verify(second, earlier))["requirement_status"] == "historical"
            h = await call(reader, "get_handoff", entity_id=pid)
            assert h["requirements"][0]["statement"] == latest["statement"]
            assert earlier["statement"] not in str(h)
            async with client(True) as writer:
                extra = item("decision", "requirement:title", "保留来源", old)
                same = item("decision", "requirement:title", "同时间另一说法", now)
                assert (await verify(await call(writer, "report", items=[extra]), extra, "来源"))["state"] == "confirmed"
                assert (await verify(await call(writer, "report", items=[same]), same))["state"] == "disputed"
            h = await call(reader, "get_handoff", entity_id=pid)
            assert {x["statement"] for x in h["disputed"]} == {latest["statement"], same["statement"]}
            assert [x["statement"] for x in h["requirements"] if x["requirement_status"] == "current"] == ["保留来源"]
            other = project(rt, "Other")
            await restrict(web, "beta", other, "read")
            assert "requirements" not in await call(reader, "get_handoff", entity_id=pid)
            assert (await reader.call_tool("recall", {"entity_id": pid, "query": revision})).is_error
            assert not (await call(reader, "recall", query=revision))["hits"]
            assert (await reader.call_tool("get_evidence", {"material_id": src["material_id"]})).is_error
            assert not (await call(reader, "get_handoff", entity_id=other))["requirements"]
