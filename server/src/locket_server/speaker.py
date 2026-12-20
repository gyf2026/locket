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


def _normalize_speech_audio(samples: np.ndarray) -> np.ndarray:
    """Boost quiet real speech (e.g. far-field ESP32) without touching silence or loud clips."""
    if not len(samples):
        return samples
    peak = float(np.max(np.abs(samples)))
    cur_rms = float(np.sqrt(np.mean(samples * samples)))
    if not (MIN_ADAPTIVE_WINDOW_RMS <= cur_rms < 0.06):
        return samples
    gain = min(10.0, 0.08 / cur_rms, 0.9 / max(peak, 1e-6))
    if gain > 1.0:
        return (samples * gain).astype(np.float32)
    return samples


def _adaptive_voiced_windows(pcm: bytes) -> list[tuple[float, float, np.ndarray]]:
    windows = voiced_windows(pcm)
    if windows:
        return windows
    peak = _peak_window_rms(pcm)
    if peak >= MIN_ADAPTIVE_PEAK_RMS:
        adaptive_rms = min(MIN_WINDOW_RMS, max(MIN_ADAPTIVE_WINDOW_RMS, peak * 0.3))
        return voiced_windows(pcm, min_rms=adaptive_rms)
    return []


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


def model_path(models_dir: Path, url: str) -> Path:
    return Path(url) if Path(url).is_absolute() else Path(models_dir) / "speaker" / Path(urlparse(url).path).name


class SpeakerDiarizer(Protocol):
    @property
    def available(self) -> bool: ...

    def diarize(self, pcm: bytes) -> list[DiarizedSegment]: ...

    def release(self) -> None: ...


@dataclass(frozen=True)
class DiarizedSegment:
    start: float
    end: float
    speaker: int


@dataclass(frozen=True)
class SpeakerModelInfo:
    id: str
    filename: str
    label: str
    size_mb: int
    dim: int
    recommended: bool
    summary: str
    languages: str

    @property
    def url(self) -> str:
        return f"https://hf-mirror.com/csukuangfj/speaker-embedding-models/resolve/main/{self.filename}"


SPEAKER_MODELS: tuple[SpeakerModelInfo, ...] = (
    SpeakerModelInfo(
        id="campplus",
        filename="3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx",
        label="3D-Speaker CAM++",
        size_mb=27,
        dim=192,
        recommended=True,
        summary="默认均衡：中英通用、轻量快速，兼容已有默认声纹。",
        languages="zh / en",
    ),
    SpeakerModelInfo(
        id="eres2netv2",
        filename="3dspeaker_speech_eres2netv2_sv_zh-cn_16k-common.onnx",
        label="3D-Speaker ERes2NetV2",
        size_mb=68,
        dim=192,
        recommended=False,
        summary="中文增强：多人混杂与嘈杂环境下区分度更高。",
        languages="zh",
    ),
    SpeakerModelInfo(
        id="wespeaker-zh-resnet34",
        filename="wespeaker_zh_cnceleb_resnet34_LM.onnx",
        label="WeSpeaker ResNet34-LM (中文)",
        size_mb=25,
        dim=256,
        recommended=False,
        summary="跨设备稳健（中文）：抗噪与跨麦克风泛化能力强。",
        languages="zh",
    ),
    SpeakerModelInfo(
        id="wespeaker-en-resnet34",
        filename="wespeaker_en_voxceleb_resnet34_LM.onnx",
        label="WeSpeaker ResNet34-LM (英文/多语)",
        size_mb=25,
        dim=256,
        recommended=False,
        summary="跨设备稳健（英文/多语）：抗噪与跨麦克风泛化能力强。",
        languages="en / multi",
    ),
)

SEGMENTATION_LOCAL_NAME = "sherpa-onnx-pyannote-segmentation-3-0.onnx"
MIN_DIARIZE_S = 0.3
MIN_SEGMENT_EMBED_S = 0.25


def speaker_model_preset(model_id: str) -> SpeakerModelInfo | None:
    return next((m for m in SPEAKER_MODELS if m.id == model_id), None)


def speaker_model_id_for_url(url: str) -> str:
    clean = (url or "").strip()
    if not clean:
        return "custom"
    name = Path(clean).name if Path(clean).is_absolute() else Path(urlparse(clean).path).name
    for m in SPEAKER_MODELS:
        if m.filename == name:
            return m.id
    return "custom"


def speaker_model_name_for_url(models_dir: Path, url: str) -> str:
    if Path(url).is_absolute():
        path = Path(url)
        try:
            with path.open("rb") as stream:
                return "local:" + hashlib.file_digest(stream, "sha256").hexdigest()
        except OSError:
            return "local:missing"
    return model_path(models_dir, url).stem


