"""Tests for stateless HTTPS+JSON Skill compatibility API (/api/skill/*) and /skills/*/SKILL.md serving."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from locket_server.admin import OWNER, AdminService
from locket_server.app import Runtime, build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.config import load_config


@pytest.fixture
def runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Runtime]:
    monkeypatch.setenv("LOCKET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LOCKET_CONFIG", str(tmp_path / "locket.toml"))
    (tmp_path / "locket.toml").write_text("", encoding="utf-8")
    rt = build_runtime(load_config(), asr=FakeASR(), chat=None)
    rt.admin = AdminService(rt.store, rt)
    yield rt
    rt.store.close()


def _client(rt: Runtime) -> TestClient:
    return TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 5000))


def test_skill_markdown_routes(runtime: Runtime) -> None:
    with _client(runtime) as c:
        resp = c.get("/skills/locket-http/SKILL.md")
        assert resp.status_code == 200
        assert "text/markdown" in resp.headers["content-type"]
        assert "/api/skill/tools" in resp.text
        assert "get_my_permissions" in resp.text

        assert c.get("/skills/locket/SKILL.md").status_code == 200
        assert c.get("/skills/locket-admin/SKILL.md").status_code == 200
        assert c.get("/skills/unknown/SKILL.md").status_code == 404
        assert c.get("/skills/../server/pyproject.toml/SKILL.md").status_code == 404


def test_skill_api_auth_and_tool_discovery(runtime: Runtime) -> None:
    read_tok = runtime.store.add_token("reader", ["work:read", "commitments:read"], client="skill-agent", via="public")
    write_tok = runtime.store.add_token("writer", ["work:write"], client="xiaodou", via="public")
    revoked_tok = runtime.store.add_token("old", ["work:read"], client="skill-agent", via="public")
    runtime.store.revoke_token("old")

    with _client(runtime) as c:
        assert c.get("/api/skill/tools").status_code == 401
        assert c.get("/api/skill/permissions").status_code == 401
        assert c.post("/api/skill/tools/get_my_permissions", json={}).status_code == 401
        assert c.post("/api/skill/call", json={"tool": "get_my_permissions"}).status_code == 401
        assert c.get("/api/skill/tools", headers={"Authorization": "Bearer invalid"}).status_code == 401
        assert c.get("/api/skill/tools", headers={"Authorization": f"Bearer {revoked_tok}"}).status_code == 401

        r = c.get("/api/skill/tools", headers={"Authorization": f"Bearer {read_tok}"})
        assert r.status_code == 200
        body = r.json()
        assert body["principal"] == "reader"
        assert body["api_base"] == "/api/skill"
        names = [t["name"] for t in body["tools"]]
        assert set(names) == set(body["allowed_tools"])
        assert "get_my_permissions" in names and "list_todos" in names and "get_handoff" in names
        assert "report" not in names and "create_todo" not in names and "get_settings" not in names
        for tool in body["tools"]:
            assert isinstance(tool["parameters"], dict)

        w = c.get("/api/skill/tools", headers={"Authorization": f"Bearer {write_tok}"})
        assert w.status_code == 200
        w_names = w.json()["allowed_tools"]
        assert "report" in w_names and "query_facts" not in w_names


def test_skill_api_permissions_progress_and_invocations(runtime: Runtime) -> None:
    tok = runtime.store.add_token(
        "xd",
        ["work:read", "work:write", "commitments:read", "commitments:write"],
        client="skill-agent",
        via="public",
    )
    headers = {"Authorization": f"Bearer {tok}"}

    with _client(runtime) as c:
        # GET permissions shortcut updates connection progress
        p1 = c.get("/api/skill/permissions?lang=zh", headers=headers)
        assert p1.status_code == 200
        data1 = p1.json()
        assert data1["principal"] == "xd"
        assert "skills/locket-http" in data1["instructions"]
        owner_p = runtime.store.verify_token(tok)
        assert owner_p is not None
        assert runtime.admin is not None
        from locket_server.admin import OWNER
        prog1 = runtime.admin.connection_progress(OWNER, "xd")
        assert prog1["connected"] is True and prog1["policy_confirmed"] is False

        # Confirm policy via POST /api/skill/tools/get_my_permissions
        p2 = c.post(
            "/api/skill/tools/get_my_permissions",
            headers=headers,
            json={"lang": "zh", "known_policy_version": data1["policy_version"]},
        )
        assert p2.status_code == 200
        assert p2.json()["policy_unchanged"] is True
        prog2 = runtime.admin.connection_progress(OWNER, "xd")
        assert prog2["policy_confirmed"] is True

        # Empty body on no-arg / optional-arg tool works
        listed_empty = c.post("/api/skill/tools/list_todos", headers=headers, content=b"")
        assert listed_empty.status_code == 200
        assert listed_empty.json()["items"] == []

        # Create todo via /api/skill/tools/create_todo
        created = c.post(
            "/api/skill/tools/create_todo",
            headers=headers,
            json={"statement": "Verify HTTP Skill flow", "category": "my_todos"},
        )
        assert created.status_code == 200
        assert created.json()["todo"]["text"] == "Verify HTTP Skill flow"

        # Read back via /api/skill/call alias
        listed = c.post(
            "/api/skill/call",
            headers=headers,
            json={"tool": "list_todos", "arguments": {"category": "my_todos", "status": "open"}},
        )
        assert listed.status_code == 200
        assert any(i["text"] == "Verify HTTP Skill flow" for i in listed.json()["items"])

        # Report structured progress item
        reported = c.post(
            "/api/skill/tools/report",
            headers=headers,
            json={"items": [{"type": "progress", "statement": "HTTP Skill smoke test done", "entities": [{"kind": "project", "name": "Locket"}]}]},
        )
        assert reported.status_code == 200
        assert reported.json()["organize"] in {"pending", "done"}

        # Error mappings: unknown tool -> 404, unauthorized tool -> 403, invalid input -> 400
        assert c.post("/api/skill/tools/no_such_tool", headers=headers, json={}).status_code == 404
        denied = c.post("/api/skill/tools/get_settings", headers=headers, json={})
        assert denied.status_code == 403
        assert denied.json()["code"] == "permission_denied"
        bad_json = c.post("/api/skill/tools/list_todos", headers=headers, json=[1, 2, 3])
        assert bad_json.status_code == 400
        bad_arg = c.post("/api/skill/tools/create_todo", headers=headers, json={})
        assert bad_arg.status_code == 400
        missing_tool = c.post("/api/skill/call", headers=headers, json={"arguments": {}})
        assert missing_tool.status_code == 400

        # Denied call was recorded in agent_calls audit table
        events = runtime.store._query(
            "SELECT c.tool, c.outcome FROM agent_calls c JOIN tokens t ON t.id=c.token_id "
            "WHERE t.name=? ORDER BY c.id DESC",
            ("xd",),
        )
        assert any(row["tool"] == "get_settings" and row["outcome"] == "denied" for row in events)


def test_skill_client_connections_and_legacy_compat(runtime: Runtime) -> None:
    from locket_server.admin import OWNER
    assert runtime.admin is not None

    skill_conn = runtime.admin.create_connection(OWNER, "skill-agent", ["work:read", "work:write"], via="local", name="my-skill")
    assert skill_conn["url"].endswith("/api/skill")
    assert skill_conn["setup"]["transport"] == "skill"
    assert skill_conn["setup"]["skill_url"].endswith("/skills/locket-http/SKILL.md")
    assert "skills/locket-http/SKILL.md" in skill_conn["setup"]["skill_repo_url"]
    assert "json" not in skill_conn["setup"] and "stdio" not in skill_conn["setup"]
    assert "/skills/locket-http/SKILL.md" in skill_conn["generated_prompt"]["zh"]
    assert "/api/skill/tools/get_my_permissions" in skill_conn["generated_prompt"]["en"]

    today_conn = runtime.admin.create_connection(OWNER, "today", ["work:read"], via="local", name="my-today")
    assert today_conn["url"].endswith("/mcp")
    assert "json" in today_conn["setup"]

    xd_conn = runtime.admin.create_connection(OWNER, "xiaodou", ["work:read"], via="local", name="my-xd")
    assert xd_conn["url"].endswith("/api/skill")
    assert xd_conn["setup"]["transport"] == "skill"


def _parse_mcp_response(resp) -> dict:  # noqa: ANN001
    import json

    ctype = resp.headers.get("content-type", "")
    if "text/event-stream" in ctype:
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                raw = line[5:].strip()
                if raw:
                    return json.loads(raw)
        raise AssertionError(f"Empty SSE response: {resp.text!r}")
    return resp.json()


def test_mcp_http_and_skill_api_coexist_without_interference(runtime: Runtime) -> None:
    import json

    assert runtime.admin is not None
    scopes = ["work:read", "work:write", "commitments:read", "commitments:write"]
    muse_tok = runtime.store.add_token("muse-agent", scopes, client="muse", via="local")
    skill_tok = runtime.store.add_token("skill-only", scopes, client="skill-agent", via="local")
    runtime.store.add_token("legacy-doubao", ["work:read"], client="doubao-work", via="local")
    runtime.store.add_token("legacy-xd", ["work:read"], client="xiaodou", via="local")

    mcp_headers = {
        "Authorization": f"Bearer {muse_tok}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    skill_headers = {"Authorization": f"Bearer {skill_tok}"}

    with _client(runtime) as c:
        # Unauthenticated /mcp still returns 401
        assert c.post("/mcp", json={"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}}).status_code == 401

        # Real Streamable HTTP MCP handshake
        init_resp = c.post(
            "/mcp",
            headers=mcp_headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "muse-test", "version": "1.0"},
                },
            },
        )
        assert init_resp.status_code == 200, init_resp.text
        session_id = init_resp.headers.get("mcp-session-id")
        if session_id:
            mcp_headers["Mcp-Session-Id"] = session_id
        init_body = _parse_mcp_response(init_resp)
        assert "result" in init_body

        notif = c.post(
            "/mcp",
            headers=mcp_headers,
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        assert notif.status_code in {200, 202, 204}

        # Verify MCP tools/list and get_my_permissions stay MCP-specific
        list_resp = _parse_mcp_response(
            c.post("/mcp", headers=mcp_headers, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        )
        tool_names = [t["name"] for t in list_resp["result"]["tools"]]
        assert "get_my_permissions" in tool_names and "create_todo" in tool_names and "list_todos" in tool_names

        perm_resp = _parse_mcp_response(
            c.post(
                "/mcp",
                headers=mcp_headers,
                json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_my_permissions", "arguments": {"lang": "zh"}}},
            )
        )
        mcp_perms = json.loads(perm_resp["result"]["content"][0]["text"])
        assert mcp_perms["principal"] == "muse-agent"
        assert "MCP" in mcp_perms["instructions"] and "skills/locket-http" not in mcp_perms["instructions"]

        # Create todo via MCP
        mcp_create = _parse_mcp_response(
            c.post(
                "/mcp",
                headers=mcp_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "create_todo", "arguments": {"statement": "Created via MCP", "category": "my_todos"}},
                },
            )
        )
        assert not mcp_create["result"].get("isError")

        # Interleave Skill API calls on the exact same app instance
        s_tools = c.get("/api/skill/tools", headers=skill_headers)
        assert s_tools.status_code == 200 and set(s_tools.json()["allowed_tools"]) == set(tool_names)
        s_perms = c.get("/api/skill/permissions?lang=zh", headers=skill_headers)
        assert s_perms.status_code == 200
        assert s_perms.json()["principal"] == "skill-only"
        assert "skills/locket-http" in s_perms.json()["instructions"]

        # Todo created via MCP is visible via Skill API
        s_list = c.post("/api/skill/tools/list_todos", headers=skill_headers, json={"category": "my_todos", "status": "open"})
        assert s_list.status_code == 200
        assert any(i["text"] == "Created via MCP" for i in s_list.json()["items"])

        # Create todo via Skill API
        s_create = c.post(
            "/api/skill/tools/create_todo",
            headers=skill_headers,
            json={"statement": "Created via Skill", "category": "my_todos"},
        )
        assert s_create.status_code == 200

        # Active MCP session keeps working after Skill API calls and sees the Skill todo
        mcp_list = _parse_mcp_response(
            c.post(
                "/mcp",
                headers=mcp_headers,
                json={"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "list_todos", "arguments": {"category": "my_todos", "status": "open"}}},
            )
        )
        mcp_items = json.loads(mcp_list["result"]["content"][0]["text"])["items"]
        texts = {i["text"] for i in mcp_items}
        assert {"Created via MCP", "Created via Skill"} <= texts

        # Legacy doubao-work (MCP) and xiaodou (Skill) connections still work on detail & rotate
        doubao_detail = runtime.admin.get_connection_detail(OWNER, "legacy-doubao")
        assert doubao_detail["url"].endswith("/mcp")
        doubao_rot = runtime.admin.rotate_connection(OWNER, "legacy-doubao")
        assert doubao_rot["url"].endswith("/mcp") and "json" in doubao_rot["setup"]

        xd_detail = runtime.admin.get_connection_detail(OWNER, "legacy-xd")
        assert xd_detail["url"].endswith("/api/skill")
        xd_rot = runtime.admin.rotate_connection(OWNER, "legacy-xd")
        assert xd_rot["url"].endswith("/api/skill") and xd_rot["setup"]["transport"] == "skill"
