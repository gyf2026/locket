import asyncio
import logging
import sys
import types
import wave
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from locket_server.asr import FakeASR
from locket_server.audio import SAMPLE_RATE, from_float32
from locket_server.ingest import (
    AudioChunk,
    FileSource,
    Ingest,
    MicSource,
    MuteEvent,
    SourceUnavailable,
    audio_router,
)
from locket_server.segmenter import AudioSegment
from locket_server.store import Store

T0 = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)


def silence(seconds: float) -> bytes:
    return bytes(int(SAMPLE_RATE * seconds) * 2)


def speech(seconds: float) -> bytes:
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    return from_float32(0.2 * np.sin(2 * np.pi * 220 * t))


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


def make_ingest(store: Store, asr: FakeASR) -> Ingest:
    return Ingest(store, asr)


# --- Pipeline ---


def test_pipeline_transcribes_and_stores(store: Store) -> None:
    ingest = make_ingest(store, FakeASR(["你好", "world"]))
    src = store.ensure_source("mic", "mic")
    for i in range(2):
        at = T0 + timedelta(seconds=i * 10)
        ingest.pipeline.submit(src, "mic", AudioSegment(speech(1), at, at + timedelta(seconds=1)))
    ingest.shutdown()
    texts = [i.text for i in store.recent(60, now=T0 + timedelta(minutes=1))]
    assert texts == ["你好", "world"]
    files = list(store.audio_dir.iterdir())
    assert len(files) == 2
    assert all(":" not in f.name and f.suffix == ".wav" for f in files)
    with wave.open(str(files[0])) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (SAMPLE_RATE, 1, 2)


def test_pipeline_drops_empty_transcript_and_audio(store: Store) -> None:
    ingest = make_ingest(store, FakeASR([""]))
    src = store.ensure_source("mic", "mic")
    ingest.pipeline.submit(src, "mic", AudioSegment(speech(1), T0, T0))
    ingest.shutdown()
    assert store.stats()["segments"] == 0
    assert list(store.audio_dir.iterdir()) == []


