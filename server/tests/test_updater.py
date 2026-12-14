"""Tests for version parsing, release checking, SHA-256 verification, safe extraction, rollback, and Admin API."""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import time
import subprocess
import sys
import tarfile
import threading
import zipfile
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from locket_server.admin import AdminService, InvalidInput, OwnerOnly
from locket_server.app import build_runtime, create_app
from locket_server.config import UpdateConfig, load_config
from locket_server.store import Principal
from locket_server.updater import (
    UpdateCancelled,
    UpdateManager,
    _spawn_windows_update_helper,
    apply_mirror,
    is_newer_version,
    parse_semver,
    parse_sha256sums,
    safe_extract_archive,
    verify_sha256,
)

AGENT_ADMIN = Principal("helper-admin", frozenset({"admin", "read", "write"}))


def _build_tar_gz(files: dict[str, str], top_dir: str = "locket-v1.1.0") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for rel, content in files.items():
            raw = content.encode("utf-8")
            info = tarfile.TarInfo(name=f"{top_dir}/{rel}")
            info.size = len(raw)
            tf.addfile(info, io.BytesIO(raw))
    return buf.getvalue()


def _build_zip(files: dict[str, str], top_dir: str = "locket-v1.1.0") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, content in files.items():
            zf.writestr(f"{top_dir}/{rel}", content)
    return buf.getvalue()


def test_semver_mirror_and_sha256_helpers(tmp_path: Path) -> None:
    assert parse_semver("V1.0.0") == (1, 0, 0)
    assert parse_semver("v2.3.4") == (2, 3, 4)
    assert parse_semver("v1.0.0-rc1") is None
    assert parse_semver("invalid") is None
    assert is_newer_version("v1.1.0", "1.0.0") is True
    assert is_newer_version("1.0.0", "1.0.0") is False
    assert is_newer_version("0.9.9", "1.0.0") is False

    raw = "https://github.com/gyf2026/locket/releases/download/v1.1.0/locket.tar.gz"
    assert apply_mirror(raw, "https://gh-proxy.com/") == f"https://gh-proxy.com/{raw}"
    assert apply_mirror(f"https://gh-proxy.com/{raw}", "https://gh-proxy.com") == f"https://gh-proxy.com/{raw}"

    p = tmp_path / "pkg.zip"
    p.write_bytes(b"hello-locket")
    digest = hashlib.sha256(b"hello-locket").hexdigest()
    assert verify_sha256(p, digest) is True
    assert verify_sha256(p, "0" * 64) is False
    assert parse_sha256sums(f"{digest}  locket-v1.1.0.zip\n", "locket-v1.1.0.zip") == digest


def test_safe_extract_rejects_traversal(tmp_path: Path) -> None:
    bad_tar = tmp_path / "evil.tar.gz"
    with tarfile.open(bad_tar, "w:gz") as tf:
        info = tarfile.TarInfo(name="../escape.txt")
        info.size = 3
        tf.addfile(info, io.BytesIO(b"bad"))
    with pytest.raises(ValueError, match="穿越|越界"):
        safe_extract_archive(bad_tar, tmp_path / "out1")

    good_zip = tmp_path / "good.zip"
    good_zip.write_bytes(_build_zip({"server/src/locket_server/__init__.py": '__version__ = "1.1.0"\n'}))
    root = safe_extract_archive(good_zip, tmp_path / "out2")
    assert (root / "server" / "src" / "locket_server" / "__init__.py").is_file()


def _fake_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "server" / "src" / "locket_server").mkdir(parents=True)
    # These fixtures are compared by SHA-256 against release assets with LF line endings.
    (repo / "server" / "src" / "locket_server" / "__init__.py").write_bytes(b'__version__ = "1.0.0"\n')
    (repo / "server" / "pyproject.toml").write_bytes(b'[project]\nversion = "1.0.0"\n')
    (repo / "server" / "uv.lock").write_bytes(b"lock = 1\n")
    (repo / "server" / "data").mkdir(parents=True)
    (repo / "server" / "data" / "user.txt").write_text("keep-me", encoding="utf-8")
    (repo / "server" / "data" / "locket.toml").write_text("timezone = 'Asia/Shanghai'\n", encoding="utf-8")
    (repo / "server" / ".env").write_text("SECRET=keep\n", encoding="utf-8")
    (repo / "skills" / "locket").mkdir(parents=True)
    (repo / "skills" / "locket" / "SKILL.md").write_text("old-skill\n", encoding="utf-8")
    return repo


