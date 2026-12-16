"""语义检索:本地多语种向量模型、后台下载、向量索引和查询(需求 23)。

向量在本机计算,不发送到云端。几万条记忆以内,直接在内存里做矩阵乘法。
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from .asr_models import folder_bytes
from .lifecycle import LazyResource, ResourceUnavailable
from .mirrors import HF_OFFICIAL, resolve_hf_endpoints
from .foundation_schema import DEFAULT_TEXT_MODEL
from .store import Store

log = logging.getLogger(__name__)

MODEL_NAME = DEFAULT_TEXT_MODEL
MODEL_REPO = "Qdrant/paraphrase-multilingual-MiniLM-L12-v2-onnx-Q"
MODEL_SIZE_BYTES = 230 * 1024 * 1024  # 约数,用于估算下载进度
BATCH = 32
MAX_BATCHES_PER_RUN = 20
QUERY_TOP = 50


class Embedder(Protocol):
    name: str

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        """每行一个 L2 归一化的向量。"""
        ...


def checked_vectors(values, count):
    vectors = np.asarray(values, dtype=np.float32)
    if (vectors.ndim != 2 or vectors.shape[0] != count or not 0 < vectors.shape[1] <= 65536
            or not np.isfinite(vectors).all() or not np.any(vectors, axis=1).all()):
        raise ValueError("编码器输出无效")
    return vectors


def _normalize(m: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    return (m / np.where(norms == 0, 1, norms)).astype(np.float32)


class FastEmbedder:
    """fastembed(onnxruntime)。只从本地缓存加载,不联网;第一次用时加载。"""

    name = MODEL_NAME

    def __init__(self, root: Path) -> None:
        self.root = root
        self._resource: LazyResource[Any] = LazyResource(self._create_model)

    def _create_model(self) -> Any:
        from fastembed import TextEmbedding

        return TextEmbedding(MODEL_NAME, cache_dir=str(self.root), local_files_only=True, threads=1)

    @property
    def loaded(self) -> bool:
        return self._resource.loaded

    @property
    def _model(self) -> Any:
        return self._resource.current

    def release(self) -> None:
        self._resource.release()

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        with self._resource.use() as model:
            vectors = list(model.embed(list(texts)))
        return _normalize(np.array(vectors, dtype=np.float32))


def model_dir(root: Path) -> Path:
    return root / ("models--" + MODEL_REPO.replace("/", "--"))


def is_present(root: Path) -> bool:
    folder = model_dir(root)
    return (folder / "files_metadata.json").is_file() and any(folder.glob("snapshots/*/model_optimized.onnx"))


def download(root: Path, endpoint: str = "") -> None:
    """用 fastembed 自己的下载,保证它能离线加载。endpoint 为空或 auto 时按需选择最快端点并回退。"""
    import huggingface_hub.constants as hf
    from fastembed import TextEmbedding

    hf.HF_HUB_DISABLE_XET = True  # 和语音识别模型一样,不用 xet 分块传输(国内网络下会卡住)
    old = hf.ENDPOINT
    endpoints = resolve_hf_endpoints(endpoint)
    last_err: Exception | None = None
    try:
        root.mkdir(parents=True, exist_ok=True)
        for idx, ep in enumerate(endpoints):
            hf.ENDPOINT = ep or HF_OFFICIAL
            try:
                TextEmbedding(MODEL_NAME, cache_dir=str(root))
                return
            except Exception as err:  # noqa: BLE001 - 网络、镜像异常时尝试一次备用端点
                last_err = err
                if idx + 1 < len(endpoints):
                    log.warning("从 %s 下载语义检索模型失败 (%s)，尝试备用地址", ep or HF_OFFICIAL, err)
        assert last_err is not None
        raise last_err
    finally:
        hf.ENDPOINT = old


Downloader = Callable[[Path, str], None]
Presence = Callable[[Path], bool]


class _LocalLoadError(RuntimeError):
    """Sentinel for lazy local ONNX encoder load failure."""


class _LocalLazyEmbedder:
    """Lightweight proxy exposing stable local fingerprint without loading ONNX weights."""

    def __init__(self, owner: SemanticSearch) -> None:
        self._owner = owner

    @property
    def name(self) -> str:
        return self._owner._local_name

    @property
    def _model(self) -> Any:
        return self._owner._resource.current

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        with self._owner._resource.use() as encoder:
            return encoder.embed(texts)


class SemanticSearch:
    def __init__(
        self,
        store: Store,
        root: Path,
        enabled: bool,
        min_score: float,
        embedder: Embedder | None = None,
        downloader: Downloader | None = None,
        presence: Presence | None = None,
        model_dir: str = "",
    ) -> None:
        self.store = store
        self.root = root
        self.enabled = enabled
        self.min_score = min_score
        self._download = downloader or download
        self._lock = threading.RLock()
        self._indexing = threading.Lock()
        self._cache: tuple[tuple[int, int], np.ndarray, np.ndarray] | None = None
        self._thread: threading.Thread | None = None
        self._download_error = ""
        self._start_bytes = 0
        self._local = model_dir
        self._local_ready = False
        self._local_name = "local"
        self._injected = embedder
        self._fast: FastEmbedder | None = None
        self._local_proxy: _LocalLazyEmbedder | None = None
        if model_dir:
            self._refresh_local_meta()
            self._resource: LazyResource[Any] = LazyResource(self._load_local_encoder, enabled=enabled)
            self._local_proxy = _LocalLazyEmbedder(self)
            self._present = lambda _: self._local_ready and not self._download_error
        else:
            if presence is not None:
                self._present = presence
            else:
                from importlib.util import find_spec
                self._present = lambda root: find_spec("fastembed") is not None and is_present(root)
            if embedder is not None:
                self._resource = LazyResource(lambda: embedder, enabled=enabled)
            else:
                self._fast = FastEmbedder(root)
                self._resource = self._fast._resource
                self._resource.configure(self._fast._create_model, enabled=enabled)

    @property
    def embedder(self) -> Embedder:
        if self._local_proxy is not None:
            return self._local_proxy
        if self._injected is not None:
            return self._injected
        assert self._fast is not None
        return self._fast

    @embedder.setter
    def embedder(self, value: Embedder) -> None:
        with self._lock:
            self._injected = value
            self._local_proxy = None
            self._cache = None
            self._resource.configure(lambda: value, enabled=self.enabled)

    @property
    def loaded(self) -> bool:
        return self._resource.loaded

    def _resource_factory(self) -> Callable[[], Any]:
        if self._local:
            return self._load_local_encoder
        if self._injected is not None:
            injected = self._injected
            return lambda: injected
        assert self._fast is not None
        return self._fast._create_model

    def _refresh_local_meta(self) -> None:
        from .local_models import local_encoder_fingerprint

        try:
            fp = local_encoder_fingerprint(Path(self._local).expanduser())
        except Exception as exc:
            self._download_error = f"本地模型无法加载 ({type(exc).__name__})，请检查模型目录和格式"
            self._local_ready = False
            self._local_name = "local"
            return
        self._local_name = fp
        self._local_ready = True
        self._download_error = ""

    def _load_local_encoder(self) -> Any:
        from .local_models import LocalTextEncoder

        try:
            candidate = LocalTextEncoder(Path(self._local).expanduser())
        except Exception as exc:
            with self._lock:
                self._download_error = f"本地模型无法加载 ({type(exc).__name__})，请检查模型目录和格式"
                self._local_ready = False
            raise _LocalLoadError(self._download_error) from exc
        with self._lock:
            self._download_error = ""
            self._local_ready = True
            self._local_name = candidate.name
            self._cache = None
        return candidate

    def configure(self, enabled: bool, min_score: float) -> None:
        with self._lock:
            was_enabled = self.enabled
            self.enabled, self.min_score = enabled, min_score
            if not enabled:
                self._cache = None
                self._resource.configure(self._resource_factory(), enabled=False)
                return
            if self._local:
                prev_name = self._local_name
                self._refresh_local_meta()
                if self._local_name != prev_name or not was_enabled:
                    self._cache = None
                    self._resource.configure(self._load_local_encoder, enabled=True)
            elif not was_enabled:
                self._resource.configure(self._resource_factory(), enabled=True)

    def release(self) -> None:
        with self._lock:
            self._cache = None
            self._resource.release()

    def validate(self) -> bool:
        with self._lock:
            if not self.ready():
                return False
        try:
            with self._resource.use():
                return True
        except (_LocalLoadError, ResourceUnavailable):
            return False

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        if not self.ready():
            raise RuntimeError("语义检索未就绪")
        if self._injected is not None and self._local_proxy is None:
            with self._resource.use() as encoder:
                return checked_vectors(encoder.embed(texts), len(texts))
        return checked_vectors(self.embedder.embed(texts), len(texts))

    def ready(self) -> bool:
        return self.enabled and self._present(self.root)

    # ---- 下载 ----

    def downloading(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start_download(self, endpoint: str) -> None:
        if self._local or self.downloading() or self._present(self.root):
            return
        self._download_error = ""
        self._start_bytes = folder_bytes(self.root)
        self._thread = threading.Thread(target=self._run_download, args=(endpoint,), name="locket-embed-download",
                                        daemon=True)  # fmt: skip
        self._thread.start()

    def wait_download(self, timeout: float) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def _run_download(self, endpoint: str) -> None:
        log.info("开始下载语义检索模型")
        try:
            self._download(self.root, endpoint)
        except Exception as err:  # noqa: BLE001 - 网络、磁盘、镜像的错误都显示给用户
            self._download_error = f"{type(err).__name__}: {err}"[:300]
            log.warning("下载语义检索模型失败: %s", type(err).__name__)
            return
        log.info("语义检索模型下载完成")

    # ---- 索引与查询 ----

    def index_pending(self, max_batches: int = MAX_BATCHES_PER_RUN) -> int:
        """给还没有向量(或向量来自别的模型)的记忆补向量。返回这次补了几条。"""
        with self._lock:
            if not self.ready():
                return 0
            encoder = self.embedder
        if not self._indexing.acquire(blocking=False):
            return 0
        try:
            return self._index_batches(encoder, max_batches)
        finally:
            self._indexing.release()

    def _index_batches(self, encoder: Embedder, max_batches: int) -> int:
        done = 0
        for _ in range(max_batches):
            if encoder is not self.embedder or not self.enabled:
                break
            model_name = encoder.name
            rows = self.store.vector_pending(model_name, BATCH)
            if not rows:
                break
            texts = [text for _, text in rows]
            try:
                gen = self._resource.generation
                if self._local:
                    with self._resource.use() as local_enc:
                        vectors = checked_vectors(local_enc.embed(texts), len(rows))
                elif self._fast is not None:
                    vectors = checked_vectors(self._fast.embed(texts), len(rows))
                else:
                    with self._resource.use() as active_enc:
                        vectors = checked_vectors(active_enc.embed(texts), len(rows))
            except (_LocalLoadError, ResourceUnavailable):
                break
            if self._resource.generation != gen or encoder is not self.embedder or not self.enabled:
                break
            self.store.put_vectors(
                model_name, [(mid, v.tobytes()) for (mid, _), v in zip(rows, vectors)], expected=dict(rows),
            )
            done += len(rows)
        return done

    def query(self, text: str, limit: int | None = QUERY_TOP, *, allowed: set[int] | None = None) -> list[tuple[int, float]]:
        """相似度不低于阈值的记忆 id 和分数,从高到低。未就绪时返回空列表。"""
        with self._lock:
            if not self.ready() or not text.strip():
                return []
            encoder = self.embedder
            if allowed is not None and not allowed:
                return []
            ids, matrix = self._vectors()
        if not self._local and len(ids) == 0:
            return []
        if allowed is not None and len(ids):
            mask = np.isin(ids, np.fromiter(allowed, dtype=np.int64))
            if not mask.all():
                ids, matrix = ids[mask], matrix[mask]
        if not self._local and len(ids) == 0:
            return []
        try:
            gen = self._resource.generation
            if self._local:
                with self._resource.use() as local_enc:
                    if len(ids) == 0:
                        return []
                    vec = checked_vectors(local_enc.embed([text]), 1)[0]
            elif self._fast is not None:
                vec = checked_vectors(self._fast.embed([text]), 1)[0]
            else:
                with self._resource.use() as active_enc:
                    vec = checked_vectors(active_enc.embed([text]), 1)[0]
        except (_LocalLoadError, ResourceUnavailable):
            return []
        if self._resource.generation != gen or encoder is not self.embedder or not self.enabled:
            return []
        scores = matrix @ vec
        order = np.argsort(-scores, kind="stable")[:limit]
        return [(int(ids[i]), float(scores[i])) for i in order if scores[i] >= self.min_score]

    def _vectors(self) -> tuple[np.ndarray, np.ndarray]:
        signature = self.store.vector_signature(self.embedder.name)
        with self._lock:
            if self._cache is None or self._cache[0] != signature:
                rows = self.store.load_vectors(self.embedder.name)
                ids = np.array([mid for mid, _ in rows], dtype=np.int64)
                matrix = np.stack([np.frombuffer(b, dtype=np.float32) for _, b in rows]) if rows else np.zeros((0, 1))
                self._cache = (signature, ids, matrix)
            return self._cache[1], self._cache[2]

    # ---- 状态 ----

    def status(self) -> dict[str, Any]:
        indexed, total = self.store.vector_counts(self.embedder.name)
        out: dict[str, Any] = {"enabled": self.enabled, "model": "local" if self._local and not self.ready() else self.embedder.name, "indexed": indexed, "total": total}
        if self._local:
            out["custom"] = True
        if not self.enabled:
            out["state"] = "off"
        elif self.downloading():
            done = max(0, folder_bytes(self.root) - self._start_bytes)
            out |= {"state": "downloading", "done_bytes": min(done, MODEL_SIZE_BYTES), "total_bytes": MODEL_SIZE_BYTES}
        elif self._present(self.root):
            out["state"] = "ready"
        elif self._download_error:
            out |= {"state": "error", "error": self._download_error}
        else:
            out |= {"state": "missing", "total_bytes": MODEL_SIZE_BYTES}
        return out