def segmentation_model_path(models_dir: Path, url: str) -> Path:
    clean = (url or "").strip()
    if not clean:
        return Path("")
    if Path(clean).is_absolute():
        return Path(clean)
    name = Path(urlparse(clean).path).name
    if "pyannote-segmentation-3-0" in clean or name == "model.onnx":
        return Path(models_dir) / "speaker" / SEGMENTATION_LOCAL_NAME
    return Path(models_dir) / "speaker" / name


class SherpaEmbedder:
    """sherpa-onnx + 3D-Speaker CAM++ 中英文模型,192 维。模型在第一次使用时加载。"""

    def __init__(self, models_dir: Path, url: str, threads: int = 2, *, mirror: str = "auto") -> None:
        self.url = url
        self.local = Path(url).is_absolute()
        self.path = model_path(models_dir, url)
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
            raise EnrollError("声纹模型尚未就绪，请在收音设置中查看声纹管理")
        if self.local and self.model_name != "local:" + self._digest():
            raise EnrollError("声纹模型已变化，请重启服务并按新模型登记样本")
        cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(self.path), num_threads=self.threads)
        return sherpa_onnx.SpeakerEmbeddingExtractor(cfg)

    def _load(self) -> Any:
        return self._resource.acquire()

    def release(self) -> None:
        self._resource.release()

    def embed(self, samples: np.ndarray) -> np.ndarray:
        normalized = _normalize_speech_audio(samples)
        with self._resource.use() as extractor:
            stream = extractor.create_stream()
            stream.accept_waveform(SAMPLE_RATE, normalized)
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
    last_seen: list[int] = field(default_factory=list)
    _step: int = 0
    _next_number: int = 1

    def assign(self, vector: np.ndarray) -> int | None:
        if not np.any(vector):
            return None
        self._step += 1
        while len(self.last_seen) < len(self.centers):
            self.last_seen.append(0)
        best = 0
        best_score = -1.0
        if self.centers:
            scores = np.vstack(self.centers) @ vector
            best = int(np.argmax(scores))
            best_score = float(scores[best])
            if best_score >= CLUSTER_THRESHOLD:
                self.centers[best] = _unit(0.9 * self.centers[best] + 0.1 * vector)
                self.last_seen[best] = self._step
                return best
        if len(self.centers) >= MAX_ANONYMOUS_SPEAKERS:
            if best_score >= 0.55:
                self.centers[best] = _unit(0.9 * self.centers[best] + 0.1 * vector)
                self.last_seen[best] = self._step
                return best
            lru = min(range(len(self.centers)), key=lambda i: self.last_seen[i])
            self.centers[lru] = vector
            self.last_seen[lru] = self._step
            self.numbers[lru] = self._next_number
            self._next_number += 1
            return lru
        slot = len(self.centers)
        self.centers.append(vector)
        self.last_seen.append(self._step)
        self.numbers[slot] = self._next_number
        self._next_number += 1
        return slot

    def label(self, cluster: int) -> str:
        if cluster not in self.numbers:
            self.numbers[cluster] = self._next_number
            self._next_number += 1
        return f"speaker:{self.numbers[cluster]}"


def samples_for_source(samples: list[VoiceSample], source: str) -> list[VoiceSample]:
    # Preserve all compatible candidates for the cross-person margin check.
    return sorted(samples, key=lambda sample: (sample.source != source, bool(sample.source)))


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


class SherpaDiarizer:
    """sherpa-onnx 离线多人神经切分（pyannote-segmentation-3.0 + 声纹聚类）。"""

    def __init__(
        self,
        models_dir: Path,
        segmentation_url: str,
        embedding_url: str,
        *,
        threads: int = 2,
        cluster_threshold: float = 0.5,
    ) -> None:
        self.models_dir = Path(models_dir)
        self.seg_path = segmentation_model_path(self.models_dir, segmentation_url)
        self.emb_path = model_path(self.models_dir, embedding_url)
        self.threads = threads
        self.cluster_threshold = cluster_threshold
        self._resource: LazyResource[Any] = LazyResource(self._create_diarizer)

    @property
    def available(self) -> bool:
        try:
            return (
                bool(str(self.seg_path))
                and self.seg_path.is_file()
                and self.seg_path.stat().st_size > 0
                and self.emb_path.is_file()
                and self.emb_path.stat().st_size > 0
            )
        except OSError:
            return False

    @property
    def loaded(self) -> bool:
        return self._resource.loaded

    def _create_diarizer(self) -> Any:
        import sherpa_onnx

        seg_cfg = sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(self.seg_path)),
            num_threads=self.threads,
            provider="cpu",
        )
        emb_cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(self.emb_path),
            num_threads=self.threads,
            provider="cpu",
        )
        cluster_cfg = sherpa_onnx.FastClusteringConfig(
            num_clusters=-1,
            threshold=self.cluster_threshold,
        )
        cfg = sherpa_onnx.OfflineSpeakerDiarizationConfig(
            segmentation=seg_cfg,
            embedding=emb_cfg,
            clustering=cluster_cfg,
            min_duration_on=MIN_DIARIZE_S,
            min_duration_off=0.5,
        )
        return sherpa_onnx.OfflineSpeakerDiarization(cfg)

    def release(self) -> None:
        self._resource.release()

    def diarize(self, pcm: bytes) -> list[DiarizedSegment]:
        audio = _normalize_speech_audio(to_float32(pcm))
        if len(audio) < int(MIN_DIARIZE_S * SAMPLE_RATE):
            return []
        with self._resource.use() as diarizer:
            result = diarizer.process(audio).sort_by_start_time()
        return [
            DiarizedSegment(float(s.start), float(s.end), int(s.speaker))
            for s in result
            if float(s.end) > float(s.start)
        ]


