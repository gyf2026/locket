"""Cross-platform local client detection, safe atomic MCP merge, skill installation, and admin endpoints."""

from __future__ import annotations

import hashlib
import json
import os
import tomllib
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from locket_server.admin import OWNER, AdminService, OwnerOnly
from locket_server.app import Runtime, build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.client_detect import (
    apply_mcp_config,
    detect_local_clients,
    install_skill_for_client,
    preflight_client_config,
    remove_mcp_config,
    remove_skill_for_client,
)
from locket_server.config import load_config
from locket_server.connect import LOCAL_CLIENTS, ONLINE_CLIENTS, READ_TOOLS
from locket_server.service import InvalidInput, PermissionDenied
from locket_server.store import Principal

TOKEN = "lk_test_token_abc123"
URL = "http://127.0.0.1:8765/mcp"
SERVER_DIR = Path("/opt/locket/server")
W = {"X-Locket-Admin": "1"}


def _by_client(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {item["client"]: item for item in items}


def _make_skill_src(root: Path) -> Path:
    src = root / "skills" / "locket"
    (src / "scripts").mkdir(parents=True, exist_ok=True)
    (src / "SKILL.md").write_text("# Locket Skill\n", encoding="utf-8")
    (src / "scripts" / "helper.py").write_text("print('ok')\n", encoding="utf-8")
    return src


# ---- 1. Cross-platform detection ----


def test_detect_empty_home_detects_nothing(tmp_path: Path) -> None:
    for plat in ("darwin", "win32", "linux"):
        items = detect_local_clients(home=tmp_path, platform=plat, which_fn=lambda _: None, env={})
        by_id = _by_client(items)
        assert set(by_id) == set(LOCAL_CLIENTS)
        assert all(not item["detected"] for item in items)


def test_detect_all_local_platforms_darwin(tmp_path: Path) -> None:
    (tmp_path / ".workbuddy").mkdir()
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".claude.json").write_text("{}", encoding="utf-8")
    (tmp_path / "Library" / "Application Support" / "Claude").mkdir(parents=True)
    (tmp_path / ".kiro").mkdir()
    (tmp_path / ".gemini" / "config").mkdir(parents=True)
    (tmp_path / ".dsh").mkdir()
    (tmp_path / ".hermes").mkdir()
    (tmp_path / ".openclaw").mkdir()
    (tmp_path / ".cursor").mkdir()
    (tmp_path / ".vscode").mkdir()
    (tmp_path / ".codeium" / "windsurf").mkdir(parents=True)
    (tmp_path / "Library" / "Application Support" / "Trae" / "User").mkdir(parents=True)
    (tmp_path / "Applications" / "Cherry Studio.app").mkdir(parents=True)

    by_id = _by_client(detect_local_clients(home=tmp_path, platform="darwin", which_fn=lambda _: None, env={}))
    for cid in LOCAL_CLIENTS:
        assert by_id[cid]["detected"] is True, f"{cid} should be detected"
    assert by_id["cherry-studio"]["can_auto_write"] is False
    assert by_id["cherry-studio"]["config_path"] is None
    assert Path(by_id["claude-desktop"]["config_path"]).as_posix().endswith(
        "Library/Application Support/Claude/claude_desktop_config.json"
    )


def test_detect_win32_and_linux_paths_and_clis(tmp_path: Path) -> None:
    appdata = tmp_path / "Roaming"
    localappdata = tmp_path / "Local"
    (appdata / "Claude").mkdir(parents=True)
    (appdata / "Code" / "User").mkdir(parents=True)
    (localappdata / "Programs" / "WorkBuddy").mkdir(parents=True)
    env_win = {"APPDATA": str(appdata), "LOCALAPPDATA": str(localappdata), "OPENCLAW_CONFIG_PATH": str(tmp_path / "custom-oc.json")}

    win_by_id = _by_client(
        detect_local_clients(
            home=tmp_path,
            platform="win32",
            which_fn=lambda cmd: f"C:\\bin\\{cmd}.exe" if cmd in {"codex", "gemini", "dsh", "hermes"} else None,
            env=env_win,
        )
    )
    assert win_by_id["claude-desktop"]["detected"] is True
    assert win_by_id["claude-desktop"]["config_path"] == str(appdata / "Claude" / "claude_desktop_config.json")
    assert win_by_id["vscode"]["detected"] is True
    assert win_by_id["vscode"]["config_path"] == str(appdata / "Code" / "User" / "mcp.json")
    assert win_by_id["workbuddy"]["detected"] is True
    assert win_by_id["codex"]["detected"] is True and "cli:codex" in win_by_id["codex"]["signals"]
    assert win_by_id["gemini-cli"]["detected"] is True and "cli:gemini" in win_by_id["gemini-cli"]["signals"]
    assert win_by_id["deepseek-harness"]["detected"] is True
    assert win_by_id["hermes"]["detected"] is True
    assert win_by_id["openclaw"]["detected"] is True
    assert win_by_id["openclaw"]["config_path"] == str(tmp_path / "custom-oc.json")

    xdg = tmp_path / "xdg"
    (xdg / "Claude").mkdir(parents=True)
    lin_by_id = _by_client(
        detect_local_clients(
            home=tmp_path,
            platform="linux",
            which_fn=lambda cmd: "/usr/bin/workbuddy" if cmd == "workbuddy" else None,
            env={"XDG_CONFIG_HOME": str(xdg)},
        )
    )
    assert lin_by_id["claude-desktop"]["detected"] is True
    assert lin_by_id["claude-desktop"]["config_path"] == str(xdg / "Claude" / "claude_desktop_config.json")
    assert lin_by_id["workbuddy"]["detected"] is True and "cli:workbuddy" in lin_by_id["workbuddy"]["signals"]


