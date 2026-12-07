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
            "scopes": ["work:read", "admin", "delete:any"],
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

        assert "work:read" in _err(await c_codex.call_tool("list_projects", {}))
        assert "transcript:read" in _err(await c_codex.call_tool("search_memory", {"query": "密码", "kind": "segment"}))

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

    # 3. 跨客户端 A -> B -> C 交接 + 严格事件时间线（后上传的 10:00 旧记忆不得覆盖 15:00 新状态）
    claude_p = rt.store.verify_token(claude_tok)
    cursor_p = rt.store.verify_token(cursor_tok)
    assert claude_p and cursor_p

    # 先由 claude-code 在 15:00 写入最新决定（3小时）与最新偏好
    async with Client(build_mcp(rt.service, rt.store.verify_token, claude_p)) as c_claude:
        res_15 = _payload(await c_claude.call_tool("report_work_progress", {
            "project": "Demo Repo",
            "repo": "git@github.com:u/demo.git",
            "summary": "将 ESP32 离线缓存改成 3 小时并进入测试",
            "stage": "testing",
            "goal": "完成多 Agent 交接闭环",
            "decisions": [{"key": "cache_ttl", "text": "ESP32 离线缓存设为 3 小时"}],
            "next_steps": ["运行集成测试"],
            "where": "~/code/demo (branch main)",
            "session_id": "s-claude",
            "turn_id": "t-1",
            "occurred_at": T15.isoformat(),
        }))
        assert res_15["status"] == "created"
        claude_upd_id = res_15["update_id"]

        # 同一 session+turn 定时补漏去重
        res_dup = _payload(await c_claude.call_tool("report_work_progress", {
            "project": "Demo Repo",
            "repo": "https://github.com/u/demo.git",
            "summary": "定时补漏：将 ESP32 离线缓存改成 3 小时并进入测试",
            "report_kind": "digest",
            "session_id": "s-claude",
            "turn_id": "t-1",
            "occurred_at": T15.isoformat(),
        }))
        assert res_dup["status"] == "deduplicated"
        assert res_dup["update_id"] == claude_upd_id

        # 15:00 偏好：Python 使用 uv
        await c_claude.call_tool("report_user_profile", {
            "facts": [{
                "category": "tech_stack",
                "key": "pkg_mgr",
                "statement": "Python 项目统一使用 uv",
                "observed_at": T15.isoformat(),
            }]
        })

    # 18:00 时，codex 补报 10:00 的早期记录（1 小时，stage=planning，偏好 poetry）
    async with Client(mcp_codex2) as c_codex:
        res_10 = _payload(await c_codex.call_tool("report_work_progress", {
            "project": "Demo-Local",
            "repo": "https://github.com/u/demo",
            "summary": "初始搭建脚手架，ESP32 缓存先设为 1 小时",
            "stage": "planning",
            "decisions": [{"key": "cache_ttl", "text": "ESP32 离线缓存设为 1 小时"}],
            "next_steps": ["初始化仓库"],
            "where": "/Users/dev/demo",
            "event_id": "codex-evt-10",
            "occurred_at": T10.isoformat(),
        }))
        assert res_10["status"] == "created"
        assert res_10["project_id"] == res_15["project_id"]
        assert res_10["is_backfill"] is True

        # 补报 10:00 的旧偏好，不能覆盖 15:00 的 uv
        pref_old = _payload(await c_codex.call_tool("report_user_profile", {
            "facts": [{
                "category": "tech_stack",
                "key": "pkg_mgr",
                "statement": "Python 项目使用 poetry",
                "observed_at": T10.isoformat(),
            }]
        }))
        assert pref_old["results"][0]["status"] == "backfill_superseded"

        # codex 尝试删除 claude-code 的进展：delete:own 必须被拒绝！
        assert "delete:any" in _err(await c_codex.call_tool("delete_work_update", {"update_id": claude_upd_id}))

        # codex 再写一条自己的临时记录，验证 delete:own 可以删自己的
        own_upd = _payload(await c_codex.call_tool("report_work_progress", {
            "project": "Demo Repo",
            "repo": "github.com/u/demo",
            "summary": "临时调试记录",
            "occurred_at": (T15 + timedelta(minutes=1)).isoformat(),
        }))
        del_own = _payload(await c_codex.call_tool("delete_work_update", {"update_id": own_upd["update_id"]}))
        assert del_own["deleted"] == 1

    # cursor（仅读）接手项目：必须看到 3 小时（active）、1 小时（superseded 历史）、stage=testing、uv 偏好、时间线 15:00 在 10:00 之前
    async with Client(build_mcp(rt.service, rt.store.verify_token, cursor_p)) as c_cursor:
        handoff = _payload(await c_cursor.call_tool("get_handoff_context", {
            "repo": "git@github.com:u/demo.git",
            "include_recent_memory": True,
        }))
        assert "recent_memories" not in handoff  # 无 memory:read 权限，不泄露私人语音
        ps = handoff["work"]["matched_project"]
        assert ps["stage"] == "testing"
        assert ps["next_steps"] == ["运行集成测试"]
        assert ps["decisions"][0]["text"] == "ESP32 离线缓存设为 3 小时"
        assert any(f["statement"] == "Python 项目统一使用 uv" for f in handoff["profile"]["facts"])

        full_state = _payload(await c_cursor.call_tool("get_project_state", {
            "project": ps["slug"],
            "include_timeline": True,
            "include_superseded": True,
        }))
        assert full_state["project"]["decisions"][0]["history"][0]["text"] == "ESP32 离线缓存设为 1 小时"
        assert [u["occurred_at"] for u in full_state["updates"]] == [
            rt.service._local_iso(res_15["occurred_at"]),
            rt.service._local_iso(res_10["occurred_at"]),
        ]

    # 4. 内置大模型合并建议（不自动合并，用户确认后合并）
    # 再上报一个没有 repo 的同名相似项目 "demo-cli"
    async with Client(mcp_codex2) as c_codex:
        res_other = _payload(await c_codex.call_tool("report_work_progress", {
            "project": "demo-cli",
            "summary": "补充 Demo 项目命令行参数解析",
            "occurred_at": T18.isoformat(),
        }))
    assert res_other["project_id"] != res_15["project_id"]

    # 配置 FakeChatClient 让 WorkOrganizer 给出合并建议
    fake_llm = FakeChatClient([
        json.dumps({"current_summary": "Demo Repo 当前处于测试阶段，缓存设为 3 小时。", "conflicts": []}, ensure_ascii=False),
        json.dumps({"current_summary": "demo-cli 补充了命令行参数解析。", "conflicts": []}, ensure_ascii=False),
        json.dumps({
            "suggestions": [{
                "source_id": res_other["project_id"],
                "target_id": res_15["project_id"],
                "confidence": 0.91,
                "reason": "均属于同一 Demo 项目工作",
            }]
        }, ensure_ascii=False),
    ])
    assert rt.work_organizer is not None
    rt.work_organizer.chat = fake_llm

    org_res = web.post("/api/admin/projects/organize", headers=W, json={})
    assert org_res.status_code == 200, org_res.text
    assert org_res.json()["suggestions_created"] == 1

    # 验证此时两个项目尚未自动合并
    projs_before = web.get("/api/admin/projects").json()["items"]
    assert len(projs_before) == 2

    sug_list = web.get("/api/admin/projects/merge_suggestions?status=pending").json()["items"]
    assert len(sug_list) == 1
    sug_id = sug_list[0]["id"]

    # 用户确认合并
    merged = web.post(
        "/api/admin/projects/merge_suggestions/resolve",
        headers=W,
        json={"id": sug_id, "action": "accept"},
    )
    assert merged.status_code == 200, merged.text
    projs_after = web.get("/api/admin/projects").json()["items"]
    assert len(projs_after) == 1

    # 5. 验证 admin + delete:any 高敏令牌可以删除 claude-code 的记录
    ops_p = rt.store.verify_token(ops_tok)
    assert ops_p is not None
    async with Client(build_mcp(rt.service, rt.store.verify_token, ops_p)) as c_ops:
        del_any = _payload(await c_ops.call_tool("delete_work_update", {"update_id": claude_upd_id}))
        assert del_any["deleted"] == 1