def test_check_and_apply_update_with_sha256_and_rollback(tmp_path: Path) -> None:
    repo = _fake_repo(tmp_path)
    # Bump own package version in archive while keeping dependencies identical -> must NOT trigger deps_changed even across CRLF/LF!
    archive_bytes = _build_tar_gz({
        "server/src/locket_server/__init__.py": '__version__ = "1.1.0"\n',
        "server/pyproject.toml": '[project]\nversion = "1.1.0"\ndependencies = ["httpx>=0.28.1"]\n',
        "server/uv.lock": '[[package]]\nname = "locket-server"\nversion = "1.1.0"\n',
        "skills/locket/SKILL.md": "new-skill\n",
    })
    (repo / "server" / "pyproject.toml").write_text('[project]\nversion = "1.0.0"\ndependencies = ["httpx>=0.28.1"]\n', encoding="utf-8")
    (repo / "server" / "uv.lock").write_text('[[package]]\nname = "locket-server"\nversion = "1.0.0"\n', encoding="utf-8")
    sha = hashlib.sha256(archive_bytes).hexdigest()
    release_payload = {
        "tag_name": "v1.1.0",
        "draft": False,
        "prerelease": False,
        "html_url": "https://github.com/gyf2026/locket/releases/tag/v1.1.0",
        "body": "## Changes\n- Better MCP sync",
        "published_at": "2026-12-08T04:00:00Z",
        "assets": [
            {
                "name": "locket-v1.1.0.tar.gz",
                "browser_download_url": "https://github.com/gyf2026/locket/releases/download/v1.1.0/locket-v1.1.0.tar.gz",
            },
            {
                "name": "locket-v1.1.0.zip",
                "browser_download_url": "https://github.com/gyf2026/locket/releases/download/v1.1.0/locket-v1.1.0.zip",
            },
            {
                "name": "SHA256SUMS.txt",
                "browser_download_url": "https://github.com/gyf2026/locket/releases/download/v1.1.0/SHA256SUMS.txt",
            },
        ],
    }

    bad_sha = {"corrupt": False}

    def handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if u.endswith("/releases/latest"):
            return httpx.Response(200, json=release_payload)
        if u.endswith("SHA256SUMS.txt"):
            digest = "f" * 64 if bad_sha["corrupt"] else sha
            return httpx.Response(
                200,
                text=f"{digest}  locket-v1.1.0.tar.gz\n{digest}  locket-v1.1.0.zip\n",
            )
        if u.endswith("locket-v1.1.0.tar.gz") or u.endswith("locket-v1.1.0.zip"):
            return httpx.Response(200, content=archive_bytes, headers={"content-length": str(len(archive_bytes))})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    backed_up: list[str] = []
    restarted: list[str] = []

    mgr = UpdateManager(
        repo_root=repo,
        current_version="1.0.0",
        config_fn=lambda: UpdateConfig(check_enabled=True, repo="gyf2026/locket", mirror="https://gh-proxy.com"),
        in_container_fn=lambda: False,
        backup_fn=lambda: backed_up.append("ok") or (tmp_path / "b.bak"),
        restart_fn=lambda mode="process": restarted.append(mode) or True,
        http_client_factory=lambda: httpx.Client(transport=transport),
    )

    detail = mgr.check_now(force=True)
    assert detail["available"] is True and detail["latest_version"] == "1.1.0"
    assert detail["can_auto_update"] is True

    # Corrupted SHA-256 must abort BEFORE modifying any file
    bad_sha["corrupt"] = True
    with pytest.raises(ValueError, match="SHA-256"):
        mgr.apply_update_sync(
            target_version="1.1.0",
            asset_name="locket-v1.1.0.tar.gz",
            asset_url="https://github.com/gyf2026/locket/releases/download/v1.1.0/locket-v1.1.0.tar.gz",
            sums_url="https://github.com/gyf2026/locket/releases/download/v1.1.0/SHA256SUMS.txt",
            mirror="https://gh-proxy.com",
        )
    assert '__version__ = "1.0.0"' in (repo / "server" / "src" / "locket_server" / "__init__.py").read_text(encoding="utf-8")

    # Valid SHA-256 applies cleanly while preserving data/, locket.toml, .env
    bad_sha["corrupt"] = False
    ok = mgr.apply_update_sync(
        target_version="1.1.0",
        asset_name="locket-v1.1.0.tar.gz",
        asset_url="https://github.com/gyf2026/locket/releases/download/v1.1.0/locket-v1.1.0.tar.gz",
        sums_url="https://github.com/gyf2026/locket/releases/download/v1.1.0/SHA256SUMS.txt",
        mirror="https://gh-proxy.com",
    )
    assert ok is True
    assert backed_up == ["ok"] and restarted == ["process"]
    assert '__version__ = "1.1.0"' in (repo / "server" / "src" / "locket_server" / "__init__.py").read_text(encoding="utf-8")
    assert "new-skill" in (repo / "skills" / "locket" / "SKILL.md").read_text(encoding="utf-8")
    assert (repo / "server" / "data" / "user.txt").read_text(encoding="utf-8") == "keep-me"
    assert "Asia/Shanghai" in (repo / "server" / "data" / "locket.toml").read_text(encoding="utf-8")
    assert (repo / "server" / ".env").read_text(encoding="utf-8") == "SECRET=keep\n"

    # Draft/prerelease must be ignored
    release_payload["prerelease"] = True
    assert mgr.check_now(force=True)["available"] is False


