"""AdminService:权限(admin 与 owner)、配置修改立即生效、密钥不外泄、失败时不改文件。"""

from __future__ import annotations

import os
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest

from locket_server.admin import OWNER, AdminService, OwnerOnly
from locket_server.app import Runtime, build_runtime
from locket_server.asr import FakeASR
from locket_server.config import ConsentRequired, load_config
from locket_server.llm import ChatReply, FakeChatClient, LLMError
from locket_server.service import InvalidInput, PermissionDenied
from locket_server.store import Principal

AGENT = Principal("claude", frozenset({"read", "admin"}))
READER = Principal("reader", frozenset({"read"}))


class FakeLLM:
    def __init__(self, url: str, key: str | None, model: str, models: list[str], calls: list[tuple]) -> None:
        self.url, self.key, self.model, self.models, self.calls = url, key, model, models, calls

    def list_models(self) -> list[str]:
        self.calls.append(("models", self.url, self.key))
        if self.key == "bad":
            raise LLMError("HTTP 401")
        return self.models

    def chat(self, messages: list, tools: list | None = None) -> ChatReply:
        self.calls.append(("chat", self.url, self.model))
        return ChatReply("OK")


class FakeLogin:
    def start(self, callback_url: str | None) -> tuple[str, str]:
        return f"https://openrouter.ai/auth?cb={callback_url}", "st"

    def finish(self, state: str, code: str) -> str:
        if state != "st":
            from locket_server.providers import LoginError

            raise LoginError("state 不对")
        return "sk-or-1234567890"


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)
    monkeypatch.setattr("locket_server.app.in_container", lambda: False)
    (tmp_path / "locket.toml").write_text("# 用户的注释\n[asr]\nmodel = \"small\"\n", encoding="utf-8")
    yield
    for key in list(os.environ):
        if key.startswith("LOCKET_KEY_"):
            os.environ.pop(key)


@pytest.fixture
def rt() -> Iterator[Runtime]:
    runtime = build_runtime(load_config(), asr=FakeASR(), chat=None)
    runtime.asr_factory = lambda c: FakeASR()
    runtime.chat_factory = lambda c: FakeChatClient() if c.llm.enabled else None
    yield runtime
    runtime.store.close()


@pytest.fixture
def calls() -> list[tuple]:
    return []


@pytest.fixture
def admin(rt: Runtime, calls: list[tuple]) -> AdminService:
    models = ["glm-4.6", "glm-5.4", "deepseek-chat", "qwen3:4b"]
    return AdminService(
        rt.store, rt, make_client=lambda url, key, model: FakeLLM(url, key, model, models, calls), login=FakeLogin()
    )


def config_text(tmp_path: Path) -> str:
    return (tmp_path / "locket.toml").read_text(encoding="utf-8")


def test_settings_have_modules_presets_and_no_secrets(admin: AdminService) -> None:
    os.environ["LOCKET_KEY_GLM"] = "sk-secret-abcd1234"
    s = admin.get_settings(AGENT)
    assert {m["id"]: m["state"] for m in s["modules"]} == {"audio": "available", "image": "planned", "video": "planned"}
    glm = next(p for p in s["llm"]["presets"] if p["id"] == "glm")
    assert glm["key"] == {"set": True, "hint": "••••1234"}
    assert s["llm"]["default"] == "glm"
    assert "sk-secret" not in repr(s)
    assert s["sources"]["mic"]["enabled"] is False


def test_reader_cannot_read_settings(admin: AdminService) -> None:
    with pytest.raises(PermissionDenied):
        admin.get_settings(READER)


def test_agent_can_toggle_mic_and_is_logged(admin: AdminService, rt: Runtime, tmp_path: Path) -> None:
    assert admin.get_settings(AGENT)["sources"]["mic"]["auto_start"] is False
    admin.set_mic(AGENT, enabled=True)
    assert rt.cfg.mic.enabled is True
    assert rt.cfg.mic.auto_start is False
    admin.set_mic(AGENT, auto_start=True)
    assert rt.cfg.mic.auto_start is True
    assert tomllib.loads(config_text(tmp_path))["sources"]["mic"]["enabled"] is True
    assert tomllib.loads(config_text(tmp_path))["sources"]["mic"]["auto_start"] is True
    assert "# 用户的注释" in config_text(tmp_path)
    admin.pause_listening(AGENT, True)
    assert rt.sources is not None and rt.sources.paused
    log = admin.admin_log(AGENT)
    assert [e["action"] for e in log] == ["pause_listening", "set_mic", "set_mic"] and log[0]["actor"] == "claude"


