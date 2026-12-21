"""Tests for dynamic MCP policy push, global instructions, pending_actions diffing, piggyback auto-discovery, and MCP resources."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from locket_server import work_store
from locket_server.admin import AdminService, OwnerOnly
from locket_server.app import build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.config import load_config
from locket_server.connect import agent_prompt
from locket_server.mcp_server import build_mcp
from locket_server.service import MemoryService
from locket_server.store import SCHEMA_VERSION, Principal, Store
from locket_server.work_store import V11_TABLES_SQL

SH = ZoneInfo("Asia/Shanghai")
T0 = datetime(2026, 12, 8, 2, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 8, 4, 0, tzinfo=UTC)
OWNER = Principal("owner", frozenset({"owner", "admin", "read", "write", "delete"}))
AGENT_ADMIN = Principal("helper-admin", frozenset({"admin", "read", "write"}))


def _payload(result) -> dict:  # noqa: ANN001
    assert not result.is_error, result.content
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


def test_schema_v11_migrates_to_v12_preserving_sync_configs(tmp_path: Path) -> None:
    db = tmp_path / "v11.sqlite3"
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE sources (id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, kind TEXT NOT NULL, alias TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '');"
        "CREATE TABLE memories (id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL, created_at TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, title TEXT, details TEXT, topic TEXT NOT NULL DEFAULT '', person TEXT NOT NULL DEFAULT '', keyword TEXT NOT NULL DEFAULT '', covers_from TEXT, covers_to TEXT, confidence REAL, edited_at TEXT, edited_by TEXT, tags TEXT NOT NULL DEFAULT '{}');"
        "CREATE TABLE segments (id INTEGER PRIMARY KEY, audio_id INTEGER, source_id INTEGER NOT NULL, started_at TEXT NOT NULL, ended_at TEXT NOT NULL, language TEXT NOT NULL DEFAULT '', text TEXT NOT NULL, speaker TEXT NOT NULL DEFAULT 'other', speaker_label TEXT, speaker_confirmed INTEGER NOT NULL DEFAULT 0, heard_by TEXT);"
        "CREATE TABLE tokens (name TEXT PRIMARY KEY, hash TEXT NOT NULL, scopes TEXT NOT NULL, created_at TEXT NOT NULL, revoked_at TEXT, client TEXT NOT NULL DEFAULT '', via TEXT NOT NULL DEFAULT '', created_by TEXT NOT NULL DEFAULT '');"
        "CREATE TABLE admin_log (id INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '');"
        "CREATE TABLE memory_sources (memory_id INTEGER NOT NULL, source_id INTEGER NOT NULL, PRIMARY KEY (memory_id, source_id));"
        "CREATE TABLE commitment_states (memory_id INTEGER NOT NULL, category TEXT NOT NULL, item_key TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL, updated_by TEXT NOT NULL DEFAULT '', PRIMARY KEY (memory_id, category, item_key));"
    )
    for stmt in V11_TABLES_SQL.split(";"):
        sql = stmt.strip()
        if sql:
            conn.execute(sql)
    conn.execute(
        "INSERT INTO agent_sync_configs(token_name, sync_on_turn, sync_scheduled, schedule_times_json, updated_at)"
        " VALUES ('codex-main', 1, 1, '[\"12:00\", \"18:00\"]', '2026-12-08T01:00:00+00:00')"
    )
    conn.execute("PRAGMA user_version = 11")
    conn.commit()
    conn.close()

    migrated = Store(db, tmp_path / "audio")
    try:
        assert int(migrated._query("PRAGMA user_version")[0][0]) == SCHEMA_VERSION
        cfg = migrated.get_sync_config("codex-main")
        assert cfg["sync_on_turn"] is True and cfg["last_seen_policy_version"] == ""
        assert cfg["initial_sync_completed_at"] is None and cfg["initial_sync_scopes"] == []
        migrated.set_global_instructions(zh="统一使用简体中文回答。")
        assert migrated.get_global_instructions()["zh"] == "统一使用简体中文回答。"
    finally:
        migrated.close()


def test_global_instructions_owner_only_and_rest_api(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "locket.toml")
    cfg = cfg.__class__(**{**cfg.__dict__, "data_dir": tmp_path / "data", "config_path": tmp_path / "locket.toml"})
    rt = build_runtime(cfg, chat=None)
    admin = AdminService(rt.store, rt)
    with pytest.raises(OwnerOnly):
        admin.set_global_instructions(AGENT_ADMIN, zh="越权规则")
    with TestClient(create_app(rt), client=("127.0.0.1", 1), base_url="http://localhost:8765") as client:
        saved = client.post(
            "/api/admin/agents/global_instructions",
            json={"zh": "所有前端修改必须检查双语。", "en": "Verify i18n on UI edits."},
            headers={"X-Locket-Admin": "1"},
        )
        assert saved.status_code == 200
        assert saved.json()["zh"] == "所有前端修改必须检查双语。"
        got = client.get("/api/admin/agents/global_instructions")
        assert got.status_code == 200 and got.json()["en"] == "Verify i18n on UI edits."


async def test_dynamic_policy_piggyback_pending_actions_and_resources(
    store: Store, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store.add_token("codex-main", ["admin", "work:read", "work:write", "profile:read"], client="codex")
    store.upsert_sync_config(
        "codex-main",
        sync_on_turn=True,
        sync_scheduled=True,
        schedule_times=["12:00", "18:00"],
    )
    service = MemoryService(store, SH, status_fn=lambda: {"serve": {"running": True}}, now_fn=lambda: NOW)
    p = Principal("codex-main", frozenset({"admin", "work:read", "work:write", "profile:read"}))
    mcp = build_mcp(service, store.verify_token, p)

    async with Client(mcp) as client:
        # 1. Initial get_my_permissions delivers instructions, policy_version, and pending_actions (baseline read, history backfill and schedule configuration)
        h1 = _payload(await client.call_tool("get_my_permissions", {"lang": "zh"}))
        ver1 = h1["policy_version"]
        assert "sync_policy.sync_on_turn" in h1["instructions"]
        assert "结构化 `items`" in h1["instructions"] and "`report`" in h1["instructions"]
        assert "缺标题仍接收" in h1["reporting_guidance"]
        assert h1["sync_policy"]["sync_on_turn"] is True
        assert h1["sync_policy"]["sync_scheduled"] is True
        assert h1["sync_policy"]["sync_mode"] == "initial_full"
        assert h1["sync_policy"]["initial_sync_required"] is True
        assert h1["sync_policy"]["authorized_sync_scopes"] == {"read": ["profile", "work"], "write": ["work"]}
        pending_types = [act["type"] for act in h1["pending_actions"]]
        assert pending_types == ["initial_full_sync", "initial_history_backfill", "configure_schedule"]
        init_act = h1["pending_actions"][0]
        assert init_act["read_scopes"] == ["profile", "work"] and init_act["write_scopes"] == []
        assert "读完后调用" in init_act["message"]
        assert h1["pending_actions"][1]["write_scopes"] == ["work"]
        sched_act = h1["pending_actions"][2]
        assert sched_act["schedule_times"] == ["12:00", "18:00"]
        assert sched_act["timezone"] == "Asia/Shanghai"
        assert "已在接入消息中授权" in sched_act["message"]
        assert "如果客户端不支持定时任务，保留此待办" in sched_act["message"]

        # Calling with same known_policy_version skips repeating instructions
        h_cached = _payload(await client.call_tool("get_my_permissions", {"known_policy_version": ver1}))
        assert h_cached.get("policy_unchanged") is True
        assert "instructions" not in h_cached
        assert h_cached["reporting_rules_version"] == h1["reporting_rules_version"]

        # Confirm initial full sync -> transitions to incremental mode, sets baseline cursor, keeps configure_schedule
        ack_init = _payload(await client.call_tool("ack_sync_status", {"mode": "initial_full", "initial_sync_completed": True}))
        assert ack_init["sync_mode"] == "incremental"
        assert ack_init["initial_sync_required"] is False
        assert ack_init["initial_sync_completed_at"] is not None
        assert ack_init["last_sync_cursor"]
        assert ack_init["initial_sync_scopes"] == ["profile:read", "work:read"]
        assert ack_init["initial_history_backfill_required"] is True
        historical_ack = _payload(await client.call_tool("ack_sync_status", {
            "mode": "initial_history_backfill", "session_index_complete": True,
        }))
        assert historical_ack["initial_history_backfill_required"] is False

        # Confirm schedule -> pending_actions clears completely
        await client.call_tool("ack_sync_status", {"mode": "scheduled", "schedule_confirmed": True})
        p_cleared = _payload(await client.call_tool("get_my_permissions", {"known_policy_version": ver1}))
        assert p_cleared["pending_actions"] == [] and p_cleared.get("policy_unchanged") is True
        assert p_cleared["sync_policy"]["sync_mode"] == "incremental"
        assert p_cleared["sync_policy"]["sync_on_turn"] is True

        # Before any backend change, normal MCP tools do NOT carry _locket_update
        cur_ok = _payload(await client.call_tool("query_facts", {}))
        assert "_locket_update" not in cur_ok

        # 2. Owner updates Global Agent Instructions and schedule times mid-session
        store.set_global_instructions(zh="请优先记录每次架构决策。")
        store.upsert_sync_config("codex-main", sync_scheduled=True, schedule_times=["12:00", "21:00"])

        # Next normal tool call piggybacks _locket_update automatically!
        cur_notice = _payload(await client.call_tool("query_facts", {}))
        assert "_locket_update" in cur_notice
        assert cur_notice["_locket_update"]["has_pending_actions"] is True
        ver2 = cur_notice["_locket_update"]["policy_version"]
        assert ver2 != ver1

        # 3. Client refreshes via get_my_permissions -> receives new instructions + update_schedule diff
        refreshed = _payload(await client.call_tool("get_my_permissions", {"known_policy_version": ver1, "lang": "zh"}))
        assert refreshed["policy_version"] == ver2
        assert "请优先记录每次架构决策。" in refreshed["instructions"]
        assert refreshed["pending_actions"][0]["type"] == "update_schedule"
        assert refreshed["pending_actions"][0]["from"] == ["12:00", "18:00"]
        assert refreshed["pending_actions"][0]["to"] == ["12:00", "21:00"]

        # Subsequent normal call has no _locket_update noise once seen
        cur_clean = _payload(await client.call_tool("query_facts", {}))
        assert "_locket_update" not in cur_clean
        monkeypatch.setattr(work_store, "INSTRUCTIONS_VERSION", work_store.INSTRUCTIONS_VERSION + 1)
        new_rules = _payload(await client.call_tool("query_facts", {}))["_locket_update"]
        assert new_rules["policy_version"] != ver2
        assert new_rules["reporting_guidance"] == h1["reporting_guidance"]

        # 4. Disabling schedule triggers disable_schedule pending action
        store.upsert_sync_config("codex-main", sync_scheduled=False)
        dis = _payload(await client.call_tool("get_my_permissions", {}))
        assert dis["pending_actions"][0]["type"] == "disable_schedule"

        # 5. Native MCP resource templates & prompt work dynamically
        tmpls = await client.list_resource_templates()
        assert {"locket://instructions/{lang}", "locket://policy/{lang}"} <= {t.uri_template for t in tmpls.resource_templates}
        res_inst = await client.read_resource("locket://instructions/zh")
        assert "请优先记录每次架构决策。" in res_inst.contents[0].text
        res_pol = await client.read_resource("locket://policy/zh")
        pol_json = json.loads(res_pol.contents[0].text)
        assert pol_json["policy_version"]
        prompts = await client.list_prompts()
        assert "locket_rules" in {pr.name for pr in prompts.prompts}
        got_prompt = await client.get_prompt("locket_rules", {"lang": "zh"})
        assert "请优先记录每次架构决策。" in got_prompt.messages[0].content.text


async def test_first_mcp_call_delivers_rules_even_without_initial_sync(store: Store) -> None:
    store.add_token("settings-agent", ["admin"], client="cursor")
    store.set_global_instructions(en="Use the settings console for operational changes.")
    service = MemoryService(store, SH, status_fn=lambda: {"serve": {"running": True}}, now_fn=lambda: NOW)
    p = Principal("settings-agent", frozenset({"admin"}))
    async with Client(build_mcp(service, store.verify_token, p)) as client:
        result = _payload(await client.call_tool("get_status", {}))
        update = result["_locket_update"]
        assert not update["initial_sync_required"] and update["pending_actions"] == []
        assert "get_settings" in update["instructions"]
        assert "confirm_fact" not in update["allowed_tools"]
        assert "_locket_update" not in _payload(await client.call_tool("get_status", {}))
        permissions = _payload(await client.call_tool("get_my_permissions", {"lang": "en"}))
        assert permissions["principal"] == "settings-agent"
        assert "Use the settings console" in permissions["instructions"]


async def test_stdio_policy_uses_current_scopes_and_rejects_revoked_token(store: Store) -> None:
    token = store.add_token("stdio-agent", ["work:read", "work:write"], client="codex")
    service = MemoryService(store, SH)
    async with Client(build_mcp(service, store.verify_token, stdio_token=token)) as client:
        initial = _payload(await client.call_tool("get_my_permissions", {}))
        assert "report" in initial["allowed_tools"]

        assert "report" in {t.name for t in (await client.list_tools()).tools}
        store.update_token_scopes("stdio-agent", ["work:read"])
        assert "report" not in {t.name for t in (await client.list_tools()).tools}
        updated = _payload(await client.call_tool("query_facts", {}))["_locket_update"]
        assert "report" not in updated["allowed_tools"]
        report = await client.call_tool("report", {"items": [{"type": "progress", "statement": "Blocked"}]})
        assert report.is_error

        assert store.revoke_token("stdio-agent")
        assert not (await client.list_tools()).tools
        revoked = await client.call_tool("get_my_permissions", {})
        assert revoked.is_error and "token_invalid" in revoked.content[0].text


@pytest.mark.parametrize(
    ("remaining_scopes", "turn_off_schedule", "refresh_tool"),
    [
        (["work:read"], True, "query_facts"),
        (["work:read", "profile:write"], False, "query_facts"),
        (["admin"], False, "get_status"),
    ],
    ids=["read-only", "other-write-scope", "admin-only"],
)
async def test_revoke_work_write_sends_schedule_cleanup_and_accepts_ack(
    tmp_path: Path, remaining_scopes: list[str], turn_off_schedule: bool, refresh_tool: str,
) -> None:
    cfg = replace(load_config(tmp_path / "locket.toml"), data_dir=tmp_path / "data")
    rt = build_runtime(cfg, asr=FakeASR(), chat=None)
    app = create_app(rt)
    admin_headers = {"X-Locket-Admin": "1"}
    base = "http://localhost:8765"
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=base,
    ) as console:
        created = await console.post(
            "/api/admin/connections",
            json={
                "client": "codex", "name": "schedule-test", "scopes": [*remaining_scopes, "work:write"],
                "sync_policy": {"sync_scheduled": True, "schedule_times": ["18:00"]},
            },
            headers=admin_headers,
        )
        assert created.status_code == 200, created.text
        token = created.json()["token"]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"},
        ) as http, Client(streamable_http_client(f"{base}/mcp", http_client=http)) as agent:
            ack_tool = "ack_sync_status"
            enabled = {"mode": "scheduled", "schedule_confirmed": True, "applied_schedule_times": ["18:00"]}
            disabled = {"mode": "scheduled", "schedule_confirmed": False}
            before = _payload(await agent.call_tool("get_my_permissions", {}))
            assert "configure_schedule" in {item["type"] for item in before["pending_actions"]}
            assert _payload(await agent.call_tool(ack_tool, enabled))["applied_sync_scheduled"] is True

            changes = {"name": "schedule-test", "scopes": remaining_scopes}
            if turn_off_schedule:
                changes["sync_policy"] = {"sync_scheduled": False}
            response = await console.post("/api/admin/connections/update", json=changes, headers=admin_headers)
            assert response.status_code == 200, response.text
            update = _payload(await agent.call_tool(refresh_tool, {}))["_locket_update"]
            assert "work:write" not in update["scopes"]
            assert update["sync_policy"]["sync_scheduled"] is False
            assert ack_tool in update["allowed_tools"]
            actions = {item["type"]: item["message"] for item in update["pending_actions"]}
            assert "停用" in actions["disable_schedule"]
            assert "work:write" in actions["disable_schedule"]
            assert "schedule_confirmed=False" in actions["disable_schedule"]
            assert not {"configure_schedule", "update_schedule"} & actions.keys()

            assert (await agent.call_tool("report", {
                "items": [{"type": "progress", "statement": "Scheduled work report"}],
            })).is_error
            assert (await agent.call_tool(ack_tool, enabled)).is_error
            assert (await agent.call_tool(ack_tool, {**disabled, "initial_sync_completed": True})).is_error
            for _ in range(2):
                receipt = _payload(await agent.call_tool(ack_tool, disabled))
                assert receipt["applied_sync_scheduled"] is False
                assert receipt["schedule_confirmed_at"] is None
                assert receipt["applied_schedule_times"] is None
            final = _payload(await agent.call_tool("get_my_permissions", {}))
            assert not {"disable_schedule", "configure_schedule"} & {item["type"] for item in final["pending_actions"]}
            assert final["sync_policy"]["sync_scheduled"] is False


@pytest.mark.parametrize(
    "scopes", [
        ["profile:read", "work:read"],
        ["profile:read", "work:read", "work:write"],
        ["work:write"],
        ["admin", "profile:read", "work:read"],
        ["admin", "work:write"],
        ["transcript:write"],
    ],
    ids=["read-only", "read-write", "write-only", "admin-read-only", "admin-write-only", "transcript-write"],
)
async def test_initial_baseline_requires_admin(store: Store, scopes: list[str]) -> None:
    token = store.add_token("new-agent", scopes, client="cursor")
    store.upsert_sync_config("new-agent", sync_scheduled=True, sync_on_turn=True)
    service = MemoryService(store, SH, status_fn=lambda: {"serve": {"running": True}}, now_fn=lambda: NOW)
    mcp = build_mcp(service, store.verify_token, stdio_token=token)
    baseline_enabled = "admin" in scopes and "work:read" in scopes
    work_write = "work:write" in scopes

    async with Client(mcp) as client:
        if "work:read" in scopes:
            cur = _payload(await client.call_tool("query_facts", {}))
            assert cur["_locket_update"]["initial_sync_required"] == baseline_enabled

        perms = _payload(await client.call_tool("get_my_permissions", {"lang": "zh"}))
        assert perms["sync_policy"]["initial_full_sync_enabled"] == baseline_enabled
        assert perms["sync_policy"]["initial_sync_required"] == baseline_enabled
        assert perms["sync_policy"]["sync_mode"] == ("initial_full" if baseline_enabled else "incremental")
        assert perms["sync_policy"]["sync_scheduled"] == work_write
        assert perms["sync_policy"]["sync_on_turn"] == work_write
        assert ("首次全量、后续增量" in perms["instructions"]) == baseline_enabled
        if not baseline_enabled and "work:read" in scopes:
            assert "按当前任务需要查询" in perms["instructions"]
        tasks = {action["type"]: action for action in perms["pending_actions"]}
        assert ("configure_schedule" in tasks) == work_write
        assert ("initial_full_sync" in tasks) == baseline_enabled
        assert ("initial_history_backfill" in tasks) == work_write
        if work_write:
            task = tasks["initial_history_backfill"]
            assert task["since"] == "2026-11-08T12:00:00+08:00"
            assert task["until"] == "2026-12-08T12:00:00+08:00"
            assert task["write_scopes"] == ["work"] and task["write_tools"] == ["report"]
            assert "read_tools" not in task
        if baseline_enabled:
            baseline = tasks["initial_full_sync"]
            assert baseline["read_scopes"] == ["profile", "work"]
            assert baseline["write_scopes"] == [] and baseline["write_tools"] == []
        finished = await client.call_tool("ack_sync_status", {"mode": "initial_full", "initial_sync_completed": True})
        if baseline_enabled:
            acked = _payload(finished)
            assert acked["sync_mode"] == "incremental"
            assert acked["initial_sync_scopes"] == ["profile:read", "work:read"]
        else:
            assert finished.is_error and "admin" in finished.content[0].text
            assert store.get_sync_config("new-agent")["initial_sync_completed_at"] is None

        if not work_write:
            bad_sched = await client.call_tool("ack_sync_status", {"mode": "scheduled", "schedule_confirmed": True})
            assert bad_sched.is_error
            never_configured = await client.call_tool(
                "ack_sync_status", {"mode": "scheduled", "schedule_confirmed": False},
            )
            assert never_configured.is_error
        else:
            _payload(await client.call_tool("ack_sync_status", {"mode": "scheduled", "schedule_confirmed": True}))
            uploaded = _payload(await client.call_tool("report", {"items": [{
                "type": "progress", "statement": "已完成同步测试", "event_at": "2026-12-01T09:00:00+08:00",
                "topic_key": "sync-regression",
            }]}))
            assert uploaded["material_id"] is not None
            forbidden = await client.call_tool("report", {"items": [{
                "type": "preference", "statement": "画像上报未授权", "event_at": "2026-12-01T09:00:00+08:00",
            }]})
            assert forbidden.is_error
            still_pending = _payload(await client.call_tool("get_my_permissions", {}))
            assert [action["type"] for action in still_pending["pending_actions"]] == ["initial_history_backfill"]
            backfill = await client.call_tool("ack_sync_status", {
                "mode": "initial_history_backfill", "session_index_complete": True,
            })
            if work_write:
                backfilled = _payload(backfill)
                assert backfilled["initial_history_backfill_completed_at"] == "2026-12-08T12:00:00+08:00"
                assert backfilled["initial_sync_completed_at"] is None
                retry = _payload(await client.call_tool("ack_sync_status", {
                    "mode": "initial_history_backfill", "session_index_complete": True,
                }))
                assert retry["initial_history_backfill_completed_at"] == backfilled["initial_history_backfill_completed_at"]
            else:
                assert backfill.is_error
        perms_after = _payload(await client.call_tool("get_my_permissions", {"lang": "en"}))
        assert perms_after["pending_actions"] == []
        assert ("Initial full sync, then incremental" in perms_after["instructions"]) == baseline_enabled

    prompts = agent_prompt(scopes, timezone="Asia/Shanghai")
    assert ("首次全量、后续增量" in prompts["zh"]) == baseline_enabled
    assert ("Initial full sync, then incremental" in prompts["en"]) == baseline_enabled


async def test_permission_change_silently_piggybacks_on_list_tools_and_pushes_notification(store: Store) -> None:
    store.add_token("cursor-live", ["memory:read"], client="cursor")
    service = MemoryService(store, SH, status_fn=lambda: {"serve": {"running": True}}, now_fn=lambda: NOW)
    p_initial = Principal("cursor-live", frozenset({"memory:read"}))
    mcp = build_mcp(service, store.verify_token, p_initial)

    events: list[tuple[str, str]] = []

    class FakeSession:
        async def send_tool_list_changed(self) -> None:
            events.append(("tools", ""))

        async def send_resource_updated(self, uri) -> None:  # noqa: ANN001
            events.append(("resource", str(uri)))

    fake_session = FakeSession()
    mcp.locket_notifier.register(SimpleNamespace(session=fake_session), "cursor-live")  # type: ignore[attr-defined]

    async with Client(mcp) as client:
        # Mark initial policy seen
        first_perms = _payload(await client.call_tool("get_my_permissions", {"lang": "zh"}))
        assert "report" not in first_perms["allowed_tools"]
        # Regular query tool is clean before any change
        topics1 = _payload(await client.call_tool("query_facts", {}))
        assert "_locket_update" not in topics1

        # Grant work:read + work:write & update global rule mid-session, verify live session push works
        store.set_global_instructions(zh="新规则：自动同步。")
        store.update_token_scopes("cursor-live", ["memory:read", "work:read", "work:write"])
        pushed = mcp.locket_notifier.notify_changed("cursor-live")  # type: ignore[attr-defined]
        assert pushed == 1
        await asyncio.sleep(0.02)
        assert ("tools", "") in events
        assert ("resource", "locket://policy/zh") in events
        assert ("resource", "locket://instructions/zh") in events

        # Next normal query call automatically carries self-contained updated rules & tools
        topics2 = _payload(await client.call_tool("query_facts", {}))
        assert "_locket_update" in topics2
        upd = topics2["_locket_update"]
        assert upd["auto_synced"] is True
        assert upd["allowed_tools"]
        assert upd["scopes"]
        assert "新规则：自动同步。" in upd["instructions"]

        # Subsequent call has zero _locket_update noise once silently synced
        topics3 = _payload(await client.call_tool("query_facts", {}))
        assert "_locket_update" not in topics3

        # When Principal carries newly granted scopes, check_policy_update delivers expanded allowed_tools too
        store.set_global_instructions(zh="新规则：权限同步验证。")
        upd_expanded = service.check_policy_update(
            Principal("cursor-live", frozenset({"memory:read", "work:read", "work:write"})),
        )
        assert upd_expanded is not None
        assert "report" in upd_expanded["allowed_tools"]
        assert "work:write" in upd_expanded["scopes"]


async def test_connection_progress_tracks_real_calls_and_independent_receipts(store: Store) -> None:
    from locket_server.service import PermissionDenied

    admin = AdminService(store, SimpleNamespace(cfg=load_config()))
    token = store.add_token("onboarding", ["work:read", "work:write", "sync:initial"], client="cursor")
    def progress():
        return admin.connection_progress(OWNER, "onboarding")

    with pytest.raises(PermissionDenied):
        admin.connection_progress(AGENT_ADMIN, "onboarding")
    assert not progress()["connected"]
    async with Client(build_mcp(MemoryService(store, SH), store.verify_token, stdio_token=token)) as client:
        policy = _payload(await client.call_tool("get_my_permissions", {"lang": "zh"}))
        assert progress()["connected"] and not progress()["policy_confirmed"]
        _payload(await client.call_tool("get_my_permissions", {"known_policy_version": policy["policy_version"]}))
        assert progress()["policy_confirmed"] and progress()["pending_read"] and progress()["pending_write"]
        _payload(await client.call_tool("ack_sync_status", {"mode": "initial_full", "initial_sync_completed": True}))
        assert not progress()["pending_read"] and progress()["pending_write"]
        _payload(await client.call_tool("ack_sync_status", {
            "mode": "initial_history_backfill", "session_index_complete": True,
        }))
        assert not progress()["pending_write"] and progress()["has_receipt"]
    store.rotate_token("onboarding")
    assert not progress()["connected"] and not progress()["policy_confirmed"]


def test_first_backfill_describes_chats_progress_and_project_boundaries(store: Store) -> None:
    service = MemoryService(store, SH, now_fn=lambda: NOW)
    writer = Principal("writer", frozenset({"work:write", "memory:write"}))
    policy = service.get_my_permissions(writer)
    assert "跳过用户已归档或删除的会话" in policy["reporting_guidance"]
    task = policy["pending_actions"][0]
    assert task["history_backfill_days"] == 30 and task["include_project_progress"]
    assert task["report_kind"] == "conversation"
    assert "对话" in task["message"] and "尚未完结" in task["message"]
    assert "无法核查" in task["message"] and "对话原文" in task["message"]
    bounded = replace(writer, projects={"1": "write"})
    restricted = service.get_my_permissions(bounded, lang="en")
    assert "skip sessions the user archived or deleted" in restricted["reporting_guidance"]
    limited = restricted["pending_actions"][0]
    assert limited["report_kind"] == "general" and "writable project ID" in limited["message"]
    assert "sessions the user archived or deleted" in limited["message"]
    assert "Excluded sessions do not count as gaps" in limited["message"]
    read_only = replace(writer, projects={"1": "read"})
    assert service.get_my_permissions(read_only)["pending_actions"] == []
    memory = replace(writer, scopes=frozenset({"memory:write"}))
    memory_policy = service.get_my_permissions(memory)
    assert not memory_policy["pending_actions"][0]["include_project_progress"]
    assert "默认最近 30 天" not in memory_policy["instructions"]
    work = replace(writer, scopes=frozenset({"work:write"}))
    assert "不用 text" in service.get_my_permissions(work)["pending_actions"][0]["message"]
    assert "structured items" in service.get_my_permissions(work, lang="en")["pending_actions"][0]["message"]
    reader = replace(writer, scopes=frozenset({"work:read"}))
    policy = service.get_my_permissions(reader)
    assert not policy["pending_actions"] and "report" not in policy["allowed_tools"]


async def test_turn_reporting_and_memory_only_catchup(store: Store) -> None:
    token = store.add_token("turn-agent", ["memory:write"], client="codex")
    store.upsert_sync_config("turn-agent", sync_scheduled=True, sync_on_turn=True)
    service = MemoryService(store, SH, now_fn=lambda: NOW)
    async with Client(build_mcp(service, store.verify_token, stdio_token=token)) as client:
        policy = _payload(await client.call_tool("get_my_permissions", {"lang": "zh"}))
        assert policy["sync_policy"]["sync_on_turn"] and policy["sync_policy"]["sync_scheduled"]
        assert all(k in policy["instructions"] for k in ("500", "无需结构化压缩", "turn.id", "compressed", "建议本地"))
        assert "200 字" not in policy["instructions"]
        actions = {a["type"]: a for a in policy["pending_actions"]}
        assert "configure_schedule" in actions
        assert "跳过用户已归档或删除的会话" in policy["instructions"]
        for name in ("initial_history_backfill", "configure_schedule"):
            assert "排除用户已归档或删除的会话" in actions[name]["message"]
            assert "排除的会话不算历史缺口" in actions[name]["message"]
        assert "逐轮补报" in actions["initial_history_backfill"]["message"]
        assert "只查看会话摘要" not in str(actions)
        receipt = _payload(await client.call_tool("ack_sync_status", {
            "mode": "scheduled", "schedule_confirmed": True, "applied_schedule_times": ["12:00", "18:00"],
        }))
        assert receipt["applied_sync_scheduled"]
        base = dict(report_kind="conversation", session_id="chat-a", session_title="发布计划")
        turn = dict(source="original", id="m1", user="好" * 500, reply="结" * 500)
        first = _payload(await client.call_tool("report", dict(base, turn=turn)))
        assert not first["duplicate"]
        assert not first.get("warnings")
        retry = _payload(await client.call_tool("report", dict(base, turn=turn, occurred_at=T0.isoformat())))
        assert retry["duplicate"] and retry["material_id"] == first["material_id"]
        assert not _payload(await client.call_tool("report", dict(base, turn=turn, session_id="chat-b")))["duplicate"]
        u501_res = await client.call_tool("report", dict(base, turn=dict(turn, id="m-u501", user="字" * 501)))
        assert not u501_res.is_error
        u501 = _payload(u501_res)
        assert any(w["code"] == "turn_user_over_500" and "本次用户输入未压缩到500字以内" in w["message"]
                   for w in u501.get("warnings", []))
        r501_res = await client.call_tool("report", dict(base, turn=dict(turn, id="m-r501", reply="字" * 501)))
        assert not r501_res.is_error
        r501 = _payload(r501_res)
        assert any(w["code"] == "turn_reply_over_500" and "本次Agent回复未压缩到500字以内" in w["message"]
                   for w in r501.get("warnings", []))
        both_1000_res = await client.call_tool(
            "report", dict(base, turn=dict(turn, id="m-1000", user="字" * 1000, reply="答" * 1000)),
        )
        assert not both_1000_res.is_error
        both_1000_codes = {w["code"] for w in _payload(both_1000_res).get("warnings", [])}
        assert {"turn_user_over_500", "turn_reply_over_500"}.issubset(both_1000_codes)
        for invalid in (dict(turn, user="新消息"), dict(turn, id="m2", user="字" * 1001),
                        dict(turn, id="m3", reply="字" * 1001), dict(turn, source="session"),
                        dict(source="fake", user="无来源")):
            assert (await client.call_tool("report", dict(base, turn=invalid))).is_error
        assert (await client.call_tool("report", dict(base, turn=turn, text="重复"))).is_error
        for content in (dict(source="structured", user="要求：保留证据。条件：已授权。", reply="结果：已验证"),
                        dict(source="compressed", summary="只能核对压缩后的历史"),
                        dict(source="session", summary="只有会话摘要")):
            result = _payload(await client.call_tool("report", dict(base, turn=content)))
            row = store._query("SELECT body FROM ctx_materials WHERE id=?", (result["material_id"],))[0]
            assert json.loads(row[0]) == {"turn": content}
        secret = dict(source="original", user="Bearer abcdefghijklmnopqrstuvwxyz0123456789")
        result = _payload(await client.call_tool("report", dict(base, turn=secret)))
        body = store._query("SELECT body FROM ctx_materials WHERE id=?", (result["material_id"],))[0][0]
        assert "abcdefghijk" not in body and "REDACTED" in body


def test_turn_policy_is_permission_scoped(store: Store) -> None:
    from locket_server.service import PermissionDenied

    service = MemoryService(store, SH, now_fn=lambda: NOW)
    p = Principal("writer", frozenset({"memory:write"}))
    assert "turn.source=original" in service.get_my_permissions(p, lang="en")["instructions"]
    for limited in (replace(p, projects={"1": "write"}), replace(p, scopes=frozenset({"work:write"}))):
        assert "turn.source=original" not in service.get_my_permissions(limited, lang="en")["instructions"]
        with pytest.raises(PermissionDenied):
            service.context.report(limited, report_kind="conversation", turn={"source": "original", "user": "你好"})


def test_milestone_and_token_saving_policy_guidance(store: Store) -> None:
    assert work_store.INSTRUCTIONS_VERSION >= 7
    store.add_token("balanced-agent", ["work:write", "memory:write"], client="codex")
    store.upsert_sync_config(
        "balanced-agent",
        sync_on_turn=True,
        sync_scheduled=True,
        schedule_times=["12:00", "18:00"],
    )
    service = MemoryService(store, SH, now_fn=lambda: NOW)
    p = Principal("balanced-agent", frozenset({"work:write", "memory:write"}))

    zh = service.get_my_permissions(p, lang="zh")
    assert "关键里程碑" in zh["instructions"]
    assert "关键里程碑" in zh["reporting_guidance"]
    assert "常规新会话无需开场重复调用" in zh["instructions"]
    assert "每次新会话或权限可能变更时" not in zh["instructions"]
    assert "flash" in zh["instructions"] and "mini" in zh["instructions"]
    zh_sched = {a["type"]: a for a in zh["pending_actions"]}["configure_schedule"]["message"]
    assert "flash" in zh_sched and "mini" in zh_sched

    en = service.get_my_permissions(p, lang="en")
    assert "key milestones" in en["instructions"]
    assert "key milestones" in en["reporting_guidance"]
    assert "Skip repeating it at the start of every routine new session" in en["instructions"]
    assert "At session start or if permissions may have changed" not in en["instructions"]
    assert "flash" in en["instructions"] and "mini" in en["instructions"]
    en_sched = {a["type"]: a for a in en["pending_actions"]}["configure_schedule"]["message"]
    assert "flash" in en_sched and "mini" in en_sched
