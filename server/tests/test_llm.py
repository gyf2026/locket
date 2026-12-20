import json
import os
import stat
import sys
import tomllib
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from locket_server.config import load_config
from locket_server.llm import (
    ChatReply,
    FakeChatClient,
    LLMError,
    OpenAICompatClient,
    build_chat_client,
    pick_model,
)
from locket_server.llm_setup import run_setup, update_toml_section


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    yield


def mock_client(handler) -> httpx.Client:  # noqa: ANN001
    return httpx.Client(transport=httpx.MockTransport(handler))


# --- 4.1 客户端 ---


def test_chat_sends_openai_request() -> None:
    seen: dict[str, object] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["auth"] = req.headers.get("authorization")
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "你好"}}]})

    c = OpenAICompatClient("https://llm.example.com/v1/", "glm-5.4", api_key="sk-x", client=mock_client(handler))
    reply = c.chat([{"role": "user", "content": "hi"}])
    assert reply == ChatReply("你好", [])
    assert seen["url"] == "https://llm.example.com/v1/chat/completions"
    assert seen["auth"] == "Bearer sk-x"
    assert seen["body"]["model"] == "glm-5.4"  # type: ignore[index]
    assert "tools" not in seen["body"]  # type: ignore[operator]


def test_chat_parses_tool_calls() -> None:
    body = {
        "choices": [
            {
                "message": {
                    "content": None,
                    "tool_calls": [
                        {"id": "c1", "type": "function", "function": {"name": "search", "arguments": '{"query":"会议"}'}}
                    ],
                }
            }
        ]
    }
    c = OpenAICompatClient("http://x/v1", "m", client=mock_client(lambda r: httpx.Response(200, json=body)))
    reply = c.chat([], tools=[{"type": "function", "function": {"name": "search"}}])
    assert reply.content is None
    assert reply.tool_calls[0].name == "search"
    assert reply.tool_calls[0].arguments == {"query": "会议"}


def test_bad_tool_arguments_become_empty() -> None:
    body = {"choices": [{"message": {"tool_calls": [{"id": "c", "function": {"name": "f", "arguments": "{oops"}}]}}]}
    c = OpenAICompatClient("http://x/v1", "m", client=mock_client(lambda r: httpx.Response(200, json=body)))
    assert c.chat([]).tool_calls[0].arguments == {}


def test_http_error_hides_key() -> None:
    c = OpenAICompatClient(
        "http://x/v1", "m", api_key="sk-supersecret", client=mock_client(lambda r: httpx.Response(401, text="bad key"))
    )
    with pytest.raises(LLMError) as err:
        c.chat([])
    assert "401" in str(err.value)
    assert "sk-supersecret" not in str(err.value)