# ---- 2. Safe merge, backup, atomic write, corruption protection ----


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
@pytest.mark.parametrize("client", [name for name in LOCAL_CLIENTS if name != "cherry-studio"])
def test_one_click_detect_write_and_remove_use_same_config(tmp_path: Path, client: str, platform: str) -> None:
    args = {"home": tmp_path, "platform": platform, "env": {}}
    applied = apply_mcp_config(client, TOKEN, URL, **args)
    assert applied["auto_written"]
    detected = _by_client(detect_local_clients(which_fn=lambda _: None, **args))[client]
    assert detected["already_configured"]
    assert detected["config_path"] == applied["config_path"]
    hashes = preflight_client_config(client, **args)["token_hashes"]
    assert hashes == {hashlib.sha256(TOKEN.encode()).hexdigest()}
    removed = remove_mcp_config(client, token_hashes=hashes, **args)
    assert removed["removed"]
    assert removed["config_path"] == applied["config_path"]


@pytest.mark.parametrize(("client", "overrides", "relative_path"), [
    ("codex", {"CODEX_HOME": "~/alt"}, "alt/config.toml"),
    ("claude-code", {"CLAUDE_CONFIG_DIR": "~/alt"}, "alt/.claude.json"),
    ("gemini-cli", {"GEMINI_CLI_HOME": "~/alt"}, "alt/.gemini/settings.json"),
    ("deepseek-harness", {"DSH_HOME": "~/alt", "DSH_PROFILE": "desktop"}, "alt/profiles/desktop/cordis.patch.yml"),
    ("hermes", {"HERMES_HOME": "~/alt"}, "alt/config.yaml"),
    ("openclaw", {"OPENCLAW_HOME": "~/alt"}, "alt/.openclaw/openclaw.json"),
    ("openclaw", {"OPENCLAW_HOME": "~/ignored", "OPENCLAW_STATE_DIR": "~/alt"}, "alt/openclaw.json"),
    ("openclaw", {"OPENCLAW_STATE_DIR": "~/ignored", "OPENCLAW_CONFIG_PATH": "~/alt/custom.json"}, "alt/custom.json"),
    ("vscode", {"COPILOT_HOME": "~/alt"}, "alt/mcp-config.json"),
])
def test_one_click_respects_client_home_overrides(
    tmp_path: Path, client: str, overrides: dict[str, str], relative_path: str,
) -> None:
    args = {"home": tmp_path, "platform": "win32", "env": overrides}
    applied = apply_mcp_config(client, TOKEN, URL, **args)
    path = tmp_path / relative_path
    assert applied["config_path"] == str(path)
    assert path.is_file()
    assert preflight_client_config(client, **args)["already_configured"]
    if client == "vscode":
        assert json.loads(path.read_text(encoding="utf-8")) == {"mcpServers": {"locket": {
            "type": "http", "url": URL, "headers": {"Authorization": f"Bearer {TOKEN}"}, "tools": ["*"],
        }}}
    assert remove_mcp_config(client, **args)["removed"]


def test_claude_desktop_msix_edits_virtual_config(tmp_path: Path) -> None:
    env = {"LOCALAPPDATA": str(tmp_path / "Local"), "APPDATA": str(tmp_path / "Roaming")}
    legacy = tmp_path / "Roaming" / "Claude" / "claude_desktop_config.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("{}", encoding="utf-8")
    config = tmp_path / "Local" / "Packages" / "Claude_example" / "LocalCache" / "Roaming" / "Claude"
    config.mkdir(parents=True)
    result = apply_mcp_config("claude-desktop", TOKEN, URL, home=tmp_path, platform="win32", env=env)
    assert result["config_path"] == str(config / "claude_desktop_config.json")
    assert legacy.read_text(encoding="utf-8") == "{}"


def test_windows_json_config_with_bom_is_mergeable(tmp_path: Path) -> None:
    path = tmp_path / ".cursor" / "mcp.json"
    path.parent.mkdir()
    path.write_text('{"mcpServers":{"other":{"url":"https://example.test/mcp"}}}', encoding="utf-8-sig")
    result = apply_mcp_config("cursor", TOKEN, URL, home=tmp_path, platform="win32", env={})
    assert Path(result["backup_path"]).read_bytes().startswith(b"\xef\xbb\xbf")
    assert set(json.loads(path.read_text(encoding="utf-8"))["mcpServers"]) == {"other", "locket"}


