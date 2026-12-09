"""统一的列表分页(需求 28.4):`limit` 默认 20、上限 100,响应带 `has_more` 和 `next_offset`。

约定:调用方多取一条(`limit + 1`)来判断是否还有下一页,这里负责切页并给出下一页的起点。
"""

from __future__ import annotations

from typing import Any

DEFAULT_LIMIT = 20
MAX_PAGE_LIMIT = 100


def clamp_limit(limit: int, default: int = DEFAULT_LIMIT, maximum: int = MAX_PAGE_LIMIT) -> int:
    """把请求里的 limit 收进 [1, maximum];不是整数时用默认值。"""
    try:
        value = int(limit)
    except (TypeError, ValueError):
        return default
    return max(1, min(value, maximum))


def clamp_offset(offset: int) -> int:
    try:
        value = int(offset)
    except (TypeError, ValueError):
        return 0
    return max(0, value)


def page(rows: list[Any], limit: int, offset: int) -> dict[str, Any]:
    """调用方传入 `limit + 1` 条,这里切页。"""
    has_more = len(rows) > limit
    items = rows[:limit]
    return {
        "items": items,
        "has_more": has_more,
        "next_offset": offset + len(items) if has_more else None,
        "offset": offset,
    }


def with_next_offset(res: dict[str, Any], offset: int) -> dict[str, Any]:
    """给已经有 items / has_more 的响应补 next_offset,保留原有字段。"""
    out = dict(res)
    items = out.get("items") or []
    has_more = bool(out.get("has_more"))
    out["has_more"] = has_more
    out["next_offset"] = offset + len(items) if has_more else None
    return out
