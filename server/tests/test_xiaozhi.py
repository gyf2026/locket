"""模拟一台运行小智官方固件的设备:OTA、激活码配对、WebSocket、Opus 音频、唤起词对话。"""

import json
import os
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from queue import Queue

import numpy as np
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from locket_server.app import build_runtime, create_app
from locket_server.asr import FakeASR, Transcript, Word
from locket_server.config import load_config
from locket_server.llm import ChatReply, FakeChatClient, ToolCall
from locket_server.opus import encode_opus
from locket_server.recording_api import MAX_RECORDING_BYTES
from locket_server.speaker import FakeEmbedder
from locket_server.store import MAX_PENDING_DEVICES, Store
from locket_server.tts import FakeTTS
from locket_server.xiaozhi import is_confirmation, is_local_request, strip_wake_word

MAC = "02:00:00:00:00:01"  # 本地管理地址,测试用
HEADERS = {"Device-Id": MAC, "Client-Id": "d4731797-uuid", "User-Agent": "xingzhi-cube-1.54tft-wifi/2.0.5"}
SYSINFO = {"application": {"name": "xiaozhi", "version": "2.0.5"}, "board": {"type": "xingzhi-cube-1.54tft-wifi"}}


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)


class Env:
    def __init__(self, asr_script: list[str], chat_replies: list) -> None:
        self.asr = FakeASR(asr_script)
        self.chat = FakeChatClient(chat_replies)
        self.tts = FakeTTS()
        self.rt = build_runtime(load_config(), asr=self.asr, chat=self.chat, tts=self.tts)
        self.client = TestClient(create_app(self.rt), base_url="http://192.168.1.10:8765", client=("192.168.1.25", 5000))

    def ota(self, **headers: str) -> dict:
        r = self.client.post("/xiaozhi/ota/", json=SYSINFO, headers={**HEADERS, **headers})
        assert r.status_code == 200, r.text
        return r.json()

    def narrate(self):
        from dataclasses import replace
        cfg = self.rt.cfg
        self.rt.apply(replace(cfg, features=replace(cfg.features, narrators=("esp32:" + MAC,))))

    def pair(self, *, voice: bool = True) -> str:
        body = self.ota()
        store = Store(self.rt.cfg.db_path, self.rt.cfg.audio_dir)
        assert store.approve_device(body["activation"]["code"], voice=voice) is not None
        store.close()
        return body["websocket"]["token"]


@pytest.fixture
def env() -> Iterator[Env]:
    e = Env([], [])
    with e.client:
        yield e


def speech_packets(seconds: float) -> list[bytes]:
    t = np.arange(int(16000 * seconds)) / 16000
    return encode_opus((0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), 16000, rate=16000)


def silence_packets(seconds: float) -> list[bytes]:
    return encode_opus(np.zeros(int(16000 * seconds), dtype=np.float32), 16000, rate=16000)


# --- 纯函数 ---


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("小智,我今天开了哪些会?", "我今天开了哪些会"),
        ("小智小智 帮我查一下", "小智 帮我查一下"),
        ("  小智。", ""),
        ("今天小智说的", None),
        ("LOCKET what did I say", "what did I say"),
    ],
)
def test_strip_wake_word(text: str, expected: str | None) -> None:
    assert strip_wake_word(text, ("小智", "Locket")) == expected


def test_confirmation_words() -> None:
    assert is_confirmation("确认。") and is_confirmation("是的") and not is_confirmation("确认一下明天的会")


def test_is_local_request_rejects_proxied() -> None:
    assert is_local_request("127.0.0.1", {})
    assert not is_local_request("127.0.0.1", {"x-forwarded-for": "8.8.8.8"})
    assert not is_local_request("127.0.0.1", {"tailscale-funnel-request": "?1"})
    assert not is_local_request("192.168.1.5", {})


# --- OTA 与配对 ---


def test_ota_new_device_gets_activation(env: Env) -> None:
    body = env.ota()
    assert body["firmware"] == {"version": "2.0.5", "url": ""}
    assert abs(body["server_time"]["timestamp"] / 1000 - time.time()) < 5
    assert body["websocket"]["url"] == "ws://192.168.1.10:8765/xiaozhi/v1/"
    assert body["websocket"]["token"].startswith("lk_")
    act = body["activation"]
    assert len(act["code"]) == 6 and act["code"].isdigit() and act["challenge"]
    assert "locket" not in act["message"].lower()


