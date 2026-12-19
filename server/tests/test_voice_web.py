"""网页录入和测试声纹、调整阈值(需求 11.5);serve 自动打开管理后台(需求 16.6)。"""

from __future__ import annotations

import os
import tomllib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from locket_server.admin import OWNER, AdminService, OwnerOnly
from locket_server.app import Runtime, build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.audio import SAMPLE_RATE, from_float32, write_wav
from locket_server.config import load_config
from locket_server.service import InvalidInput
from locket_server.speaker import FakeEmbedder
from locket_server.store import Principal

W = {"X-Locket-Admin": "1", "Content-Type": "application/octet-stream"}
AGENT = Principal("claude", frozenset({"read", "admin"}))


def tone(seconds: float, hz: float = 220.0) -> bytes:
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    return from_float32(0.3 * np.sin(2 * np.pi * hz * t))


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)
    monkeypatch.setattr("locket_server.app.in_container", lambda: False)
    yield


@pytest.fixture
def rt() -> Iterator[Runtime]:
    runtime = build_runtime(load_config(), asr=FakeASR(), chat=None)
    runtime.admin = AdminService(runtime.store, runtime, embedder=FakeEmbedder())
    yield runtime
    runtime.store.close()


def client(rt: Runtime) -> TestClient:
    return TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 1))


def test_enroll_test_and_forget_over_http(rt: Runtime) -> None:
    c = client(rt)
    r = c.post("/api/admin/voice/enroll", content=tone(12), headers=W)
    assert r.status_code == 200, r.text
    assert c.get("/api/admin/voice").json()["enrolled"] is True
    r = c.post("/api/admin/voice/test", content=tone(5), headers=W)
    body = r.json()
    assert r.status_code == 200 and body["verdict"] == "me" and body["mean"] >= body["threshold"]
    assert {"min", "max", "windows"} <= set(body)
    assert c.post("/api/admin/voice/forget", json={}, headers={"X-Locket-Admin": "1"}).json()["removed"] is True


def test_enroll_too_short_is_explained(rt: Runtime) -> None:
    r = client(rt).post("/api/admin/voice/enroll", content=tone(3), headers=W)
    assert r.status_code == 400 and "8" in r.json()["error"]
    assert rt.store.get_voiceprint("me") is None


def test_enroll_rejects_bad_input(rt: Runtime) -> None:
    c = client(rt)
    assert c.post("/api/admin/voice/enroll", content=tone(12), headers={"Content-Type": "application/octet-stream"}).status_code == 403
    assert c.post("/api/admin/voice/enroll", content=b"\x00", headers=W).status_code == 400  # 奇数字节
    assert c.post("/api/admin/voice/enroll", content=bytes(5 * 1024 * 1024), headers=W).status_code == 413


def test_test_without_voiceprint(rt: Runtime) -> None:
    r = client(rt).post("/api/admin/voice/test", content=tone(5), headers=W)
    assert r.status_code == 400


def test_enroll_is_owner_only(rt: Runtime) -> None:
    assert rt.admin is not None
    with pytest.raises(OwnerOnly):
        rt.admin.enroll_voice(AGENT, tone(12))
    rt.admin.enroll_voice(OWNER, tone(12))
    assert rt.admin.test_voice(AGENT, tone(5))["verdict"] == "me"


def test_speaker_settings(rt: Runtime, tmp_path: Path) -> None:
    assert rt.admin is not None
    rt.admin.set_speaker(AGENT, threshold=0.62)
    assert rt.cfg.speaker.threshold == 0.62
    assert tomllib.loads((tmp_path / "data" / "locket.toml").read_text(encoding="utf-8"))["speaker"]["threshold"] == 0.62
    with pytest.raises(InvalidInput):
        rt.admin.set_speaker(AGENT, threshold=0.99)
    with pytest.raises(InvalidInput, match="语音转写"):
        rt.admin.set_speaker(AGENT, enabled=False)


# ---- 自动打开管理后台 ----


def test_open_browser_when_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    from locket_server import cli

    opened: list[str] = []
    monkeypatch.setattr(cli, "_service_ready", lambda port: True)
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url) or True)
    thread = cli._open_console_later(8765, interactive=True, in_container=False, disabled=False)
    assert thread is not None
    thread.join(5)
    assert opened == ["http://localhost:8765/"]


@pytest.mark.parametrize(
    ("interactive", "container", "disabled"), [(False, False, False), (True, True, False), (True, False, True)]
)
def test_no_browser_cases(interactive: bool, container: bool, disabled: bool) -> None:
    from locket_server import cli

    assert cli._open_console_later(8765, interactive=interactive, in_container=container, disabled=disabled) is None


def test_no_browser_flag() -> None:
    from locket_server import cli

    assert cli.build_parser().parse_args(["serve", "--no-browser"]).no_browser is True