def test_agent_cannot_do_owner_things(admin: AdminService) -> None:
    with pytest.raises(OwnerOnly, match="管理后台"):
        admin.configure_llm(AGENT, "glm", "glm-5.4", api_key="sk-x", consent=True)
    with pytest.raises(OwnerOnly):
        admin.add_token(AGENT, "evil", ["read", "admin"])
    with pytest.raises(OwnerOnly):
        admin.openrouter_start(AGENT, "http://localhost:1/cb")


def test_owner_configures_cloud_llm(admin: AdminService, rt: Runtime, tmp_path: Path) -> None:
    result = admin.configure_llm(OWNER, "glm", "glm-5.4", api_key="sk-glm-12345678", consent=True)
    assert result["ok"]
    llm = tomllib.loads(config_text(tmp_path))["llm"]
    assert llm["provider"] == "glm" and llm["base_url"] == "https://open.bigmodel.cn/api/paas/v4"
    assert llm["api_key_env"] == "LOCKET_KEY_GLM" and llm["consent"] is True and llm["consented"] == ["glm"]
    assert "LOCKET_KEY_GLM=sk-glm-12345678" in (tmp_path / ".env").read_text(encoding="utf-8")
    assert "sk-glm" not in config_text(tmp_path)
    assert rt.chat is not None and rt.summarizer.chat is rt.chat
    assert all("sk-glm" not in e["detail"] for e in admin.admin_log(OWNER))


def test_cloud_llm_without_consent_changes_nothing(admin: AdminService, rt: Runtime, tmp_path: Path) -> None:
    before = config_text(tmp_path)
    with pytest.raises(ConsentRequired):
        admin.configure_llm(OWNER, "deepseek", "deepseek-chat", api_key="sk-ds-12345678", consent=False)
    assert config_text(tmp_path) == before and rt.chat is None
    assert not (tmp_path / ".env").exists()


def test_cloud_llm_needs_a_key(admin: AdminService) -> None:
    with pytest.raises(InvalidInput, match="Key"):
        admin.configure_llm(OWNER, "openai", "gpt-x", consent=True)


def test_ollama_needs_no_key_or_consent(admin: AdminService, rt: Runtime) -> None:
    admin.configure_llm(OWNER, "ollama", "qwen3:4b")
    assert rt.cfg.llm.provider == "ollama" and rt.cfg.llm.is_local and rt.chat is not None


def test_agent_switches_only_to_consented_providers(admin: AdminService, rt: Runtime) -> None:
    admin.configure_llm(OWNER, "glm", "glm-5.4", api_key="sk-glm-12345678", consent=True)
    admin.configure_llm(OWNER, "deepseek", "deepseek-chat", api_key="sk-ds-12345678", consent=True)
    admin.use_llm(AGENT, "glm")
    assert rt.cfg.llm.provider == "glm" and rt.cfg.llm.model == "glm-5.4"  # 用推荐名匹配
    with pytest.raises(OwnerOnly, match="隐私"):
        admin.use_llm(AGENT, "openai", "gpt-x")
    admin.use_llm(AGENT, "ollama", "qwen3:4b")
    assert rt.cfg.llm.provider == "ollama"


def test_agent_switch_requires_key(admin: AdminService, rt: Runtime, tmp_path: Path) -> None:
    (tmp_path / "locket.toml").write_text('[llm]\nconsented = ["openrouter"]\n', encoding="utf-8")
    rt.cfg = load_config()
    with pytest.raises(OwnerOnly, match="Key"):
        admin.use_llm(AGENT, "openrouter", "x/y")


def test_list_models_and_test_use_given_key(admin: AdminService, calls: list[tuple], tmp_path: Path) -> None:
    models = admin.list_llm_models(OWNER, "deepseek", api_key="sk-try")
    assert "deepseek-chat" in models["models"] and models["suggested"] == "deepseek-chat"
    assert calls[-1] == ("models", "https://api.deepseek.com/v1", "sk-try")
    assert admin.test_llm(OWNER, "deepseek", "deepseek-chat", api_key="sk-try")["reply"] == "OK"
    assert not (tmp_path / ".env").exists()
    with pytest.raises(OwnerOnly):
        admin.list_llm_models(AGENT, "deepseek", api_key="sk-try")
    with pytest.raises(InvalidInput, match="401"):
        admin.list_llm_models(OWNER, "deepseek", api_key="bad")


