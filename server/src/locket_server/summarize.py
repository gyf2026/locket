"""把新增的转写分段整理成摘要;每天从前一天的摘要提炼长期画像。

未配置 LLM 时整个模块不工作,转写仍可检索。LLM 失败时进度不前进,下一轮重试。
"""

from __future__ import annotations

import json
import logging
import re
import threading
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Any

from .llm import ChatClient, LLMError
from .store import MemoryItem, Segment, Store
from .timeutil import from_iso

log = logging.getLogger(__name__)

SYSTEM_SOURCE = "locket"
SUMMARY_JOB = "summarize"
PROFILE_JOB = "profile"

SUMMARY_PROMPT = """你是用户的私人记忆整理助手。下面是用户随身设备在一段时间内听到的语音转写,
每行开头是本地时间和说话人:「我」是用户本人,「他人」是其他人;没有标注时显示设备名。转写可能有识别错误,按上下文理解。

{task}

只输出一个 JSON 对象,不要其他文字:
{schema}

要求:
- 使用转写中的主要语言。只写有依据的内容,不要编造;没有的字段给空列表。
- topics 是 1 到 3 个简短的主题词。已有主题:{topics}。意思相同时必须沿用已有主题的写法。
- people 是提到的人名或称呼(如「老王」),不要写「我」「他人」。keywords 是 3 到 6 个便于检索的关键词。
- 没有实质内容(只有寒暄、噪声、无意义片段)时输出 {{"skip": true}}。"""

SUMMARY_TASK = "用 1 到 3 句话总结这段时间用户在做什么、想了什么、有哪些待办和时间点。"
SUMMARY_SCHEMA = (
    '{"title": "不超过 15 字的标题", "summary": "1 到 3 句", "my_todos": [], '
    '"topics": [], "people": [], "keywords": []}'
)
CONVERSATION_TASK = (
    "这是用户和其他人的一场交谈或会议。总结交谈的主要内容,分清用户本人和其他人各自说了什么、"
    "做出了什么决定、用户答应要做什么、对方答应要做什么。"
)
CONVERSATION_SCHEMA = (
    '{"title": "不超过 15 字的标题", "summary": "2 到 4 句,说明谁提出了什么", "decisions": [], '
    '"my_todos": ["用户本人要做的事"], "their_commitments": ["对方答应做的事"], '
    '"topics": [], "people": [], "keywords": []}'
)
CONVERSATION_MIN_OTHER_CHARS = 15
DETAIL_FIELDS = ("decisions", "my_todos", "their_commitments")
ACTIVITY_FIELDS = ("where", "next")  # 活动的位置和下一步(需求 22)
DETAIL_LABELS = {"decisions": "决定", "my_todos": "我的待办", "their_commitments": "对方答应", "where": "位置", "next": "下一步"}
DETAIL_LABELS_EN = {
    "decisions": "Decisions", "my_todos": "My to-dos", "their_commitments": "They promised", "where": "Where", "next": "Next",
}  # fmt: skip

