"""区分「我」和「他人」:用户录入声纹,每段录音按窗口与声纹比对,再按词级时间戳拆句。

声纹是生物特征数据,只存本机数据库。不保存其他人的声纹。
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

import numpy as np

from .asr import Transcript, Word
from .audio import SAMPLE_RATE, rms, to_float32
from .store import Store

log = logging.getLogger(__name__)

ME = "me"
OTHER = "other"
WINDOW_S = 1.5
HOP_S = 0.5
MIN_WINDOW_RMS = 0.008  # 与切段器的静音阈值一致
MIN_ENROLL_S = 10.0
MIN_UTTERANCE_S = 0.6


class EnrollError(ValueError):
    """声音样本不足以生成声纹。"""


class SpeakerEmbedder(Protocol):
    model_name: str

    def embed(self, samples: np.ndarray) -> np.ndarray: ...


def _unit(v: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(v))
    return v / norm if norm > 0 else v


# ---- 声纹模型 ----


def ensure_model(path: Path, url: str) -> Path:
    """模型不存在时下载。先写临时文件,完成后改名,避免中断留下半个文件。"""
    if path.is_file() and path.stat().st_size > 0:
        return path
    import httpx

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    log.info("首次使用,下载声纹模型(约 28MB)自 %s", urlparse(url).hostname)
    with httpx.stream("GET", url, follow_redirects=True, timeout=60) as resp:
        resp.raise_for_status()
        with tmp.open("wb") as f:
            for chunk in resp.iter_bytes(1 << 16):
                f.write(chunk)
    tmp.replace(path)
    return path


class SherpaEmbedder:
    """sherpa-onnx + 3D-Speaker CAM++ 中英文模型,192 维。模型在第一次使用时加载。"""

    def __init__(self, models_dir: Path, url: str, threads: int = 2) -> None:
        self.url = url
        self.path = Path(models_dir) / "speaker" / Path(urlparse(url).path).name
        self.model_name = self.path.stem
        self.threads = threads
        self._extractor: Any = None
        self._lock = threading.Lock()

    def _load(self) -> Any:
        with self._lock:
            if self._extractor is None:
                import sherpa_onnx

                ensure_model(self.path, self.url)
                cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(self.path), num_threads=self.threads)
                self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
            return self._extractor

    def embed(self, samples: np.ndarray) -> np.ndarray:
        extractor = self._load()
        stream = extractor.create_stream()
        stream.accept_waveform(SAMPLE_RATE, samples)
        stream.input_finished()
        return _unit(np.asarray(extractor.compute(stream), dtype=np.float32))


class FakeEmbedder:
    """测试用:按主频生成向量,不同频率的正弦波相当于不同的人。"""

    model_name = "fake"
    BANDS = 32
    MAX_HZ = 1000.0

    def embed(self, samples: np.ndarray) -> np.ndarray:
        spectrum = np.abs(np.fft.rfft(samples))
        freqs = np.fft.rfftfreq(len(samples), 1 / SAMPLE_RATE)
        peak = float(freqs[int(np.argmax(spectrum))])
        centers = np.linspace(0, self.MAX_HZ, self.BANDS)
        return _unit(np.exp(-(((centers - peak) / 40.0) ** 2)).astype(np.float32))


# ---- 窗口与打分 ----


@dataclass(frozen=True)
class WindowScore:
    start: float
    end: float
    score: float


def voiced_windows(pcm: bytes) -> list[tuple[float, float, np.ndarray]]:
    """1.5 秒窗口、0.5 秒步长,跳过静音窗口。不足一个窗口时整段作为一个窗口。"""
    samples = to_float32(pcm)
    total = len(samples) / SAMPLE_RATE
    if total <= WINDOW_S:
        return [(0.0, total, samples)] if rms(pcm) >= MIN_WINDOW_RMS else []
    win, hop = int(WINDOW_S * SAMPLE_RATE), int(HOP_S * SAMPLE_RATE)
    out: list[tuple[float, float, np.ndarray]] = []
    for start in range(0, len(samples) - win + 1, hop):
        chunk = samples[start : start + win]
        if float(np.sqrt(np.mean(chunk * chunk))) >= MIN_WINDOW_RMS:
            out.append((start / SAMPLE_RATE, (start + win) / SAMPLE_RATE, chunk))
    return out


def enroll(pcm: bytes, embedder: SpeakerEmbedder) -> np.ndarray:
    windows = voiced_windows(pcm)
    voiced_s = len(windows) * HOP_S + (WINDOW_S - HOP_S if windows else 0)
    if voiced_s < MIN_ENROLL_S:
        raise EnrollError(f"有效语音约 {voiced_s:.0f} 秒,至少需要 {MIN_ENROLL_S:.0f} 秒。请靠近麦克风多说一会儿。")
    return _unit(np.mean([embedder.embed(w) for _, _, w in windows], axis=0).astype(np.float32))


def score_windows(pcm: bytes, embedder: SpeakerEmbedder, voiceprint: np.ndarray) -> list[WindowScore]:
    """voiceprint 可以是一份(一维)或多份样本(二维,每行一份);多份时取最高的相似度。"""
    prints = np.atleast_2d(voiceprint)
    return [WindowScore(s, e, float(np.max(prints @ embedder.embed(w)))) for s, e, w in voiced_windows(pcm)]


# ---- 拆句 ----


@dataclass(frozen=True)
class Utterance:
    start: float
    end: float
    text: str
    speaker: str


def _score_at(t: float, scores: list[WindowScore]) -> float:
    """取中心离 t 最近的窗口。跨说话人分界的窗口得分居中,中心最近的窗口受另一人影响最小。"""
    nearest = min(scores, key=lambda w: abs((w.start + w.end) / 2 - t))
    return nearest.score


def split_by_speaker(words: tuple[Word, ...], scores: list[WindowScore], threshold: float) -> list[Utterance]:
    """每个词按中点所在窗口的平均分标注,相邻同标签合并,过短的句子并入相邻句。"""
    labeled = [(w, ME if _score_at((w.start + w.end) / 2, scores) >= threshold else OTHER) for w in words]
    runs: list[list[Any]] = []
    for word, label in labeled:
        if runs and runs[-1][0] == label:
            runs[-1][1].append(word)
        else:
            runs.append([label, [word]])
    runs = _absorb_short(runs)
    return [
        Utterance(ws[0].start, ws[-1].end, "".join(w.text for w in ws).strip(), label)
        for label, ws in runs
        if "".join(w.text for w in ws).strip()
    ]


def _merge_same(runs: list[list[Any]]) -> list[list[Any]]:
    out: list[list[Any]] = []
    for label, ws in runs:
        if out and out[-1][0] == label:
            out[-1][1] = out[-1][1] + ws
        else:
            out.append([label, ws])
    return out


def _absorb_short(runs: list[list[Any]]) -> list[list[Any]]:
    changed = True
    while changed and len(runs) > 1:
        changed = False
        for i, (_, ws) in enumerate(runs):
            if ws[-1].end - ws[0].start < MIN_UTTERANCE_S:
                target = i - 1 if i > 0 else i + 1
                lo, hi = sorted((i, target))
                merged_words = runs[lo][1] + runs[hi][1]
                runs[lo : hi + 1] = [[runs[target][0], merged_words]]
                runs = _merge_same(runs)
                changed = True
                break
    return runs


# ---- Pipeline 用的标注器 ----


class SpeakerLabeler:
    """没有声纹时返回 None,Pipeline 照常入库、不标注说话人。"""

    def __init__(self, store: Store, embedder: SpeakerEmbedder, threshold: float) -> None:
        self.store = store
        self.embedder = embedder
        self.threshold = threshold

    def voiceprints(self) -> np.ndarray | None:
        """当前模型生成的全部样本,每行一份;没有时返回 None。"""
        samples = self.store.voice_samples(ME)
        usable = [np.frombuffer(x.vector, dtype=np.float32, count=x.dim) for x in samples
                  if x.model == self.embedder.model_name]  # fmt: skip
        if samples and not usable:
            log.warning("声纹样本由另一个模型生成,与当前模型 %s 不一致,请重新录入", self.embedder.model_name)
        return np.vstack(usable) if usable else None

    def voiceprint(self) -> np.ndarray | None:
        return self.voiceprints()

    def label(self, pcm: bytes, transcript: Transcript) -> list[Utterance] | None:
        vp = self.voiceprint()
        if vp is None or not transcript.text:
            return None
        scores = score_windows(pcm, self.embedder, vp)
        if not scores:
            return None
        if not transcript.words:
            mean = float(np.mean([w.score for w in scores]))
            end = len(pcm) / (SAMPLE_RATE * 2)
            return [Utterance(0.0, end, transcript.text, ME if mean >= self.threshold else OTHER)]
        return split_by_speaker(transcript.words, scores, self.threshold) or None

    def describe(self) -> str:
        return "on" if self.store.get_voiceprint(ME) else "no-voiceprint"


def save_voiceprint(store: Store, vector: np.ndarray, model: str) -> None:
    vec = np.asarray(vector, dtype=np.float32)
    store.set_voiceprint(ME, vec.tobytes(), int(vec.shape[0]), model)


def add_voice_sample(store: Store, vector: np.ndarray, model: str, label: str = "") -> int:
    """增加一份「我」的样本,不影响已有样本。"""
    vec = np.asarray(vector, dtype=np.float32)
    return store.add_voice_sample(ME, vec.tobytes(), int(vec.shape[0]), model, label)