@pytest.mark.parametrize(("platform", "root", "edition"), [
    ("win32", "AppData/Roaming", "Trae CN"),
    ("darwin", "Library/Application Support", "TRAE SOLO CN"),
    ("linux", ".config", "Trae"),
])
def test_trae_uses_installed_edition_user_config(tmp_path: Path, platform: str, root: str, edition: str) -> None:
    config = tmp_path / root / edition / "User" / "mcp.json"
    config.parent.mkdir(parents=True)
    result = apply_mcp_config("trae", TOKEN, URL, home=tmp_path, platform=platform, env={})
    assert result["config_path"] == str(config)
    assert json.loads(config.read_text(encoding="utf-8")) == {
        "mcpServers": {"locket": {"url": URL, "headers": {"Authorization": f"Bearer {TOKEN}"}}},
    }


def test_trae_requires_explicit_target_when_multiple_editions_are_installed(tmp_path: Path) -> None:
    for edition in ("Trae", "Trae CN"):
        (tmp_path / "AppData" / "Roaming" / edition / "User").mkdir(parents=True)
    result = preflight_client_config("trae", home=tmp_path, platform="win32", env={})
    assert result["config_path"] is None
    assert not result["can_auto_write"]


def test_apply_json_clients_preserve_existing_and_create_backup(tmp_path: Path) -> None:
    now = datetime(2026, 12, 9, 10, 15, 30)
    kiro_cfg = tmp_path / ".kiro" / "settings" / "mcp.json"
    kiro_cfg.parent.mkdir(parents=True)
    kiro_cfg.write_text(
        json.dumps({"mcpServers": {"existing": {"command": "echo"}}, "extraSetting": True}),
        encoding="utf-8",
    )

    res = apply_mcp_config("kiro", TOKEN, URL, home=tmp_path, platform="darwin", now=now)
    assert res["auto_written"] is True
    assert res["config_path"] == str(kiro_cfg)
    assert res["backup_path"] == f"{kiro_cfg}.locket.bak.20261209101530"
    assert json.loads(Path(res["backup_path"]).read_text(encoding="utf-8"))["extraSetting"] is True

    merged = json.loads(kiro_cfg.read_text(encoding="utf-8"))
    assert merged["extraSetting"] is True
    assert merged["mcpServers"]["existing"] == {"command": "echo"}
    assert merged["mcpServers"]["locket"] == {
        "url": URL,
        "headers": {"Authorization": f"Bearer {TOKEN}"},
        "disabled": False,
        "autoApprove": list(READ_TOOLS),
    }

    by_id = _by_client(detect_local_clients(home=tmp_path, platform="darwin", which_fn=lambda _: None, env={}))
    assert by_id["kiro"]["already_configured"] is True