PROFILE_PROMPT = (
    "你是用户的私人记忆整理助手。根据已有的用户画像和新的摘要与观察,输出更新后的长期画像。\n"
    "按要点列出:身份与工作、正在进行的项目、重要的人、偏好与习惯、近期目标与约定。"
    "不超过 15 条,每条一行,以「- 」开头。只保留有依据的信息,过时的信息删去。"
    "使用材料中的主要语言。只输出画像本身。"
    "标注「已更正」的条目是用户或 Agent 改正过的内容,以它为准,覆盖已有画像中与它矛盾的说法。"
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
        self.lock = threading.Lock()  # 定时整理和「立即整理」不同时调用模型

    def tick(self, now: datetime) -> dict[str, int | None | bool]:
        """定时任务。正在手动整理时本轮跳过。"""
        if not self.lock.acquire(blocking=False):
            return {"summaries": None, "profiles": None, "busy": True}
        try:
            return {"summaries": self.run_summary(now), "profiles": self.run_profile(now)}
        finally:
            self.lock.release()

    def organize_now(self, now: datetime) -> dict[str, int | None]:
        """立即整理:最后一段也不再等对话结束;再用今天的记忆更新画像。"""
        with self.lock:
            summaries = self.run_summary(now, settle=timedelta(0))
            profile = self.run_profile(now, day=now.astimezone(self.tz).date()) if summaries is not None else None
            return {"summaries": summaries, "profile": profile}

    def pending(self) -> int:
        """还没整理的转写句数。"""
        job = self.store.get_job(SUMMARY_JOB)
        return len(self.store.segments_after(int(job.cursor) if job and job.cursor else 0))

    # ---- 摘要 ----

    def run_summary(self, now: datetime, settle: timedelta | None = None) -> int | None:
        """返回新写入的摘要条数;未配置 LLM 或调用失败时返回 None。settle 覆盖「等对话结束」的时长。"""
        if self.chat is None:
            return None
        job = self.store.get_job(SUMMARY_JOB)
        cursor = int(job.cursor) if job and job.cursor else 0
        segments = self.store.segments_after(cursor)
        written = 0
        for window in self._windows(segments, now, self.settle if settle is None else settle):
            is_conversation = _is_conversation(window)
            text = self._ask(self._summary_prompt(is_conversation), self._format_segments(window))
            if text is None:
                return None if written == 0 else written
            if text and self._save_summary(window, text, is_conversation):
                written += 1
            self.store.set_job(SUMMARY_JOB, now, str(window[-1].id))
        return written

    def _windows(self, segments: list[Segment], now: datetime, settle: timedelta) -> list[list[Segment]]:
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
        if current and now - from_iso(current[-1].ended_at) >= settle:
            windows.append(current)
        return windows

    def _summary_prompt(self, is_conversation: bool) -> str:
        topics = [t["value"] for t in self.store.tag_counts("topic", limit=30)]
        return SUMMARY_PROMPT.format(
            task=CONVERSATION_TASK if is_conversation else SUMMARY_TASK,
            schema=CONVERSATION_SCHEMA if is_conversation else SUMMARY_SCHEMA,
            topics="、".join(topics) if topics else "(暂无)",
        )

    def _format_segments(self, window: list[Segment]) -> str:
        return "\n".join(f"[{self._local(s.started_at):%H:%M} {_speaker_label(s)}] {s.text}" for s in window)

    def _save_summary(self, window: list[Segment], reply: str, is_conversation: bool) -> bool:
        """返回是否写入。模型没有按 JSON 回复时,把原文当作摘要保存,不带标签。"""
        data = parse_json_object(reply)
        if data is None:
            data = {"summary": reply}
        if data.get("skip") or not str(data.get("summary", "")).strip():
            return False
        details = {k: _str_list(data.get(k)) for k in DETAIL_FIELDS if _str_list(data.get(k))}
        source_id = self.store.ensure_source(SYSTEM_SOURCE, "system")
        self.store.add_memory(
            source_id,
            "conversation" if is_conversation else "summary",
            render_text(str(data["summary"]).strip(), details),
            covers_from=from_iso(window[0].started_at),
            covers_to=from_iso(window[-1].ended_at),
            title=str(data.get("title") or "").strip()[:60] or None,
            details=details or None,
            tags={k: _str_list(data.get(k + "s" if k != "person" else "people")) for k in ("topic", "person", "keyword")},
        )
        return True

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
        kinds = ["summary", "conversation", "observation", "activity"]
        material = self.store.memories(kinds=kinds, since=start, until=end, limit=200)
        corrections = self.store.edited_between(start, end, kinds)
        if not material and not corrections:
            self._mark_profile(now, target, manual)
            return 0
        text = self._ask(PROFILE_PROMPT, self._profile_input(material, corrections, target))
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

    def _profile_input(self, material: list[MemoryItem], corrections: list[tuple[MemoryItem, str]], target: date) -> str:
        previous = self.store.memories(kinds=["profile"], limit=1)
        old = previous[0].text if previous else "(还没有画像)"
        fixed = {m.id: reason for m, reason in corrections}
        items = list(reversed(material)) + [m for m, _ in corrections if m.id not in {x.id for x in material}]
        lines = [self._material_line(m, fixed, target) for m in items]
        return f"## 已有画像\n{old}\n\n## {target.isoformat()} 的摘要与观察\n" + "\n".join(lines)

    def _material_line(self, m: MemoryItem, fixed: dict[str, str], target: date) -> str:
        label = MATERIAL_LABELS.get(m.kind) or ("活动:" if m.kind == "activity" else "观察:") + m.source
        mark = ""
        if m.id in fixed:
            mark = f"(已更正,{m.edited_by}" + (f":{fixed[m.id]}" if fixed[m.id] else "") + ")"
        at = self._local(m.at)
        when = f"{at:%H:%M}" if at.date() == target else f"{at:%Y-%m-%d %H:%M}"  # 更正的旧记忆带上日期
        return f"[{when} {label}]{mark} {m.text}"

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


MATERIAL_LABELS = {"summary": "摘要", "conversation": "交谈"}


def _speaker_label(s: Segment) -> str:
    kind, _, label = (s.speaker_label or "").partition(":")
    if kind == "speaker":
        return f"说话人{label}"
    if kind == "person":
        return label
    return {"me": "我", "other": "他人"}.get(s.speaker or "", s.source)


def _is_conversation(window: list[Segment]) -> bool:
    if sum(len(s.text) for s in window if s.speaker == "other") >= CONVERSATION_MIN_OTHER_CHARS:
        return True
    numbered = {s.speaker_label for s in window if (s.speaker_label or "").startswith("speaker:")}
    return len(numbered) >= 2


def _str_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(v).strip() for v in value if str(v).strip()]


def parse_json_object(text: str) -> dict[str, object] | None:
    """从模型回复中取出 JSON 对象,容忍代码块和前后多余文字。"""
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    candidate = fenced.group(1) if fenced else text
    start, end = candidate.find("{"), candidate.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(candidate[start : end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _is_chinese(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


Details = dict[str, Any]  # 字段值是字符串列表;活动的 where 是一个字符串


def detail_lines(details: Details, chinese: bool, fields: tuple[str, ...] = DETAIL_FIELDS) -> list[str]:
    labels, colon, sep = (DETAIL_LABELS, ":", ";") if chinese else (DETAIL_LABELS_EN, ": ", "; ")
    out = []
    for key in fields:
        value = details.get(key)
        if value:
            out.append(f"{labels[key]}{colon}" + (value if isinstance(value, str) else sep.join(value)))
    return out


def render_text(summary: str, details: Details, fields: tuple[str, ...] = DETAIL_FIELDS) -> str:
    """可读的记忆正文。决定和待办(活动的位置和下一步)也写进正文,这样关键词检索能找到。"""
    return "\n".join([summary, *detail_lines(details, _is_chinese(summary), fields)])


def split_body(text: str, details: Details | None, fields: tuple[str, ...] = DETAIL_FIELDS) -> str:
    """render_text 的逆操作:去掉正文末尾的详情行,得到可以修改的正文。"""
    for chinese in (True, False):
        suffix = "\n".join(detail_lines(details or {}, chinese, fields))
        if suffix and text.endswith("\n" + suffix):
            return text[: -len(suffix) - 1]
    return text
