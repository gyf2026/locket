"""WP10 安全加固与 WP6 令牌生命周期的回归测试。

覆盖:控制台密码登录/未登录拒绝、首次初始化设密码、批量删除二次密码、
12 小时自动备份、令牌明文仅回环 owner 可读、rotate 越权拦截、数据库加密降级状态。
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from locket_server import db_crypto
from locket_server.admin import OWNER, AdminService
from locket_server.app import Runtime, build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.config import hash_password, load_config
from locket_server.service import InvalidInput, PermissionDenied
from locket_server.store import Principal

W = {"X-Locket-Admin": "1"}


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.admin.in_container", lambda: False)
    monkeypatch.setattr("locket_server.app.in_container", lambda: False)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)
    yield


@pytest.fixture
def rt() -> Iterator[Runtime]:
    runtime = build_runtime(load_config(), asr=FakeASR(), chat=None)
    runtime.admin = AdminService(runtime.store, runtime)
    yield runtime
    runtime.store.close()


def local(rt: Runtime) -> TestClient:
    return TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 1))


def remote(rt: Runtime) -> TestClient:
    return TestClient(create_app(rt), base_url="http://192.168.1.5:8765", client=("192.168.1.9", 1))


# ---- WP10(a):控制台访问密码 ----

def test_password_login_required_and_unauthenticated_rejected(rt: Runtime) -> None:
    rt.cfg = replace(rt.cfg, password_hash=hash_password("s3cret-pass"))
    c = local(rt)

    # 设过密码后,本机回环也不再免密直接 owner。
    assert c.get("/api/admin/settings").status_code == 401
    assert c.get("/api/admin/session").status_code == 401
    assert c.post("/api/admin/session/login", json={"password": "wrong"}).status_code == 401

    ok = c.post("/api/admin/session/login", json={"password": "s3cret-pass"})
    assert ok.status_code == 200 and ok.json()["ok"] is True
    assert c.get("/api/admin/settings").status_code == 200

    # 退出后再次被拒。
    assert c.post("/api/admin/session/logout").status_code == 200
    assert c.get("/api/admin/settings").status_code == 401

    # admin 令牌(远程)依旧可用。
    admin_tok = rt.store.add_token("ops-admin", ["read", "admin"])
    r = remote(rt)
    assert r.get("/api/admin/settings", headers={"Authorization": f"Bearer {admin_tok}"}).status_code == 200


def test_first_run_set_password_bootstraps_then_locks(rt: Runtime) -> None:
    c = local(rt)
    # 未设密码时,本机回环可作为 owner 完成初始化。
    assert c.get("/api/admin/settings").status_code == 200
    assert c.get("/api/admin/session").json()["password_set"] is False
    assert remote(rt).get("/api/admin/settings").status_code == 401
    res = c.post("/api/admin/session/set-password", json={"password": "abc12345"}, headers=W)
    assert res.status_code == 200, res.text
    assert res.json()["password_set"] is True
    # 设置成功后当前会话已登录,但新开一个无 Cookie 的客户端会被拒。
    assert c.get("/api/admin/settings").status_code == 200
    assert local(rt).get("/api/admin/settings").status_code == 401


# ---- WP10(c):批量删除 >10 条需二次密码 ----

def test_batch_delete_over_ten_needs_password(rt: Runtime) -> None:
    rt.cfg = replace(rt.cfg, password_hash=hash_password("batch-pass"))
    src = rt.store.ensure_source("mic", "mic")
    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    ids = [f"m:{rt.store.add_memory(src, 'observation', f'记忆 {i}', created_at=t0)}" for i in range(11)]

    c = local(rt)
    assert c.post("/api/admin/session/login", json={"password": "batch-pass"}).status_code == 200

    no_pw = c.post("/api/admin/forget", json={"ids": ids}, headers=W)
    assert no_pw.status_code == 400 and no_pw.json()["code"] == "password_required"
    bad = c.post("/api/admin/forget", json={"ids": ids, "password": "nope"}, headers=W)
    assert bad.status_code == 400 and bad.json()["code"] == "password_required"

    ok = c.post("/api/admin/forget", json={"ids": ids, "password": "batch-pass"}, headers=W)
    assert ok.status_code == 200 and ok.json()["deleted"]["memories"] == 11


def test_trash_purge_checks_password_only_over_ten_records(rt: Runtime) -> None:
    rt.cfg = replace(rt.cfg, password_hash=hash_password("batch-pass"))
    source = rt.store.ensure_source("mic", "mic")
    ids = [f"m:{rt.store.add_memory(source, 'observation', f'记忆 {i}')}" for i in range(11)]
    rt.store.delete(ids, trash_actor="owner")
    c = local(rt)
    assert c.post("/api/admin/session/login", json={"password": "batch-pass"}).status_code == 200

    rejected = c.post("/api/admin/trash/purge", json={}, headers=W)
    assert rejected.status_code == 400 and rejected.json()["code"] == "password_required"
    first_id = rt.store.list_trash(limit=1)["items"][0]["id"]
    assert c.post("/api/admin/trash/purge", json={"ids": [first_id]}, headers=W).json()["purged"] == 1
    assert c.post("/api/admin/trash/purge", json={}, headers=W).json()["purged"] == 10


# ---- WP10(d):auto_backup 每 12 小时一份 ----

def test_auto_backup_is_per_12_hour_bucket(rt: Runtime) -> None:
    backups = rt.cfg.backups_dir
    tz = ZoneInfo("UTC")
    first = rt.store.auto_backup(backups, keep=5, now=datetime(2026, 12, 1, 1, 0, tzinfo=UTC), tz=tz)
    assert first is not None
    # 同一 12 小时桶(上午)内不再重复。
    assert rt.store.auto_backup(backups, keep=5, now=datetime(2026, 12, 1, 5, 0, tzinfo=UTC), tz=tz) is None
    # 下午桶新建一份。
    assert rt.store.auto_backup(backups, keep=5, now=datetime(2026, 12, 1, 13, 0, tzinfo=UTC), tz=tz) is not None
    assert len(list(backups.glob("auto-*.sqlite3"))) == 2


# ---- WP6:令牌明文仅回环 owner 可读 / rotate 越权 ----

def test_token_plaintext_only_readable_by_loopback_owner(rt: Runtime) -> None:
    conn = rt.admin.create_connection(OWNER, "cursor", ["read", "work:read"], "local")
    assert rt.store.get_token_secret("cursor") == conn["token"]

    c = local(rt)
    # 缺少 X-Locket-Admin 头被拒。
    assert c.get("/api/admin/connections/cursor/token").status_code == 403
    ok = c.get("/api/admin/connections/cursor/token", headers=W)
    assert ok.status_code == 200 and ok.json()["token"] == conn["token"]

    # 远程即使带 admin 令牌也不返回(仅限本机回环 owner)。
    admin_tok = rt.store.add_token("remote-admin", ["read", "admin"])
    denied = remote(rt).get(
        "/api/admin/connections/cursor/token", headers={**W, "Authorization": f"Bearer {admin_tok}"}
    )
    assert denied.status_code == 403 and denied.json()["code"] == "local_only"


def test_rotate_rejects_scope_escalation_and_desktop_tokens(rt: Runtime) -> None:
    # 创建者权限被削减后,轮换其令牌不能越权。
    rt.store.add_token("legacy", ["read", "work:write"], created_by="agent-low")
    low = Principal("agent-low", frozenset({"read", "admin"}))
    with pytest.raises(PermissionDenied):
        rt.admin.rotate_connection(low, "legacy")

    # 桌面录音令牌不允许通过控制台轮换。
    rt.store.add_token("desk", ["read"], client="macos", created_by="owner")
    with pytest.raises(InvalidInput, match="桌面"):
        rt.admin.rotate_connection(OWNER, "desk")


# ---- WP10(b):数据库加密能力探测与降级 ----

def test_db_encryption_reports_capability_and_degrades_safely(tmp_path: Path) -> None:
    cap = db_crypto.capability()
    assert isinstance(cap["available"], bool)
    assert cap["driver"] in {"sqlcipher3", "sqlite3"}

    key = db_crypto.load_or_create_key(tmp_path)
    assert key and (tmp_path / ".dbkey").exists()
    assert db_crypto.load_or_create_key(tmp_path) == key
    # Windows stat reports the read-only attribute, not POSIX owner/group/other bits.
    if os.name == "posix":
        assert (tmp_path / ".dbkey").stat().st_mode & 0o777 == 0o600

    result = db_crypto.encrypt_database(tmp_path / "empty.sqlite3", tmp_path, tmp_path / "backups")
    if not cap["available"]:
        # 离线环境通常装不上 sqlcipher3:必须清晰降级,不抛错、不影响其它功能。
        assert result["ok"] is False
        assert "sqlcipher3" in result["reason"]
    else:  # pragma: no cover - 安装了 sqlcipher3 的环境
        assert "ok" in result


# ---- WP6:apply_local 幂等(重复接入不产生孤儿令牌) ----

def test_apply_local_is_idempotent(rt: Runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.setattr("locket_server.client_detect.shutil.which", lambda _: None)
    (work / "locket.toml").write_text("[speaker]\nenabled = false\n", encoding="utf-8")
    (home / ".cursor").mkdir()
    (home / ".cursor" / "mcp.json").write_text('{"mcpServers": {}}', encoding="utf-8")

    first = rt.admin.apply_local_connection(OWNER, "cursor", scopes=["memory:read"], install_skill=False)
    second = rt.admin.apply_local_connection(OWNER, "cursor", scopes=["memory:read"], install_skill=False)
    active = [t.name for t in rt.store.list_tokens() if not t.revoked_at]
    assert active == ["cursor"]  # 复用同一名称,没有孤儿
    assert first["connection"]["token"] != second["connection"]["token"]  # 实际做了轮换


# ---- WP7:权限扩展清掉首次同步标记,触发补拉 ----

def test_update_connection_initial_sync_follows_admin_permission(rt: Runtime) -> None:
    entry = rt.admin.create_connection(OWNER, "cursor", ["memory:read"], "local")
    assert entry["sync_config"]["initial_full_sync_enabled"] is False

    expanded = rt.admin.update_connection(OWNER, "cursor", ["memory:read", "work:read"])
    assert expanded["scopes_expanded"] and not expanded["sync_config"]["initial_sync_required"]

    granted = rt.admin.update_connection(OWNER, "cursor", ["admin", "memory:read", "work:read"])
    assert granted["sync_config"]["initial_sync_required"] is True
    principal = rt.store.verify_token(entry["token"])
    assert principal is not None
    completed = rt.service.ack_sync_status(principal, mode="initial_full", initial_sync_completed=True)
    assert completed["initial_sync_completed_at"] is not None

    write_expansion = rt.admin.update_connection(OWNER, "cursor", ["admin", "memory:read", "work:read", "work:write"])
    assert not write_expansion["sync_config"]["initial_sync_required"]
    expanded = rt.admin.update_connection(
        OWNER, "cursor", ["admin", "memory:read", "work:read", "work:write", "profile:read"],
    )
    assert expanded["scopes_expanded"] and expanded["sync_config"]["initial_sync_required"]
    assert expanded["sync_config"]["initial_sync_completed_at"] is None

    revoked = rt.admin.update_connection(OWNER, "cursor", ["memory:read", "work:read", "work:write"])
    assert revoked["sync_config"]["initial_full_sync_enabled"] is False
    listed = next(row for row in rt.admin.list_connections(OWNER) if row["name"] == "cursor")
    assert listed["sync_config"]["initial_sync_required"] is False
    refreshed = rt.store.verify_token(entry["token"])
    assert refreshed is not None
    pending = rt.service.get_my_permissions(refreshed)["pending_actions"]
    assert [action["type"] for action in pending] == ["initial_history_backfill"]
