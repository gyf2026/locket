"""一键接入:为各 Agent 客户端生成安装链接、命令或 MCP 配置,以及推荐提示词(纯函数,需求 17.4、25.3 到 25.5)。

格式依据各家文档:Kiro kiro.dev/docs/mcp/share,Cursor MCP install links,
VS Code vscode:mcp/install,Claude Code `claude mcp add`,Codex `codex mcp add`。
"""

import base64
import json
import shlex
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlparse

SERVER_NAME = "locket"
CLIENTS = ("kiro", "claude-code", "cursor", "vscode", "codex", "other")
TOKEN_ENV = "LOCKET_TOKEN"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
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


def mcp_url(base: str) -> str:
    """服务地址(如 http://127.0.0.1:8765 或 https://x.ts.net:8443)加上 /mcp。"""
    return base.rstrip("/") + "/mcp"


def client_supports(client: str, url: str) -> tuple[bool, str]:
    """Kiro 只接受 https,本机地址除外(kiro.dev/docs/mcp/configuration)。"""
    parsed = urlparse(url)
    if client == "kiro" and parsed.scheme != "https" and parsed.hostname not in LOOPBACK:
        return False, "Kiro 只接受 https 地址(本机除外),请改用 Tailscale 或公网方式"
    return True, ""


def _http_entry(token: str, url: str) -> dict[str, Any]:
    return {"url": url, "headers": {"Authorization": f"Bearer {token}"}}


def _stdio_entry(token: str, server_dir: Path) -> dict[str, Any]:
    return {
        "command": "uv",
        "args": ["run", "--directory", str(server_dir), "locket", "mcp"],
        "env": {TOKEN_ENV: token},
    }


