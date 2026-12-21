"""一键接入:为各 Agent 客户端生成安装链接、命令或 MCP 配置,以及推荐提示词(纯函数,需求 17.4、25.3 到 25.5)。

格式依据各家文档:Kiro kiro.dev/docs/mcp/share,Cursor MCP install links,
VS Code vscode:mcp/install,Claude Code `claude mcp add`,Codex `codex mcp add`。
"""

import base64
import hashlib
import json
import os
import re
import shlex
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlparse

import yaml

from .context.schema import FACT_CATEGORIES, FACT_TYPE_CATEGORY
from .permissions import INFO_CATEGORIES, can_delete_any, can_delete_own, expand_scopes

SERVER_NAME = "locket"
CLIENTS = (
    "kiro",
    "claude-code",
    "claude-desktop",
    "cursor",
    "vscode",
    "codex",
    "antigravity",
    "workbuddy",
    "doubao-work",
    "xiaodou",
    "muse",
    "today",
    "skill-agent",
    "openclaw",
    "windsurf",
    "trae",
    "gemini-cli",
    "cherry-studio",
    "deepseek-harness",
    "hermes",
    "other",
)
LEGACY_CLIENTS = ("xiaodou", "doubao-work")
SKILL_ONLY_CLIENTS = frozenset({"skill-agent", "xiaodou"})
DEFAULT_SKILL_REPO = "gyf2026/locket-memory"
SKILL_HTTP_NAME = "locket-http"
ONLINE_CLIENTS = ("muse", "today", "other", "skill-agent")
ONLINE_CLIENT_META: dict[str, dict[str, str]] = {
    "muse": {
        "client": "muse",
        "id": "muse",
        "label": "Muse",
        "transport": "mcp",
        "description": "云端个人 Agent，支持 HTTP MCP 接入",
    },
    "today": {
        "client": "today",
        "id": "today",
        "label": "Today",
        "transport": "mcp",
        "description": "云端个人 Agent，支持 HTTP MCP 接入",
    },
    "other": {
        "client": "other",
        "id": "other",
        "label": "其他支持 MCP 的 Agent",
        "transport": "mcp",
        "description": "适用于其他支持 Streamable HTTP / stdio MCP 的云端或自定义 Agent",
    },
    "skill-agent": {
        "client": "skill-agent",
        "id": "skill-agent",
        "label": "其他仅支持 Skill 的 Agent",
        "transport": "skill",
        "description": "适用于小豆等不支持 MCP、仅支持 Skill 的云端 Agent",
    },
}


def is_skill_only_client(client: str | None) -> bool:
    return (client or "").strip().lower() in SKILL_ONLY_CLIENTS
LOCAL_CLIENTS: dict[str, dict[str, Any]] = {
    "workbuddy": {"id": "workbuddy", "label": "WorkBuddy", "category": "ide", "config_format": "json", "supports_skill": True},
    "codex": {"id": "codex", "label": "Codex", "category": "cli", "config_format": "toml", "supports_skill": True},
    "claude-code": {"id": "claude-code", "label": "Claude Code", "category": "cli", "config_format": "json", "supports_skill": True},
    "claude-desktop": {"id": "claude-desktop", "label": "Claude Desktop", "category": "desktop", "config_format": "json", "supports_skill": True},
    "kiro": {"id": "kiro", "label": "Kiro", "category": "ide", "config_format": "json", "supports_skill": True},
    "antigravity": {"id": "antigravity", "label": "Antigravity", "category": "ide", "config_format": "json", "supports_skill": True},
    "gemini-cli": {"id": "gemini-cli", "label": "Gemini CLI", "category": "cli", "config_format": "json", "supports_skill": True},
    "deepseek-harness": {"id": "deepseek-harness", "label": "DeepSeek Harness", "category": "cli", "config_format": "yaml", "supports_skill": True},
    "hermes": {"id": "hermes", "label": "Hermes", "category": "agent", "config_format": "yaml", "supports_skill": True},
    "openclaw": {"id": "openclaw", "label": "OpenClaw", "category": "agent", "config_format": "json", "supports_skill": True},
    "cursor": {"id": "cursor", "label": "Cursor", "category": "ide", "config_format": "json", "supports_skill": True},
    "vscode": {"id": "vscode", "label": "VS Code", "category": "ide", "config_format": "json", "supports_skill": True},
    "windsurf": {"id": "windsurf", "label": "Windsurf", "category": "ide", "config_format": "json", "supports_skill": True},
    "trae": {"id": "trae", "label": "Trae", "category": "ide", "config_format": "json", "supports_skill": True},
    "cherry-studio": {"id": "cherry-studio", "label": "Cherry Studio", "category": "desktop", "config_format": "manual", "supports_skill": False},
}
TOKEN_ENV = "LOCKET_TOKEN"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
# DeepSeek Harness 官方 cordis.patch.yml 顶层数组条目格式
DSH_MCP_CLIENT = "@deepseek-ai/dsh-mcp-client"
DSH_ENTRY_ID = "mcp-locket"
DSH_PATCH_NAME = "cordis.patch.yml"


def config_env_path(home: Path, env: Mapping[str, str], key: str) -> Path | None:
    raw = (env.get(key) or "").strip()
    if not raw:
        return None
    if raw == "~":
        return home
    if raw.startswith(("~/", "~\\")):
        return home / raw[2:]
    return Path(raw)


def dsh_patch_path(home: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    """解析 DeepSeek Harness 的 cordis.patch.yml 真实写入路径。

    优先使用活动 profile（环境变量 DSH_PROFILE、active_profile/current_profile 文件、
    config.yaml 均支持）；其次扫描 ``~/.dsh/profiles/*/cordis.patch.yml``（desktop 优先，
    再按最近修改时间）；都没有时回退到 ``~/.dsh/cordis.patch.yml``。
    可通过 ``home``/``env`` 注入以便测试。
    """
    resolved_home = home if home is not None else Path.home()
    resolved_env = env if env is not None else os.environ
    dsh_dir = config_env_path(resolved_home, resolved_env, "DSH_HOME") or resolved_home / ".dsh"

    def _safe_name(val: str) -> str | None:
        cleaned = val.strip()
        if not cleaned or "/" in cleaned or "\\" in cleaned or cleaned in {".", ".."}:
            return None
        return cleaned

    profile: str | None = _safe_name(resolved_env.get("DSH_PROFILE") or "")
    if profile is None:
        for fname in ("active_profile", "current_profile"):
            p = dsh_dir / fname
            if p.is_file():
                try:
                    if prof := _safe_name(p.read_text(encoding="utf-8")):
                        profile = prof
                        break
                except OSError:
                    pass
    if profile is None:
        for fname in ("config.yaml", "config.yml"):
            p = dsh_dir / fname
            if not p.is_file():
                continue
            try:
                data = yaml.safe_load(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for key in ("active_profile", "profile"):
                        val = data.get(key)
                        if isinstance(val, str) and (prof := _safe_name(val)):
                            profile = prof
                            break
            except (OSError, yaml.YAMLError):
                pass
            if profile is not None:
                break
    if profile is not None:
        return dsh_dir / "profiles" / profile / DSH_PATCH_NAME

    profiles_dir = dsh_dir / "profiles"
    if profiles_dir.is_dir():
        patches = [p for p in profiles_dir.glob(f"*/{DSH_PATCH_NAME}") if p.is_file()]
        patches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        desktop = [p for p in patches if p.parent.name == "desktop"]
        if desktop:
            return desktop[0]
        if patches:
            return patches[0]

    return dsh_dir / DSH_PATCH_NAME


def token_env_name(name: str | None = None) -> str:
    """为每条接入生成独立的环境变量名，避免同机多客户端共用 LOCKET_TOKEN 串身份。"""
    raw = (name or "").strip()
    if not raw:
        return TOKEN_ENV
    slug = re.sub(r"[^A-Za-z0-9]+", "_", raw).strip("_").upper()
    if not slug:
        slug = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:6].upper()
    return f"{TOKEN_ENV}_{slug}"
# 只读工具,Kiro 里自动批准,不用每次确认
READ_TOOLS = (
    "get_my_permissions",
    "get_status",
    "list_sources",
    "query_facts",
    "recall",
    "resolve_entity",
    "get_evidence",
    "get_handoff",
    "list_project_history",
    "list_agent_conversations",
    "list_changes",
    "search_transcript",
    "get_conversation",
)


def base_url(url: str) -> str:
    """去掉末尾的 /mcp、/api/skill 与斜杠，得到服务根地址。"""
    cleaned = url.strip().rstrip("/")
    for suffix in ("/api/skill", "/mcp"):
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)].rstrip("/")
            break
    return cleaned


