"""本地语音识别模型:目录、是否已下载、后台下载与进度。

模型在 Hugging Face 上。下载进度按模型目录总字节数的增量估算,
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

from .mirrors import HF_MIRROR, HF_OFFICIAL, resolve_hf_endpoints

log = logging.getLogger(__name__)

# faster-whisper 加载模型需要的文件(与 faster_whisper.utils.download_model 一致)
ALLOW_PATTERNS = ["config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.*"]
MIRRORS = ("auto", "", "https://hf-mirror.com")
SENSEVOICE = "sensevoice-small-int8"
PARAFORMER_ZH = "paraformer-zh-int8"
FUNASR_NANO = "funasr-nano-int8"
FIRERED_LARGE = "fire-red-asr-large-zh-en-int8"
SENSEVOICE_LANGUAGES = frozenset({"", "auto", "zh", "en", "ja", "ko", "yue"})
SENSEVOICE_REPO = "csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
SENSEVOICE_REVISION = "2365baeacb507f821a0c8120fcee3d484dba7a07"
SENSEVOICE_FILES = ("model.int8.onnx", "tokens.txt")


@dataclass(frozen=True)
class SherpaModelSpec:
    repo: str
    revision: str | None
    files: tuple[str, ...]
    legacy_dirs: tuple[tuple[str, ...], ...] = ()


SHERPA_SPECS: dict[str, SherpaModelSpec] = {
    SENSEVOICE: SherpaModelSpec(
        repo=SENSEVOICE_REPO,
        revision=SENSEVOICE_REVISION,
        files=SENSEVOICE_FILES,
        legacy_dirs=((SENSEVOICE,), ("asr-candidates", "SenseVoiceSmall-int8-onnx")),
    ),
    PARAFORMER_ZH: SherpaModelSpec(
        repo="csukuangfj/sherpa-onnx-paraformer-zh-2024-03-09",
        revision="906992d326eb",
        files=("model.int8.onnx", "tokens.txt"),
        legacy_dirs=((PARAFORMER_ZH,),),
    ),
    FUNASR_NANO: SherpaModelSpec(
        repo="csukuangfj/sherpa-onnx-funasr-nano-int8-2025-12-30",
        revision="6f16bd378457",
        files=(
            "Qwen3-0.6B/merges.txt",
            "Qwen3-0.6B/tokenizer.json",
            "Qwen3-0.6B/vocab.json",
            "embedding.int8.onnx",
            "encoder_adaptor.int8.onnx",
            "llm.int8.onnx",
        ),
        legacy_dirs=((FUNASR_NANO,),),
    ),
    FIRERED_LARGE: SherpaModelSpec(
        repo="csukuangfj/sherpa-onnx-fire-red-asr-large-zh_en-2025-02-16",
        revision="a54a778dd577",
        files=("encoder.int8.onnx", "decoder.int8.onnx", "tokens.txt"),
        legacy_dirs=((FIRERED_LARGE,),),
    ),
}

LANGUAGE_CATALOG: tuple[dict[str, str], ...] = (
    {"code": "", "label": "自动识别", "label_en": "Auto-detect"},
    {"code": "zh", "label": "普通话 (zh)", "label_en": "Mandarin (zh)"},
    {"code": "yue", "label": "粤语 (yue)", "label_en": "Cantonese (yue)"},
    {"code": "en", "label": "英语 (en)", "label_en": "English (en)"},
    {"code": "ja", "label": "日语 (ja)", "label_en": "Japanese (ja)"},
    {"code": "ko", "label": "韩语 (ko)", "label_en": "Korean (ko)"},
    {"code": "fr", "label": "法语 (fr)", "label_en": "French (fr)"},
    {"code": "de", "label": "德语 (de)", "label_en": "German (de)"},
    {"code": "es", "label": "西班牙语 (es)", "label_en": "Spanish (es)"},
    {"code": "ru", "label": "俄语 (ru)", "label_en": "Russian (ru)"},
    {"code": "ar", "label": "阿拉伯语 (ar)", "label_en": "Arabic (ar)"},
    {"code": "hi", "label": "印地语 (hi)", "label_en": "Hindi (hi)"},
    {"code": "pt", "label": "葡萄牙语 (pt)", "label_en": "Portuguese (pt)"},
    {"code": "other", "label": "其他语言", "label_en": "Other"},
)


@dataclass(frozen=True)
class ModelInfo:
    name: str
    size_mb: int  # 约数,用于显示和估算进度
    slow_on_cpu: bool = False
    family: str = "whisper"
    recommended: bool = False
    summary: str = ""
    languages: str = ""
    min_ram_gb: int = 2
    recommended_vram_gb: int = 0
    gpu_recommended: bool = False
    requirements: str = ""
    runtime: str = "whisper"
    supported_languages: frozenset[str] | None = None


CATALOG = (
    ModelInfo(
        SENSEVOICE,
        229,
        family="sensevoice",
        recommended=True,
        summary="项目当前推荐：CPU 推理极快，中文/粤语/英文混读效果优异",
        languages="zh / yue / en / ja / ko",
        min_ram_gb=2,
        recommended_vram_gb=0,
        gpu_recommended=False,
        requirements="CPU 即可流畅运行（建议 ≥ 4 核 CPU / 2 GB 可用内存）",
        runtime="sherpa",
        supported_languages=SENSEVOICE_LANGUAGES,
    ),
    ModelInfo(
        "small",
        465,
        family="whisper",
        recommended=True,
        summary="Whisper 推荐均衡档：多语种通用识别准确，CPU 可用",
        languages="多语种 (99+ 语言)",
        min_ram_gb=2,
        recommended_vram_gb=0,
        gpu_recommended=False,
        requirements="CPU 可用（建议 ≥ 4 核 CPU / 2 GB 可用内存）；有 CUDA GPU 时自动加速",
        runtime="whisper",
    ),
    ModelInfo(
        "base",
        145,
        family="whisper",
        summary="Whisper 轻量模型：体积小、速度较快，适合简单英文/多语",
        languages="多语种 (99+ 语言)",
        min_ram_gb=1,
        recommended_vram_gb=0,
        gpu_recommended=False,
        requirements="CPU 轻量运行（建议 ≥ 2 核 CPU / 1 GB 可用内存）",
        runtime="whisper",
    ),
    ModelInfo(
        "tiny",
        75,
        family="whisper",
        summary="Whisper 超轻量模型：最快下载与启动，精度较低",
        languages="多语种 (99+ 语言)",
        min_ram_gb=1,
        recommended_vram_gb=0,
        gpu_recommended=False,
        requirements="CPU 极轻量运行（建议 ≥ 2 核 CPU / 1 GB 可用内存）",
        runtime="whisper",
    ),
    ModelInfo(
        PARAFORMER_ZH,
        217,
        family="paraformer",
        summary="阿里 Paraformer 中文优化模型：字级时间戳准确、口语标点稳健",
        languages="zh / en",
        min_ram_gb=2,
        recommended_vram_gb=0,
        gpu_recommended=False,
        requirements="CPU 即可流畅运行（建议 ≥ 4 核 CPU / 2 GB 可用内存，基于 sherpa-onnx）",
        runtime="sherpa",
        supported_languages=frozenset({"", "auto", "zh", "en"}),
    ),
    ModelInfo(
        FUNASR_NANO,
        963,
        slow_on_cpu=True,
        family="funasr-nano",
        summary="FunASR-Nano (Qwen3-0.6B 底座)：抗噪、方言与上下文纠错更强",
        languages="zh / en / yue / ja",
        min_ram_gb=4,
        recommended_vram_gb=4,
        gpu_recommended=True,
        requirements="建议 ≥ 4 GB 显存的 CUDA GPU 或 ≥ 8 核 CPU / 4 GB 可用内存（纯 CPU 较慢）",
        runtime="sherpa",
        supported_languages=frozenset({"", "auto", "zh", "en", "yue", "ja"}),
    ),
    ModelInfo(
        FIRERED_LARGE,
        1658,
        slow_on_cpu=True,
        family="firered",
        summary="小红书开源 FireRedASR Large：中英文高精度工业级识别",
        languages="zh / en",
        min_ram_gb=6,
        recommended_vram_gb=6,
        gpu_recommended=True,
        requirements="推荐 ≥ 6 GB 显存的 CUDA GPU（纯 CPU 推理很慢，需 ≥ 6 GB 可用内存）",
        runtime="sherpa",
        supported_languages=frozenset({"", "auto", "zh", "en"}),
    ),
    ModelInfo(
        "medium",
        1530,
        slow_on_cpu=True,
        family="whisper",
        summary="Whisper 中大型模型：精度更高，但 CPU 上较慢",
        languages="多语种 (99+ 语言)",
        min_ram_gb=4,
        recommended_vram_gb=4,
        gpu_recommended=True,
        requirements="推荐 ≥ 4 GB 显存的 CUDA GPU（无 GPU 时自动回退 CPU，速度较慢）",
        runtime="whisper",
    ),
    ModelInfo(
        "large-v3-turbo",
        1620,
        slow_on_cpu=True,
        family="whisper",
        summary="Whisper 大模型加速版：高精度，推荐有较强算力时使用",
        languages="多语种 (99+ 语言)",
        min_ram_gb=6,
        recommended_vram_gb=6,
        gpu_recommended=True,
        requirements="推荐 ≥ 6 GB 显存的 CUDA GPU（无 GPU 时自动回退 CPU，速度较慢）",
        runtime="whisper",
    ),
    ModelInfo(
        "large-v3",
        3090,
        slow_on_cpu=True,
        family="whisper",
        summary="Whisper 最高精度旗舰模型：体积大、CPU 推理慢",
        languages="多语种 (99+ 语言)",
        min_ram_gb=8,
        recommended_vram_gb=8,
        gpu_recommended=True,
        requirements="推荐 ≥ 8 GB 显存的 CUDA GPU（无 GPU 时自动回退 CPU，速度很慢）",
        runtime="whisper",
    ),
)


def is_sherpa_asr(name: str) -> bool:
    return name in SHERPA_SPECS


def model_supports_language(name: str, language: str) -> bool:
    info = model_info(name)
    if info is None or info.supported_languages is None:
        return True
    return (language or "").strip().lower() in info.supported_languages


def catalog_names() -> list[str]:
    return [m.name for m in CATALOG]


def model_info(name: str) -> ModelInfo | None:
    return next((m for m in CATALOG if m.name == name), None)


def model_label(name: str) -> str:
    if not name:
        return "未选择"
    labels = {
        SENSEVOICE: "SenseVoiceSmall-int8",
        PARAFORMER_ZH: "Paraformer-zh-int8",
        FUNASR_NANO: "FunASR-Nano-int8",
        FIRERED_LARGE: "FireRedASR-Large-int8",
    }
    return labels.get(name, f"faster-whisper {name}")


def repo_id(name: str) -> str:
    if name in SHERPA_SPECS:
        return SHERPA_SPECS[name].repo
    try:
        from faster_whisper.utils import _MODELS
    except ImportError:
        return "Systran/faster-whisper-" + name

    return _MODELS.get(name, name)


def recommend_models(language: str) -> dict[str, Any]:
    """按目标识别语言返回推荐主模型、备选模型和不支持该语言的模型列表。"""
    lang = (language or "").strip().lower()
    if lang in ("", "auto", "zh", "yue", "ja", "ko"):
        primary, secondary = SENSEVOICE, "small"
    elif lang == "en":
        primary, secondary = "small", "base"
    else:
        primary, secondary = "small", "medium"
    unsupported = [m.name for m in CATALOG if not model_supports_language(m.name, lang)]
    return {
        "language": lang,
        "primary": primary,
        "secondary": secondary,
        "recommended": [primary, secondary],
        "unsupported": unsupported,
    }


def official_url(name: str) -> str:
    return f"{HF_OFFICIAL}/{repo_id(name)}"


def mirror_url(name: str) -> str:
    return f"{HF_MIRROR}/{repo_id(name)}"


def _has_model_files(path: Path, files: tuple[str, ...]) -> bool:
    try:
        return all((path / name).is_file() and (path / name).stat().st_size > 0 for name in files)
    except OSError:
        return False


def _has_sensevoice_files(path: Path) -> bool:
    return _has_model_files(path, SENSEVOICE_FILES)


def sherpa_model_dir(name: str, root: Path) -> Path | None:
    spec = SHERPA_SPECS.get(name)
    if spec is None:
        return None
    for parts in spec.legacy_dirs:
        path = root.joinpath(*parts)
        if _has_model_files(path, spec.files):
            return path
    snapshots_root = root / f"models--{spec.repo.replace('/', '--')}" / "snapshots"
    if spec.revision:
        snapshot = snapshots_root / spec.revision
        if _has_model_files(snapshot, spec.files):
            return snapshot
    if snapshots_root.is_dir():
        try:
            for candidate in sorted(snapshots_root.iterdir()):
                if candidate.is_dir() and _has_model_files(candidate, spec.files):
                    return candidate
        except OSError:
            pass
    return None


def sensevoice_dir(root: Path) -> Path | None:
    return sherpa_model_dir(SENSEVOICE, root)


def is_downloaded(name: str, root: Path) -> bool:
    if name in SHERPA_SPECS:
        return sherpa_model_dir(name, root) is not None
    try:
        from faster_whisper.utils import download_model

        download_model(name, cache_dir=str(root), local_files_only=True)
        return True
    except Exception:  # noqa: BLE001 - 本地没有时 huggingface_hub 抛出的异常类型不固定
        return False


def download(name: str, root: Path, endpoint: str = "") -> None:
    """下载到本地缓存。endpoint 为空或 auto 时按需选择最快端点并在失败时回退。"""
    import huggingface_hub
    import huggingface_hub.constants

    # 用普通 HTTP 下载,不用 xet 分块传输:实测 xet 在国内网络和镜像下大文件会卡住不动,普通 HTTP 能稳定下载。
    huggingface_hub.constants.HF_HUB_DISABLE_XET = True
    root.mkdir(parents=True, exist_ok=True)
    spec = SHERPA_SPECS.get(name)
    endpoints = resolve_hf_endpoints(endpoint)
    last_err: Exception | None = None
    for idx, ep in enumerate(endpoints):
        kwargs: dict[str, Any] = {"cache_dir": str(root), "allow_patterns": ALLOW_PATTERNS}
        if spec is not None:
            kwargs["allow_patterns"] = list(spec.files)
            if spec.revision and len(spec.revision) == 40:
                kwargs["revision"] = spec.revision
        if ep:
            kwargs["endpoint"] = ep
        try:
            path = huggingface_hub.snapshot_download(repo_id(name), **kwargs)
            if spec is not None and not _has_model_files(Path(path), spec.files):
                raise FileNotFoundError(f"{model_label(name)} 权重或词表未下载完整")
            return
        except Exception as err:  # noqa: BLE001 - 网络、镜像异常时尝试一次备用端点
            last_err = err
            if idx + 1 < len(endpoints):
                log.warning("从 %s 下载语音识别模型 %s 失败 (%s)，尝试备用地址", ep or HF_OFFICIAL, name, err)
    assert last_err is not None
    raise last_err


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
    done_bytes: int = 0  # 最近一次量到的进度;下载结束后不再遍历目录,进度就停在这里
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
        self._threads: dict[str, threading.Thread] = {}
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
            worker = threading.Thread(target=self._run, args=(name, endpoint, on_done, on_error),
                                      name=f"locket-download-{name}", daemon=True)
            self._threads[name] = worker
            worker.start()

    def wait(self, name: str) -> None:
        with self._lock:
            worker = self._threads.get(name)
        if worker:
            worker.join()

    def _run(self, name: str, endpoint: str, on_done: OnDone | None, on_error: OnDone | None) -> None:
        log.info("开始下载语音识别模型 %s", name)
        try:
            self._download(name, self.root, endpoint)
            if not self.is_downloaded(name):
                raise ValueError("下载的模型文件不完整")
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
                with self._lock:
                    self._states[name].state = "error"
                    self._states[name].error = "模型加载失败，已保留原配置"
                log.warning("模型 %s 下载后切换失败", name)

    def states(self) -> dict[str, dict[str, Any]]:
        """下载进度。状态推送每两秒调一次,所以只有下载进行中才去遍历模型目录量大小。"""
        with self._lock:
            active = any(s.state == "downloading" for s in self._states.values())
        now = folder_bytes(self.root) if active else 0
        with self._lock:
            out = {}
            for name, s in self._states.items():
                if s.state == "downloading":
                    s.done_bytes = min(max(0, now - s.start_bytes), s.total_bytes)
                done = s.total_bytes if s.state == "done" else s.done_bytes
                out[name] = {"state": s.state, "done_bytes": done, "total_bytes": s.total_bytes, "error": s.error}
            return out