def _dumps(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


def _compact(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _kiro(token: str, url: str) -> dict[str, str]:
    entry = {**_http_entry(token, url), "disabled": False, "autoApprove": list(READ_TOOLS)}
    query = urlencode({"name": SERVER_NAME, "config": _compact(entry)}, quote_via=quote)
    return {
        "link": f"https://kiro.dev/launch/mcp/add?{query}",
        "json": _dumps({"mcpServers": {SERVER_NAME: entry}}),
        "path": "~/.kiro/settings/mcp.json(Windows: %USERPROFILE%\\.kiro\\settings\\mcp.json)",
    }


def _cursor(token: str, url: str) -> dict[str, str]:
    config = base64.b64encode(_compact(_http_entry(token, url)).encode("utf-8")).decode("ascii")
    return {"link": f"cursor://anysphere.cursor-deeplink/mcp/install?name={SERVER_NAME}&config={quote(config, safe='')}"}


def _vscode(token: str, url: str) -> dict[str, str]:
    config = {"name": SERVER_NAME, "type": "http", **_http_entry(token, url)}
    return {"link": f"vscode:mcp/install?{quote(_compact(config), safe='')}"}


def _claude_code(token: str, url: str) -> dict[str, str]:
    args = ["claude", "mcp", "add", "--transport", "http", SERVER_NAME, url, "--header", f"Authorization: Bearer {token}"]
    return {"command": shlex.join(args)}


def _codex(token: str, url: str, server_dir: Path, stdio: bool) -> dict[str, str]:
    if stdio:  # 本机:stdio 可以直接带上令牌
        args = ["codex", "mcp", "add", SERVER_NAME, "--env", f"{TOKEN_ENV}={token}", "--",
                "uv", "run", "--directory", str(server_dir), "locket", "mcp"]  # fmt: skip
        return {"command": shlex.join(args)}
    # 远程:Codex 的 HTTP 模式只能从环境变量读令牌
    return {
        "command": shlex.join(["codex", "mcp", "add", SERVER_NAME, "--url", url, "--bearer-token-env-var", TOKEN_ENV]),
        "env_posix": f"export {TOKEN_ENV}={token}",
        "env_windows": f"setx {TOKEN_ENV} {token}",
    }


def _other(token: str, url: str, server_dir: Path, stdio: bool) -> dict[str, str]:
    out = {"json": _dumps({"mcpServers": {SERVER_NAME: {"type": "http", **_http_entry(token, url)}}})}
    if stdio:
        out["stdio"] = _dumps({"mcpServers": {SERVER_NAME: _stdio_entry(token, server_dir)}})
    return out


def client_setups(token: str, url: str, server_dir: Path, stdio: bool) -> dict[str, dict[str, str]]:
    """每个客户端的接入方式:link(点一下)、command(复制到终端)或 json(粘贴到配置文件)。
    stdio 只在本机接入且不在容器里时为 True。"""
    return {
        "kiro": _kiro(token, url),
        "claude-code": _claude_code(token, url),
        "cursor": _cursor(token, url),
        "vscode": _vscode(token, url),
        "codex": _codex(token, url, server_dir, stdio),
        "other": _other(token, url, server_dir, stdio),
    }


# ---- 推荐提示词(需求 25.5) ----

_PROMPT: dict[str, dict[str, str]] = {
    "intro": {
        "zh": "你可以通过 MCP 服务器 `locket` 使用我的个人记忆中心 Locket。它保存了我日常说过的话整理成的记忆(摘要、交谈、待办、人物、长期画像),以及我在各个 AI 客户端里做过的事。",
        "en": "You can use my personal memory hub, Locket, through the MCP server `locket`. It holds memories organized from what I say during the day (summaries, conversations, to-dos, people, a long-term profile) and what I did in other AI clients.",
    },
    "read": {
        "zh": "- 开始对话时调用 `get_current_context` 了解我最近在做什么,需要长期背景时调用 `get_profile`。\n- 涉及我过去说过或做过的事时,用 `search_memory` 检索(可以按主题、人物、时间筛选，别名放在 alternatives),用 `find_activity` 和 `get_timeline` 找我在哪个客户端做过什么。用 `get_conversation` 核对原话和说话人。引用记忆时说明 ID、时间和来源。",
        "en": "- At the start of a conversation, call `get_current_context` to see what I've been doing; call `get_profile` for long-term background.\n- When something I said or did before matters, use `search_memory` (filter by topic, person or time and pass synonyms in alternatives), and `find_activity` and `get_timeline` for work in AI clients. Use `get_conversation` to verify quotes and speakers. Cite the memory ID, time and source.",
    },
    "read_only": {
        "zh": "- 这个令牌是只读的:不要尝试写入、修改或删除记忆。",
        "en": "- This token is read-only: don't try to write, edit or delete memories.",
    },
    "write": {
        "zh": "- 完成一件事、切换任务或结束会话时,用 `log_activity` 记下做了什么、在哪里接着做(项目路径、仓库或链接)、下一步。\n- 发现值得长期记住的偏好或状态时,用 `add_observation` 写下来。\n- 发现记忆有错时,先告诉我要改什么,再用 `update_memory` 修改并写明理由。\n- 不要记录密钥、令牌、密码、代码或文档原文、对话原文,以及我说过不要记的内容。",
        "en": "- When you finish a task, switch tasks or end the session, call `log_activity` with what was done, where to resume (project path, repository or link) and the next steps.\n- When you notice a lasting preference or state worth remembering, write it with `add_observation`.\n- If a memory is wrong, tell me what you want to change, then call `update_memory` with a short reason.\n- Never log secrets, tokens, passwords, source code, document contents, conversation text, or anything I asked you not to record.",
    },
    "delete": {
        "zh": "- 只有在我明确要求、并且你列出要删除的条目让我确认之后,才用 `forget` 删除。删除不可恢复。",
        "en": "- Use `forget` only when I explicitly ask, and only after you list the items and I confirm. Deletion cannot be undone.",
    },
    "admin": {
        "zh": "- 你可以管理 Locket:`pause_listening` 暂停或恢复收音、`use_llm` 切换整理模型、`get_settings` 查看配置等。修改前先告诉我要改什么。",
        "en": "- You can manage Locket: `pause_listening` to pause or resume listening, `use_llm` to switch the organizing model, `get_settings` to read the configuration, and more. Tell me what you'll change before you change it.",
    },
    "skill": {
        "zh": "如果你的客户端支持 Agent Skills(Kiro、Claude Code、Codex 等),另外安装 Locket 仓库里的 `skills/locket`,里面有更详细的记录规则。",
        "en": "If your client supports Agent Skills (Kiro, Claude Code, Codex and others), also install `skills/locket` from the Locket repository; it has more detailed logging rules.",
    },
}


def agent_prompt(scopes: Iterable[str]) -> dict[str, str]:
    """按权限生成推荐提示词:只读的不让 Agent 写入,没有删除权限的不提删除。"""
    granted = set(scopes)
    parts = ["intro"]
    if "read" in granted:
        parts.append("read")
    if "write" in granted:
        parts.append("write")
    elif "read" in granted:
        parts.append("read_only")
    if "delete" in granted:
        parts.append("delete")
    if "admin" in granted:
        parts.append("admin")
    if "write" in granted:
        parts.append("skill")
    return {lang: "\n".join(_PROMPT[p][lang] for p in parts) for lang in ("zh", "en")}