def test_update_admin_rest_and_container_guard(tmp_path: Path) -> None:
    cfg_path = tmp_path / "locket.toml"
    cfg = load_config(cfg_path)
    cfg = cfg.__class__(**{**cfg.__dict__, "data_dir": tmp_path / "data", "config_path": cfg_path})
    rt = build_runtime(cfg, chat=None)
    assert rt.updater is not None
    release_payload = {
        "tag_name": "v2.0.0",
        "draft": False,
        "prerelease": False,
        "html_url": "https://github.com/gyf2026/locket/releases/tag/v2.0.0",
        "body": "Major update",
        "assets": [{"name": "locket-v2.0.0.tar.gz", "browser_download_url": "https://example.com/v2.tar.gz"}],
    }
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=release_payload))
    rt.updater = UpdateManager(
        repo_root=_fake_repo(tmp_path),
        current_version="1.0.0",
        config_fn=lambda: rt.cfg.updates,
        in_container_fn=lambda: True,
        http_client_factory=lambda: httpx.Client(transport=transport),
    )
    admin = AdminService(rt.store, rt)
    with pytest.raises(OwnerOnly):
        admin.apply_update(AGENT_ADMIN)

    with TestClient(create_app(rt), client=("127.0.0.1", 1), base_url="http://localhost:8765") as client:
        st = client.get("/api/status").json()
        assert st["update"]["current_version"] == "1.0.0"

        chk = client.post("/api/admin/update/check", json={}, headers={"X-Locket-Admin": "1"})
        assert chk.status_code == 200
        cdata = chk.json()
        assert cdata["available"] is True and cdata["latest_version"] == "2.0.0"
        assert cdata["in_container"] is True and cdata["can_auto_update"] is False

        # In container mode, /update/apply rejects cleanly with Docker instruction
        app_res = client.post("/api/admin/update/apply", json={}, headers={"X-Locket-Admin": "1"})
        assert app_res.status_code == 400 and "Docker" in app_res.json()["error"]

        upd_cfg = client.post(
            "/api/admin/update/settings",
            json={"check_enabled": False, "mirror": "https://gh-proxy.com/"},
            headers={"X-Locket-Admin": "1"},
        )
        assert upd_cfg.status_code == 200
        got = client.get("/api/admin/update").json()
        assert got["settings"]["check_enabled"] is False
        assert got["settings"]["mirror"] == "https://gh-proxy.com"



@pytest.mark.parametrize("wait_result", [0, 258])
def test_windows_helper_waits_without_signalling_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wait_result: int,
) -> None:
    script: list[str] = []
    monkeypatch.setattr("locket_server.updater.shutil.which", lambda _: "uv.exe")
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kwargs: script.append(argv[2]))
    _spawn_windows_update_helper(1234, tmp_path, True, ["python.exe", "-m", "locket_server", "serve"])
    calls = []
    monkeypatch.setitem(sys.modules, "_winapi", SimpleNamespace(
        OpenProcess=lambda *args: calls.append(("open", args)) or "process-handle",
        WaitForSingleObject=lambda *args: calls.append(("wait", args)) or wait_result,
        CloseHandle=lambda handle: calls.append(("close", handle)),
        WAIT_OBJECT_0=0,
    ))
    monkeypatch.setattr(subprocess, "run", lambda argv, **kwargs: calls.append(("sync", argv)))
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kwargs: calls.append(("restart", argv)))

    if wait_result == 0:
        exec(script[0], {})
        assert [call[0] for call in calls] == ["open", "wait", "close", "sync", "restart"]
    else:
        with pytest.raises(TimeoutError):
            exec(script[0], {})
        assert [call[0] for call in calls] == ["open", "wait", "close"]
    assert calls[0][1] == (0x00100000, False, 1234)
    assert calls[1][1] == ("process-handle", 90_000)