def test_add_samples_with_labels_and_delete(rt: Runtime) -> None:
    c = client(rt)
    assert c.post("/api/admin/voice/enroll?label=平时", content=tone(12, 220), headers=W).status_code == 200
    assert c.post("/api/admin/voice/enroll?label=嗓子哑", content=tone(12, 520), headers=W).status_code == 200
    v = c.get("/api/admin/voice").json()
    assert [s["label"] for s in v["samples"]] == ["平时", "嗓子哑"] and v["max_samples"] == 10
    r = c.post("/api/admin/voice/test", content=tone(5, 520), headers=W).json()
    assert r["verdict"] == "me" and r["best_label"] == "嗓子哑"
    sid = v["samples"][0]["id"]
    assert c.post("/api/admin/voice/samples/delete", json={"id": sid}, headers={"X-Locket-Admin": "1"}).status_code == 200
    assert [s["label"] for s in c.get("/api/admin/voice").json()["samples"]] == ["嗓子哑"]


def test_sample_limit(rt: Runtime) -> None:
    assert rt.admin is not None
    for i in range(10):
        rt.admin.enroll_voice(OWNER, tone(12), label=str(i))
    with pytest.raises(InvalidInput, match="10"):
        rt.admin.enroll_voice(OWNER, tone(12))


def test_batch_label_and_optional_device_enrollment(rt: Runtime) -> None:
    from datetime import UTC, datetime, timedelta

    from locket_server.audio import write_wav

    start = datetime.now(UTC)
    src = rt.store.ensure_source("pendant", "device")
    write_wav(rt.store.audio_dir / "dialogue.wav", tone(5, 520) + tone(12, 220))
    audio = rt.store.add_audio(src, "dialogue.wav", start, 17, "paired-device")
    other = rt.store.add_segment(src, audio, start, start + timedelta(seconds=5), "en", "First speaker")
    first = rt.store.add_segment(src, audio, start + timedelta(seconds=5), start + timedelta(seconds=11), "en", "Second speaker")
    second = rt.store.add_segment(src, audio, start + timedelta(seconds=11), start + timedelta(seconds=17), "en", "Second again")
    ids = [f"s:{first}", f"s:{second}"]
    c = client(rt)
    headers = {"X-Locket-Admin": "1"}
    payload = {"ids": ids, "person": "Alex"}
    failure = c.post("/api/admin/segments/speaker", json={**payload, "ids": [*ids, "s:999"]}, headers=headers)
    assert failure.status_code == 400
    assert not any(item.speaker_confirmed for item in rt.store.get_items(ids))
    labeled = c.post("/api/admin/segments/speaker", json=payload, headers=headers)
    assert labeled.json()["updated"] == 2
    assert c.post("/api/admin/segments/speaker", json=payload, headers=headers).json()["updated"] == 0
    assert all(item.speaker_confirmed and item.speaker_label == "person:Alex" for item in rt.store.get_items(ids))
    assert rt.store.get_items([f"s:{other}"])[0].speaker_label is None
    denied = c.post("/api/admin/voice/enroll_segments", json=payload, headers=headers)
    assert denied.status_code == 400 and denied.json()["consent_required"]
    assert not rt.store.voice_samples()
    granted = c.post("/api/admin/voice/enroll_segments", json={**payload, "consent": True}, headers=headers)
    assert granted.status_code == 200, granted.text
    assert rt.store.voice_samples("Alex")[0].source == "paired-device"
    rt.store.purge_audio(start + timedelta(hours=25))
    expired = c.post("/api/admin/voice/enroll_segments", json={**payload, "consent": True}, headers=headers)
    assert expired.status_code == 400
    assert len(rt.store.voice_samples("Alex")) == 1
    assert all(item.speaker_confirmed for item in rt.store.get_items(ids))