def test_network_error_wrapped() -> None:
    def boom(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(LLMError):
        OpenAICompatClient("http://x/v1", "m", client=mock_client(boom)).chat([])


def test_list_models() -> None:
    body = {"data": [{"id": "glm-5.4"}, {"id": "glm-4.6"}]}
    c = OpenAICompatClient("http://x/v1", "", client=mock_client(lambda r: httpx.Response(200, json=body)))
    assert c.list_models() == ["glm-5.4", "glm-4.6"]


@pytest.mark.parametrize(
    ("ids", "expected"),
    [
        (["glm-4.6", "GLM-5.4", "glm-5.4-air"], "GLM-5.4"),
        (["zhipu/glm-5.4-flash", "glm-5.4-air"], "glm-5.4-air"),
        (["glm_5_4"], "glm_5_4"),
        (["glm-5.40", "gpt-x"], None),
        (["qwen3"], None),
    ],
)
def test_pick_model(ids: list[str], expected: str | None) -> None:
    assert pick_model(ids, "GLM 5.4") == expected


def test_fake_chat_client_records() -> None:
    fake = FakeChatClient(["一", ChatReply("二", [])])
    assert fake.chat([{"role": "user", "content": "a"}]).content == "一"
    assert fake.chat([]).content == "二"
    assert len(fake.requests) == 2


def test_build_chat_client_disabled_by_default() -> None:
    assert build_chat_client(load_config()) is None


def test_build_chat_client_reads_key_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "locket.toml").write_text(
        '[llm]\nbase_url = "https://llm.example.com/v1"\nmodel = "glm-5.4"\n'
        'api_key_env = "LOCKET_LLM_API_KEY"\nconsent = true\n',
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text("LOCKET_LLM_API_KEY=sk-from-file\n", encoding="utf-8")
    client = build_chat_client(load_config())
    assert isinstance(client, OpenAICompatClient)
    assert client.describe() == "cloud:llm.example.com/glm-5.4"
    assert os.environ["LOCKET_LLM_API_KEY"] == "sk-from-file"


# --- .env 加载 ---


def test_env_file_does_not_override_real_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text('# 注释\nLOCKET_A="from file"\nLOCKET_B=b\n\nbad line\n', encoding="utf-8")
    monkeypatch.setenv("LOCKET_B", "from env")
    monkeypatch.delenv("LOCKET_A", raising=False)
    load_config()
    assert os.environ["LOCKET_A"] == "from file"
    assert os.environ["LOCKET_B"] == "from env"
    monkeypatch.delenv("LOCKET_A")


# --- 4.1a 交互式配置 ---


class Prompts:
    def __init__(self, answers: list[str]) -> None:
        self.answers = answers
        self.asked: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.asked.append(prompt)
        return self.answers.pop(0)


def setup_handler(models: list[str], chat_status: int = 200):  # noqa: ANN201
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(f"{req.method} {req.url.path}")
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": m} for m in models]})
        if chat_status != 200:
            return httpx.Response(chat_status, text="nope")
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    return handler, calls


def run_preset(  # noqa: ANN201
    tmp_path: Path,
    answers: list[str],
    models: list[str],
    secret: str = "",
    chat_status: int = 200,
    target: str | None = None,
    login: object | None = None,
):
    """answers 是普通提问的回答(第一个是服务商编号);secret 是密钥输入。"""
    handler, calls = setup_handler(models, chat_status)
    out: list[str] = []
    code = run_setup(
        ask=Prompts(list(answers)),
        ask_secret=lambda p: secret,
        say=out.append,
        config_path=tmp_path / "locket.toml",
        env_path=tmp_path / ".env",
        make_client=lambda url, key, model: OpenAICompatClient(url, model, api_key=key, client=mock_client(handler)),
        target=target,
        login=login,  # type: ignore[arg-type]
    )
    return code, "\n".join(out), calls


def run(tmp_path: Path, answers: list[str], models: list[str], chat_status: int = 200):  # noqa: ANN201
    """自定义地址:answers = [地址, 密钥, 其余回答...]。"""
    return run_preset(
        tmp_path, ["6", answers[0], *answers[2:]], models, secret=answers[1], chat_status=chat_status, target="GLM 5.4"
    )


def test_setup_writes_config_and_env(tmp_path: Path) -> None:
    (tmp_path / "locket.toml").write_text('[asr]\nmodel = "small"\n\n[llm]\nmodel = "old"\n', encoding="utf-8")
    code, out, calls = run(tmp_path, ["https://llm.example.com/v1", "sk-new", "y"], ["glm-4.6", "glm-5.4"])
    assert code == 0, out
    cfg = tomllib.loads((tmp_path / "locket.toml").read_text(encoding="utf-8"))
    assert cfg["asr"]["model"] == "small"
    assert cfg["llm"] == {
        "provider": "custom",
        "base_url": "https://llm.example.com/v1",
        "model": "glm-5.4",
        "api_key_env": "LOCKET_LLM_API_KEY",
        "consent": True,
        "consented": ["custom"],
    }
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "LOCKET_LLM_API_KEY=sk-new" in env_text
    assert "sk-new" not in (tmp_path / "locket.toml").read_text(encoding="utf-8")
    assert "sk-new" not in out
    assert calls == ["GET /v1/models", "POST /v1/chat/completions"]
    if sys.platform != "win32":
        assert stat.S_IMODE((tmp_path / ".env").stat().st_mode) == 0o600


def test_setup_keeps_other_env_entries(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("OTHER=1\nLOCKET_LLM_API_KEY=old\n", encoding="utf-8")
    code, _, _ = run(tmp_path, ["https://llm.example.com/v1", "sk-new", "y"], ["glm-5.4"])
    assert code == 0
    text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "OTHER=1" in text and "LOCKET_LLM_API_KEY=sk-new" in text and "old" not in text


def test_setup_declined_consent_writes_nothing(tmp_path: Path) -> None:
    code, out, _ = run(tmp_path, ["https://llm.example.com/v1", "sk", "n"], ["glm-5.4"])
    assert code != 0
    assert "隐私" in out
    assert not (tmp_path / "locket.toml").exists() and not (tmp_path / ".env").exists()


def test_setup_model_not_found_lets_user_choose(tmp_path: Path) -> None:
    code, out, _ = run(tmp_path, ["https://llm.example.com/v1", "sk", "2", "y"], ["qwen3", "deepseek-v4"])
    assert code == 0, out
    assert "未找到" in out
    assert tomllib.loads((tmp_path / "locket.toml").read_text(encoding="utf-8"))["llm"]["model"] == "deepseek-v4"


def test_setup_chat_failure_writes_nothing(tmp_path: Path) -> None:
    code, out, _ = run(tmp_path, ["https://llm.example.com/v1", "sk"], ["glm-5.4"], chat_status=403)
    assert code != 0
    assert "403" in out
    assert not (tmp_path / "locket.toml").exists()


def test_setup_local_needs_no_consent(tmp_path: Path) -> None:
    code, out, _ = run(tmp_path, ["http://localhost:11434/v1", ""], ["glm-5.4"])
    assert code == 0, out
    cfg = tomllib.loads((tmp_path / "locket.toml").read_text(encoding="utf-8"))
    assert cfg["llm"]["consent"] is False


def test_setup_rejects_bad_url(tmp_path: Path) -> None:
    code, out, _ = run(tmp_path, ["ftp://x", "sk"], [])
    assert code != 0 and "http" in out


def test_update_toml_section_appends_and_replaces(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    update_toml_section(path, "llm", {"model": "a"})
    update_toml_section(path, "llm", {"model": 'b"q', "consent": True})
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data == {"llm": {"model": 'b"q', "consent": True}}


def test_setup_default_preset_is_glm(tmp_path: Path) -> None:
    code, out, calls = run_preset(tmp_path, ["", "y"], ["glm-4.6", "glm-5.4"], secret="sk-glm")
    assert code == 0, out
    llm = tomllib.loads((tmp_path / "locket.toml").read_text(encoding="utf-8"))["llm"]
    assert llm["provider"] == "glm" and llm["base_url"] == "https://open.bigmodel.cn/api/paas/v4"
    assert llm["model"] == "glm-5.4" and llm["api_key_env"] == "LOCKET_KEY_GLM" and llm["consented"] == ["glm"]
    assert "LOCKET_KEY_GLM=sk-glm" in (tmp_path / ".env").read_text(encoding="utf-8")
    assert calls[0] == "GET /api/paas/v4/models"


def test_setup_keeps_earlier_consents(tmp_path: Path) -> None:
    (tmp_path / "locket.toml").write_text('[llm]\nconsented = ["glm"]\n', encoding="utf-8")
    code, out, _ = run_preset(tmp_path, ["2", "y"], ["deepseek-chat", "deepseek-reasoner"], secret="sk-ds")
    assert code == 0, out
    llm = tomllib.loads((tmp_path / "locket.toml").read_text(encoding="utf-8"))["llm"]
    assert llm["provider"] == "deepseek" and llm["model"] == "deepseek-chat"
    assert llm["consented"] == ["glm", "deepseek"]


def test_setup_ollama_asks_no_key_and_no_consent(tmp_path: Path) -> None:
    code, out, _ = run_preset(tmp_path, ["5", "1"], ["qwen3:4b"], secret="should-not-be-used")
    assert code == 0, out
    llm = tomllib.loads((tmp_path / "locket.toml").read_text(encoding="utf-8"))["llm"]
    assert llm["provider"] == "ollama" and llm["consent"] is False and llm["api_key_env"] == ""
    assert not (tmp_path / ".env").exists()


class FakeLogin:
    def __init__(self) -> None:
        self.finished: list[tuple[str, str]] = []

    def start(self, callback_url: str | None) -> tuple[str, str]:
        assert callback_url is None
        return "https://openrouter.ai/auth?x=1", "st"

    def finish(self, state: str, code: str) -> str:
        self.finished.append((state, code))
        return "sk-or-from-login"


def test_setup_openrouter_login_without_key(tmp_path: Path) -> None:
    login = FakeLogin()
    code, out, _ = run_preset(tmp_path, ["4", "the-code", "1", "y"], ["openai/gpt-x", "z/y"], login=login)
    assert code == 0, out
    assert "https://openrouter.ai/auth?x=1" in out
    assert login.finished == [("st", "the-code")]
    assert "LOCKET_KEY_OPENROUTER=sk-or-from-login" in (tmp_path / ".env").read_text(encoding="utf-8")
    assert "sk-or-from-login" not in out


# --- FallbackChatClient ---


def test_fallback_chat_switches_on_llm_error() -> None:
    from locket_server.llm import FallbackChatClient

    primary = FakeChatClient([], fail=True)
    backup = FakeChatClient(["from-backup"])
    client = FallbackChatClient(primary, backup)
    reply = client.chat([{"role": "user", "content": "hi"}])
    assert reply.content == "from-backup"
    assert len(primary.requests) == 1 and len(backup.requests) == 1


def test_fallback_chat_both_fail_preserves_primary_prefix() -> None:
    from locket_server.llm import FallbackChatClient

    class BoomClient:
        def __init__(self, msg: str) -> None:
            self.msg = msg
            self.model = "m"

        def chat(self, messages, tools=None):  # noqa: ANN001, ANN201
            raise LLMError(self.msg)

        def describe(self) -> str:
            return "boom"

    client = FallbackChatClient(
        BoomClient("无法连接 primary: ConnectError"),
        BoomClient("无法连接 backup: TimeoutException"),
    )
    with pytest.raises(LLMError) as err:
        client.chat([{"role": "user", "content": "hi"}])
    msg = str(err.value)
    assert msg.startswith("无法连接 primary:")
    assert "备用模型失败" in msg


def test_fallback_chat_stream_only_falls_back_before_first_delta() -> None:
    from locket_server.llm import FallbackChatClient

    class StreamClient:
        def __init__(self, chunks: list[tuple[str, object]], fail_after: int | None = None) -> None:
            self.chunks = chunks
            self.fail_after = fail_after
            self.model = "s"
            self.called = 0

        def chat(self, messages, tools=None):  # noqa: ANN001, ANN201
            raise LLMError("unused")

        def chat_stream(self, messages, tools=None):  # noqa: ANN001, ANN201
            self.called += 1
            for i, item in enumerate(self.chunks):
                if self.fail_after is not None and i == self.fail_after:
                    raise LLMError("stream boom")
                yield item
            if self.fail_after is not None and self.fail_after >= len(self.chunks):
                raise LLMError("stream boom")

        def describe(self) -> str:
            return "stream"

    # Fail before first delta -> falls back cleanly
    p1 = StreamClient([], fail_after=0)
    b1 = StreamClient([("delta", "hi"), ("reply", ChatReply("hi"))])
    events = list(FallbackChatClient(p1, b1).chat_stream([{"role": "user", "content": "q"}]))
    assert events == [("delta", "hi"), ("reply", ChatReply("hi"))]
    assert p1.called == 1 and b1.called == 1

    # Fail after emitting delta -> does NOT fall back (no spliced output)
    p2 = StreamClient([("delta", "partial")], fail_after=1)
    b2 = StreamClient([("delta", "other"), ("reply", ChatReply("other"))])
    with pytest.raises(LLMError, match="stream boom"):
        list(FallbackChatClient(p2, b2).chat_stream([{"role": "user", "content": "q"}]))
    assert b2.called == 0


def test_empty_content_without_tools_raises_llm_error_and_triggers_fallback() -> None:
    from locket_server.llm import FallbackChatClient

    empty_body = {"choices": [{"message": {"role": "assistant", "content": "   "}}]}
    ok_body = {"choices": [{"message": {"role": "assistant", "content": "recovered"}}]}
    c_empty = OpenAICompatClient("http://p/v1", "m1", client=mock_client(lambda r: httpx.Response(200, json=empty_body)))
    with pytest.raises(LLMError, match="模型返回空内容"):
        c_empty.chat([{"role": "user", "content": "hi"}])

    c_fb = OpenAICompatClient("http://b/v1", "m2", client=mock_client(lambda r: httpx.Response(200, json=ok_body)))
    reply = FallbackChatClient(c_empty, c_fb).chat([{"role": "user", "content": "hi"}])
    assert reply.content == "recovered"

    # Streaming non-SSE JSON empty response also raises
    with pytest.raises(LLMError, match="模型返回空内容"):
        list(c_empty.chat_stream([{"role": "user", "content": "hi"}]))


def test_detect_limits_from_models_and_ollama() -> None:
    def models_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/models":
            return httpx.Response(200, json={
                "data": [{"id": "big-model", "context_length": 200000, "max_output_tokens": 16384}]
            })
        return httpx.Response(404)

    c = OpenAICompatClient("https://api.example.com/v1", "big-model", client=mock_client(models_handler))
    assert c.effective_context_window() == 200000
    assert c.effective_output_tokens() == 16384

    def ollama_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "qwen3:8b"}]})
        if req.url.path == "/api/show":
            return httpx.Response(200, json={"model_info": {"qwen3.context_length": 40960}})
        return httpx.Response(404)

    local = OpenAICompatClient("http://127.0.0.1:11434/v1", "qwen3:8b", client=mock_client(ollama_handler))
    assert local.effective_context_window() == 40960


