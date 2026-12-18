"""记忆整理 Agent:用自然语言检索记忆,删除前先列清单,用户确认后才执行。"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import input_dimensions as dims
from .llm import ChatClient, LLMError, Message, ToolCall
from .service import InvalidInput, MemoryService, PermissionDenied
from .store import Principal
from .timeutil import utcnow

MAX_STEPS = 6

SYSTEM_PROMPT = """你是 Locket 的记忆与上下文助手,帮用户查找、核对并管理自己的记录。
现在是 {now}(时区 {tz})。用户说的「今天」「昨天」「刚才」都按这个时区理解。
Locket 中有两层数据:
1. 结构化事实与项目交接(ctx_facts):包括项目目标/进展/决定/阻塞/下一步、待办/约定/承诺、偏好/人物画像/事件/备注,以及多客户端上报的事实。
   - 问项目进展、交接、阻塞或最近做到哪时,优先用 get_handoff。requirements 按明确表达时间较新者优先，按需用 next_requirement_offset 翻页；需查看项目历史每轮用户输入与进展时用 recall(mode='user_inputs')。
   - 问某个人、项目、主题的事实、决定、待办、习惯或跨设备汇报时,优先用 query_facts(遇到重名对象用 resolve_entity 确认,不要代猜;需要看上报原文或依据时用 get_evidence)。
2. 语音转写与日常记忆:设备听到的语音转写(s: 开头)、定时摘要(summary)、交谈记忆(conversation)。
   - 问某天发生了什么、核对谁说了什么或语音原文时,用 get_day、search_memory、get_conversation;保存/删除录音和旧记忆用 keep_audio、propose_delete、propose_delete_range。

