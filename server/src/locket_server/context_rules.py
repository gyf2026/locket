"""User-editable context material organization guidance.

Default prompts live in ``context_rules.json``; users may override individual
rule entries through the admin endpoints (WP2). The organizer consumes these
rules as the base system prompt. Output JSON formats are defined by the
organizer itself.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import httpx

RULES_PATH = Path(__file__).with_name("context_rules.json")
RULES_URL = "https://raw.githubusercontent.com/gyf2026/locket-memory/main/server/src/locket_server/context_rules.json"
DEFAULT_CONTEXT_RULES: dict[str, str] = json.loads(RULES_PATH.read_text(encoding="utf-8"))
MAX_RULE_CHARS = 20_000

# 提示词基座使用的规则键:其余规则作为附加指引追加。
BASE_RULE_KEY = "fact_extraction"


def rule_overrides(values: object) -> dict[str, str]:
    """校验用户覆盖的规则(只允许覆盖已存在的键)。"""
    if not isinstance(values, dict) or values.keys() - DEFAULT_CONTEXT_RULES.keys():
        raise ValueError("无效的上下文整理规则")
    if any(not isinstance(text, str) or not text.strip() or len(text) > MAX_RULE_CHARS for text in values.values()):
        raise ValueError(f"每条规则应为 1 到 {MAX_RULE_CHARS} 个字符")
    return {key: text.strip() for key, text in values.items()}


def merged_rules(overrides: dict[str, str] | None = None) -> dict[str, str]:
    """默认规则 + 用户覆盖;返回完整规则集合。"""
    merged = dict(DEFAULT_CONTEXT_RULES)
    if overrides:
        merged.update(rule_overrides(overrides))
    return merged


def _download(url: str) -> object:
    with httpx.stream("GET", url, timeout=5, headers={"Cache-Control": "no-cache"}) as response:
        response.raise_for_status()
        content = bytearray()
        for chunk in response.iter_bytes():
            content.extend(chunk)
            if len(content) > 256_000:
                raise ValueError("仓库规则文件过大")
    return json.loads(content)


def _download_with_mirror(url: str, mirror: str = "") -> object:
    if not (mirror or "").strip():
        return _download(url)
    from .mirrors import resolve_github_urls
    candidates = resolve_github_urls(url, mirror) or [url]
    last_err: Exception | None = None
    for candidate in candidates:
        try:
            return _download(candidate)
        except (ValueError, httpx.HTTPError) as err:
            last_err = err
    if last_err is not None:
        raise last_err
    return _download(url)


def rules_digest(rules: dict[str, str]) -> str:
    payload = json.dumps({str(k): str(v) for k, v in sorted(rules.items())}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _repo_rules_url(filename: str, repo: str = "gyf2026/locket-memory") -> str:
    clean_repo = (repo or "").strip().strip("/") or "gyf2026/locket-memory"
    if clean_repo == "gyf2026/locket-memory":
        return RULES_URL.replace("context_rules.json", filename)
    return f"https://raw.githubusercontent.com/{clean_repo}/main/server/src/locket_server/{filename}"


def fetch_repository_rules(*, mirror: str = "", repo: str = "gyf2026/locket-memory") -> dict[str, str]:
    rules = rule_overrides(_download_with_mirror(_repo_rules_url("context_rules.json", repo), mirror))
    rules.setdefault("project_guidance", DEFAULT_CONTEXT_RULES["project_guidance"])
    if rules.keys() != DEFAULT_CONTEXT_RULES.keys():
        raise ValueError("仓库规则与当前版本不兼容")
    return rules


REQUIRED_MCP_TEXT_KEYS = ("guidance", "project", "handoff", "work")
OPTIONAL_MCP_TEXT_KEYS = (
    "mcp_init",
    "session_policy",
    "turn_sync",
    "work_sync",
    "schedule_sync",
    "schedule_action",
)
ALL_MCP_TEXT_KEYS = REQUIRED_MCP_TEXT_KEYS + OPTIONAL_MCP_TEXT_KEYS
_DEFAULT_MCP_CACHE: dict[str, object] | None = None


def mcp_rules(value, *, defaults=None):
    allowed = {"schema", "topic_aliases", *ALL_MCP_TEXT_KEYS}
    required = {"schema", "topic_aliases", *REQUIRED_MCP_TEXT_KEYS}
    if (not isinstance(value, dict) or not required <= set(value) or not set(value) <= allowed
            or type(value["schema"]) is not int or value["schema"] != 1):
        raise ValueError("不兼容的 MCP 规则")
    aliases = value["topic_aliases"]
    canonical = ("requirement", "failure", "verification")
    if (not isinstance(aliases, dict) or len(aliases) > 32 or any(
            not re.fullmatch("[a-z][a-z0-9_-]{0,39}", k) or k in canonical or v not in canonical
            for k, v in aliases.items())):
        raise ValueError("MCP 主题别名无效")
    for key in ALL_MCP_TEXT_KEYS:
        if key not in value:
            continue
        pair = value[key]
        if (not isinstance(pair, dict) or set(pair) != {"zh", "en"}
                or any(not isinstance(v, str) or not v.strip() or len(v) > 4000 for v in pair.values())):
            raise ValueError("MCP 规则缺失或过长")
    fallback = _DEFAULT_MCP_CACHE if defaults is None else defaults
    merged = dict(value)
    if fallback is not None:
        for key in OPTIONAL_MCP_TEXT_KEYS:
            if key not in merged and key in fallback:
                merged[key] = fallback[key]
    version = hashlib.sha256(json.dumps(merged, sort_keys=True).encode()).hexdigest()[:16]
    return merged, version


DEFAULT_MCP_RULES, DEFAULT_MCP_VERSION = mcp_rules(json.loads(
    RULES_PATH.with_name("mcp_rules.json").read_text(encoding="utf-8")), defaults={})
if not set(ALL_MCP_TEXT_KEYS) <= set(DEFAULT_MCP_RULES):
    raise ValueError("内置 mcp_rules.json 缺少必需模板键")
_DEFAULT_MCP_CACHE = DEFAULT_MCP_RULES


def fetch_mcp_rules(*, mirror: str = "", repo: str = "gyf2026/locket-memory"):
    return mcp_rules(_download_with_mirror(_repo_rules_url("mcp_rules.json", repo), mirror))


def current_mcp_rules(store):
    rows = store._query("SELECT value FROM app_kv WHERE key='mcp_rules'")
    if rows:
        try:
            return mcp_rules(json.loads(rows[0][0]))
        except ValueError:
            pass
    return DEFAULT_MCP_RULES, DEFAULT_MCP_VERSION
