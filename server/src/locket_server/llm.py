"""OpenAI 兼容的 chat 客户端。本地(Ollama、LM Studio)和云端用同一套代码。"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx

from .config import Config, check_consent, is_local_url

Message = dict[str, Any]


class LLMError(Exception):
    """调用模型失败。消息里不含密钥和请求内容。"""


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ChatReply:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)


class ChatClient(Protocol):
    def chat(self, messages: list[Message], tools: list[dict[str, Any]] | None = None) -> ChatReply: ...

    def describe(self) -> str: ...


class OpenAICompatClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | Callable[[], str | None] | None = None,
        client: httpx.Client | None = None,
        timeout_s: float = 120.0,
        context_window: int = 0, output_tokens: int = 0,
    ) -> None:
        self.context_window = context_window
        self.output_tokens = output_tokens
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._api_key = api_key
        self._client = client or httpx.Client(timeout=timeout_s)

    def _headers(self) -> dict[str, str]:
        key = self._api_key() if callable(self._api_key) else self._api_key
        return {"Authorization": f"Bearer {key}"} if key else {}

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        try:
            resp = self._client.request(method, self.base_url + path, headers=self._headers(), json=body)
        except httpx.HTTPError as err:
            raise LLMError(f"无法连接 {urlparse(self.base_url).hostname}: {type(err).__name__}") from None
        if resp.status_code >= 400:
            raise LLMError(f"{method} {path} 返回 HTTP {resp.status_code}: {resp.text[:200]}")
        try:
            return resp.json()
        except ValueError:
            raise LLMError(f"{method} {path} 返回的不是 JSON") from None

    def chat(self, messages: list[Message], tools: list[dict[str, Any]] | None = None) -> ChatReply:
        body: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": 0.2}
        if tools:
            body["tools"] = tools
        data = self._request("POST", "/chat/completions", body)
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            raise LLMError("模型返回格式不符合 OpenAI chat completions") from None
        return ChatReply(message.get("content"), [_tool_call(c) for c in message.get("tool_calls") or []])

    def chat_stream(
        self, messages: list[Message], tools: list[dict[str, Any]] | None = None,
    ) -> Iterator[tuple[str, Any]]:
        """流式调用 /chat/completions。依次产出 ('delta', str) 和 ('reply', ChatReply)。"""
        body: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": 0.2, "stream": True}
        if tools:
            body["tools"] = tools
        chunks: list[str] = []
        raw_calls: dict[int, dict[str, Any]] = {}
        try:
            with self._client.stream("POST", self.base_url + "/chat/completions", headers=self._headers(), json=body) as resp:
                if resp.status_code >= 400:
                    detail = resp.read().decode("utf-8", errors="replace")[:200]
                    raise LLMError(f"POST /chat/completions 返回 HTTP {resp.status_code}: {detail}")
                content_type = resp.headers.get("content-type", "").lower()
                if "application/json" in content_type and "text/event-stream" not in content_type:
                    data = json.loads(resp.read())
                    try:
                        message = data["choices"][0]["message"]
                    except (KeyError, IndexError, TypeError):
                        raise LLMError("模型返回格式不符合 OpenAI chat completions") from None
                    text = message.get("content")
                    calls = [_tool_call(c) for c in message.get("tool_calls") or []]
                    if text and not calls:
                        yield ("delta", text)
                    yield ("reply", ChatReply(text, calls))
                    return
                for raw_line in resp.iter_lines():
                    line = raw_line.strip()
                    if not line or not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        event = json.loads(payload)
                    except ValueError:
                        continue
                    choices = event.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    text = delta.get("content")
                    if isinstance(text, str) and text:
                        chunks.append(text)
                        yield ("delta", text)
                    for tc in delta.get("tool_calls") or []:
                        if not isinstance(tc, dict):
                            continue
                        idx = int(tc.get("index", 0))
                        entry = raw_calls.setdefault(idx, {"id": "", "function": {"name": "", "arguments": ""}})
                        if tc.get("id"):
                            entry["id"] = str(tc["id"])
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            entry["function"]["name"] += str(fn["name"])
                        if fn.get("arguments"):
                            entry["function"]["arguments"] += str(fn["arguments"])
        except httpx.HTTPError as err:
            raise LLMError(f"无法连接 {urlparse(self.base_url).hostname}: {type(err).__name__}") from None
        parsed_calls = [_tool_call(raw_calls[idx]) for idx in sorted(raw_calls)]
        full_content = "".join(chunks) or None
        yield ("reply", ChatReply(full_content, parsed_calls))

    def list_models(self) -> list[str]:
        data = self._request("GET", "/models")
        return [str(m["id"]) for m in data.get("data", []) if isinstance(m, dict) and "id" in m]

    def describe(self) -> str:
        scope = "local" if is_local_url(self.base_url) else "cloud"
        return f"{scope}:{urlparse(self.base_url).hostname}/{self.model}"


def _tool_call(raw: dict[str, Any]) -> ToolCall:
    fn = raw.get("function") or {}
    args = fn.get("arguments") or "{}"
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = {}
    return ToolCall(str(raw.get("id", "")), str(fn.get("name", "")), args if isinstance(args, dict) else {})


class FakeChatClient:
    """测试用。按顺序返回预设回复,记录每次请求。"""

    def __init__(self, replies: Iterable[str | ChatReply] = (), fail: bool = False) -> None:
        self._replies = iter(replies)
        self.fail = fail
        self.requests: list[dict[str, Any]] = []

    def chat(self, messages: list[Message], tools: list[dict[str, Any]] | None = None) -> ChatReply:
        self.requests.append({"messages": [dict(m) for m in messages], "tools": tools})
        if self.fail:
            raise LLMError("FakeChatClient 故意失败")
        reply = next(self._replies, "")
        return reply if isinstance(reply, ChatReply) else ChatReply(reply)

    def describe(self) -> str:
        return "fake"


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def pick_model(ids: list[str], target: str) -> str | None:
    """按名称挑模型,忽略大小写和标点。'GLM 5.4' 能匹配 glm-5.4、GLM_5_4、glm-5.4-air,不匹配 glm-5.40。"""
    want = _norm(target)
    pattern = re.compile(re.escape(want) + r"(?![0-9])")
    candidates = [i for i in ids if pattern.search(_norm(i.rsplit("/", 1)[-1]))]
    if not candidates:
        return None
    return min(candidates, key=lambda i: (len(_norm(i)), i))


def build_chat_client(cfg: Config) -> ChatClient | None:
    """未配置 LLM 时返回 None。云端未确认隐私风险时抛出 ConsentRequired。"""
    check_consent(cfg)
    if not cfg.llm.enabled:
        return None
    return OpenAICompatClient(cfg.llm.base_url, cfg.llm.model, api_key=cfg.llm.api_key,
                              context_window=cfg.llm.context_window, output_tokens=cfg.llm.output_tokens)
