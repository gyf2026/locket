"""User-editable context material organization guidance.

Default prompts live in ``context_rules.json``; users may override individual
rule entries through the admin endpoints (WP2). The organizer consumes these
rules as the base system prompt. Output JSON formats are defined by the
organizer itself.
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx

RULES_PATH = Path(__file__).with_name("context_rules.json")
RULES_URL = "https://raw.githubusercontent.com/gyf2026/locket/main/server/src/locket_server/context_rules.json"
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


def fetch_repository_rules() -> dict[str, str]:
    with httpx.stream("GET", RULES_URL, timeout=5, headers={"Cache-Control": "no-cache"}) as response:
        response.raise_for_status()
        content = bytearray()
        for chunk in response.iter_bytes():
            content.extend(chunk)
            if len(content) > 256_000:
                raise ValueError("仓库规则文件过大")
    rules = rule_overrides(json.loads(content))
    if rules.keys() != DEFAULT_CONTEXT_RULES.keys():
        raise ValueError("仓库规则与当前版本不兼容")
    return rules
