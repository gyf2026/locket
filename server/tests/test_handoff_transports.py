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
from locket_server.timeutil import from_iso, to_iso, utcnow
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
    for name in ("get_insights", "respond_insight", "submit_insight"):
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
            draft = item("decision", "draft", "待整理草稿")
            draft["entities"].append({"kind": "person", "name": "小王"})
            pending = await call(reader, "report", items=[draft])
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
                    item("decision", f"requirement:extra{i}", f"无关要求 {i}", to_iso(from_iso(old) + timedelta(minutes=i + 1)))
                    for i in range(11)])
            page = await call(reader, "get_handoff", entity_id=pid)
            assert page["next_requirement_offset"] == 10
            tail = await call(reader, "get_handoff", entity_id=pid, requirement_offset=10)
            all_reqs = page["requirements"] + tail["requirements"]
            statements = [x["statement"] for x in all_reqs]
            assert latest["statement"] in statements and earlier["statement"] not in statements
            h = await call(reader, "get_handoff", entity_id=pid)
            assert h["requirements"][0]["statement"] == latest["statement"]
            async with client(True) as writer:
                compat = item("decision", "requirement:source", "保留来源", old)
                same = item("decision", "requirement:title", "同时间另一说法", now)
                undated = {"type": "decision", "topic_key": "requirement:title", "statement": "无发生时间的补充",
                           "entities": [{"kind": "project", "id": pid}]}
                await call(writer, "report", items=[compat])
                await call(writer, "report", items=[same])
                await call(writer, "report", items=[undated])
            h = await call(reader, "get_handoff", entity_id=pid)
            top_stmts = [x["statement"] for x in h["requirements"]]
            assert latest["statement"] in top_stmts and same["statement"] in top_stmts
            assert undated["statement"] not in top_stmts
            tail2 = await call(reader, "get_handoff", entity_id=pid, requirement_offset=10)
            tail2_stmts = [x["statement"] for x in tail2["requirements"]]
            all_stmts2 = top_stmts + tail2_stmts
            assert compat["statement"] in all_stmts2 and undated["statement"] in tail2_stmts
            other = project(rt, "Other")
            await restrict(web, "beta", other, "read")
            assert "requirements" not in await call(reader, "get_handoff", entity_id=pid)
            assert (await reader.call_tool("recall", {"entity_id": pid, "query": revision})).is_error
            assert not (await call(reader, "recall", query=revision))["hits"]
            assert (await reader.call_tool("get_evidence", {"material_id": src["material_id"]})).is_error
            assert not (await call(reader, "get_handoff", entity_id=other))["requirements"]


