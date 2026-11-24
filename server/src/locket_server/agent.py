"""记忆整理 Agent:用自然语言检索记忆,删除前先列清单,用户确认后才执行。"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .llm import ChatClient, LLMError, Message, ToolCall
from .service import InvalidInput, MemoryService, PermissionDenied
from .store import Principal
from .timeutil import utcnow

MAX_STEPS = 6

SYSTEM_PROMPT = """你是 Locket 的记忆整理助手,帮用户查找和管理自己的记忆。
现在是 {now}(时区 {tz})。用户说的「今天」「昨天」「刚才」都按这个时区理解。
记忆包括:设备听到的语音转写(kind=segment)、定时摘要(summary)、Agent 写入的观察(observation)和长期画像(profile)。
每条记忆有 id(s: 开头是转写,m: 开头是其他记忆)、时间和来源。

规则:
- 只根据工具返回的内容回答,不要编造。找不到就直说。回答时提到时间和来源。
- 工具里的时间参数用 ISO 8601,可以只写日期(2026-11-24)或不带时区的本地时间(2026-11-24T15:00)。
- 用户要求删除时,先用检索工具找到对应条目,再调用 propose_delete 列出要删的 id。
  propose_delete 不会真正删除,用户确认后才会删。不要说「已删除」。
- 用户要求删除一整段时间(如「昨天下午的内容」)时,调用 propose_delete_range,同样等用户确认。
- 用户要求保存某段录音时,先找到对应的转写(s: 开头的 id),再调用 keep_audio。
- 用用户提问的语言回答,简短直接。"""

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_memory",
            "description": "按关键词检索记忆,结果按时间从新到旧。关键词至少一个字,多个词用空格分开表示都要出现。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "since": {"type": "string", "description": "起始时间,ISO 8601"},
                    "until": {"type": "string", "description": "结束时间(不含),ISO 8601"},
                    "limit": {"type": "integer", "default": 20},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "recent",
            "description": "取最近若干分钟内的全部记忆,按时间从旧到新。",
            "parameters": {
                "type": "object",
                "properties": {"minutes": {"type": "integer", "default": 30}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_between",
            "description": "列出某个时间段内的全部记忆,适合「今天上午」「昨天开会时」这类问题。",
            "parameters": {
                "type": "object",
                "properties": {"since": {"type": "string"}, "until": {"type": "string"}},
                "required": ["since", "until"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_profile",
            "description": "读取用户的长期画像。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "keep_audio",
            "description": "保存转写对应的录音原件,不受 24 小时自动删除影响。ids 为 s: 开头的转写 id。",
            "parameters": {
                "type": "object",
                "properties": {"ids": {"type": "array", "items": {"type": "string"}}},
                "required": ["ids"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_delete_range",
            "description": "准备删除一个时间段内的全部记忆和录音,返回数量,交给用户确认。不会立即删除。",
            "parameters": {
                "type": "object",
                "properties": {"since": {"type": "string"}, "until": {"type": "string"}},
                "required": ["since", "until"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_delete",
            "description": "列出准备删除的记忆 id,交给用户确认。不会立即删除。",
            "parameters": {
                "type": "object",
                "properties": {"ids": {"type": "array", "items": {"type": "string"}}},
                "required": ["ids"],
            },
        },
    },
]


@dataclass
class AgentResult:
    answer: str
    pending_delete: list[dict[str, Any]] = field(default_factory=list)
    pending_range: dict[str, Any] | None = None


class MemoryAgent:
    def __init__(
        self,
        service: MemoryService,
        principal: Principal,
        chat: ChatClient,
        now_fn: Callable[[], datetime] = utcnow,
        max_steps: int = MAX_STEPS,
    ) -> None:
        self.service = service
        self.principal = principal
        self.chat = chat
        self._now = now_fn
        self.max_steps = max_steps
        self.history: list[Message] = []
        self._pending: list[dict[str, Any]] = []
        self._pending_range: dict[str, Any] | None = None

    def _system(self) -> Message:
        now = self._now().astimezone(self.service.tz)
        return {"role": "system", "content": SYSTEM_PROMPT.format(now=f"{now:%Y-%m-%d %H:%M}", tz=self.service.tz_name())}

    def ask(self, question: str) -> AgentResult:
        self._pending = []
        self._pending_range = None
        turn: list[Message] = [{"role": "user", "content": question}]
        for _ in range(self.max_steps):
            try:
                reply = self.chat.chat([self._system(), *self.history, *turn], tools=TOOLS)
            except LLMError as err:
                return AgentResult(f"模型调用失败:{err}")
            if not reply.tool_calls:
                answer = (reply.content or "").strip()
                self.history += [turn[0], {"role": "assistant", "content": answer}]
                return AgentResult(answer, self._pending, self._pending_range)
            turn.append(_assistant_message(reply.content, reply.tool_calls))
            turn += [self._run_tool(c) for c in reply.tool_calls]
        return AgentResult("超过了工具调用步数上限,没有得到答案。请换个问法。", self._pending, self._pending_range)

    def confirm_delete(self, items: list[dict[str, Any]]) -> dict[str, int]:
        counts = self.service.forget(self.principal, [i["id"] for i in items])
        self._pending = []
        return counts

    def confirm_delete_range(self, pending: dict[str, Any]) -> dict[str, int]:
        counts = self.service.delete_range(self.principal, pending["since"], pending["until"])
        self._pending_range = None
        return counts

    def _run_tool(self, call: ToolCall) -> Message:
        try:
            result = self._dispatch(call.name, call.arguments)
        except (InvalidInput, PermissionDenied, TypeError) as err:
            result = {"error": str(err)}
        return {"role": "tool", "tool_call_id": call.id, "content": json.dumps(result, ensure_ascii=False)}

    def _dispatch(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        p, svc = self.principal, self.service
        if name == "search_memory":
            return {"items": svc.search_memory(p, str(args.get("query", "")), args.get("since"), args.get("until"),
                                               int(args.get("limit", 20)))}  # fmt: skip
        if name == "recent":
            return svc.get_current_context(p, int(args.get("minutes", 30)))
        if name == "list_between":
            return {"items": svc.list_between(p, str(args.get("since", "")), str(args.get("until", "")))}
        if name == "get_profile":
            return svc.get_profile(p)
        if name == "propose_delete":
            return self._propose(args.get("ids") or [])
        if name == "propose_delete_range":
            self._pending_range = svc.preview_delete_range(p, str(args.get("since", "")), str(args.get("until", "")))
            return {**self._pending_range, "note": "已列出,等待用户确认。还没有删除。"}
        if name == "keep_audio":
            return svc.keep_audio(p, [str(i) for i in args.get("ids") or []])
        return {"error": f"未知的工具: {name}"}

    def _propose(self, ids: list[Any]) -> dict[str, Any]:
        valid = [str(i) for i in ids if isinstance(i, str) and _looks_like_id(i)]
        items = self.service.get_items(self.principal, valid) if valid else []
        found = {i["id"] for i in self._pending}
        self._pending += [i for i in items if i["id"] not in found]
        if not items:
            return {"error": "没有找到这些 id 对应的记忆", "pending": len(self._pending)}
        return {"pending": len(self._pending), "note": "已列出,等待用户确认。还没有删除。"}


def _looks_like_id(text: str) -> bool:
    prefix, _, num = text.partition(":")
    return prefix in {"s", "m"} and num.isdigit()


def _assistant_message(content: str | None, calls: list[ToolCall]) -> Message:
    return {
        "role": "assistant",
        "content": content or "",
        "tool_calls": [
            {
                "id": c.id,
                "type": "function",
                "function": {"name": c.name, "arguments": json.dumps(c.arguments, ensure_ascii=False)},
            }
            for c in calls
        ],
    }
