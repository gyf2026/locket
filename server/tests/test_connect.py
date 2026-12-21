"""一键接入:各客户端的安装链接、命令和配置都带上令牌和所选地址,格式符合各家文档(需求 17.4、25.3 到 25.5)。"""

import base64
import json
import shlex
import tomllib
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import pytest

import yaml

from locket_server.connect import (
    CLIENTS,
    LEGACY_CLIENTS,
    LOCAL_CLIENTS,
    ONLINE_CLIENTS,
    READ_TOOLS,
    SKILL_ONLY_CLIENTS,
    agent_prompt,
    client_setups,
    client_supports,
    connection_prompt,
    mcp_url,
    skill_api_url,
    skill_doc_url,
    skill_repo_url,
    token_env_name,
)
from locket_server.permissions import allowed_mcp_tools
from locket_server.store import Principal

TOKEN = "lk_test-Token_123"
URL = "http://127.0.0.1:8765/mcp"
REMOTE = "https://mac.tailnet.ts.net:8443/mcp"
SERVER_DIR = Path("/opt/my locket/server")


def setups(url: str = URL, stdio: bool = True) -> dict[str, dict[str, str]]:
    return client_setups(TOKEN, url, SERVER_DIR, stdio=stdio)


def http_entry(url: str = URL) -> dict[str, object]:
    return {"url": url, "headers": {"Authorization": f"Bearer {TOKEN}"}}


def test_every_client_has_a_setup() -> None:
    expected = {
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
    }
    all_setups = setups()
    assert set(all_setups) == set(CLIENTS) == expected
    assert ONLINE_CLIENTS == ("muse", "today", "other", "skill-agent")
    assert LEGACY_CLIENTS == ("xiaodou", "doubao-work")
    assert SKILL_ONLY_CLIENTS == frozenset({"skill-agent", "xiaodou"})
    assert set(LOCAL_CLIENTS).isdisjoint(set(ONLINE_CLIENTS))
    assert set(LOCAL_CLIENTS).isdisjoint(set(LEGACY_CLIENTS))
    assert set(LOCAL_CLIENTS) | set(ONLINE_CLIENTS) | set(LEGACY_CLIENTS) == set(CLIENTS)
    assert json.loads(all_setups["antigravity"]["json"]) == {
        "mcpServers": {"locket": {"serverUrl": URL, "headers": {"Authorization": f"Bearer {TOKEN}"}}}
    }
    assert "~/.gemini/config/mcp_config.json" in all_setups["antigravity"]["path"]
    for cid in ("workbuddy", "doubao-work", "muse", "today"):
        kind = "streamableHttp" if cid == "workbuddy" else "http"
        assert json.loads(all_setups[cid]["json"]) == {"mcpServers": {"locket": {"type": kind, **http_entry()}}}
        assert all_setups[cid]["auth_header"] == f"Bearer {TOKEN}"
        assert "stdio" in all_setups[cid] and "stdio_command" in all_setups[cid] and "stdio_env" in all_setups[cid]
    for cid in ("skill-agent", "xiaodou"):
        entry = all_setups[cid]
        assert entry["transport"] == "skill"
        assert entry["api_base"] == skill_api_url(URL)
        assert entry["skill_url"] == skill_doc_url(URL)
        assert entry["skill_repo_url"] == skill_repo_url()
        assert entry["auth_header"] == f"Bearer {TOKEN}"
        assert "json" not in entry and "stdio" not in entry
    assert mcp_url("http://127.0.0.1:8765") == URL and mcp_url("https://x.ts.net/") == "https://x.ts.net/mcp"
    skill_conn = connection_prompt(["work:read"], None, url=skill_api_url(REMOTE), name="xd", client="skill-agent")
    assert skill_doc_url(REMOTE) in skill_conn["zh"] and skill_api_url(REMOTE) in skill_conn["zh"]
    assert "get_my_permissions" in skill_conn["zh"] and "known_policy_version" in skill_conn["en"]
    skill_runtime = agent_prompt(["work:write"], transport="skill")
    assert "skills/locket-http" in skill_runtime["zh"] and "skills/locket-http" in skill_runtime["en"]


def test_kiro_link_and_json() -> None:
    s = setups()["kiro"]
    link = urlparse(s["link"])
    assert (link.scheme, link.netloc, link.path) == ("https", "kiro.dev", "/launch/mcp/add")
    q = parse_qs(link.query)
    assert q["name"] == ["locket"]
    config = json.loads(q["config"][0])
    assert config == {**http_entry(), "disabled": False, "autoApprove": list(READ_TOOLS)}
    assert json.loads(s["json"]) == {"mcpServers": {"locket": config}}
    assert "~/.kiro/settings/mcp.json" in s["path"] and r"%USERPROFILE%\.kiro\settings\mcp.json" in s["path"]


