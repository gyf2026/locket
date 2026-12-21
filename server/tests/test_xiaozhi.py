"""ESP32 recorder bootstrap, HTTP audio, offline retries and revocation."""

import os
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from locket_server.app import build_runtime, create_app
from locket_server.asr import FakeASR, Transcript, Word
from locket_server.config import load_config
from locket_server.llm import FakeChatClient
from locket_server.recording_api import MAX_RECORDING_BYTES
from locket_server.speaker import FakeEmbedder
from locket_server.tts import FakeTTS
from locket_server.network import is_local_request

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


    def pair(self) -> str:
        secret = self.rt.store.create_device_setup_link()
        body = self.client.post(f"/xiaozhi/setup/{secret}/ota/", json=SYSINFO, headers=HEADERS).json()
        return body["websocket"]["token"]


@pytest.fixture
def env() -> Iterator[Env]:
    e = Env([], [])
    with e.client:
        yield e


def test_is_local_request_rejects_proxied() -> None:
    assert is_local_request("127.0.0.1", {})
    assert not is_local_request("127.0.0.1", {"x-forwarded-for": "8.8.8.8"})
    assert not is_local_request("127.0.0.1", {"tailscale-funnel-request": "?1"})
    assert not is_local_request("192.168.1.5", {})


# --- OTA 与配对 ---


def test_robot_routes_removed(env: Env) -> None:
    for path in ("/xiaozhi/ota/", "/xiaozhi/ota/activate", "/api/admin/devices/approve"):
        assert env.client.post(path, json=SYSINFO, headers=HEADERS).status_code in (404, 405)
    secret = env.rt.store.create_device_setup_link()
    assert env.client.post(f"/xiaozhi/setup/{secret}/ota/", headers={"Device-Id": "bad"}).status_code == 400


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
    setup = env.client.post(endpoint, json={"base": base, "voice": True}, headers=admin_headers)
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
    assert principal is not None and principal.scopes == {"transcript:write"}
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
    headers.update({"Authorization": f"Bearer {token}", "Recording-Id": "0123456789abcdef01234567",
                    "Recorded-At-Ms": str(int(time.time() * 1000))})
    assert env.client.post("/xiaozhi/recording/", content=bytes(32000), headers=headers).status_code == 204
    env.rt.ingest.pipeline.flush_upload_queue(force=True)
    assert env.rt.ingest.pipeline.drain(5)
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
    device_token = env.pair()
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


def test_cli_device_commands(env: Env, capsys: pytest.CaptureFixture[str]) -> None:
    from locket_server import cli

    env.pair()

    def run(argv: list[str]) -> tuple[int, str]:
        with pytest.raises(SystemExit) as exc:
            cli.main(argv)
        out = capsys.readouterr()
        return int(exc.value.code or 0), out.out + out.err

    assert run(["device", "approve", "123456"])[0] == 2
    assert "已配对" in run(["device", "list"])[1]
    assert run(["device", "remove", "esp32-020000000001"])[0] == 0
    assert not env.rt.store.list_devices()
