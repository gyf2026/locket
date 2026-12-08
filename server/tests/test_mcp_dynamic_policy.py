"""Tests for dynamic MCP policy push, global instructions, pending_actions diffing, piggyback auto-discovery, and MCP resources."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from mcp import Client

from locket_server.admin import AdminService, OwnerOnly
from locket_server.app import build_runtime, create_app
from locket_server.config import load_config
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
        assert int(migrated._query("PRAGMA user_version")[0][0]) == SCHEMA_VERSION == 12
        cfg = migrated.get_sync_config("codex-main")
        assert cfg["sync_on_turn"] is True and cfg["last_seen_policy_version"] == ""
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


async def test_dynamic_policy_piggyback_pending_actions_and_resources(store: Store) -> None:
    store.add_token("codex-main", ["work:read", "work:write", "profile:read"], client="codex")
    store.upsert_sync_config(
        "codex-main",
        sync_on_turn=True,
        sync_scheduled=True,
        schedule_times=["12:00", "18:00"],
    )
    service = MemoryService(store, SH, status_fn=lambda: {"serve": {"running": True}}, now_fn=lambda: NOW)
    p = Principal("codex-main", frozenset({"work:read", "work:write", "profile:read"}))
    mcp = build_mcp(service, store.verify_token, p)

    async with Client(mcp) as client:
        # 1. Initial get_handoff_context delivers instructions, policy_version, and pending_actions
        h1 = _payload(await client.call_tool("get_handoff_context", {"lang": "zh"}))
        ver1 = h1["policy_version"]
        assert "report_work_progress" in h1["instructions"]
        assert h1["pending_actions"][0]["type"] == "configure_schedule"
        assert h1["pending_actions"][0]["schedule_times"] == ["12:00", "18:00"]

        # Calling with same known_policy_version skips repeating instructions
        h_cached = _payload(await client.call_tool("get_handoff_context", {"known_policy_version": ver1}))
        assert h_cached.get("policy_unchanged") is True
        assert "instructions" not in h_cached

        # Confirm schedule -> pending_actions clears
        await client.call_tool("ack_sync_status", {"mode": "scheduled", "schedule_confirmed": True})
        p_cleared = _payload(await client.call_tool("get_my_permissions", {"known_policy_version": ver1}))
        assert p_cleared["pending_actions"] == [] and p_cleared.get("policy_unchanged") is True

        # Before any backend change, normal MCP tools do NOT carry _locket_update
        cur_ok = _payload(await client.call_tool("get_current_context", {}))
        assert "_locket_update" not in cur_ok

        # 2. Owner updates Global Agent Instructions and schedule times mid-session
        store.set_global_instructions(zh="请优先记录每次架构决策。")
        store.upsert_sync_config("codex-main", sync_scheduled=True, schedule_times=["12:00", "21:00"])

        # Next normal tool call piggybacks _locket_update automatically!
        cur_notice = _payload(await client.call_tool("get_current_context", {}))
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
        cur_clean = _payload(await client.call_tool("get_current_context", {}))
        assert "_locket_update" not in cur_clean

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
