"""跨客户端工作交接、事件时间线重放、结构化画像与同步策略 MCP 端到端测试。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from mcp import Client

from locket_server.mcp_server import build_mcp
from locket_server.service import MemoryService
from locket_server.store import Principal, Store

SH = ZoneInfo("Asia/Shanghai")
T0 = datetime(2026, 12, 7, 2, 0, tzinfo=UTC)  # 上海 10:00
T1 = datetime(2026, 12, 7, 7, 0, tzinfo=UTC)  # 上海 15:00
NOW = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)  # 上海 18:00


def payload(result) -> dict:  # noqa: ANN001
    assert not result.is_error, result.content
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


def error_text(result) -> str:  # noqa: ANN001
    assert result.is_error
    return result.content[0].text


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


@pytest.fixture
def service(store: Store) -> MemoryService:
    sys_src = store.ensure_source("locket", "system")
    store.add_memory(sys_src, "profile", "长期画像：后端工程师", created_at=T0)
    store.add_memory(sys_src, "summary", "早会纪要：确定 v11 权限方案", created_at=T0)
    return MemoryService(store, SH, status_fn=lambda: {"serve": {"running": True}}, now_fn=lambda: NOW)


async def test_cross_client_handoff_and_out_of_order_replay_over_mcp(service: MemoryService, store: Store) -> None:
    store.add_token(
        "claude-code",
        ["profile:read", "profile:write", "work:read", "work:write", "delete:own"],
        client="claude-code",
    )
    store.upsert_sync_config(
        "claude-code",
        sync_on_turn=True,
        sync_scheduled=True,
        schedule_times=["12:00", "20:00"],
        sync_profile_auto=True,
    )
    store.add_token("codex", ["work:read", "work:write"], client="codex")

    p_claude = Principal("claude-code", frozenset({"profile:read", "profile:write", "work:read", "work:write", "delete:own"}))
    p_codex = Principal("codex", frozenset({"work:read", "work:write"}))
    mcp_claude = build_mcp(service, store.verify_token, p_claude)
    mcp_codex = build_mcp(service, store.verify_token, p_codex)

    async with Client(mcp_claude) as c_claude:
        perms = payload(await c_claude.call_tool("get_my_permissions", {}))
        assert perms["categories"]["work"] == {"read": True, "write": True}
        assert perms["categories"]["memory"] == {"read": False, "write": False}
        assert perms["sync_policy"]["sync_on_turn"] is True
        assert perms["sync_policy"]["schedule_times"] == ["12:00", "20:00"]

        # 上报 15:00 的进展与偏好
        res_upd = payload(
            await c_claude.call_tool(
                "report_work_progress",
                {
                    "project": "Locket",
                    "repo": "git@github.com:u/locket.git",
                    "path": "~/code/locket",
                    "summary": "完成 MCP 新工具注册与权限矩阵",
                    "stage": "testing",
                    "goal": "实现跨客户端工作记忆共享",
                    "decisions": [{"key": "cache_ttl", "text": "ESP32 缓存 3 小时"}],
                    "completed": ["service.py 细粒度权限改造"],
                    "blockers": ["待补全端到端测试"],
                    "next_steps": ["运行 pytest 验证"],
                    "where": "~/code/locket (branch main)",
                    "occurred_at": T1.isoformat(),
                    "event_id": "evt-claude-1",
                },
            )
        )
        assert res_upd["status"] == "created" and res_upd["is_backfill"] is True  # 15:00 < 18:00 - 15m
        claude_upd_id = res_upd["update_id"]

        res_prof = payload(
            await c_claude.call_tool(
                "report_user_profile",
                {
                    "facts": [
                        {
                            "category": "tech_stack",
                            "key": "pkg_mgr",
                            "statement": "Python 项目使用 uv 管理依赖",
                            "project": "locket",
                            "confidence": 0.9,
                            "evidence": "用户多次使用 uv run",
                            "observed_at": T1.isoformat(),
                        }
                    ]
                },
            )
        )
        assert res_prof["count"] == 1
        fact_id = res_prof["results"][0]["fact"]["id"]

        # 未来时间防线
        future_err = error_text(
            await c_claude.call_tool(
                "report_work_progress",
                {"project": "Locket", "summary": "未来时间", "occurred_at": (NOW + timedelta(minutes=10)).isoformat()},
            )
        )
        assert "5 分钟" in future_err
        future_prof_err = error_text(
            await c_claude.call_tool(
                "report_user_profile",
                {"facts": [{"category": "goal", "statement": "未来目标", "observed_at": (NOW + timedelta(minutes=10)).isoformat()}]},
            )
        )
        assert "5 分钟" in future_prof_err

    # codex 上报更早时间 (10:00) 的补录进展，并拉取交接上下文
    async with Client(mcp_codex) as c_codex:
        backfill = payload(
            await c_codex.call_tool(
                "report_work_progress",
                {
                    "project": "Locket-Backup",
                    "repo": "https://github.com/u/locket.git/",
                    "summary": "初始化数据库表结构",
                    "stage": "planning",
                    "decisions": [{"key": "cache_ttl", "text": "ESP32 缓存 1 小时"}],
                    "next_steps": ["写 service.py"],
                    "where": "/tmp/old-worktree",
                    "occurred_at": T0.isoformat(),
                    "report_kind": "digest",
                },
            )
        )
        assert backfill["project_id"] == res_upd["project_id"]
        assert backfill["is_backfill"] is True
        codex_upd_id = backfill["update_id"]

        # codex 仅有 work 权限，get_handoff_context 不得泄露 profile 或 recent_memory
        handoff_codex = payload(
            await c_codex.call_tool(
                "get_handoff_context",
                {
                    "repo": "https://github.com/u/locket.git",
                    "include_profile": True,
                    "include_work": True,
                    "include_recent_memory": True,
                },
            )
        )
        assert "profile" not in handoff_codex
        assert "recent_memory" not in handoff_codex
        matched = handoff_codex["work"]["matched_project"]
        assert matched["stage"] == "testing"
        assert matched["last_client"] == "claude-code"
        assert matched["next_steps"] == ["运行 pytest 验证"]
        assert matched["decisions"][0]["text"] == "ESP32 缓存 3 小时"
        # chronological updates: T0 在前，T1 在后
        assert [u["source_name"] for u in handoff_codex["work"]["updates"]] == ["codex", "claude-code"]

        state = payload(
            await c_codex.call_tool("get_project_state", {"project": "locket", "include_superseded": True})
        )
        assert state["project"]["decisions"][0]["history"][0]["text"] == "ESP32 缓存 1 小时"
        assert len(payload(await c_codex.call_tool("list_projects", {}))["projects"]) == 1
        assert len(payload(await c_codex.call_tool("find_activity", {"project": "locket"}))["items"]) == 2

    # claude-code 拉取交接（含 profile，不含无权的 recent_memory），确认同步并测试删除隔离
    async with Client(mcp_claude) as c_claude:
        handoff_claude = payload(
            await c_claude.call_tool(
                "get_handoff_context",
                {"path": "~/code/locket", "include_profile": True, "include_recent_memory": True},
            )
        )
        assert handoff_claude["profile"]["narrative"] == "长期画像：后端工程师"
        assert len(handoff_claude["profile"]["facts"]) == 1
        assert handoff_claude["work"]["matched_project"]["slug"] == "locket"
        assert "recent_memory" not in handoff_claude

        prof_filtered = payload(
            await c_claude.call_tool("get_profile", {"category": "tech_stack", "project": "locket"})
        )
        assert [f["fact_key"] for f in prof_filtered["facts"]] == ["pkg_mgr"]

        ack = payload(
            await c_claude.call_tool(
                "ack_sync_status",
                {"mode": "scheduled", "schedule_confirmed": True, "note": "cron active"},
            )
        )
        assert ack["client_sync_state"] == "active" and ack["schedule_confirmed_at"] is not None

        # delete:own 不能删 codex 的进展，但能删自己的
        deny_del = error_text(await c_claude.call_tool("delete_work_update", {"update_id": codex_upd_id}))
        assert "delete:any" in deny_del
        assert payload(await c_claude.call_tool("delete_work_update", {"update_id": claude_upd_id}))["deleted"] == 1
        assert payload(await c_claude.call_tool("delete_profile_fact", {"fact_id": fact_id}))["deleted"] == 1

    # 拥有 memory:read 的客户端在 include_recent_memory=True 时能拿回摘要
    mcp_mem = build_mcp(service, store.verify_token, Principal("mem", frozenset({"memory:read"})))
    async with Client(mcp_mem) as c_mem:
        handoff_mem = payload(
            await c_mem.call_tool(
                "get_handoff_context",
                {"include_profile": True, "include_work": True, "include_recent_memory": True},
            )
        )
        assert "profile" not in handoff_mem and "work" not in handoff_mem
        assert len(handoff_mem["recent_memory"]) == 1