class SpeakerLabeler:
    """优先使用神经切分做多人分离，缺少切分模型或异常时回退到固定滑窗。"""

    def __init__(
        self,
        store: Store,
        embedder: SpeakerEmbedder,
        threshold: float,
        source_thresholds: dict[str, float] | None = None,
        diarizer: SpeakerDiarizer | None = None,
    ) -> None:
        self.store = store
        self.embedder = embedder
        self.threshold = threshold
        self.source_thresholds = dict(source_thresholds or {})
        self.diarizer = diarizer

    def _threshold_for_source(self, source: str) -> float:
        source = (source or "").casefold()
        for key, value in self.source_thresholds.items():
            if key.casefold() in source:
                return value
        return self.threshold

    def _samples(self, person: str | None, source: str) -> list[VoiceSample]:
        return samples_for_source(
            [s for s in self.store.voice_samples(person) if s.model == self.embedder.model_name], source,
        )

    def voiceprints(self, source: str = "") -> np.ndarray | None:
        samples = self._samples(ME, source)
        return np.vstack([np.frombuffer(s.vector, dtype=np.float32) for s in samples]) if samples else None

    def voiceprint(self) -> np.ndarray | None:
        return self.voiceprints()

    def _label_with_diarization(
        self,
        pcm: bytes,
        transcript: Transcript,
        diarized: list[DiarizedSegment],
        samples: list[VoiceSample],
        clusters: SpeakerClusters,
        source: str,
    ) -> list[Utterance] | None:
        audio = to_float32(pcm)
        duration = len(audio) / SAMPLE_RATE
        min_len = int(MIN_SEGMENT_EMBED_S * SAMPLE_RATE)
        peak = _peak_window_rms(pcm)
        floor = (
            min(MIN_WINDOW_RMS, max(MIN_ADAPTIVE_WINDOW_RMS, peak * 0.25))
            if peak >= MIN_ADAPTIVE_PEAK_RMS
            else MIN_WINDOW_RMS
        )
        by_local: dict[int, list[np.ndarray]] = {}
        occupied: list[tuple[int, int]] = []
        for seg in diarized:
            s_idx = max(0, int(seg.start * SAMPLE_RATE))
            e_idx = min(len(audio), int(seg.end * SAMPLE_RATE))
            if e_idx - s_idx < min_len:
                continue
            # Overlapping speech is mixed audio. Exclude already occupied samples
            # from later speakers when building embeddings, while retaining the
            # original diarization intervals for word labeling below.
            parts: list[np.ndarray] = []
            cursor = s_idx
            for used_start, used_end in occupied:
                if used_end <= cursor or used_start >= e_idx:
                    continue
                if used_start > cursor:
                    parts.append(audio[cursor:min(used_start, e_idx)])
                cursor = max(cursor, used_end)
                if cursor >= e_idx:
                    break
            if cursor < e_idx:
                parts.append(audio[cursor:e_idx])
            occupied.append((s_idx, e_idx))
            valid_pieces = [piece for piece in parts if len(piece) >= min_len]
            if not valid_pieces:
                continue
            voiced_pieces = [piece for piece in valid_pieces if float(np.sqrt(np.mean(piece * piece))) >= floor]
            bucket = by_local.setdefault(seg.speaker, [])
            bucket.extend(voiced_pieces if voiced_pieces else valid_pieces)
        if not by_local:
            return None
        local_ids = list(by_local.keys())
        vectors = np.vstack([self.embedder.embed(np.concatenate(by_local[spk])[: int(20 * SAMPLE_RATE)]) for spk in local_ids])
        compat_samples = [s for s in samples if s.dim == vectors.shape[1]]
        has_me = any(sample.person == ME for sample in compat_samples)
        scores = (
            np.array([np.frombuffer(s.vector, dtype=np.float32) for s in compat_samples]) @ vectors.T
            if compat_samples else None
        )
        by_person = {
            name: scores[[i for i, s in enumerate(compat_samples) if s.person == name]].max(axis=0)
            for name in dict.fromkeys(s.person for s in compat_samples)
        } if scores is not None else {}
        local_map: dict[int, str | int | None] = {}
        for i, spk in enumerate(local_ids):
            match = (
                _match_person({name: float(values[i]) for name, values in by_person.items()}, self._threshold_for_source(source))
                if by_person else None
            )
            local_map[spk] = match if match is not None else clusters.assign(vectors[i])
        resolved = [(seg.start, seg.end, local_map[seg.speaker]) for seg in diarized if seg.speaker in local_map]
        if not resolved:
            return None
        if not transcript.words:
            unique = {identity for _, _, identity in resolved}
            if len(unique) != 1:
                return None
            category, label = _speaker_identity(next(iter(unique)), clusters, has_me)
            return [Utterance(0.0, duration, transcript.text, category, label)]

        def _pick_identity(word: Word) -> str | int | None:
            best_overlap = 0.0
            best_id: str | int | None = None
            for s_start, s_end, identity in resolved:
                overlap = min(word.end, s_end) - max(word.start, s_start)
                if overlap > best_overlap:
                    best_overlap = overlap
                    best_id = identity
            if best_overlap > 0.0:
                return best_id
            w_mid = (word.start + word.end) / 2
            nearest = min(resolved, key=lambda item: abs((item[0] + item[1]) / 2 - w_mid))
            return nearest[2]

        labeled = [(word, _pick_identity(word)) for word in transcript.words]
        return [
            Utterance(start, end, text, *_speaker_identity(identity, clusters, has_me))
            for start, end, text, identity in _group_words(labeled, set(clusters.numbers))
        ] or None

    def label(
        self, pcm: bytes, transcript: Transcript, *, source: str = "", clusters: SpeakerClusters | None = None,
    ) -> list[Utterance] | None:
        samples = self._samples(None, source)
        if not transcript.text:
            return None
        clusters = clusters if clusters is not None else SpeakerClusters()
        if clusters.model and clusters.model != self.embedder.model_name:
            clusters.centers.clear()
            clusters.numbers.clear()
        clusters.model = self.embedder.model_name
        if self.diarizer is not None and getattr(self.diarizer, "available", True):
            try:
                diarized = self.diarizer.diarize(pcm)
            except Exception as err:  # noqa: BLE001 - 回退滑窗确保转写不中断
                log.warning("神经说话人切分失败，回退滑窗 (%s)", type(err).__name__)
                diarized = []
            if diarized:
                result = self._label_with_diarization(pcm, transcript, diarized, samples, clusters, source)
                if result is not None:
                    return result
        windows = _adaptive_voiced_windows(pcm)
        if not windows:
            return None
        vectors = np.vstack([self.embedder.embed(w) for _, _, w in windows])
        samples = [s for s in samples if s.dim == vectors.shape[1]]
        scores = np.array([np.frombuffer(s.vector, dtype=np.float32) for s in samples]) @ vectors.T if samples else None
        has_me = any(sample.person == ME for sample in samples)
        by_person = {
            name: scores[[i for i, s in enumerate(samples) if s.person == name]].max(axis=0)
            for name in dict.fromkeys(s.person for s in samples)
        }
        matches = [
                _match_person({name: float(values[i]) for name, values in by_person.items()}, self._threshold_for_source(source))
            if by_person else None for i in range(len(vectors))
        ]
        identities: list[str | int | None] = []
        for index, vector in enumerate(vectors):
            match = matches[index]
            identities.append(match if match is not None else clusters.assign(vector))
        if not transcript.words:
            # Without word alignment, never assign a mixed turn to one person.
            if len(set(identities)) != 1:
                return None
            category, label = _speaker_identity(identities[0], clusters, has_me)
            return [Utterance(0.0, len(pcm) / (SAMPLE_RATE * 2), transcript.text, category, label)]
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
        return "on:diarization" if self.diarizer is not None and getattr(self.diarizer, "available", True) else "on"


def save_voiceprint(store: Store, vector: np.ndarray, model: str) -> None:
    vec = np.asarray(vector, dtype=np.float32)
    store.set_voiceprint(ME, vec.tobytes(), int(vec.shape[0]), model)


def add_voice_sample(
    store: Store, vector: np.ndarray, model: str, label: str = "", *,
    person: str = ME, source: str = "", limit: int | None = None,
) -> int | None:
    vec = np.asarray(vector, dtype=np.float32)
    return store.add_voice_sample(person, vec.tobytes(), int(vec.shape[0]), model, label, source, limit=limit)
