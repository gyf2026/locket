"""WP4 一键接入格式：WorkBuddy / OpenClaw / DeepSeek Harness / Claude Desktop(远程) / Codex(本地)。

断言各客户端的官方容器键、字段与配置路径，并验证写入文件后 `_inspect_config` 检测一致。
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

import yaml

from locket_server.client_detect import (
    apply_mcp_config,
    detect_local_clients,
    remove_mcp_config,
)
from locket_server.connect import _deepseek_harness, client_setups, dsh_patch_path

TOKEN = "lk_test-Token_123"
URL = "http://127.0.0.1:8765/mcp"
REMOTE = "https://mac.tailnet.ts.net:8443/mcp"
SERVER_DIR = Path("/opt/my locket/server")


def _json(setup: dict[str, str]) -> Any:
    return json.loads(setup["json"])


def _by_client(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {item["client"]: item for item in items}


def _detect(home: Path) -> dict[str, dict[str, Any]]:
    return _by_client(detect_local_clients(home=home, platform="darwin", which_fn=lambda _: None, env={}))


# ---- 1. connect.client_setups 生成格式 ----


def test_workbuddy_uses_desktop_path_and_mcpservers_type() -> None:
    s = client_setups(TOKEN, URL, SERVER_DIR, stdio=False)["workbuddy"]
    assert _json(s) == {
        "mcpServers": {"locket": {"type": "streamableHttp", "url": URL, "headers": {"Authorization": f"Bearer {TOKEN}"}}}
    }
    assert "~/.workbuddy/mcp.json" in s["path"]
    assert r"%USERPROFILE%\.workbuddy\mcp.json" in s["path"]
    assert "workbuddy-ai" not in s["path"]


def test_openclaw_uses_mcp_servers_transport() -> None:
    s = client_setups(TOKEN, REMOTE, SERVER_DIR, stdio=False)["openclaw"]
    assert _json(s) == {
        "mcp": {
            "servers": {
                "locket": {
                    "url": REMOTE,
                    "transport": "streamable-http",
                    "headers": {"Authorization": f"Bearer {TOKEN}"},
                }
            }
        }
    }
    # 不能再用错误的顶层 mcpServers + type
    assert "mcpServers" not in _json(s)


def test_claude_desktop_remote_uses_mcp_remote() -> None:
    s = client_setups(TOKEN, REMOTE, SERVER_DIR, stdio=False)["claude-desktop"]
    entry = _json(s)["mcpServers"]["locket"]
    assert entry == {
        "command": "npx",
        "args": ["-y", "mcp-remote", REMOTE, "--header", f"Authorization: Bearer {TOKEN}"],
    }
    assert "type" not in entry


def test_claude_desktop_stdio_keeps_uv() -> None:
    s = client_setups(TOKEN, URL, SERVER_DIR, stdio=True)["claude-desktop"]
    entry = _json(s)["mcpServers"]["locket"]
    assert entry == {
        "command": "uv",
        "args": ["run", "--no-sync", "--directory", str(SERVER_DIR), "locket", "mcp"],
        "env": {"LOCKET_TOKEN": TOKEN},
    }


def test_codex_local_stdio_toml_has_command_args_env() -> None:
    s = client_setups(TOKEN, URL, SERVER_DIR, stdio=True)["codex"]
    parsed = tomllib.loads(s["toml"])
    assert parsed == {
        "mcp_servers": {
            "locket": {
                "command": "uv",
                "args": ["run", "--no-sync", "--directory", str(SERVER_DIR), "locket", "mcp"],
                "env": {"LOCKET_TOKEN": TOKEN},
            }
        }
    }


def test_deepseek_harness_setup_is_top_level_array() -> None:
    s = client_setups(TOKEN, REMOTE, SERVER_DIR, stdio=False)["deepseek-harness"]
    data = yaml.safe_load(s["yaml"])
    assert isinstance(data, list)
    assert data == [{
        "insert": [{
            "id": "mcp-locket",
            "name": "@deepseek-ai/dsh-mcp-client",
            "config": {
                "serverName": "locket",
                "transport": "streamable-http",
                "url": REMOTE,
                "headers": {"Authorization": f"Bearer {TOKEN}"},
            },
        }]
    }]
    assert "cordis.patch.yml" in s["path"]


def test_deepseek_harness_setup_path_follows_active_profile(tmp_path: Path) -> None:
    dsh_dir = tmp_path / ".dsh"
    dsh_dir.mkdir()
    (dsh_dir / "active_profile").write_text("work\n", encoding="utf-8")
    s = _deepseek_harness(TOKEN, REMOTE, home=tmp_path, env={})
    assert "profiles/work/cordis.patch.yml" in s["path"]


# ---- 2. client_detect 写入 + 检测一致 ----


def test_workbuddy_write_and_detect(tmp_path: Path) -> None:
    res = apply_mcp_config("workbuddy", TOKEN, URL, home=tmp_path, platform="win32", env={})
    cfg = tmp_path / ".workbuddy" / "mcp.json"
    assert res["config_path"] == str(cfg)
    assert json.loads(cfg.read_text(encoding="utf-8")) == {
        "mcpServers": {"locket": {"type": "streamableHttp", "url": URL, "headers": {"Authorization": f"Bearer {TOKEN}"}}}
    }
    assert _detect(tmp_path)["workbuddy"]["already_configured"] is True


def test_openclaw_write_and_detect(tmp_path: Path) -> None:
    apply_mcp_config("openclaw", TOKEN, URL, home=tmp_path, platform="darwin", env={})
    cfg = tmp_path / ".openclaw" / "openclaw.json"
    assert json.loads(cfg.read_text(encoding="utf-8")) == {
        "mcp": {
            "servers": {
                "locket": {
                    "url": URL,
                    "transport": "streamable-http",
                    "headers": {"Authorization": f"Bearer {TOKEN}"},
                }
            }
        }
    }
    by_id = _detect(tmp_path)
    assert by_id["openclaw"]["already_configured"] is True
    # 删除同样按 mcp.servers 处理
    assert remove_mcp_config("openclaw", home=tmp_path, platform="darwin", env={})["removed"] is True
    after = json.loads(cfg.read_text(encoding="utf-8"))
    assert "locket" not in after["mcp"]["servers"]


def test_openclaw_preserves_existing_servers(tmp_path: Path) -> None:
    cfg = tmp_path / ".openclaw" / "openclaw.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"mcp": {"servers": {"other": {"url": "https://keep"}}}, "theme": "dark"}), encoding="utf-8")
    apply_mcp_config("openclaw", TOKEN, URL, home=tmp_path, platform="darwin", env={})
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data["theme"] == "dark"
    assert data["mcp"]["servers"]["other"] == {"url": "https://keep"}
    assert data["mcp"]["servers"]["locket"]["transport"] == "streamable-http"


def test_dsh_empty_file_creates_array(tmp_path: Path) -> None:
    cfg = tmp_path / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text("", encoding="utf-8")
    apply_mcp_config("deepseek-harness", TOKEN, URL, home=tmp_path, platform="linux", env={"DSH_PROFILE": "desktop"})
    data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert isinstance(data, list) and len(data) == 1
    entry = data[0]["insert"][0]
    assert entry["id"] == "mcp-locket"
    assert entry["name"] == "@deepseek-ai/dsh-mcp-client"
    assert entry["config"] == {
        "serverName": "locket",
        "transport": "streamable-http",
        "url": URL,
        "headers": {"Authorization": f"Bearer {TOKEN}"},
    }
    # 写后能读回：检测为已配置
    by_id = _by_client(
        detect_local_clients(home=tmp_path, platform="linux", which_fn=lambda _: None, env={"DSH_PROFILE": "desktop"})
    )
    assert by_id["deepseek-harness"]["already_configured"] is True


def test_dsh_existing_array_preserves_other_entries(tmp_path: Path) -> None:
    cfg = tmp_path / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text("- op: replace\n  path: /foo\n  value: 1\n", encoding="utf-8")
    apply_mcp_config("deepseek-harness", TOKEN, URL, home=tmp_path, platform="linux", env={"DSH_PROFILE": "desktop"})
    data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert isinstance(data, list)
    assert data[0] == {"op": "replace", "path": "/foo", "value": 1}
    assert data[1]["insert"][0]["id"] == "mcp-locket"


def test_dsh_shared_adapter_does_not_match_unrelated_server(tmp_path: Path) -> None:
    cfg = tmp_path / ".dsh" / "cordis.patch.yml"
    cfg.parent.mkdir()
    unrelated = {"insert": [{
        "id": "mcp-calendar", "name": "@deepseek-ai/dsh-mcp-client",
        "config": {"serverName": "calendar", "transport": "streamable-http", "url": REMOTE},
    }]}
    cfg.write_text(yaml.safe_dump([unrelated]), encoding="utf-8")
    assert not _detect(tmp_path)["deepseek-harness"]["already_configured"]
    apply_mcp_config("deepseek-harness", TOKEN, URL, home=tmp_path, platform="linux", env={})
    entries = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert entries[0] == unrelated
    assert entries[1]["insert"][0]["id"] == "mcp-locket"
    assert remove_mcp_config("deepseek-harness", home=tmp_path, platform="linux", env={})["removed"]
    assert yaml.safe_load(cfg.read_text(encoding="utf-8")) == [unrelated]


def test_dsh_same_name_entry_replaced_without_duplicate(tmp_path: Path) -> None:
    cfg = tmp_path / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text("", encoding="utf-8")
    env = {"DSH_PROFILE": "desktop"}
    apply_mcp_config("deepseek-harness", TOKEN, URL, home=tmp_path, platform="linux", env=env)
    apply_mcp_config("deepseek-harness", "lk_new", REMOTE, home=tmp_path, platform="linux", env=env)
    data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    locket_entries = [
        item
        for op in data
        if isinstance(op, dict)
        for item in op.get("insert", [])
        if item.get("id") == "mcp-locket"
    ]
    assert len(locket_entries) == 1
    assert locket_entries[0]["config"]["url"] == REMOTE
    assert locket_entries[0]["config"]["headers"]["Authorization"] == "Bearer lk_new"


def test_dsh_fallback_path_when_no_profiles(tmp_path: Path) -> None:
    expected = tmp_path / ".dsh" / "cordis.patch.yml"
    assert dsh_patch_path(tmp_path, {}) == expected
    apply_mcp_config("deepseek-harness", TOKEN, URL, home=tmp_path, platform="linux", env={})
    assert expected.is_file()
    data = yaml.safe_load(expected.read_text(encoding="utf-8"))
    assert data[0]["insert"][0]["id"] == "mcp-locket"


def test_dsh_remove_from_array(tmp_path: Path) -> None:
    cfg = tmp_path / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text("- op: replace\n  path: /foo\n", encoding="utf-8")
    env = {"DSH_PROFILE": "desktop"}
    apply_mcp_config("deepseek-harness", TOKEN, URL, home=tmp_path, platform="linux", env=env)
    res = remove_mcp_config("deepseek-harness", home=tmp_path, platform="linux", env=env)
    assert res["removed"] is True
    data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert data == [{"op": "replace", "path": "/foo"}]


def test_claude_desktop_private_lan_bridge() -> None:
    for base, allow in (("http://192.168.3.2:8765", True), ("https://host.example", False)):
        setup = client_setups(TOKEN, base + "/mcp", SERVER_DIR, False)["claude-desktop"]
        args = json.loads(setup["json"])["mcpServers"]["locket"]["args"]
        assert ("--allow-http" in args) is allow
