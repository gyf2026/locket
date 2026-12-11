"""Tests for device-initiated pending voiceprint queue, ESP32 voice_sample WS/HTTP, and long-sentence enrollment."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from locket_server.admin import AdminService
from locket_server.recording_api import VOICE_SAMPLE_TEXT
from locket_server.app import Runtime, build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.audio import SAMPLE_RATE, from_float32, write_wav
from locket_server.config import load_config
from locket_server.opus import encode_opus
from locket_server.speaker import FakeEmbedder
from locket_server.store import SCHEMA_VERSION, Store

W = {"X-Locket-Admin": "1"}
MAC = "02:00:00:00:00:09"
XZ_HEADERS = {"Device-Id": MAC, "Client-Id": "d4731797-uuid", "User-Agent": "xingzhi-cube/2.0.5"}
SYSINFO = {"application": {"name": "xiaozhi", "version": "2.0.5"}, "board": {"type": "xingzhi-cube"}}


def tone(seconds: float, hz: float = 220.0) -> bytes:
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    return from_float32(0.3 * np.sin(2 * np.pi * hz * t))


def speech_packets(seconds: float, hz: float = 220.0) -> list[bytes]:
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    return encode_opus((0.3 * np.sin(2 * np.pi * hz * t)).astype(np.float32), SAMPLE_RATE, rate=SAMPLE_RATE)


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.admin.in_container", lambda: False)
    monkeypatch.setattr("locket_server.app.in_container", lambda: False)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)
    (tmp_path / "locket.toml").write_text("[speaker]\nenabled = false\n", encoding="utf-8")
    yield


@pytest.fixture
def rt() -> Iterator[Runtime]:
    runtime = build_runtime(load_config(), asr=FakeASR(["不应该转写"]), chat=None)
    runtime.admin = AdminService(runtime.store, runtime, embedder=FakeEmbedder())
    yield runtime
    runtime.store.close()


def _client(rt: Runtime) -> TestClient:
    return TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 1))


def _pair_desktop(c: TestClient, platform: str = "macos", name: str = "desk") -> dict:
    res = c.post(
        "/api/admin/desktop/config",
        headers=W,
        json={"platform": platform, "name": name, "base": "http://127.0.0.1:8765", "console": True},
    )
    assert res.status_code == 200, res.text
    return res.json()


def _pair_xiaozhi(c: TestClient, rt: Runtime, *, write_only: bool = False) -> str:
    ota = c.post("/xiaozhi/ota/", json=SYSINFO, headers=XZ_HEADERS)
    assert ota.status_code == 200, ota.text
    body = ota.json()
    assert rt.store.approve_device(body["activation"]["code"], voice=not write_only) is not None
    return body["websocket"]["token"]


def test_schema_v17_migration_and_desktop_console_owner_upgrade(tmp_path: Path) -> None:
    db = tmp_path / "data" / "locket.sqlite3"
    audio_dir = tmp_path / "data" / "audio"
    s1 = Store(db, audio_dir)
    # Simulate an existing v16 database with an old desktop-console token lacking owner scope.
    s1.add_token("macos-old-ui", ["admin", "read"], client="desktop-console", via="lan", created_by="owner")
    with s1._tx() as conn:
        conn.execute("DROP TABLE pending_voiceprints")
        conn.execute("PRAGMA user_version = 16")
    s1.close()

    s2 = Store(db, audio_dir)
    try:
        assert int(s2._query("PRAGMA user_version")[0][0]) == SCHEMA_VERSION
        tokens = {t.name: t for t in s2.list_tokens()}
        assert "owner" in tokens["macos-old-ui"].scopes
        assert s2.list_pending_voiceprints() == []
    finally:
        s2.close()


def test_voice_status_lists_desktop_and_xiaozhi_devices(rt: Runtime) -> None:
    c = _client(rt)
    cfg = _pair_desktop(c, "macos", "air")
    _pair_xiaozhi(c, rt)

    # Desktop heartbeat marks it online.
    st = c.get("/api/recordings/status", headers={"Authorization": f"Bearer {cfg['recording_token']}"})
    assert st.status_code == 200 and st.json()["ready"] is True

    voice = c.get("/api/admin/voice").json()
    assert voice["sample_text"] == VOICE_SAMPLE_TEXT
    assert voice["pending_voiceprints"] == []
    assert "xiaozhi-000009" in voice["devices"]
    assert cfg["name"] in voice["devices"]
    items = {item["name"]: item for item in voice["device_items"]}
    assert items["xiaozhi-000009"] == {"name": "xiaozhi-000009", "kind": "xiaozhi", "online": False, "via": ""}
    assert items[cfg["name"]] == {"name": cfg["name"], "kind": "macos", "online": True, "via": "local"}


def test_desktop_voice_sample_pending_confirm_and_dismiss_flow(rt: Runtime) -> None:
    c = _client(rt)
    c.post("/api/admin/access/enable_protection", headers=W)
    owner_tok = rt.store.add_token("owner-test", ["owner"], allow_owner=True)
    owner_h = W | {"Authorization": f"Bearer {owner_tok}"}
    public = "https://locket.example:8443"
    c.post("/api/admin/access/public_url", json={"url": public}, headers=owner_h)
    cfg = c.post(
        "/api/admin/desktop/config",
        headers=owner_h,
        json={"platform": "windows", "name": "pc", "base": public, "console": True},
    ).json()
    rec_h = {"Authorization": f"Bearer {cfg['recording_token']}"}
    console_h = {"Authorization": f"Bearer {cfg['console_token']}"}

    # The read-aloud text comes from the server, not from a hardcoded copy in each client.
    assert c.get("/api/recordings/voice-sample").status_code == 401
    assert c.get("/api/recordings/voice-sample", headers=console_h).status_code == 403
    text = c.get("/api/recordings/voice-sample", headers=rec_h)
    assert text.status_code == 200 and text.json() == {"sample_text": VOICE_SAMPLE_TEXT}

    # Console token cannot upload voice samples; invalid inputs are rejected.
    assert c.post("/api/recordings/voice-sample", content=tone(4), headers=console_h).status_code == 403
    assert c.post("/api/recordings/voice-sample", content=tone(4)).status_code == 401
    assert c.post("/api/recordings/voice-sample", content=b"\x00", headers=rec_h).status_code == 400
    assert c.post("/api/recordings/voice-sample", content=bytes(4 * 1024 * 1024 + 2), headers=rec_h).status_code == 413
    too_short = c.post("/api/recordings/voice-sample", content=tone(1.5), headers=rec_h)
    assert too_short.status_code == 400 and "3" in too_short.json()["error"]

    # Valid 4s upload queues a pending voiceprint with extracted vector.
    up1 = c.post("/api/recordings/voice-sample", content=tone(4, 240), headers=rec_h)
    assert up1.status_code == 200, up1.text
    b1 = up1.json()
    assert b1["ok"] is True and b1["source"] == cfg["name"] and b1["has_vector"] is True

    # Console (owner) can see pending item and stream WAV preview.
    voice = c.get("/api/admin/voice", headers=console_h).json()
    assert len(voice["pending_voiceprints"]) == 1
    p1 = voice["pending_voiceprints"][0]
    assert p1["id"] == b1["pending_id"] and p1["device_kind"] == "windows" and p1["has_vector"] is True

    wav_resp = c.get(f"/api/admin/voice/recording/{p1['audio_id']}", headers=console_h)
    assert wav_resp.status_code == 200
    assert wav_resp.headers["content-type"].startswith("audio/wav")
    assert wav_resp.content[:4] == b"RIFF"

    # Confirm as "me".
    conf1 = c.post(
        "/api/admin/voice/pending/confirm",
        headers=W | console_h,
        json={"id": p1["id"], "owner_type": "me", "label": "书房"},
    )
    assert conf1.status_code == 200, conf1.text
    assert conf1.json()["pending_voiceprints"] == []
    assert conf1.json()["samples"][0]["person"] == "me"
    assert conf1.json()["samples"][0]["source"] == cfg["name"]
    assert conf1.json()["samples"][0]["label"] == "书房"
    # Repeat confirm is rejected.
    assert c.post(
        "/api/admin/voice/pending/confirm",
        headers=W | console_h,
        json={"id": p1["id"], "owner_type": "me"},
    ).status_code == 400

    # Upload a second sample -> confirm as "other" requires non-empty person.
    b2 = c.post("/api/recordings/voice-sample", content=tone(4, 480), headers=rec_h).json()
    assert c.post(
        "/api/admin/voice/pending/confirm",
        headers=W | console_h,
        json={"id": b2["pending_id"], "owner_type": "other", "person": "  "},
    ).status_code == 400
    conf2 = c.post(
        "/api/admin/voice/pending/confirm",
        headers=W | console_h,
        json={"id": b2["pending_id"], "owner_type": "other", "person": "Alex", "label": "同事"},
    )
    assert conf2.status_code == 200
    assert any(s["person"] == "Alex" and s["source"] == cfg["name"] for s in conf2.json()["samples"])

    # Upload a third sample -> dismiss removes it without adding a voice sample.
    b3 = c.post("/api/recordings/voice-sample", content=tone(4, 330), headers=rec_h).json()
    before_samples = len(rt.store.voice_samples())
    dis = c.post("/api/admin/voice/pending/dismiss", headers=W | console_h, json={"id": b3["pending_id"]})
    assert dis.status_code == 200
    assert dis.json()["pending_voiceprints"] == []
    assert len(rt.store.voice_samples()) == before_samples


def test_pending_voiceprint_computes_vector_on_confirm_when_uploaded_without_embedder(rt: Runtime) -> None:
    rt.admin._embedder = None  # Simulate upload before embedder was initialized in pytest mode.
    c = _client(rt)
    cfg = _pair_desktop(c, "macos", "air")
    up = c.post(
        "/api/recordings/voice-sample",
        content=tone(4, 260),
        headers={"Authorization": f"Bearer {cfg['recording_token']}"},
    )
    assert up.status_code == 200
    assert up.json()["has_vector"] is False

    rt.admin._embedder = FakeEmbedder()
    conf = c.post(
        "/api/admin/voice/pending/confirm",
        headers=W,
        json={"id": up.json()["pending_id"], "owner_type": "me", "label": "补提向量"},
    )
    assert conf.status_code == 200, conf.text
    assert conf.json()["samples"][0]["label"] == "补提向量"


def test_xiaozhi_http_and_ws_voice_sample_do_not_create_segments(rt: Runtime) -> None:
    c = _client(rt)
    token = _pair_xiaozhi(c, rt)
    xz_auth = {**XZ_HEADERS, "Authorization": f"Bearer {token}"}

    # HTTP rejections & success.
    assert c.post("/xiaozhi/recording/voice-sample", content=tone(4), headers=XZ_HEADERS).status_code == 401
    assert c.post(
        "/xiaozhi/recording/voice-sample",
        content=tone(4),
        headers={**xz_auth, "Device-Id": "02:00:00:00:00:99"},
    ).status_code == 401
    http_up = c.post("/xiaozhi/recording/voice-sample", content=tone(4, 310), headers=xz_auth)
    assert http_up.status_code == 200, http_up.text
    assert http_up.json()["source"] == "xiaozhi-000009"
    assert http_up.json()["has_vector"] is True

    # WebSocket start -> opus audio -> stop creates pending voiceprint and zero segments.
    with c.websocket_connect("/xiaozhi/v1/", headers=xz_auth) as ws:
        ws.send_text(json.dumps({"type": "hello", "version": 1, "transport": "websocket"}))
        assert json.loads(ws.receive_text())["type"] == "hello"

        # Cancel flow leaves no pending entry.
        ws.send_text(json.dumps({"type": "voice_sample", "state": "start"}))
        for pkt in speech_packets(2.0):
            ws.send_bytes(pkt)
        ws.send_text(json.dumps({"type": "voice_sample", "state": "cancel"}))

        # Too-short flow returns error over WS.
        ws.send_text(json.dumps({"type": "voice_sample", "state": "start"}))
        for pkt in speech_packets(1.0):
            ws.send_bytes(pkt)
        ws.send_text(json.dumps({"type": "voice_sample", "state": "stop"}))
        err_msg = json.loads(ws.receive_text())
        assert err_msg["type"] == "voice_sample" and err_msg["status"] == "error"

        # Valid 4s Opus capture succeeds over WS.
        ws.send_text(json.dumps({"type": "voice_sample", "state": "start"}))
        for pkt in speech_packets(4.0, 440.0):
            ws.send_bytes(pkt)
        ws.send_text(json.dumps({"type": "voice_sample", "state": "stop"}))
        ok_msg = json.loads(ws.receive_text())
        assert ok_msg["type"] == "voice_sample" and ok_msg["status"] == "ok"
        assert ok_msg["source"] == "xiaozhi-000009" and ok_msg["has_vector"] is True

    assert rt.store.stats()["segments"] == 0
    pending = c.get("/api/admin/voice").json()["pending_voiceprints"]
    assert [p["id"] for p in pending] == [ok_msg["pending_id"], http_up.json()["pending_id"]]
    assert all(p["device_kind"] == "xiaozhi" for p in pending)


def test_enroll_voice_segments_requires_long_sentence_and_allows_2_5s_audio(rt: Runtime) -> None:
    start = datetime.now(UTC)
    src = rt.store.ensure_source("pendant", "device")
    write_wav(rt.store.audio_dir / "clips.wav", tone(3.5, 220) + tone(3.5, 520))
    audio = rt.store.add_audio(src, "clips.wav", start, 7.0, "paired-device")
    short_seg = rt.store.add_segment(
        src, audio, start, start + timedelta(seconds=3.5), "zh", "好的没问题，先这样",
    )
    long_seg = rt.store.add_segment(
        src, audio, start + timedelta(seconds=3.5), start + timedelta(seconds=7.0), "zh",
        "今天下午三点我们在会议室讨论了新版声纹系统的整体架构设计",
    )
    c = _client(rt)
    assert c.post(
        "/api/admin/segments/speaker",
        headers=W,
        json={"ids": [f"s:{short_seg}", f"s:{long_seg}"], "person": "me"},
    ).status_code == 200

    # <= 15 non-whitespace chars is rejected.
    bad = c.post(
        "/api/admin/voice/enroll_segments",
        headers=W,
        json={"ids": [f"s:{short_seg}"], "person": "me", "consent": True},
    )
    assert bad.status_code == 400 and "15" in bad.json()["error"]

    # > 15 chars with 3.5s audio succeeds with min_seconds=2.5.
    good = c.post(
        "/api/admin/voice/enroll_segments",
        headers=W,
        json={"ids": [f"s:{long_seg}"], "person": "me", "consent": True},
    )
    assert good.status_code == 200, good.text
    assert good.json()["samples"][0]["source"] == "paired-device"


def test_enroll_quiet_esp32_segment_and_8s_recording_floor(rt: Runtime) -> None:
    start = datetime.now(UTC)
    src = rt.store.ensure_source("esp32-desk", "device")
    # Quiet 10s speech (RMS ~0.0035 < 0.008) should enroll via adaptive RMS fallback.
    import numpy as np

    quiet_pcm = (np.frombuffer(tone(10.0, 220), dtype=np.int16) * 0.02).astype(np.int16).tobytes()
    write_wav(rt.store.audio_dir / "quiet10s.wav", quiet_pcm)
    quiet_audio = rt.store.add_audio(src, "quiet10s.wav", start, 10.0, "esp32-desk")
    quiet_seg = rt.store.add_segment(
        src, quiet_audio, start, start + timedelta(seconds=10.0), "zh",
        "这是一段距离麦克风稍远但转写清晰的十秒测试录音内容",
    )
    # 8.5s normal recording should satisfy the new 8s MIN_ENROLL_S floor.
    write_wav(rt.store.audio_dir / "clip85s.wav", tone(8.5, 220))
    short_ok_audio = rt.store.add_audio(src, "clip85s.wav", start + timedelta(seconds=20), 8.5, "esp32-desk")
    # Pure silence should still be rejected.
    write_wav(rt.store.audio_dir / "silent10s.wav", b"\x00\x00" * (16000 * 10))
    silent_audio = rt.store.add_audio(src, "silent10s.wav", start + timedelta(seconds=40), 10.0, "esp32-desk")

    c = _client(rt)
    assert c.get("/api/admin/voice").json()["min_seconds"] == 8
    assert c.post(
        "/api/admin/segments/speaker",
        headers=W,
        json={"ids": [f"s:{quiet_seg}"], "person": "me"},
    ).status_code == 200
    res_quiet = c.post(
        "/api/admin/voice/enroll_segments",
        headers=W,
        json={"ids": [f"s:{quiet_seg}"], "person": "me", "consent": True},
    )
    assert res_quiet.status_code == 200, res_quiet.text

    res_85 = c.post(
        "/api/admin/voice/enroll_recording",
        headers=W,
        json={"audio_ids": [short_ok_audio], "person": "me", "label": "8.5s"},
    )
    assert res_85.status_code == 200, res_85.text

    res_silent = c.post(
        "/api/admin/voice/enroll_recording",
        headers=W,
        json={"audio_ids": [silent_audio], "person": "me", "label": "silent"},
    )
    assert res_silent.status_code == 400 and "至少需要 8 秒" in res_silent.json()["error"]
