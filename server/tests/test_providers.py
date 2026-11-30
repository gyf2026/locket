"""服务商预设与 OpenRouter OAuth PKCE。"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from locket_server.config import load_config
from locket_server.providers import (
    ASR_PROVIDERS,
    DEFAULT_LLM,
    LLM_PROVIDERS,
    LoginError,
    OpenRouterLogin,
    code_challenge,
    infer_provider,
    llm_provider,
    provider_base_url,
)


def test_presets_cover_common_services() -> None:
    assert {"glm", "deepseek", "openai", "openrouter", "ollama", "custom"} <= set(LLM_PROVIDERS)
    assert DEFAULT_LLM == "glm"
    assert LLM_PROVIDERS["ollama"].local and LLM_PROVIDERS["ollama"].auth == "none"
    assert LLM_PROVIDERS["openrouter"].oauth
    for p in LLM_PROVIDERS.values():
        if p.id not in {"ollama", "custom"}:
            assert p.base_url.startswith("https://") and p.key_env.startswith("LOCKET_KEY_")
    assert "openai" in ASR_PROVIDERS and "custom" in ASR_PROVIDERS


def test_unknown_provider_rejected() -> None:
    with pytest.raises(ValueError, match="未知"):
        llm_provider("nope")


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://open.bigmodel.cn/api/paas/v4", "glm"),
        ("https://api.deepseek.com/v1", "deepseek"),
        ("https://api.deepseek.com", "deepseek"),
        ("https://openrouter.ai/api/v1/", "openrouter"),
        ("http://localhost:11434/v1", "ollama"),
        ("http://host.docker.internal:11434/v1", "ollama"),
        ("https://llm.example.com/v1", "custom"),
        ("", ""),
    ],
)
def test_infer_provider(url: str, expected: str) -> None:
    assert infer_provider(url) == expected


def test_ollama_url_in_container() -> None:
    p = LLM_PROVIDERS["ollama"]
    assert provider_base_url(p, in_container=False) == "http://localhost:11434/v1"
    assert provider_base_url(p, in_container=True) == "http://host.docker.internal:11434/v1"


def test_code_challenge_is_s256_base64url() -> None:
    verifier = "abc"
    expected = base64.urlsafe_b64encode(hashlib.sha256(b"abc").digest()).rstrip(b"=").decode()
    assert code_challenge(verifier) == expected
    assert "=" not in code_challenge("x" * 43)


def exchange_client(calls: list[dict], status: int = 200) -> httpx.Client:
    def handler(req: httpx.Request) -> httpx.Response:
        calls.append({"url": str(req.url), "body": json.loads(req.content)})
        if status != 200:
            return httpx.Response(status, json={"error": "bad"})
        return httpx.Response(200, json={"key": "sk-or-test"})

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_openrouter_login_flow() -> None:
    calls: list[dict] = []
    login = OpenRouterLogin(client=exchange_client(calls))
    url, state = login.start("http://localhost:8765/oauth/openrouter/callback")
    q = parse_qs(urlparse(url).query)
    assert url.startswith("https://openrouter.ai/auth?")
    assert q["callback_url"] == ["http://localhost:8765/oauth/openrouter/callback"]
    assert q["code_challenge_method"] == ["S256"] and q["state"] == [state]
    assert "code_verifier" not in url
    key = login.finish(state, "the-code")
    assert key == "sk-or-test"
    body = calls[0]["body"]
    assert calls[0]["url"] == "https://openrouter.ai/api/v1/auth/keys"
    assert body["code"] == "the-code" and body["code_challenge_method"] == "S256"
    assert code_challenge(body["code_verifier"]) == q["code_challenge"][0]


def test_openrouter_state_is_single_use_and_checked() -> None:
    calls: list[dict] = []
    login = OpenRouterLogin(client=exchange_client(calls))
    _, state = login.start("http://localhost:1/cb")
    with pytest.raises(LoginError):
        login.finish("wrong", "c")
    login.finish(state, "c")
    with pytest.raises(LoginError):
        login.finish(state, "c")
    assert len(calls) == 1  # 错误的 state 不发请求


def test_openrouter_login_expires() -> None:
    now = [1000.0]
    login = OpenRouterLogin(client=exchange_client([]), clock=lambda: now[0])
    _, state = login.start(None)
    now[0] += 601
    with pytest.raises(LoginError, match="过期"):
        login.finish(state, "c")


def test_openrouter_headless_has_no_callback() -> None:
    login = OpenRouterLogin(client=exchange_client([]))
    url, _ = login.start(None)
    assert "callback_url" not in parse_qs(urlparse(url).query)


def test_openrouter_exchange_error_hides_code() -> None:
    login = OpenRouterLogin(client=exchange_client([], status=403))
    _, state = login.start(None)
    with pytest.raises(LoginError) as err:
        login.finish(state, "secret-code")
    assert "secret-code" not in str(err.value)


def test_config_has_provider_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "locket.toml").write_text(
        '[llm]\nprovider = "deepseek"\nbase_url = "https://api.deepseek.com/v1"\nmodel = "deepseek-chat"\n'
        'consent = true\nconsented = ["deepseek", "glm"]\n[asr.cloud]\nprovider = "openai"\n',
        encoding="utf-8",
    )
    cfg = load_config()
    assert cfg.llm.provider == "deepseek"
    assert cfg.llm.consented == ("deepseek", "glm")
    assert cfg.asr.cloud.provider == "openai"


def test_config_provider_inferred_for_old_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "locket.toml").write_text(
        '[llm]\nbase_url = "https://open.bigmodel.cn/api/paas/v4"\nmodel = "glm-5.4"\nconsent = true\n',
        encoding="utf-8",
    )
    cfg = load_config()
    assert cfg.llm.provider == "glm"
