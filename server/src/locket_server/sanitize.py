"""服务端写入前敏感信息兜底脱敏：拦截密钥、令牌、URL 凭证、私钥及超长代码块。"""

from __future__ import annotations

import re
from typing import Any

_PEM_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.MULTILINE,
)
_BEARER_RE = re.compile(
    r"(?i)\b((?:Authorization\s*:\s*)?Bearer\s+)([A-Za-z0-9._~+/=-]{12,})",
)
_KNOWN_SECRET_RE = re.compile(
    r"\b(?:lk_[A-Za-z0-9_-]{8,}|sk-[A-Za-z0-9_-]{12,}|gh[po]_[A-Za-z0-9]{12,}|github_pat_[A-Za-z0-9_]{16,}|AIza[0-9A-Za-z_-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})\b"
)
_URL_CRED_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)([^/\s:@]+:[^/\s@]+)@")
_KV_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|api_key|apikey|secret_key|access_token|refresh_token)\s*([:=])\s*(['\"]?)([^\s'\";,]{8,})\3"
)
_CODE_BLOCK_RE = re.compile(r"```[\s\S]*?```")
_MAX_CODE_BLOCK_CHARS = 600


def sanitize_text(text: str) -> tuple[str, list[str]]:
    """对单段文本进行敏感信息检测与脱敏，返回 (脱敏文本, 告警列表)。"""
    if not text:
        return text, []
    out = text
    warnings: list[str] = []

    def _add_warn(msg: str) -> None:
        if msg not in warnings:
            warnings.append(msg)

    if _PEM_RE.search(out):
        out = _PEM_RE.sub("[REDACTED_PRIVATE_KEY]", out)
        _add_warn("检测到私钥片段，已自动脱敏")

    if _BEARER_RE.search(out):
        out = _BEARER_RE.sub(r"\1[REDACTED]", out)
        _add_warn("检测到 Bearer 令牌，已自动脱敏")

    if _KNOWN_SECRET_RE.search(out):
        out = _KNOWN_SECRET_RE.sub("[REDACTED_SECRET]", out)
        _add_warn("检测到密钥或访问令牌前缀，已自动脱敏")

    if _URL_CRED_RE.search(out):
        out = _URL_CRED_RE.sub(r"\1[REDACTED]@", out)
        _add_warn("检测到 URL 内嵌账号密码，已自动脱敏")

    if _KV_SECRET_RE.search(out):
        out = _KV_SECRET_RE.sub(r"\1\2[REDACTED]", out)
        _add_warn("检测到显式密码或密钥赋值，已自动脱敏")

    def _shrink_code(m: re.Match[str]) -> str:
        block = m.group(0)
        if len(block) > _MAX_CODE_BLOCK_CHARS:
            _add_warn("检测到超长代码块，已自动截断脱敏（请只上报摘要而非源码）")
            return "[REDACTED_CODE_BLOCK]"
        return block

    out = _CODE_BLOCK_RE.sub(_shrink_code, out)
    return out, warnings


def sanitize_list(items: list[str] | None) -> tuple[list[str] | None, list[str]]:
    """对字符串列表逐项脱敏并汇总去重告警。"""
    if items is None:
        return None, []
    cleaned: list[str] = []
    warnings: list[str] = []
    for item in items:
        c, w = sanitize_text(str(item))
        cleaned.append(c)
        for msg in w:
            if msg not in warnings:
                warnings.append(msg)
    return cleaned, warnings


def sanitize_decisions(decisions: list[Any] | None) -> tuple[list[Any] | None, list[str]]:
    """对 decisions（字符串或 {key, text, supersedes} 字典）进行敏感信息脱敏。"""
    if decisions is None:
        return None, []
    cleaned: list[Any] = []
    warnings: list[str] = []

    def _collect(w: list[str]) -> None:
        for msg in w:
            if msg not in warnings:
                warnings.append(msg)

    for item in decisions:
        if isinstance(item, str):
            c, w = sanitize_text(item)
            _collect(w)
            cleaned.append(c)
        elif isinstance(item, dict):
            next_item = dict(item)
            if next_item.get("text") is not None:
                c, w = sanitize_text(str(next_item["text"]))
                _collect(w)
                next_item["text"] = c
            if next_item.get("supersedes"):
                s, w = sanitize_text(str(next_item["supersedes"]))
                _collect(w)
                next_item["supersedes"] = s
            cleaned.append(next_item)
        else:
            cleaned.append(item)
    return cleaned, warnings
