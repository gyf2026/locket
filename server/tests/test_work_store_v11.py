"""Schema v11 存储、权限模型与严格事件时间线重放测试。"""

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from locket_server.permissions import (
    can_delete_any,
    can_delete_own,
    can_delete_source,
    describe_permissions,
    expand_scopes,
    has_scope,
    validate_scopes,
)
from locket_server.store import SCHEMA_VERSION, Principal, Store
from locket_server.timeutil import to_iso
from locket_server.work_store import normalize_repo_fingerprint

T0 = datetime(2026, 12, 7, 2, 0, tzinfo=UTC)  # 上海 10:00
T1 = datetime(2026, 12, 7, 7, 0, tzinfo=UTC)  # 上海 15:00
T2 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)  # 上海 18:00


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


def test_permissions_model_and_delete_sensitivity() -> None:
    with pytest.raises(ValueError, match="admin"):
        validate_scopes(["work:read", "delete:any"])

    valid = validate_scopes(["work:read", "admin", "delete:any"])
    assert "delete:any" in valid

    own_only = Principal("codex", frozenset({"work:read", "work:write", "delete:own"}))
    assert has_scope(own_only, "work:read")
    assert not has_scope(own_only, "memory:read")
    assert can_delete_own(own_only)
    assert not can_delete_any(own_only)
    assert can_delete_source(own_only, "codex")
    assert not can_delete_source(own_only, "claude-code")

    # 旧版 delete 不再隐式授予删他人记录
    legacy_del = Principal("kiro", frozenset({"read", "write", "delete"}))
    assert can_delete_source(legacy_del, "kiro")
    assert not can_delete_source(legacy_del, "claude-code")

    admin_del = Principal("mgr", frozenset({"admin", "delete:any"}))
    assert can_delete_any(admin_del)
    assert can_delete_source(admin_del, "claude-code")

    desc = describe_permissions(own_only)
    assert desc["categories"]["work"] == {"read": True, "write": True}
    assert desc["categories"]["memory"] == {"read": False, "write": False}
    assert desc["delete"] == {"own": True, "any": False}
    assert "get_my_permissions" in desc["allowed_tools"]
    assert "delete_fact" in desc["allowed_tools"]
    assert "create_connection" not in desc["allowed_tools"]


def test_repo_fingerprint_normalization() -> None:
    assert normalize_repo_fingerprint("git@github.com:User/Locket-App.git") == "github.com/user/locket-app"
    assert normalize_repo_fingerprint("https://github.com/user/locket-app.git/") == "github.com/user/locket-app"
    assert normalize_repo_fingerprint("ssh://git@github.com/User/Locket-App") == "github.com/user/locket-app"


def test_strict_out_of_order_timeline_and_decision_replay(store: Store) -> None:
    # 15:00 先入库：决定改为 3 小时，阶段 testing
    r_later = store.add_work_update(
        source_name="claude-code",
        project="Locket",
        repo="git@github.com:u/locket.git",
        summary="将 ESP32 离线缓存改为 3 小时并进入测试阶段",
        stage="testing",
        goal="完成跨客户端共享记忆",
        decisions=[{"key": "esp32_cache_ttl", "text": "ESP32 离线缓存设为 3 小时"}],
        next_steps=["运行集成测试"],
        where_text="~/locket (branch main)",
        occurred_at=T1,
        ingested_at=T1 + timedelta(minutes=2),
    )
    assert r_later["status"] == "created"
    assert r_later["is_backfill"] is False

    # 18:00 才补传 10:00 的旧记忆：当时设为 1 小时，阶段 planning
    r_earlier = store.add_work_update(
        source_name="codex",
        project="Locket-Repo",
        repo="https://github.com/u/locket.git",
        summary="初始将 ESP32 离线缓存设为 1 小时",
        stage="planning",
        decisions=[{"key": "esp32_cache_ttl", "text": "ESP32 离线缓存设为 1 小时"}],
        next_steps=["写设计文档"],
        where_text="/tmp/old-path",
        occurred_at=T0,
        ingested_at=T2,
    )
    assert r_earlier["status"] == "created"
    assert r_earlier["project_id"] == r_later["project_id"]
    assert r_earlier["is_backfill"] is True

    proj = store.get_project(r_later["project_id"])
    assert proj is not None
    # 严格事件时间线重放：最新状态必须仍是 15:00 的状态，不会被 18:00 补传的 10:00 记忆覆盖
    assert proj["stage"] == "testing"
    assert proj["next_steps"] == ["运行集成测试"]
    assert proj["where_to_resume"] == "~/locket (branch main)"
    assert proj["last_client"] == "claude-code"
    assert proj["last_occurred_at"] == to_iso(T1)

    assert len(proj["decisions"]) == 1
    dec = proj["decisions"][0]
    assert dec["text"] == "ESP32 离线缓存设为 3 小时"
    assert dec["status"] == "active"
    assert len(dec["history"]) == 1
    assert dec["history"][0]["text"] == "ESP32 离线缓存设为 1 小时"
    assert dec["history"][0]["status"] == "superseded"
    assert dec["history"][0]["valid_until"] == to_iso(T1)

    # 时间线从新到旧：15:00 在前，10:00 在后
    timeline = store.list_project_updates(proj["id"], newest_first=True)
    assert [u["occurred_at"] for u in timeline] == [to_iso(T1), to_iso(T0)]