def test_device_enrollment_lists_clips_per_source(rt: Runtime) -> None:
    at = datetime.now(UTC)
    device_id = "aa:bb:cc:dd:ee:ff"
    setup = rt.store.create_device_setup_link()
    assert rt.store.redeem_device_setup_link(setup, device_id, "test-client")[0]
    device = rt.store.device(device_id)
    assert device is not None

    write_wav(rt.store.audio_dir / "sample.wav", tone(11))
    mic_id = None
    for name, kind, count in [("esp32-a", "device", 1), ("mic", "mic", 51), ("esp32-b", "device", 51)]:
        src = rt.store.ensure_source(name, kind)
        for _ in range(count):
            audio_id = rt.store.add_audio(src, "sample.wav", at, 11, name)
            if name == "mic":
                mic_id = audio_id
    write_wav(rt.store.audio_dir / "short.wav", tone(6))
    src = rt.store.ensure_source("esp32-a", "device")
    short_ids = [
        rt.store.add_audio(src, "short.wav", at + timedelta(seconds=seconds), 6, "esp32-a")
        for seconds in (20, 40)
    ]

    c = client(rt)
    voice = c.get("/api/admin/voice").json()
    assert device.name in voice["devices"]
    clips = voice["recordings"]
    assert len(clips) == 53
    assert {r["source"] for r in clips} == {"esp32-a", "esp32-b"}
    assert set(short_ids) <= {r["id"] for r in clips}

    headers = {"X-Locket-Admin": "1"}
    endpoint = "/api/admin/voice/enroll_recording"
    other_id = next(r["id"] for r in clips if r["source"] == "esp32-b")
    for ids in ([short_ids[0]], [short_ids[0], short_ids[0]], [other_id, short_ids[0]], [mic_id]):
        assert c.post(endpoint, json={"audio_ids": ids}, headers=headers).status_code == 400
    enrolled = c.post(endpoint, json={"audio_ids": short_ids[::-1]}, headers=headers)
    assert enrolled.status_code == 200, enrolled.text
    assert enrolled.json()["samples"][0]["source"] == "esp32-a"
    assert c.post(endpoint, json={"audio_id": other_id}, headers=headers).status_code == 200


def test_voice_activation_prepares_once_and_reuses_model(rt, monkeypatch):
    import threading
    owner = OWNER
    calls = []
    started, release = threading.Event(), threading.Event()

    def download(path, url, mirror):
        calls.append(path)
        started.set()
        assert release.wait(5)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"test model")

    monkeypatch.setattr("locket_server.speaker.ensure_model", download)
    rt.admin.set_features(owner, ["agent"], [], [])
    assert not calls
    rt.admin.set_features(owner, ["meetings"], [], [])
    assert started.wait(5)
    try:
        assert rt.admin.feature_status(owner)["components"]["voiceprint"]["model_state"] == "downloading"
        rt.admin.audio_model_download(owner, "speaker", background=True)
    finally:
        release.set()
        rt.admin._speaker_job.join(5)
    assert rt.admin.feature_status(owner)["components"]["voiceprint"]["model_state"] == "ready"
    rt.admin.set_speaker(owner, enabled=True)
    # Embedding + pyannote segmentation downloaded once, never duplicated on repeat enable.
    assert len(calls) == len(dict.fromkeys(calls)) and len(calls) <= 2


def test_voice_activation_failure_keeps_transcription_and_allows_retry(rt, monkeypatch):
    owner = OWNER
    rt.admin.set_features(owner, ["meetings"], [], [])
    calls = []

    def download(path, url, mirror):
        calls.append(path)
        if len(calls) == 1:
            raise OSError()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"test model")

    monkeypatch.setattr("locket_server.speaker.ensure_model", download)
    rt.admin.set_speaker(AGENT, enabled=True)
    assert not calls
    rt.admin.set_speaker(owner, enabled=True)
    rt.admin._speaker_job.join(5)
    assert rt.enabled("transcription")
    assert rt.admin.feature_status(owner)["components"]["voiceprint"]["model_state"] == "failed"
    rt.admin.audio_model_download(owner, "speaker")
    assert rt.admin._speaker_state() == "ready"

def test_voice_activation_respects_local_path(rt, tmp_path, monkeypatch):
    from dataclasses import replace
    path = tmp_path / "custom.onnx"
    rt.cfg = replace(rt.cfg, speaker=replace(rt.cfg.speaker, model_url=str(path)))
    monkeypatch.setattr("locket_server.speaker.ensure_model", lambda *_a, **_kw: pytest.fail("unexpected download"))
    assert rt.admin.audio_model_download(OWNER, "speaker", background=True)["model_state"] == "local_missing"
    path.write_bytes(b"existing model")
    assert rt.admin.audio_model_download(OWNER, "speaker", background=True)["model_state"] == "ready"
    assert rt.admin._speaker_job is None


def test_switch_speaker_model_requires_owner_and_resets_embedder(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    from locket_server.admin import OwnerOnly
    from locket_server.speaker import model_path, speaker_model_preset

    with pytest.raises(OwnerOnly):
        rt.admin.set_speaker(AGENT, model="eres2netv2")
    with pytest.raises(InvalidInput):
        rt.admin.set_speaker(OWNER, model="nonexistent-model")

    preset = speaker_model_preset("eres2netv2")
    assert preset is not None
    # Pre-create dummy weights so switching does not start background download in this test.
    for url in (rt.cfg.speaker.model_url, preset.url):
        p = model_path(rt.cfg.models_dir, url)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"weights")

    rt.admin._embedder = object()
    rt.admin.set_speaker(OWNER, model="eres2netv2")
    assert rt.admin._embedder is None
    status = rt.admin.voice_status(OWNER)
    assert status["active_model_id"] == "eres2netv2"
    assert any(m["id"] == "eres2netv2" and m["active"] for m in status["models"])
