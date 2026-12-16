"""SourceManager:按配置打开关闭麦克风、暂停恢复、切换设备、不可用时不抛出。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from locket_server.asr import FakeASR
from locket_server.config import MicConfig
from locket_server.ingest import AudioChunk, AudioEvent, Ingest, MicSource, SourceUnavailable
from locket_server.sources import SourceManager
from locket_server.store import Store


class FakeMic:
    kind = "mic"

    def __init__(self, device: str, log: list[str]) -> None:
        self.name = "mic"
        self.device = device
        self.log = log

    async def events(self) -> AsyncIterator[AudioEvent]:
        self.log.append(f"open:{self.device}")
        try:
            while True:
                await asyncio.sleep(0.01)
                yield AudioChunk(bytes(320))
        finally:
            self.log.append(f"close:{self.device}")


@pytest.fixture
def ingest(tmp_path: Path) -> Ingest:
    store = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    return Ingest(store, FakeASR([]))


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.02)


async def test_apply_pause_resume_and_switch_device(ingest: Ingest) -> None:
    log: list[str] = []
    mgr = SourceManager(ingest, mic_factory=lambda d: FakeMic(d, log))
    mgr.bind(asyncio.get_running_loop())
    mgr.apply(MicConfig(enabled=True, device=""))
    await settle()
    assert mgr.status()["state"] == "listening" and log == ["open:"]
    mgr.pause()
    await settle()
    assert mgr.status()["state"] == "paused" and log[-1] == "close:"
    mgr.resume()
    await settle()
    assert mgr.status()["state"] == "listening"
    mgr.apply(MicConfig(enabled=True, device="USB"))
    await settle()
    assert log[-2:] == ["close:", "open:USB"]
    mgr.apply(MicConfig(enabled=False, device="USB"))
    await settle()
    assert mgr.status()["state"] == "disabled" and log[-1] == "close:USB"
    await mgr.shutdown()


async def test_apply_same_config_does_not_reopen(ingest: Ingest) -> None:
    log: list[str] = []
    mgr = SourceManager(ingest, mic_factory=lambda d: FakeMic(d, log))
    mgr.bind(asyncio.get_running_loop())
    mgr.apply(MicConfig(True, ""))
    await settle()
    mgr.apply(MicConfig(True, ""))
    await settle()
    assert log == ["open:"]
    await mgr.shutdown()
    assert log == ["open:", "close:"]


async def test_unavailable_mic_is_reported_not_raised(ingest: Ingest) -> None:
    def broken(device: str) -> FakeMic:
        raise SourceUnavailable("没有麦克风")

    mgr = SourceManager(ingest, mic_factory=broken)
    mgr.bind(asyncio.get_running_loop())
    mgr.apply(MicConfig(True, ""))
    await settle()
    st = mgr.status()
    assert st["state"] == "error" and "没有麦克风" in st["error"]


async def test_desktop_handoff_waits_for_mic_and_restores_only_if_wanted(ingest: Ingest) -> None:
    log: list[str] = []
    mgr = SourceManager(ingest, mic_factory=lambda d: FakeMic(d, log))
    mgr.bind(asyncio.get_running_loop())
    mgr.apply(MicConfig(True, "USB", auto_start=True), startup=True)
    await settle()
    assert await mgr.hold_for_desktop("first")
    assert log == ["open:USB", "close:USB"]
    assert mgr.status()["state"] == "paused" and not mgr.paused
    assert not await mgr.hold_for_desktop("other")
    mgr.release_desktop("other")
    assert mgr.status()["state"] == "paused"
    assert await mgr.hold_for_desktop("first", timeout=0.01)
    await settle()
    assert mgr.status()["state"] == "listening"
    assert log[-1] == "open:USB"

    assert await mgr.hold_for_desktop("second")
    mgr.pause()
    mgr.release_desktop("second")
    assert mgr.status()["state"] == "paused"
    assert await mgr.hold_for_desktop("third")
    mgr.release_desktop("third")
    await settle()
    assert mgr.status()["state"] == "paused" and log[-1] == "close:USB"

    mgr.apply(MicConfig(False, "USB"))
    assert await mgr.hold_for_desktop("fourth")
    mgr.release_desktop("fourth")
    await settle()
    assert mgr.status()["state"] == "disabled" and log[-1] == "close:USB"
    await mgr.shutdown()


async def test_stream_error_is_reported(ingest: Ingest) -> None:
    class Crashing(FakeMic):
        async def events(self) -> AsyncIterator[AudioEvent]:
            raise OSError("设备被拔掉")
            yield AudioChunk(b"")  # pragma: no cover

    mgr = SourceManager(ingest, mic_factory=lambda d: Crashing(d, []))
    mgr.bind(asyncio.get_running_loop())
    mgr.apply(MicConfig(True, ""))
    await settle()
    assert mgr.status()["state"] == "error" and "设备被拔掉" in mgr.status()["error"]


async def test_disabled_reason_wins(ingest: Ingest) -> None:
    log: list[str] = []
    mgr = SourceManager(ingest, mic_factory=lambda d: FakeMic(d, log), disabled_reason="本次只用网络输入")
    mgr.bind(asyncio.get_running_loop())
    mgr.apply(MicConfig(True, ""))
    await settle()
    assert log == [] and mgr.status()["state"] == "unavailable"


def test_apply_before_loop_is_harmless(ingest: Ingest) -> None:
    mgr = SourceManager(ingest, mic_factory=lambda d: FakeMic(d, []))
    mgr.apply(MicConfig(True, ""))
    assert mgr.status()["state"] == "starting"


def test_list_devices_uses_lister(ingest: Ingest) -> None:
    mgr = SourceManager(ingest, device_lister=lambda: [{"index": 1, "name": "内置麦克风", "default": True}])
    assert mgr.list_devices()[0]["name"] == "内置麦克风"


async def test_startup_does_not_auto_listen_unless_opt_in(ingest: Ingest) -> None:
    log: list[str] = []
    mgr = SourceManager(ingest, mic_factory=lambda d: FakeMic(d, log))
    mgr.bind(asyncio.get_running_loop())
    mgr.apply(MicConfig(enabled=True, device="", auto_start=False), startup=True)
    await settle()
    st = mgr.status()
    assert log == [] and st["state"] == "paused" and st["paused"] is True and st["running"] is False

    mgr.resume()
    await settle()
    assert mgr.status()["state"] == "listening" and log == ["open:"]
    await mgr.shutdown()

    # Toggling auto_start while paused does not force-open; fresh startup with auto_start=True opens automatically
    log2: list[str] = []
    mgr2 = SourceManager(ingest, mic_factory=lambda d: FakeMic(d, log2))
    mgr2.bind(asyncio.get_running_loop())
    mgr2.apply(MicConfig(enabled=True, device="", auto_start=False), startup=True)
    await settle()
    mgr2.apply(MicConfig(enabled=True, device="", auto_start=True))
    await settle()
    assert log2 == [] and mgr2.status()["state"] == "paused"
    await mgr2.shutdown()

    log3: list[str] = []
    mgr3 = SourceManager(ingest, mic_factory=lambda d: FakeMic(d, log3))
    mgr3.bind(asyncio.get_running_loop())
    mgr3.apply(MicConfig(enabled=True, device="", auto_start=True), startup=True)
    await settle()
    assert mgr3.status()["state"] == "listening" and log3 == ["open:"]
    await mgr3.shutdown()


def test_input_devices_dedup_by_default_hostapi() -> None:
    from locket_server.sources import input_devices

    apis = [{"name": "MME"}, {"name": "Windows DirectSound"}, {"name": "Windows WASAPI"}]
    devs = [
        {"name": "本机麦克风", "hostapi": 0, "max_input_channels": 2},
        {"name": "扬声器", "hostapi": 0, "max_input_channels": 0},
        {"name": "本机麦克风", "hostapi": 1, "max_input_channels": 2},
        {"name": "本机麦克风", "hostapi": 2, "max_input_channels": 2},
    ]
    found = input_devices(devs, apis, default_in=0, default_api=0)
    assert found == [{"index": 0, "name": "本机麦克风", "value": "本机麦克风, MME", "default": True, "channels": 2}]


def test_mic_source_counts_dropped_blocks() -> None:
    """采集队列满时丢弃的块要计数,不能静默丢。"""
    try:
        src = MicSource("")
    except SourceUnavailable:
        pytest.skip("测试环境没有 sounddevice")
    queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=1)
    src.offer(queue, b"a")
    src.offer(queue, b"b")  # 队列已满:丢弃并计数
    assert queue.qsize() == 1
    assert src.dropped_blocks == 1
    assert src.dropped_seconds == pytest.approx(0.03)


async def test_dropped_audio_is_reported_and_survives_restart(ingest: Ingest) -> None:
    """状态里按秒显示丢弃的音频;暂停再恢复后累计值不归零。"""
    log: list[str] = []
    dropped = {"seconds": 0.0}

    class DroppingMic(FakeMic):
        @property
        def dropped_seconds(self) -> float:
            return dropped["seconds"]

    mgr = SourceManager(ingest, mic_factory=lambda d: DroppingMic(d, log))
    mgr.bind(asyncio.get_running_loop())
    mgr.apply(MicConfig(enabled=True, device=""))
    await settle()
    assert mgr.status()["dropped_seconds"] == 0.0
    dropped["seconds"] = 1.5
    assert mgr.status()["dropped_seconds"] == 1.5
    mgr.pause()
    await settle()
    dropped["seconds"] = 4.0  # 恢复后新开的来源
    mgr.resume()
    await settle()
    assert mgr.status()["dropped_seconds"] == 5.5


def test_explicit_mic_pause_overrides_auto_start_until_resume(ingest: Ingest) -> None:
    config = MicConfig(enabled=True, device="", auto_start=True)
    SourceManager(ingest).pause()
    restarted = SourceManager(ingest)
    restarted.apply(config, startup=True)
    assert restarted.paused
    restarted.resume()
    resumed = SourceManager(ingest)
    resumed.apply(config, startup=True)
    assert not resumed.paused


async def test_retry_only_while_same_selected_mic_is_authorized(ingest):
    calls = []
    def broken(device):
        calls.append(device)
        raise SourceUnavailable("offline")
    manager = SourceManager(ingest, mic_factory=broken)
    manager.bind(asyncio.get_running_loop())
    manager.apply(MicConfig(True, "USB"))
    await settle()
    assert manager._retry is not None and calls == ["USB"]
    manager.pause()
    await settle()
    assert manager._retry is None and manager.status()["state"] == "paused"
    manager.resume()
    await settle()
    manager.set_local_client("desktop")
    await settle()
    assert manager._retry is None and calls == ["USB","USB"]
    await manager.shutdown()


async def test_mic_permission_denial_requires_manual_action(ingest):
    def denied(device):
        raise PermissionError("microphone permission revoked")

    manager = SourceManager(ingest, mic_factory=denied)
    manager.bind(asyncio.get_running_loop())
    manager.apply(MicConfig(True, "USB"))
    await settle()
    assert manager._retry is None and "revoked" in manager.error
    await manager.shutdown()
