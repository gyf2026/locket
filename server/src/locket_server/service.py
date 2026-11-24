"""业务层。MCP、看板和记忆整理 Agent 都经过这里。

每个方法先检查调用方的权限范围,再访问存储。返回的时间都换算成用户时区。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Any

from .store import MEMORY_KINDS, TAG_TYPES, MemoryItem, Principal, Store
from .timeutil import from_iso, utcnow

MAX_MINUTES = 60 * 24 * 7
MAX_LIMIT = 100
MAX_OBSERVATION_CHARS = 4000
MAX_FORGET = 500


class PermissionDenied(Exception):
    """令牌没有所需的权限范围。"""


class InvalidInput(ValueError):
    """参数不合法。消息直接返回给调用方。"""


def parse_user_time(text: str | None, tz: tzinfo) -> datetime | None:
    """接受 ISO 8601 日期或时间。没有时区的按用户时区理解。"""
    if text is None or text == "":
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise InvalidInput(f"时间格式应为 ISO 8601,例如 2026-11-24 或 2026-11-24T15:00,收到: {text}") from None
    if len(text) == 10:  # 只有日期:当天 0 点
        dt = datetime.combine(dt.date(), time.min)
    return dt if dt.tzinfo else dt.replace(tzinfo=tz)


def _ranked(counts: dict[str, int]) -> list[dict[str, Any]]:
    return [{"name": k, "count": v} for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


class MemoryService:
    def __init__(
        self,
        store: Store,
        tz: tzinfo,
        status_fn: Callable[[], dict[str, Any]] | None = None,
        now_fn: Callable[[], datetime] = utcnow,
    ) -> None:
        self.store = store
        self.tz = tz
        self._status_fn = status_fn or (lambda: {})
        self._now = now_fn

    # ---- 辅助 ----

    @staticmethod
    def _require(p: Principal, scope: str) -> None:
        if scope not in p.scopes:
            raise PermissionDenied(f"令牌 {p.name} 没有 {scope} 权限")

    def _item(self, item: MemoryItem) -> dict[str, Any]:
        d = item.to_dict()
        d["time"] = from_iso(item.at).astimezone(self.tz).isoformat(timespec="seconds")
        if item.ended_at:
            d["ended"] = from_iso(item.ended_at).astimezone(self.tz).isoformat(timespec="seconds")
        d.pop("at", None)
        d.pop("ended_at", None)
        return d

    def _time(self, text: str | None) -> datetime | None:
        return parse_user_time(text, self.tz)

    def tz_name(self) -> str:
        return getattr(self.tz, "key", None) or str(self.tz)

    # ---- 读 ----

    def get_current_context(self, p: Principal, minutes: int = 30) -> dict[str, Any]:
        self._require(p, "read")
        if not 1 <= minutes <= MAX_MINUTES:
            raise InvalidInput(f"minutes 应在 1 到 {MAX_MINUTES} 之间")
        now = self._now()
        profile = self.store.memories(kinds=["profile"], limit=1)
        return {
            "now": now.astimezone(self.tz).isoformat(timespec="seconds"),
            "timezone": self.tz_name(),
            "minutes": minutes,
            "items": [self._item(i) for i in self.store.recent(minutes, now=now)],
            "profile": profile[0].text if profile else None,
        }

    def search_memory(
        self,
        p: Principal,
        query: str = "",
        since: str | None = None,
        until: str | None = None,
        limit: int = 10,
        kind: str | None = None,
        topic: str | None = None,
        person: str | None = None,
    ) -> list[dict[str, Any]]:
        """关键词检索,可按类型、主题、人物、时间筛选;至少提供关键词或一个筛选条件。"""
        self._require(p, "read")
        kinds = [kind] if kind else None
        if kind and kind not in (*MEMORY_KINDS, "segment"):
            raise InvalidInput(f"kind 只能是 segment 或 {'、'.join(MEMORY_KINDS)}")
        if not query.strip() and not (kind or topic or person):
            raise InvalidInput("请提供 query,或者 kind、topic、person 中的至少一个")
        limit = max(1, min(limit, MAX_LIMIT))
        found = self.store.search(query, self._time(since), self._time(until), limit, kinds, topic, person)
        return [self._item(i) for i in found]

    def list_tags(self, p: Principal, tag_type: str, since: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        self._require(p, "read")
        if tag_type not in TAG_TYPES:
            raise InvalidInput(f"标签类型只能是 {'、'.join(TAG_TYPES)}")
        rows = self.store.tag_counts(tag_type, self._time(since), max(1, min(limit, 200)))
        return [{"name": r["value"], "count": r["count"], "last": self._local_iso(r["last"])} for r in rows]

    def get_day(self, p: Principal, day: str | None = None) -> dict[str, Any]:
        """某一天(默认今天)的记录:交谈、摘要、观察,主题和人物计数,我/他人的分句数。"""
        self._require(p, "read")
        target = self._date(day)
        start = datetime.combine(target, time.min, self.tz)
        end = start + timedelta(days=1)
        mems = list(reversed(self.store.memories(kinds=["conversation", "summary", "observation"], since=start, until=end, limit=200)))
        topics: dict[str, int] = {}
        people: dict[str, int] = {}
        for m in mems:
            for name in (m.tags or {}).get("topic", []):
                topics[name] = topics.get(name, 0) + 1
            for name in (m.tags or {}).get("person", []):
                people[name] = people.get(name, 0) + 1
        return {
            "date": target.isoformat(),
            "timezone": self.tz_name(),
            "conversations": [self._item(m) for m in mems if m.kind == "conversation"],
            "summaries": [self._item(m) for m in mems if m.kind == "summary"],
            "observations": [self._item(m) for m in mems if m.kind == "observation"],
            "topics": _ranked(topics),
            "people": _ranked(people),
            "utterances": self.store.speaker_counts(start, end),
        }

    def get_conversation(self, p: Principal, memory_id: str) -> dict[str, Any]:
        """交谈或摘要记忆,以及它覆盖时间段内的原始分句(带说话人)。"""
        self._require(p, "read")
        items = self.get_items(p, [memory_id])
        if not items or items[0]["kind"] not in {"conversation", "summary"}:
            raise InvalidInput(f"没有找到交谈或摘要记忆 {memory_id}")
        raw = self.store.get_items([memory_id])[0]
        start = datetime.fromisoformat(raw.at)
        end = datetime.fromisoformat(raw.ended_at) if raw.ended_at else start
        lines = self.store.between(start, end + timedelta(seconds=1), limit=500)
        return {"memory": items[0], "transcript": [self._item(i) for i in lines if i.kind == "segment"]}

    def _date(self, text: str | None) -> date:
        if not text:
            return self._now().astimezone(self.tz).date()
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            raise InvalidInput(f"日期格式应为 2026-11-24,收到: {text}") from None

    def _local_iso(self, iso: str | None) -> str | None:
        return from_iso(iso).astimezone(self.tz).isoformat(timespec="seconds") if iso else None

    def list_between(self, p: Principal, since: str, until: str, limit: int = 100) -> list[dict[str, Any]]:
        self._require(p, "read")
        start, end = self._time(since), self._time(until)
        if start is None or end is None:
            raise InvalidInput("since 和 until 都必须提供")
        return [self._item(i) for i in self.store.between(start, end, max(1, min(limit, 200)))]

    def get_profile(self, p: Principal) -> dict[str, Any]:
        self._require(p, "read")
        system = [m for m in self.store.memories(kinds=["profile"], limit=50) if m.source_kind == "system"]
        notes = [m for m in self.store.memories(kinds=["profile"], limit=50) if m.source_kind == "agent"]
        return {
            "profile": system[0].text if system else None,
            "updated": self._item(system[0])["time"] if system else None,
            "agent_notes": [self._item(n) for n in notes],
        }

    def get_status(self, p: Principal) -> dict[str, Any]:
        self._require(p, "read")
        return self._status_fn()

    def list_sources(self, p: Principal) -> list[dict[str, Any]]:
        self._require(p, "read")
        return [
            {"name": s.name, "kind": s.kind, "items": s.items, "last": s.last_at}
            for s in self.store.list_sources()
            if s.kind != "system" or s.items
        ]

    def get_items(self, p: Principal, ids: list[str]) -> list[dict[str, Any]]:
        self._require(p, "read")
        try:
            return [self._item(i) for i in self.store.get_items(ids)]
        except ValueError as err:
            raise InvalidInput(str(err)) from None

    # ---- 写 ----

    def add_observation(
        self, p: Principal, text: str, kind: str = "observation", confidence: float | None = None
    ) -> str:
        """来源取自令牌的名称,调用方不能自报。"""
        self._require(p, "write")
        text = text.strip()
        if not text or len(text) > MAX_OBSERVATION_CHARS:
            raise InvalidInput(f"text 应为 1 到 {MAX_OBSERVATION_CHARS} 个字符")
        if kind not in {"observation", "profile"} or kind not in MEMORY_KINDS:
            raise InvalidInput("kind 只能是 observation 或 profile")
        if confidence is not None and not 0 <= confidence <= 1:
            raise InvalidInput("confidence 应在 0 到 1 之间")
        existing = {s.name: s.kind for s in self.store.list_sources()}
        if existing.get(p.name, "agent") != "agent":
            raise InvalidInput(f"名称 {p.name} 已被一个非 Agent 来源使用,请换一个令牌名称")
        source_id = self.store.ensure_source(p.name, "agent")
        mid = self.store.add_memory(source_id, kind, text, created_at=self._now(), confidence=confidence)
        return f"m:{mid}"

    def keep_audio(self, p: Principal, ids: list[str], keep: bool = True) -> dict[str, int]:
        """按转写分段 id(s:)标记对应录音保存,不受 24 小时清理影响。"""
        self._require(p, "write")
        if not ids or any(not (i.startswith("s:") and i[2:].isdigit()) for i in ids):
            raise InvalidInput("ids 应为转写分段的 id(s:<数字>),录音只和转写分段关联")
        return {"kept" if keep else "released": self.store.keep_segments([int(i[2:]) for i in ids], keep)}

    def _range(self, since: str, until: str) -> tuple[datetime, datetime]:
        start, end = self._time(since), self._time(until)
        if start is None or end is None:
            raise InvalidInput("since 和 until 都必须提供")
        if end <= start:
            raise InvalidInput("until 必须晚于 since")
        return start, end

    def preview_delete_range(self, p: Principal, since: str, until: str) -> dict[str, Any]:
        self._require(p, "read")
        start, end = self._range(since, until)
        return {
            "since": start.astimezone(self.tz).isoformat(timespec="seconds"),
            "until": end.astimezone(self.tz).isoformat(timespec="seconds"),
            "counts": self.store.count_range(start, end),
        }

    def delete_range(self, p: Principal, since: str, until: str) -> dict[str, int]:
        """不通过 MCP 暴露:只给命令行和 locket ask 在用户确认后调用。"""
        self._require(p, "write")
        start, end = self._range(since, until)
        return self.store.delete_range(start, end)

    def forget(self, p: Principal, ids: list[str]) -> dict[str, int]:
        self._require(p, "write")
        if not ids or len(ids) > MAX_FORGET:
            raise InvalidInput(f"ids 应包含 1 到 {MAX_FORGET} 个条目")
        try:
            return self.store.delete(ids)
        except ValueError as err:
            raise InvalidInput(str(err)) from None
