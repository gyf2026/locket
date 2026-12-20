"""语音识别接口与实现。

本地 ASR 仅在首次下载模型时联网。CloudASR 会发送音频。
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .asr_models import (
    FIRERED_LARGE,
    FUNASR_NANO,
    PARAFORMER_ZH,
    SENSEVOICE,
    SENSEVOICE_FILES,
    is_sherpa_asr,
    model_info,
    sensevoice_dir,
    sherpa_model_dir,
)
from .hardware import detect_hardware, recommended_cpu_threads
from .audio import SAMPLE_RATE, to_float32, wav_bytes
from .config import Config, Endpoint, check_consent
from .lifecycle import LazyResource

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

    from .asr_models import is_downloaded

    if Path(name).is_absolute():
        if not all((Path(name) / part).is_file() for part in ("model.bin", "tokenizer.json", "config.json")):
            raise FileNotFoundError("本地 Whisper 模型目录不完整")
    elif not is_downloaded(name, root):
        raise FileNotFoundError("请在控制台下载语音识别模型，或指定本地 Whisper 模型目录")
    hw = detect_hardware()
    if hw.get("ctranslate2_cuda"):
        info = model_info(name)
        vram = float(hw.get("gpu_vram_gb") or 0.0)
        compute_type = "int8_float16" if (info and info.recommended_vram_gb and 0 < vram < info.recommended_vram_gb) else "float16"
        try:
            # 已下载时完全离线加载,不向 Hugging Face 检查更新
            return WhisperModel(name, device="cuda", compute_type=compute_type, download_root=str(root), local_files_only=True)
        except Exception as err:  # noqa: BLE001 - CUDA 运行时不可用或显存不足时自动回退 CPU
            log.warning("Whisper %s CUDA 加载失败 (%s)，自动回退 CPU int8", name, type(err).__name__)
    return WhisperModel(name, device="cpu", compute_type="int8", download_root=str(root), local_files_only=True)


class LocalWhisperASR:
    """faster-whisper 本地识别。模型在第一次转写时才加载。"""

    def __init__(self, model: str, models_dir: Path, language: str = "", loader: ModelLoader = _load_whisper) -> None:
        self.model_name = model
        self.models_dir = Path(models_dir)
        self.language = language or None
        self._loader = loader
        self._resource: LazyResource[Any] = LazyResource(lambda: self._loader(self.model_name, self.models_dir))

    @property
    def loaded(self) -> bool:
        return self._resource.loaded

    @property
    def _model(self) -> Any:
        return self._resource.current

    def _ensure_model(self) -> Any:
        return self._resource.acquire()

    def release(self) -> None:
        self._resource.release()

    def transcribe(self, pcm: bytes, sample_rate: int) -> Transcript:
        _require_rate(sample_rate)
        audio = to_float32(pcm)
        with self._resource.use() as model:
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
        name = "custom" if Path(self.model_name).is_absolute() else self.model_name
        return f"local:faster-whisper-{name}"


class LocalSherpaASR:
    """用 sherpa-onnx 在本地 CPU/CUDA 上转写（支持 SenseVoice、Paraformer、FunASR-Nano、FireRedASR）。"""

    def __init__(self, model_name: str, models_dir: Path, language: str = "", mirror: str = "") -> None:
        self.model_name = model_name
        self.models_dir = models_dir
        self.language = language.strip().lower() or "auto"
        self.mirror = mirror
        self.active_device: str = "cpu"
        self._resource: LazyResource[Any] = LazyResource(self._create_model)

    @property
    def loaded(self) -> bool:
        return self._resource.loaded

    @property
    def _model(self) -> Any:
        return self._resource.current

    def _model_path(self) -> Path | None:
        if self.model_name == SENSEVOICE:
            return sensevoice_dir(self.models_dir)
        return sherpa_model_dir(self.model_name, self.models_dir)

    def _build_recognizer(self, sherpa_onnx: Any, path: Path, provider: str, threads: int) -> Any:
        if self.model_name == SENSEVOICE:
            model, tokens = (str(path / name) for name in SENSEVOICE_FILES)
            return sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=model, tokens=tokens, num_threads=threads, provider=provider, language=self.language, use_itn=True,
            )
        if self.model_name == PARAFORMER_ZH:
            return sherpa_onnx.OfflineRecognizer.from_paraformer(
                paraformer=str(path / "model.int8.onnx"),
                tokens=str(path / "tokens.txt"),
                num_threads=threads,
                provider=provider,
            )
        if self.model_name == FUNASR_NANO:
            return sherpa_onnx.OfflineRecognizer.from_funasr_nano(
                encoder_adaptor=str(path / "encoder_adaptor.int8.onnx"),
                llm=str(path / "llm.int8.onnx"),
                embedding=str(path / "embedding.int8.onnx"),
                tokenizer=str(path / "Qwen3-0.6B"),
                num_threads=threads,
                provider=provider,
                language="" if self.language == "auto" else self.language,
                itn=True,
            )
        if self.model_name == FIRERED_LARGE:
            return sherpa_onnx.OfflineRecognizer.from_fire_red_asr(
                encoder=str(path / "encoder.int8.onnx"),
                decoder=str(path / "decoder.int8.onnx"),
                tokens=str(path / "tokens.txt"),
                num_threads=threads,
                provider=provider,
            )
        raise ValueError(f"不支持的 sherpa-onnx 识别模型: {self.model_name}")

    def _create_model(self) -> Any:
        import sherpa_onnx

        path = self._model_path()
        if path is None:
            raise FileNotFoundError(f"{self.model_name} 权重或词表未下载完整")
        hw = detect_hardware()
        threads = recommended_cpu_threads(hw)
        if hw.get("ort_cuda"):
            try:
                rec = self._build_recognizer(sherpa_onnx, path, "cuda", threads)
                self.active_device = "cuda"
                return rec
            except Exception as err:  # noqa: BLE001 - CUDA provider 失败时自动回退 CPU
                log.warning("sherpa-onnx %s CUDA 初始化失败 (%s)，自动回退 CPU", self.model_name, type(err).__name__)
        rec = self._build_recognizer(sherpa_onnx, path, "cpu", threads)
        self.active_device = "cpu"
        return rec

    def _ensure_model(self) -> Any:
        return self._resource.acquire()

    def release(self) -> None:
        self._resource.release()

    def transcribe(self, pcm: bytes, sample_rate: int) -> Transcript:
        _require_rate(sample_rate)
        from faster_whisper.vad import get_speech_timestamps

        audio = to_float32(pcm)
        # 只用 VAD 判断有没有语音，保留原始时间轴供声纹窗口对齐。
        if not len(audio) or not get_speech_timestamps(audio):
            return Transcript("", None)
        with self._resource.use() as model:
            stream = model.create_stream()
            stream.accept_waveform(sample_rate, audio)
            model.decode_stream(stream)
            result = stream.result
        text = clean_transcript(str(result.text).strip())
        raw_lang = str(getattr(result, "lang", "") or "").removeprefix("<|").removesuffix("|>")
        lang = normalize_language(raw_lang) or (("zh" if CJK.search(text) else "en") if text else None)
        tokens = list(getattr(result, "tokens", None) or ())
        timestamps = list(getattr(result, "timestamps", None) or ())
        words = self._words(text, tokens, timestamps, len(audio) / sample_rate)
        return Transcript(text, lang, words)

    @staticmethod
    def _words(text: str, tokens: list[str], starts: list[float], duration: float) -> tuple[Word, ...]:
        if not text or not tokens or len(tokens) != len(starts):
            return ()
        if any(not math.isfinite(start) for start in starts):
            return ()
        clean_tokens: list[str] = []
        clean_starts: list[float] = []
        for tok, start in zip(tokens, starts):
            if tok.startswith("<|") and tok.endswith("|>"):
                continue
            clean_tokens.append(tok.replace("▁", " "))
            clean_starts.append(start)
        if not clean_tokens:
            return ()
        times = [min(duration, max(0.0, start)) for start in clean_starts]
        if any(a > b for a, b in zip(times, times[1:])):
            return ()
        # 只提供词元起点时用下一起点估计终点，避免把后面的长停顿归到这个词。
        ends = times[1:] + [duration]
        if "".join(clean_tokens).strip() == text:
            return tuple(Word(start, min(end, start + 0.4), token) for token, start, end in zip(clean_tokens, times, ends))
        norm_tokens = re.sub(r"[\s\W_]+", "", "".join(clean_tokens)).lower()
        norm_text = re.sub(r"[\s\W_]+", "", text).lower()
        if not norm_tokens or norm_tokens != norm_text:
            return ()
        return tuple(Word(start, min(end, start + 0.4), token) for token, start, end in zip(clean_tokens, times, ends))

    def describe(self) -> str:
        return f"local:{self.model_name}"


class LocalSenseVoiceASR(LocalSherpaASR):
    """用 sherpa-onnx 在 CPU/CUDA 上转写，并保留 CAM++ 标注所需的词元时间戳。"""

    def __init__(self, models_dir: Path, language: str = "", mirror: str = "") -> None:
        super().__init__(SENSEVOICE, models_dir, language, mirror)


def _cloud_words(text: str, body: dict, duration: float) -> tuple[Word, ...]:
    """Use only complete alignments. Preserve punctuation and spacing from the transcript."""
    for field, key in (("words", "word"), ("segments", "text")):
        rows = body.get(field)
        if not isinstance(rows, list) or not rows:
            continue
        aligned: list[Word] = []
        cursor = 0
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get(key), str):
                break
            try:
                start, end = float(row["start"]), float(row["end"])
            except (KeyError, TypeError, ValueError, OverflowError):
                break
            token = row[key].strip()
            offset = text.find(token, cursor)
            if (not token or offset < 0 or re.search(r"\w", text[cursor:offset])
                    or not 0 <= start < end <= duration + 0.1 or start >= duration
                    or (aligned and start < aligned[-1].start)):
                break
            if aligned and offset > cursor:
                prev = aligned[-1]
                aligned[-1] = Word(prev.start, prev.end, prev.text + text[cursor:offset])
            aligned.append(Word(start, min(end, duration), token if cursor else text[:offset] + token))
            cursor = offset + len(token)
        else:
            if not re.search(r"\w", text[cursor:]):
                last = aligned[-1]
                aligned[-1] = Word(last.start, last.end, last.text + text[cursor:])
                return tuple(aligned)
    return ()


class CloudASR:
    """OpenAI 兼容的 /audio/transcriptions 接口。"""

    def __init__(self, endpoint: Endpoint, client: Any = None, timeout_s: float = 60.0) -> None:
        import httpx

        self.endpoint = endpoint
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout_s)

    def close(self) -> None:
        if self._owns_client:
            try:
                self._client.close()
            except Exception:
                pass

    def release(self) -> None:
        self.close()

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
        text = str(body.get("text", "")).strip()
        words = _cloud_words(text, body, len(pcm) / (sample_rate * 2))
        return Transcript(text, normalize_language(body.get("language")), words)

    def describe(self) -> str:
        scope = "local" if self.endpoint.is_local else "cloud"
        return f"{scope}:{self.endpoint.host}/{self.endpoint.model}"


class UnconfiguredASR:
    """尚未选择语音识别模型时使用，不触发任何自动下载。"""

    def transcribe(self, pcm: bytes, sample_rate: int) -> Transcript:
        _require_rate(sample_rate)
        raise RuntimeError("尚未选择语音识别模型，请在控制台「模型与处理 → 语音转写」中选择推荐的 SenseVoice 或 Whisper 模型并下载。")

    def describe(self) -> str:
        return "off"


def validate_local(candidate: ASR) -> None:
    """Open selected weights offline before replacing a working recognizer."""
    if isinstance(candidate, (LocalWhisperASR, LocalSherpaASR)):
        try:
            candidate._ensure_model()
        except Exception as exc:
            raise ValueError(f"本地模型无法加载，请检查权重和运行库 ({type(exc).__name__})") from None


def build_asr(cfg: Config) -> ASR:
    check_consent(cfg)
    if cfg.asr.provider == "cloud":
        return CloudASR(cfg.asr.cloud)
    if not cfg.asr.model:
        return UnconfiguredASR()
    if cfg.asr.model == SENSEVOICE:
        return LocalSenseVoiceASR(cfg.models_dir, cfg.asr.language, cfg.asr.mirror)
    if is_sherpa_asr(cfg.asr.model):
        return LocalSherpaASR(cfg.asr.model, cfg.models_dir, cfg.asr.language, cfg.asr.mirror)
    mirror = cfg.asr.mirror
    return LocalWhisperASR(cfg.asr.model, cfg.models_dir, cfg.asr.language,
                           loader=lambda name, root: _load_whisper(name, root, mirror))  # fmt: skip
