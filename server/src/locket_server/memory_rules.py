"""User-editable model guidance. Output formats are defined by the organizer."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx

RULES_PATH = Path(__file__).with_name("memory_rules.json")
RULES_URL = "https://raw.githubusercontent.com/gyf2026/locket-memory/main/server/src/locket_server/memory_rules.json"
DEFAULT_MEMORY_RULES: dict[str, str] = json.loads(RULES_PATH.read_text(encoding="utf-8"))
MAX_RULE_CHARS = 12_000


def rules_digest(rules: dict[str, str]) -> str:
    payload = json.dumps({str(k): str(v) for k, v in sorted(rules.items())}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def rule_overrides(values: object) -> dict[str, str]:
    if not isinstance(values, dict) or values.keys() - DEFAULT_MEMORY_RULES.keys():
        raise ValueError("无效的记忆整理规则")
    if any(not isinstance(text, str) or not text.strip() or len(text) > MAX_RULE_CHARS for text in values.values()):
        raise ValueError(f"每条规则应为 1 到 {MAX_RULE_CHARS} 个字符")
    return {key: text.strip() for key, text in values.items()}


def fetch_repository_rules(*, mirror: str = "", repo: str = "gyf2026/locket-memory") -> dict[str, str]:
    clean_repo = (repo or "").strip().strip("/") or "gyf2026/locket-memory"
    url = RULES_URL if clean_repo == "gyf2026/locket-memory" else (
        f"https://raw.githubusercontent.com/{clean_repo}/main/server/src/locket_server/memory_rules.json"
    )
    if (mirror or "").strip():
        from .mirrors import resolve_github_urls
        candidates = resolve_github_urls(url, mirror) or [url]
    else:
        candidates = [url]
    content = bytearray()
    last_err: Exception | None = None
    for candidate in candidates:
        try:
            content = bytearray()
            with httpx.stream("GET", candidate, timeout=5, headers={"Cache-Control": "no-cache"}) as response:
                response.raise_for_status()
                for chunk in response.iter_bytes():
                    content.extend(chunk)
                    if len(content) > 256_000:
                        raise ValueError("仓库规则文件过大")
            last_err = None
            break
        except (ValueError, httpx.HTTPError) as err:
            last_err = err
    if last_err is not None:
        raise last_err
    rules = rule_overrides(json.loads(content))
    if rules.keys() != DEFAULT_MEMORY_RULES.keys():
        raise ValueError("仓库规则与当前版本不兼容")
    return rules
