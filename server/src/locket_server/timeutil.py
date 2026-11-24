"""时间工具。数据库里一律存 UTC 的 ISO 8601 字符串,格式固定,可以直接按字符串比较。"""

from __future__ import annotations

from datetime import UTC, datetime


def utcnow() -> datetime:
    return datetime.now(UTC)


def to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("时间必须带时区")
    return dt.astimezone(UTC).isoformat(timespec="milliseconds")


def from_iso(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC)


def file_stamp(dt: datetime) -> str:
    """用于文件名的 UTC 时间,不含冒号,Windows 上也合法。"""
    return dt.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
