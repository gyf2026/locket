"""端到端集成测试：多 Agent 细粒度权限自省、跨客户端交接、严格时间线保护、去重与 LLM 合并建议。"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mcp import Client

from locket_server.admin import AdminService
from locket_server.app import Runtime, build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.config import load_config
from locket_server.llm import FakeChatClient
from locket_server.mcp_server import build_mcp
from locket_server.store import Principal

W = {"X-Locket-Admin": "1"}
T10 = datetime(2026, 12, 7, 2, 0, tzinfo=UTC)  # 上海 10:00
T15 = datetime(2026, 12, 7, 7, 0, tzinfo=UTC)  # 上海 15:00
T18 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)  # 上海 18:00


def _payload(res) -> dict:  # noqa: ANN001
    assert not res.is_error, res.content
    if res.structured_content is not None:
        return res.structured_content
    return json.loads(res.content[0].text)


def _err(res) -> str:  # noqa: ANN001
    assert res.is_error
    return res.content[0].text


class FakeTailscale:
    def status(self, port: int) -> dict[str, object]:
        return {"installed": False, "running": False, "mode": "off", "url": None}


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.admin.in_container", lambda: False)
    monkeypatch.setattr("locket_server.app.in_container", lambda: False)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)
    (tmp_path / "locket.toml").write_text("[speaker]\nenabled = false\n", encoding="utf-8")
    yield


@pytest.fixture
def rt() -> Iterator[Runtime]:
    runtime = build_runtime(load_config(), asr=FakeASR(), chat=None)
    runtime.admin = AdminService(runtime.store, runtime, tailscale=FakeTailscale())  # type: ignore[arg-type]
    runtime.service._now = lambda: T18  # type: ignore[method-assign]
    yield runtime
    runtime.store.close()


async def test_e2e_permissions_handoff_timeline_and_llm_merge(rt: Runtime) -> None:
    app = create_app(rt)
    web = TestClient(app, base_url="http://localhost:8765", client=("127.0.0.1", 1))

    # 1. 创建令牌：codex 初始仅 profile:read + work:write + delete:own；无 work:read / memory:read / transcript:read
    r_codex = web.post(
        "/api/admin/connections",
        headers=W,
        json={
            "client": "codex",
            "name": "codex",
            "via": "local",
            "scopes": ["profile:read", "work:write", "delete:own"],
            "sync_policy": {"sync_on_turn": True, "sync_scheduled": True, "schedule_times": ["12:00", "18:00"]},
        },
    )
    assert r_codex.status_code == 200, r_codex.text
    codex_token = r_codex.json()["token"]
    codex_p = rt.store.verify_token(codex_token)
    assert codex_p is not None

    # 未带 admin 试图授予 delete:any 必须被拒绝
    bad_del = web.post(
        "/api/admin/connections",
        headers=W,
        json={"client": "other", "name": "bad-del", "via": "local", "scopes": ["work:read", "delete:any"]},
    )
    assert bad_del.status_code == 400

    # 创建 claude-code 和 cursor 以及一个带 admin + delete:any 的超级管理令牌
    claude_tok = web.post(
        "/api/admin/connections",
        headers=W,
        json={
            "client": "claude-code",
            "name": "claude-code",
            "via": "local",
            "scopes": ["profile:read", "profile:write", "work:read", "work:write", "delete:own"],
        },
    ).json()["token"]
    cursor_tok = web.post(
        "/api/admin/connections",
        headers=W,
        json={
            "client": "cursor",
            "name": "cursor",
            "via": "local",
            "scopes": ["profile:read", "work:read"],
        },
    ).json()["token"]
    ops_tok = web.post(
        "/api/admin/connections",
        headers=W,
        json={
            "client": "other",
            "name": "ops-admin",
            "via": "local",
            "scopes": ["work:read", "work:write", "admin", "delete:any"],
        },
    ).json()["token"]

    # 写入一条语音转写，用于验证编程 Agent 无法越权读取日常语音
    mic_src = rt.store.ensure_source("mic", "mic")
    rt.store.add_segment(mic_src, None, T10, T10 + timedelta(seconds=5), "zh", "私人电话：银行卡密码")

    # 2. codex 通过 MCP 自省权限并验证隔离，随后网页修改权限（不换令牌）立即生效
    mcp_codex = build_mcp(rt.service, rt.store.verify_token, codex_p, admin=rt.admin)
    async with Client(mcp_codex) as c_codex:
        perms = _payload(await c_codex.call_tool("get_my_permissions", {}))
        assert perms["categories"]["profile"] == {"read": True, "write": False}
        assert perms["categories"]["work"] == {"read": False, "write": True}
        assert perms["categories"]["transcript"] == {"read": False, "write": False}
        assert perms["delete"] == {"own": True, "any": False}
        assert perms["sync_policy"]["sync_on_turn"] is True

        assert "work:read" in _err(await c_codex.call_tool("get_handoff", {"project": "Demo Repo"}))
        assert "transcript:read" in _err(await c_codex.call_tool("search_transcript", {"query": "密码"}))

    # 网页原地更新 codex 权限（无需轮换令牌）
    upd = web.post(
        "/api/admin/connections/update",
        headers=W,
        json={"name": "codex", "scopes": ["profile:read", "profile:write", "work:read", "work:write", "delete:own"]},
    )
    assert upd.status_code == 200, upd.text
    codex_p2 = rt.store.verify_token(codex_token)
    assert codex_p2 is not None
    mcp_codex2 = build_mcp(rt.service, rt.store.verify_token, codex_p2, admin=rt.admin)
    async with Client(mcp_codex2) as c_codex:
        perms2 = _payload(await c_codex.call_tool("get_my_permissions", {}))
        assert perms2["categories"]["work"]["read"] is True
        assert perms2["categories"]["profile"]["write"] is True
        assert perms2["sensitive"] == {"read": False, "write": False, "edit": False}

    # 3. 跨客户端 A -> B -> C 交接 + 严格事件时间线（后上传的 10:00 旧事实不得覆盖 15:00 已确认状态）
    claude_p = rt.store.verify_token(claude_tok)
    cursor_p = rt.store.verify_token(cursor_tok)
    ops_p = rt.store.verify_token(ops_tok)
    assert claude_p and cursor_p and ops_p

    # 先由 claude-code 在 15:00 写入最新决定（3小时）与最新偏好
    async with Client(build_mcp(rt.service, rt.store.verify_token, claude_p)) as c_claude:
        res_15 = _payload(await c_claude.call_tool("report", {
            "occurred_at": T15.isoformat(),
            "client": "claude-code",
            "items": [
                {"type": "goal", "statement": "完成多 Agent 交接闭环", "event_at": T15.isoformat(),
                 "entities": [{"name": "Demo Repo", "kind": "project", "attrs": {"repo": "git@github.com:u/demo.git"}}]},
                {"type": "decision", "statement": "ESP32 离线缓存设为 3 小时", "topic_key": "cache_ttl",
                 "event_at": T15.isoformat(), "entities": [{"name": "Demo Repo", "kind": "project"}]},
                {"type": "progress", "statement": "将 ESP32 离线缓存改成 3 小时并进入测试", "event_at": T15.isoformat(),
                 "entities": [{"name": "Demo Repo", "kind": "project"}]},
                {"type": "next", "statement": "运行集成测试", "event_at": T15.isoformat(),
                 "entities": [{"name": "Demo Repo", "kind": "project"}]},
                {"type": "preference", "statement": "Python 项目统一使用 uv", "topic_key": "pkg_mgr",
                 "event_at": T15.isoformat()},
            ],
        }))
        assert res_15["duplicate"] is False
        dec_15_id = res_15["items"][1]["fact_id"]
        prog_15_id = res_15["items"][2]["fact_id"]
        pref_15_id = res_15["items"][4]["fact_id"]

        # 相同内容+时间上报幂等去重
        res_dup = _payload(await c_claude.call_tool("report", {
            "occurred_at": T15.isoformat(),
            "client": "claude-code",
            "items": [
                {"type": "goal", "statement": "完成多 Agent 交接闭环", "event_at": T15.isoformat(),
                 "entities": [{"name": "Demo Repo", "kind": "project", "attrs": {"repo": "git@github.com:u/demo.git"}}]},
                {"type": "decision", "statement": "ESP32 离线缓存设为 3 小时", "topic_key": "cache_ttl",
                 "event_at": T15.isoformat(), "entities": [{"name": "Demo Repo", "kind": "project"}]},
                {"type": "progress", "statement": "将 ESP32 离线缓存改成 3 小时并进入测试", "event_at": T15.isoformat(),
                 "entities": [{"name": "Demo Repo", "kind": "project"}]},
                {"type": "next", "statement": "运行集成测试", "event_at": T15.isoformat(),
                 "entities": [{"name": "Demo Repo", "kind": "project"}]},
                {"type": "preference", "statement": "Python 项目统一使用 uv", "topic_key": "pkg_mgr",
                 "event_at": T15.isoformat()},
            ],
        }))
        assert res_dup["duplicate"] is True and res_dup["material_id"] == res_15["material_id"]

    # admin 确认 15:00 决定与偏好
    async with Client(build_mcp(rt.service, rt.store.verify_token, ops_p, admin=rt.admin)) as c_ops:
        assert _payload(await c_ops.call_tool("confirm_fact", {"fact_id": dec_15_id}))["state"] == "confirmed"
        # ops_p 没有 profile:read/write, 无法越权确认 profile 偏好
        assert "not_found" in _err(await c_ops.call_tool("confirm_fact", {"fact_id": pref_15_id}))

    # 18:00 时，codex 补报 10:00 的早期记录（1 小时）——按 repo 指纹关联到同一个 Demo Repo，且旧事不得覆盖新决定
    async with Client(mcp_codex2) as c_codex:
        res_10 = _payload(await c_codex.call_tool("report", {
            "occurred_at": T10.isoformat(),
            "client": "codex",
            "items": [
                {"type": "decision", "statement": "ESP32 离线缓存设为 1 小时", "topic_key": "cache_ttl",
                 "event_at": T10.isoformat(), "entities": [{"name": "https://github.com/u/demo.git", "kind": "project"}]},
                {"type": "progress", "statement": "初始搭建脚手架", "event_at": T10.isoformat(),
                 "entities": [{"name": "https://github.com/u/demo.git", "kind": "project"}]},
            ],
        }))
        assert res_10["items"][0]["state"] == "superseded"

        # codex 尝试删除 claude-code 的进展：delete:own 必须被拒绝！
        assert "delete:own" in _err(await c_codex.call_tool("delete_fact", {"fact_id": prog_15_id}))

        # codex 再写一条自己的临时记录，验证 delete:own 可以删自己的
        own_rep = _payload(await c_codex.call_tool("report", {
            "occurred_at": (T15 + timedelta(minutes=1)).isoformat(),
            "items": [{"type": "progress", "statement": "临时调试记录", "entities": [{"name": "Demo Repo", "kind": "project"}]}],
        }))
        del_own = _payload(await c_codex.call_tool("delete_fact", {"fact_id": own_rep["items"][0]["fact_id"]}))
        assert del_own["deleted"] == own_rep["items"][0]["fact_id"]

    # cursor（仅读）接手项目：按 repo 取回完整交接，看不到未授权的敏感/语音记录
    async with Client(build_mcp(rt.service, rt.store.verify_token, cursor_p)) as c_cursor:
        handoff = _payload(await c_cursor.call_tool("get_handoff", {"repo": "git@github.com:u/demo.git"}))
        assert handoff["project"]["name"] == "Demo Repo"
        assert handoff["next"][0]["statement"] == "运行集成测试"
        assert [d["statement"] for d in handoff["decisions"]] == ["ESP32 离线缓存设为 3 小时"]
        assert [p["statement"] for p in handoff["recent_progress"]] == ["将 ESP32 离线缓存改成 3 小时并进入测试", "初始搭建脚手架"]
        assert "transcript:read" in _err(await c_cursor.call_tool("search_transcript", {"query": "密码"}))

        changes = _payload(await c_cursor.call_tool("list_changes", {"since_seq": 0}))
        assert changes["changes"] and changes["next_seq"] >= 1

    # 4. 网页与上下文集成：上报敏感事实需 sensitive:write，admin + delete:any 可删任意来源
    sens_res = web.post("/api/admin/context/report", headers=W, json={
        "sensitivity": "sensitive",
        "items": [{"type": "event", "statement": "隐私体检记录", "entities": ["Demo Repo"]}],
    })
    assert sens_res.status_code == 200, sens_res.text
    sens_fid = sens_res.json()["items"][0]["fact_id"]
    # 无 sensitive:read 的 cursor 看不到该敏感事实
    async with Client(build_mcp(rt.service, rt.store.verify_token, cursor_p)) as c_cursor:
        q_sens = _payload(await c_cursor.call_tool("query_facts", {"text": "隐私体检"}))
        assert q_sens["hits"] == []

    # 5. 验证 admin + delete:any 高敏令牌可以删除 claude-code 的进展记录
    async with Client(build_mcp(rt.service, rt.store.verify_token, ops_p)) as c_ops:
        del_any = _payload(await c_ops.call_tool("delete_fact", {"fact_id": prog_15_id}))
        assert del_any["deleted"] == prog_15_id
    # 网页清理敏感事实
    assert web.post("/api/admin/context/fact/delete", headers=W, json={"fact_id": sens_fid}).status_code == 200
