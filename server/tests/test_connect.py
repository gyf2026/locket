"""一键接入:各客户端的安装链接、命令和配置都带上令牌和本机地址,格式符合各家文档。"""

import base64
import json
import shlex
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from locket_server.connect import CLIENTS, READ_TOOLS, client_setups

TOKEN = "lk_test-Token_123"
URL = "http://127.0.0.1:8765/mcp"
SERVER_DIR = Path("/opt/my locket/server")


def setups() -> dict[str, dict[str, str]]:
    return client_setups(TOKEN, 8765, SERVER_DIR)


def http_entry() -> dict[str, object]:
    return {"url": URL, "headers": {"Authorization": f"Bearer {TOKEN}"}}


def test_every_client_has_a_setup() -> None:
    assert set(setups()) == set(CLIENTS) == {"kiro", "claude-code", "cursor", "vscode", "codex", "other"}


def test_kiro_link_and_json() -> None:
    s = setups()["kiro"]
    link = urlparse(s["link"])
    assert (link.scheme, link.netloc, link.path) == ("https", "kiro.dev", "/launch/mcp/add")
    q = parse_qs(link.query)
    assert q["name"] == ["locket"]
    config = json.loads(q["config"][0])
    assert config == {**http_entry(), "disabled": False, "autoApprove": list(READ_TOOLS)}
    assert json.loads(s["json"]) == {"mcpServers": {"locket": config}}
    assert s["path"] == "~/.kiro/settings/mcp.json"


def test_cursor_link() -> None:
    link = setups()["cursor"]["link"]
    assert link.startswith("cursor://anysphere.cursor-deeplink/mcp/install?name=locket&config=")
    encoded = unquote(link.split("config=", 1)[1])
    assert json.loads(base64.b64decode(encoded)) == http_entry()


def test_vscode_link() -> None:
    link = setups()["vscode"]["link"]
    assert link.startswith("vscode:mcp/install?")
    assert json.loads(unquote(link.split("?", 1)[1])) == {"name": "locket", "type": "http", **http_entry()}


def test_claude_code_command() -> None:
    args = shlex.split(setups()["claude-code"]["command"])
    assert args == ["claude", "mcp", "add", "--transport", "http", "locket", URL,
                    "--header", f"Authorization: Bearer {TOKEN}"]  # fmt: skip


def test_codex_command_uses_stdio_with_token_env() -> None:
    args = shlex.split(setups()["codex"]["command"])
    assert args == ["codex", "mcp", "add", "locket", "--env", f"LOCKET_TOKEN={TOKEN}", "--",
                    "uv", "run", "--directory", str(SERVER_DIR), "locket", "mcp"]  # fmt: skip


def test_other_gives_http_and_stdio_json() -> None:
    s = setups()["other"]
    assert json.loads(s["json"]) == {"mcpServers": {"locket": {"type": "http", **http_entry()}}}
    stdio = json.loads(s["stdio"])["mcpServers"]["locket"]
    assert stdio["command"] == "uv" and stdio["env"] == {"LOCKET_TOKEN": TOKEN}
    assert stdio["args"] == ["run", "--directory", str(SERVER_DIR), "locket", "mcp"]