def mcp_url(base: str) -> str:
    """服务地址(如 http://127.0.0.1:8765 或 https://x.ts.net:8443)加上 /mcp。"""
    return base_url(base) + "/mcp"


def skill_api_url(url: str) -> str:
    """返回供仅支持 Skill 的 Agent 使用的无状态 HTTP API 根地址。"""
    return base_url(url) + "/api/skill"


def skill_doc_url(url: str, skill_name: str = SKILL_HTTP_NAME) -> str:
    """返回 Locket 实例托管的 Skill 文档地址。"""
    return base_url(url) + f"/skills/{skill_name}/SKILL.md"


def skill_repo_url(repo: str = DEFAULT_SKILL_REPO, skill_name: str = SKILL_HTTP_NAME) -> str:
    """返回 GitHub 仓库中的 Skill 文档地址。"""
    clean_repo = (repo or DEFAULT_SKILL_REPO).strip().strip("/")
    return f"https://github.com/{clean_repo}/blob/main/skills/{skill_name}/SKILL.md"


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
        "args": ["run", "--no-sync", "--directory", str(server_dir), "locket", "mcp"],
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
    entry = _http_entry(token, url)
    config = base64.b64encode(_compact(entry).encode("utf-8")).decode("ascii")
    return {
        "link": f"cursor://anysphere.cursor-deeplink/mcp/install?name={SERVER_NAME}&config={quote(config, safe='')}",
        "json": _dumps({"mcpServers": {SERVER_NAME: entry}}),
        "path": "~/.cursor/mcp.json(Windows: %USERPROFILE%\\.cursor\\mcp.json)",
    }


def _vscode(token: str, url: str) -> dict[str, str]:
    entry = {"type": "http", **_http_entry(token, url)}
    config = {"name": SERVER_NAME, **entry}
    return {
        "link": f"vscode:mcp/install?{quote(_compact(config), safe='')}",
        "json": _dumps({"servers": {SERVER_NAME: entry}}),
        "path": ".vscode/mcp.json",
    }


def _claude_code(token: str, url: str) -> dict[str, str]:
    args = ["claude", "mcp", "add", "--scope", "user", "--transport", "http", SERVER_NAME, url,
            "--header", f"Authorization: Bearer {token}"]
    return {
        "command": shlex.join(args),
        "json": _dumps({"mcpServers": {SERVER_NAME: {"type": "http", **_http_entry(token, url)}}}),
        "path": "~/.claude.json (Windows: %USERPROFILE%\\.claude.json, override: CLAUDE_CONFIG_DIR/.claude.json)",
    }


def _claude_desktop(token: str, url: str, server_dir: Path, stdio: bool) -> dict[str, str]:
    if stdio:
        entry = _stdio_entry(token, server_dir)
    else:
        # The local Desktop config starts a stdio bridge. Only opt in to cleartext
        # for a private LAN address explicitly selected by the operator.
        from ipaddress import ip_address

        parsed = urlparse(url)
        args = ["-y", "mcp-remote", url]
        if parsed.scheme == "http" and parsed.hostname not in LOOPBACK:
            try:
                private = ip_address(parsed.hostname or "").is_private
            except ValueError:
                private = (parsed.hostname or "").endswith(".local")
            if private:
                args.append("--allow-http")
        entry = {"command": "npx", "args": [*args, "--header", f"Authorization: Bearer {token}"]}
    return {
        "json": _dumps({"mcpServers": {SERVER_NAME: entry}}),
        "path": "~/Library/Application Support/Claude/claude_desktop_config.json "
                "(Windows: %APPDATA%\\Claude\\claude_desktop_config.json, "
                "MSIX: %LOCALAPPDATA%\\Packages\\Claude_*\\LocalCache\\Roaming\\Claude\\claude_desktop_config.json, "
                "Linux: ~/.config/Claude/claude_desktop_config.json)",
    }


def workbuddy_http_entry(token: str, url: str) -> dict[str, Any]:
    return {"type": "streamableHttp", **_http_entry(token, url)}


def _workbuddy(token: str, url: str) -> dict[str, str]:
    return {
        "json": _dumps({"mcpServers": {SERVER_NAME: workbuddy_http_entry(token, url)}}),
        "path": "~/.workbuddy/mcp.json (Windows: %USERPROFILE%\\.workbuddy\\mcp.json)",
    }


