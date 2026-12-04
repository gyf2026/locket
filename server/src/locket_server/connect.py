"""一键接入:为各 Agent 客户端生成安装链接、命令或 MCP 配置(纯函数,需求 17.4)。

格式依据各家文档:Kiro kiro.dev/docs/mcp/share,Cursor MCP install links,
VS Code vscode:mcp/install,Claude Code `claude mcp add`,Codex `codex mcp add`。
"""

import base64
import json
import shlex
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

SERVER_NAME = "locket"
CLIENTS = ("kiro", "claude-code", "cursor", "vscode", "codex", "other")
# 只读工具,Kiro 里自动批准,不用每次确认
READ_TOOLS = (
    "get_current_context",
    "search_memory",
    "get_day",
    "get_conversation",
    "list_topics",
    "list_people",
    "get_profile",
    "get_status",
    "list_sources",
)


def mcp_url(port: int) -> str:
    # 用 127.0.0.1:有的系统把 localhost 先解析成 ::1,服务只监听 IPv4 时会连不上
    return f"http://127.0.0.1:{port}/mcp"


def _http_entry(token: str, port: int) -> dict[str, Any]:
    return {"url": mcp_url(port), "headers": {"Authorization": f"Bearer {token}"}}


def _stdio_entry(token: str, server_dir: Path) -> dict[str, Any]:
    return {
        "command": "uv",
        "args": ["run", "--directory", str(server_dir), "locket", "mcp"],
        "env": {"LOCKET_TOKEN": token},
    }


def _dumps(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


def _compact(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _kiro(token: str, port: int) -> dict[str, str]:
    entry = {**_http_entry(token, port), "disabled": False, "autoApprove": list(READ_TOOLS)}
    query = urlencode({"name": SERVER_NAME, "config": _compact(entry)}, quote_via=quote)
    return {
        "link": f"https://kiro.dev/launch/mcp/add?{query}",
        "json": _dumps({"mcpServers": {SERVER_NAME: entry}}),
        "path": "~/.kiro/settings/mcp.json",
    }


def _cursor(token: str, port: int) -> dict[str, str]:
    config = base64.b64encode(_compact(_http_entry(token, port)).encode("utf-8")).decode("ascii")
    return {"link": f"cursor://anysphere.cursor-deeplink/mcp/install?name={SERVER_NAME}&config={quote(config, safe='')}"}


def _vscode(token: str, port: int) -> dict[str, str]:
    config = {"name": SERVER_NAME, "type": "http", **_http_entry(token, port)}
    return {"link": f"vscode:mcp/install?{quote(_compact(config), safe='')}"}


def _claude_code(token: str, port: int) -> dict[str, str]:
    args = ["claude", "mcp", "add", "--transport", "http", SERVER_NAME, mcp_url(port),
            "--header", f"Authorization: Bearer {token}"]  # fmt: skip
    return {"command": shlex.join(args)}


def _codex(token: str, server_dir: Path) -> dict[str, str]:
    # Codex 的 HTTP 模式只能从环境变量读令牌,stdio 可以直接带上
    args = ["codex", "mcp", "add", SERVER_NAME, "--env", f"LOCKET_TOKEN={token}", "--",
            "uv", "run", "--directory", str(server_dir), "locket", "mcp"]  # fmt: skip
    return {"command": shlex.join(args)}


def _other(token: str, port: int, server_dir: Path) -> dict[str, str]:
    return {
        "json": _dumps({"mcpServers": {SERVER_NAME: {"type": "http", **_http_entry(token, port)}}}),
        "stdio": _dumps({"mcpServers": {SERVER_NAME: _stdio_entry(token, server_dir)}}),
    }


def client_setups(token: str, port: int, server_dir: Path) -> dict[str, dict[str, str]]:
    """每个客户端的接入方式:link(点一下)、command(复制到终端)或 json(粘贴到配置文件)。"""
    return {
        "kiro": _kiro(token, port),
        "claude-code": _claude_code(token, port),
        "cursor": _cursor(token, port),
        "vscode": _vscode(token, port),
        "codex": _codex(token, server_dir),
        "other": _other(token, port, server_dir),
    }
