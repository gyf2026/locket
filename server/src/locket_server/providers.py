"""大模型和云端 ASR 的服务商预设,以及 OpenRouter 的 OAuth PKCE 登录。

预设只提供地址、密钥变量名和推荐模型名。推荐模型名用 pick_model 在服务商的模型列表里模糊匹配,
不写死具体版本;没匹配到时由用户从列表中选。
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlencode, urlparse

import httpx

DOCKER_HOST = "host.docker.internal"


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    base_url: str
    auth: str  # api_key | optional | none
    key_env: str
    suggested: str = ""
    key_url: str = ""
    oauth: bool = False
    local: bool = False
    hosts: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "base_url": self.base_url,
            "auth": self.auth,
            "key_env": self.key_env,
            "suggested": self.suggested,
            "key_url": self.key_url,
            "oauth": self.oauth,
            "local": self.local,
        }


LLM_PROVIDERS: dict[str, Provider] = {
    p.id: p
    for p in (
        Provider(
            "glm", "智谱 GLM", "https://open.bigmodel.cn/api/paas/v4", "api_key", "LOCKET_KEY_GLM",
            suggested="GLM 5.4", key_url="https://open.bigmodel.cn/usercenter/apikeys",
            hosts=("open.bigmodel.cn",),
        ),
        Provider(
            "deepseek", "DeepSeek", "https://api.deepseek.com/v1", "api_key", "LOCKET_KEY_DEEPSEEK",
            suggested="deepseek-chat", key_url="https://platform.deepseek.com/api_keys",
            hosts=("api.deepseek.com",),
        ),
        Provider(
            "openai", "OpenAI", "https://api.openai.com/v1", "api_key", "LOCKET_KEY_OPENAI",
            suggested="gpt-4o-mini", key_url="https://platform.openai.com/api-keys", hosts=("api.openai.com",),
        ),
        Provider(
            "openrouter", "OpenRouter", "https://openrouter.ai/api/v1", "api_key", "LOCKET_KEY_OPENROUTER",
            suggested="openai/gpt-4o-mini", key_url="https://openrouter.ai/settings/keys", oauth=True, hosts=("openrouter.ai",),
        ),
        Provider(
            "ollama", "Ollama(本地)", "http://localhost:11434/v1", "none", "",
            key_url="https://ollama.com/download", local=True,
        ),
        Provider("custom", "自定义(OpenAI 兼容)", "", "optional", "LOCKET_LLM_API_KEY"),
    )
}  # fmt: skip

ASR_PROVIDERS: dict[str, Provider] = {
    p.id: p
    for p in (
        Provider(
            "openai", "OpenAI 语音转写", "https://api.openai.com/v1", "api_key", "LOCKET_KEY_OPENAI",
            suggested="whisper-1", key_url="https://platform.openai.com/api-keys", hosts=("api.openai.com",),
        ),
        Provider("custom", "自定义(OpenAI 兼容)", "", "optional", "LOCKET_ASR_API_KEY"),
    )
}  # fmt: skip

DEFAULT_LLM = "glm"
OLLAMA_PORT = 11434


def llm_provider(provider_id: str) -> Provider:
    try:
        return LLM_PROVIDERS[provider_id]
    except KeyError:
        raise ValueError(f"未知的服务商: {provider_id}。可选: {', '.join(LLM_PROVIDERS)}") from None


def asr_provider(provider_id: str) -> Provider:
    try:
        return ASR_PROVIDERS[provider_id]
    except KeyError:
        raise ValueError(f"未知的云端 ASR 服务商: {provider_id}。可选: {', '.join(ASR_PROVIDERS)}") from None


def infer_provider(base_url: str, presets: dict[str, Provider] = LLM_PROVIDERS) -> str:
    """旧配置没有 provider 时按地址推断。空地址返回空字符串,认不出的返回 custom。"""
    parsed = urlparse(base_url)
    host = (parsed.hostname or "").lower()
    if not host:
        return ""
    for p in presets.values():
        if host in p.hosts:
            return p.id
    if "ollama" in presets and parsed.port == OLLAMA_PORT:
        return "ollama"
    return "custom"


def provider_base_url(p: Provider, in_container: bool) -> str:
    """容器里访问宿主机的 Ollama 要用 host.docker.internal。"""
    if p.local and in_container:
        return p.base_url.replace("localhost", DOCKER_HOST)
    return p.base_url


# ---- OpenRouter OAuth PKCE ----

OPENROUTER_AUTH_URL = "https://openrouter.ai/auth"
OPENROUTER_KEYS_URL = "https://openrouter.ai/api/v1/auth/keys"
LOGIN_TTL_S = 600


class LoginError(Exception):
    """登录失败。消息里不含授权码和密钥。"""


def code_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


@dataclass
class _Pending:
    verifier: str
    created: float


class OpenRouterLogin:
    """待完成的登录只放在进程内存里,10 分钟过期,每个 state 只能用一次。"""

    def __init__(
        self, client: httpx.Client | None = None, ttl_s: float = LOGIN_TTL_S, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._client = client or httpx.Client(timeout=30.0)
        self._ttl = ttl_s
        self._clock = clock
        self._pending: dict[str, _Pending] = {}
        self._lock = threading.Lock()

    def start(self, callback_url: str | None) -> tuple[str, str]:
        """返回 (授权地址, state)。callback_url 为空时是无回调模式,用户在页面上复制授权码。"""
        verifier = secrets.token_urlsafe(48)
        state = secrets.token_urlsafe(16)
        with self._lock:
            self._drop_expired()
            self._pending[state] = _Pending(verifier, self._clock())
        params = {
            "code_challenge": code_challenge(verifier),
            "code_challenge_method": "S256",
            "key_label": "Locket",
            "state": state,
        }
        if callback_url:
            params = {"callback_url": callback_url, **params}
        return f"{OPENROUTER_AUTH_URL}?{urlencode(params)}", state

    def finish(self, state: str, code: str) -> str:
        with self._lock:
            pending = self._pending.pop(state, None)
        if pending is None:
            raise LoginError("登录请求不存在或已使用,请重新点击登录。")
        if self._clock() - pending.created > self._ttl:
            raise LoginError("登录已过期(10 分钟),请重新点击登录。")
        return self._exchange(code, pending.verifier)

    def _exchange(self, code: str, verifier: str) -> str:
        body = {"code": code, "code_verifier": verifier, "code_challenge_method": "S256"}
        try:
            resp = self._client.post(OPENROUTER_KEYS_URL, json=body)
        except httpx.HTTPError as err:
            raise LoginError(f"无法连接 OpenRouter: {type(err).__name__}") from None
        if resp.status_code >= 400:
            raise LoginError(f"OpenRouter 拒绝了授权(HTTP {resp.status_code}),请重新登录。")
        try:
            key = resp.json()["key"]
        except (ValueError, KeyError, TypeError):
            raise LoginError("OpenRouter 返回的内容里没有密钥。") from None
        if not isinstance(key, str) or not key:
            raise LoginError("OpenRouter 返回的密钥为空。")
        return key

    def _drop_expired(self) -> None:
        now = self._clock()
        for state in [s for s, p in self._pending.items() if now - p.created > self._ttl]:
            del self._pending[state]