def test_apply_client_specific_schemas(tmp_path: Path) -> None:
    apply_mcp_config("antigravity", TOKEN, URL, home=tmp_path, platform="darwin")
    ag = json.loads((tmp_path / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
    assert ag["mcpServers"]["locket"] == {"serverUrl": URL, "headers": {"Authorization": f"Bearer {TOKEN}"}}

    apply_mcp_config("gemini-cli", TOKEN, URL, home=tmp_path, platform="darwin")
    gc = json.loads((tmp_path / ".gemini" / "settings.json").read_text(encoding="utf-8"))
    assert gc["mcpServers"]["locket"] == {"httpUrl": URL, "headers": {"Authorization": f"Bearer {TOKEN}"}}

    apply_mcp_config("claude-desktop", TOKEN, URL, home=tmp_path, platform="darwin", server_dir=SERVER_DIR, stdio=True)
    cd = json.loads(
        (tmp_path / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json").read_text(encoding="utf-8")
    )
    assert cd["mcpServers"]["locket"] == {
        "command": "uv",
        "args": ["run", "--no-sync", "--directory", str(SERVER_DIR), "locket", "mcp"],
        "env": {"LOCKET_TOKEN": TOKEN},
    }

    apply_mcp_config("vscode", TOKEN, URL, home=tmp_path, platform="linux", env={})
    vs = json.loads((tmp_path / ".config" / "Code" / "User" / "mcp.json").read_text(encoding="utf-8"))
    assert vs["servers"]["locket"] == {"type": "http", "url": URL, "headers": {"Authorization": f"Bearer {TOKEN}"}}

    oc_path = tmp_path / "my-openclaw.json"
    apply_mcp_config("openclaw", TOKEN, URL, home=tmp_path, platform="linux", env={"OPENCLAW_CONFIG_PATH": str(oc_path)})
    oc = json.loads(oc_path.read_text(encoding="utf-8"))
    assert oc["mcp"]["servers"]["locket"] == {
        "url": URL,
        "transport": "streamable-http",
        "headers": {"Authorization": f"Bearer {TOKEN}"},
    }
    assert "mcpServers" not in oc


def test_apply_codex_toml_preserves_comments_and_other_servers(tmp_path: Path) -> None:
    codex_cfg = tmp_path / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True)
    codex_cfg.write_text(
        '# Top comment\nmodel = "o3"\n\n# Keep this server\n[mcp_servers.other]\nurl = "https://other.example/mcp"\n',
        encoding="utf-8",
    )

    res = apply_mcp_config("codex", TOKEN, URL, home=tmp_path, platform="darwin")
    assert res["backup_path"] is not None
    raw = codex_cfg.read_text(encoding="utf-8")
    assert "# Top comment" in raw
    assert "# Keep this server" in raw
    parsed = tomllib.loads(raw)
    assert parsed["model"] == "o3"
    assert parsed["mcp_servers"]["other"]["url"] == "https://other.example/mcp"
    assert parsed["mcp_servers"]["locket"] == {"url": URL, "http_headers": {"Authorization": f"Bearer {TOKEN}"}}

    by_id = _by_client(detect_local_clients(home=tmp_path, platform="darwin", which_fn=lambda _: None, env={}))
    assert by_id["codex"]["already_configured"] is True


def test_apply_yaml_hermes_and_deepseek_harness(tmp_path: Path) -> None:
    hermes_cfg = tmp_path / ".hermes" / "config.yaml"
    hermes_cfg.parent.mkdir(parents=True)
    hermes_cfg.write_text("model: hermes-3\nmcp_servers:\n  fs:\n    command: npx\n", encoding="utf-8")
    apply_mcp_config("hermes", TOKEN, URL, home=tmp_path, platform="linux", env={})
    h_parsed = yaml.safe_load(hermes_cfg.read_text(encoding="utf-8"))
    assert h_parsed["model"] == "hermes-3"
    assert h_parsed["mcp_servers"]["fs"] == {"command": "npx"}
    assert h_parsed["mcp_servers"]["locket"] == {"url": URL, "headers": {"Authorization": f"Bearer {TOKEN}"}}

    dsh_dir = tmp_path / ".dsh"
    dsh_dir.mkdir()
    (dsh_dir / "active_profile").write_text("work\n", encoding="utf-8")
    apply_mcp_config("deepseek-harness", TOKEN, URL, home=tmp_path, platform="linux", env={})
    patch_file = dsh_dir / "profiles" / "work" / "cordis.patch.yml"
    assert patch_file.is_file()
    d_parsed = yaml.safe_load(patch_file.read_text(encoding="utf-8"))
    assert isinstance(d_parsed, list)
    entry = d_parsed[0]["insert"][0]
    assert entry["id"] == "mcp-locket"
    assert entry["name"] == "@deepseek-ai/dsh-mcp-client"
    assert entry["config"]["serverName"] == "locket"
    assert entry["config"]["transport"] == "streamable-http"
    assert entry["config"]["url"] == URL


def test_corrupt_or_non_standard_configs_not_overwritten(tmp_path: Path) -> None:
    cursor_cfg = tmp_path / ".cursor" / "mcp.json"
    cursor_cfg.parent.mkdir(parents=True)
    bad_json = "{broken json"
    cursor_cfg.write_text(bad_json, encoding="utf-8")
    with pytest.raises((InvalidInput, ValueError)):
        apply_mcp_config("cursor", TOKEN, URL, home=tmp_path, platform="darwin")
    assert cursor_cfg.read_text(encoding="utf-8") == bad_json
    assert list(cursor_cfg.parent.glob("*.bak.*")) == []

    codex_cfg = tmp_path / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True)
    bad_toml = "[mcp_servers\nbroken = "
    codex_cfg.write_text(bad_toml, encoding="utf-8")
    with pytest.raises((InvalidInput, ValueError)):
        apply_mcp_config("codex", TOKEN, URL, home=tmp_path, platform="darwin")
    assert codex_cfg.read_text(encoding="utf-8") == bad_toml

    dsh_cfg = tmp_path / ".dsh" / "profiles" / "default" / "cordis.patch.yml"
    dsh_cfg.parent.mkdir(parents=True)
    bad_yaml = "- insert: [unclosed\n"
    dsh_cfg.write_text(bad_yaml, encoding="utf-8")
    by_id = _by_client(detect_local_clients(home=tmp_path, platform="linux", which_fn=lambda _: None, env={}))
    assert by_id["deepseek-harness"]["detected"] is True
    assert by_id["deepseek-harness"]["can_auto_write"] is False
    with pytest.raises((InvalidInput, ValueError)):
        apply_mcp_config("deepseek-harness", TOKEN, URL, home=tmp_path, platform="linux", env={})
    assert dsh_cfg.read_text(encoding="utf-8") == bad_yaml


# ---- 3. Skill installation ----


def test_install_skill_for_client(tmp_path: Path) -> None:
    skill_src = _make_skill_src(tmp_path / "repo")
    home = tmp_path / "home"

    kiro_skill = install_skill_for_client("kiro", home=home, skill_src=skill_src)
    assert kiro_skill == home / ".kiro" / "skills" / "locket"
    assert (kiro_skill / "SKILL.md").read_text(encoding="utf-8") == "# Locket Skill\n"
    assert (kiro_skill / "scripts" / "helper.py").is_file()

    # Stale files from older installs are cleaned up on re-install
    (kiro_skill / "stale.txt").write_text("old", encoding="utf-8")
    install_skill_for_client("kiro", home=home, skill_src=skill_src)
    assert not (kiro_skill / "stale.txt").exists()

    claude_skill = install_skill_for_client("claude-code", home=home, skill_src=skill_src)
    assert claude_skill == home / ".claude" / "skills" / "locket"
    assert (claude_skill / "SKILL.md").is_file()

    agents_skill = install_skill_for_client("codex", home=home, skill_src=skill_src)
    assert agents_skill == home / ".agents" / "skills" / "locket"
    assert (agents_skill / "SKILL.md").is_file()

    assert install_skill_for_client("cherry-studio", home=home, skill_src=skill_src) is None
    assert install_skill_for_client("other", home=home, skill_src=skill_src) is None
    assert install_skill_for_client("kiro", home=home, skill_src=tmp_path / "missing") is None


# ---- 4. AdminService & REST endpoints ----


@pytest.fixture
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.chdir(work_dir)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    monkeypatch.setattr(Path, "home", staticmethod(lambda: fake_home))
    monkeypatch.setattr("locket_server.admin.in_container", lambda: False)
    monkeypatch.setattr("locket_server.app.in_container", lambda: False)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)
    (work_dir / "locket.toml").write_text("[speaker]\nenabled = false\n", encoding="utf-8")
    yield fake_home