def test_incremental_diff_rules_hot_update_and_manifest_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _fake_repo(tmp_path)
    (repo / "server" / "src" / "locket_server" / "unchanged.py").write_bytes(b"KEEP = 1\n")
    (repo / "server" / "src" / "locket_server" / "stale_removed.py").write_text("OLD = 1\n", encoding="utf-8")
    fake_home = tmp_path / "home"
    installed_skill = fake_home / ".agents" / "skills" / "locket"
    installed_skill.mkdir(parents=True)
    (installed_skill / "SKILL.md").write_text("old-skill\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    monkeypatch.setattr(Path, "home", staticmethod(lambda: fake_home))

    # Release where ONLY skills changed compared to repo? First test manifest preview + rules-only hot-update
    rules_only_tar = _build_tar_gz({
        "server/src/locket_server/__init__.py": '__version__ = "1.0.0"\n',
        "server/src/locket_server/unchanged.py": "KEEP = 1\n",
        "server/pyproject.toml": '[project]\nversion = "1.0.0"\n',
        "server/uv.lock": "lock = 1\n",
        "skills/locket/SKILL.md": "hot-updated-skill\n",
    })
    rules_sha = hashlib.sha256(rules_only_tar).hexdigest()
    manifest_payload = {
        "format": 1,
        "version": "1.0.1",
        "files": {
            "server/src/locket_server/__init__.py": hashlib.sha256(b'__version__ = "1.0.0"\n').hexdigest(),
            "server/src/locket_server/unchanged.py": hashlib.sha256(b"KEEP = 1\n").hexdigest(),
            "server/pyproject.toml": hashlib.sha256(b'[project]\nversion = "1.0.0"\n').hexdigest(),
            "server/uv.lock": hashlib.sha256(b"lock = 1\n").hexdigest(),
            "skills/locket/SKILL.md": hashlib.sha256(b"hot-updated-skill\n").hexdigest(),
        },
    }
    release_payload = {
        "tag_name": "v1.0.1",
        "draft": False,
        "prerelease": False,
        "assets": [
            {
                "name": "locket-v1.0.1.tar.gz",
                "browser_download_url": "https://github.com/gyf2026/locket/releases/download/v1.0.1/locket-v1.0.1.tar.gz",
            },
            {
                "name": "locket-v1.0.1-manifest.json",
                "browser_download_url": "https://github.com/gyf2026/locket/releases/download/v1.0.1/locket-v1.0.1-manifest.json",
            },
            {
                "name": "SHA256SUMS.txt",
                "browser_download_url": "https://github.com/gyf2026/locket/releases/download/v1.0.1/SHA256SUMS.txt",
            },
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if u.endswith("/releases/latest"):
            return httpx.Response(200, json=release_payload)
        if u.endswith("locket-v1.0.1-manifest.json"):
            return httpx.Response(200, json=manifest_payload)
        if u.endswith("SHA256SUMS.txt"):
            return httpx.Response(200, text=f"{rules_sha}  locket-v1.0.1.tar.gz\n")
        if u.endswith("locket-v1.0.1.tar.gz"):
            return httpx.Response(200, content=rules_only_tar, headers={"content-length": str(len(rules_only_tar))})
        return httpx.Response(404)

    restarted: list[str] = []
    notified: list[bool] = []
    mgr = UpdateManager(
        repo_root=repo,
        current_version="1.0.0",
        config_fn=lambda: UpdateConfig(check_enabled=True, repo="gyf2026/locket", mirror=""),
        in_container_fn=lambda: False,
        restart_fn=lambda mode="process": restarted.append(mode) or True,
        http_client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)),
        on_rules_updated=lambda: notified.append(True),
    )

    detail = mgr.check_now(force=True)
    assert detail["change_summary"] is not None
    assert "skills" in detail["change_summary"]["categories"]
    assert detail["change_summary"]["deps_changed"] is False

    # scope="rules" hot-updates skills/, refreshes ~/.agents/skills/locket, fires callback, and skips restart
    ok_rules = mgr.apply_update_sync(
        target_version="1.0.1",
        asset_name="locket-v1.0.1.tar.gz",
        asset_url=release_payload["assets"][0]["browser_download_url"],
        sums_url=release_payload["assets"][2]["browser_download_url"],
        scope="rules",
    )
    assert ok_rules is True
    assert restarted == []
    assert notified == [True]
    assert (installed_skill / "SKILL.md").read_text(encoding="utf-8") == "hot-updated-skill\n"
    # Python files untouched in rules scope
    assert (repo / "server" / "src" / "locket_server" / "stale_removed.py").is_file()

    # Now apply scope="core": removes stale_removed.py, skips unchanged.py, skips pyproject.toml/uv.lock, triggers restart
    unchanged_path = repo / "server" / "src" / "locket_server" / "unchanged.py"
    unchanged_mtime = unchanged_path.stat().st_mtime_ns
    ok_core = mgr.apply_update_sync(
        target_version="1.0.1",
        asset_name="locket-v1.0.1.tar.gz",
        asset_url=release_payload["assets"][0]["browser_download_url"],
        sums_url=release_payload["assets"][2]["browser_download_url"],
        scope="core",
    )
    assert ok_core is True
    assert restarted == ["process"]
    assert not (repo / "server" / "src" / "locket_server" / "stale_removed.py").exists()
    assert unchanged_path.stat().st_mtime_ns == unchanged_mtime
    assert mgr.detail()["last_diff"]["unchanged_count"] >= 2


# ---- B-27：回滚快照、取消更新、断点续传 ----

_ASSET = "locket-v1.1.0.tar.gz"
_ASSET_URL = f"https://github.com/gyf2026/locket/releases/download/v1.1.0/{_ASSET}"
_SUMS_URL = "https://github.com/gyf2026/locket/releases/download/v1.1.0/SHA256SUMS.txt"


@pytest.mark.parametrize("check_enabled", [True, False])
def test_skipped_background_check_does_not_block_update_status(tmp_path: Path, check_enabled: bool) -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        if request.url.path.endswith("/releases"):
            return httpx.Response(200, json=[{
                "tag_name": "v1.1.0",
                "assets": [
                    {"name": _ASSET, "browser_download_url": _ASSET_URL},
                    {"name": "SHA256SUMS.txt", "browser_download_url": _SUMS_URL},
                    {
                        "name": "locket-v1.1.0-manifest.json",
                        "browser_download_url": _ASSET_URL.replace(".tar.gz", "-manifest.json"),
                    },
                ],
            }])
        raise httpx.ReadTimeout("release manifest unavailable", request=request)

    mgr = UpdateManager(
        repo_root=_fake_repo(tmp_path),
        current_version="1.0.0",
        config_fn=lambda: UpdateConfig(check_enabled=check_enabled),
        in_container_fn=lambda: False,
        http_client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)),
    )
    checked = mgr.check_now(force=True)
    assert checked["available"] is True and checked["latest_version"] == "1.1.0"
    assert checked["check_error"] is None and checked["change_summary"] is None
    done = threading.Event()
    result = []

    def run() -> None:
        result.append(mgr.check_now())
        result.append(mgr.summary())
        done.set()

    threading.Thread(target=run, daemon=True).start()
    assert done.wait(2), "The skipped update check must release the status lock"
    assert result[0]["checked_at"] == checked["checked_at"] == result[1]["checked_at"]
    assert len(requests) == 2