@pytest.mark.asyncio
@pytest.mark.parametrize("writer_stdio", [True, False])
async def test_user_inputs_alignment_and_assist_handoff_across_transports(tmp_path, writer_stdio):
    from locket_server.context.organizer import ContextOrganizer
    from test_context_mcp import FakeChat

    path = tmp_path / "locket.toml"
    path.write_text(f'data_dir="{tmp_path.as_posix()}"\n[features]\nscenes=["agent"]\n')
    rt = build_runtime(load_config(path))
    app = create_app(rt)
    pid = project(rt, "Album")
    other = project(rt, "Other")
    scopes = ["memory:read", "memory:write", "work:read", "work:write"]
    a, b = [rt.store.add_token(name, scopes) for name in ("alpha", "beta")]
    t0 = utcnow() - timedelta(minutes=30)

    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE, headers=W,
    ) as web, httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), headers={"Authorization": f"Bearer {b if writer_stdio else a}"},
    ) as http:
        def client(is_writer):
            if writer_stdio == is_writer:
                return stdio(path, a if is_writer else b)
            return Client(streamable_http_client(f"{BASE}/mcp", http_client=http))

        async with client(True) as writer:
            for idx, msg in enumerate((
                "第一条原话：保持导出目录不变",
                "第二条原话：不要自动添加 LC_ARCHIVE",
                "第三条原话：补齐 Windows 实机验证",
            )):
                r = await call(
                    writer, "report",
                    report_kind="conversation",
                    session_id="s-album",
                    session_title="Album 对齐",
                    project="Album",
                    occurred_at=to_iso(t0 + timedelta(minutes=idx * 5)),
                    turn={"source": "original", "user": msg, "id": f"alb-{idx}"},
                )
                assert r["organize"] == "pending"
            await call(
                writer, "report",
                report_kind="conversation",
                session_id="s-priv",
                session_title="私聊",
                occurred_at=to_iso(t0 + timedelta(minutes=20)),
                turn={"source": "original", "user": "私聊内容不进 Album", "id": "priv-1"},
            )
            await call(
                writer, "report",
                report_kind="conversation",
                session_id="s-other",
                session_title="Other",
                project="Other",
                occurred_at=to_iso(t0 + timedelta(minutes=22)),
                turn={"source": "original", "user": "Other 项目内容", "id": "oth-1"},
            )
            assist_res = await call(writer, "report", items=[
                {
                    "type": "next",
                    "topic_key": "assist:windows",
                    "statement": "缺 Windows 实机验证 v1.7.27，需在 Windows 终端核对更新重启",
                    "event_at": to_iso(t0 + timedelta(minutes=25)),
                    "entities": [{"kind": "project", "id": pid}],
                },
                {
                    "type": "progress",
                    "topic_key": "verification:mac",
                    "statement": "macOS 已测 v1.7.27，Windows 未测",
                    "event_at": to_iso(t0 + timedelta(minutes=26)),
                    "entities": [{"kind": "project", "id": pid}],
                },
            ])
            assert assist_res["organize"] == "done" and assist_res["project_id"] == pid

        # Reader B paginates pending user inputs across HTTP/stdio before organization
        async with client(False) as reader:
            p1 = await call(reader, "recall", project="Album", mode="user_inputs", limit=2)
            assert p1["has_more"] is True and p1["next_cursor"]
            assert p1["alignment_guidance"]["stage"] == "continue_reading"
            assert p1["alignment_guidance"]["confirm_now"] is False
            assert p1["coverage"]["pending_in_page"] == 2
            p2 = await call(reader, "recall", project="Album", mode="user_inputs", limit=2, cursor=p1["next_cursor"])
            assert p2["has_more"] is False and p2["next_cursor"] is None
            assert p2["alignment_guidance"]["stage"] == "summarize_and_confirm"
            assert p2["alignment_guidance"]["confirm_now"] is True
            all_texts = [u["text"] for u in (*p1["user_inputs"], *p2["user_inputs"])]
            assert all_texts == [
                "第一条原话：保持导出目录不变",
                "第二条原话：不要自动添加 LC_ARCHIVE",
                "第三条原话：补齐 Windows 实机验证",
            ]

            # Organize A's assist/verification items (without revealing A's material_id to B)
            class AssistChat(FakeChat):
                def chat(self, messages, tools=None):  # noqa: ANN001
                    if "缺 Windows 实机验证" in str(messages):
                        return super().chat(messages, tools)
                    return FakeChat([]).chat(messages, tools)

            ContextOrganizer(rt.service.context, AssistChat([
                {
                    "type": "next",
                    "topic_key": "assist:windows",
                    "statement": "缺 Windows 实机验证 v1.7.27，需在 Windows 终端核对更新重启",
                    "entities": [{"id": pid}],
                },
                {
                    "type": "progress",
                    "topic_key": "verification:mac",
                    "statement": "macOS 已测 v1.7.27，Windows 未测",
                    "entities": [{"id": pid}],
                },
            ])).run_once(limit=20)

            # Revoke memory:read from beta mid-pagination -> old cursor fails with cursor_invalid
            upd = await web.post("/api/admin/connections/update", json={
                "name": "beta", "scopes": ["work:read", "work:write"],
            })
            assert upd.status_code == 200, upd.text
            revoked = await reader.call_tool("recall", {
                "project": "Album", "mode": "user_inputs", "limit": 2, "cursor": p1["next_cursor"],
            })
            assert revoked.is_error and "cursor_invalid" in revoked.content[0].text
            fb = await call(reader, "recall", project="Album", mode="user_inputs")
            assert fb["user_inputs"] == [] and any(g["type"] == "user_inputs_unavailable" for g in fb["gaps"])

            # Restrict beta to Album write, verify B finds A's unfinished assist need, executes and reports back
            await restrict(web, "beta", pid, "write")
            ho_b = await call(reader, "get_handoff", entity_id=pid)
            assert len(ho_b["next"]) == 1 and "Windows 实机验证" in ho_b["next"][0]["statement"]
            next_id = ho_b["next"][0]["id"]
            win_item = {
                "type": "progress",
                "topic_key": "verification:windows",
                "statement": "Windows 实机验证 v1.7.27 通过（隔离环境）",
                "event_at": to_iso(t0 + timedelta(minutes=29)),
                "entities": [{"kind": "project", "id": pid}],
            }
            rep_b1 = await call(reader, "report", items=[win_item])
            rep_b2 = await call(reader, "report", items=[win_item])
            assert rep_b1["items"][0]["fact_id"] and rep_b2["duplicate"] is True
            await call(reader, "update_fact", fact_id=next_id, state="done", reason="Windows 验证已完成")

        # Writer A checks handoff and sees B's verification and completed item (history preserved)
        async with client(True) as writer:
            ho_a = await call(writer, "get_handoff", entity_id=pid)
            assert not ho_a["next"]
            assert any("Windows 实机验证 v1.7.27 通过" in v["statement"] for v in ho_a["verification"])
            assert any(c["id"] == next_id and c["state"] == "done" for c in ho_a["completed"])
            hist = await call(writer, "query_facts", entity_id=pid, include_closed=True, text="Windows")
            assert any(h["id"] == next_id and h["state"] == "done" for h in hist["hits"])
            assert other != pid
