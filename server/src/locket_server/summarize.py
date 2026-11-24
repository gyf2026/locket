"""把新增的转写分段整理成摘要;每天从前一天的摘要提炼长期画像。

未配置 LLM 时整个模块不工作,转写仍可检索。LLM 失败时进度不前进,下一轮重试。
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta, tzinfo

from .llm import ChatClient, LLMError
from .store import MemoryItem, Segment, Store
from .timeutil import from_iso

log = logging.getLogger(__name__)

SYSTEM_SOURCE = "locket"
SUMMARY_JOB = "summarize"
PROFILE_JOB = "profile"

SUMMARY_PROMPT = (
    "你是用户的私人记忆整理助手。下面是用户随身设备在一段时间内听到的语音转写,"
    "每行前面是本地时间和来源。转写可能有识别错误。\n"
    "请用 1 到 3 句话总结这段时间发生了什么:在做什么、和谁、做了什么决定、有哪些待办和时间点。"
    "使用转写中的主要语言。只写有依据的内容,不要编造;没有实质内容时只回复「无」。"
)

PROFILE_PROMPT = (
    "你是用户的私人记忆整理助手。根据已有的用户画像和新的摘要与观察,输出更新后的长期画像。\n"
    "按要点列出:身份与工作、正在进行的项目、重要的人、偏好与习惯、近期目标与约定。"
    "不超过 15 条,每条一行,以「- 」开头。只保留有依据的信息,过时的信息删去。"
    "使用材料中的主要语言。只输出画像本身。"
)

EMPTY_REPLIES = {"", "无", "无。", "none", "n/a"}


class Summarizer:
    def __init__(
        self,
        store: Store,
        chat: ChatClient | None,
        tz: tzinfo,
        gap: timedelta = timedelta(minutes=15),
        settle: timedelta = timedelta(minutes=2),
        max_chars: int = 6000,
    ) -> None:
        self.store = store
        self.chat = chat
        self.tz = tz
        self.gap = gap  # 间隔超过这个时长的分段分成两件事
        self.settle = settle  # 最后一段距今不足这个时长,视为对话还在进行,下轮再总结
        self.max_chars = max_chars

    def tick(self, now: datetime) -> dict[str, int | None]:
        return {"summaries": self.run_summary(now), "profiles": self.run_profile(now)}

    # ---- 摘要 ----

    def run_summary(self, now: datetime) -> int | None:
        """返回新写入的摘要条数;未配置 LLM 或调用失败时返回 None。"""
        if self.chat is None:
            return None
        job = self.store.get_job(SUMMARY_JOB)
        cursor = int(job.cursor) if job and job.cursor else 0
        segments = self.store.segments_after(cursor)
        written = 0
        for window in self._windows(segments, now):
            text = self._ask(SUMMARY_PROMPT, self._format_segments(window))
            if text is None:
                return None if written == 0 else written
            if text:
                self._save_summary(window, text)
                written += 1
            self.store.set_job(SUMMARY_JOB, now, str(window[-1].id))
        return written

    def _windows(self, segments: list[Segment], now: datetime) -> list[list[Segment]]:
        windows: list[list[Segment]] = []
        current: list[Segment] = []
        size = 0
        for s in segments:
            starts_new = current and (
                from_iso(s.started_at) - from_iso(current[-1].ended_at) > self.gap or size + len(s.text) > self.max_chars
            )
            if starts_new:
                windows.append(current)
                current, size = [], 0
            current.append(s)
            size += len(s.text) + 20
        if current and now - from_iso(current[-1].ended_at) >= self.settle:
            windows.append(current)
        return windows

    def _format_segments(self, window: list[Segment]) -> str:
        return "\n".join(f"[{self._local(s.started_at):%H:%M} {s.source}] {s.text}" for s in window)

    def _save_summary(self, window: list[Segment], text: str) -> None:
        source_id = self.store.ensure_source(SYSTEM_SOURCE, "system")
        self.store.add_memory(
            source_id,
            "summary",
            text,
            covers_from=from_iso(window[0].started_at),
            covers_to=from_iso(window[-1].ended_at),
        )

    # ---- 画像 ----

    def run_profile(self, now: datetime, day: date | None = None) -> int | None:
        """day 为空时处理前一天,每天只做一次;指定 day 时手动处理那一天(到当前为止)。"""
        if self.chat is None:
            return None
        manual = day is not None
        target = day or (now.astimezone(self.tz).date() - timedelta(days=1))
        job = self.store.get_job(PROFILE_JOB)
        if not manual and job and job.cursor and job.cursor >= target.isoformat():
            return 0
        start = datetime.combine(target, time.min, self.tz)
        end = min(start + timedelta(days=1), now)
        material = self.store.memories(kinds=["summary", "observation"], since=start, until=end, limit=200)
        if not material:
            self._mark_profile(now, target, manual)
            return 0
        text = self._ask(PROFILE_PROMPT, self._profile_input(material, target))
        if text is None:
            return None
        if text:
            source_id = self.store.ensure_source(SYSTEM_SOURCE, "system")
            self.store.add_memory(source_id, "profile", text, covers_from=start, covers_to=end)
        self._mark_profile(now, target, manual)
        return 1 if text else 0

    def _mark_profile(self, now: datetime, target: date, manual: bool) -> None:
        if not manual:
            self.store.set_job(PROFILE_JOB, now, target.isoformat())

    def _profile_input(self, material: list[MemoryItem], target: date) -> str:
        previous = self.store.memories(kinds=["profile"], limit=1)
        old = previous[0].text if previous else "(还没有画像)"
        lines = [
            f"[{self._local(m.at):%H:%M} {'摘要' if m.kind == 'summary' else '观察:' + m.source}] {m.text}"
            for m in reversed(material)
        ]
        return f"## 已有画像\n{old}\n\n## {target.isoformat()} 的摘要与观察\n" + "\n".join(lines)

    # ---- 公共 ----

    def _ask(self, system: str, content: str) -> str | None:
        assert self.chat is not None
        try:
            reply = self.chat.chat([{"role": "system", "content": system}, {"role": "user", "content": content}])
        except LLMError as err:
            log.warning("LLM 调用失败,下一轮重试: %s", err)
            return None
        text = (reply.content or "").strip()
        return "" if text.lower() in EMPTY_REPLIES else text

    def _local(self, iso: str) -> datetime:
        return from_iso(iso).astimezone(self.tz)