def test_openrouter_login_saves_key(admin: AdminService, tmp_path: Path) -> None:
    url = admin.openrouter_start(OWNER, "http://localhost:8765/oauth/openrouter/callback")["url"]
    assert "cb=http://localhost:8765" in url
    result = admin.openrouter_finish(OWNER, "st", "code")
    assert result["key"] == {"set": True, "hint": "••••7890"}
    assert "LOCKET_KEY_OPENROUTER=sk-or-1234567890" in (tmp_path / ".env").read_text(encoding="utf-8")
    with pytest.raises(InvalidInput):
        admin.openrouter_finish(OWNER, "wrong", "code")


def test_apply_failure_restores_file(admin: AdminService, rt: Runtime, tmp_path: Path) -> None:
    before = config_text(tmp_path)

    def boom(c: object) -> FakeASR:
        raise RuntimeError("模型损坏")

    rt.asr_factory = boom  # type: ignore[assignment]
    with pytest.raises(InvalidInput, match="模型损坏"):
        admin.set_asr_local(AGENT, "base")
    assert config_text(tmp_path) == before and rt.cfg.asr.model == "small"


def test_asr_local_model_validated(admin: AdminService, rt: Runtime) -> None:
    with pytest.raises(InvalidInput):
        admin.set_asr_local(AGENT, "gigantic")
    admin.set_asr_local(AGENT, "base", language="zh")
    assert rt.cfg.asr.model == "base" and rt.cfg.asr.language == "zh"


def test_cloud_asr_flow(admin: AdminService, rt: Runtime) -> None:
    with pytest.raises(OwnerOnly):
        admin.use_asr(AGENT, "cloud")  # 还没配置
    admin.configure_asr_cloud(OWNER, "openai", "whisper-1", api_key="sk-oa-12345678", consent=True)
    assert rt.cfg.asr.provider == "cloud" and rt.cfg.asr.cloud.api_key_env == "LOCKET_KEY_OPENAI"
    admin.use_asr(AGENT, "local")
    assert rt.cfg.asr.provider == "local"
    admin.use_asr(AGENT, "cloud")
    assert rt.cfg.asr.provider == "cloud"


def test_tokens(admin: AdminService, rt: Runtime) -> None:
    created = admin.add_token(OWNER, "claude", ["read", "admin"])
    assert created["token"].startswith("lk_") and "mcpServers" in created["mcp_stdio"]
    assert rt.store.verify_token(created["token"]) is not None
    with pytest.raises(InvalidInput):
        admin.add_token(OWNER, "x", ["owner"])
    assert [t["name"] for t in admin.list_tokens(OWNER)] == ["claude"]
    assert admin.list_tokens(AGENT) == []  # Agent 只看得到自己创建的接入(需求 25.6)
    admin.revoke_token(OWNER, "claude")
    assert rt.store.verify_token(created["token"]) is None
    again = admin.add_token(OWNER, "claude", ["read"])  # 吊销后名称仍被占用,自动加序号
    assert again["name"] == "claude-2"
    assert set(again["clients"]) >= {"kiro", "claude-code", "cursor", "vscode", "codex", "other"}
    assert again["token"] in again["clients"]["claude-code"]["command"]


def test_device_approve_unknown_code(admin: AdminService) -> None:
    with pytest.raises(InvalidInput):
        admin.approve_device(AGENT, "000000")


def test_general_settings(admin: AdminService, rt: Runtime) -> None:
    admin.set_general(AGENT, summarize_interval_minutes=5, audio_hours=48)
    assert rt.cfg.summarize_interval_minutes == 5 and rt.cfg.audio_hours == 48
    with pytest.raises(InvalidInput):
        admin.set_general(AGENT, audio_hours=0)


def test_semantic_search_settings(admin: AdminService, rt: Runtime, tmp_path: Path) -> None:
    """需求 23.2:运行时有语义检索;关闭和打开写入配置并立即生效,打开时开始下载模型。"""
    sem = rt.semantic
    assert sem is not None and rt.service.semantic is sem
    started: list[str] = []
    sem.start_download = lambda endpoint: started.append(endpoint)  # type: ignore[method-assign]
    assert admin.search_status(AGENT)["state"] == "missing"
    admin.set_search(AGENT, False)
    assert "semantic = false" in config_text(tmp_path) and sem.enabled is False
    assert admin.search_status(AGENT)["state"] == "off"
    admin.set_search(AGENT, True)
    assert sem.enabled is True and started == [""]
    admin.download_search_model(AGENT)
    assert started == ["", ""]
    assert admin.get_settings(AGENT)["search"]["semantic"] is True


