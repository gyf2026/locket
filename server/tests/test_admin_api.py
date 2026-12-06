"""管理后台 REST:本人与令牌身份、DNS 重绑定和 CSRF 防护、错误格式、OpenRouter 回调。"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from locket_server.admin import AdminService
from locket_server.admin_api import host_name
from locket_server.app import Runtime, build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.config import load_config
from locket_server.llm import FakeChatClient

W = {"X-Locket-Admin": "1"}


class FakeLogin:
    def __init__(self) -> None:
        self.callbacks: list[str | None] = []

    def start(self, callback_url: str | None) -> tuple[str, str]:
        self.callbacks.append(callback_url)
        return "https://openrouter.ai/auth?x", "st"

    def finish(self, state: str, code: str) -> str:
        from locket_server.providers import LoginError

        if state != "st":
            raise LoginError("登录请求不存在或已使用")
        return "sk-or-abcdefgh1234"


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)
    monkeypatch.setattr("locket_server.app.in_container", lambda: False)
    yield
    os.environ.pop("LOCKET_KEY_OPENROUTER", None)


@pytest.fixture
def rt() -> Iterator[Runtime]:
    runtime = build_runtime(load_config(), asr=FakeASR(), chat=None)
    runtime.chat_factory = lambda c: FakeChatClient() if c.llm.enabled else None
    runtime.admin = AdminService(runtime.store, runtime, login=FakeLogin())
    yield runtime
    runtime.store.close()


def local(rt: Runtime) -> TestClient:
    return TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 1))


def remote(rt: Runtime) -> TestClient:
    return TestClient(create_app(rt), base_url="http://192.168.1.5:8765", client=("192.168.1.9", 1))


def test_host_name() -> None:
    assert host_name("localhost:8765") == "localhost"
    assert host_name("[::1]:8765") == "[::1]"
    assert host_name("127.0.0.1") == "127.0.0.1"


def test_owner_reads_settings(rt: Runtime) -> None:
    r = local(rt).get("/api/admin/settings")
    assert r.status_code == 200 and r.json()["modules"][0]["id"] == "audio"
    assert r.headers["content-type"] == "application/json; charset=utf-8"
    assert local(rt).get("/api/status").headers["content-type"] == "application/json; charset=utf-8"


def test_dns_rebinding_rejected(rt: Runtime) -> None:
    r = local(rt).get("/api/admin/settings", headers={"Host": "evil.example.com"})
    assert r.status_code == 403


def test_write_needs_header_and_same_origin(rt: Runtime) -> None:
    c = local(rt)
    assert c.post("/api/admin/mic", json={"enabled": False}).status_code == 403
    bad = c.post("/api/admin/mic", json={"enabled": False}, headers={**W, "Origin": "https://evil.example.com"})
    assert bad.status_code == 403
    ok = c.post("/api/admin/mic", json={"enabled": False}, headers={**W, "Origin": "http://localhost:8765"})
    assert ok.status_code == 200 and rt.cfg.mic.enabled is False


def test_remote_needs_admin_token(rt: Runtime) -> None:
    c = remote(rt)
    r = c.get("/api/admin/settings")
    assert r.status_code == 401 and r.json()["need_token"] is True
    reader = rt.store.add_token("reader", ["read"])
    assert c.get("/api/admin/settings", headers={"Authorization": f"Bearer {reader}"}).status_code == 403
    agent = rt.store.add_token("agent", ["read", "admin"])
    auth = {"Authorization": f"Bearer {agent}", **W}
    assert c.get("/api/admin/settings", headers=auth).status_code == 200
    r = c.post("/api/admin/llm", json={"provider": "ollama", "model": "q"}, headers=auth)
    assert r.status_code == 403 and r.json()["owner_only"] is True
    r = c.post("/api/admin/forget_range", json={"since": "2026-01-01", "until": "2026-01-02"}, headers=auth)
    assert r.status_code == 403


def test_proxied_loopback_is_remote(rt: Runtime) -> None:
    r = local(rt).get("/api/admin/settings", headers={"X-Forwarded-For": "1.2.3.4"})
    assert r.status_code == 401


def test_consent_error_is_flagged(rt: Runtime) -> None:
    r = local(rt).post(
        "/api/admin/llm", json={"provider": "deepseek", "model": "deepseek-chat", "api_key": "sk-12345678"}, headers=W
    )
    assert r.status_code == 400 and r.json()["consent_required"] is True


def test_bad_json_and_types(rt: Runtime) -> None:
    c = local(rt)
    assert c.post("/api/admin/mic", content=b"not json", headers=W).status_code == 400
    assert c.post("/api/admin/mic", json={"enabled": "yes"}, headers=W).status_code == 400
    assert c.post("/api/admin/forget", json={"ids": "s:1"}, headers=W).status_code == 400


def test_configure_ollama_over_http(rt: Runtime) -> None:
    r = local(rt).post("/api/admin/llm", json={"provider": "ollama", "model": "qwen3:4b"}, headers=W)
    assert r.status_code == 200, r.text
    assert rt.cfg.llm.provider == "ollama" and rt.chat is not None


def test_openrouter_callback_flow(rt: Runtime, tmp_path: Path) -> None:
    c = local(rt)
    r = c.post("/api/admin/llm/openrouter/start", headers=W)
    assert r.status_code == 200 and r.json()["url"].startswith("https://openrouter.ai/auth")
    assert rt.admin is not None
    login = rt.admin._login
    assert login.callbacks == ["http://localhost:8765/oauth/openrouter/callback"]
    r = c.get("/oauth/openrouter/callback?code=abc&state=st", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/#/llm")
    assert "LOCKET_KEY_OPENROUTER=sk-or-abcdefgh1234" in (tmp_path / "data" / ".env").read_text(encoding="utf-8")
    bad = c.get("/oauth/openrouter/callback?code=abc&state=nope", follow_redirects=False)
    assert bad.status_code == 400 and "<script" not in bad.text


def test_openrouter_callback_rejects_remote(rt: Runtime) -> None:
    r = remote(rt).get("/oauth/openrouter/callback?code=abc&state=st", follow_redirects=False)
    assert r.status_code == 400


def test_token_creation_over_http(rt: Runtime) -> None:
    r = local(rt).post("/api/admin/tokens", json={"name": "claude", "scopes": ["read", "admin"]}, headers=W)
    assert r.status_code == 200 and r.json()["token"].startswith("lk_")
    listed = local(rt).get("/api/admin/tokens").json()["items"]
    assert listed[0]["name"] == "claude" and "token" not in listed[0]


def test_memory_endpoints(rt: Runtime) -> None:
    from datetime import UTC, datetime

    sid = rt.store.ensure_source("mic", "mic")
    seg = rt.store.add_segment(sid, None, datetime(2026, 11, 30, 2, tzinfo=UTC), datetime(2026, 11, 30, 2, 0, 5,
                               tzinfo=UTC), "zh", "测试一句话", None)  # fmt: skip
    c = local(rt)
    items = c.get("/api/admin/segments?since=2026-11-30T00:00:00Z&until=2026-11-30T23:00:00Z").json()["items"]
    assert items[0]["text"] == "测试一句话"
    r = c.post("/api/admin/forget", json={"ids": [f"s:{seg}"]}, headers=W)
    assert r.status_code == 200 and r.json()["deleted"]


def test_owner_token_from_docker_host(rt: Runtime) -> None:
    """Docker 里宿主机浏览器的请求来自网关地址;用命令行创建的 owner 令牌登录后可以做本人操作。"""
    owner = rt.store.add_token("me", ["owner"], allow_owner=True)
    c = remote(rt)
    r = c.post("/api/admin/llm", json={"provider": "ollama", "model": "qwen3:4b"},
               headers={"Authorization": f"Bearer {owner}", **W})  # fmt: skip
    assert r.status_code == 200, r.text
    r = c.post("/api/admin/tokens", json={"name": "x", "scopes": ["owner"]}, headers={"Authorization": f"Bearer {owner}", **W})
    assert r.status_code == 400  # 网页不能再创建 owner 令牌


def test_memory_edit_endpoints(rt: Runtime) -> None:
    src = rt.store.ensure_source("locket", "system")
    mid = f"m:{rt.store.add_memory(src, 'summary', '原来的摘要')}"
    c = local(rt)
    r = c.post("/api/admin/memories/update", json={"id": mid, "text": "改过的摘要", "topics": ["新主题"]}, headers=W)
    assert r.status_code == 200, r.text
    assert r.json()["edited_by"] == "owner" and r.json()["tags"]["topic"] == ["新主题"]
    history = c.get(f"/api/admin/memories/history?id={mid}").json()["history"]
    assert history[0]["before"]["text"] == "原来的摘要"
    r = c.post("/api/admin/memories/revert", json={"id": mid, "edit_id": history[0]["id"]}, headers=W)
    assert r.status_code == 200 and r.json()["text"] == "原来的摘要"
    assert c.post("/api/admin/memories/update", json={"id": mid, "text": 5}, headers=W).status_code == 400


def test_portable_archive_roundtrip_and_scopes(rt: Runtime, tmp_path: Path) -> None:
    import json
    import struct
    from datetime import UTC, datetime, timedelta

    from locket_server.store import Store

    start = datetime(2026, 12, 1, tzinfo=UTC)
    desk = rt.store.ensure_source("设备甲", "device")
    system = rt.store.ensure_source("locket", "system")
    rt.store.ensure_source("unrelated", "mic")
    sid = rt.store.add_segment(desk, None, start, start + timedelta(seconds=3), "zh", "周敏明天到北海公园")
    rt.store.set_segment_speaker([f"s:{sid}"], "周敏")
    mid = rt.store.add_memory(system, "conversation", "周敏确认明天出发", covers_from=start,
                              covers_to=start + timedelta(seconds=3), tags={"person": ["周敏"]})
    rt.store.update_memory(f"m:{mid}", "owner", text="周敏确认周六出发")
    rt.store.add_voice_sample("周敏", struct.pack("<ff", 1, 0), 2, "test-model", source="设备甲")
    rt.store.add_token("private-token", {"read"})
    client = local(rt)
    assert client.get("/api/admin/archive/export?scopes=memories").status_code == 403
    package = client.get("/api/admin/archive/export?scopes=memories,voiceprints,settings", headers=W)
    assert package.is_success, package.text
    sections = package.json()["sections"]
    assert "data_dir" not in sections["settings"]
    assert "private-token" not in package.text and "unrelated" not in package.text
    assert client.get("/api/admin/archive/export?scopes=memories&since=2026-12-02", headers=W).json()[
        "sections"]["memories"]["segments"] == []

    target_config = tmp_path / "target.toml"
    target_config.write_text(f'data_dir = "{(tmp_path / "destination").as_posix()}"\n', encoding="utf-8")
    target = build_runtime(load_config(target_config), asr=FakeASR(), chat=FakeChatClient())
    try:
        target.store.ensure_source("existing", "agent")
        target.store.add_memory(1, "observation", "Existing")
        dest = local(target)
        path = "/api/admin/archive/import?"
        headers = {**W, "Content-Type": "application/octet-stream"}
        def restore(params: str, content: bytes = package.content):
            return dest.post(path + params, headers=headers, content=content)

        preview = restore("preview=1")
        assert preview.is_success and preview.json()["memories"] == 1 and preview.json()["voiceprints"] == 1
        result = restore("scopes=memories").json()
        assert result["memories"] == 1 and result["segments"] == 1
        assert not target.store.voice_samples()
        imported = target.store.memories(kinds=["conversation"])[0]
        evidence = target.store.summary_transcript(imported.id)[0]
        assert evidence.speaker_label == "person:周敏" and evidence.speaker_confirmed
        assert target.store.memory_history(imported.id)[0]["before"]["text"] == "周敏确认明天出发"
        assert target.summarizer.pending() == 0
        assert restore("scopes=memories").json()["already_imported"]
        assert restore("scopes=voiceprints").json()["consent_required"]
        assert restore("scopes=voiceprints&consent_voice=1").json()["voiceprints"] == 1
        assert target.store.voice_samples("周敏")[0].source == "设备甲"
        sections["settings"]["retention.audio_hours"] = 72
        payload = json.dumps({"format": "locket-portable", "version": 1, "sections": sections}).encode()
        assert restore("scopes=settings", payload).is_success
        assert target.cfg.audio_hours == 72
    finally:
        target.store.close()


def test_archive_requires_consent_for_new_cloud_endpoint(rt: Runtime) -> None:
    import json

    settings = {"llm.base_url": "https://inference.example.org/v1", "llm.model": "new-model"}
    payload = {"format": "locket-portable", "version": 1, "sections": {"settings": settings}}
    client = local(rt)
    url = "/api/admin/archive/import?"
    headers = {**W, "Content-Type": "application/octet-stream"}
    preview = client.post(url + "preview=1", headers=headers, content=json.dumps(payload))
    assert preview.json()["cloud"] == [settings["llm.base_url"]]
    rejected = client.post(url + "scopes=settings", headers=headers, content=json.dumps(payload))
    assert rejected.status_code == 400 and rejected.json()["consent_required"]
    assert not rt.cfg.llm.enabled
    accepted = client.post(url + "scopes=settings&confirm_cloud=1", headers=headers, content=json.dumps(payload))
    assert accepted.is_success and not accepted.json().get("settings_error")
    assert rt.cfg.llm.base_url == settings["llm.base_url"] and not rt.cfg.llm.api_key_env


def test_natural_language_correction_learns_and_can_be_undone(rt: Runtime) -> None:
    from datetime import UTC, datetime, timedelta

    start = datetime.now(UTC) - timedelta(minutes=12)
    source = rt.store.ensure_source("source", "mic")
    system = rt.store.ensure_source("locket", "system")
    original = "周六去青鱼公园见张伟。"
    sid = rt.store.add_segment(source, None, start, start + timedelta(seconds=5), "zh", original)
    mid = rt.store.add_memory(system, "conversation", "周六去青鱼公园见张伟。", title="青鱼公园",
                              covers_from=start, covers_to=start + timedelta(seconds=5),
                              tags={"person": ["张伟"], "keyword": ["青鱼公园"]})
    chat = FakeChatClient([
        '{"text":"周六去清屿公园见张伟。","title":"清屿公园","keywords":["清屿公园"],'
        '"corrections":[["青鱼公园","清屿公园"],["张伟","虚构人名"]]}',
        '{"summary":"下周继续在清屿公园见面。"}',
    ])
    rt.summarizer.chat = chat
    rt.store.set_job("summarize", start, str(sid))
    client = local(rt)
    body = {"id": f"m:{mid}", "note": "公园叫清屿公园，改正名字。"}
    corrected = client.post("/api/admin/memories/correct", json=body, headers=W)
    assert corrected.is_success, corrected.text
    assert corrected.json()["title"] == "清屿公园" and corrected.json()["tags"]["person"] == ["张伟"]
    assert rt.store.learned_corrections() == [("青鱼公园", "清屿公园")]
    assert rt.store.get_items([f"s:{sid}"])[0].text == original
    assert original in chat.requests[0]["messages"][1]["content"]

    second = start + timedelta(minutes=5)
    rt.store.add_segment(source, None, second, second + timedelta(seconds=5), "zh", "下周到青鱼公园见面")
    assert rt.summarizer.run_summary(datetime.now(UTC)) == 1
    assert "青鱼公园 → 清屿公园" in chat.requests[1]["messages"][1]["content"]

    history = client.get(f"/api/admin/memories/history?id=m:{mid}").json()["history"]
    restored = client.post("/api/admin/memories/revert", json={"id": f"m:{mid}", "edit_id": history[0]["id"]}, headers=W)
    assert restored.is_success and restored.json()["text"] == original
    assert rt.store.learned_corrections() == []
    assert client.post("/api/admin/memories/correct", json={"id": f"s:{sid}", "note": "试一下"}, headers=W).status_code == 400


def test_late_model_result_does_not_replace_concurrent_edit(rt: Runtime) -> None:
    source = rt.store.ensure_source("locket", "system")
    mid = f'm:{rt.store.add_memory(source, "observation", "明天去车站")}'
    class ConcurrentChat(FakeChatClient):
        def chat(self, messages, tools=None):
            rt.store.update_memory(mid, "owner", text="手动留下的版本")
            return super().chat(messages, tools)

    rt.summarizer.chat = ConcurrentChat(['{"text":"后天去车站"}'])
    response = local(rt).post("/api/admin/memories/correct", headers=W, json={"id": mid, "note": "改成后天"})
    assert response.status_code == 400 and "已经被修改" in response.json()["error"]
    assert rt.store.get_items([mid])[0].text == "手动留下的版本"
    assert len(rt.store.memory_history(mid)) == 1