def test_pipeline_keeps_audio_on_asr_failure_without_logging_text(
    store: Store, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    ingest = make_ingest(store, FakeASR(fail=True))
    src = store.ensure_source("mic", "mic")
    ingest.pipeline.submit(src, "mic", AudioSegment(speech(1), T0, T0))
    ingest.shutdown()
    assert ingest.pipeline.stats()["failed"] == 1
    assert len(list(store.audio_dir.iterdir())) == 1
    assert store.stats()["segments"] == 0


def test_pipeline_continues_after_save_error(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    ingest = make_ingest(store, FakeASR(["first", "second"]))
    source = store.ensure_source("mic", "mic")
    save_transcription = store.save_transcription
    attempts = 0

    def fail_once(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("simulated write failure")
        return save_transcription(*args, **kwargs)

    monkeypatch.setattr(store, "save_transcription", fail_once)
    try:
        for at in (T0, T0 + timedelta(minutes=1)):
            ingest.pipeline.submit(source, "mic", AudioSegment(speech(1), at, at + timedelta(seconds=1)))
        assert ingest.pipeline.drain(3)
        snapshot = ingest.pipeline.stats()
        assert (snapshot["alive"], snapshot["processed"], snapshot["failed"]) == (True, 1, 1)
        assert [m.text for m in store.search("second")] == ["second"]
        assert len(list(store.audio_dir.iterdir())) == 2
    finally:
        ingest.shutdown()


def test_pipeline_never_logs_transcript(store: Store, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    ingest = make_ingest(store, FakeASR(["绝密的会议内容"]))
    src = store.ensure_source("mic", "mic")
    ingest.pipeline.submit(src, "mic", AudioSegment(speech(1), T0, T0))
    ingest.shutdown()
    assert "绝密" not in caplog.text


# --- 静音 ---


def test_session_drops_audio_while_muted(store: Store) -> None:
    fake = FakeASR(["保留"])
    ingest = make_ingest(store, fake)
    session = ingest.open("desk", "device")
    session.set_mute(True)
    session.audio(speech(2) + silence(1.5), T0)
    session.set_mute(False)
    session.audio(speech(2) + silence(1.5), T0 + timedelta(seconds=10))
    session.close()
    ingest.shutdown()
    assert len(fake.calls) == 1
    items = store.recent(60, now=T0 + timedelta(minutes=1))
    assert [i.text for i in items] == ["保留"]
    assert abs((datetime.fromisoformat(items[0].at) - T0).total_seconds() - 10) < 0.5
    # 静音期间没有写入任何录音
    assert len(list(store.audio_dir.iterdir())) == 1


def test_mute_discards_partial_segment(store: Store) -> None:
    fake = FakeASR(["半句话"])
    ingest = make_ingest(store, fake)
    session = ingest.open("desk", "device")
    session.audio(speech(1.5), T0)  # 还没切段
    session.set_mute(True)
    session.close()
    ingest.shutdown()
    assert fake.calls == []


def test_status_reports_sources(store: Store) -> None:
    ingest = make_ingest(store, FakeASR())
    session = ingest.open("desk", "device")
    session.set_mute(True)
    status = {s["name"]: s for s in ingest.sources_status()}
    assert status["desk"]["online"] is True and status["desk"]["muted"] is True
    session.close()
    status = {s["name"]: s for s in ingest.sources_status()}
    assert status["desk"]["online"] is False
    ingest.shutdown()


# --- 文件输入 ---


def write_wav(path: Path, pcm: bytes, rate: int = SAMPLE_RATE, channels: int = 1) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


async def test_file_source_wav(store: Store, tmp_path: Path) -> None:
    path = tmp_path / "talk.wav"
    write_wav(path, silence(0.5) + speech(1.5) + silence(1.5) + speech(1) + silence(1))
    ingest = make_ingest(store, FakeASR(["第一句", "第二句"]))
    session = await ingest.run_source(FileSource(path, start=T0))
    assert session.queued_segments == 2
    ingest.shutdown()
    items = store.recent(60, now=T0 + timedelta(minutes=1))
    assert [i.text for i in items] == ["第一句", "第二句"]
    assert items[0].source == "file:talk.wav"
    assert items[0].source_kind == "file"


async def test_file_source_resamples_other_formats(store: Store, tmp_path: Path) -> None:
    rate = 44100
    t = np.arange(int(rate * 1.5)) / rate
    mono = 0.2 * np.sin(2 * np.pi * 220 * t)
    stereo = np.repeat(mono, 2)
    path = tmp_path / "cd.wav"
    write_wav(path, from_float32(stereo) + bytes(rate * 2 * 2 * 2), rate=rate, channels=2)
    fake = FakeASR(["重采样"])
    ingest = make_ingest(store, fake)
    await ingest.run_source(FileSource(path, start=T0))
    ingest.shutdown()
    assert store.stats()["segments"] == 1
    # 1.5 秒语音加少量前后缓冲,按 16kHz 计算
    assert 1.4 * SAMPLE_RATE * 2 < fake.calls[0] < 3.0 * SAMPLE_RATE * 2


def test_file_source_missing_file(tmp_path: Path) -> None:
    with pytest.raises(SourceUnavailable):
        FileSource(tmp_path / "nope.wav")


# --- 麦克风 ---


def test_mic_unavailable_in_container(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCKET_IN_CONTAINER", "1")
    with pytest.raises(SourceUnavailable, match="容器"):
        MicSource()


def test_mic_missing_dependency(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LOCKET_IN_CONTAINER", raising=False)
    monkeypatch.setattr("locket_server.ingest.in_container", lambda: False)
    monkeypatch.setitem(sys.modules, "sounddevice", None)
    with pytest.raises(SourceUnavailable, match="extra mic"):
        MicSource()


async def test_mic_source_with_fake_device(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("locket_server.ingest.in_container", lambda: False)

    class FakeStream:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs
            self.callback = kwargs["callback"]

        def start(self) -> None:
            for _ in range(3):
                self.callback(b"\x01\x00" * 480, 480, None, None)

        def stop(self) -> None: ...

        def close(self) -> None: ...

    fake = types.ModuleType("sounddevice")
    fake.RawInputStream = FakeStream  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    mic = MicSource(device="")
    events = mic.events()
    got = [await asyncio.wait_for(anext(events), 1) for _ in range(3)]
    await events.aclose()
    assert all(isinstance(e, AudioChunk) and len(e.pcm) == 960 for e in got)
    assert mic.name == "mic"


# --- WebSocket ---


@pytest.fixture
def ws_env(store: Store) -> Iterator[tuple[TestClient, Ingest, FakeASR]]:
    fake = FakeASR(["设备说的话", "第二段"])
    ingest = make_ingest(store, fake)
    app = FastAPI()
    app.include_router(audio_router(ingest, store))
    with TestClient(app) as client:
        yield client, ingest, fake
    ingest.shutdown()


def test_ws_rejects_without_token(ws_env: tuple[TestClient, Ingest, FakeASR]) -> None:
    client, _, _ = ws_env
    with pytest.raises(WebSocketDisconnect) as err:
        with client.websocket_connect("/ws/audio?source=desk") as ws:
            ws.send_json({"type": "hello", "device": "desk"})
            ws.receive_json()
    assert err.value.code == 4401


def test_ws_rejects_read_only_token(ws_env: tuple[TestClient, Ingest, FakeASR], store: Store) -> None:
    client, _, _ = ws_env
    token = store.add_token("viewer", ["read"])
    with pytest.raises(WebSocketDisconnect) as err:
        with client.websocket_connect("/ws/audio", headers={"Authorization": f"Bearer {token}"}) as ws:
            ws.receive_json()
    assert err.value.code == 4403


def test_ws_streams_audio_with_header_token(ws_env: tuple[TestClient, Ingest, FakeASR], store: Store) -> None:
    client, ingest, _ = ws_env
    token = store.add_token("locket-desk", ["write"])
    with client.websocket_connect("/ws/audio?source=desk", headers={"Authorization": f"Bearer {token}"}) as ws:
        assert ws.receive_json()["type"] == "ready"
        pcm = speech(1.5) + silence(1.5)
        for i in range(0, len(pcm), 3200):
            ws.send_bytes(pcm[i : i + 3200])
    ingest.pipeline.drain()
    items = store.search("设备说的话")
    assert len(items) == 1
    assert items[0].source == "locket-desk" and items[0].source_kind == "device"


def test_ws_hello_token_and_mute(ws_env: tuple[TestClient, Ingest, FakeASR], store: Store) -> None:
    client, ingest, fake = ws_env
    token = store.add_token("locket-desk", ["write"])
    with client.websocket_connect("/ws/audio") as ws:
        ws.send_json({"type": "hello", "device": "pendant", "token": token})
        assert ws.receive_json() == {"type": "ready", "source": "locket-desk"}
        ws.send_json({"type": "mute", "on": True})
        assert ws.receive_json() == {"type": "mute", "on": True}
        status = {s["name"]: s for s in ingest.sources_status()}
        assert status["locket-desk"]["muted"] is True
        ws.send_bytes(speech(1.5) + silence(1.5))
        ws.send_json({"type": "mute", "on": False})
        ws.receive_json()
    ingest.pipeline.drain()
    assert fake.calls == []
    assert store.stats()["segments"] == 0


def test_ws_fine_grained_token_and_live_revocation(ws_env, store: Store) -> None:
    client, _, _ = ws_env
    token = store.add_token("phone", ["transcript:write"])
    with client.websocket_connect("/ws/audio?source=old-name") as ws:
        ws.send_json({"type": "hello", "device": "other-name", "token": token})
        assert ws.receive_json() == {"type": "ready", "source": "phone"}
        store.revoke_token("phone")
        with pytest.raises(WebSocketDisconnect) as err:
            ws.receive_json()
        assert err.value.code == 4401


def test_ws_explicit_timestamp(ws_env: tuple[TestClient, Ingest, FakeASR], store: Store) -> None:
    """设备断线补传时用 at 消息告诉服务端这段音频的真实时间。"""
    client, ingest, _ = ws_env
    token = store.add_token("locket-desk", ["write"])
    past = T0 - timedelta(hours=1)
    with client.websocket_connect("/ws/audio?source=desk", headers={"Authorization": f"Bearer {token}"}) as ws:
        ws.receive_json()
        ws.send_json({"type": "at", "t": past.isoformat()})
        ws.send_bytes(speech(1.5) + silence(1.5))
    ingest.pipeline.drain()
    item = store.search("设备说的话")[0]
    assert abs((datetime.fromisoformat(item.at) - past).total_seconds()) < 0.5


def test_ws_rejects_bad_control_message(ws_env: tuple[TestClient, Ingest, FakeASR], store: Store) -> None:
    client, _, _ = ws_env
    token = store.add_token("locket-desk", ["write"])
    with client.websocket_connect("/ws/audio", headers={"Authorization": f"Bearer {token}"}) as ws:
        ws.receive_json()
        ws.send_text("not json")
        assert ws.receive_json()["type"] == "error"


def test_events_types() -> None:
    assert MuteEvent(True).on is True


# --- 输入源分别暂停(需求 26) ---


def feed_speech(session) -> None:  # noqa: ANN001
    pcm = speech(1.5) + silence(1.5)
    for i in range(0, len(pcm), 3200):
        session.audio(pcm[i : i + 3200])
    session.flush()


def test_pause_one_source_keeps_the_other(store: Store) -> None:
    fake = FakeASR(["甲说的话", "乙说的话"])
    ingest = make_ingest(store, fake)
    a, b = ingest.open("phone-a", "device"), ingest.open("phone-b", "device")
    ingest.set_paused("phone-a", True)
    feed_speech(a)
    feed_speech(b)
    ingest.pipeline.drain()
    assert [i.source for i in store.search("说的话")] == ["phone-b"]
    states = {s["name"]: s for s in ingest.sources_status()}
    assert states["phone-a"]["paused"] is True and states["phone-b"]["paused"] is False
    assert states["phone-a"]["bytes_received"] == 0  # 暂停期间不计入统计
    ingest.set_paused("phone-a", False)
    feed_speech(a)
    ingest.pipeline.drain()
    assert len(store.search("说的话")) == 2
    ingest.shutdown()


def test_pause_discards_unfinished_audio(store: Store) -> None:
    ingest = make_ingest(store, FakeASR(["不该出现"]))
    s = ingest.open("phone-a", "device")
    s.audio(speech(1.0))  # 正在说,还没切段
    ingest.set_paused("phone-a", True)
    s.flush()
    ingest.pipeline.drain()
    assert store.stats()["segments"] == 0
    ingest.shutdown()


def test_pause_before_connecting_applies_on_connect(store: Store) -> None:
    ingest = make_ingest(store, FakeASR(["x"]))
    ingest.set_paused("pendant", True)
    s = ingest.open("pendant", "device")
    assert s.state.paused is True
    assert ingest.is_paused("pendant") and not ingest.is_paused("other")
    ingest.shutdown()


def test_pause_notifies_the_client(store: Store) -> None:
    ingest = make_ingest(store, FakeASR(["x"]))
    got: list[dict] = []
    s = ingest.open("phone-a", "device")
    s.notify = got.append
    ingest.set_paused("phone-a", True)
    ingest.set_paused("phone-a", False)
    assert got == [{"type": "pause", "on": True}, {"type": "pause", "on": False}]
    ingest.shutdown()


def test_ws_receives_pause_and_drops_audio(ws_env: tuple[TestClient, Ingest, FakeASR], store: Store) -> None:
    client, ingest, fake = ws_env
    token = store.add_token("locket-desk", ["write"])
    with client.websocket_connect("/ws/audio?source=desk", headers={"Authorization": f"Bearer {token}"}) as ws:
        assert ws.receive_json()["type"] == "ready"
        ingest.set_paused("locket-desk", True)
        assert ws.receive_json() == {"type": "pause", "on": True}
        ws.send_bytes(speech(1.5) + silence(1.5))
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}  # 服务端按顺序处理消息:音频已处理(被丢弃)
        ingest.set_paused("locket-desk", False)
        assert ws.receive_json() == {"type": "pause", "on": False}
    ingest.pipeline.drain()
    assert fake.calls == []


def test_ws_paused_source_is_told_on_connect(ws_env: tuple[TestClient, Ingest, FakeASR], store: Store) -> None:
    client, ingest, _ = ws_env
    ingest.set_paused("locket-desk", True)
    token = store.add_token("locket-desk", ["write"])
    with client.websocket_connect("/ws/audio?source=desk", headers={"Authorization": f"Bearer {token}"}) as ws:
        assert ws.receive_json()["type"] == "ready"
        assert ws.receive_json() == {"type": "pause", "on": True}


def test_pause_survives_restart_until_resumed(store: Store) -> None:
    make_ingest(store, FakeASR([])).set_paused("phone", True)
    restarted = make_ingest(store, FakeASR([]))
    assert restarted.is_paused("phone")
    restarted.set_paused("phone", False)
    assert not make_ingest(store, FakeASR([])).is_paused("phone")
