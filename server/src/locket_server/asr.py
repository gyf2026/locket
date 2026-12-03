"""语音识别接口与实现。

只有 CloudASR 会发出网络请求。LocalWhisperASR 唯一的联网动作是首次下载模型。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .audio import SAMPLE_RATE, to_float32, wav_bytes
from .config import Config, Endpoint, check_consent

log = logging.getLogger(__name__)

# 云端接口有时返回语言全名,统一成 ISO 639-1 代码
LANGUAGE_NAMES = {
    "chinese": "zh", "mandarin": "zh", "cantonese": "yue", "english": "en", "japanese": "ja",
    "korean": "ko", "french": "fr", "german": "de", "spanish": "es", "russian": "ru",
    "portuguese": "pt", "italian": "it", "arabic": "ar", "hindi": "hi", "turkish": "tr",
    "vietnamese": "vi", "thai": "th", "indonesian": "id", "dutch": "nl", "polish": "pl",
}  # fmt: skip

CJK = re.compile(r"[\u4e00-\u9fff]")
ZH_PROMPT = "以下是普通话的句子,使用简体中文。"


@dataclass(frozen=True)
class Word:
    """词级时间戳,相对这段录音开头,单位秒。"""

    start: float
    end: float
    text: str


@dataclass(frozen=True)
class Transcript:
    text: str
    language: str | None
    words: tuple[Word, ...] = ()


class ASR(Protocol):
    def transcribe(self, pcm: bytes, sample_rate: int) -> Transcript: ...

    def describe(self) -> str: ...


def normalize_language(lang: str | None) -> str | None:
    if not lang:
        return None
    return LANGUAGE_NAMES.get(lang.lower(), lang.lower())


# Whisper 在静音或噪声上常见的幻觉输出
HALLUCINATIONS = (
    "thank you for watching", "thanks for watching", "please subscribe", "subtitles by",
    "字幕由", "请不吝点赞", "订阅我的频道", "感谢观看", "明镜与点点栏目",
)  # fmt: skip


def clean_transcript(text: str) -> str:
    lowered = text.lower()
    if any(h in lowered for h in HALLUCINATIONS):
        return ""
    return text


def _looks_like_no_speech(segment: Any) -> bool:
    """Whisper 自己的判定规则:无语音概率高且置信度低。"""
    return getattr(segment, "no_speech_prob", 0.0) > 0.6 and getattr(segment, "avg_logprob", 0.0) < -1.0


def _require_rate(sample_rate: int) -> None:
    if sample_rate != SAMPLE_RATE:
        raise ValueError(f"只支持 {SAMPLE_RATE}Hz 的 PCM,收到 {sample_rate}Hz")


@dataclass
class FakeASR:
    """测试用。按顺序返回预设文本;用完后返回空文本。"""

    script: Iterable[str] = ()
    fail: bool = False
    calls: list[int] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._iter = iter(self.script)

    def transcribe(self, pcm: bytes, sample_rate: int) -> Transcript:
        self.calls.append(len(pcm))
        if self.fail:
            raise RuntimeError("FakeASR 故意失败")
        text = next(self._iter, "")
        return Transcript(text, "zh" if CJK.search(text) else "en")

    def describe(self) -> str:
        return "fake"


ModelLoader = Callable[[str, Path], Any]


def _load_whisper(name: str, root: Path, mirror: str = "") -> Any:
    from faster_whisper import WhisperModel  # 延迟导入,启动更快

    from .asr_models import download, is_downloaded

    root.mkdir(parents=True, exist_ok=True)
    if not is_downloaded(name, root):
        log.info("首次使用,下载 faster-whisper 模型 %s 到 %s(下载源可在管理后台修改)", name, root)
        download(name, root, mirror)
    # 已下载时完全离线加载,不向 Hugging Face 检查更新
    return WhisperModel(name, device="cpu", compute_type="int8", download_root=str(root), local_files_only=True)


class LocalWhisperASR:
    """faster-whisper 本地识别。模型在第一次转写时才加载。"""

    def __init__(self, model: str, models_dir: Path, language: str = "", loader: ModelLoader = _load_whisper) -> None:
        self.model_name = model
        self.models_dir = Path(models_dir)
        self.language = language or None
        self._loader = loader
        self._model: Any = None

    def _ensure_model(self) -> Any:
        if self._model is None:
            self._model = self._loader(self.model_name, self.models_dir)
        return self._model

    def transcribe(self, pcm: bytes, sample_rate: int) -> Transcript:
        _require_rate(sample_rate)
        model = self._ensure_model()
        audio = to_float32(pcm)
        language = self.language or self._detect(model, audio)
        # vad_filter 使用 faster-whisper 自带的 Silero VAD(随包附带,不联网),过滤切段器放进来的持续噪声。
        # 中文加简体提示词,否则 Whisper 经常输出繁体。
        segments, info = model.transcribe(
            audio,
            language=language,
            beam_size=5,
            vad_filter=True,
            initial_prompt=ZH_PROMPT if language == "zh" else None,
            word_timestamps=True,
        )
        kept = [s for s in segments if not _looks_like_no_speech(s)]
        text = clean_transcript("".join(s.text for s in kept).strip())
        words = tuple(
            Word(float(w.start), float(w.end), str(w.word)) for s in kept for w in (getattr(s, "words", None) or [])
        )
        lang = normalize_language(getattr(info, "language", None) or language)
        return Transcript(text, lang, words if text else ())

    @staticmethod
    def _detect(model: Any, audio: Any) -> str | None:
        detect = getattr(model, "detect_language", None)
        if detect is None:
            return None
        language, _prob, _all = detect(audio, vad_filter=True)
        return str(language) if language else None

    def describe(self) -> str:
        return f"local:faster-whisper-{self.model_name}"


class CloudASR:
    """OpenAI 兼容的 /audio/transcriptions 接口。"""

    def __init__(self, endpoint: Endpoint, client: Any = None, timeout_s: float = 60.0) -> None:
        import httpx

        self.endpoint = endpoint
        self._client = client or httpx.Client(timeout=timeout_s)

    def transcribe(self, pcm: bytes, sample_rate: int) -> Transcript:
        _require_rate(sample_rate)
        headers = {}
        key = self.endpoint.api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        resp = self._client.post(
            self.endpoint.base_url.rstrip("/") + "/audio/transcriptions",
            headers=headers,
            files={"file": ("segment.wav", wav_bytes(pcm, sample_rate), "audio/wav")},
            data={"model": self.endpoint.model, "response_format": "verbose_json"},
        )
        resp.raise_for_status()
        body = resp.json()
        return Transcript(str(body.get("text", "")).strip(), normalize_language(body.get("language")))

    def describe(self) -> str:
        scope = "local" if self.endpoint.is_local else "cloud"
        return f"{scope}:{self.endpoint.host}/{self.endpoint.model}"


def build_asr(cfg: Config) -> ASR:
    check_consent(cfg)
    if cfg.asr.provider == "cloud":
        return CloudASR(cfg.asr.cloud)
    mirror = cfg.asr.mirror
    return LocalWhisperASR(cfg.asr.model, cfg.models_dir, cfg.asr.language,
                           loader=lambda name, root: _load_whisper(name, root, mirror))  # fmt: skip
