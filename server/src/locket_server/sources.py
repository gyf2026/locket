"""运行时的电脑麦克风管理:按配置打开或关闭、暂停和恢复、列出输入设备。

方法都是同步的、不阻塞,可以从任意线程调用(网页接口在线程池里,MCP 工具在事件循环里)。
真正的打开和关闭通过 call_soon_threadsafe 交给事件循环执行。暂停会关闭音频流,系统的麦克风指示灯随之熄灭。
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from typing import Any

from .config import MicConfig, in_container
from .ingest import AudioSource, Ingest, MicSource, SourceUnavailable

log = logging.getLogger(__name__)

MicFactory = Callable[[str], AudioSource]
DeviceLister = Callable[[], list[dict[str, Any]]]


def _dropped_seconds(source: AudioSource | None) -> float:
    return float(getattr(source, "dropped_seconds", 0.0) or 0.0)


def default_mic_factory(device: str) -> AudioSource:
    return MicSource(device)


def default_device_lister() -> list[dict[str, Any]]:
    """列出输入设备。没有 sounddevice 或在容器里时返回空列表。"""
    if in_container():
        return []
    try:
        import sounddevice as sd
    except (ImportError, OSError):
        return []
    try:
        devices = list(sd.query_devices())
        hostapis = list(sd.query_hostapis())
        default_in = sd.default.device[0] if sd.default.device else None
        default_api = int(sd.default.hostapi)
    except Exception:  # noqa: BLE001 - 声卡驱动报错时当作没有设备
        return []
    return input_devices(devices, hostapis, default_in, default_api)


def input_devices(
    devices: list[dict[str, Any]], hostapis: list[dict[str, Any]], default_in: int | None, default_api: int
) -> list[dict[str, Any]]:
    """只保留系统默认音频接口下的输入设备。Windows 上同一个麦克风会在 MME、DirectSound、WASAPI 下各出现一次,
    按名称选择时 sounddevice 会因匹配到多个设备而报错。value 为「名称, 接口」,sounddevice 能唯一匹配。"""
    result = []
    for i, d in enumerate(devices):
        if int(d.get("max_input_channels", 0)) <= 0 or int(d.get("hostapi", -1)) != default_api:
            continue
        api = str(hostapis[default_api]["name"]) if 0 <= default_api < len(hostapis) else ""
        name = str(d["name"])
        result.append({
            "index": i, "name": name, "value": f"{name}, {api}" if api else name,
            "default": i == default_in, "channels": int(d["max_input_channels"]),
        })  # fmt: skip
    return result


class SourceManager:
    def __init__(
        self,
        ingest: Ingest,
        mic_factory: MicFactory | None = None,
        device_lister: DeviceLister | None = None,
        disabled_reason: str | None = None,
    ) -> None:
        self.ingest = ingest
        self._factory = mic_factory
        self._lister = device_lister or default_device_lister
        self.disabled_reason = disabled_reason  # 例如 serve --source network:本次不使用麦克风
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[None] | None = None
        self._closing: set[asyncio.Task[None]] = set()
        self._desktop_lease: str | None = None
        self._desktop_timeout: asyncio.TimerHandle | None = None
        self._local_client: str | None = None
        self._lock = threading.Lock()
        self.enabled = False
        self.paused = False
        self.device = ""
        self.error: str | None = None
        self.running = False
        self._source: AudioSource | None = None
        self._dropped_seconds = 0.0
        self._retry = None
        self._attempts = 0

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    @property
    def active(self) -> bool:
        """已经绑定到运行中的事件循环,也就是在 serve 进程里。"""
        return self._loop is not None and not self._loop.is_closed()

    def apply(self, mic: MicConfig, *, startup: bool = False) -> None:
        """按配置打开或关闭。设备变化时重新打开。
        startup=True(服务刚启动)且未开启 auto_start 时,保持暂停待命,不自动占用系统麦克风或蓝牙听筒。"""
        with self._lock:
            was_enabled = self.enabled
            changed = mic.device != self.device
            self.enabled, self.device = mic.enabled, mic.device
            if startup:
                explicitly_paused = self.ingest.store.get_status().get("mic_paused", {}).get("value", False)
                if mic.enabled and (not mic.auto_start or explicitly_paused):
                    self.paused = True
            elif not was_enabled and mic.enabled:
                self.paused = bool(self.ingest.store.get_status().get("mic_paused", {}).get("value", False))
        if self._wanted() and (changed or not self._has_task()):
            self._schedule(self._restart)
        elif not self._wanted():
            self._schedule(self._stop)

    def set_local_client(self, name: str | None) -> None:
        """启用或解除本机桌面录音客户端接管；启用后自动停止后台内置麦克风。"""
        with self._lock:
            self._local_client = name or None
            wanted = self._wanted()
        if self._local_client:
            self._schedule(self._stop)
        elif wanted and not self._has_task():
            self._schedule(self._restart)

    def pause(self) -> None:
        self.ingest.store.set_status("mic_paused", True)
        self.paused = True
        self._schedule(self._stop)

    def resume(self) -> None:
        self.ingest.store.set_status("mic_paused", False)
        self.paused = False
        if self._wanted():
            self._schedule(self._restart)

    def list_devices(self) -> list[dict[str, Any]]:
        return self._lister()

    def status(self) -> dict[str, Any]:
        paused = self.paused or self._desktop_lease is not None
        local_client = self._local_client
        state = "disabled"
        if self.disabled_reason:
            state = "unavailable"
        elif local_client:
            state = "local_client"
        elif self.enabled and paused:
            state = "paused"
        elif self.enabled and self.running:
            state = "listening"
        elif self.enabled and self.error:
            state = "error"
        elif self.enabled:
            state = "starting"
        return {
            "state": state,
            "enabled": self.enabled and not local_client,
            "paused": paused,
            "device": self.device,
            "running": self.running,
            "local_client": local_client,
            "error": self.disabled_reason or self.error,
            # 处理跟不上时丢弃的音频时长(秒),本次运行累计
            "dropped_seconds": round(self._dropped_seconds + _dropped_seconds(self._source), 1),
        }

    async def shutdown(self) -> None:
        if self._desktop_timeout is not None:
            self._desktop_timeout.cancel()
        self._loop = None
        await self._stop_async()

    async def hold_for_desktop(self, lease: str, timeout: float = 30) -> bool:
        """Temporarily release the device without changing the user's microphone settings."""
        if self._desktop_lease not in (None, lease):
            return False
        self._desktop_lease = lease
        if self._desktop_timeout is not None:
            self._desktop_timeout.cancel()
        self._desktop_timeout = asyncio.get_running_loop().call_later(timeout, self.release_desktop, lease)
        await self._stop_async()
        return self._desktop_lease == lease

    def release_desktop(self, lease: str) -> None:
        if self._desktop_lease != lease:
            return
        self._desktop_lease = None
        if self._desktop_timeout is not None:
            self._desktop_timeout.cancel()
            self._desktop_timeout = None
        if self._wanted() and not self._has_task():
            if self._closing:
                asyncio.get_running_loop().create_task(self._restore_after_close())
            else:
                self._restart()

    async def _restore_after_close(self) -> None:
        await asyncio.shield(asyncio.gather(*self._closing, return_exceptions=True))
        if self.active and self._wanted() and not self._has_task():
            self._restart()

    # ---- 事件循环里执行 ----

    def _wanted(self) -> bool:
        return (
            self.enabled and not self.paused and not self.disabled_reason
            and self._desktop_lease is None and self._local_client is None
        )

    def _has_task(self) -> bool:
        return self._task is not None and not self._task.done()

    def _schedule(self, fn: Callable[[], None]) -> None:
        if self._loop is None or self._loop.is_closed():
            return  # 还没启动服务:lifespan 里会按配置打开
        self._loop.call_soon_threadsafe(fn)

    def _retry_device(self) -> None:
        # A default device could now point at a different microphone.
        if not self.active or not self._wanted() or not self.device or self._attempts >= 3:
            return
        device = self.device

        def retry():
            self._retry = None
            if self.active and self._wanted() and self.device == device and not self._has_task():
                self._restart(recovering=True)

        self._retry = asyncio.get_running_loop().call_later((2, 10, 30)[self._attempts], retry)
        self._attempts += 1

    def _restart(self, *, recovering=False) -> None:
        self._stop()
        if not recovering:
            self._attempts = 0
        if not self._wanted():
            return
        factory = self._factory or default_mic_factory
        try:
            source = factory(self.device)
        except (SourceUnavailable, PermissionError) as err:
            self.error = str(err) or type(err).__name__
            if not isinstance(err, PermissionError) and not isinstance(err.__cause__, (ImportError, PermissionError)):
                self._retry_device()
            log.warning("麦克风不可用: %s", err)
            return
        self.error = None
        self._source = source
        self._task = asyncio.get_running_loop().create_task(self._run(source))

    def _stop(self) -> None:
        if self._retry is not None:
            self._retry.cancel()
            self._retry = None
        self._dropped_seconds += _dropped_seconds(self._source)
        self._source = None
        if self._task is not None and not self._task.done():
            self._task.cancel()
            self._closing.add(self._task)
            self._task.add_done_callback(self._closing.discard)
        self._task = None
        self.running = False

    async def _stop_async(self) -> None:
        self._stop()
        if self._closing:
            await asyncio.shield(asyncio.gather(*self._closing, return_exceptions=True))

    async def _run(self, source: AudioSource) -> None:
        self.running = True
        try:
            await self.ingest.run_source(source)
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001 - 设备被拔掉、没有权限等,记录后等待用户处理
            self.error = f"{type(err).__name__}: {err}"[:200]
            if source is self._source and not isinstance(err, PermissionError):
                self._retry_device()
            log.warning("麦克风停止: %s", type(err).__name__)
        finally:
            if source is self._source:
                self.running = False