def test_cursor_link() -> None:
    s = setups()["cursor"]
    link = s["link"]
    assert link.startswith("cursor://anysphere.cursor-deeplink/mcp/install?name=locket&config=")
    encoded = unquote(link.split("config=", 1)[1])
    assert json.loads(base64.b64decode(encoded)) == http_entry()
    assert json.loads(s["json"]) == {"mcpServers": {"locket": http_entry()}}
    assert "~/.cursor/mcp.json" in s["path"]


def test_vscode_link() -> None:
    s = setups()["vscode"]
    link = s["link"]
    assert link.startswith("vscode:mcp/install?")
    assert json.loads(unquote(link.split("?", 1)[1])) == {"name": "locket", "type": "http", **http_entry()}
    assert json.loads(s["json"]) == {"servers": {"locket": {"type": "http", **http_entry()}}}
    assert s["path"] == ".vscode/mcp.json"


def test_claude_code_command() -> None:
    s = setups(REMOTE)["claude-code"]
    args = shlex.split(s["command"])
    assert args == ["claude", "mcp", "add", "--scope", "user", "--transport", "http", "locket", REMOTE,
                    "--header", f"Authorization: Bearer {TOKEN}"]  # fmt: skip
    assert json.loads(s["json"]) == {"mcpServers": {"locket": {"type": "http", **http_entry(REMOTE)}}}
    assert "~/.claude.json" in s["path"]


def test_codex_local_uses_stdio() -> None:
    s = setups()["codex"]
    args = shlex.split(s["command"])
    assert args == ["codex", "mcp", "add", "locket", "--env", f"LOCKET_TOKEN={TOKEN}", "--",
                    "uv", "run", "--no-sync", "--directory", str(SERVER_DIR), "locket", "mcp"]  # fmt: skip
    parsed = tomllib.loads(s["toml"])
    assert parsed == {"mcp_servers": {"locket": {
        "command": "uv",
        "args": ["run", "--no-sync", "--directory", str(SERVER_DIR), "locket", "mcp"],
        "env": {"LOCKET_TOKEN": TOKEN},
    }}}
    assert "~/.codex/config.toml" in s["path"]


def test_codex_remote_uses_url_and_env_var() -> None:
    s = setups(REMOTE, stdio=False)["codex"]
    assert shlex.split(s["command"]) == ["codex", "mcp", "add", "locket", "--url", REMOTE, "--bearer-token-env-var", "LOCKET_TOKEN"]
    assert s["env_posix"] == f"export LOCKET_TOKEN={TOKEN}" and s["env_windows"] == f"setx LOCKET_TOKEN {TOKEN}"
    parsed = tomllib.loads(s["toml"])
    assert parsed == {"mcp_servers": {"locket": {"url": REMOTE, "http_headers": {"Authorization": f"Bearer {TOKEN}"}}}}
    assert "~/.codex/config.toml" in s["path"] and r"%USERPROFILE%\.codex\config.toml" in s["path"]


def test_other_gives_http_and_stdio_only_when_local() -> None:
    s = setups()
    assert json.loads(s["other"]["json"]) == {"mcpServers": {"locket": {"type": "http", **http_entry()}}}
    stdio = json.loads(s["other"]["stdio"])["mcpServers"]["locket"]
    assert stdio["command"] == "uv" and stdio["env"] == {"LOCKET_TOKEN": TOKEN}
    assert s["other"]["auth_header"] == f"Bearer {TOKEN}"
    assert "uv run --no-sync --directory" in s["other"]["stdio_command"]
    assert s["other"]["stdio_env"] == f"LOCKET_TOKEN={TOKEN}"
    remote = setups(REMOTE, stdio=False)["other"]
    assert "stdio" not in remote and "stdio_command" not in remote and "stdio_env" not in remote  # 远程和容器里没有本机 stdio


