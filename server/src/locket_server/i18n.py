"""命令行输出的语言:中文或英文。

顺序:环境变量 LOCKET_LANG(zh 或 en)> 系统语言(LANG、LC_ALL、LC_MESSAGES,或 Windows 的区域设置)。
系统语言是中文时用中文,其他一律英文。只用于面向人的提示文字,不影响日志、转写和记忆内容。
"""

from __future__ import annotations

import locale
import os


def _lang_impl() -> str:
    explicit = os.environ.get("LOCKET_LANG", "").strip().lower()
    if explicit in {"zh", "en"}:
        return explicit
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(var, "")
        if value:
            return "zh" if value.lower().startswith("zh") else "en"
    try:
        name = locale.getlocale()[0] or ""
    except ValueError:
        name = ""
    return "zh" if name.lower().startswith(("zh", "chinese")) else "en"


def lang() -> str:
    return _lang_impl()


def tr(zh: str, en: str) -> str:
    """按当前语言二选一。"""
    from . import i18n  # 通过模块属性调用,测试可以替换 lang

    return zh if i18n.lang() == "zh" else en
