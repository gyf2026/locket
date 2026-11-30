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
        devices = sd.query_devices()
        default_in = sd.default.device[0] if sd.default.device else None
    except Exception:  # noqa: BLE001 - 声卡驱动报错时当作没有设备
        return []
    return [
        {"index": i, "name": str(d["name"]), "default": i == default_in, "channels": int(d["max_input_channels"])}
        for i, d in enumerate(devices)
        if int(d.get("max_input_channels", 0)) > 0
    ]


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
        self._lock = threading.Lock()
        self.enabled = False
        self.paused = False
        self.device = ""
        self.error: str | None = None
        self.running = False

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def apply(self, mic: MicConfig) -> None:
        """按配置打开或关闭。设备变化时重新打开。"""
        with self._lock:
            changed = mic.device != self.device
            self.enabled, self.device = mic.enabled, mic.device
        if self._wanted() and (changed or not self._has_task()):
            self._schedule(self._restart)
        elif not self._wanted():
            self._schedule(self._stop)

    def pause(self) -> None:
        self.paused = True
        self._schedule(self._stop)

    def resume(self) -> None:
        self.paused = False
        if self._wanted():
            self._schedule(self._restart)

    def list_devices(self) -> list[dict[str, Any]]:
        return self._lister()

    def status(self) -> dict[str, Any]:
        state = "disabled"
        if self.disabled_reason:
            state = "unavailable"
        elif self.enabled and self.paused:
            state = "paused"
        elif self.enabled and self.running:
            state = "listening"
        elif self.enabled and self.error:
            state = "error"
        elif self.enabled:
            state = "starting"
        return {
            "state": state,
            "enabled": self.enabled,
            "paused": self.paused,
            "device": self.device,
            "running": self.running,
            "error": self.disabled_reason or self.error,
        }

    async def shutdown(self) -> None:
        await self._stop_async()

    # ---- 事件循环里执行 ----

    def _wanted(self) -> bool:
        return self.enabled and not self.paused and not self.disabled_reason

    def _has_task(self) -> bool:
        return self._task is not None and not self._task.done()

    def _schedule(self, fn: Callable[[], None]) -> None:
        if self._loop is None or self._loop.is_closed():
            return  # 还没启动服务:lifespan 里会按配置打开
        self._loop.call_soon_threadsafe(fn)

    def _restart(self) -> None:
        self._stop()
        if not self._wanted():
            return
        factory = self._factory or default_mic_factory
        try:
            source = factory(self.device)
        except SourceUnavailable as err:
            self.error = str(err)
            log.warning("麦克风不可用: %s", err)
            return
        self.error = None
        self._task = asyncio.get_running_loop().create_task(self._run(source))

    def _stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None
        self.running = False

    async def _stop_async(self) -> None:
        task = self._task
        self._stop()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)

    async def _run(self, source: AudioSource) -> None:
        self.running = True
        try:
            await self.ingest.run_source(source)
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001 - 设备被拔掉、没有权限等,记录后等待用户处理
            self.error = f"{type(err).__name__}: {err}"[:200]
            log.warning("麦克风停止: %s", type(err).__name__)
        finally:
            self.running = False