def test_ota_rejects_bad_device_id(env: Env) -> None:
    r = env.client.post("/xiaozhi/ota/", json=SYSINFO, headers={**HEADERS, "Device-Id": "nope"})
    assert r.status_code == 400


def test_activation_flow(env: Env) -> None:
    body = env.ota()
    challenge = body["activation"]["challenge"]
    assert env.client.post("/xiaozhi/ota/activate", json={"challenge": challenge}).status_code == 202
    store = Store(env.rt.cfg.db_path, env.rt.cfg.audio_dir)
    device = store.approve_device(body["activation"]["code"])
    assert device is not None and device.name == "xiaozhi-000001"
    assert store.verify_token(body["websocket"]["token"]).scopes == frozenset({"write"})  # type: ignore[union-attr]
    assert store.approve_device(body["activation"]["code"]) is None  # 不能重复使用
    store.close()
    assert env.client.post("/xiaozhi/ota/activate", json={"challenge": challenge}).status_code == 200
    assert env.client.post("/xiaozhi/ota/activate", json={"challenge": "x"}).status_code == 404
    # 已配对的设备:只下发地址,不再下发令牌,也没有激活码
    again = env.ota()
    assert again["websocket"] == {"url": "ws://192.168.1.10:8765/xiaozhi/v1/"} and "activation" not in again


def test_only_latest_code_valid(env: Env) -> None:
    first = env.ota()["activation"]["code"]
    second = env.ota()["activation"]["code"]
    store = Store(env.rt.cfg.db_path, env.rt.cfg.audio_dir)
    if first != second:
        assert store.approve_device(first) is None
    assert store.approve_device(second) is not None
    store.close()


def test_expired_code(env: Env) -> None:
    code = env.ota()["activation"]["code"]
    store = Store(env.rt.cfg.db_path, env.rt.cfg.audio_dir)
    store._conn.execute("UPDATE devices SET code_expires_at = '2000-01-01T00:00:00.000+00:00'")
    assert store.approve_device(code) is None
    store.close()


def test_wss_url_behind_tunnel(env: Env) -> None:
    body = env.ota(**{"X-Forwarded-Proto": "https", "X-Forwarded-Host": "locket.tail1234.ts.net"})
    assert body["websocket"]["url"] == "wss://locket.tail1234.ts.net/xiaozhi/v1/"


def test_public_ota_cannot_pair_or_disclose_device_state(env: Env) -> None:
    env.pair()
    public = TestClient(env.client.app, base_url="https://locket.example.com", client=("203.0.113.24", 1111))
    relay = TestClient(env.client.app, base_url="https://locket.example.com", client=("127.0.0.1", 2222))
    for client, proxy in [(public, {}), (relay, {"X-Forwarded-For": "203.0.113.24"})]:
        known = client.post("/xiaozhi/ota/", headers={**HEADERS, **proxy})
        unknown = client.post("/xiaozhi/ota/", headers={**HEADERS, **proxy, "Device-Id": "02:00:00:00:00:02"})
        assert known.json() == unknown.json() == {"websocket": {"url": "wss://locket.example.com/xiaozhi/v1/"}}
    assert len(env.rt.store.list_devices()) == 1


def test_standard_pairing_limits_and_prunes(env: Env) -> None:
    store = env.rt.store
    for n in range(12):
        assert env.client.post("/xiaozhi/ota/", json=SYSINFO, headers={
            **HEADERS, "Device-Id": f"02:00:00:00:01:{n:02x}",
        }).status_code == 200
    limited = env.client.post("/xiaozhi/ota/", json=SYSINFO, headers=HEADERS)
    assert limited.status_code == 429 and limited.headers["Retry-After"] == "60"
    assert len(store.list_devices()) == 12
    for n in range(MAX_PENDING_DEVICES - 12):
        assert store.start_pairing(f"02:00:00:00:02:{n:02x}", "board")
    assert store.start_pairing("02:00:00:00:03:01", "board") is None
    store._conn.execute("UPDATE devices SET code_expires_at = '2000-01-01T00:00:00.000+00:00'")
    assert store.list_devices() == []
    assert store.start_pairing("02:00:00:00:03:01", "board")


