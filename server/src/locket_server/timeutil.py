"""时间工具。数据库里一律存 UTC 的 ISO 8601 字符串,格式固定,可以直接按字符串比较。"""

from __future__ import annotations

from datetime import UTC, datetime, tzinfo


def utcnow() -> datetime:
    return datetime.now(UTC)


def tz_name(tz: tzinfo) -> str:
    """时区名:优先 IANA 名称,只有偏移时用偏移表示。"""
    return getattr(tz, "key", None) or str(tz)


def to_user_iso(dt: datetime, tz: tzinfo) -> str:
    """按用户时区输出带偏移的 ISO 8601(秒精度)。响应里的时间统一走这里(需求 28.5)。"""
    return dt.astimezone(tz).isoformat(timespec="seconds")


def to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("时间必须带时区")
    return dt.astimezone(UTC).isoformat(timespec="milliseconds")


def from_iso(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC)


def file_stamp(dt: datetime) -> str:
    """用于文件名的 UTC 时间,不含冒号,Windows 上也合法。"""
    return dt.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
