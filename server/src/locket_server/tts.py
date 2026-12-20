"""语音合成。默认本地 sherpa-onnx MeloTTS(中英文),可选云端 OpenAI 兼容 /audio/speech。"""

from __future__ import annotations

import logging
import re
import tarfile
import threading
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

import numpy as np

from .config import Config, Endpoint, check_consent

log = logging.getLogger(__name__)

SENTENCE_END = re.compile(r"(?<=[。!?!?;;\n])|(?<=[.?!])\s+")
MAX_SENTENCE_CHARS = 80


class TTS(Protocol):
    def synthesize(self, text: str) -> tuple[np.ndarray, int]: ...

    def describe(self) -> str: ...


def split_sentences(text: str) -> list[str]:
    """按句末标点切句,去掉 Markdown 符号;过长的句子在逗号处再切,方便边合成边播放。"""
    clean = re.sub(r"[*#`>_~]|\[(.*?)\]\(.*?\)", r"\1", text)
    out: list[str] = []
    for part in SENTENCE_END.split(clean):
        part = part.strip()
        while len(part) > MAX_SENTENCE_CHARS:
            cut = max(part.rfind(c, 0, MAX_SENTENCE_CHARS) for c in ",,、 ")
            cut = cut + 1 if cut > 10 else MAX_SENTENCE_CHARS
            out.append(part[:cut].strip())
            part = part[cut:].strip()
        if part:
            out.append(part)
    return out


class FakeTTS:
    """测试用:每个字 0.1 秒的正弦波。"""

    def __init__(self, rate: int = 22050) -> None:
        self.rate = rate
        self.texts: list[str] = []

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        self.texts.append(text)
        t = np.arange(int(self.rate * 0.1 * max(1, len(text)))) / self.rate
        return (0.2 * np.sin(2 * np.pi * 300 * t)).astype(np.float32), self.rate

    def describe(self) -> str:
        return "fake"


def local_directory(models_dir: Path, url: str) -> Path:
    if Path(url).is_absolute():
        return Path(url)
    return Path(models_dir) / "tts" / Path(urlparse(url).path).name.removesuffix(".tar.bz2")


def ensure_model(models_dir: Path, url: str, *, mirror: str = "") -> Path:
    """下载并解压 sherpa-onnx 的 TTS 模型包,返回模型目录。"""
    name = Path(urlparse(url).path).name.removesuffix(".tar.bz2")
    target = Path(models_dir) / "tts" / name
    if all((target / f).is_file() for f in ("tokens.txt", "model.onnx", "lexicon.txt")):
        return target
    import httpx

    from .mirrors import resolve_github_urls

    target.parent.mkdir(parents=True, exist_ok=True)
    archive = target.parent / (name + ".tar.bz2.part")
    candidates = resolve_github_urls(url, mirror) or [url]
    last_err: Exception | None = None
    for idx, candidate in enumerate(candidates):
        log.info("首次使用 TTS,下载模型(约 170MB)自 %s", urlparse(candidate).hostname)
        try:
            with httpx.stream("GET", candidate, follow_redirects=True, timeout=120) as resp:
                resp.raise_for_status()
                with archive.open("wb") as f:
                    for chunk in resp.iter_bytes(1 << 16):
                        f.write(chunk)
            with tarfile.open(archive, "r:bz2") as tar:
                tar.extractall(target.parent, filter="data")
            archive.unlink(missing_ok=True)
            return target
        except Exception as err:  # noqa: BLE001 - 网络、镜像异常时尝试一次备用地址
            last_err = err
            archive.unlink(missing_ok=True)
            if idx + 1 < len(candidates):
                log.warning("从 %s 下载 TTS 模型失败 (%s)，尝试备用地址", urlparse(candidate).hostname, err)
    assert last_err is not None
    raise last_err


class SherpaTTS:
    def __init__(
        self, models_dir: Path, url: str, speed: float = 1.0, threads: int = 2, *, mirror: str = "",
    ) -> None:
        self.models_dir = Path(models_dir)
        self.url = url
        self.speed = speed
        self.threads = threads
        self.mirror = mirror
        self._tts: Any = None
        self._lock = threading.Lock()

    def _load(self) -> Any:
        if self._tts is None:
            import sherpa_onnx as so

            d = local_directory(self.models_dir, self.url)
            if not all((d / name).is_file() for name in ("tokens.txt", "model.onnx", "lexicon.txt")):
                raise FileNotFoundError("请先在模型与处理页面下载语音合成模型或配置本地目录")
            fsts = ",".join(str(d / f) for f in ("date.fst", "number.fst", "phone.fst") if (d / f).exists())
            vits = so.OfflineTtsVitsModelConfig(
                model=str(d / "model.onnx"),
                lexicon=str(d / "lexicon.txt"),
                tokens=str(d / "tokens.txt"),
                dict_dir=str(d / "dict") if (d / "dict").is_dir() else "",
            )
            cfg = so.OfflineTtsConfig(
                model=so.OfflineTtsModelConfig(vits=vits, num_threads=self.threads),
                rule_fsts=fsts,
                max_num_sentences=1,
            )
            self._tts = so.OfflineTts(cfg)
        return self._tts

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        with self._lock:  # sherpa-onnx 的 OfflineTts 不保证线程安全
            audio = self._load().generate(text, sid=0, speed=self.speed)
        return np.asarray(audio.samples, dtype=np.float32), int(audio.sample_rate)

    def describe(self) -> str:
        return "local:melo-tts"


class CloudTTS:
    """OpenAI 兼容 /audio/speech,请求 24kHz 16 位单声道 PCM。"""

    RATE = 24000

    def __init__(self, endpoint: Endpoint, voice: str, client: Any = None) -> None:
        import httpx

        self.endpoint = endpoint
        self.voice = voice or "alloy"
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=60)

    def close(self) -> None:
        if self._owns_client:
            try:
                self._client.close()
            except Exception:
                pass

    def release(self) -> None:
        self.close()

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        key = self.endpoint.api_key()
        resp = self._client.post(
            self.endpoint.base_url.rstrip("/") + "/audio/speech",
            headers={"Authorization": f"Bearer {key}"} if key else {},
            json={"model": self.endpoint.model, "input": text, "voice": self.voice, "response_format": "pcm"},
        )
        resp.raise_for_status()
        pcm = np.frombuffer(resp.content[: len(resp.content) // 2 * 2], dtype="<i2")
        return pcm.astype(np.float32) / 32768.0, self.RATE

    def describe(self) -> str:
        return f"{'local' if self.endpoint.is_local else 'cloud'}:{self.endpoint.host}/{self.endpoint.model}"


def build_tts(cfg: Config) -> TTS:
    check_consent(cfg)
    if cfg.tts.provider == "cloud":
        return CloudTTS(cfg.tts.cloud, cfg.tts.voice)
    return SherpaTTS(cfg.models_dir, cfg.tts.model_url, cfg.tts.speed, mirror=cfg.updates.mirror)