def test_dedicated_client_setups_match_schemas() -> None:
    s = setups(REMOTE, stdio=False)
    assert json.loads(s["windsurf"]["json"]) == {
        "mcpServers": {"locket": {"serverUrl": REMOTE, "headers": {"Authorization": f"Bearer {TOKEN}"}}}
    }
    assert "~/.codeium/windsurf/mcp_config.json" in s["windsurf"]["path"]

    assert json.loads(s["gemini-cli"]["json"]) == {
        "mcpServers": {"locket": {"httpUrl": REMOTE, "headers": {"Authorization": f"Bearer {TOKEN}"}}}
    }
    assert "~/.gemini/settings.json" in s["gemini-cli"]["path"]
    assert shlex.split(s["gemini-cli"]["command"]) == [
        "gemini", "mcp", "add", "--scope", "user", "--transport", "http", "locket", REMOTE,
        "--header", f"Authorization: Bearer {TOKEN}",
    ]  # fmt: skip

    assert json.loads(s["trae"]["json"]) == {"mcpServers": {"locket": http_entry(REMOTE)}}
    assert "user mcp.json" in s["trae"]["path"]
    assert json.loads(s["openclaw"]["json"]) == {
        "mcp": {"servers": {"locket": {"url": REMOTE, "transport": "streamable-http", **http_entry(REMOTE)}}}
    }
    assert json.loads(s["cherry-studio"]["json"]) == {"mcpServers": {"locket": {"type": "streamableHttp", **http_entry(REMOTE)}}}

    assert json.loads(s["claude-desktop"]["json"]) == {"mcpServers": {"locket": {
        "command": "npx",
        "args": ["-y", "mcp-remote", REMOTE, "--header", f"Authorization: Bearer {TOKEN}"],
    }}}
    assert "claude_desktop_config.json" in s["claude-desktop"]["path"]
    local_cd = setups(URL, stdio=True)["claude-desktop"]
    assert json.loads(local_cd["json"])["mcpServers"]["locket"]["command"] == "uv"

    dsh = yaml.safe_load(s["deepseek-harness"]["yaml"])
    assert isinstance(dsh, list) and len(dsh) == 1
    dsh_entry = dsh[0]["insert"][0]
    assert dsh_entry["id"] == "mcp-locket"
    assert dsh_entry["name"] == "@deepseek-ai/dsh-mcp-client"
    assert dsh_entry["config"]["serverName"] == "locket"
    assert dsh_entry["config"]["transport"] == "streamable-http"
    assert dsh_entry["config"]["url"] == REMOTE
    assert "cordis.patch.yml" in s["deepseek-harness"]["path"]

    hermes = yaml.safe_load(s["hermes"]["yaml"])
    assert hermes["mcp_servers"]["locket"] == {"url": REMOTE, "headers": {"Authorization": f"Bearer {TOKEN}"}}
    assert shlex.split(s["hermes"]["command"]) == [
        "hermes", "mcp", "add", "locket", "--url", REMOTE, "--header", f"Authorization: Bearer {TOKEN}",
    ]
    assert "~/.hermes/config.yaml" in s["hermes"]["path"]

    for cid in CLIENTS:
        assert s[cid]["auth_header"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize(
    ("client", "url", "ok"),
    [("kiro", URL, True), ("kiro", "http://localhost:8765/mcp", True), ("kiro", REMOTE, True),
     ("kiro", "http://192.168.1.5:8765/mcp", False), ("cursor", "http://192.168.1.5:8765/mcp", True)],
)  # fmt: skip
def test_kiro_needs_https_except_localhost(client: str, url: str, ok: bool) -> None:
    assert client_supports(client, url)[0] is ok


def test_prompt_follows_scopes() -> None:
    read = agent_prompt(["read"])
    assert set(read) == {"zh", "en"}
    assert "query_facts" in read["en"] and "report" not in read["en"] and "delete_fact" not in read["en"]
    assert "只读" in read["zh"]
    rw = agent_prompt(["read", "write"])
    assert "report" in rw["en"] and "update_fact" in rw["en"] and "delete_fact" not in rw["en"]
    assert "Never log secrets" in rw["en"]
    assert "report_kind='conversation'" in rw["en"] and "session_title" in rw["en"]
    assert "report_kind='conversation'" in rw["zh"] and "session_title" in rw["zh"]
    full = agent_prompt(["read", "write", "delete", "admin"])
    assert "delete_fact" in full["en"] and "confirm_fact" in full["en"] and "pause_listening" in full["en"]
    assert "skills/locket" in full["en"] and "skills/locket" in full["zh"]
    write_only = agent_prompt(["write"])
    assert "query_facts" not in write_only["en"] and "report" in write_only["en"]
    sens = agent_prompt(["read", "write", "sensitive:read", "sensitive:write", "sensitive:edit"])
    assert "sensitive:read" in sens["en"] and "sensitive:write" in sens["en"] and "sensitive:edit" in sens["en"]


@pytest.mark.parametrize(("scopes", "expected"), [
    (["transcript:read"], {"search_transcript"}),
    (["transcript:write"], set()),
    (["work:write", "delete:own"], {"report"}),
    (["memory:read", "work:write", "admin", "delete:any"], {"query_facts", "report"}),
    (["memory:read", "transcript:read", "work:write", "admin", "delete:any"], {"query_facts", "search_transcript", "report"}),
    (["work:read", "work:write", "admin", "delete:any"], {"query_facts", "report", "update_fact", "confirm_fact", "delete_fact"}),
])
def test_prompt_and_discovery_match_callable_fact_tools(scopes: list[str], expected: set[str]) -> None:
    tools = {"search_transcript", "query_facts", "report", "update_fact", "confirm_fact", "delete_fact"}
    prompts = agent_prompt(scopes, sync_policy={"sync_scheduled": True})
    for prompt in prompts.values():
        assert {tool for tool in tools if f"`{tool}`" in prompt} == expected
        assert "`report(text=...)`" not in prompt
    assert set(allowed_mcp_tools(Principal("example", frozenset(scopes)))) & tools == expected


def test_prompt_loads_context_only_when_the_task_needs_it() -> None:
    work = agent_prompt(["work:read"])
    memory = agent_prompt(["memory:read"])
    transcript = agent_prompt(["transcript:read"])
    for lang in ("zh", "en"):
        assert "get_handoff" in work[lang]
        assert "query_facts" in work[lang]
        assert "search_transcript" not in work[lang]
        assert "search_transcript" not in memory[lang]
        assert "search_transcript" in transcript[lang]
        assert "get_handoff" not in memory[lang]
    assert "继续" in work["zh"] and "resuming" in work["en"]


def test_prompt_includes_mcp_info_without_token() -> None:
    local = agent_prompt(["work:read"], url=URL, stdio=True, server_dir=SERVER_DIR)
    for text in (local["zh"], local["en"]):
        assert "locket" in text
        assert URL in text
        assert "Authorization: Bearer <LOCKET_TOKEN>" in text
        assert "LOCKET_TOKEN" in text
        assert "uv run --no-sync --directory" in text
        assert "lk_" not in text
    assert "安全输入" in local["zh"] and "直接输入令牌" in local["zh"]
    assert "secure input" in local["en"] and "enter/paste the token directly" in local["en"]

    remote = agent_prompt(["work:read"], url=REMOTE, stdio=False)
    assert REMOTE in remote["zh"] and REMOTE in remote["en"]
    assert "uv run --no-sync --directory" not in remote["zh"] and "uv run --no-sync --directory" not in remote["en"]

    bare = agent_prompt(["read"])
    assert "locket" in bare["zh"] and "LOCKET_TOKEN" in bare["en"]
    assert "安全输入" in bare["zh"] and "secure input" in bare["en"]


def test_per_connection_token_env_isolates_multiple_clients() -> None:
    assert token_env_name() == "LOCKET_TOKEN"
    assert token_env_name("codex-Mac") == "LOCKET_TOKEN_CODEX_MAC"
    assert token_env_name("antigravity.win") == "LOCKET_TOKEN_ANTIGRAVITY_WIN"

    named_setups = client_setups(TOKEN, REMOTE, SERVER_DIR, stdio=False, name="codex-Mac")
    codex = named_setups["codex"]
    assert codex["token_env"] == "LOCKET_TOKEN_CODEX_MAC"
    assert shlex.split(codex["command"]) == [
        "codex", "mcp", "add", "locket", "--url", REMOTE, "--bearer-token-env-var", "LOCKET_TOKEN_CODEX_MAC",
    ]
    assert codex["env_posix"] == f"export LOCKET_TOKEN_CODEX_MAC={TOKEN}"
    assert codex["env_windows"] == f"setx LOCKET_TOKEN_CODEX_MAC {TOKEN}"

    prompt = agent_prompt(["work:read"], url=REMOTE, stdio=False, name="codex-Mac")
    for text in (prompt["zh"], prompt["en"]):
        assert "LOCKET_TOKEN_CODEX_MAC" in text
        assert "codex-Mac" in text
        assert "get_my_permissions" in text
    assert "切勿复用通用的 `LOCKET_TOKEN`" in prompt["zh"]
    assert "do NOT reuse a shared `LOCKET_TOKEN`" in prompt["en"]
