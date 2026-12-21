"""OpenAI 兼容的 chat 客户端。本地(Ollama、LM Studio)和云端用同一套代码。"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
import threading
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx

from .config import Config, Endpoint, check_consent, is_local_url

log = logging.getLogger(__name__)

Message = dict[str, Any]


MAX_RESPONSE_BYTES = 4 * 1024 * 1024
_CONTEXT_LIMIT_RE = re.compile(r"HTTP (?:400|413)\b|context length|context window|too many tokens|maximum context", re.I)


class LLMError(Exception):
    """调用模型失败。消息里不含密钥和请求内容。"""

    def __init__(self, message: str, *, primary_error: str = "", fallback_error: str = "") -> None:
        super().__init__(message)
        self.primary_error = primary_error
        self.fallback_error = fallback_error


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ChatReply:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    used_fallback: bool = field(default=False, compare=False)
    serving_model: str = field(default="", compare=False)


def _positive_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)) and value > 0:
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0


def _extract_model_limits(entry: dict[str, Any]) -> tuple[int, int]:
    """从 /models 单条元数据中提取 (context_window, max_output_tokens)。"""
    top = entry.get("top_provider") if isinstance(entry.get("top_provider"), dict) else {}
    ctx = 0
    for key in ("context_length", "context_window", "max_model_len", "max_context_length", "input_token_limit"):
        ctx = _positive_int(entry.get(key))
        if ctx:
            break
    if not ctx and top:
        ctx = _positive_int(top.get("context_length"))
    out = 0
    for key in ("max_output_tokens", "max_completion_tokens", "output_token_limit"):
        out = _positive_int(entry.get(key))
        if out:
            break
    if not out and top:
        out = _positive_int(top.get("max_completion_tokens"))
    return ctx, out


def _fit_messages_for_window(messages: list[Message], window_tokens: int) -> list[Message]:
    """当备用模型上下文窗口小于主模型时，保留系统提示与 user 首尾片段。"""
    if window_tokens <= 0:
        return messages
    # 保守按 ~2.5 字符/token、预留 25% 给输出估算可用字符预算
    char_budget = max(1200, int(window_tokens * 0.75 * 2.5))
    total = sum(len(str(m.get("content") or "")) for m in messages)
    if total <= char_budget:
        return messages
    system_chars = sum(len(str(m.get("content") or "")) for m in messages if m.get("role") == "system")
    remaining = max(600, char_budget - system_chars)
    trimmed: list[Message] = []
    for msg in messages:
        content = msg.get("content")
        if msg.get("role") == "system" or not isinstance(content, str) or len(content) <= remaining:
            trimmed.append(msg)
            if msg.get("role") != "system" and isinstance(content, str):
                remaining = max(200, remaining - len(content))
            continue
        marker = "\n\n...[因备用模型上下文限制已省略中间内容]...\n\n"
        keep = max(200, remaining - len(marker))
        head = keep * 2 // 3
        tail = keep - head
        trimmed.append({**msg, "content": content[:head] + marker + content[-tail:]})
        remaining = 200
    return trimmed


def _effective_window(client: Any, default: int = 32768) -> int:
    fn = getattr(client, "effective_context_window", None)
    if callable(fn):
        try:
            val = int(fn(default))
            if val > 0:
                return val
        except Exception:
            pass
    return int(getattr(client, "context_window", 0) or default)


def _effective_output(client: Any) -> int:
    fn = getattr(client, "effective_output_tokens", None)
    if callable(fn):
        try:
            return int(fn() or 0)
        except Exception:
            pass
    return int(getattr(client, "output_tokens", 0) or 0)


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
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout_s)
        self._detected_limits: tuple[int, int] | None = None
        self._limits_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._in_flight = 0
        self._closing = False

    @contextmanager
    def _acquire_client(self) -> Iterator[httpx.Client]:
        with self._state_lock:
            if self._closing:
                raise LLMError("模型客户端已更新，请重试")
            self._in_flight += 1
        try:
            yield self._client
        finally:
            should_close = False
            with self._state_lock:
                self._in_flight = max(0, self._in_flight - 1)
                if self._closing and self._in_flight == 0 and self._owns_client:
                    should_close = True
            if should_close:
                try:
                    self._client.close()
                except Exception:
                    pass

    def close(self) -> None:
        should_close = False
        with self._state_lock:
            if self._closing:
                return
            self._closing = True
            if self._in_flight == 0 and self._owns_client:
                should_close = True
        if should_close:
            try:
                self._client.close()
            except Exception:
                pass

    def __enter__(self) -> OpenAICompatClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        key = self._api_key() if callable(self._api_key) else self._api_key
        return {"Authorization": f"Bearer {key}"} if key else {}

    def _read_bounded(self, resp: httpx.Response, label: str) -> bytes:
        buf = bytearray()
        for chunk in resp.iter_bytes():
            buf.extend(chunk)
            if len(buf) > MAX_RESPONSE_BYTES:
                raise LLMError(f"{label} 响应体超过上限 ({MAX_RESPONSE_BYTES} bytes)")
        return bytes(buf)

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        try:
            with self._acquire_client() as client:
                with client.stream(method, self.base_url + path, headers=self._headers(), json=body) as resp:
                    raw = self._read_bounded(resp, f"{method} {path}")
                    if resp.status_code >= 400:
                        detail = raw.decode("utf-8", errors="replace")[:200]
                        raise LLMError(f"{method} {path} 返回 HTTP {resp.status_code}: {detail}")
        except (httpx.HTTPError, RuntimeError) as err:
            raise LLMError(f"无法连接 {urlparse(self.base_url).hostname}: {type(err).__name__}") from None
        try:
            return json.loads(raw)
        except ValueError:
            raise LLMError(f"{method} {path} 返回的不是 JSON") from None

    def detect_limits(self) -> tuple[int, int]:
        """按需从接入点自动探测 (context_window, max_output_tokens)；结果缓存且失败不抛错。"""
        if self.context_window > 0:
            return (self.context_window, self.output_tokens)
        if self._detected_limits is not None:
            return self._detected_limits
        with self._limits_lock:
            if self._detected_limits is not None:
                return self._detected_limits
            if not self.base_url or not self.model:
                self._detected_limits = (0, 0)
                return self._detected_limits
            ctx = 0
            out = 0
            try:
                with self._acquire_client() as client:
                    resp = client.get(self.base_url + "/models", headers=self._headers(), timeout=5.0)
                if resp.status_code == 200:
                    data = resp.json()
                    entries = data.get("data", []) if isinstance(data, dict) else []
                    exact = None
                    suffix = None
                    for entry in entries:
                        if not isinstance(entry, dict):
                            continue
                        mid = str(entry.get("id") or "")
                        if mid == self.model:
                            exact = entry
                            break
                        if suffix is None and (mid.endswith("/" + self.model) or self.model.endswith("/" + mid)):
                            suffix = entry
                    chosen = exact or suffix
                    if chosen is not None:
                        ctx, out = _extract_model_limits(chosen)
            except Exception:
                pass
            if ctx <= 0 and is_local_url(self.base_url) and self.base_url.endswith("/v1"):
                origin = self.base_url[:-3]
                try:
                    with self._acquire_client() as client:
                        resp = client.post(f"{origin}/api/show", json={"name": self.model}, timeout=3.0)
                    if resp.status_code == 200:
                        data = resp.json()
                        if isinstance(data, dict):
                            info = data.get("model_info") if isinstance(data.get("model_info"), dict) else {}
                            for k, v in info.items():
                                if k.endswith(".context_length"):
                                    found = _positive_int(v)
                                    if found:
                                        ctx = found
                                        break
                            if ctx <= 0 and isinstance(data.get("parameters"), str):
                                match = re.search(r"\bnum_ctx\s+(\d+)", data["parameters"])
                                if match:
                                    ctx = int(match.group(1))
                except Exception:
                    pass
            self._detected_limits = (ctx, out)
            return self._detected_limits

    def effective_context_window(self, default: int = 32768) -> int:
        if self.context_window > 0:
            return self.context_window
        detected_ctx, _ = self.detect_limits()
        return detected_ctx if detected_ctx > 0 else default

    def effective_output_tokens(self) -> int:
        if self.output_tokens > 0:
            return self.output_tokens
        _, detected_out = self.detect_limits()
        return detected_out

    def chat(self, messages: list[Message], tools: list[dict[str, Any]] | None = None) -> ChatReply:
        body: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": 0.2}
        if tools:
            body["tools"] = tools
        data = self._request("POST", "/chat/completions", body)
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            raise LLMError("模型返回格式不符合 OpenAI chat completions") from None
        content = message.get("content")
        calls = [_tool_call(c) for c in message.get("tool_calls") or []]
        if not calls and not (isinstance(content, str) and content.strip()):
            raise LLMError("模型返回空内容")
        return ChatReply(content, calls, serving_model=self.model)

    def chat_stream(
        self, messages: list[Message], tools: list[dict[str, Any]] | None = None,
    ) -> Iterator[tuple[str, Any]]:
        """流式调用 /chat/completions。依次产出 ('delta', str) 和 ('reply', ChatReply)。"""
        body: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": 0.2, "stream": True}
        if tools:
            body["tools"] = tools
        chunks: list[str] = []
        pending_ws: list[str] = []
        has_visible = False
        stream_bytes = 0
        raw_calls: dict[int, dict[str, Any]] = {}
        try:
            with self._acquire_client() as client:
                with client.stream("POST", self.base_url + "/chat/completions", headers=self._headers(), json=body) as resp:
                    if resp.status_code >= 400:
                        detail = self._read_bounded(resp, "POST /chat/completions").decode("utf-8", errors="replace")[:200]
                        raise LLMError(f"POST /chat/completions 返回 HTTP {resp.status_code}: {detail}")
                    content_type = resp.headers.get("content-type", "").lower()
                    if "application/json" in content_type and "text/event-stream" not in content_type:
                        raw = self._read_bounded(resp, "POST /chat/completions")
                        try:
                            data = json.loads(raw)
                        except ValueError:
                            raise LLMError("POST /chat/completions 返回的不是 JSON") from None
                        try:
                            message = data["choices"][0]["message"]
                        except (KeyError, IndexError, TypeError):
                            raise LLMError("模型返回格式不符合 OpenAI chat completions") from None
                        text = message.get("content")
                        calls = [_tool_call(c) for c in message.get("tool_calls") or []]
                        if not calls and not (isinstance(text, str) and text.strip()):
                            raise LLMError("模型返回空内容")
                        if text and not calls:
                            yield ("delta", text)
                        yield ("reply", ChatReply(text, calls, serving_model=self.model))
                        return
                    for raw_line in resp.iter_lines():
                        stream_bytes += len(raw_line.encode("utf-8", errors="replace"))
                        if stream_bytes > MAX_RESPONSE_BYTES:
                            raise LLMError(f"POST /chat/completions 流式响应超过上限 ({MAX_RESPONSE_BYTES} bytes)")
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
                            if not has_visible:
                                if text.strip():
                                    has_visible = True
                                    buffered = "".join(pending_ws) + text
                                    pending_ws.clear()
                                    yield ("delta", buffered)
                                else:
                                    pending_ws.append(text)
                            else:
                                yield ("delta", text)
                        for tc in delta.get("tool_calls") or []:
                            if not isinstance(tc, dict):
                                continue
                            raw_idx = tc.get("index", 0)
                            try:
                                idx = int(raw_idx)
                            except (TypeError, ValueError):
                                idx = 0
                            entry = raw_calls.setdefault(idx, {"id": "", "function": {"name": "", "arguments": ""}})
                            if tc.get("id"):
                                entry["id"] = str(tc["id"])
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                entry["function"]["name"] += str(fn["name"])
                            if fn.get("arguments"):
                                entry["function"]["arguments"] += str(fn["arguments"])
        except (httpx.HTTPError, RuntimeError) as err:
            raise LLMError(f"无法连接 {urlparse(self.base_url).hostname}: {type(err).__name__}") from None
        parsed_calls = [_tool_call(raw_calls[idx]) for idx in sorted(raw_calls)]
        full_content = "".join(chunks) or None
        if not parsed_calls and not (full_content and full_content.strip()):
            raise LLMError("模型返回空内容")
        yield ("reply", ChatReply(full_content, parsed_calls, serving_model=self.model))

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


class FallbackChatClient:
    """主模型调用失败时自动切换到备用模型。流式输出一旦产生可见增量内容不再回退，避免拼接回复。"""

    def __init__(self, primary: ChatClient, fallback: ChatClient) -> None:
        self.primary = primary
        self.fallback = fallback
        self.model = getattr(primary, "model", "")
        self.base_url = getattr(primary, "base_url", "")
        self.context_window = getattr(primary, "context_window", 0)
        self.output_tokens = getattr(primary, "output_tokens", 0)

    def close(self) -> None:
        for client in (self.primary, self.fallback):
            closer = getattr(client, "close", None)
            if callable(closer):
                closer()

    def effective_context_window(self, default: int = 32768) -> int:
        return _effective_window(self.primary, default)

    def effective_output_tokens(self) -> int:
        return _effective_output(self.primary)

    def fallback_context_window(self) -> int:
        return _effective_window(self.fallback, 0)

    def _call_fallback(self, messages: list[Message], tools: list[dict[str, Any]] | None) -> ChatReply:
        fb_window = _effective_window(self.fallback, 0)
        prepared = _fit_messages_for_window(messages, fb_window) if fb_window > 0 else messages
        try:
            reply = self.fallback.chat(prepared, tools=tools)
        except LLMError as fb_err:
            if fb_window <= 0 and _CONTEXT_LIMIT_RE.search(str(fb_err)):
                # 未能探测到备用窗口且报超长时，保守按 8K 窗口裁剪首尾重试一次
                reply = self.fallback.chat(_fit_messages_for_window(messages, 8192), tools=tools)
            else:
                raise
        return ChatReply(
            reply.content,
            reply.tool_calls,
            used_fallback=True,
            serving_model=reply.serving_model or getattr(self.fallback, "model", ""),
        )

    def chat(self, messages: list[Message], tools: list[dict[str, Any]] | None = None) -> ChatReply:
        try:
            return self.primary.chat(messages, tools=tools)
        except LLMError as primary_err:
            log.warning("主模型 %s 调用失败，切换备用模型 %s: %s", self.primary.describe(), self.fallback.describe(), primary_err)
            try:
                return self._call_fallback(messages, tools=tools)
            except LLMError as fb_err:
                raise LLMError(
                    f"{primary_err}；备用模型失败: {fb_err}",
                    primary_error=str(primary_err),
                    fallback_error=str(fb_err),
                ) from None

    def _stream_from(
        self, client: ChatClient, messages: list[Message], tools: list[dict[str, Any]] | None = None,
        *, is_fallback: bool = False,
    ) -> Iterator[tuple[str, Any]]:
        stream_fn = getattr(client, "chat_stream", None)
        if callable(stream_fn):
            for kind, payload in stream_fn(messages, tools=tools):
                if kind == "reply" and is_fallback and isinstance(payload, ChatReply):
                    payload = ChatReply(
                        payload.content,
                        payload.tool_calls,
                        used_fallback=True,
                        serving_model=payload.serving_model or getattr(client, "model", ""),
                    )
                yield (kind, payload)
        else:
            reply = client.chat(messages, tools=tools)
            if is_fallback:
                reply = ChatReply(
                    reply.content,
                    reply.tool_calls,
                    used_fallback=True,
                    serving_model=reply.serving_model or getattr(client, "model", ""),
                )
            if reply.content and not reply.tool_calls:
                yield ("delta", reply.content)
            yield ("reply", reply)

    def chat_stream(
        self, messages: list[Message], tools: list[dict[str, Any]] | None = None,
    ) -> Iterator[tuple[str, Any]]:
        emitted_delta = False
        pending_ws: list[str] = []
        try:
            for kind, payload in self._stream_from(self.primary, messages, tools=tools):
                if kind == "delta" and isinstance(payload, str):
                    if not emitted_delta:
                        if payload.strip():
                            emitted_delta = True
                            yield ("delta", "".join(pending_ws) + payload)
                            pending_ws.clear()
                        else:
                            pending_ws.append(payload)
                        continue
                yield (kind, payload)
            return
        except LLMError as primary_err:
            if emitted_delta:
                raise
            log.warning(
                "主模型 %s 流式调用失败，切换备用模型 %s: %s",
                self.primary.describe(), self.fallback.describe(), primary_err,
            )
            fb_window = _effective_window(self.fallback, 0)
            prepared = _fit_messages_for_window(messages, fb_window) if fb_window > 0 else messages
            try:
                yield from self._stream_from(self.fallback, prepared, tools=tools, is_fallback=True)
            except LLMError as fb_err:
                raise LLMError(
                    f"{primary_err}；备用模型失败: {fb_err}",
                    primary_error=str(primary_err),
                    fallback_error=str(fb_err),
                ) from None

    def describe(self) -> str:
        return f"{self.primary.describe()} (fallback: {self.fallback.describe()})"


def build_endpoint_client(ep: Endpoint) -> ChatClient:
    """按端点配置构建 OpenAI 兼容客户端；若配置了备用端点则包裹为 FallbackChatClient。"""
    primary = OpenAICompatClient(
        ep.base_url, ep.model, api_key=ep.api_key,
        context_window=ep.context_window, output_tokens=ep.output_tokens,
    )
    if ep.fallback is not None and ep.fallback.configured:
        fb = OpenAICompatClient(
            ep.fallback.base_url, ep.fallback.model, api_key=ep.fallback.api_key,
            context_window=ep.fallback.context_window, output_tokens=ep.fallback.output_tokens,
        )
        return FallbackChatClient(primary, fb)
    return primary


def build_chat_client(cfg: Config) -> ChatClient | None:
    """未配置 LLM 时返回 None。云端未确认隐私风险时抛出 ConsentRequired。"""
    check_consent(cfg)
    if not cfg.llm.enabled:
        return None
    return build_endpoint_client(cfg.llm)