@pytest.fixture
def rt(isolated_env: Path) -> Iterator[Runtime]:
    runtime = build_runtime(load_config(), asr=FakeASR(), chat=None)
    runtime.admin = AdminService(runtime.store, runtime)
    yield runtime
    runtime.store.close()


def test_rest_detect_local_and_apply_local(rt: Runtime, isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home = isolated_env
    (fake_home / ".cursor").mkdir()
    cursor_cfg = fake_home / ".cursor" / "mcp.json"
    cursor_cfg.write_text(json.dumps({"mcpServers": {"other": {"url": "https://x"}}}), encoding="utf-8")
    monkeypatch.setattr("locket_server.client_detect.shutil.which", lambda _: None)

    c = TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 5000))
    det = c.get("/api/admin/connections/detect_local")
    assert det.status_code == 200
    body = det.json()
    assert body["supported"] is True
    assert [o["client"] for o in body["online_clients"]] == list(ONLINE_CLIENTS)
    transports = {o["client"]: o["transport"] for o in body["online_clients"]}
    assert transports == {"muse": "mcp", "today": "mcp", "other": "mcp", "skill-agent": "skill"}
    by_id = _by_client(body["local_clients"])
    assert by_id["cursor"]["detected"] is True
    assert by_id["cursor"]["already_configured"] is False

    # Non-owner admin cannot call apply_local
    agent_tok = rt.store.add_token("ops", ["read", "write", "admin"])
    remote = TestClient(create_app(rt), base_url="http://192.168.1.5:8765", client=("192.168.1.9", 1))
    assert remote.get("/api/admin/connections/detect_local", headers={"Authorization": f"Bearer {agent_tok}"}).status_code == 200
    deny = remote.post(
        "/api/admin/connections/apply_local",
        json={"client": "cursor"},
        headers={**W, "Authorization": f"Bearer {agent_tok}"},
    )
    assert deny.status_code == 403 and deny.json()["owner_only"] is True

    # Owner applies local connection + installs skill
    resp = c.post(
        "/api/admin/connections/apply_local",
        json={"client": "cursor", "scopes": ["work:read", "work:write"], "install_skill": True},
        headers=W,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["connection"]["client"] == "cursor"
    assert data["applied"]["config_path"] == str(cursor_cfg)
    assert data["applied"]["backup_path"] is not None and Path(data["applied"]["backup_path"]).is_file()
    assert data["applied"]["skill_installed"] is True
    assert Path(data["applied"]["skill_path"], "SKILL.md").is_file()

    written = json.loads(cursor_cfg.read_text(encoding="utf-8"))
    assert written["mcpServers"]["other"] == {"url": "https://x"}
    assert written["mcpServers"]["locket"]["headers"]["Authorization"] == f"Bearer {data['connection']['token']}"

    det2 = c.get("/api/admin/connections/detect_local").json()
    assert _by_client(det2["local_clients"])["cursor"]["already_configured"] is True
    assert _by_client(det2["local_clients"])["cursor"]["skill_installed"] is True


def test_failed_reapply_preserves_previous_token(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    first = rt.admin.apply_local_connection(OWNER, "cursor", scopes=["work:read"], install_skill=False)
    token = first["connection"]["token"]
    path = Path(first["applied"]["config_path"])
    original = path.read_bytes()

    def fail_to_install(_client):
        raise OSError("disk is read-only")

    monkeypatch.setattr("locket_server.admin.install_skill_for_client", fail_to_install)
    with pytest.raises(OSError, match="read-only"):
        rt.admin.apply_local_connection(OWNER, "cursor", scopes=["work:read"], install_skill=True)
    assert path.read_bytes() == original
    assert rt.store.verify_token(token).name == first["connection"]["name"]


def test_manual_only_client_cannot_create_orphan_connection(rt: Runtime) -> None:
    with pytest.raises(InvalidInput, match="手动|导入"):
        rt.admin.apply_local_connection(OWNER, "cherry-studio")
    assert not rt.store.list_tokens()


def test_apply_workbuddy_repairs_existing_connection(
    rt: Runtime, isolated_env: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_token = rt.store.add_token("workbuddy-3", ["work:read"], client="workbuddy", via="local")
    rt.store.revoke_token("workbuddy-3")
    new_token = rt.store.add_token("workbuddy-Win", ["work:read"], client="workbuddy", via="local")
    path = isolated_env / ".workbuddy" / "mcp.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"mcpServers": {
        "locket": {"headers": {"Authorization": f"Bearer {old_token}"}},
        "other": {"url": "https://example.test/mcp"},
    }}), encoding="utf-8")
    ide_path = isolated_env / ".codebuddy" / "mcp.json"
    ide_path.parent.mkdir()
    original_ide_config = json.dumps({"mcpServers": {"locket": {"headers": {"Authorization": f"Bearer {new_token}"}}}})
    ide_path.write_text(original_ide_config, encoding="utf-8")

    client = TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 5000))
    with monkeypatch.context() as lifetime:
        lifetime.setattr(rt.store, "close", lambda: None)
        with client:
            result = client.post("/api/admin/connections/apply_local", headers=W, json={
                "client": "workbuddy", "name": "workbuddy-Win",
                "scopes": ["work:read"], "install_skill": False,
            })
            assert result.status_code == 200, result.text
            assert result.json()["applied"]["config_path"] == str(path)
            servers = json.loads(path.read_text(encoding="utf-8"))["mcpServers"]
            assert servers["other"] == {"url": "https://example.test/mcp"}
            assert servers["locket"]["type"] == "streamableHttp"
            assert servers["locket"]["headers"]["Authorization"] == f"Bearer {new_token}"
            response = client.post("/mcp", headers={
                **servers["locket"]["headers"], "Accept": "application/json, text/event-stream",
            }, json={
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                           "clientInfo": {"name": "WorkBuddy", "version": "test"}},
            })
            assert response.status_code == 200
    assert rt.store.verify_token(new_token).name == "workbuddy-Win"
    assert {token.name for token in rt.store.list_tokens()} == {"workbuddy-3", "workbuddy-Win"}
    assert ide_path.read_text(encoding="utf-8") == original_ide_config