def _deepseek_harness(
    token: str, url: str, home: Path | None = None, env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    doc = [{
        "insert": [{
            "id": DSH_ENTRY_ID,
            "name": DSH_MCP_CLIENT,
            "config": {
                "serverName": SERVER_NAME,
                "transport": "streamable-http",
                "url": url,
                "headers": {"Authorization": f"Bearer {token}"},
            },
        }],
    }]
    resolved_home = home if home is not None else Path.home()
    patch = dsh_patch_path(resolved_home, env)
    try:
        rel = patch.relative_to(resolved_home)
        posix = "~/" + rel.as_posix()
        win = "%USERPROFILE%\\" + "\\".join(rel.parts)
    except ValueError:
        posix = str(patch)
        win = str(patch)
    return {
        "yaml": yaml.safe_dump(doc, sort_keys=False, allow_unicode=True),
        "path": f"{posix} (Windows: {win})",
    }


def _hermes(token: str, url: str) -> dict[str, str]:
    doc = {
        "mcp_servers": {
            SERVER_NAME: {
                "url": url,
                "headers": {"Authorization": f"Bearer {token}"},
            }
        }
    }
    args = ["hermes", "mcp", "add", SERVER_NAME, "--url", url, "--header", f"Authorization: Bearer {token}"]
    return {
        "yaml": yaml.safe_dump(doc, sort_keys=False, allow_unicode=True),
        "command": shlex.join(args),
        "path": "~/.hermes/config.yaml (Windows: %USERPROFILE%\\.hermes\\config.yaml, override: HERMES_HOME/config.yaml)",
    }


def _codex(token: str, url: str, server_dir: Path, stdio: bool, token_env: str = TOKEN_ENV) -> dict[str, str]:
    path = "~/.codex/config.toml (Windows: %USERPROFILE%\\.codex\\config.toml, override: CODEX_HOME/config.toml)"
    if stdio:  # 本机:提供直接 TOML 与 stdio CLI 两种方式
        entry = _stdio_entry(token, server_dir)
        toml = (
            f"[mcp_servers.{SERVER_NAME}]\n"
            f'command = "uv"\n'
            f"args = {json.dumps(entry['args'])}\n"
            f"\n[mcp_servers.{SERVER_NAME}.env]\n"
            f"{TOKEN_ENV} = {json.dumps(token)}\n"
        )
        args = ["codex", "mcp", "add", SERVER_NAME, "--env", f"{TOKEN_ENV}={token}", "--",
                entry["command"], *entry["args"]]
        return {"toml": toml, "path": path, "command": shlex.join(args)}
    # 远程:优先提供免 CLI、免环境变量的 config.toml 片段，命令行作为可选项
    toml = (
        f"[mcp_servers.{SERVER_NAME}]\n"
        f"url = {json.dumps(url)}\n"
        f'http_headers = {{ Authorization = {json.dumps(f"Bearer {token}")} }}\n'
    )
    return {
        "toml": toml,
        "path": path,
        "command": shlex.join(["codex", "mcp", "add", SERVER_NAME, "--url", url, "--bearer-token-env-var", token_env]),
        "env_posix": f"export {token_env}={token}",
        "env_windows": f"setx {token_env} {token}",
    }


def _server_url_json(url: str, token: str) -> str:
    return _dumps({"mcpServers": {SERVER_NAME: {"serverUrl": url, "headers": {"Authorization": f"Bearer {token}"}}}})


def _antigravity(token: str, url: str) -> dict[str, str]:
    return {
        "json": _server_url_json(url, token),
        "path": "~/.gemini/config/mcp_config.json(Windows: %USERPROFILE%\\.gemini\\config\\mcp_config.json)",
    }


def _windsurf(token: str, url: str) -> dict[str, str]:
    return {
        "json": _server_url_json(url, token),
        "path": "~/.codeium/windsurf/mcp_config.json(Windows: %USERPROFILE%\\.codeium\\windsurf\\mcp_config.json)",
    }


def _gemini_cli(token: str, url: str) -> dict[str, str]:
    args = ["gemini", "mcp", "add", "--scope", "user", "--transport", "http", SERVER_NAME, url,
            "--header", f"Authorization: Bearer {token}"]
    return {
        "json": _dumps({"mcpServers": {SERVER_NAME: {"httpUrl": url, "headers": {"Authorization": f"Bearer {token}"}}}}),
        "path": "~/.gemini/settings.json (Windows: %USERPROFILE%\\.gemini\\settings.json, "
                "override: GEMINI_CLI_HOME/.gemini/settings.json)",
        "command": shlex.join(args),
    }


def _trae(token: str, url: str) -> dict[str, str]:
    return {
        "json": _dumps({"mcpServers": {SERVER_NAME: _http_entry(token, url)}}),
        "path": "TRAE → Settings → MCP → Edit configuration (user mcp.json)",
    }


def _cherry_studio(token: str, url: str) -> dict[str, str]:
    return {
        "json": _dumps({"mcpServers": {SERVER_NAME: {"type": "streamableHttp", **_http_entry(token, url)}}}),
    }


def _openclaw(token: str, url: str) -> dict[str, str]:
    return {
        "json": _dumps({"mcp": {"servers": {SERVER_NAME: {
            "url": url,
            "transport": "streamable-http",
            "headers": {"Authorization": f"Bearer {token}"},
        }}}}),
    }


def _other(token: str, url: str) -> dict[str, str]:
    return {"json": _dumps({"mcpServers": {SERVER_NAME: {"type": "http", **_http_entry(token, url)}}})}


def _skill_agent(token: str, url: str, token_env: str = TOKEN_ENV, repo: str = DEFAULT_SKILL_REPO) -> dict[str, str]:
    return {
        "transport": "skill",
        "api_base": skill_api_url(url),
        "skill_url": skill_doc_url(url),
        "skill_repo_url": skill_repo_url(repo),
        "skill_path": f"skills/{SKILL_HTTP_NAME}/SKILL.md",
        "auth_header": f"Bearer {token}",
        "token_env": token_env,
    }


def _universal_fields(token: str, server_dir: Path, stdio: bool, token_env: str = TOKEN_ENV) -> dict[str, str]:
    """所有客户端通用的认证头与本机 stdio 接入参数(stdio 仅在本机且非容器时提供)。"""
    extra = {"auth_header": f"Bearer {token}", "token_env": token_env}
    if stdio:
        entry = _stdio_entry(token, server_dir)
        extra["stdio"] = _dumps({"mcpServers": {SERVER_NAME: entry}})
        extra["stdio_command"] = shlex.join([entry["command"], *entry["args"]])
        extra["stdio_env"] = f"{TOKEN_ENV}={token}"
    return extra


def client_setups(
    token: str,
    url: str,
    server_dir: Path,
    stdio: bool,
    *,
    name: str | None = None,
    repo: str = DEFAULT_SKILL_REPO,
) -> dict[str, dict[str, str]]:
    """每个客户端的接入方式:link(点一下)、command(复制到终端)或 json/toml(粘贴到配置文件)。
    仅支持 Skill 的客户端返回 HTTP Skill API 与 SKILL.md 地址，不附带 MCP 配置或 stdio。
    stdio 只在本机接入且不在容器里时为 True。"""
    env_var = token_env_name(name)
    mcp_endpoint = mcp_url(url)
    generic = _other(token, mcp_endpoint)
    universal = _universal_fields(token, server_dir, stdio, token_env=env_var)
    setups: dict[str, dict[str, str]] = {
        "kiro": _kiro(token, mcp_endpoint),
        "claude-code": _claude_code(token, mcp_endpoint),
        "claude-desktop": _claude_desktop(token, mcp_endpoint, server_dir, stdio),
        "cursor": _cursor(token, mcp_endpoint),
        "vscode": _vscode(token, mcp_endpoint),
        "codex": _codex(token, mcp_endpoint, server_dir, stdio, token_env=env_var),
        "antigravity": _antigravity(token, mcp_endpoint),
        "workbuddy": _workbuddy(token, mcp_endpoint),
        "windsurf": _windsurf(token, mcp_endpoint),
        "gemini-cli": _gemini_cli(token, mcp_endpoint),
        "trae": _trae(token, mcp_endpoint),
        "cherry-studio": _cherry_studio(token, mcp_endpoint),
        "openclaw": _openclaw(token, mcp_endpoint),
        "deepseek-harness": _deepseek_harness(token, mcp_endpoint),
        "hermes": _hermes(token, mcp_endpoint),
    }
    for cid in CLIENTS:
        if cid in SKILL_ONLY_CLIENTS:
            setups[cid] = _skill_agent(token, mcp_endpoint, token_env=env_var, repo=repo)
            continue
        entry = setups.setdefault(cid, dict(generic))
        for k, v in universal.items():
            entry.setdefault(k, v)
    return setups


# ---- 推荐提示词(需求 25.5 & v11 细粒度权限与同步策略) ----


def _mcp_connection_lines_zh(
    *, url: str | None, stdio: bool, server_dir: Path | None, name: str | None = None,
) -> list[str]:
    env_var = token_env_name(name)
    http_desc = f"Streamable HTTP 地址 `{url}`" if url else "Streamable HTTP"
    stdio_desc = (
        f"；本机也支持 stdio：`uv run --no-sync --directory {shlex.quote(str(server_dir))} locket mcp`"
        f"（环境变量 `{TOKEN_ENV}=<{env_var}>`）"
        if stdio and server_dir is not None
        else ""
    )
    identity_line = (
        f"- 令牌隔离与身份核验：本次接入身份为 `{name}`（专属环境变量 `{env_var}`）。如果同一台电脑上已有其他客户端接入 Locket，切勿复用通用的 `{TOKEN_ENV}` 或别的客户端的环境变量；请优先写入当前客户端独立的配置文件或密钥存储（或使用 `{env_var}`）。配置完成后调用 `get_my_permissions`，确认返回的 `principal` 等于 `{name}`，如不一致请立即提示我更换令牌。"
        if (name or "").strip()
        else f"- 令牌隔离：如果同一台电脑上有多个客户端接入 Locket，切勿复用通用的 `{TOKEN_ENV}` 或其他客户端的环境变量，请优先使用当前客户端独立配置或专属环境变量并核对 `get_my_permissions` 返回的 `principal`。"
    )
    return [
        f"- MCP 接入信息：服务器名称 `{SERVER_NAME}`，{http_desc}，认证头 `Authorization: Bearer <{env_var}>`（专属环境变量 `{env_var}`）{stdio_desc}。",
        f"- 令牌提供方式：本提示词不包含访问令牌（Token）。如果尚未配置 Locket MCP，请优先通过客户端支持的安全输入方式（如密文输入、密钥管理/Secret Store 或专属环境变量 `{env_var}`）向我获取令牌；若当前客户端不支持安全输入，再让我直接输入令牌（仅用于配置 MCP，切勿在回复或日志中明文复述）。",
        identity_line,
    ]


def _mcp_connection_lines_en(
    *, url: str | None, stdio: bool, server_dir: Path | None, name: str | None = None,
) -> list[str]:
    env_var = token_env_name(name)
    http_desc = f"Streamable HTTP at `{url}`" if url else "Streamable HTTP"
    stdio_desc = (
        f"; local stdio is also available: `uv run --no-sync --directory {shlex.quote(str(server_dir))} locket mcp`"
        f" (env `{TOKEN_ENV}=<{env_var}>`)"
        if stdio and server_dir is not None
        else ""
    )
    identity_line = (
        f"- Token isolation & identity check: this connection's identity is `{name}` (dedicated env var `{env_var}`). If another client on the same device already uses Locket, do NOT reuse a shared `{TOKEN_ENV}` or another client's env var—prefer this client's isolated config/secret store (or `{env_var}`). After setup, call `get_my_permissions` and verify `principal` equals `{name}`; warn me immediately if it differs."
        if (name or "").strip()
        else f"- Token isolation: if multiple clients on the same device connect to Locket, do NOT reuse a shared `{TOKEN_ENV}` or another client's env var; prefer each client's isolated config/env var and verify `principal` from `get_my_permissions`."
    )
    return [
        f"- MCP connection: server `{SERVER_NAME}`, {http_desc}, auth header `Authorization: Bearer <{env_var}>` (env var `{env_var}`){stdio_desc}.",
        f"- Token handling: this prompt intentionally omits the access token. If Locket MCP is not configured yet, prefer requesting the token via a secure input method supported by your client (such as a secret/masked input prompt, secret store, or the `{env_var}` environment variable); if your client does not support secure input, ask me to enter/paste the token directly (use it only for MCP setup and never echo or log it in plaintext).",
        identity_line,
    ]


def _prompt_zh(
    *,
    bounded: bool,
    project_limited: bool,
    can_read_any: bool,
    can_write_any: bool,
    can_read_facts: bool,
    editable_categories: tuple[str, ...],
    writable_types: tuple[str, ...],
    can_profile_read: bool,
    can_profile_write: bool,
    can_work_read: bool,
    can_work_write: bool,
    can_commitments_read: bool,
    can_commitments_write: bool,
    can_memory_read: bool,
    can_memory_write: bool,
    can_transcript_read: bool,
    can_sensitive_read: bool = False,
    can_sensitive_write: bool = False,
    can_sensitive_edit: bool = False,
    del_own: bool,
    del_any: bool,
    is_admin: bool,
    can_initial: bool,
    can_review: bool,
    sync_policy: dict[str, Any] | None,
    timezone: str | None,
    url: str | None = None,
    stdio: bool = False,
    server_dir: Path | None = None,
    include_mcp_setup: bool = True,
    name: str | None = None,
    global_instructions: str = "",
    work_guidance: str = "",
    handoff_guidance: str = "",
    session_policy: str = "",
    turn_sync: str = "",
    work_sync: str = "",
    schedule_sync: str = "",
    transport: str = "mcp",
) -> str:
    tz_note = f"（用户时区：{timezone}）" if timezone else ""
    is_skill = transport == "skill"
    intro_zh = (
        f"你可以通过 Locket HTTP Skill API（`/api/skill/tools/<工具名>`，配合 `skills/locket-http`）使用我的个人记忆与上下文中心 Locket{tz_note}。它保存了我的长期偏好、日常语音材料、跨客户端项目进展、约定与待办。"
        if is_skill
        else f"你可以通过 MCP 服务器 `locket` 使用我的个人记忆与上下文中心 Locket{tz_note}。它保存了我的长期偏好、日常语音材料、跨客户端项目进展、约定与待办。"
    )
    lines = [
        intro_zh,
        *(
            [
                *_mcp_connection_lines_zh(url=url, stdio=stdio, server_dir=server_dir, name=name),
                "- 接入后调用一次 `get_my_permissions` 即可获取最新 `instructions` 和 `pending_actions`；普通工具返回的 `_locket_update` 也可能附带更新后的规则。",
            ]
            if include_mcp_setup and not is_skill
            else []
        ),
        session_policy,
    ]
    if can_read_facts:
        if can_work_read:
            lines.append(handoff_guidance)
        lines.append(
            "- 用户问起往事、纠正或偏好，且上下文不足时，先用 `recall` 查具体问题。空结果或语义降级时换核心词补查一次，"
            "按需用 include_closed 查历史，遵守指定范围。区分原话、转述和推测，历史授权不延续。已有依据时跳过重复查询。\n"
            "- 在有读取权限的类别内，用 `query_facts` 查事实（支持 `entity`、`with_entities`、`types`、`states`、`since`/`until`、`text`）。"
            "若只确认对象指向，用 `resolve_entity`；遇到 `ambiguous` 或 `unmatched` 时不要代入相似对象，请向我追问。"
        )
        lines.append("- 需要核对某条事实的原始材料依据时，用 `get_evidence(material_id)`；按游标增量追踪状态变化用 `list_changes(cursor)`。")
        if can_sensitive_read:
            lines.append("- 你拥有 `sensitive:read` 权限，可在已有类别读取权限的范围内查阅敏感事实与依据。")
    if can_memory_read and not bounded:
        lines.append("- 用 `list_agent_conversations` 查 Agent 会话（含与项目相关的会话）的最新摘要与历史。")
    if can_commitments_read:
        lines.append("- 用 `list_todos` 直接读取结构化待办与承诺清单（与网页待办清单一致，含上下文事实与授权范围内的录音提取待办；支持 `category`、`status`、`query`、`project`/`entity_id` 和游标翻页）。")
    if can_commitments_write:
        todo_update_note = "；用 `update_todo` 标记完成/重新打开或修改自己创建的待办正文与截止时间" if can_commitments_read else ""
        lines.append(f"- 用 `create_todo` 直接写入结构化待办或他人承诺（同步生效，无需等待后台整理）{todo_update_note}。")
    if can_transcript_read and not bounded:
        conv_note = "；读取某条交谈或摘要对应的原话与说话人用 `get_conversation`" if can_memory_read else ""
        lines.append(f"- 用 `search_transcript` 搜索原始或校对后的语音转写{conv_note}。")

    if can_write_any:
        lines.append(
            f"- 用 `report` 上报结构化 `items`，本令牌可写的 `type` 为 {', '.join(writable_types)}。填写 `statement`、`entities`、真实发生时间 `event_at`（不得晚于现在，未来约定写 `due_at`）和稳定标识 `topic_key`。逐项检查结果。organizer_model 是最近一次整理模型状态，failed 或 not_configured 时简告用户，已收件不用重发，已有事实仍可查。pending 表示仍有内容待整理。已匹配项目的完整工作条目和项目受限的新条目直接成为 `proposed`（未确认）。"
        )
        if can_memory_write and not project_limited:
            lines.append(turn_sync)
        else:
            lines.append("- 不传 turn 或用户原文，只提交授权类别的结构化事项。")
        if project_limited:
            lines.append("- 只用 general，项目条目各绑定一个可写项目 {kind: project, id: 数字}，独立画像可省略实体。不传 text 和会话字段。")
        else:
            lines.append("- 跟进单个会话时，用 `report_kind='conversation'` 并按规范带具体的 `session_title`；有客户端提供的稳定 `session_id` 时也一并传。缺标题仍接收并返回 `warnings`，后续补齐即可，无需重发。跨会话汇总用 `report_kind='general'` 并省略会话字段。")
        if can_sensitive_write:
            lines.append("- 你拥有 `sensitive:write` 权限：涉及健康、财务、证件等隐私数据时，由你自行判断是否标记 `sensitivity='sensitive'` 上报。")
        else:
            lines.append("- 你没有 `sensitive:write` 权限，不要上报需要标为 `sensitive` 的隐私事实。")
        lines.append("- 不要记录密钥、令牌、密码、代码或文档原文、超过 500 字的 Agent 回复原文（超过请适度摘要压缩）、工具日志及我要求不记的内容。附件只记名称、用途和结论。")
    elif can_read_any:
        lines.append("- 这个令牌对事实只读：不要尝试写入、修改或删除事实。")

    if editable_categories:
        lines.append(f"- 用 `update_fact` 更新同时有读写权限的类别（{', '.join(editable_categories)}），先说明改动并填理由。修改已确认事实的 `statement` 或 `due_at` 需要 `admin` 或用户本人。")
        if can_sensitive_edit:
            lines.append("- `sensitive:edit` 允许调整事实的敏感标记；修改已标记的敏感事实还需要 `sensitive:read`。")

    if can_initial and can_read_any:
        init_parts_zh: list[str] = []
        read_cats_zh = [
            label
            for ok, label in (
                (can_profile_read, "长期画像"),
                (can_work_read, "项目进展"),
                (can_commitments_read, "待办与承诺"),
                (can_memory_read, "日常记忆"),
                (can_transcript_read, "原始语音转写"),
            )
            if ok
        ]
        if read_cats_zh:
            init_parts_zh.append(f"拉取授权读取范围内的全量基线数据（{'、'.join(read_cats_zh)}）")
        init_body_zh = "；".join(init_parts_zh) if init_parts_zh else "在授权范围内执行一次基线同步"
        lines.append(
            f"- **首次全量、后续增量**：首次接入 Locket MCP（`sync_policy.sync_mode == 'initial_full'` 或 `pending_actions` 含 `initial_full_sync`）时，{init_body_zh}，并调用 `ack_sync_status(mode='initial_full', initial_sync_completed=True)` 确认；之后统一按 `sync_policy`（`recommended_since`/游标、每轮同步或定时汇总）采用增量同步。"
        )
    elif not can_initial and can_read_any:
        lines.append("- 接入后按当前任务需要查询 Locket，只读取所需的授权数据。")
    if can_write_any:
        lines.append("- 收到 `initial_history_backfill` 时，按该待办的时间窗、授权类别与格式去重补报。所有历史补报均跳过用户已归档或删除的会话。")
    if can_work_write:
        if not project_limited:
            lines.append("- 项目上报可附稳定设备标识 device_id 与工作区根目录 workspace_path。按工作区沿用回执 project_id，turn 填 entity_id，items 填项目实体 id。同一项目的分支和 worktree 共用项目 ID，仓库填项目实体 attrs.repo 的根地址。回执含 previous_project_id 时，仅更新当前工作上下文的项目 ID，无需重报。每项独立写清对象和实际变化。跳过纯保活、无变化的检查和同步任务自身的流水，保留异常和真实进展。")
        lines.append("- 项目应有明确的持续目标或已有项目依据。单次配置、排障、查询或生成报告按会话记录，不用会话标题或工具名建项目。上报项目时使用 `entities[].kind='project'`。已有 Locket 项目 ID 则沿用；已知完整仓库地址则填写 `entities[].attrs.repo`。")
        lines.append(work_guidance)
    if sync_policy:
        sync_notes: list[str] = []
        if sync_policy.get("sync_on_turn") and can_work_write:
            sync_notes.append(work_sync)
        if sync_policy.get("sync_scheduled") and (can_work_write or (can_memory_write and not project_limited)):
            times = ", ".join(sync_policy.get("schedule_times") or ["12:00", "18:00"])
            sync_notes.append(schedule_sync.replace("{times}", times))
        if sync_policy.get("sync_profile_auto") and can_profile_write:
            sync_notes.append("对话中观察到新的长期偏好或工作习惯时，主动调用 `report` 上报 `type='preference'`。")
        if sync_notes:
            lines.append("- 同步规则：" + " ".join(sync_notes))

    if del_own:
        scope_note = "拥有 `admin` + `delete:any`，确认后可删除任意来源记录。" if del_any else "仅有 `delete:own`，只能删除当前令牌自己创建的记录。"
        lines.append(f"- 只有在我明确要求并确认条目后，才用 `delete_fact` 永久删除。{scope_note}仍需对应类别的读写权限，敏感事实另需 `sensitive:read` 和 `sensitive:edit`。")
    if can_review and editable_categories:
        lines.append("- 向我确认后，可用 `confirm_fact` 确认或驳回有相应类别读写权限的事实；敏感事实另需 `sensitive:read` 和 `sensitive:edit`。")
    if is_admin:
        if is_skill:
            lines.append("- 你拥有 `admin` 权限，可用 `get_settings` 查看配置，通过 HTTP Skill API 支持 `pause_listening` 暂停或恢复收音。`use_llm` 可切换到本地模型或我已授权并配置好的云端模型。修改前先告诉我要改什么。")
        else:
            lines.append("- 你拥有 `admin` 权限，可用 `get_settings` 查看配置，在线服务的 HTTP MCP 支持 `pause_listening` 暂停或恢复收音。`use_llm` 可切换到本地模型或我已授权并配置好的云端模型。修改前先告诉我要改什么。")
    if can_write_any:
        if is_skill:
            lines.append("请配合 Locket 仓库里的 `skills/locket-http`（HTTP Skill 说明）调用上述工具，里面包含鉴权、错误处理与完整记录规则。")
        else:
            lines.append("如果你的客户端支持 Agent Skills（Kiro、Claude Code、Codex 等），另外安装 Locket 仓库里的 `skills/locket`，里面有更详细的记录规则。")
    if global_instructions.strip():
        lines.append(f"\n【全局规则】\n{global_instructions.strip()}")
    return "\n".join(lines)


def _prompt_en(
    *,
    bounded: bool,
    project_limited: bool,
    can_read_any: bool,
    can_write_any: bool,
    can_read_facts: bool,
    editable_categories: tuple[str, ...],
    writable_types: tuple[str, ...],
    can_profile_read: bool,
    can_profile_write: bool,
    can_work_read: bool,
    can_work_write: bool,
    can_commitments_read: bool,
    can_commitments_write: bool,
    can_memory_read: bool,
    can_memory_write: bool,
    can_transcript_read: bool,
    can_sensitive_read: bool = False,
    can_sensitive_write: bool = False,
    can_sensitive_edit: bool = False,
    del_own: bool,
    del_any: bool,
    is_admin: bool,
    can_initial: bool,
    can_review: bool,
    sync_policy: dict[str, Any] | None,
    timezone: str | None,
    url: str | None = None,
    stdio: bool = False,
    server_dir: Path | None = None,
    include_mcp_setup: bool = True,
    name: str | None = None,
    global_instructions: str = "",
    work_guidance: str = "",
    handoff_guidance: str = "",
    session_policy: str = "",
    turn_sync: str = "",
    work_sync: str = "",
    schedule_sync: str = "",
    transport: str = "mcp",
) -> str:
    tz_note = f" (User timezone: {timezone})" if timezone else ""
    is_skill = transport == "skill"
    intro_en = (
        f"You can use my personal memory & context hub, Locket, via the Locket HTTP Skill API (`/api/skill/tools/<tool_name>`, with `skills/locket-http`){tz_note}. It stores my preferences, spoken memories, shared project work progress, appointments, and to-dos."
        if is_skill
        else f"You can use my personal memory & context hub, Locket, through the MCP server `locket`{tz_note}. It stores my preferences, spoken memories, shared project work progress, appointments, and to-dos."
    )
    lines = [
        intro_en,
        *(
            [
                *_mcp_connection_lines_en(url=url, stdio=stdio, server_dir=server_dir, name=name),
                "- Once connected, call `get_my_permissions` to receive the latest `instructions` and `pending_actions`. Ordinary tool responses may also carry updated rules in `_locket_update`.",
            ]
            if include_mcp_setup and not is_skill
            else []
        ),
        session_policy,
    ]
    if can_read_facts:
        if can_work_read:
            lines.append(handoff_guidance)
        lines.append(
            "- For prior events, corrections or preferences use `recall` when context is insufficient. "
            "On empty or degraded results retry once with key terms, using include_closed for history within scope. "
            "Distinguish quotes, paraphrases and inference. Prior authorization expires. Skip redundant reads.\n"
            "- Use `query_facts` in categories you can read (filter by `entity`, `with_entities`, `types`, `states`, `since`/`until`, `text`). "
            "Use `resolve_entity` when disambiguating an entity; if `ambiguous` or `unmatched`, ask me rather than substituting a similar entity."
        )
        lines.append("- Use `get_evidence(material_id)` to verify original source material, and `list_changes(cursor)` for incremental change tracking.")
        if can_sensitive_read:
            lines.append("- With `sensitive:read`, you may read sensitive facts and evidence in categories you can read.")
    if can_memory_read and not bounded:
        lines.append("- Use `list_agent_conversations` to browse Agent conversations (including project-related ones), with their latest summaries and history.")
    if can_commitments_read:
        lines.append("- Use `list_todos` for direct structured reads of to-dos and commitments (unified with the web task list, including facts and authorized recording-extracted tasks; supports `category`, `status`, `query`, `project`/`entity_id`, and cursor pagination).")
    if can_commitments_write:
        todo_update_note = "; use `update_todo` to toggle done/reopen or edit content and due dates of to-dos you created" if can_commitments_read else ""
        lines.append(f"- Use `create_todo` to create structured to-dos or commitments directly (immediately confirmed without waiting for background organization){todo_update_note}.")
    if can_transcript_read and not bounded:
        conv_hint = " Use `get_conversation` to verify conversation quotes and speakers." if can_memory_read else ""
        lines.append(f"- Use `search_transcript` to search original and corrected speech transcripts.{conv_hint}")

    if can_write_any:
        lines.append(
            f"- Use `report` with structured `items`. This token may write these `type` values: {', '.join(writable_types)}. Supply `statement`, `entities`, the actual `event_at` (never in the future), optional `due_at` for future commitments, and a stable `topic_key`. Check each result. If organizer_model.status is failed or not_configured, briefly inform the user. Keep reading existing facts and do not resend accepted items. Pending reports still need processing. Complete work items with a known project and project-restricted items become unconfirmed `proposed` facts."
        )
        if can_memory_write and not project_limited:
            lines.append(turn_sync)
        else:
            lines.append("- Omit turn and original user messages. Submit authorized structured items only.")
        if project_limited:
            lines.append("- Use general only, with one writable project ID per project item. Standalone profile items may omit entities. Omit text and session fields.")
        else:
            lines.append("- For a follow-up from one chat, set `report_kind='conversation'` and include its specific `session_title` and stable `session_id` when available. A missing title is accepted with `warnings`; include it on future reports without resubmitting. For cross-chat digests use `report_kind='general'` and omit both session fields.")
        if can_sensitive_write:
            lines.append("- You hold `sensitive:write`: decide when private/health/financial facts should be reported with `sensitivity='sensitive'`.")
        else:
            lines.append("- You do NOT hold `sensitive:write`: do not report sensitive facts.")
        lines.append("- Never log secrets, tokens, passwords, source code, document contents, long verbatim Agent replies (moderately summarize over 500 characters), tool logs, or anything I asked you not to record. For attachments keep only names, purpose and conclusions.")
    elif can_read_any:
        lines.append("- This token is read-only for facts: don't try to write, edit or delete facts.")

    if editable_categories:
        lines.append(f"- Use `update_fact` for categories you can both read and write ({', '.join(editable_categories)}). Tell me the change and provide a reason. Changing the `statement` or `due_at` of a confirmed fact requires `admin` or the owner.")
        if can_sensitive_edit:
            lines.append("- `sensitive:edit` allows changing sensitivity labels. Editing an already sensitive fact also requires `sensitive:read`.")

    if can_initial and can_read_any:
        init_parts_en: list[str] = []
        read_cats_en = [
            label
            for ok, label in (
                (can_profile_read, "profile"),
                (can_work_read, "projects"),
                (can_commitments_read, "commitments"),
                (can_memory_read, "memories"),
                (can_transcript_read, "raw speech transcripts"),
            )
            if ok
        ]
        if read_cats_en:
            init_parts_en.append(f"pull a full baseline across your authorized read scopes ({', '.join(read_cats_en)})")
        init_body_en = " and ".join(init_parts_en) if init_parts_en else "complete one baseline sync within your authorized scopes"
        lines.append(
            f"- **Initial full sync, then incremental**: On your first session with Locket MCP (`sync_policy.sync_mode == 'initial_full'` or `initial_full_sync` in `pending_actions`), {init_body_en}, then confirm with `ack_sync_status(mode='initial_full', initial_sync_completed=True)`. Subsequent syncs run incrementally via `sync_policy` (`recommended_since`/cursor, turn sync, and scheduled catch-ups)."
        )
    elif not can_initial and can_read_any:
        lines.append("- Look up only the authorized Locket data needed for the current task.")
    if can_write_any:
        lines.append("- If you receive `initial_history_backfill`, follow the action’s time window, write scopes and format. Report only authorized missing facts. For all backfills, skip sessions the user archived or deleted.")
    if can_work_write:
        if not project_limited:
            lines.append("- Optionally send device_id and workspace_path for project roots. Reuse receipt project_id per workspace as turn-level entity_id or item project id. Reuse the project ID across its branches and worktrees. Use the repository root in project entity attrs.repo. When previous_project_id is present, replace the ID only for the current work context, without resubmitting. Report concrete changes, skip successful keepalives, unchanged checks and sync bookkeeping.")
        lines.append("- Use `entities[].kind='project'` for project reports. Reuse the Locket project ID when known and include the full repository address in `entities[].attrs.repo` when available.")
        lines.append(work_guidance)
    if sync_policy:
        sync_notes: list[str] = []
        if sync_policy.get("sync_on_turn") and can_work_write:
            sync_notes.append(work_sync)
        if sync_policy.get("sync_scheduled") and (can_work_write or (can_memory_write and not project_limited)):
            times = ", ".join(sync_policy.get("schedule_times") or ["12:00", "18:00"])
            sync_notes.append(schedule_sync.replace("{times}", times))
        if sync_policy.get("sync_profile_auto") and can_profile_write:
            sync_notes.append("Automatically report newly observed user preferences or workflows via `report` (`type='preference'`).")
        if sync_notes:
            lines.append("- Sync policy: " + " ".join(sync_notes))

    if del_own:
        scope_note = "You hold `admin` + `delete:any` and may delete records from any source once confirmed." if del_any else "You hold `delete:own` only and can delete only records created by this token."
        lines.append(f"- Use `delete_fact` only when I explicitly ask and confirm the listed items. Deletion cannot be undone. {scope_note} You still need category read and write access, plus `sensitive:read` and `sensitive:edit` for sensitive facts.")
    if can_review and editable_categories:
        lines.append("- After checking with me, use `confirm_fact` to confirm or reject facts in categories you can both read and write. Sensitive facts also require `sensitive:read` and `sensitive:edit`.")
    if is_admin:
        if is_skill:
            lines.append("- As `admin`, use `get_settings` to view config and `pause_listening` via the HTTP Skill API to pause or resume recording. `use_llm` can switch to a local model or a cloud provider I have approved and configured. Tell me what you will change first.")
        else:
            lines.append("- As `admin`, use `get_settings` to view config and `pause_listening` over HTTP MCP to pause or resume recording. `use_llm` can switch to a local model or a cloud provider I have approved and configured. Tell me what you will change first.")
    if can_write_any:
        if is_skill:
            lines.append("Use `skills/locket-http` from the Locket repository for HTTP Skill authentication, error handling, and detailed logging rules.")
        else:
            lines.append("If your client supports Agent Skills (Kiro, Claude Code, Codex and others), also install `skills/locket` from the Locket repository; it has more detailed logging rules.")
    if global_instructions.strip():
        lines.append(f"\n[Global Rules]\n{global_instructions.strip()}")
    return "\n".join(lines)


def connection_prompt(
    scopes: Iterable[str],
    sync_policy: dict[str, Any] | None,
    *,
    url: str,
    name: str | None = None,
    server_dir: Path | None = None,
    client: str | None = None,
    repo: str = DEFAULT_SKILL_REPO,
) -> dict[str, str]:
    """Generate short onboarding prompts; MCP or HTTP Skill supplies the live rules."""
    env_var = token_env_name(name)
    identity_zh = f"，核对 `principal` 为 `{name}`，不符时停止并告知我" if name else ""
    identity_en = f" and verify `principal` is `{name}`. Stop and tell me if it differs" if name else ""
    if is_skill_only_client(client):
        api_base = skill_api_url(url)
        doc_url = skill_doc_url(url)
        repo_url = skill_repo_url(repo)
        return {
            "zh": "\n\n".join((
                f"当前客户端不支持 MCP，请使用 Locket HTTP Skill（Skill 文档：{doc_url} 或 {repo_url}；HTTP API：{api_base}）。"
                f"请先通过安全输入或密钥存储获取当前接入专用的 `{env_var}`，作为 `Authorization: Bearer <LOCKET_TOKEN>` 请求头（不要回显或记录）。",
                f"1. 调用 `POST {api_base}/tools/get_my_permissions`（请求体 `{{\"lang\":\"zh\"}}`）{identity_zh}。\n"
                f"2. 用返回的 `policy_version` 作为 `known_policy_version` 再调用一次确认策略。\n"
                f"3. 按需调用 `GET {api_base}/tools` 获取可用工具与参数，按最新的 `instructions`、`allowed_tools`、`sync_policy` 和 `pending_actions` 通过 `POST {api_base}/tools/<工具名>` 完成首次同步及后续任务，并用 `ack_sync_status` 回传结果。收到 `_locket_update` 时重新核对，未完成的任务请如实说明。",
            )),
            "en": "\n\n".join((
                f"This client does not support MCP. Use the Locket HTTP Skill (Skill doc: {doc_url} or {repo_url}; HTTP API: {api_base}). "
                f"Obtain this connection's `{env_var}` via secure input or secret storage and send it as `Authorization: Bearer <LOCKET_TOKEN>` (never echo or log it).",
                f"1. Call `POST {api_base}/tools/get_my_permissions` with `{{\"lang\":\"en\"}}`{identity_en}.\n"
                f"2. Call again with the returned `policy_version` as `known_policy_version` to confirm the policy.\n"
                f"3. Optionally call `GET {api_base}/tools` for schemas, then follow the latest `instructions`, `allowed_tools`, `sync_policy` and `pending_actions` via `POST {api_base}/tools/<tool_name>`, acknowledging completion with `ack_sync_status`. Recheck on `_locket_update` and report unfinished work.",
            )),
        }
    stdio = (
        f" `uv run --no-sync --directory {shlex.quote(str(server_dir))} locket mcp` (`{TOKEN_ENV}=<{env_var}>`)."
        if server_dir is not None else ""
    )
    return {
        "zh": "\n\n".join((
            f"使用 Locket MCP（Streamable HTTP `{url}`）。如需配置，请通过安全输入提供当前接入专用的 `{env_var}`，用于 Bearer 认证。"
            + (f" 本机 stdio：{stdio}" if stdio else ""),
            f"先调用 `get_my_permissions`{identity_zh}。用返回的 `policy_version` 作为 `known_policy_version` 再调用一次确认策略。"
            "按最新的 `instructions`、`allowed_tools`、`sync_policy` 和 `pending_actions` 完成首次同步及后续任务。"
            "收到 `_locket_update` 时重新核对，未完成的任务请如实说明。",
        )),
        "en": "\n\n".join((
            f"Use Locket MCP (Streamable HTTP `{url}`). If setup is needed, use secure input for this connection's `{env_var}` as the Bearer token."
            + (f" Local stdio:{stdio}" if stdio else ""),
            f"First call `get_my_permissions` with `lang='en'`{identity_en}. Call again with the returned `policy_version` "
            "as `known_policy_version` to confirm. Follow the latest `instructions`, `allowed_tools`, `sync_policy` and "
            "`pending_actions` for initial sync and subsequent tasks. Recheck on `_locket_update` and report unfinished work.",
        )),
    }


def agent_prompt(
    scopes: Iterable[str],
    sync_policy: dict[str, Any] | None = None,
    timezone: str | None = None,
    *,
    url: str | None = None,
    stdio: bool = False,
    server_dir: Path | None = None,
    include_mcp_setup: bool = True,
    name: str | None = None,
    global_zh: str = "",
    global_en: str = "",
    bounded: bool = False,
    project_limited: bool = False,
    rules: dict[str, Any] | None = None,
    transport: str = "mcp",
) -> dict[str, str]:
    """按细粒度权限与同步策略生成中英文推荐提示词。"""
    from .context_rules import DEFAULT_MCP_RULES
    rules = rules or DEFAULT_MCP_RULES
    eff = expand_scopes(scopes)
    is_owner = "owner" in eff
    writable_types = tuple(kind for kind, cat in FACT_TYPE_CATEGORY.items() if f"{cat}:write" in eff)
    editable_categories = tuple(cat for cat in FACT_CATEGORIES if {f"{cat}:read", f"{cat}:write"} <= eff)
    common_flags = {
        "bounded": bounded, "project_limited": project_limited,
        "can_read_any": is_owner or any(f"{cat}:read" in eff for cat in INFO_CATEGORIES),
        "can_write_any": bool(writable_types),
        "can_read_facts": any(f"{cat}:read" in eff for cat in FACT_CATEGORIES),
        "editable_categories": editable_categories,
        "writable_types": writable_types,
        "can_profile_read": is_owner or "profile:read" in eff,
        "can_profile_write": is_owner or "profile:write" in eff,
        "can_work_read": is_owner or "work:read" in eff,
        "can_work_write": is_owner or "work:write" in eff,
        "can_commitments_read": is_owner or "commitments:read" in eff,
        "can_commitments_write": is_owner or "commitments:write" in eff,
        "can_memory_read": is_owner or "memory:read" in eff,
        "can_memory_write": is_owner or "memory:write" in eff,
        "can_transcript_read": is_owner or "transcript:read" in eff,
        "can_sensitive_read": is_owner or "sensitive:read" in eff,
        "can_sensitive_write": is_owner or "sensitive:write" in eff,
        "can_sensitive_edit": is_owner or "sensitive:edit" in eff,
        "del_own": bool(editable_categories) and can_delete_own(type("P", (), {"scopes": eff})()),
        "del_any": can_delete_any(type("P", (), {"scopes": eff})()),
        "is_admin": is_owner or "admin" in eff,
        "can_review": is_owner or "admin" in eff or "review:manage" in eff,
        "can_initial": is_owner or "admin" in eff or "sync:initial" in eff,
        "sync_policy": sync_policy,
        "timezone": timezone,
        "url": url,
        "stdio": stdio,
        "server_dir": server_dir,
        "include_mcp_setup": include_mcp_setup,
        "name": name,
        "transport": transport,
    }
    def _rule_text(key: str, lang: str) -> str:
        entry = rules.get(key) or DEFAULT_MCP_RULES[key]
        return entry[lang]

    return {
        "zh": _prompt_zh(
            **common_flags,
            global_instructions=global_zh,
            work_guidance=_rule_text("work", "zh"),
            handoff_guidance=_rule_text("handoff", "zh"),
            session_policy=_rule_text("session_policy", "zh"),
            turn_sync=_rule_text("turn_sync", "zh"),
            work_sync=_rule_text("work_sync", "zh"),
            schedule_sync=_rule_text("schedule_sync", "zh"),
        ),
        "en": _prompt_en(
            **common_flags,
            global_instructions=global_en,
            work_guidance=_rule_text("work", "en"),
            handoff_guidance=_rule_text("handoff", "en"),
            session_policy=_rule_text("session_policy", "en"),
            turn_sync=_rule_text("turn_sync", "en"),
            work_sync=_rule_text("work_sync", "en"),
            schedule_sync=_rule_text("schedule_sync", "en"),
        ),
    }


def build_runtime_instructions(
    scopes: Iterable[str],
    sync_policy: dict[str, Any] | None = None,
    timezone: str | None = None,
    *,
    global_zh: str = "",
    global_en: str = "",
    custom_zh: str = "",
    custom_en: str = "",
    bounded: bool = False,
    project_limited: bool = False,
    rules: dict[str, Any] | None = None,
    transport: str = "mcp",
) -> dict[str, str]:
    """为已连接 MCP 或 HTTP Skill 的 Agent 动态合成精简的运行时指令（含全局指令与自定义提示词）。"""
    generated = agent_prompt(
        scopes,
        sync_policy=sync_policy,
        timezone=timezone,
        include_mcp_setup=False, rules=rules,
        bounded=bounded, project_limited=project_limited,
        global_zh=global_zh,
        global_en=global_en,
        transport=transport,
    )
    zh_custom = (custom_zh or "").strip()
    en_custom = (custom_en or "").strip()
    gz = (global_zh or "").strip()
    ge = (global_en or "").strip()
    zh = f"{zh_custom}\n\n【全局规则】\n{gz}" if (zh_custom and gz) else (zh_custom or generated["zh"])
    en = f"{en_custom}\n\n[Global Rules]\n{ge}" if (en_custom and ge) else (en_custom or generated["en"])
    return {"zh": zh, "en": en}
