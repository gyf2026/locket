"""设备录音上传:单段时长上限与设备时钟偏差校正。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from locket_server.app import Runtime, build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.audio import BYTES_PER_SECOND
from locket_server.config import load_config
from locket_server.recording_api import MAX_RECORDING_BYTES
from locket_server.timeutil import from_iso, utcnow


@pytest.fixture
def rt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Runtime]:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "locket.toml").write_text("[speaker]\nenabled = false\n", encoding="utf-8")
    runtime = build_runtime(load_config(), asr=FakeASR(["测试一句话"] * 6), chat=None)
    yield runtime
    runtime.store.close()


def _client(rt: Runtime) -> TestClient:
    return TestClient(create_app(rt), client=("127.0.0.1", 10), base_url="http://localhost:8765")


def _upload(c: TestClient, *, at, recording_id: str, pcm: bytes, device_now=None):
    headers = {"Recording-Id": recording_id, "Recorded-At-Ms": str(int(at.timestamp() * 1000))}
    if device_now is not None:
        headers["Device-Now-Ms"] = str(int(device_now.timestamp() * 1000))
    return c.post("/api/recordings", headers=headers, content=pcm)


def _last_started_at(rt: Runtime):
    rows = rt.store._query("SELECT started_at FROM segments ORDER BY id DESC LIMIT 1")
    return from_iso(rows[0][0])


def test_a_sixty_second_clip_is_accepted_and_a_longer_one_is_rejected(rt: Runtime) -> None:
    c = _client(rt)
    assert MAX_RECORDING_BYTES == 60 * BYTES_PER_SECOND
    at = utcnow() - timedelta(seconds=61)
    assert _upload(c, at=at, recording_id="a" * 24, pcm=bytes(MAX_RECORDING_BYTES)).status_code == 204
    too_long = _upload(c, at=at, recording_id="b" * 24, pcm=bytes(MAX_RECORDING_BYTES + 2))
    assert too_long.status_code == 413
    assert too_long.headers["X-Locket-Error"] == "recording_too_large"


def test_a_wrong_device_clock_is_corrected_by_the_device_time_it_reports(rt: Runtime) -> None:
    c = _client(rt)
    now = utcnow()
    # 设备时钟慢了 2 小时:它以为现在是 2 小时前,录下来的时间也跟着慢 2 小时。
    recorded = now - timedelta(hours=2, seconds=5)
    res = _upload(
        c, at=recorded, recording_id="c" * 24, pcm=bytes(3200), device_now=now - timedelta(hours=2),
    )
    assert res.status_code == 204
    started = _last_started_at(rt)
    assert abs((now - timedelta(seconds=5) - started).total_seconds()) < 5

    # 设备时钟快了 2 小时:它以为现在是 2 小时后,同样按偏差校正,而不是当成非法时间拒绝。
    recorded_fast = now + timedelta(hours=2, seconds=5)
    res = _upload(
        c, at=recorded_fast, recording_id="9" * 24, pcm=bytes(3200), device_now=now + timedelta(hours=2),
    )
    assert res.status_code == 204
    started = _last_started_at(rt)
    assert abs((now + timedelta(seconds=5) - started).total_seconds()) < 5


def test_a_small_skew_or_a_missing_header_keeps_the_device_time(rt: Runtime) -> None:
    c = _client(rt)
    now = utcnow()
    recorded = now - timedelta(minutes=30)
    # 偏差只有 20 秒:不校正,照旧用设备时间。
    assert _upload(
        c, at=recorded, recording_id="d" * 24, pcm=bytes(3200), device_now=now - timedelta(seconds=20),
    ).status_code == 204
    assert abs((_last_started_at(rt) - recorded).total_seconds()) < 0.01

    # 旧客户端不带 Device-Now-Ms:照旧用设备时间。
    recorded2 = now - timedelta(minutes=40)
    assert _upload(c, at=recorded2, recording_id="e" * 24, pcm=bytes(3200)).status_code == 204
    assert abs((_last_started_at(rt) - recorded2).total_seconds()) < 0.01

    # 头里的值不合法:忽略校正,不拒绝上传。
    res = c.post(
        "/api/recordings",
        headers={"Recording-Id": "f" * 24, "Recorded-At-Ms": str(int(recorded2.timestamp() * 1000)), "Device-Now-Ms": "abc"},
        content=bytes(3200),
    )
    assert res.status_code == 204
    assert abs((_last_started_at(rt) - recorded2).total_seconds()) < 0.01


def test_retry_with_clock_correction_uses_original_timestamp_for_deduplication(
    rt: Runtime, monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = _client(rt)
    now = utcnow()
    server_time = now
    monkeypatch.setattr("locket_server.recording_api.utcnow", lambda: server_time)
    device_now = now - timedelta(hours=2)
    recorded = device_now - timedelta(seconds=5)
    clip = {"at": recorded, "recording_id": "1" * 24, "pcm": bytes(3200), "device_now": device_now}
    assert _upload(c, **clip).status_code == 204
    saved = _last_started_at(rt)
    server_time = now + timedelta(seconds=10)
    assert _upload(c, **clip).status_code == 204
    assert _last_started_at(rt) == saved
    assert len(rt.store._query("SELECT id FROM segments")) == 1
    assert _upload(c, **(clip | {"at": recorded - timedelta(seconds=1)})).status_code == 409


def test_disk_full_status_and_upload_recover_without_duplicate(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    client = _client(rt)
    clip = dict(recording_id="2" * 24, at=utcnow() - timedelta(seconds=30), pcm=bytes(960000))
    status = "/api/recordings/status"
    with monkeypatch.context() as patch:
        patch.setattr("locket_server.ingest.shutil.disk_usage", lambda path: SimpleNamespace(free=0))
        result = client.get(status)
        from locket_server import health
        health.sample(rt.store, {})
        assert any(a["code"] == "recording_storage" for a in health.snapshot(rt.store)["alerts"])
        assert result.json()["ready"] is False
        assert result.headers["cache-control"] == "no-store"
        for response in [result, _upload(client, **clip)]:
            assert response.status_code == 507
            assert response.headers["X-Locket-Error"] == "recording_storage_full"
            assert response.json()["retry"] is True
        assert not rt.store._query("SELECT id FROM audio")
        assert not rt.store._query("SELECT * FROM recording_receipts")
    health.sample(rt.store, {})
    assert not health.snapshot(rt.store)["alerts"]
    assert client.get(status).json()["ready"] is True
    assert _upload(client, **clip).status_code == 204
    assert _upload(client, **clip).status_code == 204
    with monkeypatch.context() as patch:
        patch.setattr("locket_server.ingest.shutil.disk_usage", lambda path: SimpleNamespace(free=0))
        assert _upload(client, **clip).status_code == 204
    assert len(rt.store._query("SELECT id FROM audio")) == 1


@pytest.mark.parametrize("stage", ["wav", "sqlite"])
def test_disk_fills_during_upload(rt: Runtime, monkeypatch: pytest.MonkeyPatch, stage: str) -> None:
    import errno
    import sqlite3

    def fail(*args, **kwargs):
        if stage == "wav":
            raise OSError(errno.ENOSPC, "disk full")
        err = sqlite3.OperationalError("database or disk is full")
        err.sqlite_errorcode = sqlite3.SQLITE_FULL
        raise err

    if stage == "wav":
        monkeypatch.setattr("locket_server.ingest.write_wav", fail)
    else:
        monkeypatch.setattr(rt.store, "save_recording", fail)
    response = _upload(_client(rt), recording_id="3" * 24, at=utcnow(), pcm=bytes(3200))
    assert response.status_code == 507
    assert response.json()["code"] == "recording_storage_full"
    assert not list(rt.store.audio_dir.glob("*.wav"))