def test_apply_local_corrupt_config_leaves_no_orphan_token(rt: Runtime, isolated_env: Path) -> None:
    kiro_cfg = isolated_env / ".kiro" / "settings" / "mcp.json"
    kiro_cfg.parent.mkdir(parents=True)
    kiro_cfg.write_text("{corrupt", encoding="utf-8")

    c = TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 5000))
    resp = c.post("/api/admin/connections/apply_local", json={"client": "kiro"}, headers=W)
    assert resp.status_code == 400
    assert kiro_cfg.read_text(encoding="utf-8") == "{corrupt"
    assert rt.store.list_tokens() == []


def test_container_disables_local_detect_and_apply(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("locket_server.admin.in_container", lambda: True)
    c = TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 5000))
    det = c.get("/api/admin/connections/detect_local")
    assert det.status_code == 200
    assert det.json()["supported"] is False
    assert det.json()["local_clients"] == []
    assert len(det.json()["online_clients"]) == len(ONLINE_CLIENTS)

    resp = c.post("/api/admin/connections/apply_local", json={"client": "cursor"}, headers=W)
    assert resp.status_code == 400


def test_remove_mcp_config_preserves_siblings_across_formats(tmp_path: Path) -> None:
    # JSON (Cursor)
    apply_mcp_config("cursor", TOKEN, URL, home=tmp_path, platform="darwin", env={})
    cursor_cfg = tmp_path / ".cursor" / "mcp.json"
    doc = json.loads(cursor_cfg.read_text(encoding="utf-8"))
    doc["mcpServers"]["keep_other"] = {"url": "https://keep.example/mcp"}
    cursor_cfg.write_text(json.dumps(doc), encoding="utf-8")

    res_json = remove_mcp_config("cursor", home=tmp_path, platform="darwin", env={})
    assert res_json["removed"] is True
    assert res_json["backup_path"] and Path(res_json["backup_path"]).is_file()
    after_json = json.loads(cursor_cfg.read_text(encoding="utf-8"))
    assert "locket" not in after_json["mcpServers"]
    assert after_json["mcpServers"]["keep_other"] == {"url": "https://keep.example/mcp"}
    assert remove_mcp_config("cursor", home=tmp_path, platform="darwin", env={})["removed"] is False

    # TOML (Codex) - preserve comments & sibling tables
    codex_cfg = tmp_path / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True)
    codex_cfg.write_text("# header comment\n[mcp_servers.existing]\ncommand = 'foo'\n", encoding="utf-8")
    apply_mcp_config("codex", TOKEN, URL, home=tmp_path, platform="darwin", env={})
    res_toml = remove_mcp_config(
        "codex", home=tmp_path, platform="darwin", env={}, token_hashes={hashlib.sha256(TOKEN.encode()).hexdigest()},
    )
    assert res_toml["removed"] is True
    after_toml_text = codex_cfg.read_text(encoding="utf-8")
    assert "# header comment" in after_toml_text
    after_toml = tomllib.loads(after_toml_text)
    assert "locket" not in after_toml["mcp_servers"]
    assert after_toml["mcp_servers"]["existing"]["command"] == "foo"

    apply_mcp_config("codex", TOKEN, URL, home=tmp_path, platform="darwin", env={}, server_dir=SERVER_DIR)
    assert remove_mcp_config(
        "codex", home=tmp_path, platform="darwin", env={}, token_hashes={hashlib.sha256(TOKEN.encode()).hexdigest()},
    )["removed"] is True

    # YAML (Hermes)
    hermes_cfg = tmp_path / ".hermes" / "config.yaml"
    hermes_cfg.parent.mkdir(parents=True)
    hermes_cfg.write_text("mcp_servers:\n  other_srv:\n    url: https://other.example\n", encoding="utf-8")
    apply_mcp_config("hermes", TOKEN, URL, home=tmp_path, platform="darwin", env={})
    res_yaml = remove_mcp_config(
        "hermes", home=tmp_path, platform="darwin", env={}, token_hashes={hashlib.sha256(TOKEN.encode()).hexdigest()},
    )
    assert res_yaml["removed"] is True
    after_yaml = yaml.safe_load(hermes_cfg.read_text(encoding="utf-8"))
    assert "locket" not in after_yaml["mcp_servers"]
    assert after_yaml["mcp_servers"]["other_srv"]["url"] == "https://other.example"