class FakeAutostart:
    def __init__(self) -> None:
        self.installed = False
        self.stopped: list[bool] = []

    def install(self) -> None:
        self.installed = True

    def uninstall(self, stop: bool = True) -> None:
        self.installed = False
        self.stopped.append(stop)

    def status(self) -> dict:
        return {"supported": True, "installed": self.installed, "running": False, "log_file": "x.log"}


def test_autostart_toggle(rt: Runtime) -> None:
    """需求 24.3:本人在管理后台开关;关闭时不停止正在运行的服务自己。"""
    fake = FakeAutostart()
    admin = AdminService(rt.store, rt, autostart=lambda: fake)
    assert admin.autostart_status(AGENT)["installed"] is False
    with pytest.raises(OwnerOnly):
        admin.set_autostart(AGENT, True)
    assert admin.set_autostart(OWNER, True)["installed"] is True
    admin.set_autostart(OWNER, False)
    assert fake.stopped == [False]
    container = AdminService(rt.store, rt, autostart=lambda: None)
    assert container.autostart_status(AGENT)["supported"] is False
    with pytest.raises(InvalidInput):
        container.set_autostart(OWNER, True)


def test_pause_one_input_or_all(admin: AdminService, rt: Runtime) -> None:
    """需求 26:可以分别暂停;不指定来源时是全部。"""
    rt.ingest.open("phone-a", "device")
    rt.ingest.open("phone-b", "device")
    assert rt.sources is not None
    r = admin.pause_listening(AGENT, True, source="phone-a")
    names = {s["name"]: s for s in r["sources"]}
    assert names["phone-a"]["paused"] is True and names["phone-b"]["paused"] is False
    assert rt.sources.paused is False  # 电脑麦克风不受影响
    admin.pause_listening(AGENT, True, source="mic")
    assert rt.sources.paused is True and rt.ingest.is_paused("phone-b") is False
    admin.pause_listening(AGENT, False, source="mic")
    admin.pause_listening(AGENT, False, source="phone-a")
    r = admin.pause_listening(AGENT, True)  # 全部
    assert rt.sources.paused and rt.ingest.is_paused("phone-a") and rt.ingest.is_paused("phone-b")
    assert all(s["paused"] for s in r["sources"])
    admin.pause_listening(AGENT, False)
    assert not rt.sources.paused and not rt.ingest.is_paused("phone-a")


def test_pause_unknown_source_lists_choices(admin: AdminService, rt: Runtime) -> None:
    rt.ingest.open("phone-a", "device")
    with pytest.raises(InvalidInput, match="phone-a"):
        admin.pause_listening(AGENT, True, source="nope")


def test_inputs_list_includes_mic_and_known_devices(admin: AdminService, rt: Runtime) -> None:
    rt.store.ensure_source("pendant", "device")  # 以前连过,现在不在线
    rt.ingest.open("phone-a", "device")
    inputs = {s["name"]: s for s in admin.input_sources(AGENT)}
    assert {"mic", "pendant", "phone-a"} <= set(inputs)
    assert inputs["phone-a"]["online"] is True and inputs["pendant"]["online"] is False
    assert admin.get_settings(AGENT)["sources"]["inputs"]


def test_set_merge(admin: AdminService, rt: Runtime, tmp_path: Path) -> None:
    """需求 27.2:开关和阈值写入配置,立即生效。"""
    assert rt.ingest.pipeline.merge is not None and rt.ingest.pipeline.merge.enabled
    assert admin.get_settings(AGENT)["sources"]["merge"] == {"enabled": True, "min_similarity": 0.6}
    admin.set_merge(AGENT, enabled=False, min_similarity=0.8)
    assert tomllib.loads(config_text(tmp_path))["sources"]["merge"] == {"enabled": False, "min_similarity": 0.8}
    assert rt.ingest.pipeline.merge is not None
    assert (rt.ingest.pipeline.merge.enabled, rt.ingest.pipeline.merge.min_similarity) == (False, 0.8)
    with pytest.raises(InvalidInput):
        admin.set_merge(AGENT, min_similarity=0.99)
    with pytest.raises(InvalidInput):
        admin.set_merge(AGENT)
