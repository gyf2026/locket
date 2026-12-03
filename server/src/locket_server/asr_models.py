"""本地语音识别模型:目录、是否已下载、后台下载与进度。

模型在 Hugging Face 上(faster-whisper 的 CTranslate2 版本)。下载进度按模型目录总字节数的增量估算,
不依赖 huggingface_hub 的进度回调(xet 存储下回调不可靠)。
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# faster-whisper 加载模型需要的文件(与 faster_whisper.utils.download_model 一致)
ALLOW_PATTERNS = ["config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.*"]
MIRRORS = ("", "https://hf-mirror.com")


@dataclass(frozen=True)
class ModelInfo:
    name: str
    size_mb: int  # 约数,用于显示和估算进度
    slow_on_cpu: bool = False


CATALOG = (
    ModelInfo("tiny", 75),
    ModelInfo("base", 145),
    ModelInfo("small", 465),
    ModelInfo("medium", 1530, slow_on_cpu=True),
    ModelInfo("large-v3-turbo", 1620, slow_on_cpu=True),
    ModelInfo("large-v3", 3090, slow_on_cpu=True),
)


def catalog_names() -> list[str]:
    return [m.name for m in CATALOG]


def model_info(name: str) -> ModelInfo | None:
    return next((m for m in CATALOG if m.name == name), None)


def repo_id(name: str) -> str:
    from faster_whisper.utils import _MODELS

    return _MODELS.get(name, name)


def is_downloaded(name: str, root: Path) -> bool:
    try:
        from faster_whisper.utils import download_model

        download_model(name, cache_dir=str(root), local_files_only=True)
        return True
    except Exception:  # noqa: BLE001 - 本地没有时 huggingface_hub 抛出的异常类型不固定
        return False


def download(name: str, root: Path, endpoint: str = "") -> None:
    """下载到 faster-whisper 能离线加载的位置。endpoint 为空时用官方地址或环境变量 HF_ENDPOINT。"""
    import huggingface_hub
    import huggingface_hub.constants

    # 用普通 HTTP 下载,不用 xet 分块传输:实测 xet 在国内网络和镜像下大文件会卡住不动,普通 HTTP 能稳定下载。
    huggingface_hub.constants.HF_HUB_DISABLE_XET = True
    root.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = {"cache_dir": str(root), "allow_patterns": ALLOW_PATTERNS}
    if endpoint:
        kwargs["endpoint"] = endpoint
    huggingface_hub.snapshot_download(repo_id(name), **kwargs)


def folder_bytes(root: Path) -> int:
    """目录下所有普通文件的字节数(含下载中的 .incomplete),符号链接不计。"""
    total = 0
    if not root.exists():
        return 0
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            path = Path(dirpath) / f
            try:
                if not path.is_symlink():
                    total += path.stat().st_size
            except OSError:
                continue
    return total


Downloader = Callable[[str, Path, str], None]
Presence = Callable[[str, Path], bool]
OnDone = Callable[[str], None]


@dataclass
class _State:
    state: str  # downloading | done | error
    start_bytes: int
    total_bytes: int
    error: str = ""


class ModelDownloads:
    """每个模型最多一个下载线程。完成或失败时调用回调。"""

    def __init__(
        self, root: Path, downloader: Downloader | None = None, is_present: Presence | None = None
    ) -> None:
        self.root = root
        self._download = downloader or download
        self._present = is_present or is_downloaded
        self._states: dict[str, _State] = {}
        self._lock = threading.Lock()

    def is_downloaded(self, name: str) -> bool:
        return self._present(name, self.root)

    def start(self, name: str, endpoint: str, on_done: OnDone | None = None, on_error: OnDone | None = None) -> None:
        info = model_info(name)
        with self._lock:
            current = self._states.get(name)
            if current is not None and current.state == "downloading":
                return
            self._states[name] = _State("downloading", folder_bytes(self.root), (info.size_mb if info else 0) * 1024 * 1024)
        threading.Thread(target=self._run, args=(name, endpoint, on_done, on_error), name=f"locket-download-{name}",
                         daemon=True).start()  # fmt: skip

    def _run(self, name: str, endpoint: str, on_done: OnDone | None, on_error: OnDone | None) -> None:
        log.info("开始下载语音识别模型 %s", name)
        try:
            self._download(name, self.root, endpoint)
        except Exception as err:  # noqa: BLE001 - 网络、磁盘、镜像的错误都显示给用户
            message = f"{type(err).__name__}: {err}"[:300]
            log.warning("下载语音识别模型 %s 失败: %s", name, type(err).__name__)
            with self._lock:
                self._states[name].state, self._states[name].error = "error", message
            if on_error:
                on_error(message)
            return
        with self._lock:
            self._states[name].state = "done"
        log.info("语音识别模型 %s 下载完成", name)
        if on_done:
            try:
                on_done(name)
            except Exception:  # noqa: BLE001 - 切换失败不影响下载结果
                log.exception("模型 %s 下载后切换失败", name)

    def states(self) -> dict[str, dict[str, Any]]:
        now = folder_bytes(self.root)
        with self._lock:
            out = {}
            for name, s in self._states.items():
                done = s.total_bytes if s.state == "done" else min(max(0, now - s.start_bytes), s.total_bytes)
                out[name] = {"state": s.state, "done_bytes": done, "total_bytes": s.total_bytes, "error": s.error}
            return out