def test_dedup_event_session_and_hash(store: Store) -> None:
    first = store.add_work_update(
        source_name="codex",
        project="Demo",
        summary="完成了权限模块初稿",
        event_id="evt-1",
        session_id="sess-1",
        turn_id="turn-1",
        occurred_at=T0,
        ingested_at=T0,
    )
    assert first["status"] == "created"

    # event_id 幂等
    dup1 = store.add_work_update(
        source_name="codex",
        project="Demo",
        summary="完成了权限模块初稿",
        event_id="evt-1",
        occurred_at=T0,
        ingested_at=T0,
    )
    assert dup1["status"] == "deduplicated"
    assert dup1["update_id"] == first["update_id"]

    # 同一 session_id + turn_id 定时补漏去重并补充字段
    dup2 = store.add_work_update(
        source_name="codex",
        project="Demo",
        summary="定时汇总：完成了权限模块初稿",
        report_kind="digest",
        stage="implementing",
        session_id="sess-1",
        turn_id="turn-1",
        occurred_at=T0,
        ingested_at=T1,
    )
    assert dup2["status"] == "deduplicated"
    assert dup2["update_id"] == first["update_id"]
    assert store.get_project(first["project_id"])["stage"] == "implementing"  # type: ignore[index]


def test_profile_fact_owner_protection_and_timeline(store: Store) -> None:
    # 用户本人锁定了一条偏好
    owner_res = store.upsert_profile_fact(
        category="preference",
        fact_key="reply_language",
        statement="技术讨论用中文，代码标识符保持英文",
        source_name="owner",
        observed_at=T1,
        is_owner=True,
    )
    assert owner_res["fact"]["verified_by_owner"] is True

    # Agent 上报冲突偏好 -> 不得覆盖，标记 conflict
    conflict_res = store.upsert_profile_fact(
        category="preference",
        fact_key="reply_language",
        statement="全程使用英文回复",
        source_name="cursor",
        observed_at=T2,
    )
    assert conflict_res["status"] == "conflict"
    active = store.list_profile_facts(category="preference", status="active")
    assert len(active) == 1 and active[0]["statement"] == "技术讨论用中文，代码标识符保持英文"

    # 解决冲突：保留原设定
    store.resolve_profile_conflict(conflict_res["fact"]["id"], "keep_existing")
    assert store.list_profile_facts(status="conflict") == []

    # 非锁定偏好遇到更早时间点的晚到上报 -> 不覆盖更新的活跃偏好
    newer = store.upsert_profile_fact(
        category="tech_stack",
        fact_key="pkg_mgr",
        statement="Python 使用 uv 管理依赖",
        source_name="claude-code",
        observed_at=T1,
    )
    older_late = store.upsert_profile_fact(
        category="tech_stack",
        fact_key="pkg_mgr",
        statement="Python 使用 poetry 管理依赖",
        source_name="codex",
        observed_at=T0,
        now=T2,
    )
    assert older_late["status"] == "backfill_superseded"
    active_stack = store.list_profile_facts(category="tech_stack", status="active")
    assert len(active_stack) == 1 and active_stack[0]["id"] == newer["fact"]["id"]


def test_migrates_v10_to_v11(tmp_path: Path) -> None:
    db = tmp_path / "v10.sqlite3"
    s = Store(db, tmp_path / "audio")
    s.add_token("codex", ["read", "write"])
    s.close()
    conn = sqlite3.connect(db)
    for tbl in ("project_merge_suggestions", "agent_sync_configs", "user_profile_facts", "work_updates", "work_projects"):
        conn.execute(f"DROP TABLE IF EXISTS {tbl}")
    conn.execute("PRAGMA user_version = 10")
    conn.commit()
    conn.close()

    upgraded = Store(db, tmp_path / "audio")
    assert sqlite3.connect(db).execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert upgraded.list_projects() == []
    upgraded.close()