def test_remove_skill_respects_shared_agents_group(tmp_path: Path) -> None:
    src = _make_skill_src(tmp_path)
    apply_mcp_config("cursor", TOKEN, URL, home=tmp_path, platform="darwin", env={})
    apply_mcp_config("codex", TOKEN, URL, home=tmp_path, platform="darwin", env={})
    skill_dir = install_skill_for_client("cursor", home=tmp_path, skill_src=src)
    assert skill_dir is not None and (skill_dir / "SKILL.md").is_file()

    # Cursor disconnected while Codex still configured -> shared ~/.agents/skills/locket must remain
    remove_mcp_config("cursor", home=tmp_path, platform="darwin", env={})
    kept = remove_skill_for_client("cursor", home=tmp_path, platform="darwin", env={})
    assert kept["skill_removed"] is False
    assert kept["skill_kept_reason"]
    assert (skill_dir / "SKILL.md").is_file()

    # Once Codex is also removed -> skill directory is cleaned up
    remove_mcp_config("codex", home=tmp_path, platform="darwin", env={})
    cleaned = remove_skill_for_client("codex", home=tmp_path, platform="darwin", env={})
    assert cleaned["skill_removed"] is True
    assert not skill_dir.exists()


def test_rest_remove_local_connection(rt: Runtime, isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home = isolated_env
    (fake_home / ".cursor").mkdir()
    cursor_cfg = fake_home / ".cursor" / "mcp.json"
    cursor_cfg.write_text(json.dumps({"mcpServers": {"other": {"url": "https://keep"}}}), encoding="utf-8")
    monkeypatch.setattr("locket_server.client_detect.shutil.which", lambda _: None)

    c = TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 5000))
    c.post("/api/admin/connections/apply_local", json={"client": "cursor", "install_skill": True}, headers=W)
    other_tok = rt.store.add_token("other-agent", ["read"], client="kiro")
    assert any(not t.revoked_at and t.client == "cursor" for t in rt.store.list_tokens())

    # Non-owner admin is rejected
    admin_tok = rt.store.add_token("ops", ["read", "write", "admin"])
    remote = TestClient(create_app(rt), base_url="http://192.168.1.5:8765", client=("192.168.1.9", 1))
    deny = remote.post(
        "/api/admin/connections/remove_local",
        json={"client": "cursor"},
        headers={**W, "Authorization": f"Bearer {admin_tok}"},
    )
    assert deny.status_code == 403 and deny.json()["owner_only"] is True

    # Owner removes local connection: strips MCP config, revokes cursor token(s), keeps other_tok & other MCP server
    res = c.post(
        "/api/admin/connections/remove_local",
        json={"client": "cursor", "revoke_tokens": True, "remove_skill": True},
        headers=W,
    )
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["ok"] is True
    assert payload["removed"]["config_removed"] is True
    assert payload["removed"]["revoked_tokens"] == ["cursor"]
    assert payload["removed"]["skill_removed"] is True
    written = json.loads(cursor_cfg.read_text(encoding="utf-8"))
    assert written["mcpServers"] == {"other": {"url": "https://keep"}}
    assert rt.store.verify_token(other_tok) is not None
    tokens_after = {t.name: t for t in rt.store.list_tokens()}
    assert "cursor" not in tokens_after

    det_after = c.get("/api/admin/connections/detect_local").json()
    assert _by_client(det_after["local_clients"])["cursor"]["already_configured"] is False


