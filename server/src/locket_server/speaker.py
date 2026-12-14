"""在本机匹配已录入的声纹，按时间戳拆句并为未录入的说话人编号。"""

from __future__ import annotations

import hashlib
import logging
import threading
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

import numpy as np

from .asr import Transcript, Word
from .audio import SAMPLE_RATE, rms, to_float32
from .lifecycle import LazyResource
from .store import Store, VoiceSample

log = logging.getLogger(__name__)

ME = "me"
OTHER = "other"
WINDOW_S = 1.5
HOP_S = 0.5
MIN_WINDOW_RMS = 0.008  # 与切段器的静音阈值一致
MIN_ADAPTIVE_PEAK_RMS = 0.0015  # 偏小声录音（如 ESP32 远场）自适应降噪下限，纯静音仍会被过滤
MIN_ADAPTIVE_WINDOW_RMS = 0.001
MIN_ENROLL_S = 8.0
MIN_UTTERANCE_S = 0.6
CLUSTER_THRESHOLD = 0.66
MAX_ANONYMOUS_SPEAKERS = 12


class EnrollError(ValueError):
    """声音样本不足以生成声纹。"""


class SpeakerEmbedder(Protocol):
    model_name: str

    def embed(self, samples: np.ndarray) -> np.ndarray: ...


def _unit(v: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(v))
    return v / norm if norm > 0 else v


# ---- 声纹模型 ----


def ensure_model(path: Path, url: str, *, mirror: str = "auto") -> Path:
    """模型不存在时下载。先写临时文件,完成后改名,避免中断留下半个文件。"""
    if path.is_file() and path.stat().st_size > 0:
        return path
    import httpx

    from .mirrors import resolve_hf_endpoints, rewrite_hf_url

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    candidates: list[str] = []
    for ep in resolve_hf_endpoints(mirror):
        candidate = rewrite_hf_url(url, ep)
        if candidate not in candidates:
            candidates.append(candidate)
    if not candidates:
        candidates = [url]

    last_err: Exception | None = None
    for idx, candidate in enumerate(candidates):
        log.info("首次使用,下载声纹模型(约 28MB)自 %s", urlparse(candidate).hostname)
        try:
            with httpx.stream("GET", candidate, follow_redirects=True, timeout=60) as resp:
                resp.raise_for_status()
                with tmp.open("wb") as f:
                    for chunk in resp.iter_bytes(1 << 16):
                        f.write(chunk)
            if not tmp.stat().st_size:
                raise ValueError("模型下载为空")
            tmp.replace(path)
            return path
        except Exception as err:  # noqa: BLE001 - 网络、镜像异常时尝试一次备用端点
            last_err = err
            tmp.unlink(missing_ok=True)
            if idx + 1 < len(candidates):
                log.warning("从 %s 下载声纹模型失败 (%s)，尝试备用地址", urlparse(candidate).hostname, err)
    assert last_err is not None
    raise last_err


class SherpaEmbedder:
    """sherpa-onnx + 3D-Speaker CAM++ 中英文模型,192 维。模型在第一次使用时加载。"""

    def __init__(self, models_dir: Path, url: str, threads: int = 2, *, mirror: str = "auto") -> None:
        self.url = url
        self.local = Path(url).is_absolute()
        self.path = Path(url) if self.local else Path(models_dir) / "speaker" / Path(urlparse(url).path).name
        self.model_name = self.path.stem
        if self.local:
            try:
                self.model_name = "local:" + self._digest()
            except OSError:
                self.model_name = "local:missing"
        self.threads = threads
        self.mirror = mirror
        self._resource: LazyResource[Any] = LazyResource(self._create_extractor)

    def _digest(self) -> str:
        with self.path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    @property
    def loaded(self) -> bool:
        return self._resource.loaded

    @property
    def _extractor(self) -> Any:
        return self._resource.current

    def _create_extractor(self) -> Any:
        import sherpa_onnx

        if not self.path.is_file():
            raise EnrollError("请先在模型与处理页面下载声纹模型，或指定本地模型文件")
        if self.local and self.model_name != "local:" + self._digest():
            raise EnrollError("声纹模型已变化，请重启服务并按新模型登记样本")
        cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(self.path), num_threads=self.threads)
        return sherpa_onnx.SpeakerEmbeddingExtractor(cfg)

    def _load(self) -> Any:
        return self._resource.acquire()

    def release(self) -> None:
        self._resource.release()

    def embed(self, samples: np.ndarray) -> np.ndarray:
        with self._resource.use() as extractor:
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


def voiced_windows(pcm: bytes, *, min_rms: float = MIN_WINDOW_RMS) -> list[tuple[float, float, np.ndarray]]:
    """1.5 秒窗口、0.5 秒步长,跳过静音窗口。不足一个窗口时整段作为一个窗口。"""
    samples = to_float32(pcm)
    total = len(samples) / SAMPLE_RATE
    if total <= WINDOW_S:
        return [(0.0, total, samples)] if rms(pcm) >= min_rms else []
    win, hop = int(WINDOW_S * SAMPLE_RATE), int(HOP_S * SAMPLE_RATE)
    out: list[tuple[float, float, np.ndarray]] = []
    for start in range(0, len(samples) - win + 1, hop):
        chunk = samples[start : start + win]
        if float(np.sqrt(np.mean(chunk * chunk))) >= min_rms:
            out.append((start / SAMPLE_RATE, (start + win) / SAMPLE_RATE, chunk))
    return out


