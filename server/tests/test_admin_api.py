"""管理后台 REST:本人与令牌身份、DNS 重绑定和 CSRF 防护、错误格式、OpenRouter 回调。"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from locket_server.admin import AdminService
from locket_server.admin_api import host_name
from locket_server.app import Runtime, build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.config import SESSION_COOKIE, hash_password, load_config, make_session
from locket_server.llm import FakeChatClient
from locket_server.store import Principal
from locket_server.timeutil import utcnow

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
    settings = c.get("/api/admin/settings", headers=auth)
    assert settings.status_code == 200
    assert set(settings.json()["model_configured"]) == {"ask", "organize", "summary"}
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


def test_require_token_keeps_owner_login_and_openrouter(rt: Runtime) -> None:
    client = local(rt)
    path = "/api/admin/access/require_token"
    assert client.post(path, headers=W).status_code == 401
    owner = rt.store.add_token("console-owner", ["owner"], allow_owner=True)
    headers = {**W, "Authorization": f"Bearer {owner}"}
    assert client.post(path, headers=headers).status_code == 200
    assert client.get("/api/admin/session").status_code == 401
    assert client.get("/api/admin/session", headers=headers).status_code == 200
    callback = "/oauth/openrouter/callback?code=abc&state=st"
    assert client.get(callback, follow_redirects=False).status_code == 400
    assert client.post("/api/admin/llm/openrouter/start", headers=headers).status_code == 200
    assert client.get(callback, follow_redirects=False).status_code == 303
    assert client.get(callback, follow_redirects=False).status_code == 400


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


def test_segment_has_audio_and_audio_endpoint(rt: Runtime) -> None:
    from datetime import UTC, datetime, timedelta

    from locket_server.audio import write_wav

    src = rt.store.ensure_source("mic", "mic")
    sys_src = rt.store.ensure_source("locket", "system")
    t0 = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)
    pcm = b"\x01\x00" * 1600
    wav_name = "test_seg.wav"
    write_wav(rt.store.audio_dir / wav_name, pcm)
    aid = rt.store.add_audio(src, wav_name, t0, 0.1)
    seg_with_audio = rt.store.add_segment(src, aid, t0, t0 + timedelta(seconds=1), "zh", "有录音的句子")
    seg_without_audio = rt.store.add_segment(src, None, t0 + timedelta(seconds=2), t0 + timedelta(seconds=3), "zh", "没录音的句子")

    # Path traversal audio row should be rejected
    outside = rt.store.audio_dir.parent / "outside.wav"
    outside.write_bytes(b"RIFFevil")
    bad_aid = rt.store.add_audio(src, "../outside.wav", t0, 0.1)
    seg_traversal = rt.store.add_segment(src, bad_aid, t0 + timedelta(seconds=4), t0 + timedelta(seconds=5), "zh", "越界路径")

    mid = rt.store.add_memory(
        sys_src, "conversation", "对话摘要", covers_from=t0, covers_to=t0 + timedelta(seconds=6), source_ids=[src],
    )

    c = local(rt)
    segs = c.get("/api/admin/segments?since=2026-11-30T09:00:00Z&until=2026-11-30T11:00:00Z").json()["items"]
    by_id = {item["id"]: item for item in segs}
    assert by_id[f"s:{seg_with_audio}"]["has_audio"] is True
    assert by_id[f"s:{seg_without_audio}"]["has_audio"] is False

    conv = c.get(f"/api/admin/conversation?id=m:{mid}").json()
    assert "has_audio" not in conv["memory"]
    assert {t["id"]: t["has_audio"] for t in conv["transcript"]}[f"s:{seg_with_audio}"] is True

    searched = c.get("/api/admin/search?q=有录音的句子&kind=segment").json()["items"]
    assert searched[0]["has_audio"] is True

    # GET /api/admin/audio/{segment_id}
    audio_resp = c.get(f"/api/admin/audio/s:{seg_with_audio}")
    assert audio_resp.status_code == 200
    assert audio_resp.headers["content-type"].startswith("audio/wav")
    assert audio_resp.headers["cache-control"] == "no-store"
    assert audio_resp.headers["x-content-type-options"] == "nosniff"
    assert audio_resp.content == (rt.store.audio_dir / wav_name).read_bytes()

    assert c.get(f"/api/admin/audio/s:{seg_without_audio}").status_code == 400
    assert c.get(f"/api/admin/audio/s:{seg_traversal}").status_code == 400
    assert c.get("/api/admin/audio/s:999999").status_code == 400
    assert c.get("/api/admin/audio/m:1").status_code == 400
    assert c.get("/api/admin/audio/bad").status_code == 400

    rc = remote(rt)
    assert rc.get(f"/api/admin/audio/s:{seg_with_audio}").status_code == 401
    admin_only = rt.store.add_token("admin-only", ["admin"])
    assert rc.get(f"/api/admin/audio/s:{seg_with_audio}", headers={"Authorization": f"Bearer {admin_only}"}).status_code == 403
    read_admin = rt.store.add_token("reader-admin", ["read", "admin"])
    assert rc.get(f"/api/admin/audio/s:{seg_with_audio}", headers={"Authorization": f"Bearer {read_admin}"}).status_code == 200


def test_admin_ask_endpoint(rt: Runtime) -> None:
    import json
    from datetime import UTC, datetime, timedelta

    c = local(rt)
    # Fails when chat is not enabled
    no_chat = c.post("/api/admin/ask", json={"question": "今天聊了什么？"}, headers=W)
    assert no_chat.status_code == 400 and "启用" in no_chat.json()["error"]

    # Validation & auth checks
    rt.chat = FakeChatClient(["直接回答。"])
    assert c.post("/api/admin/ask", json={"question": "今天聊了什么？"}).status_code == 403
    assert c.post("/api/admin/ask", json={"question": "   "}, headers=W).status_code == 400
    assert c.post("/api/admin/ask", json={"question": "x" * 2001}, headers=W).status_code == 400
    assert c.post("/api/admin/ask", json={"question": "ok", "history": "bad"}, headers=W).status_code == 400

    rc = remote(rt)
    admin_only = rt.store.add_token("admin-only", ["admin"])
    assert rc.post(
        "/api/admin/ask",
        json={"question": "hi"},
        headers={"Authorization": f"Bearer {admin_only}", **W},
    ).status_code == 403

    # History sanitization (max 24 items, role in user/assistant, content capped to 4000 chars)
    long_text = "a" * 4500
    raw_history = [
        {"role": "system", "content": "ignore me"},
        {"role": "user", "content": 123},
        *[{"role": "user" if i % 2 == 0 else "assistant", "content": f"msg-{i}-{long_text}"} for i in range(30)],
    ]
    r = c.post("/api/admin/ask", json={"question": "总结一下", "history": raw_history}, headers=W)
    assert r.status_code == 200
    assert r.json() == {"answer": "直接回答。", "citations": [], "pending_delete": [], "pending_range": None}
    sent_messages = rt.chat.requests[0]["messages"]
    # 1 system prompt + 24 sanitized history + 1 user question
    assert len(sent_messages) == 26
    assert sent_messages[1]["content"].startswith("msg-6-")
    assert len(sent_messages[1]["content"]) == 4000

    # Tool-call returning pending_delete without deleting
    from locket_server.llm import ChatReply, ToolCall

    sys_src = rt.store.ensure_source("locket", "system")
    t0 = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)
    mid = f"m:{rt.store.add_memory(sys_src, 'observation', '要删除的观察', created_at=t0 + timedelta(minutes=1))}"
    rt.chat = FakeChatClient([
        ChatReply(None, [ToolCall("c1", "propose_delete", {"ids": [mid]})]),
        "已为你列出待确认删除的记忆。",
    ])
    res = c.post("/api/admin/ask", json={"question": "删掉那条观察"}, headers=W)
    assert res.status_code == 200
    data = res.json()
    assert data["answer"] == "已为你列出待确认删除的记忆。"
    assert [i["id"] for i in data["pending_delete"]] == [mid]
    assert rt.store.get_items([mid])  # Not deleted yet


def test_admin_ask_model_failure_is_an_error(rt: Runtime) -> None:
    """模型失败时 /ask 返回 502 upstream_error,而不是 200 加一句「模型调用失败」。"""
    c = local(rt)
    rt.chat = FakeChatClient(fail=True)
    r = c.post("/api/admin/ask", json={"question": "今天聊了什么？"}, headers=W)
    assert r.status_code == 502
    body = r.json()
    assert body["code"] == "upstream_error"
    assert body["retry"] is True
    assert "模型调用失败" in body["error"]


def test_admin_ingest_endpoint(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    import io
    import wave

    import locket_server.admin_api as admin_api_mod

    rt.ingest.pipeline.asr = FakeASR(["上传的测试转写", "第二段转写"])
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x20" * 16000)
    wav_bytes = buf.getvalue()

    c = local(rt)
    assert c.post("/api/admin/ingest?filename=a.wav", content=wav_bytes).status_code == 403
    assert c.post(
        "/api/admin/ingest?filename=a.wav",
        content=wav_bytes,
        headers={**W, "Content-Type": "application/json"},
    ).status_code == 400
    assert c.post(
        "/api/admin/ingest?filename=a.wav",
        content=b"",
        headers={**W, "Content-Type": "application/octet-stream"},
    ).status_code == 400

    rc = remote(rt)
    read_admin = rt.store.add_token("read-admin", ["read", "admin"])
    assert c.get("/api/admin/session").json()["can_delete_day"] is True
    assert rc.get("/api/admin/session", headers={"Authorization": f"Bearer {read_admin}"}).json()["can_delete_day"] is False
    assert rc.post(
        "/api/admin/ingest?filename=a.wav",
        content=wav_bytes,
        headers={"Authorization": f"Bearer {read_admin}", **W, "Content-Type": "application/octet-stream"},
    ).status_code == 403

    # Size limit check (413)
    monkeypatch.setattr(admin_api_mod, "MAX_INGEST_BYTES", 1024)
    too_big = c.post(
        "/api/admin/ingest?filename=big.wav",
        content=wav_bytes,
        headers={**W, "Content-Type": "application/octet-stream"},
    )
    assert too_big.status_code == 413

    monkeypatch.setattr(admin_api_mod, "MAX_INGEST_BYTES", 50 * 1024 * 1024)
    monkeypatch.setattr(admin_api_mod, "MAX_INGEST_PCM_BYTES", 1024)
    too_long = c.post(
        "/api/admin/ingest?filename=long.wav",
        content=wav_bytes,
        headers={**W, "Content-Type": "application/octet-stream"},
    )
    assert too_long.status_code == 400 and "时长" in too_long.json()["error"]

    monkeypatch.setattr(admin_api_mod, "MAX_INGEST_PCM_BYTES", 256 * 1024 * 1024)
    ok = c.post(
        "/api/admin/ingest?filename=../dir/会议录音.wav",
        content=wav_bytes,
        headers={**W, "Content-Type": "application/octet-stream"},
    )
    assert ok.status_code == 200, ok.text
    result = ok.json()
    assert result["queued"] and result["queued_segments"] == 1
    assert result["filename"] == "会议录音.wav"
    assert result["transcript_date"]
    silent = c.post(
        "/api/admin/ingest?filename=silent.wav",
        content=wav_bytes[:44] + bytes(len(wav_bytes) - 44),
        headers={**W, "Content-Type": "application/octet-stream"},
    )
    assert silent.json() == {
        "queued": False, "queued_segments": 0, "filename": "silent.wav", "transcript_date": None,
    }
    assert rt.ingest.pipeline.drain(timeout_s=5.0)
    assert rt.store.segments_after(0)[0].source == "file:会议录音.wav"

    # Unknown extension falls back to .wav
    fallback = c.post(
        "/api/admin/ingest?filename=clip.exe",
        content=wav_bytes,
        headers={**W, "Content-Type": "application/octet-stream"},
    )
    assert fallback.status_code == 200 and fallback.json()["filename"] == "clip.wav"


def test_admin_events_sse_endpoint(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import json

    rc = remote(rt)
    assert rc.get("/api/admin/events").status_code == 401
    read_only = rt.store.add_token("reader", ["read"])
    assert rc.get("/api/admin/events", headers={"Authorization": f"Bearer {read_only}"}).status_code == 403
    admin_only = rt.store.add_token("admin-only", ["admin"])
    assert rc.get("/api/admin/events", headers={"Authorization": f"Bearer {admin_only}"}).status_code == 403

    # Make sleep advance monotonic clock and stop cleanly on 3rd iteration so we verify:
    # 1) immediate data event, 2) keepalive when unchanged after 15s, 3) new data event on state change
    real_sleep = asyncio.sleep
    sleeps = 0
    fake_now = 100.0
    monkeypatch.setattr("locket_server.admin_api.time.monotonic", lambda: fake_now)

    async def step_sleep(delay: float) -> None:
        nonlocal sleeps, fake_now
        sleeps += 1
        if sleeps == 1:
            fake_now += 16.0  # Trigger keepalive on unchanged snapshot
        elif sleeps == 2:
            fake_now += 2.0
            sid = rt.store.ensure_source("sse-change", "agent")
            rt.store.add_memory(sid, "observation", "新记忆触发SSE变化")
        else:
            await real_sleep(0)
            raise asyncio.CancelledError
        await real_sleep(0)

    monkeypatch.setattr("locket_server.admin_api.asyncio.sleep", step_sleep)

    c = local(rt)
    with c.stream("GET", "/api/admin/events") as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        assert resp.headers["cache-control"] == "no-cache"
        assert resp.headers["x-accel-buffering"] == "no"
        lines = [line for line in resp.iter_lines() if line]
    assert len(lines) == 3
    assert lines[0].startswith("data: ")
    assert lines[1] == ": keepalive"
    assert lines[2].startswith("data: ")
    payload = json.loads(lines[0].removeprefix("data: "))
    assert set(payload) == {"status", "organize", "asr_downloads", "search"}
    payload2 = json.loads(lines[2].removeprefix("data: "))
    assert payload2["status"]["counts"]["observations"] > payload["status"]["counts"]["observations"]


def test_admin_events_disconnects_when_token_is_revoked(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    token = rt.store.add_token("live-admin", ["admin", "read"])
    real_sleep = asyncio.sleep

    async def revoke_after_snapshot(delay: float) -> None:
        rt.store.revoke_token("live-admin")
        await real_sleep(0)

    monkeypatch.setattr("locket_server.admin_api.asyncio.sleep", revoke_after_snapshot)
    with remote(rt).stream("GET", "/api/admin/events", headers={"Authorization": f"Bearer {token}"}) as response:
        assert response.status_code == 200
        assert sum(line.startswith("data: ") for line in response.iter_lines()) == 1


def test_admin_events_share_one_snapshot_between_connections(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    """多个页面同时开着状态流时,同一时刻只算一次状态;每条连接仍各自验令牌。"""
    import asyncio

    calls = 0
    real = rt.service.get_status

    def counted(p):  # noqa: ANN001, ANN202
        nonlocal calls
        calls += 1
        return real(p)

    real_sleep = asyncio.sleep
    sleeps = 0

    async def stop_after_first_tick(delay: float) -> None:
        nonlocal sleeps
        sleeps += 1
        if sleeps >= 2:  # 每条连接发完第一次数据就结束,时钟不推进,第二条连接落在同一份快照的有效期内
            await real_sleep(0)
            raise asyncio.CancelledError
        await real_sleep(0)

    monkeypatch.setattr(rt.service, "get_status", counted)
    monkeypatch.setattr("locket_server.admin_api.asyncio.sleep", stop_after_first_tick)
    c = local(rt)
    for _ in range(2):
        with c.stream("GET", "/api/admin/events") as resp:
            assert sum(line.startswith("data: ") for line in resp.iter_lines()) == 1
    assert calls == 1


def test_admin_search_by_source_and_portable_sources_roundtrip(rt: Runtime, tmp_path: Path) -> None:
    import json
    from datetime import UTC, datetime, timedelta

    t0 = datetime(2026, 12, 2, 8, 0, tzinfo=UTC)
    mic = rt.store.ensure_source("mic", "mic")
    agent = rt.store.ensure_source("claude-code", "agent")
    sys_src = rt.store.ensure_source("locket", "system")
    seg_id = rt.store.add_segment(mic, None, t0, t0 + timedelta(seconds=5), "zh", "录音片段")
    rt.store.add_memory(sys_src, "summary", "麦克风摘要", created_at=t0 + timedelta(minutes=1), source_ids=[mic])
    rt.store.add_memory(agent, "observation", "Claude 观察", created_at=t0 + timedelta(minutes=2))

    c = local(rt)
    filtered = c.get("/api/admin/search", params={"filters": json.dumps({"language": "zh"})})
    assert [row["id"] for row in filtered.json()["items"]] == [f"s:{seg_id}"]
    mic_res = c.get("/api/admin/search?source=mic").json()["items"]
    assert {item["kind"] for item in mic_res} == {"summary", "segment"}
    seg_only = c.get("/api/admin/search?source=mic&kind=segment").json()["items"]
    assert [item["id"] for item in seg_only] == [f"s:{seg_id}"]
    agent_res = c.get("/api/admin/search?source=claude-code").json()["items"]
    assert len(agent_res) == 1 and agent_res[0]["text"] == "Claude 观察"

    # Portable export preserves memory_sources, and legacy archive without sources field also imports cleanly
    pkg = c.get("/api/admin/archive/export?scopes=memories", headers=W).json()
    target_cfg = tmp_path / "target.toml"
    target_cfg.write_text(f'data_dir = "{(tmp_path / "dest").as_posix()}"\n', encoding="utf-8")
    target = build_runtime(load_config(target_cfg), asr=FakeASR(), chat=None)
    try:
        dest = local(target)
        r1 = dest.post(
            "/api/admin/archive/import?scopes=memories",
            headers={**W, "Content-Type": "application/octet-stream"},
            content=json.dumps(pkg).encode("utf-8"),
        )
        assert r1.status_code == 200 and r1.json()["memories"] == 2
        assert [m["kind"] for m in dest.get("/api/admin/search?source=mic").json()["items"]] == ["summary", "segment"]

        # Simulate legacy archive without `sources` key on memory rows
        legacy_pkg = json.loads(json.dumps(pkg))
        for m in legacy_pkg["sections"]["memories"]["memories"]:
            m.pop("sources", None)
        target2_cfg = tmp_path / "target2.toml"
        target2_cfg.write_text(f'data_dir = "{(tmp_path / "dest2").as_posix()}"\n', encoding="utf-8")
        target2 = build_runtime(load_config(target2_cfg), asr=FakeASR(), chat=None)
        try:
            dest2 = local(target2)
            r2 = dest2.post(
                "/api/admin/archive/import?scopes=memories",
                headers={**W, "Content-Type": "application/octet-stream"},
                content=json.dumps(legacy_pkg).encode("utf-8"),
            )
            assert r2.status_code == 200 and r2.json()["memories"] == 2
            assert dest2.get("/api/admin/search?source=claude-code").json()["items"][0]["text"] == "Claude 观察"
        finally:
            target2.store.close()
    finally:
        target.store.close()


def test_overview_counts_history_and_real_recording_state(rt: Runtime) -> None:
    now = utcnow()
    store = rt.store
    store.add_token("review-agent", ["read", "write"], client="codex")
    store.add_token("old-agent", ["read"], client="codex")
    store.revoke_token("old-agent")
    store.add_token("desk", ["write"], client="windows")
    store.add_token("phone-test", ["write"], client="phone")
    rt.ingest.note_recording_heartbeat("desk", capturing=True)
    rt.ingest.note_recording_heartbeat("phone-test", capturing=False)
    source_id = store.ensure_source("desk", "device")
    for stamp in (now - timedelta(hours=25), now - timedelta(hours=1), now + timedelta(hours=1)):
        store.add_segment(source_id, None, stamp, stamp + timedelta(seconds=1), "zh", "转写")
    failed_id = store.add_audio(source_id, "failed.wav", now, 1)
    store.mark_transcription_failure(failed_id, "recognition")
    for person in ("me", "me", "同事"):
        store.add_voice_sample(person, bytes(4), 1, "test")
    agent = Principal("review-agent", frozenset({"read", "write"}))
    rt.service.context.report(agent, text="Agent 上报")
    store.add_work_update(source_name=agent.name, project="Legacy", summary="历史项目报告",
                          occurred_at=now - timedelta(days=2), ingested_at=now)

    result = local(rt).get("/api/admin/overview")
    assert result.status_code == 200
    assert result.json() == {
        "agents": {"configured": 1, "syncs_24h": 2},
        "transcripts": {"segments_24h": 1, "queued": 0, "failed": 1},
        "sources": {"configured": 2, "recording": 1},
        "voiceprints": {"people": 2},
    }
    rt.ingest.set_paused("desk", True)
    assert local(rt).get("/api/admin/overview").json()["sources"]["recording"] == 0


def test_agent_materials_merge_legacy_and_raw_and_enforce_read_scopes(rt: Runtime) -> None:
    now = utcnow()
    agent = Principal("review-agent", frozenset({"read", "write", "sensitive:write"}))
    raw = rt.service.context.report(agent, text="待整理的 Agent 材料")
    rt.service.context.report(agent, text="敏感材料", sensitivity="sensitive")
    rt.store.add_work_update(source_name=agent.name, project="Legacy", summary="早期项目报告",
                             occurred_at=now - timedelta(days=1))
    owner = local(rt)
    endpoint = "/api/admin/journal/agent-materials"
    first = owner.get(endpoint, params={"limit": 1}).json()
    assert first["has_more"] is True and len(first["items"]) == 1
    rows = owner.get(endpoint).json()["items"]
    assert {r["body"] for r in rows} == {"早期项目报告", "待整理的 Agent 材料", "敏感材料"}
    assert next(r for r in rows if r["id"] == f"agent:{raw['material_id']}")["state"] == "pending"
    old_date = (now.astimezone(rt.service.tz) - timedelta(days=1)).date().isoformat()
    assert len(owner.get(endpoint, params={"date": old_date}).json()["items"]) == 1
    assert len(owner.get(endpoint, params={"modern": 1}).json()["items"]) == 2

    basic_token = rt.store.add_token("basic-admin", ["work:read", "admin"])
    headers = {"Authorization": f"Bearer {basic_token}"}
    assert [r["body"] for r in remote(rt).get(endpoint, headers=headers).json()["items"]] == ["早期项目报告"]
    broad_token = rt.store.add_token("broad-admin", ["read", "admin"])
    headers = {"Authorization": f"Bearer {broad_token}"}
    assert {r["body"] for r in remote(rt).get(endpoint, headers=headers).json()["items"]} == {
        "早期项目报告", "待整理的 Agent 材料",
    }


def test_hidden_overview_items_are_reversible_and_account_scoped(rt: Runtime) -> None:
    owner = local(rt)
    endpoint = "/api/admin/journal/hidden"
    key = {"id": "fact:1"}
    assert owner.post(endpoint, json={**key, "hidden": True}, headers=W).json() == {"ids": ["fact:1"]}
    assert local(rt).get(endpoint).json() == {"ids": ["fact:1"]}
    token = rt.store.add_token("other-admin", ["admin"])
    assert remote(rt).get(endpoint, headers={"Authorization": f"Bearer {token}"}).json() == {"ids": []}
    assert owner.post(endpoint, json={**key, "hidden": False}, headers=W).json() == {"ids": []}


def test_hidden_recording_keeps_search_results_and_persists_the_restore_label(rt: Runtime) -> None:
    owner = local(rt)
    src = rt.store.ensure_source("office", "device")
    mid = rt.store.add_memory(src, "conversation", "隐藏后仍可搜索的录音", title="读书会")
    key = f"memory:m:{mid}"
    label = "录音记忆 · office · 读书会"
    endpoint = "/api/admin/journal/hidden"
    expected = {"ids": [key], "labels": {key: label}}
    assert owner.post(endpoint, json={"id": key, "hidden": True, "label": label}, headers=W).json() == expected
    assert local(rt).get(endpoint).json() == expected
    matches = owner.get("/api/admin/journal/timeline", params={"q": "读书会"}).json()["items"]
    assert [item["id"] for item in matches] == [f"m:{mid}"]
    assert owner.post(endpoint, json={"id": key, "hidden": False}, headers=W).json() == {"ids": []}


@pytest.mark.parametrize("linked_segments", [True, False])
def test_hidden_voice_task_is_shared_by_facts_and_recordings(rt: Runtime, linked_segments: bool) -> None:
    from locket_server.context.organizer import sync_voice_memories
    from locket_server.store import commitment_key

    owner = local(rt)
    at = utcnow()
    source = rt.store.ensure_source("office", "device")
    text = "把改动全部推送上去"
    other = "检查录音设备"
    mid = rt.store.add_memory(source, "conversation", f"当天工作：{text}，然后{other}。", covers_from=at,
                              details={"my_todos": [text, other], "their_commitments": [text]})
    unrelated = rt.store.add_memory(source, "conversation", f"另一场对话：{text}。", covers_from=at,
                                    details={"my_todos": [text]})
    if linked_segments:
        segment = rt.store.add_segment(source, None, at, at + timedelta(seconds=3), "zh", text)
        with rt.store._tx() as conn:
            conn.execute("INSERT OR REPLACE INTO summary_state(memory_id, linked) VALUES (?, 1)", (mid,))
            conn.execute("INSERT INTO summary_segments(memory_id, segment_id) VALUES (?, ?)", (mid, segment))
    sync_voice_memories(rt.service.context)
    repo = rt.service.context.repo
    material = repo.one("SELECT id FROM ctx_materials WHERE body LIKE '当天工作%'")
    with rt.store._tx() as conn:
        fid = repo.insert_fact(
            conn, type="todo", statement=f"用户说要{text}。", topic_key="", event_at=at, due_at=None, received_at=at,
            state="confirmed", origin="organizer_inferred", sensitivity="normal", supersedes=None, conflict_of=None,
            owner_token="voice", source_client="office", entity_ids=[], material_id=material["id"], organized=True,
            now=at, actor="test", snippet=f"先{text}，再开始其他工作",
        )
    fact_id = f"fact:{fid}"
    task_id = f"todo:m:{mid}:my_todos:{commitment_key(text)}"
    endpoint = "/api/admin/journal/hidden"
    timeline = "/api/admin/journal/timeline"
    assert owner.post(endpoint, json={"id": fact_id, "hidden": True}, headers=W).json() == {
        "ids": [fact_id], "related_ids": [task_id],
    }
    assert local(rt).get(endpoint).json()["related_ids"] == [task_id]
    assert owner.post(endpoint, json={"id": task_id, "hidden": False}, headers=W).json() == {"ids": []}
    assert owner.post(endpoint, json={"id": task_id, "hidden": True}, headers=W).json() == {
        "ids": [task_id], "related_ids": [fact_id],
    }
    matches = owner.get(timeline, params={"q": text}).json()["items"]
    assert {row["id"] for row in matches} == {f"f:{fid}", f"m:{mid}", f"m:{unrelated}"}
    memory = next(row["memory"] for row in matches if row["id"] == f"m:{mid}")
    assert memory["task_keys"]["my_todos"] == [commitment_key(text), commitment_key(other)]
    assert owner.post(endpoint, json={"id": fact_id, "hidden": False}, headers=W).json() == {"ids": []}

    # Only the linked recording and fact represent one task, not the same words elsewhere.
    tasks = "/api/admin/journal/tasks"
    def toggle(key, done):
        return owner.post(tasks + "/toggle", json={"id": key, "done": done}, headers=W)
    def ids(status="open", category="my_todos"):
        result = owner.get(tasks, params={"status": status, "category": category})
        assert result.status_code == 200, result.text
        return {item["id"] for item in result.json()["items"]}

    other_id = f"todo:m:{mid}:my_todos:{commitment_key(other)}"
    separate = f"todo:m:{unrelated}:my_todos:{commitment_key(text)}"
    assert ids() == {fact_id, other_id, separate}
    preview = owner.get(tasks, params={"preview": 1}).json()
    assert preview["total"] == 3 and len(preview["items"]) == 2
    assert sum(i.get("additional", 0) for i in preview["items"]) == 1
    assert toggle(fact_id, True).status_code == 200
    assert toggle(fact_id, True).status_code == 200
    assert ids() == {other_id, separate}
    assert ids("done") == {fact_id}
    assert ids(category="their_commitments") == {task_id.replace("my_todos", "their_commitments")}
    assert toggle(task_id, False).status_code == 200
    assert repo.fact(fid)["state"] == "confirmed"
    assert ids() == {fact_id, other_id, separate}
    assert not ids("done")
    assert toggle(task_id[:-16] + "0"*16, True).status_code == 400
    assert toggle("fact:0", True).status_code == 400
    assert toggle(fact_id, "false").status_code == 400
    assert owner.post(tasks + "/toggle", json={"id": fact_id, "done":True}).status_code == 403
    denied = rt.store.add_token("reader", ["admin", "commitments:read"])
    assert owner.post(tasks + "/toggle", json={"id":fact_id,"done":True},
                      headers={**W, "Authorization":"Bearer "+denied}).status_code == 403
    assert repo.fact(fid)["state"] == "confirmed"
    if linked_segments:
        with rt.store._tx() as conn:
            stale = repo.insert_fact(
                conn, type="todo", statement="另一人负责的部署", topic_key="", event_at=at, due_at=None,
                received_at=at, state="confirmed", origin="organizer_inferred", sensitivity="normal",
                supersedes=None, conflict_of=None, owner_token="voice", source_client="office", entity_ids=[],
                material_id=material["id"], organized=True, now=at, actor="test", snippet="安排部署",
            )
        assert ids() == {fact_id, other_id, separate}
        assert ids("other") == {f"fact:{stale}"}
        assert toggle(f"fact:{stale}", False).is_success
        assert f"fact:{stale}" in ids()


def test_journal_tasks_demote_incidental_and_preserve_sources(rt: Runtime) -> None:
    from locket_server.summarize import Summarizer

    owner = local(rt)
    content = [
        "我需要向 AGY交易系统提供账户精确总权益和可用现金，以完成交易复盘闭环。",
        "现场有人表示要在上面写退货码，推测家里正在处理某件退货，具体说话人和退换物品不明。",
        "丰雅今晚和爸妈约好先休息5分钟，之后做10分钟阅读，读今天要读的那本书。",
        "提醒我明天寄回退货包裹",
    ]
    source = rt.store.ensure_source("home", "device")
    mid = rt.store.add_memory(source,"conversation","周末记录",details={"my_todos":content})
    url = "/api/admin/journal/tasks"
    result = owner.get(url).json()
    assert result["total"] == 2
    assert result["items"][0]["title"] == "向 AGY交易系统提供账户精确总权益和可用现金"
    assert result["items"][1]["title"] == "明天寄回退货包裹"
    other = owner.get(url, params={"status":"other"}).json()
    assert [item["text"] for item in other["items"]] == content[1:3]
    assert rt.store.get_items([f"m:{mid}"])[0].details["my_todos"] == content
    assert owner.post(url + "/toggle", json={"id":other["items"][0]["id"],"done":False}, headers=W).is_success
    assert owner.get(url).json()["total"] == 3
    assert owner.get(url, params={"status":"other"}).json()["total"] == 1
    payload = Summarizer._build_memory_payload({"summary":"周末记录","my_todos":content}, [])
    assert payload[3]["my_todos"] == [content[0],content[3]]


def test_console_session_can_read_journal_data_on_remote_host(rt: Runtime) -> None:
    pw_hash = hash_password("browser-fixture-password")
    c = remote(rt)
    c.app.state.password_hash = lambda: pw_hash
    assert c.get("/api/day").status_code == 401
    c.cookies.set(SESSION_COOKIE, make_session(pw_hash))
    for route in ("/api/day", "/api/days", "/api/commitments", "/api/status"):
        assert c.get(route).status_code == 200


def test_cross_day_timeline_orders_and_filters_before_paging(rt: Runtime) -> None:
    now = utcnow()
    clock = now - timedelta(days=3)
    src = rt.store.ensure_source("office", "device")
    rt.store.add_memory(src, "conversation", "旧场景记录", created_at=now, covers_from=clock,
                        tags={"topic": ["排期"]})
    rt.store.add_memory(src, "conversation", "最近场景记录", created_at=now, covers_from=clock + timedelta(days=1))
    agent = Principal("timeline-agent", frozenset({"read", "write"}))
    rt.service.context.report(agent, text="历史补报", occurred_at=(clock - timedelta(days=1)).isoformat())
    c = local(rt)
    endpoint = "/api/admin/journal/timeline"
    first = c.get(endpoint, params={"limit": 1}).json()
    assert first["has_more"]
    assert first["items"][0]["memory"]["text"] == "最近场景记录"
    filtered = c.get(endpoint, params={"topic": "排期", "kind": "recording", "limit": 1}).json()
    assert [item["memory"]["text"] for item in filtered["items"]] == ["旧场景记录"]
    date = clock.astimezone(rt.service.tz).date().isoformat()
    assert [item["memory"]["text"] for item in c.get(endpoint, params={"date": date}).json()["items"]] == ["旧场景记录"]

    first_id = rt.store.add_segment(src, None, clock, clock + timedelta(seconds=2), "zh", "落客")
    rt.store.add_segment(src, None, clock + timedelta(days=1), clock + timedelta(days=1, seconds=2), "zh", "新录音")
    with rt.store._tx() as conn:
        conn.execute("INSERT INTO ctx_transcript_readings VALUES (?, '洛刻')", (first_id,))
    assert c.get(endpoint, params={"recordings": "1", "limit": 1}).json()["items"][0]["memory"]["text"] == "新录音"
    matches = c.get(endpoint, params={"recordings": "1", "source": "office", "q": "洛刻"}).json()["items"]
    assert [item["memory"]["text"] for item in matches] == ["洛刻"]

    # 组织后的录音时间线(不展开原始转写)按类型和录音来源筛选。
    organized = c.get(endpoint, params={"kind": "recording", "source": "office"}).json()["items"]
    assert [item["memory"]["text"] for item in organized] == ["最近场景记录", "旧场景记录"]


def test_agent_display_surfaces_wait_for_model_summaries(rt: Runtime) -> None:
    import json

    from locket_server.context.session_summaries import organize_session_summaries
    from locket_server.llm import ChatReply

    now = utcnow()
    agent = Principal("display-agent", frozenset({"read", "write"}))
    work = rt.store.add_work_update(
        source_name=agent.name, project="发布", title="[progress] work-title",
        summary="[progress] raw-work", occurred_at=now,
    )
    source = rt.store.ensure_source(agent.name, "agent")
    memory = rt.store.add_memory(source, "observation", "[note] raw-memory", title="[note] memory-title")
    material = rt.service.context.report(agent, text="[note] raw-material")
    with rt.store._tx() as conn:
        conn.execute("UPDATE ctx_materials SET organize_state = 'done' WHERE id = ?", (material["material_id"],))
        fact = rt.service.context.repo.insert_fact(
            conn, type="progress", statement="[progress] raw-fact", topic_key="", event_at=now,
            due_at=None, received_at=now, state="confirmed", origin="agent_reported", sensitivity="normal",
            supersedes=None, conflict_of=None, owner_token=agent.name, source_client=agent.name,
            entity_ids=[], material_id=None, organized=True, now=now, actor=agent.name,
        )
    client = local(rt)
    base = "/api/admin"
    timeline = f"{base}/journal/timeline"
    project = f"{base}/projects/detail"
    project_query = {"id": work["project_id"]}
    summaries = {
        "raw-work": "发布准备工作已完成。",
        "raw-memory": "记录了客户的反馈。",
        "raw-material": "梳理了后续需要确认的事项。",
        "raw-fact": "已通过最后一轮检查。",
    }

    def displayed_timeline():
        return {row["id"]: row["body"] for row in client.get(timeline).json()["items"]}

    assert all(not body for body in displayed_timeline().values())
    before = client.get(project, params=project_query).json()
    assert before["project"]["display_summary"] == before["updates"][0]["display_summary"] == ""
    assert before["updates"][0]["summary"] == "[progress] raw-work"

    class SummaryChat:
        def chat(self, messages):
            report = json.loads(messages[1]["content"])["report"]
            summary = next(value for key, value in summaries.items() if key in report)
            return ChatReply(json.dumps({"topic": "整理后的标题", "summary": summary}, ensure_ascii=False))

    for _ in range(2):
        organize_session_summaries(rt.store, SummaryChat(), now)
    assert displayed_timeline() == {
        work["memory_id"]: summaries["raw-work"], f"m:{memory}": summaries["raw-memory"],
        f"a:{material['material_id']}": summaries["raw-material"], f"f:{fact}": summaries["raw-fact"],
    }
    detail = client.get(project, params=project_query).json()
    assert detail["project"]["display_summary"] == detail["updates"][0]["display_summary"] == summaries["raw-work"]
    row = client.get(f"{base}/items", params={"ids": work["memory_id"]}).json()["items"][0]
    assert row["display_summary"] == summaries["raw-work"] and row["display_title"] == "整理后的标题"
    materials = client.get(f"{base}/journal/agent-materials").json()["items"]
    assert {row["display_summary"] for row in materials} == {summaries[key] for key in summaries if key != "raw-fact"}
    facts = client.get(f"{base}/context/facts", params={"types": "progress"}).json()["hits"]
    assert [(row["id"], row["display_statement"]) for row in facts] == [(fact, summaries["raw-fact"])]


def test_project_timeline_rows_link_to_their_agent_and_project_collections(rt: Runtime) -> None:
    now = utcnow()
    agent = Principal("agent-stable", frozenset({"read", "write"}))
    ctx = rt.service.context
    report = ctx.report(agent, client="Windows Agent", text="新版项目上报", session_id="release", session_title="发布")
    with rt.store._tx() as conn:
        project = ctx.repo.create_entity(conn, kind="project", name="新版项目", now=now)
        fact = ctx.repo.insert_fact(
            conn, type="progress", statement="新版项目已交付", topic_key="", event_at=now,
            due_at=None, received_at=now, state="confirmed", origin="agent_reported", sensitivity="normal",
            supersedes=None, conflict_of=None, owner_token=agent.name, source_client="",
            entity_ids=[project], material_id=report["material_id"], organized=True, now=now, actor=agent.name,
        )
    rt.store.add_work_update(source_name=agent.name, project="旧版项目", summary="旧版项目已交付", occurred_at=now)
    client = local(rt)
    rows = client.get("/api/admin/journal/timeline", params={"kind": "project"}).json()["items"]
    formal = next(row for row in rows if row["id"] == f"f:{fact}")
    legacy = next(row for row in rows if row["id"].startswith("m:"))
    assert formal["agent"] == {"id": agent.name, "name": "Windows Agent"}
    assert formal["projects"] == [{"id": f"entity:{project}", "name": "新版项目"}]
    assert legacy["agent"] == {"id": agent.name, "name": agent.name}
    assert legacy["projects"][0]["name"] == "旧版项目"
    feed = client.get("/api/admin/journal/timeline").json()["items"]
    dialogue = next(row for row in feed if row["id"] == f"a:{report['material_id']}")
    assert dialogue["dialogue"]["progress_ids"] == [formal["id"]]
    assert any(row["id"] == formal["id"] for row in feed)
    proj_dialogue = next(row for row in rows if row["id"] == f"a:{report['material_id']}")
    assert proj_dialogue["dialogue"]["progress_ids"] == [formal["id"]]
    assert formal["fact_type"] == "progress"
    searched = client.get("/api/admin/journal/timeline", params={"kind": "project", "q": "新版"}).json()["items"]
    assert all("progress_ids" not in (row["dialogue"] or {}) for row in searched)
    agent_collection = client.get("/api/admin/journal/agents", params={"agent": formal["agent"]["id"]}).json()
    assert {row["title"] for row in agent_collection["items"]} == {"新版项目", "旧版项目", "发布"}
    history = client.get("/api/admin/journal/project-history", params={"id": project}).json()
    assert [row["id"] for row in history["items"]] == [fact]
    legacy_project = client.get("/api/admin/projects/detail", params={"id": legacy["projects"][0]["id"]}).json()
    assert [row["summary"] for row in legacy_project["updates"]] == ["旧版项目已交付"]


def test_journal_project_merge_unifies_preview_history_and_future_reports(rt: Runtime) -> None:
    from locket_server.context.organizer import ContextOrganizer
    from locket_server.llm import ChatReply

    now = utcnow()
    ctx = rt.service.context
    agent = Principal("antigravity-mac", frozenset({"read", "write"}))
    rt.store.add_token(agent.name, sorted(agent.scopes), client="antigravity")

    class EchoProgress:
        def __init__(self, statement: str) -> None:
            self.statement = statement

        def chat(self, messages) -> ChatReply:
            import json

            return ChatReply(json.dumps({"items": [{
                "type": "progress", "report_index": 0, "statement": self.statement, "snippet": self.statement,
                "confidence": 1, "evidence_kind": "direct",
            }]}))

    def report(statement: str, entity: dict, *, organize: bool = True) -> None:
        receipt = ctx.report(agent, client="Antigravity Mac", items=[
            {"type": "progress", "statement": statement, "entities": [{"kind": "project", **entity}]},
        ])
        if entity.get("id"):
            assert receipt["organize"] == "done" and receipt["project_id"] == entity["id"]
        elif organize:
            assert ContextOrganizer(ctx, EchoProgress(statement)).run_once()["organized"] == 1

    work = rt.store.add_work_update(
        source_name="codex-win", client_type="codex", project="旧项目", summary="Windows 历史进展",
        occurred_at=now - timedelta(minutes=1),
    )
    report("Mac 已确认进展", {"name": "新项目"})
    report("Mac 最新上报，等待整理", {"name": "新项目"}, organize=False)
    client = local(rt)
    path = "/api/admin/journal/projects"
    cards = client.get(path).json()["items"]
    source = str(work["project_id"])
    target = next(card["id"] for card in cards if card["name"] == "新项目")
    selection = {"source": source, "target": target}

    response = client.get(f"{path}/merge-preview", params=selection)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert [(r["agent"], r["client"], r["summary"]) for r in preview["source"]["clients"]] == [
        ("codex-win", "codex", "Windows 历史进展"),
    ]
    assert [(r["agent"], r["client"], r["summary"], r["state"]) for r in preview["target"]["clients"]] == [
        (agent.name, "antigravity", "Mac 最新上报，等待整理", "pending"),
    ]
    assert {card["id"] for card in client.get(path).json()["items"]} == {source, target}
    assert client.post(f"{path}/merge", json=selection).status_code == 403
    response = client.post(f"{path}/merge", json=selection, headers=W)
    assert response.status_code == 200, response.text
    assert response.json() == {"id": target, "name": "新项目"}
    assert client.post(f"{path}/merge", json=selection, headers=W).status_code == 400

    # Process the queued report, then publish using the old name and the old work-report entry point.
    assert ContextOrganizer(ctx, EchoProgress("Mac 最新上报，等待整理")).run_once()["organized"] == 1
    report("旧项目名称的后续 MCP 上报", {"name": "旧项目"})
    later = rt.store.add_work_update(source_name="codex-win", project="旧项目", summary="旧项目后续工作更新",
                                     occurred_at=utcnow())
    rt.store.add_work_update(source_name="codex-win", project="新项目", summary="新名称的旧版客户端上报",
                             occurred_at=utcnow())
    cards = client.get(path).json()["items"]
    assert [(card["id"], card["name"]) for card in cards] == [(target, "新项目")]
    history = client.get(f"{path}/detail", params={"id": source}).json()
    assert history["id"] == target
    assert {item["summary"] for item in history["items"]} == {
        "Windows 历史进展", "Mac 已确认进展", "Mac 最新上报，等待整理", "旧项目名称的后续 MCP 上报",
        "旧项目后续工作更新", "新名称的旧版客户端上报",
    }
    assert {item["agent"] for item in history["clients"]} == {agent.name, "codex-win"}
    timeline = client.get("/api/admin/journal/timeline", params={"topic": "新项目"}).json()["items"]
    assert len(timeline) == 6
    assert later["memory_id"] in {item["id"] for item in timeline}
    assert all(item["projects"] == [{"id": target, "name": "新项目"}] for item in timeline)
    agents = client.get("/api/admin/journal/agents", params={"agent": "codex-win"}).json()["items"]
    assert [(item["kind"], item["title"]) for item in agents] == [("project", "新项目")]
    renamed = client.post(f"{path}/rename", headers=W, json={"id": target, "name": "自定义项目"})
    assert renamed.json() == {"id": target, "name": "自定义项目"}
    report("用改名前名称提交的更新", {"name": "新项目"}, organize=False)
    pending = client.get("/api/admin/journal/agents", params={"agent": agent.name, "kind": "project"}).json()["items"]
    assert {item["title"] for item in pending} == {"自定义项目"}
    assert ContextOrganizer(ctx, EchoProgress("用改名前名称提交的更新")).run_once()["organized"] == 1
    report("用已合并名称提交的更新", {"name": "旧项目"})
    report("用旧项目 ID 提交的更新", {"id": int(target.split(":")[1])})
    rt.store.add_work_update(source_name="codex-win", project="自定义项目", summary="自定义名称下的客户端上报",
                             occurred_at=utcnow())
    renamed_history = client.get(f"{path}/detail", params={"id": target}).json()
    assert renamed_history["name"] == "自定义项目"
    assert {item["agent"] for item in renamed_history["clients"]} == {agent.name, "codex-win"}
    renamed_timeline = client.get("/api/admin/journal/timeline", params={"topic": "新项目"}).json()["items"]
    assert len(renamed_timeline) == 10
    assert all(item["projects"] == [{"id": target, "name": "自定义项目"}] for item in renamed_timeline)
    review = rt.store._query("SELECT id FROM ctx_project_reviews WHERE status = 'merged'")[0]
    assert client.post("/api/admin/context/review/project", headers=W,
                       json={"id": review["id"], "action": "undo"}).status_code == 200
    restored = client.get(f"{path}/detail", params={"id": source}).json()
    assert restored["name"] == "旧项目"
    assert {item["summary"] for item in restored["items"]} == {"Windows 历史进展", "旧项目后续工作更新"}


def test_journal_project_detail_groups_multiple_sessions_and_filters_by_session(rt: Runtime) -> None:
    now = utcnow()
    ctx = rt.service.context
    claude = Principal("claude-main", frozenset({"read", "write"}))
    codex = Principal("codex-main", frozenset({"read", "write"}))

    def add_confirmed_turn(
        principal: Principal,
        client_type: str,
        session_id: str,
        title: str,
        text: str,
        reply: str,
        at,
    ) -> None:
        iso = at.isoformat()
        res = ctx.report(
            principal,
            report_kind="conversation",
            session_id=session_id,
            session_title=title,
            turn={"source": "original", "user": text, "reply": reply},
            items=[{
                "type": "progress",
                "statement": reply,
                "entities": [{"kind": "project", "name": "Locket"}],
            }],
            client=client_type,
            occurred_at=iso,
        )
        mid = res["material_id"]
        with rt.store._tx() as conn:
            proj = conn.execute(
                "SELECT id FROM ctx_entities WHERE kind='project' AND canonical_name='Locket'",
            ).fetchone()
            if proj is None:
                pid = ctx.repo.create_entity(conn, kind="project", name="Locket", now=at)
            else:
                pid = proj["id"]
            fid = conn.execute(
                "INSERT INTO ctx_facts(type, category, statement, topic_key, event_at, received_at, state, origin, sensitivity, owner_token, source_client, updated_at)"
                " VALUES ('progress', 'work', ?, '', ?, ?, 'confirmed', 'organizer_inferred', 'normal', ?, ?, ?)",
                (reply, iso, iso, principal.name, client_type, iso),
            ).lastrowid
            conn.execute("INSERT INTO ctx_fact_entities(fact_id, entity_id) VALUES (?, ?)", (fid, pid))
            conn.execute("INSERT INTO ctx_evidence(fact_id, material_id, role, snippet) VALUES (?, ?, 'supports', ?)", (fid, mid, reply))
            conn.execute("UPDATE ctx_materials SET organize_state='done' WHERE id=?", (mid,))

    # Interleaved turns across two sessions plus a turn omitting title_hint and a standalone decision.
    add_confirmed_turn(claude, "claude-code", "sess-ui", "多会话展示", "先做时间线方案", "补上了轻量会话标签", now - timedelta(minutes=40))
    add_confirmed_turn(codex, "codex", "sess-win", "Windows 修复", "查一下黑框来源", "定位到启动参数问题", now - timedelta(minutes=30))
    add_confirmed_turn(claude, "claude-code", "sess-ui", "", "再加按会话视图", "新增了双视图切换", now - timedelta(minutes=20))
    standalone_at = (now - timedelta(minutes=10)).isoformat()
    standalone_res = ctx.report(
        claude,
        items=[{
            "type": "decision",
            "statement": "默认保留时间线视图",
            "entities": [{"kind": "project", "name": "Locket"}],
        }],
        client="claude-code",
        occurred_at=standalone_at,
    )
    with rt.store._tx() as conn:
        pid = conn.execute("SELECT id FROM ctx_entities WHERE kind='project' AND canonical_name='Locket'").fetchone()["id"]
        fid = conn.execute(
            "INSERT INTO ctx_facts(type, category, statement, topic_key, event_at, received_at, state, origin, sensitivity, owner_token, source_client, updated_at)"
            " VALUES ('decision', 'work', ?, '', ?, ?, 'confirmed', 'organizer_inferred', 'normal', ?, ?, ?)",
            ("默认保留时间线视图", standalone_at, standalone_at, claude.name, "claude-code", standalone_at),
        ).lastrowid
        conn.execute("INSERT INTO ctx_fact_entities(fact_id, entity_id) VALUES (?, ?)", (fid, pid))
        conn.execute("INSERT INTO ctx_evidence(fact_id, material_id, role, snippet) VALUES (?, ?, 'supports', ?)", (fid, standalone_res["material_id"], "默认保留时间线视图"))
        conn.execute("UPDATE ctx_materials SET organize_state='done' WHERE id=?", (standalone_res["material_id"],))

    client = local(rt)
    projects = client.get("/api/admin/journal/projects").json()["items"]
    pid = next(p["id"] for p in projects if p["name"] == "Locket")

    detail = client.get("/api/admin/journal/projects/detail", params={"id": pid}).json()
    assert detail["overview"]["total_items"] == 4
    assert detail["overview"]["session_count"] == 2

    sessions = detail["sessions"]
    assert [(s["session_id"], s["title"], s["count"], s["agent"]) for s in sessions] == [
        ("sess-ui", "多会话展示", 2, "claude-main"),
        ("sess-win", "Windows 修复", 1, "codex-main"),
        ("", "", 1, ""),
    ]
    assert sessions[0]["latest_summary"] == "新增了双视图切换"
    assert sessions[0]["first_occurred_at"] < sessions[0]["last_occurred_at"]

    # Turn missing title_hint inherits resolved session title.
    latest_ui = next(item for item in detail["items"] if item["summary"] == "新增了双视图切换")
    assert latest_ui["session_id"] == "sess-ui"
    assert latest_ui["session_title"] == "多会话展示"

    # Session filter keeps project-wide sessions & overview intact.
    only_ui = client.get(
        "/api/admin/journal/projects/detail",
        params={"id": pid, "session": "sess-ui", "agent": "claude-main"},
    ).json()
    assert {item["summary"] for item in only_ui["items"]} == {"补上了轻量会话标签", "新增了双视图切换"}
    assert only_ui["overview"]["session_count"] == 2
    assert len(only_ui["sessions"]) == 3

    only_standalone = client.get(
        "/api/admin/journal/projects/detail",
        params={"id": pid, "session": "__standalone__"},
    ).json()
    assert [item["summary"] for item in only_standalone["items"]] == ["默认保留时间线视图"]
    assert len(only_standalone["sessions"]) == 3


def test_agent_index_limits_preview_to_latest_per_topic_and_keeps_history(rt: Runtime) -> None:
    now = utcnow()
    agent = Principal("agent-a", frozenset({"read", "write", "sensitive:write"}))
    new_time = now - timedelta(days=1)
    old_time = now - timedelta(days=2)
    for index in range(6):
        rt.store.add_work_update(source_name=agent.name, project=f"项目 {index}", summary=f"进展 {index}",
                                 occurred_at=new_time + timedelta(minutes=index))
    rt.store.add_work_update(source_name=agent.name, project="项目 5", summary="延迟补报的早期进展",
                             occurred_at=old_time, ingested_at=now)
    raw = rt.service.context.report(agent, text="讨论周末去哪玩", client="Agent A", occurred_at=now.isoformat())
    with rt.store._tx() as conn:
        conn.execute("INSERT INTO ctx_agent_conversations VALUES (?, ?, ?, ?)",
                     (raw["material_id"], "周末出游", "周末出游", "周末出游的新安排"))
    other = Principal("agent-b", agent.scopes)
    rt.service.context.report(other, text="另一来源的上报", client="Agent A", occurred_at=old_time.isoformat())
    rt.service.context.report(agent, text="敏感私密内容", sensitivity="sensitive")
    c = local(rt)
    endpoint = "/api/admin/journal/agents"
    overview = c.get(endpoint).json()["agents"]
    assert [bucket["agent"] for bucket in overview] == ["agent-a", "agent-b"]
    assert overview[0]["count"] == 8 and len(overview[0]["items"]) == 5
    project = next(item for item in overview[0]["items"] if item["title"] == "项目 5")
    assert project["summary"] == ""
    history = c.get(endpoint, params={"agent": "agent-a", "kind": "project", "topic": project["topic"]}).json()["items"]
    assert [item["summary"] for item in history] == ["", ""]
    assert [item["body"].splitlines()[0] for item in history] == ["进展 5", "延迟补报的早期进展"]
    assert c.get(endpoint, params={"kind": "dialogue"}).json()["items"][0]["summary"] == "周末出游的新安排"
    broad_token = rt.store.add_token("agent-index-admin", ["read", "admin"])
    limited = remote(rt).get(endpoint, params={"agent": "agent-a"},
                             headers={"Authorization": f"Bearer {broad_token}"}).json()
    assert len(limited["items"]) == 7


def test_dialogues_share_a_latest_session_and_model_written_history(rt: Runtime) -> None:
    import json

    from locket_server.llm import ChatReply

    now = utcnow()
    agent = Principal("windows-agent", frozenset({"read", "write"}))
    other = Principal("mac-agent", agent.scopes)
    for source, at, marker in (
        (agent.name, now - timedelta(minutes=2), "raw-old"),
        (agent.name, now - timedelta(minutes=1), "raw-middle"),
        (other.name, now - timedelta(minutes=1), "raw-other"),
    ):
        rt.store.add_work_update(
            source_name=source, project="项目", summary=marker, occurred_at=at,
            report_kind="turn", session_id="same-id", title="发布准备",
        )
    report = rt.service.context.report(
        agent, items=[{"type": "progress", "statement": "raw-new", "entities": [{"name": "项目", "kind": "project"}]}],
        occurred_at=now.isoformat(), client="Windows", session_id="same-id", session_title="发布准备",
    )
    replay = rt.service.context.report(
        agent, items=[{"type": "progress", "statement": "raw-new", "entities": [{"name": "项目", "kind": "project"}]}],
        occurred_at=now.isoformat(), client="Windows", session_id="same-id", session_title="发布准备",
    )
    assert replay["duplicate"] and replay["material_id"] == report["material_id"]
    summaries = {
        "raw-old": "列出了发布前需要检查的内容。",
        "raw-middle": "安装和启动都已验证，还需要复查更新过程。",
        "raw-new": "更新过程已通过检查，发布前的验证都做完了。",
        "raw-other": "整理了另一台电脑的安装步骤。",
    }

    class SummaryChat:
        def chat(self, messages):
            if "你为用户整理一条 Agent 会话进展" not in messages[0]["content"]:
                return ChatReply('{"items":[]}')
            raw = json.loads(messages[1]["content"])["report"]
            summary = next(value for marker, value in summaries.items() if marker in raw)
            return ChatReply(json.dumps({"topic": "发布准备", "summary": summary}, ensure_ascii=False))

    organizer = rt.context_organizer
    organizer.chat = SummaryChat()
    organizer.tick(now)
    organizer.tick(now)

    client = local(rt)
    timeline_url = "/api/admin/journal/timeline"
    # Project-linked dialogues appear under kind=project with their project tags, not kind=dialogue.
    assert client.get(timeline_url, params={"kind": "dialogue"}).json()["items"] == []
    rows = client.get(timeline_url, params={"kind": "project"}).json()["items"]
    assert [(row["agent"]["id"], row["dialogue"]["topic"], row["body"]) for row in rows] == [
        (agent.name, "same-id", summaries["raw-new"]),
        (other.name, "same-id", summaries["raw-other"]),
    ]
    assert all(row["projects"][0]["name"] == "项目" for row in rows)
    assert client.get(timeline_url, params={"kind": "project", "q": "发布准备", "limit": 1}).json()["has_more"]
    all_rows = client.get(timeline_url).json()["items"]
    assert [row["id"] for row in all_rows] == [row["id"] for row in rows]
    agents_url = "/api/admin/journal/agents"
    latest = client.get(agents_url, params={"kind": "dialogue", "agent": agent.name}).json()["items"]
    assert [row["summary"] for row in latest] == [summaries["raw-new"]]
    assert client.get(agents_url, params={"kind": "dialogue", "agent": agent.name, "exclude_projects": "1"}).json()["items"] == []
    history = client.get(agents_url, params={"kind": "dialogue", "agent": agent.name, "topic": "same-id"}).json()["items"]
    assert [row["summary"] for row in history] == [summaries[key] for key in ("raw-new", "raw-middle", "raw-old")]
    token = rt.store.add_token("session-memory-reader", ["admin", "memory:read"])
    limited = remote(rt).get(timeline_url, params={"kind": "dialogue"}, headers={"Authorization": f"Bearer {token}"})
    assert limited.json()["items"] == []

    rt.service.context.report(agent, text="刚收到的更新", session_id="same-id", session_title="发布准备")
    latest = client.get(agents_url, params={"kind": "dialogue", "agent": agent.name}).json()["items"]
    assert [row["summary"] for row in latest] == [summaries["raw-new"]]
    assert client.get(timeline_url, params={"kind": "project"}).json()["items"][0]["body"] == summaries["raw-new"]


def test_timeline_and_dialogues_separate_projects_and_exclude_unlinked_work(rt: Runtime) -> None:
    now = utcnow()
    agent = Principal("agent-sep", frozenset({"read", "write"}))
    ctx = rt.service.context
    with rt.store._tx() as conn:
        proj = ctx.repo.create_entity(conn, kind="project", name="核心项目", now=now, confirmed=True)
    # Work fact WITHOUT a project entity (e.g. routine sync/keepalive) must not be classified as kind=project.
    unlinked_mat = ctx.report(agent, text="定时保活探测成功", client="DSH", occurred_at=(now - timedelta(minutes=3)).isoformat())
    with rt.store._tx() as conn:
        unlinked_fact = ctx.repo.insert_fact(
            conn, type="progress", statement="定时保活探测正常", topic_key="", event_at=now - timedelta(minutes=3),
            due_at=None, received_at=now, state="confirmed", origin="agent_reported", sensitivity="normal",
            supersedes=None, conflict_of=None, owner_token=agent.name, source_client="DSH",
            entity_ids=[], material_id=unlinked_mat["material_id"], organized=True, now=now, actor=agent.name,
        )
    # Project-linked dialogue whose newest turn does not repeat the project entity still belongs to the project.
    m1 = ctx.report(
        agent, text="修复核心项目构建", client="DSH", session_id="sess-proj", session_title="核心项目构建",
        occurred_at=(now - timedelta(minutes=2)).isoformat(),
        items=[{"type": "progress", "statement": "开始修复核心项目构建", "entities": [{"kind": "project", "id": proj}]}],
    )
    m2 = ctx.report(
        agent, text="核心项目构建验证完成", client="DSH", session_id="sess-proj", session_title="核心项目构建",
        occurred_at=(now - timedelta(minutes=1)).isoformat(),
    )
    # Independent non-project dialogue.
    m_free = ctx.report(
        agent, text="周末出游讨论", client="DSH", session_id="sess-free", session_title="周末出游",
        occurred_at=now.isoformat(),
    )
    with rt.store._tx() as conn:
        conn.execute(
            "INSERT INTO ctx_agent_conversations VALUES (?, ?, ?, ?)",
            (m1["material_id"], "sess-proj", "核心项目构建", "开始修复核心项目构建"),
        )
        conn.execute(
            "INSERT OR REPLACE INTO ctx_agent_report_summaries(material_id, session_id, title_hint, topic, summary, is_conversation)"
            " VALUES (?, 'sess-proj', '核心项目构建', '核心项目构建', '核心项目构建已完成', 1)",
            (m2["material_id"],),
        )
        conn.execute(
            "INSERT OR REPLACE INTO ctx_agent_report_summaries(material_id, session_id, title_hint, topic, summary, is_conversation)"
            " VALUES (?, 'sess-free', '周末出游', '周末出游', '讨论周末去公园', 1)",
            (m_free["material_id"],),
        )
        ctx.repo.insert_fact(
            conn, type="progress", statement="核心项目初始化完成", topic_key="", event_at=now - timedelta(minutes=2),
            due_at=None, received_at=now, state="proposed", origin="organizer_inferred", sensitivity="normal",
            supersedes=None, conflict_of=None, owner_token=agent.name, source_client="DSH",
            entity_ids=[proj], material_id=m1["material_id"], organized=True, now=now, actor=agent.name,
        )
    client = local(rt)
    proj_items = client.get("/api/admin/journal/timeline", params={"kind": "project"}).json()["items"]
    assert all(row["id"] != f"f:{unlinked_fact}" for row in proj_items)
    proj_dialogue = next(row for row in proj_items if row["id"] == f"a:{m2['material_id']}")
    assert proj_dialogue["projects"] == [{"id": f"entity:{proj}", "name": "核心项目"}]

    dlg_items = client.get("/api/admin/journal/timeline", params={"kind": "dialogue"}).json()["items"]
    assert [row["dialogue"]["topic"] for row in dlg_items] == ["sess-free"]

    ui_dialogues = client.get("/api/admin/journal/agents", params={"kind": "dialogue", "exclude_projects": "1"}).json()["items"]
    assert [row["topic"] for row in ui_dialogues] == ["sess-free"]
    mcp_dialogues = client.get("/api/admin/journal/agents", params={"kind": "dialogue"}).json()["items"]
    assert {row["topic"] for row in mcp_dialogues} == {"sess-free", "sess-proj"}

    catalog = client.get("/api/admin/journal/projects").json()["items"]
    core_card = next(row for row in catalog if row["id"] == f"entity:{proj}")
    assert core_card["needs_review"] is False


def test_agent_project_history_uses_a_summary_of_only_that_projects_reports(rt: Runtime) -> None:
    import json

    from locket_server.context.session_summaries import organize_project_summaries
    from locket_server.llm import ChatReply

    agent = Principal("multi-project", frozenset({"read", "write"}))
    report = rt.service.context.report(agent, items=[
        {"type": "progress", "statement": "raw-publish", "entities": [{"kind": "project", "name": "发布"}]},
        {"type": "progress", "statement": "raw-import", "entities": [{"kind": "project", "name": "导入"}]},
    ])
    with rt.store._tx() as conn:
        conn.execute("UPDATE ctx_materials SET organize_state = 'done' WHERE id = ?", (report["material_id"],))
    replies = {"发布": ("raw-publish", "版本已经发出。"), "导入": ("raw-import", "导入问题已修复。")}

    class SummaryChat:
        def chat(self, messages):
            payload = json.loads(messages[1]["content"])
            expected_report, summary = replies[payload["title"]]
            assert payload["report"] == expected_report
            return ChatReply(json.dumps({"topic": payload["title"], "summary": summary}, ensure_ascii=False))

    organize_project_summaries(rt.store, SummaryChat(), utcnow())
    client = local(rt)
    for project, (_, summary) in replies.items():
        rows = client.get("/api/admin/journal/agents", params={
            "agent": agent.name, "kind": "project", "topic": project,
        }).json()["items"]
        assert [(row["summary"], row.get("body")) for row in rows] == [(summary, None)]


def test_conversation_reports_warn_about_missing_titles_and_can_group_without_an_id(rt: Runtime) -> None:
    agent = Principal("title-agent", frozenset({"read", "write"}))
    other = Principal("other-title-agent", agent.scopes)
    report = rt.service.context.report
    missing = report(agent, text="会话内容", report_kind="conversation", session_title="  ")
    assert missing["material_id"] and missing["organize"] == "pending"
    assert missing["warnings"][0]["code"] == "missing_session_title"
    id_only = report(agent, text="会话内容", session_id="chat-1")
    assert id_only["material_id"] and id_only["warnings"][0]["code"] == "missing_session_title"
    report(agent, text="第一次上报", report_kind="conversation", session_title="发布  Ａ")
    report(agent, text="第二次上报", report_kind="conversation", session_title=" 发布 a ")
    report(other, text="另一个 Agent", report_kind="conversation", session_title="发布 a")
    report(agent, text="同名会话一", session_id="chat-1", session_title="发布 a")
    report(agent, text="同名会话二", session_id="chat-2", session_title="发布 a")
    assert "warnings" not in report(agent, text="跨会话汇总仍可上报")

    client = local(rt)
    endpoint = "/api/admin/journal/agents"
    filters = {"agent": agent.name, "kind": "dialogue"}
    groups = client.get(endpoint, params=filters).json()["items"]
    assert len(groups) == 3
    assert {row["topic"] for row in groups if not row["topic"].startswith("title:")} == {"chat-1", "chat-2"}
    title_group = next(row for row in groups if row["topic"].startswith("title:"))
    history = client.get(endpoint, params={**filters, "topic": title_group["topic"]}).json()["items"]
    assert {row["body"] for row in history} == {"第一次上报", "第二次上报"}
    other_history = client.get(endpoint, params={"agent": other.name, "kind": "dialogue",
                                               "topic": title_group["topic"]}).json()["items"]
    assert [row["body"] for row in other_history] == ["另一个 Agent"]
    ambiguous = client.get(endpoint, params={"kind": "dialogue", "topic": title_group["topic"]})
    assert ambiguous.status_code == 400


def test_recording_source_filter_matches_associated_devices(rt: Runtime) -> None:
    at = utcnow() - timedelta(hours=1)
    desk = rt.store.ensure_source("desk-mic", "device")
    mobile = rt.store.ensure_source("mobile-mic", "device")
    system = rt.store.ensure_source("locket", "system")
    mid = rt.store.add_memory(system, "summary", "多设备整理结果", covers_from=at, source_ids=[desk, mobile])
    old = rt.store.add_memory(desk, "conversation", "旧式整理结果", covers_from=at)
    endpoint = "/api/admin/journal/timeline"
    c = local(rt)
    for source, expected in [("desk-mic", {mid, old}), ("mobile-mic", {mid})]:
        response = c.get(endpoint, params={"kind": "recording", "source": source})
        assert response.status_code == 200
        assert {row["id"] for row in response.json()["items"]} == {f"m:{key}" for key in expected}


def test_linked_recording_pages_newest_first_without_losing_equal_times(rt: Runtime) -> None:
    at = utcnow() - timedelta(hours=1)
    device = rt.store.ensure_source("desk-mic", "device")
    system = rt.store.ensure_source("locket", "system")
    ids = [
        rt.store.add_segment(device, None, at, at + timedelta(seconds=1), "zh", f"转写 {index}")
        for index in range(505)
    ]
    mid = rt.store.add_memory(system, "summary", "带原文的整理记录", covers_from=at, source_ids=[device])
    with rt.store._tx() as conn:
        conn.execute("INSERT INTO summary_state(memory_id, linked) VALUES (?, 1)", (mid,))
        conn.executemany("INSERT INTO summary_segments VALUES (?, ?)", [(mid, sid) for sid in ids])
    c = local(rt)
    endpoint = "/api/admin/conversation/transcript"
    query = {"id": f"m:{mid}", "limit": "100"}
    seen = []
    while True:
        res = c.get(endpoint, params=query).json()
        seen.extend(row["id"] for row in res["transcript"])
        if not res["next_cursor"]:
            break
        query["cursor"] = res["next_cursor"]
    assert seen == [f"s:{sid}" for sid in reversed(ids)]
    legacy = c.get("/api/admin/conversation", params={"id": f"m:{mid}"}).json()
    assert [row["id"] for row in legacy["transcript"]] == [f"s:{sid}" for sid in ids[:500]]
    assert legacy["transcript_truncated"]


def test_unlinked_recording_uses_only_identified_devices(rt: Runtime) -> None:
    at = utcnow() - timedelta(hours=1)
    main = rt.store.ensure_source("desk", "device")
    duplicate = rt.store.ensure_source("phone", "device")
    system = rt.store.ensure_source("locket", "system")
    end = at + timedelta(seconds=2)
    line = rt.store.add_segment(main, None, at, end, "zh", "桌面麦克风")
    rt.store.add_segment(duplicate, None, at, end, "zh", "另一设备的无关转写")
    legacy = rt.store.add_memory(system, "summary", "旧记忆", covers_from=at, covers_to=end, source_ids=[main])
    unknown = rt.store.add_memory(system, "summary", "来源不明", covers_from=at, covers_to=end)
    c = local(rt)
    endpoint = "/api/admin/conversation/transcript"
    res = c.get(endpoint, params={"id": f"m:{legacy}"}).json()
    assert [item["id"] for item in res["transcript"]] == [f"s:{line}"]
    assert c.get(endpoint, params={"id": f"m:{unknown}"}).json()["transcript"] == []
    assert c.get(endpoint, params={"id": f"m:{legacy}", "cursor": "bad"}).status_code == 400


async def test_mcp_http_matches_journal_and_keeps_read_scopes() -> None:
    import httpx
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    rt = build_runtime(load_config(), asr=FakeASR(), chat=None)
    rt.semantic = None
    owner = Principal("owner", frozenset({"owner", "admin"}))
    reporter = Principal("agent-a", frozenset({"read", "write", "sensitive:write"}))
    now = utcnow()
    old = now - timedelta(days=2)
    source = rt.store.ensure_source("parity-device", "device")
    sid = rt.store.add_segment(source, None, old, old + timedelta(seconds=1), "zh", "落客文档")
    rt.store.add_segment(source, None, now, now + timedelta(seconds=1), "zh", "洛刻安装")
    entities = [{"name": "当前项目", "kind": "project"}]
    for kind, statement, sensitivity in [
        ("progress", "已整理项目资料", "normal"),
        ("todo", "核对交接文档", "normal"),
        ("todo", "私密任务", "sensitive"),
    ]:
        rt.service.context.create_manual_fact(owner, {
            "type": kind, "statement": statement, "entities": entities, "sensitivity": sensitivity,
        })
    for at, summary in [(now, "当前更新"), (old, "迟到的历史更新")]:
        rt.store.add_work_update(
            source_name=reporter.name, project="旧项目", summary=summary, occurred_at=at, ingested_at=now,
        )
    project = rt.store.find_project(project="旧项目")
    assert project is not None

    for at, summary, sensitivity in [
        (now, "新的讨论", "normal"), (old, "早期讨论", "normal"), (now, "私密讨论", "sensitive"),
    ]:
        material = rt.service.context.report(
            reporter, text=summary + "正文", occurred_at=at.isoformat(), sensitivity=sensitivity,
        )
        with rt.store._tx() as conn:
            conn.execute("INSERT INTO ctx_agent_conversations VALUES (?, ?, ?, ?)",
                         (material["material_id"], "出游", "出游", summary))
    legacy = rt.store.add_work_update(
        source_name=reporter.name, report_kind="turn", session_id="old-session",
        summary="旧版 Agent 对话", occurred_at=old, ingested_at=now,
    )
    with rt.store._tx() as conn:
        conn.execute("UPDATE work_updates SET project_id = NULL WHERE id = ?", (legacy["update_id"],))
    # Classified conversations in explicitly mixed material are visible only to fully authorized readers.
    mixed = rt.service.context.report(reporter, items=[{"type": "note", "statement": "混合内容"}])
    with rt.store._tx() as conn:
        conn.execute("INSERT INTO ctx_agent_conversations VALUES (?, ?, ?, ?)",
                     (mixed["material_id"], "混合", "混合", "混合内容"))

    scopes = {
        "all": ["read", "sensitive:read"],
        "work": ["work:read"],
        "todos": ["work:read", "commitments:read"],
        "memory": ["memory:read"],
        "transcript": ["transcript:read"],
        "writer": ["memory:write"],
    }
    tokens = {name: rt.store.add_token(f"parity-{name}", scope) for name, scope in scopes.items()}
    app = create_app(rt)
    base = "http://127.0.0.1:8765"
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 1))

    async def mcp_call(name, tool, args, *, denied=False):
        async with httpx.AsyncClient(
            transport=transport, base_url=base, headers={"Authorization": f"Bearer {tokens[name]}"},
        ) as http, Client(streamable_http_client(f"{base}/mcp", http_client=http)) as client:
            result = await client.call_tool(tool, args)
            if denied:
                assert result.is_error
                return None
            assert not result.is_error, result.content
            return result.structured_content

    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=transport, base_url=base) as web:
        edit = await web.post("/api/admin/context/review/transcript", headers=W, json={
            "segment_id": sid, "action": "edit", "expected": "落客文档", "reading": "洛刻文档",
        })
        assert edit.status_code == 200, edit.text
        for query, offset in [("落客", 0), ("洛刻", 0), ("洛刻", 1)]:
            filters = {"source": "parity-device", "limit": 1, "offset": offset}
            got = await mcp_call("transcript", "search_transcript", {"query": query, "source": "parity-device", "limit": 1,
                                                           "cursor": f"o:{offset}"})
            view = (await web.get("/api/admin/journal/timeline", params={"recordings": "1", "q": query, **filters})).json()
            assert got["items"] == [row["memory"] for row in view["items"]]
            assert got["has_more"] == view["has_more"]
            if query == "落客" or offset == 1:
                assert got["items"][0]["text"] == "洛刻文档"
                assert got["items"][0]["original_text"] == "落客文档"
        await mcp_call("memory", "search_transcript", {"query": "洛刻"}, denied=True)
        await mcp_call("work", "search_transcript", {"query": "洛刻"}, denied=True)

        handoff = (await web.get("/api/admin/context/handoff", params={"project": "当前项目"})).json()
        for name, expected in [("all", {"核对交接文档", "私密任务"}), ("todos", {"核对交接文档"}), ("work", set())]:
            got = await mcp_call(name, "get_handoff", {"project": "当前项目"})
            assert {row["statement"] for row in got["next"]} == expected
            assert [row["id"] for row in got["next"]] == [row["id"] for row in handoff["next"] if row["statement"] in expected]

        history = await mcp_call("work", "list_project_history", {"query": "旧项目"})
        assert [row["id"] for row in history["items"]] == [project["id"]]
        for offset in (0, 1):
            got = await mcp_call("work", "list_project_history", {"project_id": project["slug"], "limit": 1, "cursor": f"o:{offset}"})
            view = (await web.get("/api/admin/projects/detail", params={"id": project["id"], "limit": 1, "offset": offset})).json()
            assert view["project"].pop("display_summary") == ""
            for update in view["updates"]:
                assert update.pop("display_title") == update.pop("display_summary") == ""
            assert (got["project"], got["items"], got["has_more"]) == (view["project"], view["updates"], view["has_more"])
            assert got["items"][0]["summary"] == ("当前更新", "迟到的历史更新")[offset]
        await mcp_call("memory", "list_project_history", {}, denied=True)

        endpoint = "/api/admin/journal/agents"
        common = {"agent": reporter.name}
        got = await mcp_call("all", "list_agent_conversations", common)
        view = (await web.get(endpoint, params={"kind": "dialogue", **common})).json()
        assert got["items"] == view["items"]
        assert {row["topic"] for row in got["items"]} == {"出游", "old-session", "混合"}
        for offset in (0, 1, 2):
            filters = {**common, "topic": "出游", "limit": 1, "offset": offset}
            got = await mcp_call("all", "list_agent_conversations",
                                 {**common, "topic": "出游", "limit": 1, "cursor": f"o:{offset}"})
            view = (await web.get(endpoint, params={"kind": "dialogue", **filters})).json()
            assert (got["items"], got["has_more"]) == (view["items"], view["has_more"])
        got = await mcp_call("memory", "list_agent_conversations", {**common, "topic": "出游"})
        assert [row["summary"] for row in got["items"]] == ["新的讨论", "早期讨论"]
        assert all("body" not in row for row in got["items"])
        got = await mcp_call("memory", "list_agent_conversations", common)
        assert [row["topic"] for row in got["items"]] == ["出游"]
        await mcp_call("work", "list_agent_conversations", {}, denied=True)
        missing = await mcp_call("writer", "report", {"report_kind": "conversation", "text": "收到新的回复"})
        assert missing["material_id"] and missing["organize"] == "pending"
        assert missing["warnings"][0]["code"] == "missing_session_title"
        result = await mcp_call("writer", "report", {
            "report_kind": "conversation", "session_title": "发布前检查", "text": "收到新的回复",
        })
        assert result["material_id"] and result["organize"] == "pending"


def test_material_reminders_are_individually_reversible(rt: Runtime) -> None:
    client = local(rt)
    path = "/api/admin/context/materials"
    owner = Principal("owner", frozenset({"owner"}))
    mid = rt.service.context.report(owner, text="保留原始材料")["material_id"]
    with rt.store._tx() as c:
        c.execute("UPDATE ctx_materials SET organize_state='failed' WHERE id=?", (mid,))
    assert client.post(path + "/ignore", json={"id": mid}).status_code == 403
    assert client.post(path + "/ignore", json={}, headers=W).status_code == 400
    assert client.post(path + "/ignore", json={"id": mid}, headers=W).json() == {"changed": True}
    counts = client.get(path + "/status?counts=1").json()
    assert counts["failed"] == 0 and counts["ignored"] == 1
    assert client.get(path + "/status?ignored=1").json()["failed_samples"][0]["id"] == mid
    assert client.post("/api/admin/context/retry_failed", json={}, headers=W).json() == {"retried": 0}
    assert client.post(path + "/restore", json={"id": mid}, headers=W).json() == {"changed": True}
    assert client.get(path + "/status").json()["failed_samples"][0]["preview"] == "保留原始材料"


def test_correction_includes_late_confirmed_speaker_and_reading(rt: Runtime) -> None:
    import json

    # Keep all 70 lines in one local day so the two replies cover one summary and one correction.
    start = (utcnow().astimezone(rt.summarizer.tz) - timedelta(days=1)).replace(hour=12)
    source = rt.store.ensure_source("meeting", "device")
    for i in range(70):
        at = start + timedelta(seconds=i * 4)
        sid = rt.store.add_segment(source, None, at, at + timedelta(seconds=3), "zh", f"会议记录第{i}条", "me")
    chat = FakeChatClient([
        '{"summary":"我负责联调","my_todos":["负责联调"]}',
        '{"text":"小周负责联调","my_todos":[],"their_commitments":["小周负责联调"]}',
    ])
    rt.summarizer.chat = chat
    assert rt.summarizer.run_summary(utcnow()) == 1
    mid = rt.store.memories()[0].id
    rt.store.set_segment_speaker([f"s:{sid}"], "小周")
    with rt.store._tx() as c:
        c.execute("INSERT INTO ctx_transcript_readings VALUES (?, '我负责联调')", (sid,))
    client = local(rt)
    result = client.post("/api/admin/memories/correct", headers=W,
                         json={"id": mid, "note": "联调是小周负责，不是我"})
    assert result.is_success, result.text
    data = json.loads(chat.requests[-1]["messages"][1]["content"])
    assert data["transcript"][-1] == {"text": "我负责联调", "speaker": "person:小周", "speaker_confirmed": True}
    assert "person:小周" in data["memory"]["details"]["participants"]
    assert "person:小周" in result.json()["details"]["participants"]
    assert client.get("/api/admin/journal/tasks").json()["total"] == 0
    assert client.get("/api/admin/journal/tasks?category=their_commitments").json()["total"] == 1


def test_optional_audio_model_install_requires_owner(rt, monkeypatch):
    calls = []
    monkeypatch.setattr("locket_server.speaker.ensure_model", lambda path, url, mirror: calls.append(path))
    url = "/api/admin/audio_model/download"
    c = local(rt)
    assert c.post(url, json={"kind": "speaker"}).status_code == 403
    assert not calls
    response = c.post(url, headers=W, json={"kind": "speaker"})
    assert response.status_code == 200 and len(calls) == 2 and len(set(calls)) == 2
    assert c.post(url, headers=W, json={"kind": "other"}).status_code == 400
    assert c.post("/api/admin/search_settings", headers=W, json={"enabled": True}).status_code == 200
    assert not rt.semantic.downloading()


def test_admin_inputs_lifecycle_grants_and_auth(rt: Runtime, tmp_path: Path) -> None:
    from locket_server.inputs import Inputs

    photos = tmp_path / "photos"
    photos.mkdir()
    (photos / "sample.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)

    bot_token = rt.store.add_token("claude-bot", ["read", "memory:read"])
    admin_token = rt.store.add_token("remote-admin", ["read", "admin"])
    reader_token = rt.store.add_token("reader-only", ["read"])
    bot_id = rt.store._query("SELECT id FROM tokens WHERE name='claude-bot'")[0]["id"]

    c = local(rt)
    rc = remote(rt)
    admin_auth = {"Authorization": f"Bearer {admin_token}", **W}
    reader_auth = {"Authorization": f"Bearer {reader_token}", **W}

    # Initial GET preserves legacy `items` and includes `roots` / `agents`.
    overview = c.get("/api/admin/inputs")
    assert overview.status_code == 200
    payload = overview.json()
    assert any(item["name"] == "mic" for item in payload["items"])
    assert payload["roots"] == []
    assert any(agent["name"] == "claude-bot" and agent["token_id"] == bot_id for agent in payload["agents"])

    # Auth & CSRF guards on register.
    assert c.post("/api/admin/inputs", json={"path": str(photos)}).status_code == 403
    assert rc.post("/api/admin/inputs", json={"path": str(photos)}, headers=reader_auth).status_code == 403
    reg_admin = rc.post("/api/admin/inputs", json={"path": str(photos)}, headers=admin_auth)
    assert reg_admin.status_code == 403 and reg_admin.json()["owner_only"] is True
    assert c.post("/api/admin/inputs", json={"path": str(tmp_path / "missing")}, headers=W).status_code == 400

    # Register & scan.
    reg = c.post("/api/admin/inputs", json={"path": str(photos)}, headers=W)
    assert reg.status_code == 200, reg.text
    root_id = reg.json()["id"]

    scan = c.post(f"/api/admin/inputs/{root_id}/scan", headers=W)
    assert scan.status_code == 200 and scan.json()["files"] == 1
    assert Inputs(rt.store, enabled=lambda: True).process() is True

    listed = c.get("/api/admin/inputs").json()
    root_entry = next(r for r in listed["roots"] if r["id"] == root_id)
    assert root_entry["enabled"] is True
    assert root_entry["asset_count"] == 1
    assert root_entry["event_count"] == 1
    assert root_entry["grants"] == []

    # Events & confirm require owner and persist annotation.
    assert rc.get(f"/api/admin/inputs/{root_id}/events", headers=admin_auth).status_code == 403
    events_res = c.get(f"/api/admin/inputs/{root_id}/events")
    assert events_res.status_code == 200
    event = events_res.json()["items"][0]
    assert event["needs_confirmation"] is True
    assert event["relative_path"] == "sample.png"

    assert rc.post(
        f"/api/admin/inputs/events/{event['id']}/confirm",
        json={"text": "绕过权限"},
        headers=admin_auth,
    ).status_code == 403
    confirm = c.post(
        f"/api/admin/inputs/events/{event['id']}/confirm",
        json={"text": "设计白板草图", "occurred_at": "2026-04-01T10:00:00+08:00"},
        headers=W,
    )
    assert confirm.status_code == 200, confirm.text
    events_after = c.get(f"/api/admin/inputs/{root_id}/events").json()["items"]
    assert len(events_after) == 1
    assert events_after[0]["body"] == "设计白板草图"
    assert events_after[0]["kind"] == "confirmation"
    assert events_after[0]["needs_confirmation"] is False

    # Grant & revoke require owner; invalid action combo is rejected.
    assert rc.post(
        f"/api/admin/inputs/{root_id}/grant",
        json={"token_id": bot_id, "actions": ["summary"]},
        headers=admin_auth,
    ).status_code == 403
    assert c.post(
        f"/api/admin/inputs/{root_id}/grant",
        json={"token_id": bot_id, "actions": ["original"]},
        headers=W,
    ).status_code == 400
    g1 = c.post(
        f"/api/admin/inputs/{root_id}/grant",
        json={"token_id": bot_id, "actions": ["summary"]},
        headers=W,
    )
    assert g1.status_code == 200 and g1.json()["actions"] == ["summary"]
    g2 = c.post(
        f"/api/admin/inputs/{root_id}/grant",
        json={"token_id": bot_id, "actions": ["summary", "original"]},
        headers=W,
    )
    assert g2.status_code == 200 and g2.json()["actions"] == ["summary", "original"]

    roots_after_grant = c.get("/api/admin/inputs").json()["roots"]
    assert roots_after_grant[0]["grants"] == [{"token_id": bot_id, "name": "claude-bot", "actions": ["summary", "original"]}]

    # Ensure granted bot token actually sees the confirmed event via Inputs.list_events.
    bot_principal = rt.store.verify_token(bot_token)
    assert bot_principal is not None
    assert Inputs(rt.store, enabled=lambda: True).list_events(bot_principal)["items"][0]["body"] == "设计白板草图"

    # Revoke grant.
    g3 = c.post(f"/api/admin/inputs/{root_id}/grant", json={"token_id": bot_id, "actions": []}, headers=W)
    assert g3.status_code == 200 and g3.json()["actions"] == []
    assert Inputs(rt.store, enabled=lambda: True).list_events(bot_principal)["items"] == []

    # Toggle pause/resume.
    assert c.post(f"/api/admin/inputs/{root_id}/toggle", json={"enabled": False}, headers=W).json()["enabled"] is False
    assert c.post(f"/api/admin/inputs/{root_id}/scan", headers=W).status_code == 400
    assert c.post(f"/api/admin/inputs/{root_id}/toggle", json={"enabled": True}, headers=W).json()["enabled"] is True

    # Delete requires CSRF header and owner.
    assert c.delete(f"/api/admin/inputs/{root_id}").status_code == 403
    assert rc.delete(f"/api/admin/inputs/{root_id}", headers=admin_auth).status_code == 403
    assert c.delete(f"/api/admin/inputs/{root_id}", headers=W).status_code == 200
    assert c.get("/api/admin/inputs").json()["roots"] == []


def test_admin_evidence_links_routes_and_fallback(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    c = local(rt)
    rc = remote(rt)
    reader = rt.store.add_token("reader", ["read"])
    admin_tok = rt.store.add_token("admin-agent", ["read", "admin"])
    reader_auth = {"Authorization": f"Bearer {reader}", **W}
    admin_auth = {"Authorization": f"Bearer {admin_tok}", **W}

    # Graceful behavior when evidence_graph module is not yet merged.
    assert rt.admin is not None
    monkeypatch.setattr(rt.admin, "_make_evidence_graph", lambda: None)
    r_empty = c.get("/api/admin/evidence/links?kind=fact&id=1")
    assert r_empty.status_code == 200 and r_empty.json() == {"items": [], "available": False}
    r_unavail = c.post(
        "/api/admin/evidence/links",
        json={"src_kind": "fact", "src_id": "1", "dst_kind": "input_event", "dst_id": "e1"},
        headers=W,
    )
    assert r_unavail.status_code == 400 and r_unavail.json()["code"] == "module_unavailable"

    class FakeGraph:
        def __init__(self) -> None:
            self.links: list[dict[str, str]] = []
            self.resolved_calls: list[tuple[str, str, str]] = []

        def list_links(self, ref: object) -> list[dict[str, str]]:
            kind = getattr(ref, "kind", "")
            item_id = getattr(ref, "id", "")
            return [
                lnk for lnk in self.links
                if (lnk["src_kind"] == kind and lnk["src_id"] == item_id)
                or (lnk["dst_kind"] == kind and lnk["dst_id"] == item_id)
            ]

        def resolve_linked(self, p: Principal, ref: object, **_kw: object) -> list[dict[str, str]]:
            self.resolved_calls.append((p.name, getattr(ref, "kind", ""), getattr(ref, "id", "")))
            return self.list_links(ref)

        def link(self, p: Principal, src: object, dst: object, *, relation: str = "references",
                 origin: str = "agent", state: str = "confirmed", note: str = "") -> dict[str, str]:
            entry = {
                "id": f"lnk-{len(self.links) + 1}",
                "src_kind": getattr(src, "kind", ""),
                "src_id": getattr(src, "id", ""),
                "dst_kind": getattr(dst, "kind", ""),
                "dst_id": getattr(dst, "id", ""),
                "relation": relation,
                "origin": origin,
                "state": state,
                "note": note,
                "actor": p.name,
            }
            self.links.append(entry)
            return entry

        def unlink(self, _p: Principal, link_id: str) -> bool:
            before = len(self.links)
            self.links = [lnk for lnk in self.links if lnk["id"] != link_id]
            return len(self.links) < before

    graph = FakeGraph()
    monkeypatch.setattr(rt.admin, "_make_evidence_graph", lambda: graph)

    # Permissions & CSRF checks.
    assert rc.get("/api/admin/evidence/links?kind=fact&id=12", headers=reader_auth).status_code == 403
    assert c.post(
        "/api/admin/evidence/links",
        json={"src_kind": "fact", "src_id": "12", "dst_kind": "input_event", "dst_id": "ev-1"},
    ).status_code == 403

    created = c.post(
        "/api/admin/evidence/links",
        json={"src_kind": "fact", "src_id": "12", "dst_kind": "input_event", "dst_id": "ev-1", "note": "参考图"},
        headers=W,
    )
    assert created.status_code == 200 and created.json()["origin"] == "user"
    link_id = created.json()["id"]

    # Non-owner admin token goes through resolve_linked.
    listed_admin = rc.get("/api/admin/evidence/links?kind=fact&id=12", headers=admin_auth)
    assert listed_admin.status_code == 200 and len(listed_admin.json()["items"]) == 1
    assert graph.resolved_calls == [("admin-agent", "fact", "12")]

    # Delete requires X-Locket-Admin header.
    assert c.delete(f"/api/admin/evidence/links/{link_id}").status_code == 403
    deleted = c.delete(f"/api/admin/evidence/links/{link_id}", headers=W)
    assert deleted.status_code == 200 and deleted.json()["deleted"] is True
    assert c.get("/api/admin/evidence/links?kind=fact&id=12").json()["items"] == []


def test_admin_insights_routes_and_fallback(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    c = local(rt)
    rc = remote(rt)
    reader = rt.store.add_token("reader", ["read"])
    admin_tok = rt.store.add_token("admin-agent", ["read", "admin"])
    reader_auth = {"Authorization": f"Bearer {reader}", **W}
    admin_auth = {"Authorization": f"Bearer {admin_tok}", **W}

    # Graceful fallback when insights module is not yet merged.
    assert rt.admin is not None
    monkeypatch.setattr(rt.admin, "_make_insight_engine", lambda: None)
    empty = c.get("/api/admin/insights")
    assert empty.status_code == 200 and empty.json() == {"items": [], "available": False}
    unavail = c.post("/api/admin/insights/ins-1/respond", json={"action": "confirm"}, headers=W)
    assert unavail.status_code == 400 and unavail.json()["code"] == "module_unavailable"

    class FakeInsights:
        def __init__(self) -> None:
            self.queries: list[tuple[str, int | None, int]] = []
            self.responses: list[tuple[str, str, str, str]] = []

        def get_insights(self, p: Principal, *, entity_id: int | None = None, limit: int = 10) -> list[dict[str, object]]:
            self.queries.append((p.name, entity_id, limit))
            return [{
                "id": "ins-1",
                "kind": "commitment_due",
                "topic_key": "todo:1",
                "entity_id": entity_id,
                "summary": "周五前确认合同版本",
                "detail": "来自会议承诺",
                "origin": "observation",
                "state": "active",
                "evidence_json": '[{"kind":"fact","id":1}]',
            }]

        def respond(self, p: Principal, insight_id: str, action: str, reason: str = "",
                    suppressed_until: str | None = None) -> dict[str, object]:
            self.responses.append((p.name, insight_id, action, reason))
            return {"id": insight_id, "state": "confirmed" if action == "confirm" else action}

    engine = FakeInsights()
    monkeypatch.setattr(rt.admin, "_make_insight_engine", lambda: engine)

    assert rc.get("/api/admin/insights", headers=reader_auth).status_code == 403
    res = rc.get("/api/admin/insights?entity_id=7&limit=5", headers=admin_auth)
    assert res.status_code == 200 and res.json()["items"][0]["id"] == "ins-1"
    assert engine.queries == [("admin-agent", 7, 5)]

    assert c.post("/api/admin/insights/ins-1/respond", json={"action": "confirm"}).status_code == 403
    assert c.post("/api/admin/insights/ins-1/respond", json={"action": "bad"}, headers=W).status_code == 400
    ok = c.post(
        "/api/admin/insights/ins-1/respond",
        json={"action": "confirm", "reason": "确实需要跟进"},
        headers=W,
    )
    assert ok.status_code == 200 and ok.json()["state"] == "confirmed"
    assert engine.responses == [("owner", "ins-1", "confirm", "确实需要跟进")]


def test_journal_tasks_contract_boundaries(rt: Runtime) -> None:
    c = local(rt)
    source = rt.store.ensure_source("desk", "device")
    mid = rt.store.add_memory(source, "conversation", "例会", details={"my_todos": ["提交测试报告"]})
    # Reject unsupported status such as "cancelled"
    assert c.get("/api/admin/journal/tasks", params={"status": "cancelled"}).status_code == 400
    assert c.get("/api/admin/journal/tasks", params={"status": "other"}).status_code == 200

    res = c.get("/api/admin/journal/tasks", params={"status": "open"})
    assert res.status_code == 200
    item, = res.json()["items"]
    assert item["due"] is None  # Do not fabricate a due date when missing

    # Toggle done then uncheck returns to open (not cancelled)
    assert c.post("/api/admin/journal/tasks/toggle", json={"id": item["id"], "done": True}, headers=W).status_code == 200
    assert c.get("/api/admin/journal/tasks", params={"status": "done"}).json()["total"] == 1
    assert c.post("/api/admin/journal/tasks/toggle", json={"id": item["id"], "done": False}, headers=W).status_code == 200
    assert c.get("/api/admin/journal/tasks", params={"status": "open"}).json()["total"] == 1
    assert c.get("/api/admin/journal/tasks", params={"status": "done"}).json()["total"] == 0
    assert mid > 0


def test_agent_display_name_over_http(rt: Runtime) -> None:
    client = local(rt)
    connection = client.post("/api/admin/connections", headers=W, json={
        "name": "desk", "client": "workbuddy", "via": "local", "scopes": ["work:write"],
    }).json()
    version = client.get("/api/admin/connections/grants").json()["items"][0]["version"]
    response = client.post("/api/admin/connections/update", headers=W, json={
        "name": "desk", "display_name": "办公室 WorkBuddy", "grant_version": version,
    })
    assert response.status_code == 200, response.text
    item = client.get("/api/admin/tokens").json()["items"][0]
    assert item["display_name"] == "办公室 WorkBuddy"
    assert item["name"] == rt.store.verify_token(connection["token"]).name == "desk"
    assert client.get("/api/admin/connections/grants").json()["items"][0]["version"] == version


def test_model_routes_insights_refresh_and_auto_decide_over_http(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    c = local(rt)
    rc = remote(rt)
    admin_tok = rt.store.add_token("admin-agent", ["read", "admin"])
    admin_auth = {"Authorization": f"Bearer {admin_tok}", **W}

    # Configure default local LLM first
    assert rt.admin is not None
    class _FakeLLM:
        def __init__(self, reply_text: str) -> None:
            self.reply_text = reply_text
            self.model = "fake-model"
            self.context_window = 32768
            self.output_tokens = 4096

        def list_models(self) -> list[str]:
            return ["model-a", "model-b"]

        def chat(self, messages, tools=None):  # noqa: ANN001
            from locket_server.llm import ChatReply
            return ChatReply(self.reply_text)

        def describe(self) -> str:
            return self.model

    monkeypatch.setattr(rt.admin, "_make_client", lambda url, key, model: _FakeLLM("OK"))
    res_llm = c.post("/api/admin/llm", headers=W, json={
        "provider": "custom", "base_url": "http://127.0.0.1:11434/v1", "model": "model-a", "consent": False,
    })
    assert res_llm.status_code == 200, res_llm.text

    # Non-owner cannot modify task routes
    assert rc.post("/api/admin/routes", headers=admin_auth, json={
        "task": "insights", "mode": "same_endpoint", "model": "model-b",
    }).status_code == 403

    # Cloud custom route requires consent
    cloud_no_consent = c.post("/api/admin/routes", headers=W, json={
        "task": "insights", "mode": "custom", "provider": "custom",
        "base_url": "https://api.example.com/v1", "model": "strong-model", "consent": False,
    })
    assert cloud_no_consent.status_code == 400 or cloud_no_consent.json().get("code") == "consent_required"

    # List & test models on same endpoint, then save dedicated insights model
    m_res = c.post("/api/admin/routes/models", headers=W, json={
        "task": "insights", "mode": "same_endpoint",
    })
    assert m_res.status_code == 200 and m_res.json()["models"] == ["model-a", "model-b"]
    t_res = c.post("/api/admin/routes/test", headers=W, json={
        "task": "insights", "mode": "same_endpoint", "model": "model-b",
    })
    assert t_res.status_code == 200 and t_res.json()["ok"] is True

    r_save = c.post("/api/admin/routes", headers=W, json={
        "task": "insights", "mode": "same_endpoint", "model": "model-b",
    })
    assert r_save.status_code == 200, r_save.text
    assert r_save.json()["routes"]["insights"]["model"] == "model-b"
    assert r_save.json()["routes"]["insights"]["shared"] is False
    assert r_save.json()["routes"]["insights"]["same_endpoint"] is True
    assert rt.insights_chat.model == "model-b"

    # Reset back to default
    r_reset = c.post("/api/admin/routes", headers=W, json={"task": "insights", "mode": "default"})
    assert r_reset.status_code == 200 and r_reset.json()["routes"]["insights"]["shared"] is True

    # Overview metadata + manual refresh endpoint
    rt.insights_chat = _FakeLLM('{"insights": []}')
    ov = c.get("/api/admin/insights?view=overview&limit=3")
    assert ov.status_code == 200 and ov.json()["interval_hours"] == 2
    rf = c.post("/api/admin/insights/refresh", headers=W, json={})
    assert rf.status_code == 200 and rf.json()["ok"] is True

    # Auto-decide endpoint works cleanly on empty queue
    rt.chat = _FakeLLM('{"decisions": []}')
    if rt.context_organizer is not None:
        rt.context_organizer.chat = rt.chat
    ad = c.post("/api/admin/context/review/auto_decide", headers=W, json={"limit": 30})
    assert ad.status_code == 200 and ad.json()["ok"] is True and ad.json()["processed"] == 0


def test_timeline_fact_inherits_material_project_and_project_detail_includes_pure_discussion(rt: Runtime) -> None:
    now = utcnow()
    agent = Principal("agent-ws", frozenset({"read", "write", "sensitive:write"}))
    ctx = rt.service.context
    # Seed a project with one explicit work fact in a workspace.
    first = ctx.report(
        agent, client="Antigravity", session_id="s-init", session_title="初始化",
        turn={"source": "original", "user": "搭建项目骨架", "reply": "已完成初始化"},
        report_kind="conversation", occurred_at=(now - timedelta(minutes=20)).isoformat(),
        project="WorkspaceProj", device_id="mac-1", workspace_path="/tmp/ws-proj",
    )
    with rt.store._tx() as conn:
        pid = ctx.repo.create_entity(conn, kind="project", name="WorkspaceProj", now=now)
        f_init = ctx.repo.insert_fact(
            conn, type="progress", statement="完成项目骨架初始化", topic_key="init",
            event_at=now - timedelta(minutes=20), due_at=None, received_at=now,
            state="confirmed", origin="agent_reported", sensitivity="normal",
            supersedes=None, conflict_of=None, owner_token=agent.name, source_client="Antigravity",
            entity_ids=[pid], material_id=first["material_id"], organized=True, now=now, actor=agent.name,
        )
        conn.execute(
            "INSERT OR REPLACE INTO ctx_material_projects(material_id, project_id, source) VALUES (?, ?, 'explicit')",
            (first["material_id"], pid),
        )
        conn.execute(
            "INSERT OR REPLACE INTO ctx_agent_report_summaries(material_id, session_id, topic, summary, title_hint, retry_at)"
            " VALUES (?, 's-init', '初始化', '完成项目初始化', '初始化', '')",
            (first["material_id"],),
        )
        conn.execute("UPDATE ctx_materials SET organize_state='done' WHERE id=?", (first["material_id"],))

    # Work fact WITHOUT ctx_fact_entities, only linked via ctx_material_projects on its material.
    m_leak = ctx.report(
        agent, client="Antigravity", session_id="s-leak", session_title="方案选型",
        turn={"source": "original", "user": "选定方案 2", "reply": "已记录方案 2"},
        report_kind="conversation", occurred_at=(now - timedelta(minutes=10)).isoformat(),
        device_id="mac-1", workspace_path="/tmp/ws-proj",
    )
    # Pure-discussion dialogue in same project workspace with NO work fact produced.
    m_disc = ctx.report(
        agent, client="Antigravity", session_id="s-disc", session_title="权限想法讨论",
        turn={"source": "original", "user": "非客户端访问还需要密码吗？", "reply": "取决于是否设置了控制台密码。"},
        report_kind="conversation", occurred_at=(now - timedelta(minutes=2)).isoformat(),
        device_id="mac-1", workspace_path="/tmp/ws-proj",
    )
    # Discussion with only a proposed (unconfirmed) work fact must still remain visible in project detail.
    m_prop = ctx.report(
        agent, client="Antigravity", session_id="s-prop", session_title="待确认讨论",
        turn={"source": "original", "user": "也许后续要加导出", "reply": "已记下建议"},
        report_kind="conversation", occurred_at=(now - timedelta(minutes=3)).isoformat(),
        device_id="mac-1", workspace_path="/tmp/ws-proj",
    )
    # Sensitive pure-discussion dialogue must be hidden from non-sensitive viewer.
    m_sens = ctx.report(
        agent, client="Antigravity", session_id="s-sens", session_title="敏感讨论",
        turn={"source": "original", "user": "讨论内部密钥", "reply": "已说明"},
        report_kind="conversation", sensitivity="sensitive",
        occurred_at=(now - timedelta(minutes=1)).isoformat(),
        device_id="mac-1", workspace_path="/tmp/ws-proj",
    )
    with rt.store._tx() as conn:
        f_leak = ctx.repo.insert_fact(
            conn, type="decision", statement="选定多会话方案 2", topic_key="design",
            event_at=now - timedelta(minutes=10), due_at=None, received_at=now,
            state="confirmed", origin="agent_reported", sensitivity="normal",
            supersedes=None, conflict_of=None, owner_token=agent.name, source_client="Antigravity",
            entity_ids=[], material_id=m_leak["material_id"], organized=True, now=now, actor=agent.name,
        )
        conn.execute(
            "INSERT OR REPLACE INTO ctx_material_projects(material_id, project_id, source) VALUES (?, ?, 'explicit')",
            (m_leak["material_id"], pid),
        )
        conn.execute(
            "INSERT OR REPLACE INTO ctx_agent_report_summaries(material_id, session_id, topic, summary, title_hint, retry_at)"
            " VALUES (?, 's-leak', '方案选型', '讨论并选定方案 2', '方案选型', '')",
            (m_leak["material_id"],),
        )
        conn.execute("UPDATE ctx_materials SET organize_state='done' WHERE id=?", (m_leak["material_id"],))

        conn.execute(
            "INSERT OR REPLACE INTO ctx_material_projects(material_id, project_id, source) VALUES (?, ?, 'explicit')",
            (m_disc["material_id"], pid),
        )
        conn.execute(
            "INSERT OR REPLACE INTO ctx_agent_report_summaries(material_id, session_id, topic, summary, title_hint, retry_at)"
            " VALUES (?, 's-disc', '权限想法讨论', '解答了浏览器直连是否需要密码的问题', '权限想法讨论', '')",
            (m_disc["material_id"],),
        )
        conn.execute("UPDATE ctx_materials SET organize_state='done' WHERE id=?", (m_disc["material_id"],))

        ctx.repo.insert_fact(
            conn, type="next", statement="考虑增加导出功能", topic_key="export",
            event_at=now - timedelta(minutes=3), due_at=None, received_at=now,
            state="proposed", origin="organizer_inferred", sensitivity="normal",
            supersedes=None, conflict_of=None, owner_token=agent.name, source_client="Antigravity",
            entity_ids=[pid], material_id=m_prop["material_id"], organized=True, now=now, actor=agent.name,
        )
        conn.execute(
            "INSERT OR REPLACE INTO ctx_material_projects(material_id, project_id, source) VALUES (?, ?, 'explicit')",
            (m_prop["material_id"], pid),
        )
        conn.execute(
            "INSERT OR REPLACE INTO ctx_agent_report_summaries(material_id, session_id, topic, summary, title_hint, retry_at)"
            " VALUES (?, 's-prop', '待确认讨论', '讨论了是否要增加导出功能', '待确认讨论', '')",
            (m_prop["material_id"],),
        )
        conn.execute("UPDATE ctx_materials SET organize_state='done' WHERE id=?", (m_prop["material_id"],))

        conn.execute(
            "INSERT OR REPLACE INTO ctx_material_projects(material_id, project_id, source) VALUES (?, ?, 'explicit')",
            (m_sens["material_id"], pid),
        )
        conn.execute(
            "INSERT OR REPLACE INTO ctx_agent_report_summaries(material_id, session_id, topic, summary, title_hint, retry_at)"
            " VALUES (?, 's-sens', '敏感讨论', '敏感对话摘要', '敏感讨论', '')",
            (m_sens["material_id"],),
        )
        conn.execute("UPDATE ctx_materials SET organize_state='done' WHERE id=?", (m_sens["material_id"],))

    client = local(rt)
    # 1. Fact without ctx_fact_entities inherits ctx_material_projects -> kind=project, NOT kind=agent
    proj_rows = client.get("/api/admin/journal/timeline", params={"kind": "project"}).json()["items"]
    leak_row = next(r for r in proj_rows if r["id"] == f"f:{f_leak}")
    assert leak_row["projects"] == [{"id": f"entity:{pid}", "name": "WorkspaceProj"}]
    assert leak_row["fact_type"] == "decision"
    agent_rows = client.get("/api/admin/journal/timeline", params={"kind": "agent"}).json()["items"]
    assert all(r["id"] != f"f:{f_leak}" for r in agent_rows)

    # 2. Project detail includes f_init, f_leak (via ctx_material_projects), AND pure discussion m_disc (no duplicates)
    detail = client.get("/api/admin/journal/projects/detail", params={"id": f"entity:{pid}"}).json()
    ids = [item["id"] for item in detail["items"]]
    assert f"fact:{f_init}" in ids
    assert f"fact:{f_leak}" in ids
    assert f"a:{m_disc['material_id']}" in ids
    assert f"a:{m_prop['material_id']}" in ids
    assert f"a:{m_leak['material_id']}" not in ids
    disc_item = next(item for item in detail["items"] if item["id"] == f"a:{m_disc['material_id']}")
    assert disc_item["summary"] == "解答了浏览器直连是否需要密码的问题"
    assert "非客户端访问还需要密码吗？" in (disc_item.get("body") or "")

    # 3. Non-sensitive admin principal cannot see sensitive pure discussion
    limited_tok = rt.store.add_token("viewer-nosens", ["admin", "work:read", "memory:read", "profile:read", "commitments:read", "transcript:read"])
    limited_detail = client.get(
        "/api/admin/journal/projects/detail",
        params={"id": f"entity:{pid}"},
        headers={"Authorization": f"Bearer {limited_tok}"},
    ).json()
    limited_ids = {item["id"] for item in limited_detail["items"]}
    assert f"a:{m_disc['material_id']}" in limited_ids
    assert f"a:{m_sens['material_id']}" not in limited_ids

    # 4. Bounded token cannot cross project boundaries via _MATERIAL_PROJECT_FACTS or _MATERIAL_PROJECT_DIALOGUES
    bounded_tok = rt.store.add_token("proj-bounded", ["work:read"], projects={str(pid): "read"})
    b_detail = client.get(
        "/api/admin/journal/projects/detail",
        params={"id": f"entity:{pid}"},
        headers={"Authorization": f"Bearer {bounded_tok}"},
    )
    assert b_detail.status_code == 403
    from locket_server import journal_projects
    bounded_p = Principal("proj-bounded", frozenset({"work:read"}), projects={pid: "read"})
    reports_sql, _ = journal_projects._reports(rt.service, bounded_p)
    assert "ctx_material_projects" not in reports_sql


def test_scheduled_keywords_match_daily_batch_jobs(rt: Runtime) -> None:
    now = utcnow()
    agent = Principal("workbuddy-test", frozenset({"read", "write"}))
    raw = rt.service.context.report(
        agent, client="WorkBuddy", session_id="batch-1",
        session_title="创新创业活动每日跑批 · 2026-12-18（04:00 无人值守）",
        text="完成今日活动扫描", occurred_at=now.isoformat(),
    )
    with rt.store._tx() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO ctx_agent_report_summaries(material_id, session_id, topic, summary, title_hint, retry_at)"
            " VALUES (?, 'batch-1', ?, '新增 4 场活动', ?, '')",
            (raw["material_id"], "创新创业活动每日跑批 · 2026-12-18（04:00 无人值守）", "创新创业活动每日跑批 · 2026-12-18（04:00 无人值守）"),
        )
    client = local(rt)
    sched = client.get("/api/admin/journal/timeline", params={"kind": "scheduled"}).json()["items"]
    assert any(r["id"] == f"a:{raw['material_id']}" for r in sched)
    dlg = client.get("/api/admin/journal/timeline", params={"kind": "dialogue"}).json()["items"]
    assert all(r["id"] != f"a:{raw['material_id']}" for r in dlg)


def test_llm_and_route_fallback_configuration(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    from locket_server.llm import FallbackChatClient, build_chat_client

    monkeypatch.setattr(rt, "chat_factory", build_chat_client)
    c = local(rt)
    rc = remote(rt)
    admin_tok = rt.store.add_token("admin-fb", ["read", "admin"])
    admin_auth = {"Authorization": f"Bearer {admin_tok}", **W}

    seen: list[tuple[str, str | None, str]] = []

    class _MockLLM:
        def __init__(self, url: str, key: str | None, model: str) -> None:
            self.url = url
            self.key = key
            self.model = model

        def list_models(self) -> list[str]:
            seen.append((self.url, self.key, "list"))
            return ["model-primary", "model-backup", "model-route-fb"]

        def chat(self, messages, tools=None):  # noqa: ANN001, ANN201
            seen.append((self.url, self.key, self.model))
            return type("R", (), {"content": "OK", "tool_calls": []})()

    monkeypatch.setattr(rt.admin, "_make_client", _MockLLM)

    # 1. Save main LLM with fallback reusing primary endpoint
    r = c.post("/api/admin/llm", headers=W, json={
        "provider": "custom",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "model-primary",
        "api_key": "sk-primary-secret",
        "consent": False,
        "fallback": {"enabled": True, "reuse_endpoint": "primary", "model": "model-backup"},
    })
    assert r.status_code == 200, r.text
    assert isinstance(rt.chat, FallbackChatClient)
    assert rt.chat.primary.model == "model-primary"
    assert rt.chat.fallback.model == "model-backup"

    settings = c.get("/api/admin/settings").json()
    assert settings["llm"]["fallback"]["enabled"] is True
    assert settings["llm"]["fallback"]["same_endpoint"] is True
    assert settings["llm"]["fallback"]["model"] == "model-backup"
    # Existing endpoints never leak raw API keys
    eps = settings["llm"]["existing_endpoints"]
    assert any(ep["id"] == "llm" and ep["has_key"] for ep in eps)
    assert "sk-primary-secret" not in str(settings)

    # 2. Non-owner cannot save fallback
    assert rc.post("/api/admin/llm", headers=admin_auth, json={
        "provider": "custom", "base_url": "http://127.0.0.1:11434/v1", "model": "model-primary",
        "fallback": {"enabled": True, "reuse_endpoint": "primary", "model": "x"},
    }).status_code == 403

    # 3. Cloud fallback without consent rejected
    bad = c.post("/api/admin/llm", headers=W, json={
        "provider": "custom", "base_url": "http://127.0.0.1:11434/v1", "model": "model-primary",
        "fallback": {"enabled": True, "provider": "custom", "base_url": "https://fb.example.com/v1", "model": "m", "consent": False},
    })
    assert bad.status_code == 400 and bad.json()["code"] == "consent_required"

    # 4. Omitting fallback preserves existing fallback
    r_keep = c.post("/api/admin/llm", headers=W, json={
        "provider": "custom", "base_url": "http://127.0.0.1:11434/v1", "model": "model-primary",
    })
    assert r_keep.status_code == 200
    assert rt.cfg.llm.fallback is not None and rt.cfg.llm.fallback.model == "model-backup"

    # 5. New custom cloud fallback stores key in dedicated env var without clobbering primary key
    r_new_fb = c.post("/api/admin/llm", headers=W, json={
        "provider": "custom", "base_url": "http://127.0.0.1:11434/v1", "model": "model-primary",
        "fallback": {
            "enabled": True,
            "provider": "custom",
            "base_url": "https://fb.example.com/v1",
            "api_key": "sk-fb-secret",
            "model": "fb-cloud",
            "consent": True,
        },
    })
    assert r_new_fb.status_code == 200, r_new_fb.text
    assert rt.cfg.llm.api_key() == "sk-primary-secret"
    assert rt.cfg.llm.fallback is not None and rt.cfg.llm.fallback.api_key() == "sk-fb-secret"
    assert rt.cfg.llm.fallback.api_key_env == "LOCKET_LLM_FALLBACK_API_KEY"

    # 6. List/test fallback via reuse_endpoint and fallback=True
    m_reuse = c.post("/api/admin/llm/models", headers=W, json={"reuse_endpoint": "llm", "fallback": True})
    assert m_reuse.status_code == 200 and "model-backup" in m_reuse.json()["models"]
    assert seen[-1] == ("http://127.0.0.1:11434/v1", "sk-primary-secret", "list")
    t_fb = c.post("/api/admin/llm/test", headers=W, json={"provider": "custom", "model": "fb-cloud", "fallback": True})
    assert t_fb.status_code == 200 and t_fb.json()["ok"] is True
    assert seen[-1] == ("https://fb.example.com/v1", "sk-fb-secret", "fb-cloud")

    # 7. Task route with fallback reusing existing llm_fallback endpoint
    r_route = c.post("/api/admin/routes", headers=W, json={
        "task": "insights",
        "mode": "same_endpoint",
        "model": "model-primary",
        "fallback": {"enabled": True, "reuse_endpoint": "llm_fallback", "model": "model-route-fb"},
    })
    assert r_route.status_code == 200, r_route.text
    assert isinstance(rt.insights_chat, FallbackChatClient)
    assert rt.insights_chat.fallback.model == "model-route-fb"
    assert r_route.json()["routes"]["insights"]["fallback"]["configured"] is True
    assert r_route.json()["routes"]["insights"]["fallback"]["model"] == "model-route-fb"

    # 8. Task route test with reuse_endpoint
    tr_res = c.post("/api/admin/routes/test", headers=W, json={
        "task": "insights", "mode": "custom", "reuse_endpoint": "llm_fallback", "model": "model-route-fb", "fallback": True,
    })
    assert tr_res.status_code == 200 and tr_res.json()["ok"] is True

    # 9. Reset route clears both primary and fallback
    r_reset = c.post("/api/admin/routes", headers=W, json={"task": "insights", "mode": "default"})
    assert r_reset.status_code == 200
    assert "insights" not in rt.cfg.routes

    # 10. Disable LLM clears main fallback
    assert c.post("/api/admin/llm/disable", headers=W, json={}).status_code == 200
    assert rt.cfg.llm.fallback is None


def test_llm_context_window_and_batch_retry_failed_api(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    c = local(rt)
    monkeypatch.setattr(
        rt.admin,
        "_make_client",
        lambda url, key, model: type(
            "M", (), {"list_models": lambda self: ["m1"], "chat": lambda self, *a, **k: type("R", (), {"content": "OK", "tool_calls": []})()}
        )(),
    )
    r_llm = c.post("/api/admin/llm", headers=W, json={
        "provider": "custom",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "m1",
        "consent": False,
        "context_window": 131072,
        "output_tokens": 16384,
    })
    assert r_llm.status_code == 200, r_llm.text
    st = c.get("/api/admin/settings").json()
    assert st["llm"]["context_window"] == 131072
    assert st["llm"]["output_tokens"] == 16384

    # Seed 3 failed materials and verify batch retry by ids + reject invalid ids
    p = Principal("batch-test", frozenset({"read", "write"}))
    m1 = rt.service.context.report(p, text="item-1")["material_id"]
    m2 = rt.service.context.report(p, text="item-2")["material_id"]
    with rt.store._tx() as conn:
        conn.execute(
            "UPDATE ctx_materials SET organize_state='failed', organize_error='LLMError: 模型返回空内容' WHERE id IN (?, ?)",
            (m1, m2),
        )
    assert c.post("/api/admin/context/retry_failed", headers=W, json={"ids": []}).status_code == 400
    assert c.post("/api/admin/context/retry_failed", headers=W, json={"ids": [True]}).status_code == 400
    assert c.post("/api/admin/context/retry_failed", headers=W, json={"id": m1, "ids": [m2]}).status_code == 400
    res_sel = c.post("/api/admin/context/retry_failed", headers=W, json={"ids": [m1]})
    assert res_sel.status_code == 200 and res_sel.json() == {"retried": 1}
    res_all = c.post("/api/admin/context/retry_failed", headers=W, json={})
    assert res_all.status_code == 200 and res_all.json() == {"retried": 1}


def test_complete_recording_export(rt: Runtime) -> None:
    import io
    import wave
    from locket_server.audio import write_wav
    from locket_server.permissions import MANAGER_SCOPES

    store = rt.store
    t = utcnow() - timedelta(minutes=2)
    src = store.ensure_source("mic", "mic")
    system = store.ensure_source("locket", "system")
    def at(seconds: float):
        return t + timedelta(seconds=seconds)

    def audio(name: str, offset: int, pcm: bytes) -> int:
        write_wav(store.audio_dir / name, pcm)
        return store.add_audio(src, name, at(offset), len(pcm) / 32000)

    def segment(aid: int, start: float, end: float) -> int:
        return store.add_segment(src, aid, at(start), at(end), "zh", "话")

    a, b, c = (bytes([n, 0]) * 16000 for n in (1, 2, 3))
    second = audio("second.wav", 4, b + c)
    first = audio("first.wav", 0, a)
    last = segment(second, 4, 5)
    segment(second, 5, 6)
    one = segment(first, 0, 0.3)
    two = segment(first, 0.5, 0.9)
    segment(audio("unrelated.wav", 2, c), 2, 3)
    mid = store.add_memory(system, "conversation", "摘要", covers_from=t, covers_to=at(6), source_ids=[src])
    with store._tx() as db:
        db.execute("INSERT OR REPLACE INTO summary_state(memory_id,linked) VALUES(?,1)", (mid,))
        db.executemany("INSERT INTO summary_segments VALUES(?,?)", [(mid,s) for s in (last, one, two)])

    url = f"/api/admin/conversation/audio?id=m:{mid}"
    client = local(rt)
    result = client.get(url)
    assert result.status_code == 200, result.content[:200]
    assert result.headers["cache-control"] == "no-store"
    assert result.headers["content-disposition"].endswith(f'locket-{mid}.wav"')
    with wave.open(io.BytesIO(result.content)) as wav:
        assert wav.getparams()[:3] == (1, 2, 16000)
        assert wav.readframes(wav.getnframes()) == a + b
    assert client.get("/api/admin/conversation/audio?id=s:1").status_code == 400
    assert client.get("/api/admin/conversation/audio?id=m:999999").status_code == 400
    agent = remote(rt)
    for scopes in (["read"], ["admin"], ["admin", "memory:read"]):
        token = store.add_token("-".join(scopes), scopes)
        assert agent.get(url, headers={"Authorization": f"Bearer {token}"}).status_code == 403
    auth = {"Authorization": "Bearer " + store.add_token("manager", sorted(MANAGER_SCOPES))}
    info = agent.get(f"/api/admin/conversation?id=m:{mid}", headers=auth).json()
    assert info["audio_export_path"] == url
    assert agent.get(url, headers=auth).content == result.content
    assert store.admin_log()[0]["action"] == "export_conversation_audio"
    (store.audio_dir / "second.wav").write_bytes(b"RIFF")
    assert client.get(url).status_code == 410
    (store.audio_dir / "second.wav").unlink()
    assert client.get(url).status_code == 410
    store.discard_audio(second)
    assert client.get(url).status_code == 410


def test_legacy_summary_export_retention_and_path(rt: Runtime) -> None:
    from locket_server.audio import write_wav

    store = rt.store
    t = utcnow() - timedelta(hours=rt.cfg.audio_hours + 1)
    src = store.ensure_source("mic", "mic")
    system = store.ensure_source("locket", "system")
    other = store.ensure_source("other", "mic")
    end = t + timedelta(seconds=1)
    write_wav(store.audio_dir / "old.wav", b"\x01\x00" * 16000)
    aid = store.add_audio(src, "old.wav", t, 1)
    store.add_segment(src, aid, t, end, "zh", "旧录音")
    store.add_segment(other, None, t, end, "zh", "另一来源")
    mid = store.add_memory(system, "summary", "旧摘要", covers_from=t, covers_to=end, source_ids=[src])
    url = f"/api/admin/conversation/audio?id=m:{mid}"
    client = local(rt)
    assert client.get(url).status_code == 410
    store.set_keep(aid, True)
    assert client.get(url).content == (store.audio_dir / "old.wav").read_bytes()
    write_wav(store.audio_dir.parent / "outside.wav", b"\x02\x00" * 16000)
    with store._tx() as db:
        db.execute("UPDATE audio SET path='../outside.wav' WHERE id=?", (aid,))
    assert client.get(url).status_code == 410