def _release_transport(archive_bytes: bytes) -> httpx.MockTransport:
    """模拟 GitHub Release：只提供 tar.gz 与 SHA256SUMS.txt。"""
    sha = hashlib.sha256(archive_bytes).hexdigest()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/releases/latest"):
            return httpx.Response(
                200,
                json={
                    "tag_name": "v1.1.0",
                    "draft": False,
                    "prerelease": False,
                    "assets": [
                        {"name": _ASSET, "browser_download_url": _ASSET_URL},
                        {"name": "SHA256SUMS.txt", "browser_download_url": _SUMS_URL},
                    ],
                },
            )
        if url.endswith("SHA256SUMS.txt"):
            return httpx.Response(200, text=f"{sha}  {_ASSET}\n")
        if url.endswith(_ASSET):
            return httpx.Response(
                200,
                content=archive_bytes,
                headers={"content-length": str(len(archive_bytes)), "etag": '"rel-1"'},
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def _b27_archive() -> bytes:
    # 依赖文件与仓库完全一致 -> 不会触发 uv sync；只改代码与 Skill。
    return _build_tar_gz({
        "server/src/locket_server/__init__.py": '__version__ = "1.1.0"\n',
        "server/pyproject.toml": '[project]\nversion = "1.0.0"\ndependencies = ["httpx>=0.28.1"]\n',
        "server/uv.lock": "lock = 1\n",
        "skills/locket/SKILL.md": "new-skill\n",
        "skills/locket/NEW.md": "added\n",
    })


def _b27_repo(tmp_path: Path) -> Path:
    repo = _fake_repo(tmp_path)
    (repo / "server" / "pyproject.toml").write_text(
        '[project]\nversion = "1.0.0"\ndependencies = ["httpx>=0.28.1"]\n', encoding="utf-8",
    )
    (repo / "server" / "uv.lock").write_text("lock = 1\n", encoding="utf-8")
    return repo


def _b27_manager(
    repo: Path,
    transport: httpx.MockTransport,
    *,
    backup_fn: Callable[[], Path] | None = None,
    restart_fn: Callable[[str], bool] | None = None,
) -> UpdateManager:
    return UpdateManager(
        repo_root=repo,
        current_version="1.0.0",
        config_fn=lambda: UpdateConfig(check_enabled=True, repo="gyf2026/locket", mirror=""),
        in_container_fn=lambda: False,
        backup_fn=backup_fn,
        restart_fn=restart_fn,
        http_client_factory=lambda: httpx.Client(transport=transport),
    )


def _apply(mgr: UpdateManager) -> bool:
    return mgr.apply_update_sync(
        target_version="1.1.0", asset_name=_ASSET, asset_url=_ASSET_URL, sums_url=_SUMS_URL,
    )


def test_runtime_updater_backs_up_the_live_database_before_replacing_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _b27_repo(tmp_path)
    cfg = replace(load_config(tmp_path / "locket.toml"), data_dir=repo / "server" / "data")
    rt = build_runtime(cfg)
    try:
        mgr = rt.updater
        assert mgr is not None
        mgr.repo_root = repo
        transport = _release_transport(_b27_archive())
        monkeypatch.setattr(mgr, "_client_factory", lambda: httpx.Client(transport=transport))
        monkeypatch.setattr(mgr, "_refresh_rules", lambda: None)
        source_id = rt.store.ensure_source("before-update", "file")
        swap = mgr._swap_managed_files

        def swap_after_backup(src_root: Path, rollback_dir: Path, *, scope: str = "all") -> dict[str, object]:
            (snapshot,) = cfg.backups_dir.glob("before-update-*.sqlite3")
            with closing(sqlite3.connect(snapshot)) as db:
                assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
                source = db.execute("SELECT name FROM sources WHERE id = ?", (source_id,)).fetchone()
                assert source == ("before-update",)
            return swap(src_root, rollback_dir, scope=scope)

        monkeypatch.setattr(mgr, "_swap_managed_files", swap_after_backup)
        assert _apply(mgr) is True
    finally:
        rt.store.close()


def test_rollback_snapshot_survives_the_update_and_can_be_restored(tmp_path: Path) -> None:
    repo = _b27_repo(tmp_path)
    restarted: list[str] = []
    mgr = _b27_manager(
        repo, _release_transport(_b27_archive()),
        restart_fn=lambda mode="process": restarted.append(mode) or True,
    )

    assert _apply(mgr) is True
    assert (repo / "skills" / "locket" / "NEW.md").is_file()

    # 更新完成后回滚快照仍然留在磁盘上（不再随临时目录消失）
    snaps = list((repo / ".locket-rollback").iterdir())
    assert len(snaps) == 1 and (snaps[0] / "manifest.json").is_file()
    info = mgr.detail()["rollback"]
    assert info["available"] is True
    assert info["version"] == "1.0.0" and info["target_version"] == "1.1.0"

    assert mgr.rollback_last() is True
    assert '__version__ = "1.0.0"' in (repo / "server" / "src" / "locket_server" / "__init__.py").read_text(encoding="utf-8")
    assert (repo / "skills" / "locket" / "SKILL.md").read_text(encoding="utf-8") == "old-skill\n"
    assert not (repo / "skills" / "locket" / "NEW.md").exists()  # 更新时新增的文件回退后要消失
    assert (repo / "server" / "data" / "user.txt").read_text(encoding="utf-8") == "keep-me"
    assert (repo / "server" / ".env").read_text(encoding="utf-8") == "SECRET=keep\n"
    assert mgr.current_version == "1.0.0"
    assert restarted == ["process", "process"]

    # 快照用完即删，不会重复"回退到同一版"
    assert mgr.detail()["rollback"]["available"] is False
    with pytest.raises(ValueError, match="没有可回退"):
        mgr.rollback_last()


def test_download_resumes_from_a_partial_file(tmp_path: Path) -> None:
    repo = _b27_repo(tmp_path)
    payload = b"x" * 200_000
    seen: list[httpx.Request] = []
    cut = {"left": 1}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        rng = request.headers.get("range")
        if rng:
            start = int(rng.split("=", 1)[1].split("-", 1)[0])
            body = payload[start:]
            return httpx.Response(
                206,
                content=body,
                headers={
                    "content-length": str(len(body)),
                    "content-range": f"bytes {start}-{len(payload) - 1}/{len(payload)}",
                    "etag": '"rel-1"',
                },
            )
        if cut["left"]:
            cut["left"] -= 1

            def broken() -> Iterator[bytes]:
                yield payload[: len(payload) // 2]
                raise httpx.ReadError("连接中断", request=request)

            return httpx.Response(
                200, content=broken(), headers={"content-length": str(len(payload)), "etag": '"rel-1"'},
            )
        return httpx.Response(200, content=payload, headers={"content-length": str(len(payload)), "etag": '"rel-1"'})

    mgr = _b27_manager(repo, httpx.MockTransport(handler))
    dest = tmp_path / "pkg.tar.gz"
    part = repo / ".locket-update" / f"{dest.name}.part"
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(httpx.ReadError):
            mgr._download_with_fallback(client, [_ASSET_URL], dest, "1.1.0")
        # 断了以后已下载的部分要留着，不能从头再来
        have = part.stat().st_size
        assert 0 < have < len(payload)
        assert not dest.exists()

        mgr._download_with_fallback(client, [_ASSET_URL], dest, "1.1.0")

    assert dest.read_bytes() == payload
    assert not part.exists()
    ranged = [r for r in seen if r.headers.get("range")]
    assert len(ranged) == 1
    assert ranged[0].headers["range"] == f"bytes={have}-"
    assert ranged[0].headers["if-range"] == '"rel-1"'


def test_cancelling_an_update_keeps_the_original_version(tmp_path: Path) -> None:
    repo = _b27_repo(tmp_path)
    mgr = _b27_manager(repo, _release_transport(_b27_archive()))

    with pytest.raises(ValueError, match="没有正在进行的更新"):
        mgr.cancel_update()

    mgr._cancel.set()  # 相当于用户在下载阶段点了"取消更新"
    with pytest.raises(UpdateCancelled):
        _apply(mgr)
    assert '__version__ = "1.0.0"' in (repo / "server" / "src" / "locket_server" / "__init__.py").read_text(encoding="utf-8")
    assert (repo / "skills" / "locket" / "SKILL.md").read_text(encoding="utf-8") == "old-skill\n"
    assert mgr.detail()["rollback"]["available"] is False


def test_cancelled_update_worker_returns_to_idle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _b27_repo(tmp_path)
    mgr = _b27_manager(repo, _release_transport(_b27_archive()))

    def cancelled(*_args: object, **_kwargs: object) -> None:
        raise UpdateCancelled("已取消更新")

    monkeypatch.setattr(mgr, "_download_with_fallback", cancelled)
    assert mgr.check_now(force=True)["available"] is True
    # start_update 启动后台线程后立即返回快照;若取消失效发生在返回前,状态可能已是 idle。
    assert mgr.start_update()["apply"]["state"] in {"running", "idle"}

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and mgr.detail()["apply"]["state"] == "running":
        time.sleep(0.02)
    apply = mgr.detail()["apply"]
    assert apply["state"] == "idle" and "取消" in apply["message"]


def test_update_aborts_when_the_pre_update_backup_fails(tmp_path: Path) -> None:
    repo = _b27_repo(tmp_path)

    def broken_backup() -> Path:
        raise RuntimeError("磁盘已满")

    mgr = _b27_manager(repo, _release_transport(_b27_archive()), backup_fn=broken_backup)
    with pytest.raises(ValueError, match="备份失败"):
        _apply(mgr)
    assert '__version__ = "1.0.0"' in (repo / "server" / "src" / "locket_server" / "__init__.py").read_text(encoding="utf-8")
    assert (repo / "skills" / "locket" / "SKILL.md").read_text(encoding="utf-8") == "old-skill\n"


def test_cancel_is_rejected_after_the_update_starts_replacing_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _b27_repo(tmp_path)
    mgr = _b27_manager(repo, _release_transport(_b27_archive()))
    swap = mgr._swap_managed_files
    refused = []
    mgr._cancellable = True  # start_update opens the cancellation window before the worker runs.

    def try_cancelling(*args, **kwargs):
        with pytest.raises(ValueError):
            mgr.cancel_update()
        refused.append(True)
        return swap(*args, **kwargs)

    monkeypatch.setattr(mgr, "_swap_managed_files", try_cancelling)
    assert _apply(mgr)
    assert refused == [True]


def test_rollback_refreshes_installed_skills(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _b27_repo(tmp_path)
    mgr = _b27_manager(repo, _release_transport(_b27_archive()))
    installed = []

    def read_installed(*, skill_src: Path) -> None:
        installed.append((skill_src / "SKILL.md").read_text(encoding="utf-8"))

    monkeypatch.setattr("locket_server.updater.refresh_installed_skills", read_installed)
    notifications = []
    mgr.set_on_rules_updated(lambda: notifications.append(True))
    assert mgr.apply_update_sync(
        target_version="1.1.0", asset_name=_ASSET, asset_url=_ASSET_URL, sums_url=_SUMS_URL, scope="rules",
    )
    assert mgr.rollback_last()
    assert installed == ["new-skill\n", "old-skill\n"]
    assert notifications == [True, True]


def test_failed_rollback_preserves_installed_files_and_can_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shutil

    repo = _b27_repo(tmp_path)
    mgr = _b27_manager(repo, _release_transport(_b27_archive()))
    monkeypatch.setattr("locket_server.updater.refresh_installed_skills", lambda **_: None)
    assert _apply(mgr)
    copy = shutil.copy2

    def fail_restoring_skill(src, dst):
        if ".locket-rollback" in src.parts and src.name == "SKILL.md":
            raise OSError("copy failed")
        return copy(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "copy2", fail_restoring_skill)
        with pytest.raises(OSError, match="copy failed"):
            mgr.rollback_last()

    assert (repo / "skills" / "locket" / "NEW.md").is_file()
    assert (repo / "skills" / "locket" / "SKILL.md").read_text(encoding="utf-8") == "new-skill\n"
    assert (repo / "server/src/locket_server/__init__.py").read_text(encoding="utf-8") == '__version__ = "1.1.0"\n'
    assert mgr.detail()["rollback"]["available"]
    assert mgr.rollback_last()


def test_update_cancel_and_rollback_admin_rest(tmp_path: Path) -> None:
    cfg_path = tmp_path / "locket.toml"
    cfg = load_config(cfg_path)
    cfg = cfg.__class__(**{**cfg.__dict__, "data_dir": tmp_path / "data", "config_path": cfg_path})
    rt = build_runtime(cfg, chat=None)
    admin = AdminService(rt.store, rt)
    owner = Principal("owner", frozenset({"owner", "admin", "read", "write"}))
    try:
        with pytest.raises(OwnerOnly):
            admin.cancel_update(AGENT_ADMIN)
        with pytest.raises(OwnerOnly):
            admin.rollback_update(AGENT_ADMIN)
        with pytest.raises(InvalidInput):
            admin.cancel_update(owner)
        with pytest.raises(InvalidInput):
            admin.rollback_update(owner)
    finally:
        rt.store.close()

    rt2 = build_runtime(cfg, chat=None)
    with TestClient(create_app(rt2), client=("127.0.0.1", 1), base_url="http://localhost:8765") as client:
        assert client.post("/api/admin/update/cancel", json={}, headers={"X-Locket-Admin": "1"}).status_code == 400
        assert client.post("/api/admin/update/rollback", json={}, headers={"X-Locket-Admin": "1"}).status_code == 400


def test_rollback_blocks_unknown_or_incompatible_db_before_writing(tmp_path):
    repo = _b27_repo(tmp_path)
    mgr = _b27_manager(repo, _release_transport(_b27_archive()), backup_fn=lambda: tmp_path / "before.sqlite3")
    _apply(mgr)
    manifest = next((repo / ".locket-rollback").glob("*/manifest.json"))
    doc = json.loads(manifest.read_text())
    assert doc["database_backup"] == "before.sqlite3"
    doc.pop("database_version")
    manifest.write_text(json.dumps(doc))
    assert not mgr.detail()["rollback"]["available"]
    with pytest.raises(ValueError, match="before.sqlite3"):
        mgr.rollback_last()
    assert (repo / "skills/locket/NEW.md").is_file()


def test_disk_full_or_interrupted_update_has_recovery_point(tmp_path, monkeypatch):
    from types import SimpleNamespace
    repo = _b27_repo(tmp_path)
    mgr = _b27_manager(repo, _release_transport(_b27_archive()))
    with monkeypatch.context() as patch:
        patch.setattr("locket_server.updater.shutil.disk_usage", lambda _: SimpleNamespace(free=0))
        with pytest.raises(ValueError, match="磁盘空间"):
            _apply(mgr)
    assert not mgr.detail()["rollback"]["available"]
    with monkeypatch.context() as patch:
        def interrupt(*args, **kwargs):
            (repo / "skills/locket/SKILL.md").write_text("partial")
            raise KeyboardInterrupt()
        patch.setattr(mgr, "_swap_managed_files", interrupt)
        with pytest.raises(KeyboardInterrupt):
            _apply(mgr)
    fresh = _b27_manager(repo, _release_transport(_b27_archive()))
    assert fresh.detail()["rollback"]["available"]
    fresh.rollback_last()
    assert (repo / "skills/locket/SKILL.md").read_text() == "old-skill\n"