def _peak_window_rms(pcm: bytes) -> float:
    samples = to_float32(pcm)
    total = len(samples) / SAMPLE_RATE
    if total <= WINDOW_S:
        return rms(pcm)
    win, hop = int(WINDOW_S * SAMPLE_RATE), int(HOP_S * SAMPLE_RATE)
    peak = 0.0
    for start in range(0, len(samples) - win + 1, hop):
        chunk = samples[start : start + win]
        val = float(np.sqrt(np.mean(chunk * chunk)))
        if val > peak:
            peak = val
    return peak


def enroll(pcm: bytes, embedder: SpeakerEmbedder, *, min_seconds: float = MIN_ENROLL_S) -> np.ndarray:
    windows = voiced_windows(pcm)
    voiced_s = len(windows) * HOP_S + (WINDOW_S - HOP_S if windows else 0)
    if voiced_s < min_seconds and len(pcm) / (SAMPLE_RATE * 2) >= min_seconds:
        peak = _peak_window_rms(pcm)
        if peak >= MIN_ADAPTIVE_PEAK_RMS:
            adaptive_rms = min(MIN_WINDOW_RMS, max(MIN_ADAPTIVE_WINDOW_RMS, peak * 0.3))
            windows = voiced_windows(pcm, min_rms=adaptive_rms)
            voiced_s = len(windows) * HOP_S + (WINDOW_S - HOP_S if windows else 0)
    if voiced_s < min_seconds:
        raise EnrollError(
            f"有效语音约 {voiced_s:.1f} 秒,至少需要 {min_seconds:g} 秒。请靠近麦克风多说一会儿。"
        )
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
    speaker: str | None
    speaker_label: str | None = None


def _score_at(t: float, scores: list[WindowScore]) -> float:
    """取中心离 t 最近的窗口。跨说话人分界的窗口得分居中,中心最近的窗口受另一人影响最小。"""
    nearest = min(scores, key=lambda w: abs((w.start + w.end) / 2 - t))
    return nearest.score


def split_by_speaker(words: tuple[Word, ...], scores: list[WindowScore], threshold: float) -> list[Utterance]:
    """每个词按中点所在窗口的平均分标注,相邻同标签合并,过短的句子并入相邻句。"""
    labeled = [(w, ME if _score_at((w.start + w.end) / 2, scores) >= threshold else OTHER) for w in words]
    return [Utterance(start, end, text, label) for start, end, text, label in _group_words(labeled)]


def _group_words(
    labeled: list[tuple[Word, Any]], established: set[int] | None = None,
) -> list[tuple[float, float, str, Any]]:
    runs: list[list[Any]] = []
    for word, label in labeled:
        if runs and runs[-1][0] == label:
            runs[-1][1].append(word)
        else:
            runs.append([label, [word]])
    if established is None:
        runs = _absorb_short(runs)
    else:
        runs = _absorb_transient_clusters(runs, established)
    return [
        (ws[0].start, ws[-1].end, "".join(w.text for w in ws).strip(), label)
        for label, ws in runs
        if "".join(w.text for w in ws).strip()
    ]


def _absorb_transient_clusters(runs: list[list[Any]], established: set[int]) -> list[list[Any]]:
    # 混入上一位说话人或停顿的短窗口可能形成孤立的新簇。保留已有或反复出现的声音。
    counts = Counter(label for label, _ in runs)
    for i, (label, words) in enumerate(runs):
        if not isinstance(label, int) or label in established or counts[label] > 1:
            continue
        if words[-1].end - words[0].start >= WINDOW_S or len(runs) == 1:
            continue
        neighbors = []
        if i:
            neighbors.append((words[0].start - runs[i - 1][1][-1].end, i - 1))
        if i + 1 < len(runs):
            neighbors.append((runs[i + 1][1][0].start - words[-1].end, i + 1))
        neighbor = runs[min(neighbors)[1]][0]
        if isinstance(neighbor, int):
            runs[i][0] = neighbor
    return _merge_same(runs)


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


@dataclass
class SpeakerClusters:
    """一段连续录音中的临时说话人，音色向量不入库。"""

    centers: list[np.ndarray] = field(default_factory=list)
    numbers: dict[int, int] = field(default_factory=dict)
    model: str = ""

    def assign(self, vector: np.ndarray) -> int | None:
        if self.centers:
            scores = np.vstack(self.centers) @ vector
            best = int(np.argmax(scores))
            if scores[best] >= CLUSTER_THRESHOLD:
                self.centers[best] = _unit(0.9 * self.centers[best] + 0.1 * vector)
                return best
        if len(self.centers) >= MAX_ANONYMOUS_SPEAKERS or not np.any(vector):
            return None
        self.centers.append(vector)
        return len(self.centers) - 1

    def label(self, cluster: int) -> str:
        return f"speaker:{self.numbers.setdefault(cluster, len(self.numbers) + 1)}"