def test_strict_access_does_not_trust_headerless_loopback(env: Env) -> None:
    from dataclasses import replace

    local = TestClient(env.client.app, base_url="http://localhost:8765", client=("127.0.0.1", 1111))
    env.rt.cfg = replace(env.rt.cfg, require_access_token=True)
    assert local.get("/api/status").status_code == 401
    assert local.get("/api/admin/session").status_code == 401
    assert "activation" not in local.post("/xiaozhi/ota/", headers=HEADERS).json()
    owner = env.rt.store.add_token("strict-owner", ["owner"], allow_owner=True)
    headers = {"Authorization": f"Bearer {owner}"}
    assert local.get("/api/status", headers=headers).status_code == 200
    assert local.get("/api/admin/session", headers=headers).status_code == 200


def test_setup_voice_is_explicit_and_never_grants_delete(env: Env) -> None:
    secret = env.rt.store.create_device_setup_link(voice=True)
    response = env.client.post(f"/xiaozhi/setup/{secret}/ota/", json=SYSINFO, headers=HEADERS)
    token = env.rt.store.verify_token(response.json()["websocket"]["token"])
    assert token and token.scopes == frozenset({"read", "write"})


def test_hotspot_setup_authorizes_first_boot_and_reuses_address(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    base = "https://locket.example.ts.net:8443"
    monkeypatch.setattr("locket_server.admin.Tailscale.status", lambda *args: {"mode": "funnel", "url": base})
    endpoint = "/api/admin/devices/setup"
    owner_token = env.rt.store.add_token("test-owner", ["owner"], allow_owner=True)
    admin_headers = {"X-Locket-Admin": "1", "Authorization": f"Bearer {owner_token}"}
    assert env.client.post("/api/admin/access/require_token", json={}, headers=admin_headers).status_code == 200
    admin_token = env.rt.store.add_token("test-admin", ["admin"])
    assert env.client.post(endpoint, json={"base": base}, headers={
        **admin_headers, "Authorization": f"Bearer {admin_token}",
    }).status_code == 403
    assert env.client.post(endpoint, json={"base": "https://elsewhere.test"}, headers=admin_headers).status_code == 400
    setup = env.client.post(endpoint, json={"base": base}, headers=admin_headers)
    assert setup.status_code == 200
    assert setup.headers["Cache-Control"] == "no-store"
    path = setup.json()["url"].removeprefix(base)
    assert len(setup.json()["url"]) < 256
    progress = endpoint + "/status"
    query = {"setup_id": setup.json()["setup_id"]}
    assert query["setup_id"] not in path
    assert env.client.post(progress, json=query, headers=admin_headers).json()["state"] == "waiting"
    assert env.client.post(progress, json=query, headers={
        **admin_headers, "Authorization": f"Bearer {admin_token}",
    }).status_code == 403

    headers = {**HEADERS, "X-Forwarded-Proto": "https", "X-Forwarded-Host": "locket.example.ts.net:8443"}
    first = env.client.post(path, json=SYSINFO, headers=headers)
    assert first.status_code == 200
    config = first.json()
    assert "activation" not in config
    assert config["websocket"]["url"] == f"{base.replace('https:', 'wss:')}/xiaozhi/v1/"
    assert config["websocket"]["version"] == 1
    token = config["websocket"]["token"]
    principal = env.rt.store.verify_token(token)
    assert principal is not None and principal.scopes == {"write"}
    assert env.rt.store.device(MAC).approved

    status = env.client.post(progress, json=query, headers=admin_headers).json()
    assert status["state"] == "paired" and status["name"] == principal.name
    assert not status["audio_received"] and token not in str(status)

    for changed in ({"Device-Id": "02:00:00:00:00:02"}, {"Client-Id": "different-client"}):
        assert env.client.post(path, json=SYSINFO, headers={**headers, **changed}).status_code == 404
    with pytest.raises(WebSocketDisconnect):
        with env.client.websocket_connect("/xiaozhi/v1/", headers=HEADERS) as ws:
            ws.receive_text()
    assert env.rt.store.device(MAC).approved

    second = env.client.post(path, json=SYSINFO, headers=headers)
    assert second.status_code == 200 and second.json()["websocket"] == {"url": config["websocket"]["url"]}
    env.rt.ingest.pipeline.asr = FakeASR(["热点配网录音测试"])
    with env.client.websocket_connect("/xiaozhi/v1/", headers={**HEADERS, "Authorization": f"Bearer {token}"}) as ws:
        assert hello(ws)["type"] == "hello"
        assert env.rt.hub.connections[principal.name].agent is None
        ws.send_json({"type": "listen", "state": "start", "mode": "manual"})
        for packet in speech_packets(1.5) + silence_packets(1.2):
            ws.send_bytes(packet)
        ws.send_json({"type": "listen", "state": "stop"})
    env.rt.ingest.pipeline.drain(5)
    assert [item.source for item in env.rt.store.search("热点配网")] == [principal.name]

    assert env.client.post(progress, json=query, headers=admin_headers).json()["audio_received"]
    assert env.rt.store.remove_device(principal.name)
    assert env.client.post(progress, json=query, headers=admin_headers).json()["state"] == "unavailable"
    assert env.client.post(path, json=SYSINFO, headers=headers).status_code == 404


def test_expired_hotspot_setup_does_not_create_device(env: Env) -> None:
    import hashlib

    secret = env.rt.store.create_device_setup_link(ttl_minutes=-1)
    assert env.rt.store.device_setup_status(hashlib.sha256(secret.encode()).hexdigest()) == {"state": "expired"}
    response = env.client.post(f"/xiaozhi/setup/{secret}/ota/", json=SYSINFO, headers=HEADERS)
    assert response.status_code == 404
    assert env.rt.store.device(MAC) is None


def test_esp32_cache_settings_require_device_token_and_update_live(env: Env) -> None:
    device_token = env.pair(voice=False)
    settings = "/xiaozhi/recording/settings/"
    device_headers = {**HEADERS, "Authorization": f"Bearer {device_token}"}
    assert env.client.get(settings, headers=HEADERS).status_code == 401
    assert env.client.get(settings, headers={**device_headers, "Device-Id": "02:00:00:00:00:02"}).status_code == 401
    response = env.client.get(settings, headers=device_headers)
    assert response.status_code == 200 and response.text == "180"
    assert response.headers["Cache-Control"] == "no-store"

    admin = "/api/admin/devices/esp32_cache"
    assert env.client.post(admin, headers={**device_headers, "X-Locket-Admin": "1"}, json={"minutes": 200}).status_code == 403
    owner = env.rt.store.add_token("esp32-settings-owner", ["owner"], allow_owner=True)
    owner_headers = {"Authorization": f"Bearer {owner}", "X-Locket-Admin": "1"}
    assert env.client.post(admin, headers=owner_headers, json={"minutes": 361}).status_code == 400
    response = env.client.post(admin, headers=owner_headers, json={"minutes": 210})
    assert response.status_code == 200 and response.json()["restart_needed"] == []
    assert load_config().xiaozhi.cache_minutes == 210
    assert env.client.get(settings, headers=device_headers).text == "210"
    device = env.rt.store.device(MAC)
    assert device is not None
    inputs = env.client.get("/api/admin/inputs", headers=owner_headers).json()["items"]
    entry = next(item for item in inputs if item["name"] == device.name)
    assert entry["online"] is False
    assert entry["last_contact_at"]
    assert entry["last_audio_at"] is None


def test_recording_retains_original_time_and_acknowledges_retries(env: Env) -> None:
    token = env.pair()
    path = "/xiaozhi/recording/"
    original = datetime(2026, 1, 1, 3, 4, 5, 123000, tzinfo=UTC)
    server_time = env.client.get(path + "time/")
    assert abs(int(server_time.text) / 1000 - time.time()) < 3
    headers = {
        **HEADERS, "Authorization": f"Bearer {token}", "Recording-Id": "0123456789abcdef01234567",
        "Recorded-At-Ms": str(int(original.timestamp() * 1000)),
    }
    pcm = bytes(16000 * 2)
    env.rt.ingest.pipeline.asr = FakeASR(fail=True)
    # 204 confirms durable receipt, not successful transcription.
    assert env.client.post(path, content=pcm, headers=headers).status_code == 204
    env.rt.ingest.pipeline.flush_upload_queue(force=True)
    assert env.rt.ingest.pipeline.drain(3)
    assert env.rt.store.stats()["segments"] == 0
    failed, = env.rt.ingest.pipeline.failed_transcriptions()
    assert failed["stage"] == "recognition" and failed["available"]
    assert env.rt.store.purge_audio(datetime.fromisoformat(failed["failed_at"]) + timedelta(hours=1)) == 0

    env.rt.ingest.pipeline.asr = FakeASR(["离线测试录音"])
    assert env.client.post(path, content=pcm, headers=headers).status_code == 204
    assert env.rt.store.stats()["segments"] == 0
    assert env.client.post(path, content=bytes([1, 0]) * 16000, headers=headers).status_code == 409

    assert env.rt.ingest.pipeline.retry_transcription(failed["id"])
    assert env.rt.ingest.pipeline.drain(3)
    assert not env.rt.ingest.pipeline.failed_transcriptions()
    rows = env.rt.store.search("离线测试录音")
    assert len(rows) == 1
    assert datetime.fromisoformat(rows[0].at) == original
    assert rows[0].source == env.rt.store.device(MAC).name
    assert env.rt.store.recording_upload_sources() == {rows[0].source}
    assert len(list(env.rt.store.audio_dir.glob("*.wav"))) == 1


def test_failed_device_recording_is_kept_until_the_user_deletes_it(env: Env) -> None:
    token = env.pair()
    env.rt.ingest.pipeline.asr = FakeASR(fail=True)
    recorded = datetime(2026, 1, 1, tzinfo=UTC)
    response = env.client.post("/xiaozhi/recording/", content=bytes(32_000), headers={
        **HEADERS, "Authorization": f"Bearer {token}", "Recording-Id": "0123456789abcdef01234566",
        "Recorded-At-Ms": str(int(recorded.timestamp() * 1000)),
    })
    assert response.status_code == 204
    env.rt.ingest.pipeline.flush_upload_queue(force=True)
    assert env.rt.ingest.pipeline.drain(3)
    failed, = env.rt.ingest.pipeline.failed_transcriptions()
    expired = datetime.fromisoformat(failed["failed_at"]) + timedelta(hours=25)
    # 转写失败的录音没有文字,音频就是唯一的原件:自动清理不动它。
    assert env.rt.store.purge_audio(expired) == 0
    assert env.rt.ingest.pipeline.failed_transcriptions()[0]["available"]
    # 用户主动删除(按时间范围)才会清掉。
    assert env.rt.store.delete_range(recorded, recorded + timedelta(seconds=1))["audio"] == 1
    assert env.rt.ingest.pipeline.failed_transcriptions() == []
    assert list(env.rt.store.audio_dir.glob("*.wav")) == []


def test_recording_keeps_word_times_without_speaker_labeling(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    token = env.pair()
    pipeline = env.rt.ingest.pipeline
    pipeline.labeler = None
    monkeypatch.setattr(pipeline.asr, "transcribe", lambda *_: Transcript("约好开会", "zh", (
        Word(2.5, 3.0, "约好"), Word(3.1, 3.6, "开会"),
    )))
    started_at = datetime(2026, 1, 1, 3, 4, 5, tzinfo=UTC)
    response = env.client.post("/xiaozhi/recording/", content=bytes(32000 * 12), headers={
        **HEADERS, "Authorization": f"Bearer {token}", "Recording-Id": "0123456789abcdef01234568",
        "Recorded-At-Ms": str(int(started_at.timestamp() * 1000)),
    })
    assert response.status_code == 204
    pipeline.flush_upload_queue(force=True)
    assert pipeline.drain(3)
    clip, = env.rt.store.search("约好开会")
    assert datetime.fromisoformat(clip.at) == started_at + timedelta(seconds=2.5)
    assert datetime.fromisoformat(clip.ended_at) == started_at + timedelta(seconds=3.6)
    audio, = env.rt.store.voice_recordings(15)
    assert audio["started_at"] == started_at.isoformat(timespec="milliseconds")
    assert audio["duration_s"] == 12


def test_dedicated_voice_capture_skips_transcription_and_keeps_old_backlog(env: Env) -> None:
    token = env.pair()
    device = env.rt.store.device(MAC)
    assert device is not None
    admin = TestClient(create_app(env.rt), base_url="http://localhost:8765", client=("127.0.0.1", 1))
    admin_headers = {"X-Locket-Admin": "1"}
    env.rt.admin._embedder = FakeEmbedder()
    started = admin.post("/api/admin/voice/capture/start", headers=admin_headers, json={"device": device.name})
    assert started.status_code == 200
    deadline = datetime.fromisoformat(started.json()["active_captures"][device.name])
    at = deadline - timedelta(seconds=46)
    pcm = (10000 * np.sin(2 * np.pi * 220 * np.arange(12 * 16000) / 16000)).astype("<i2").tobytes()
    for seq, recorded_at in [(1, at - timedelta(hours=2)), (2, at), (2, at)]:
        assert env.client.post("/xiaozhi/recording/", content=pcm, headers={
            **HEADERS, "Authorization": f"Bearer {token}", "Recording-Id": f"{seq:024x}",
            "Recorded-At-Ms": str(int(recorded_at.timestamp() * 1000)),
        }).status_code == 204
    env.rt.ingest.pipeline.flush_upload_queue(force=True)
    assert env.rt.ingest.pipeline.drain(3)
    assert env.asr.calls == [len(pcm)]
    voice = admin.get("/api/admin/voice").json()
    private, ordinary = voice["recordings"]
    assert private["voice_only"] and not ordinary["voice_only"]
    response = admin.post("/api/admin/voice/enroll_recording", headers=admin_headers, json={"audio_id": private["id"]})
    assert response.status_code == 200, response.text
    assert response.json()["samples"][0]["source"] == device.name
    assert env.rt.store.stats()["segments"] == 0


def test_recording_rejects_other_devices_and_invalid_input(env: Env) -> None:
    token = env.pair()
    path = "/xiaozhi/recording/"
    headers = {
        **HEADERS, "Authorization": f"Bearer {token}", "Recording-Id": "a" * 24,
        "Recorded-At-Ms": str(int(time.time() * 1000)),
    }
    assert env.client.post(path, content=b"ab", headers={**headers, "Device-Id": "02:00:00:00:00:02"}).status_code == 401
    assert env.client.post(path, content=b"a", headers=headers).status_code == 400
    assert env.client.post(path, content=bytes(MAX_RECORDING_BYTES + 2), headers=headers).status_code == 413
    env.rt.ingest.set_paused(env.rt.store.device(MAC).name, True)
    assert env.client.post(path, content=b"ab", headers=headers).status_code == 503


def test_dashboard_behind_tunnel_needs_token(env: Env) -> None:
    local = TestClient(env.client.app, base_url="http://localhost", client=("127.0.0.1", 1))
    assert local.get("/api/status").status_code == 200
    assert local.get("/api/status", headers={"X-Forwarded-For": "1.2.3.4"}).status_code == 401


# --- WebSocket ---


def hello(ws) -> dict:  # noqa: ANN001
    ws.send_text(json.dumps({"type": "hello", "version": 1, "features": {"mcp": True}, "transport": "websocket",
                             "audio_params": {"format": "opus", "sample_rate": 16000, "channels": 1,
                                              "frame_duration": 60}}))  # fmt: skip
    return json.loads(ws.receive_text())


def test_ws_invalid_token_cannot_change_pairing(env: Env) -> None:
    token = env.pair()
    with pytest.raises(WebSocketDisconnect) as err:
        with env.client.websocket_connect("/xiaozhi/v1/", headers={**HEADERS, "Authorization": "Bearer wrong"}) as ws:
            ws.receive_text()
    assert err.value.code == 4401
    assert "activation" not in env.ota()
    # 持有效令牌的真设备仍能连接。
    with env.client.websocket_connect("/xiaozhi/v1/", headers={**HEADERS, "Authorization": f"Bearer {token}"}) as ws:
        assert hello(ws)["type"] == "hello"
    assert "activation" not in env.ota()


def test_ws_hello_and_memory_streaming(env: Env) -> None:
    env.asr = FakeASR(["下午三点交原型"])
    env.rt.ingest.pipeline.asr = env.asr
    token = env.pair()
    with env.client.websocket_connect("/xiaozhi/v1/", headers={**HEADERS, "Authorization": f"Bearer {token}"}) as ws:
        reply = hello(ws)
        assert reply["type"] == "hello" and reply["transport"] == "websocket" and reply["session_id"]
        assert reply["audio_params"] == {"format": "opus", "sample_rate": 24000, "channels": 1, "frame_duration": 60}
        # 没有进入聆听时的音频不记录
        for p in speech_packets(1.0):
            ws.send_bytes(p)
        ws.send_text(json.dumps({"type": "listen", "state": "start", "mode": "auto"}))
        for p in speech_packets(1.5) + silence_packets(1.2):
            ws.send_bytes(p)
        env.rt.ingest.pipeline.drain(5)
        status = {s["name"]: s for s in env.rt.ingest.sources_status()}
        assert status["xiaozhi-000001"]["mode"] == "listening"
        ws.send_text(json.dumps({"type": "listen", "state": "stop"}))
    env.rt.ingest.pipeline.drain(5)
    items = env.rt.store.search("交原型")
    assert len(items) == 1 and items[0].source == "xiaozhi-000001" and items[0].source_kind == "device"
    assert len(env.asr.calls) == 1
    assert not env.rt.narration.loaded


def test_no_narration_or_llm_on_passive_device(env):
    token = env.pair()
    env.rt.ingest.pipeline.asr = FakeASR(["小智,说一下今天的计划"])
    with env.client.websocket_connect("/xiaozhi/v1/", headers={**HEADERS, "Authorization": f"Bearer {token}"}) as ws:
        hello(ws)
        ws.send_text(json.dumps({"type": "listen", "state": "start", "mode": "auto"}))
        for packet in speech_packets(1.5) + silence_packets(1.2):
            ws.send_bytes(packet)
        ws.send_text(json.dumps({"type": "listen", "state": "stop"}))
    assert env.rt.ingest.pipeline.drain(5)
    assert env.rt.store.search("计划")
    assert not env.rt.narration.loaded and not env.tts.texts and not env.chat.requests


def collect_until_tts_stop(ws, timeout_s: float = 10) -> tuple[list[dict], int]:  # noqa: ANN001
    msgs: list[dict] = []
    frames = 0
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        m = ws.receive()
        if m.get("bytes") is not None:
            frames += 1
            continue
        data = json.loads(m["text"])
        msgs.append(data)
        if data.get("type") == "tts" and data.get("state") == "stop":
            break
    return msgs, frames


def test_wake_word_command_answered_with_tts(env: Env) -> None:
    env.narrate()
    src = env.rt.store.ensure_source("desk", "device")
    from locket_server.timeutil import utcnow

    env.rt.store.add_segment(src, None, utcnow() - timedelta(hours=1), utcnow(), "zh", "和老王开了预算会")
    env.rt.ingest.pipeline.asr = FakeASR(["小智,我今天开了什么会?"])
    env.chat._replies = iter([ChatReply(None, [ToolCall("c1", "search_memory", {"query": "会"})]),
                              "你今天和老王开了预算会。"])  # fmt: skip
    token = env.pair()
    with env.client.websocket_connect("/xiaozhi/v1/", headers={**HEADERS, "Authorization": f"Bearer {token}"}) as ws:
        hello(ws)
        ws.send_text(json.dumps({"type": "listen", "state": "start", "mode": "auto"}))
        for p in speech_packets(1.5) + silence_packets(1.2):
            ws.send_bytes(p)
        msgs, frames = collect_until_tts_stop(ws)
    kinds = [(m["type"], m.get("state")) for m in msgs]
    assert kinds[:3] == [("stt", None), ("llm", None), ("tts", "start")]
    assert msgs[0]["text"] == "我今天开了什么会"
    assert ("tts", "sentence_start") in kinds and kinds[-1] == ("tts", "stop")
    assert any(m.get("text") == "你今天和老王开了预算会。" for m in msgs)
    assert frames >= 10  # FakeTTS 每字 0.1 秒,十几个字 ≈ 1.3 秒 ≈ 20 帧
    assert env.tts.texts == ["你今天和老王开了预算会。"]
    # 指令本身作为用户说过的话入库
    assert env.rt.store.search("开了什么会")[0].source == "xiaozhi-000001"


def test_existing_device_with_delete_can_still_confirm_delete(env: Env) -> None:
    env.narrate()
    from locket_server.timeutil import utcnow

    src = env.rt.store.ensure_source("xiaozhi-000001", "device")
    sid = env.rt.store.add_segment(src, None, utcnow() - timedelta(minutes=5), utcnow(), "zh", "银行卡密码是一二三")
    env.rt.ingest.pipeline.asr = FakeASR(["小智,把银行卡那句删掉", "确认"])
    env.chat._replies = iter([
        ChatReply(None, [ToolCall("c1", "propose_delete", {"ids": [f"s:{sid}"]})]),
        "找到 1 条关于银行卡的记录。",
    ])  # fmt: skip
    token = env.pair()
    env.rt.store._conn.execute("UPDATE tokens SET scopes = 'delete,read,write' WHERE name = 'xiaozhi-000001'")
    with env.client.websocket_connect("/xiaozhi/v1/", headers={**HEADERS, "Authorization": f"Bearer {token}"}) as ws:
        hello(ws)
        ws.send_text(json.dumps({"type": "listen", "state": "start", "mode": "auto"}))
        for p in speech_packets(1.5) + silence_packets(1.2):
            ws.send_bytes(p)
        first, _ = collect_until_tts_stop(ws)
        assert any("请说「确认」" in (m.get("text") or "") for m in first)
        assert env.rt.store.search("银行卡密码")  # 还没删
        for p in speech_packets(1.0) + silence_packets(1.2):
            ws.send_bytes(p)
        second, _ = collect_until_tts_stop(ws)
    assert any("已删除 1 条" in (m.get("text") or "") for m in second)
    assert env.rt.store.search("银行卡密码") == []


def test_no_llm_explains(tmp_path: Path) -> None:
    e = Env(["小智,你好"], [])
    e.narrate()
    e.rt.chat = None
    e.client = TestClient(create_app(e.rt), base_url="http://192.168.1.10:8765", client=("192.168.1.25", 5000))
    with e.client:
        token = e.pair()
        with e.client.websocket_connect("/xiaozhi/v1/", headers={**HEADERS, "Authorization": f"Bearer {token}"}) as ws:
            hello(ws)
            ws.send_text(json.dumps({"type": "listen", "state": "start", "mode": "auto"}))
            for p in speech_packets(1.5) + silence_packets(1.2):
                ws.send_bytes(p)
            msgs, _ = collect_until_tts_stop(ws)
    assert any("llm setup" in (m.get("text") or "") for m in msgs)


def test_cli_device_commands(env: Env, capsys: pytest.CaptureFixture[str]) -> None:
    from locket_server import cli

    code = env.ota()["activation"]["code"]

    def run(argv: list[str]) -> tuple[int, str]:
        with pytest.raises(SystemExit) as exc:
            cli.main(argv)
        out = capsys.readouterr()
        return int(exc.value.code or 0), out.out + out.err

    assert "等待确认" in run(["device", "list"])[1]
    assert run(["device", "approve", "000000" if code != "000000" else "111111"])[0] == 2
    rc, out = run(["device", "approve", code])
    assert rc == 0 and "xiaozhi-000001" in out
    assert "已配对" in run(["device", "list"])[1]
    assert run(["device", "remove", "xiaozhi-000001"])[0] == 0
    assert "activation" in env.ota()


def test_device_mode_in_status(env: Env) -> None:
    token = env.pair()
    with env.client.websocket_connect("/xiaozhi/v1/", headers={**HEADERS, "Authorization": f"Bearer {token}"}) as ws:
        hello(ws)
        modes = {s["name"]: s["mode"] for s in env.rt.ingest.sources_status()}
        assert modes["xiaozhi-000001"] == "paused"
        ws.send_text(json.dumps({"type": "listen", "state": "start", "mode": "auto"}))
        ws.send_text(json.dumps({"type": "ping"}))  # 未知消息被忽略
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if {s["name"]: s["mode"] for s in env.rt.ingest.sources_status()}["xiaozhi-000001"] == "listening":
                break
            time.sleep(0.02)
        assert {s["name"]: s for s in env.rt.ingest.sources_status()}["xiaozhi-000001"]["mode"] == "listening"
    status = {s["name"]: s for s in env.rt.ingest.sources_status()}["xiaozhi-000001"]
    assert status["online"] is False and status["mode"] is None


def test_reconnect_keeps_the_new_connection_registered(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """设备重连时旧连接还没被服务端发现:旧连接的收尾不能把新连接的注册删掉。"""
    token = env.pair()
    headers = {**HEADERS, "Authorization": f"Bearer {token}"}
    name = "xiaozhi-000001"
    cleaned: Queue[str] = Queue()
    monkeypatch.setattr(env.rt.hub.store, "touch_device", cleaned.put)
    with (
        env.client.websocket_connect("/xiaozhi/v1/", headers=headers) as old,
        env.client.websocket_connect("/xiaozhi/v1/", headers=headers) as new,
    ):
        hello(old)
        reply = hello(new)
        assert env.rt.hub.connections[name].session_id == reply["session_id"]
        # 等服务端处理断开并更新最近在线时间，再让 TestClient 取消 WebSocket 任务。
        old.close()
        assert cleaned.get(timeout=3) == MAC
        # 新连接仍然在注册表里:换模型、换唤起词仍然能到达它,状态也仍由它维护
        assert env.rt.hub.connections[name].session_id == reply["session_id"]
        assert {s["name"]: s["mode"] for s in env.rt.ingest.sources_status()}[name] == "paused"
        env.rt.hub.set_wake_words(("你好小智",))
        assert env.rt.hub.connections[name].wake_words == ("你好小智",)
        new.close()
        assert cleaned.get(timeout=3) == MAC
    # 最后一条连接断开后照常注销
    assert name not in env.rt.hub.connections
    status = {s["name"]: s for s in env.rt.ingest.sources_status()}[name]
    assert status["online"] is False and status["mode"] is None