def test_fallback_structured_errors_whitespace_stream_and_trimming() -> None:
    from locket_server.llm import FallbackChatClient

    # Whitespace-only delta before failure still falls back cleanly
    class WsFailStream:
        model = "p"

        def chat(self, messages, tools=None):  # noqa: ANN001, ANN201
            raise LLMError("POST /chat/completions 返回 HTTP 429: rate limit")

        def chat_stream(self, messages, tools=None):  # noqa: ANN001, ANN201
            yield ("delta", "\n  ")
            raise LLMError("模型返回空内容")

        def describe(self) -> str:
            return "p"

    class OkStream:
        model = "fb-ok"

        def chat(self, messages, tools=None):  # noqa: ANN001, ANN201
            return ChatReply("ok")

        def chat_stream(self, messages, tools=None):  # noqa: ANN001, ANN201
            yield ("delta", "ok")
            yield ("reply", ChatReply("ok"))

        def describe(self) -> str:
            return "fb"

    events = list(FallbackChatClient(WsFailStream(), OkStream()).chat_stream([{"role": "user", "content": "hi"}]))
    assert events[-1][0] == "reply" and events[-1][1].used_fallback is True
    assert events[-1][1].serving_model == "fb-ok"

    # Both failing preserves structured primary_error / fallback_error
    class FailFb:
        model = "fb"
        context_window = 0

        def chat(self, messages, tools=None):  # noqa: ANN001, ANN201
            raise LLMError("无法连接 fb: ConnectError")

        def describe(self) -> str:
            return "fb"

    with pytest.raises(LLMError) as exc:
        FallbackChatClient(WsFailStream(), FailFb()).chat([{"role": "user", "content": "hi"}])
    assert "429" in exc.value.primary_error
    assert "无法连接 fb" in exc.value.fallback_error

    # Small fallback window trims long user content
    seen_len = []

    class CaptureFb:
        model = "small"
        context_window = 1000

        def chat(self, messages, tools=None):  # noqa: ANN001, ANN201
            seen_len.append(len(messages[-1]["content"]))
            return ChatReply("trimmed")

        def describe(self) -> str:
            return "small"

    reply = FallbackChatClient(WsFailStream(), CaptureFb()).chat([
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "A" * 20000},
    ])
    assert reply.used_fallback is True and seen_len[0] < 3000
