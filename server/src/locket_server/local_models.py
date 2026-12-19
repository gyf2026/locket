"""Local model preparation and explicit audio downloads."""
from __future__ import annotations

import hashlib
import threading
from pathlib import Path

import numpy as np


def local_encoder_fingerprint(directory: Path) -> str:
    """Validate local model directory layout and compute a stable fingerprint without loading weights."""
    if not directory.is_absolute():
        raise ValueError("模型目录必须为绝对路径")
    model_path = directory / "model.onnx"
    tok_path = directory / "tokenizer.json"
    if not model_path.is_file() or not tok_path.is_file():
        raise FileNotFoundError("本地模型目录缺少 model.onnx 或 tokenizer.json")
    with model_path.open("rb") as mf, tok_path.open("rb") as tf:
        sha_raw = hashlib.file_digest(mf, "sha256").hexdigest()
        sha_tok = hashlib.file_digest(tf, "sha256").hexdigest()
    return f"onnx:mean256-v1:{sha_raw}:{sha_tok}"


class LocalTextEncoder:
    """BERT-style int64 inputs, [batch, dim] or masked mean of token embeddings."""

    def __init__(self, directory: Path):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.name = local_encoder_fingerprint(directory)
        raw = (directory / "model.onnx").read_bytes()
        tokens = (directory / "tokenizer.json").read_bytes()
        self._tokenizer = Tokenizer.from_str(tokens.decode("utf-8"))
        self._tokenizer.enable_truncation(max_length=256)
        self._tokenizer.enable_padding(pad_id=self._tokenizer.token_to_id("[PAD]") or 0)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        self._session = ort.InferenceSession(raw, sess_options=opts, providers=["CPUExecutionProvider"])
        self._inputs = {item.name: item.type for item in self._session.get_inputs()}
        if ("input_ids" not in self._inputs or set(self._inputs) - {"input_ids", "attention_mask", "token_type_ids"}
                or set(self._inputs.values()) != {"tensor(int64)"}):
            raise ValueError("不支持的文本编码器输入")
        self._lock = threading.Lock()
        self.dim = self.embed(["Locket", "本地模型测试"]).shape[1]

    def embed(self, texts):
        with self._lock:
            if self._session is None or self._tokenizer is None:
                raise RuntimeError("本地文本编码器已释放")
            encoded = self._tokenizer.encode_batch(list(texts))
            data = {k: np.asarray([getattr(item, attr) for item in encoded], dtype=np.int64)
                    for k, attr in (("input_ids", "ids"), ("attention_mask", "attention_mask"),
                                    ("token_type_ids", "type_ids"))}
            result = self._session.run(None, {k: data[k] for k in self._inputs})[0]
        x = np.asarray(result, dtype=np.float32)
        if x.ndim == 3 and x.shape[:2] == data["attention_mask"].shape:
            mask = data["attention_mask"][:, :, None].astype(np.float32)
            x = (x * mask).sum(1) / np.maximum(mask.sum(1), 1)
        if (x.ndim != 2 or x.shape[0] != len(texts) or not 0 < x.shape[1] <= 65536
                or x.shape[1] != getattr(self, "dim", x.shape[1]) or not np.isfinite(x).all()):
            raise ValueError("模型输出维度或数值无效")
        norm = np.linalg.norm(x, axis=1, keepdims=True)
        if not np.isfinite(norm).all() or (norm == 0).any():
            raise ValueError("无效的文本向量")
        return x / norm

    def release(self) -> None:
        with self._lock:
            self._session = None
            self._tokenizer = None


def prepare_search(args, cfg):
    """Build an inactive index alongside the live model. Safe to interrupt and repeat."""
    import json
    import time
    from contextlib import closing
    from .context.service import ContextService
    from .embed import SemanticSearch
    from .store import Store

    with closing(Store(cfg.db_path, cfg.audio_dir)) as store:
        search = SemanticSearch(store, cfg.models_dir / "embed", True, cfg.search.min_score,
                                model_dir=str(args.directory.resolve()))
        if not search.validate():
            raise ValueError(search.status()["error"])
        context = ContextService(store, cfg.tzinfo(), embedder=search.embedder)
        while True:
            done = search.index_pending(max_batches=1)
            done += context._index_pending(limit=32, strict=True)
            if not done:
                break
            time.sleep(0.02)
        print(json.dumps({"prepared": search.embedder.name, "memories": search.status()["indexed"],
                          "config_changed": False}))
    return 0


def download_audio(cfg, kind, lock):
    from . import speaker, tts
    from .service import InvalidInput
    if kind == "tts" and (not cfg.features.narrators or cfg.tts.provider != "local"):
        raise InvalidInput("请先为需要朗读的终端开启语音讲述")
    if kind not in {"speaker", "tts"}:
        raise InvalidInput("未知模型类型")
    url = cfg.speaker.model_url if kind == "speaker" else cfg.tts.model_url
    if Path(url).is_absolute():
        raise InvalidInput("已指定本地模型，请核对文件或目录")
    if not lock.acquire(blocking=False):
        raise InvalidInput("已有语音模型正在下载")
    try:
        if kind == "speaker":
            target = speaker.model_path(cfg.models_dir, url)
            speaker.ensure_model(target, url, mirror=cfg.asr.mirror)
            seg_url = getattr(cfg.speaker, "segmentation_model_url", "")
            if seg_url and not Path(seg_url).is_absolute():
                seg_target = speaker.segmentation_model_path(cfg.models_dir, seg_url)
                try:
                    speaker.ensure_model(seg_target, seg_url, mirror=cfg.asr.mirror)
                except Exception as exc:  # noqa: BLE001 - 切分模型下载失败时仍可回退滑窗
                    import logging

                    logging.getLogger(__name__).warning("下载多人神经切分模型失败 (%s)，暂用滑窗回退", type(exc).__name__)
        else:
            target = tts.ensure_model(cfg.models_dir, url, mirror=cfg.updates.mirror)
            if not all((target / name).is_file() and (target / name).stat().st_size
                       for name in ("tokens.txt", "model.onnx", "lexicon.txt")):
                raise ValueError("TTS 模型不完整")
        return {"ok": True, "kind": kind}
    except Exception as exc:
        raise InvalidInput(f"下载失败 ({type(exc).__name__})") from exc
    finally:
        lock.release()