def samples_for_source(samples: list[VoiceSample], source: str) -> list[VoiceSample]:
    # 每人优先使用同来源的样本，也可匹配只录了通用样本的人。
    scoped = {sample.person for sample in samples if source and sample.source == source}
    return [s for s in samples if s.source == (source if s.person in scoped else "")]


def _speaker_identity(identity: str | int | None, clusters: SpeakerClusters, has_me: bool) -> tuple[str | None, str | None]:
    if isinstance(identity, int):
        return OTHER if has_me else None, clusters.label(identity)
    if identity == ME:
        return ME, None
    if identity is not None:
        return OTHER, f"person:{identity}"
    return OTHER if has_me else None, None


def _match_person(scores: dict[str, float], threshold: float) -> str | None:
    # Compare people, not individual samples. Near ties cannot resolve identity.
    best = max(scores, key=scores.__getitem__)
    if scores[best] < threshold or any(
        scores[best] - score < 0.04 for name, score in scores.items() if name != best
    ):
        return None
    return best


class SpeakerLabeler:
    """有时间戳时同时标注已知和匿名说话人。"""

    def __init__(self, store: Store, embedder: SpeakerEmbedder, threshold: float) -> None:
        self.store = store
        self.embedder = embedder
        self.threshold = threshold

    def _samples(self, person: str | None, source: str) -> list[VoiceSample]:
        return samples_for_source(
            [s for s in self.store.voice_samples(person) if s.model == self.embedder.model_name], source,
        )

    def voiceprints(self, source: str = "") -> np.ndarray | None:
        samples = self._samples(ME, source)
        return np.vstack([np.frombuffer(s.vector, dtype=np.float32) for s in samples]) if samples else None

    def voiceprint(self) -> np.ndarray | None:
        return self.voiceprints()

    def label(
        self, pcm: bytes, transcript: Transcript, *, source: str = "", clusters: SpeakerClusters | None = None,
    ) -> list[Utterance] | None:
        samples = self._samples(None, source)
        if not transcript.text or (not samples and not transcript.words):
            return None
        windows = voiced_windows(pcm)
        if not windows:
            return None
        clusters = clusters if clusters is not None else SpeakerClusters()
        if clusters.model and clusters.model != self.embedder.model_name:
            clusters.centers.clear()
            clusters.numbers.clear()
        clusters.model = self.embedder.model_name
        vectors = np.vstack([self.embedder.embed(w) for _, _, w in windows])
        samples = [s for s in samples if s.dim == vectors.shape[1]]
        if not samples and not transcript.words:
            return None
        scores = np.array([np.frombuffer(s.vector, dtype=np.float32) for s in samples]) @ vectors.T if samples else None
        has_me = any(sample.person == ME for sample in samples)
        by_person = {
            name: scores[[i for i, s in enumerate(samples) if s.person == name]].max(axis=0)
            for name in dict.fromkeys(s.person for s in samples)
        }
        matches = [
            _match_person({name: float(values[i]) for name, values in by_person.items()}, self.threshold)
            if by_person else None for i in range(len(vectors))
        ]
        if not transcript.words:
            # Never assign the full text to one speaker when windows identify different people.
            identity = _match_person({k: float(v.mean()) for k, v in by_person.items()}, self.threshold)
            if any(match is not None and match != identity for match in matches):
                identity = None
            category, label = _speaker_identity(identity, clusters, has_me)
            return [Utterance(0.0, len(pcm) / (SAMPLE_RATE * 2), transcript.text, category, label)]

        identities: list[str | int | None] = []
        for index, vector in enumerate(vectors):
            match = matches[index]
            identities.append(match if match is not None else clusters.assign(vector))
        centers = np.array([(start + end) / 2 for start, end, _ in windows])
        labeled = [
            (word, identities[int(np.argmin(np.abs(centers - (word.start + word.end) / 2)))])
            for word in transcript.words
        ]
        return [
            Utterance(start, end, text, *_speaker_identity(identity, clusters, has_me))
            for start, end, text, identity in _group_words(labeled, set(clusters.numbers))
        ] or None

    def describe(self) -> str:
        return "on"


def save_voiceprint(store: Store, vector: np.ndarray, model: str) -> None:
    vec = np.asarray(vector, dtype=np.float32)
    store.set_voiceprint(ME, vec.tobytes(), int(vec.shape[0]), model)


def add_voice_sample(
    store: Store, vector: np.ndarray, model: str, label: str = "", *,
    person: str = ME, source: str = "", limit: int | None = None,
) -> int | None:
    vec = np.asarray(vector, dtype=np.float32)
    return store.add_voice_sample(person, vec.tobytes(), int(vec.shape[0]), model, label, source, limit=limit)