规则:
- 根据问题选择已登记的 filters。inferred_ 开头的字段是模型推测，只能作为检索线索，必须核对正文。未命中可放宽推测筛选，保留用户明确指定的限制。
- 只根据工具返回的内容回答,不要编造。找不到就直说。如果工具返回 resolution=ambiguous,请列出候选向用户追问。
- 回答时尽量附上来源编号:结构化事实附 [ctx:<id>],记忆/转写附 [m:<id>] 或 [s:<id>],方便用户点开查看。
- 工具里的时间参数用 ISO 8601,可以只写日期(2026-11-24)或不带时区的本地时间(2026-11-24T15:00)。
- 用户要求删除时,先用检索工具找到对应条目,再调用 propose_delete 列出要删的 id。propose_delete 不会真正删除,用户确认后才会删。不要说「已删除」。
- 用用户提问的语言回答,简短直接。"""

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "query_facts",
            "description": "查询结构化上下文事实(项目进展、决定、阻塞、待办、约定、偏好、人物事件等),带对象消歧、状态权重和缺口提示。",
            "parameters": {
                "type": "object",
                "properties": {
                    "entity": {"type": "string", "description": "对象名称(如人名、项目名)"},
                    "entity_id": {"type": "integer", "description": "已知对象 id"},
                    "kind": {"type": "string", "enum": ["person", "project", "place", "event", "topic", "other"]},
                    "with_entities": {"type": "array", "items": {"type": "string"}, "description": "共现对象名,辅助重名消歧"},
                    "types": {"type": "array", "items": {"type": "string"}},
                    "states": {"type": "array", "items": {"type": "string"}},
                    "since": {"type": "string"},
                    "until": {"type": "string"},
                    "text": {"type": "string", "description": "关键词或语义检索词"},
                    "include_closed": {"type": "boolean", "default": False},
                    "limit": {"type": "integer", "default": 20},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "resolve_entity",
            "description": "把人名、项目名等指代词解析为系统内已确认或唯一的实体;若存在多个同名候选会返回 ambiguous。",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "kind": {"type": "string", "enum": ["person", "project", "place", "event", "topic", "other"]},
                    "with_entities": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_handoff",
            "description": "获取某个项目的交接状态面板:目标、决定、阻塞、下一步、近期进展、已完成与冲突待核对项。",
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string"},
                    "repo": {"type": "string"},
                    "entity_id": {"type": "integer"},
                    "days": {"type": "integer", "default": 14},
                    "requirement_offset": {"type": "integer", "minimum": 0},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "recall",
            "description": (
                "按自然语言查授权事实与已索引的用户输入，或按 mode='user_inputs' 分页遍历项目历史每轮用户输入与 Agent 反馈。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "查询问题；mode='user_inputs' 时可省略"},
                    "project": {"type": "string"},
                    "entity_id": {"type": "integer"},
                    "mode": {"type": "string", "enum": ["default", "user_inputs"], "default": "default"},
                    "intent": {
                        "type": "string",
                        "enum": ["auto", "decision", "progress", "failure", "preference", "conversation", "history"],
                        "default": "auto",
                    },
                    "since": {"type": "string"},
                    "until": {"type": "string"},
                    "include_closed": {"type": "boolean"},
                    "limit": {"type": "integer", "default": 5},
                    "cursor": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_evidence",
            "description": "读取某个依据 material_id 对应的原始上报正文与关联事实 id。",
            "parameters": {
                "type": "object",
                "properties": {"material_id": {"type": "integer"}},
                "required": ["material_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_memory",
            "description": "检索正文、标题、标签。query 为关键词,alternatives 为别名或同义改写。也可只按类型、主题、人物或时间筛选。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "alternatives": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
                    "since": {"type": "string", "description": "起始时间,ISO 8601"},
                    "until": {"type": "string", "description": "结束时间(不含),ISO 8601"},
                    "kind": {"type": "string", "enum": ["segment", "summary", "conversation", "observation", "profile", "activity"]},
                    "topic": {"type": "string"},
                    "person": {"type": "string"},
                    "source": {"type": "string", "description": "来源名称,见 list_sources"},
                    "limit": {"type": "integer", "default": 20},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_sources",
            "description": "列出所有记忆来源(设备、麦克风、文件、Agent、网页手记等)及记忆数、转写数。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_commitments",
            "description": "列出提取出的待办(my_todos)、对方承诺(their_commitments)、决定(decisions)和后续计划(next)及完成状态。",
            "parameters": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["open", "all", "done"], "default": "open"},
                    "category": {"type": "string", "enum": ["my_todos", "their_commitments", "decisions", "next"]},
                    "source": {"type": "string"},
                    "person": {"type": "string"},
                    "limit": {"type": "integer", "default": 30},
                },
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
            "name": "list_tags",
            "description": "列出主题(topic)或人物(person)标签及条目数。",
            "parameters": {
                "type": "object",
                "properties": {"type": {"type": "string", "enum": ["topic", "person"]}},
                "required": ["type"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_day",
            "description": "某一天(YYYY-MM-DD)的记录汇总:交谈、摘要、观察、主题、人物。",
            "parameters": {"type": "object", "properties": {"date": {"type": "string"}}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_conversation",
            "description": "读取一条交谈或摘要记忆对应的原始转写(带说话人)。",
            "parameters": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]},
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
            "description": "保存转写对应的录音原件,不受录音保留期自动删除影响。ids 为 s: 开头的转写 id。",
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
    citations: list[dict[str, Any]] = field(default_factory=list)
    # 模型调用失败时的原因;有值时 HTTP 接口按上游错误返回,CLI 和设备端仍读 answer。
    error: str | None = None


TOOL_LABELS: dict[str, str] = {
    "query_facts": "正在查询结构化事实",
    "resolve_entity": "正在解析对象",
    "get_handoff": "正在读取项目交接",
    "recall": "正在检索历史记忆与用户输入",
    "get_evidence": "正在核对原始依据",
    "search_memory": "正在检索记忆",
    "list_tags": "正在查询主题与人物标签",
    "list_sources": "正在查询记忆来源",
    "list_commitments": "正在查询待办与决定",
    "get_day": "正在读取当天记录",
    "get_conversation": "正在核对原始转写",
    "recent": "正在读取近期上下文",
    "list_between": "正在查询时间段记录",
    "get_profile": "正在读取长期画像",
    "propose_delete": "正在整理待删除清单",
    "propose_delete_range": "正在统计时间范围待删除条目",
    "keep_audio": "正在标记保留录音",
}


def _search_tools():
    # Plugins can register fields after module import. Do not mutate shared definitions.
    targets = {"query_facts": ("fact",), "search_memory": ("segment", "memory")}
    tools = []
    for tool in TOOLS:
        function = tool["function"]
        if function["name"] in targets:
            parameters = function["parameters"]
            properties = {**parameters["properties"], "filters": dims.tool_schema(*targets[function["name"]])}
            function = {**function, "parameters": {**parameters, "properties": properties}}
        tools.append({**tool, "function": function})
    return tools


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
        self._seen: dict[str, dict[str, Any]] = {}

    def _system(self) -> Message:
        now = self._now().astimezone(self.service.tz)
        return {"role": "system", "content": SYSTEM_PROMPT.format(now=f"{now:%Y-%m-%d %H:%M}", tz=self.service.tz_name())}

    def ask(self, question: str) -> AgentResult:
        self._pending = []
        self._pending_range = None
        self._seen = {}
        turn: list[Message] = [{"role": "user", "content": question}]
        for _ in range(self.max_steps):
            try:
                reply = self.chat.chat([self._system(), *self.history, *turn], tools=_search_tools())
            except LLMError as err:
                return AgentResult(f"模型调用失败:{err}", error=str(err))
            if not reply.tool_calls:
                answer = (reply.content or "").strip()
                self.history += [turn[0], {"role": "assistant", "content": answer}]
                return AgentResult(answer, self._pending, self._pending_range, self._citations(answer))
            turn.append(_assistant_message(reply.content, reply.tool_calls))
            turn += [self._run_tool(c) for c in reply.tool_calls]
        return AgentResult(
            "超过了工具调用步数上限,没有得到答案。请换个问法。",
            self._pending,
            self._pending_range,
            self._citations(""),
        )

    def ask_stream(self, question: str) -> Iterator[dict[str, Any]]:
        self._pending = []
        self._pending_range = None
        self._seen = {}
        turn: list[Message] = [{"role": "user", "content": question}]
        stream_fn = getattr(self.chat, "chat_stream", None)
        for _ in range(self.max_steps):
            try:
                if callable(stream_fn):
                    reply = None
                    streamed_any = False
                    for kind, payload in stream_fn([self._system(), *self.history, *turn], tools=_search_tools()):
                        if kind == "delta" and isinstance(payload, str) and payload:
                            streamed_any = True
                            yield {"type": "delta", "text": payload}
                        elif kind == "reply":
                            reply = payload
                    if reply is None:
                        raise LLMError("模型流式响应意外中断")
                else:
                    reply = self.chat.chat([self._system(), *self.history, *turn], tools=_search_tools())
                    streamed_any = False
            except LLMError as err:
                yield {"type": "error", "message": f"模型调用失败:{err}"}
                return
            if not reply.tool_calls:
                answer = (reply.content or "").strip()
                if not streamed_any and answer:
                    yield {"type": "delta", "text": answer}
                self.history += [turn[0], {"role": "assistant", "content": answer}]
                yield {
                    "type": "done",
                    "answer": answer,
                    "citations": self._citations(answer),
                    "pending_delete": self._pending,
                    "pending_range": self._pending_range,
                }
                return
            turn.append(_assistant_message(reply.content, reply.tool_calls))
            for call in reply.tool_calls:
                yield {"type": "step", "tool": call.name, "label": TOOL_LABELS.get(call.name, f"正在执行 {call.name}")}
                turn.append(self._run_tool(call))
        msg = "超过了工具调用步数上限,没有得到答案。请换个问法。"
        yield {"type": "delta", "text": msg}
        yield {
            "type": "done",
            "answer": msg,
            "citations": self._citations(""),
            "pending_delete": self._pending,
            "pending_range": self._pending_range,
        }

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
        except (InvalidInput, PermissionDenied, TypeError, ValueError, KeyError) as err:
            result = {"error": str(err)}
        self._record_seen(call.name, result)
        return {"role": "tool", "tool_call_id": call.id, "content": json.dumps(result, ensure_ascii=False)}

    def _record_seen(self, tool_name: str, result: Any) -> None:
        if not isinstance(result, dict):
            return
        if tool_name == "query_facts" and isinstance(result.get("hits"), list):
            for h in result["hits"]:
                if isinstance(h, dict) and h.get("id"):
                    self._add_fact_citation(h)
        if tool_name == "get_handoff":
            for key in ("goal", "decisions", "blockers", "next", "recent_progress", "completed", "disputed"):
                if isinstance(result.get(key), list):
                    for h in result[key]:
                        if isinstance(h, dict) and h.get("id"):
                            self._add_fact_citation(h)
        candidates: list[dict[str, Any]] = []
        if isinstance(result.get("items"), list):
            if tool_name == "list_commitments":
                for entry in result["items"]:
                    if isinstance(entry, dict) and entry.get("memory_id"):
                        candidates.append({
                            "id": entry["memory_id"],
                            "kind": entry.get("memory_kind") or "summary",
                            "title": entry.get("memory_title") or (entry.get("text") or "")[:40],
                            "time": entry.get("time"),
                            "source": entry.get("source"),
                        })
            else:
                candidates.extend(i for i in result["items"] if isinstance(i, dict) and i.get("id"))
        if isinstance(result.get("memories"), list):
            candidates.extend(i for i in result["memories"] if isinstance(i, dict) and i.get("id"))
        if isinstance(result.get("memory"), dict) and result["memory"].get("id"):
            candidates.append(result["memory"])
        for item in candidates:
            item_id = str(item["id"])
            if item_id not in self._seen:
                self._seen[item_id] = {
                    "id": item_id,
                    "kind": item.get("kind") or "",
                    "title": item.get("title") or (item.get("body") or item.get("text") or "").strip().splitlines()[0][:50] if (item.get("title") or item.get("body") or item.get("text")) else "",
                    "time": item.get("time"),
                    "source": item.get("source"),
                }

    def _add_fact_citation(self, hit: dict[str, Any]) -> None:
        cid = f"ctx:{hit['id']}"
        if cid in self._seen:
            return
        ents = [e.get("name", "") for e in (hit.get("entities") or []) if isinstance(e, dict) and e.get("name")]
        self._seen[cid] = {
            "id": cid,
            "kind": f"fact:{hit.get('type') or ''}",
            "title": (hit.get("statement") or "")[:50],
            "time": hit.get("event_at"),
            "source": ", ".join(ents) or hit.get("origin") or "",
        }

    def _citations(self, answer: str) -> list[dict[str, Any]]:
        mentioned: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for mid in re.findall(r"\b(?:m|s|ctx):\d+\b", answer or ""):
            if mid in self._seen and mid not in seen_ids:
                seen_ids.add(mid)
                mentioned.append(self._seen[mid])
        if mentioned:
            return mentioned[:8]
        non_segments = [c for c in self._seen.values() if c.get("kind") != "segment"]
        fallback = non_segments or list(self._seen.values())
        return fallback[:5]

    def _dispatch(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        p, svc = self.principal, self.service
        if name == "query_facts":
            return svc.context.query_facts(
                p,
                entity=str(args.get("entity") or ""),
                entity_id=int(args["entity_id"]) if args.get("entity_id") is not None else None,
                kind=str(args.get("kind") or ""),
                with_entities=args.get("with_entities"),
                filters=args.get("filters"),
                types=args.get("types"),
                states=args.get("states"),
                since=args.get("since"),
                until=args.get("until"),
                text=str(args.get("text") or ""),
                include_closed=bool(args.get("include_closed", False)),
                limit=int(args.get("limit", 20)),
            )
        if name == "resolve_entity":
            return svc.context.resolve_entity(
                p,
                str(args.get("name") or ""),
                kind=str(args.get("kind") or ""),
                with_entities=args.get("with_entities"),
            )
        if name == "get_handoff":
            return svc.context.get_handoff(
                p,
                project=str(args.get("project") or ""),
                repo=str(args.get("repo") or ""),
                entity_id=int(args["entity_id"]) if args.get("entity_id") is not None else None,
                days=int(args.get("days", 14)),
                requirement_offset=int(args.get("requirement_offset", 0)),
            )
        if name == "recall":
            from .context.retrieval import recall as retrieve

            return retrieve(
                svc,
                p,
                query=str(args.get("query") or ""),
                project=str(args.get("project") or ""),
                entity_id=int(args["entity_id"]) if args.get("entity_id") is not None else 0,
                intent=str(args.get("intent") or "auto"),
                since=str(args.get("since") or ""),
                until=str(args.get("until") or ""),
                include_closed=args.get("include_closed"),
                limit=int(args.get("limit", 5)),
                cursor=str(args.get("cursor") or ""),
                mode=str(args.get("mode") or "default"),
            )
        if name == "get_evidence":
            return svc.context.get_evidence(p, material_id=int(args["material_id"]))
        if name == "search_memory":
            return {"items": svc.search_memory(p, str(args.get("query", "")), args.get("since"), args.get("until"),
                                               int(args.get("limit", 20)), args.get("kind"), args.get("topic"),
                                               args.get("person"), args.get("alternatives"), args.get("source"),
                                               filters=args.get("filters"))}
        if name == "list_tags":
            return {"tags": svc.list_tags(p, str(args.get("type", "topic")))}
        if name == "list_sources":
            return {"sources": svc.list_memory_sources(p)}
        if name == "list_commitments":
            return svc.list_commitments(
                p,
                category=args.get("category"),
                status=str(args.get("status") or "open"),
                source=args.get("source"),
                person=args.get("person"),
                limit=int(args.get("limit", 30)),
            )
        if name == "get_day":
            return svc.get_day(p, args.get("date"))
        if name == "get_conversation":
            return svc.get_conversation(p, str(args.get("id", "")))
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