def test_manage_revoke_cleans_only_the_bound_local_entry(rt: Runtime, isolated_env: Path) -> None:
    cfg = isolated_env / ".cursor" / "mcp.json"
    cfg.parent.mkdir()
    other_server = {"url": "https://keep.example/mcp"}
    cfg.write_text(json.dumps({"mcpServers": {"other": other_server}}), encoding="utf-8")
    client = TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 5000))

    def post(route: str, **body: Any) -> dict[str, Any]:
        response = client.post("/api/admin/connections" + (f"/{route}" if route else ""), json=body, headers=W)
        assert response.status_code == 200, response.text
        return response.json()

    manual = post("", client="cursor", name="manual-cursor", scopes=["read"])
    local = post("apply_local", client="cursor", name="my-cursor", install_skill=False)["connection"]
    assert local["name"] == "my-cursor"
    assert post("update", name="my-cursor", new_name="renamed-cursor")["name"] == "renamed-cursor"
    assert rt.store.verify_token(local["token"]).name == "renamed-cursor"

    original_config = cfg.read_text(encoding="utf-8")
    assert post("revoke", name=manual["name"])["config_removed"] is False
    assert cfg.read_text(encoding="utf-8") == original_config
    # A pre-upgrade installation has its credential in the file only.
    with rt.store._tx() as connection:
        connection.execute("DELETE FROM local_mcp_bindings")
    rotated = post("rotate", name="renamed-cursor")
    # The file still contains the credential installed by one-click setup.
    assert post("revoke", name="renamed-cursor")["config_removed"] is True
    assert json.loads(cfg.read_text(encoding="utf-8")) == {"mcpServers": {"other": other_server}}
    assert rt.store.verify_token(rotated["token"]) is None
    detected = client.get("/api/admin/connections/detect_local").json()
    assert _by_client(detected["local_clients"])["cursor"]["already_configured"] is False


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_gui_only_codex_and_vscode_detection(tmp_path: Path, platform: str) -> None:
    root = tmp_path / ("Library/Application Support" if platform == "darwin" else "AppData/Roaming")
    app = ("Applications/Codex.app" if platform == "darwin" else "AppData/Local/Packages/OpenAI.Codex_test")
    (tmp_path / app).mkdir(parents=True)
    (root / "Code/User").mkdir(parents=True)
    found = _by_client(detect_local_clients(home=tmp_path, platform=platform, env={}, which_fn=lambda _: None))
    assert found["codex"]["detected"] and found["vscode"]["detected"]
    assert found["codex"]["config_path"] == str(tmp_path / ".codex/config.toml")
    assert found["vscode"]["config_path"] == str(root / "Code/User/mcp.json")


@pytest.mark.parametrize("platform", ["darwin", "win32"])
@pytest.mark.parametrize("client", ["codex", "claude-desktop", "claude-code", "vscode", "gemini-cli", "cursor", "kiro"])
def test_local_gui_setup_without_shell(rt: Runtime, isolated_env: Path, monkeypatch: pytest.MonkeyPatch,
                                      platform: str, client: str) -> None:
    from types import SimpleNamespace

    from locket_server import client_detect
    for key in ("CODEX_HOME", "APPDATA", "LOCALAPPDATA", "COPILOT_HOME", "GEMINI_CLI_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(client_detect, "sys", SimpleNamespace(platform=platform))
    result = rt.admin.apply_local_connection(OWNER, client, scopes=["work:read"], install_skill=False)
    path = Path(result["applied"]["config_path"])
    assert path.is_relative_to(isolated_env)
    token = result["connection"]["token"]
    auth = {"Authorization": "Bearer " + token}
    raw = path.read_text(encoding="utf-8")
    if client == "codex":
        entry = tomllib.loads(raw)["mcp_servers"]["locket"]
        assert entry == {"url": URL, "http_headers": auth}
    else:
        entry = json.loads(raw)["servers" if client == "vscode" else "mcpServers"]["locket"]
        if client == "claude-desktop":
            assert entry["args"] == ["-m", "locket_server", "mcp"]
            assert Path(entry["command"]).is_absolute() and Path(entry["command"]).name != "pythonw.exe"
            assert entry["env"]["LOCKET_TOKEN"] == token
            assert entry["env"]["LOCKET_DATA_DIR"] == str(rt.cfg.data_dir.resolve())
            assert entry["env"]["LOCKET_CONFIG"] == str(rt.cfg.config_path.resolve())
        else:
            assert entry["headers"] == auth
            assert entry["httpUrl" if client == "gemini-cli" else "url"] == URL
            if client in {"vscode", "claude-code"}:
                assert entry["type"] == "http"
    assert not rt.admin.connection_progress(OWNER, result["connection"]["name"])["connected"]
