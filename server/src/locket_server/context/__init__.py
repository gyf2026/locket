"""跨 Agent 上下文层:材料 → 事实 → 依据,外加实体与对象解析。设计见 docs/MCP_CONTEXT_DESIGN.zh-CN.md。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .service import ContextService, NotFound

__all__ = ["ContextService", "NotFound"]


def __getattr__(name: str) -> Any:
    if name in ("ContextService", "NotFound"):
        from . import service

        return getattr(service, name)
    raise AttributeError(name)
