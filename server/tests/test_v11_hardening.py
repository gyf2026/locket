"""Tests for v11 MCP/deployment hardening: path guards, basename resolution, soft dedup, redaction, compact handoff, and collector script."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from locket_server.permissions import describe_permissions
from locket_server.sanitize import sanitize_text
from locket_server.service import MemoryService
from locket_server.store import Principal, Store
from locket_server.work_store import is_workspace_path, normalize_repo_fingerprint, summaries_are_similar

SH = ZoneInfo("Asia/Shanghai")
T0 = datetime(2026, 12, 8, 2, 0, tzinfo=UTC)
T1 = datetime(2026, 12, 8, 3, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 8, 4, 0, tzinfo=UTC)
COLLECTOR_PATH = Path(__file__).resolve().parents[2] / "skills" / "locket" / "scripts" / "collect_daily_activity.py"


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


@pytest.fixture
def service(store: Store) -> MemoryService:
    return MemoryService(store, SH, status_fn=lambda: {"serve": {"running": True}}, now_fn=lambda: NOW)


def test_repo_and_workspace_path_validation() -> None:
    assert (
        normalize_repo_fingerprint("https://user:ghp_secret123@github.com:443/Gyf2026/Locket.git")
        == "github.com/gyf2026/locket"
    )
    assert is_workspace_path("/Users/fgy/Private/locket") is True
    assert is_workspace_path("~/code/locket") is True
    assert is_workspace_path(r"D:\其他AI项目\Kiroween-Locket") is True
    assert is_workspace_path("Antigravity 全局插件 locket 与定时任务") is False
    assert is_workspace_path("https://github.com/gyf2026/locket-memory") is False
    assert is_workspace_path("branch main，修改 connect.py") is False


def test_path_prose_quarantine_and_basename_matching(store: Store) -> None:
    first = store.add_work_update(
        source_name="claude-code",
        project="Locket",
        path="/Users/fgy/Private/Kiroween",
        where_text="branch main，编辑 connect.py",
        summary="初始化 Locket 项目状态",
        occurred_at=T0,
        ingested_at=T0,
    )
    proj = store.get_project(first["project_id"])
    assert proj is not None
    # where_text prose must NEVER pollute workspace_paths
    assert proj["workspace_paths"] == ["/Users/fgy/Private/Kiroween"]

    # Non-path prose passed to `path` is ignored for workspace_paths, moved to `where`, and returns warnings
    second = store.add_work_update(
        source_name="codex",
        project="Locket",
        path="在桌面端控制台查看接入页面。",
        summary="查看控制台接入页面",
        occurred_at=T0 + timedelta(minutes=5),
        ingested_at=T0 + timedelta(minutes=5),
    )
    assert second.get("warnings")
    proj2 = store.get_project(first["project_id"])
    assert proj2 is not None and proj2["workspace_paths"] == ["/Users/fgy/Private/Kiroween"]
    assert proj2["where_to_resume"] == "在桌面端控制台查看接入页面。"

    # Calling with only a plugin directory whose basename matches "locket" merges into existing Locket instead of creating locket-2
    third = store.add_work_update(
        source_name="antigravity",
        path="/Users/fgy/.gemini/config/plugins/locket",
        summary="配置 Antigravity locket 插件与定时任务",
        occurred_at=T1,
        ingested_at=T1,
    )
    assert third["project_id"] == first["project_id"]
    assert len(store.list_projects(status="all")) == 1


def test_soft_summary_dedup_within_window(store: Store) -> None:
    assert summaries_are_similar(
        "完成 Antigravity 插件升级并配置每日 12:00 与 18:00 定时补漏任务",
        "完成 Antigravity 插件升级并配置每日 12:00 与 18:00 定时补漏任务。",
    )
    first = store.add_work_update(
        source_name="antigravity",
        project="Locket",
        summary="完成 Antigravity 插件升级并配置每日定时补漏任务",
        report_kind="turn",
        occurred_at=T0,
        ingested_at=T0,
    )
    assert first["status"] == "created"
    dup = store.add_work_update(
        source_name="antigravity",
        project="Locket",
        summary="完成 Antigravity 插件升级并配置每日定时补漏任务（补录校验）",
        report_kind="digest",
        event_id="digest:antigravity:2026-12-08:locket",
        occurred_at=T0 + timedelta(hours=2),
        ingested_at=T1,
    )
    assert dup["status"] == "deduplicated"
    assert dup["dedup_by"] == "similar_summary"
    assert dup["update_id"] == first["update_id"]


def test_secret_redaction_across_write_endpoints(service: MemoryService, store: Store) -> None:
    text_in = (
        "使用了 Authorization: Bearer lk_abc1234567890XYZ 接入 "
        "https://alice:topsecret@github.com/u/repo.git，旧密钥 sk-1234567890abcdef 和 api_key=mysecretvalue123。"
        "\n-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----\n"
        "```python\n" + ("x = 1\n" * 150) + "```"
    )
    cleaned, warns = sanitize_text(text_in)
    assert len(warns) >= 5
    for secret in ("lk_abc1234567890XYZ", "sk-1234567890abcdef", "alice:topsecret", "mysecretvalue123", "MIIEowIBAAKCAQEA"):
        assert secret not in cleaned
    assert "[REDACTED_PRIVATE_KEY]" in cleaned and "[REDACTED_CODE_BLOCK]" in cleaned

    p = Principal("agent-sec", frozenset({"work:read", "work:write", "profile:write", "memory:write"}))
    store.add_token("agent-sec", ["work:read", "work:write", "profile:write", "memory:write"], client="codex")
    res = service.report_work_progress(
        p,
        project="Locket",
        summary="配置 Bearer lk_testSecretToken12345 连接到仓库",
        where="https://bob:pw999@example.com/repo",
        occurred_at=T0.isoformat(),
    )
    assert res.get("warnings")
    upd = store.get_work_update(res["update_id"])
    assert upd is not None
    assert "lk_testSecretToken12345" not in upd["summary"]
    assert "bob:pw999" not in upd["where"]

    obs_id = service.add_observation(p, "用户本地密钥 ghp_1234567890abcdef1234 已废弃")
    obs = service.store.get_items([obs_id])[0]
    assert "ghp_1234567890abcdef1234" not in obs.text

    prof = service.report_user_profile(
        p,
        facts=[{"category": "workflow", "statement": "使用 api_key=supersecret999 调用内网模型"}],
    )
    assert prof["results"][0]["status"] == "pending"
    assert "supersecret999" not in store.pending_profile_observations(service._now())[0]["statement"]


def test_compact_handoff_and_recommended_since(service: MemoryService, store: Store) -> None:
    p = Principal("antigravity", frozenset({"work:read", "work:write", "profile:read"}))
    store.add_token("antigravity", ["work:read", "work:write", "profile:read"], client="antigravity")
    store.upsert_sync_config(
        "antigravity",
        sync_scheduled=True,
        schedule_times=["12:00", "18:00"],
        custom_prompt_zh="自定义超长提示词" * 20,
    )
    store.ack_sync_status("antigravity", mode="scheduled", schedule_confirmed=True, at=T1)

    full = describe_permissions(p, {"sync_scheduled": True})
    assert "allowed_tools" in full and "sync_policy" in full

    handoff = service.get_handoff_context(p, include_profile=True, include_work=True)
    perms = handoff["permissions"]
    assert "allowed_tools" not in perms
    assert "sync_policy" not in perms
    assert perms["categories"]["work"] == {"read": True, "write": True}
    sp = handoff["sync_policy"]
    assert "custom_prompt_zh" not in sp and "custom_prompt_en" not in sp
    # T1 = 11:00 Asia/Shanghai; recommended_since rolls back 15 minutes -> 10:45+08:00
    assert sp["recommended_since"].startswith("2026-12-08T10:45:00+08:00")
    assert sp["recommended_digest_event_id_format"] == "digest:<client>:<YYYY-MM-DD>:<project_slug>"


def test_collect_daily_activity_script(tmp_path: Path) -> None:
    repo_dir = tmp_path / "demo-project"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "tester@example.com"], cwd=repo_dir, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://user:tok_123@github.com/example/demo-project.git"],
        cwd=repo_dir,
        check=True,
    )
    (repo_dir / "README.md").write_text("hello", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "feat: add initial readme"], cwd=repo_dir, check=True)

    proc = subprocess.run(
        [sys.executable, str(COLLECTOR_PATH), "--roots", str(tmp_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    data = json.loads(proc.stdout)
    assert data["scanned_repos"] == 1
    assert len(data["active_projects"]) == 1
    proj = data["active_projects"][0]
    assert proj["project"] == "demo-project"
    assert proj["repo"] == "https://github.com/example/demo-project.git"
    assert "tok_123" not in proj["repo"]
    assert proj["commits"][0]["title"] == "feat: add initial readme"

    spec = importlib.util.spec_from_file_location("collect_daily_activity", COLLECTOR_PATH)
    assert spec and spec.loader
