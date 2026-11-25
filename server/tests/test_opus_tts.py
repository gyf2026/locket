import json
import os
from pathlib import Path

import httpx
import numpy as np
import pytest

from locket_server.audio import SAMPLE_RATE, to_float32
from locket_server.config import load_config
from locket_server.opus import OpusDecoder, encode_opus, resample
from locket_server.tts import CloudTTS, FakeTTS, SherpaTTS, build_tts, split_sentences


def sine(rate: int, seconds: float, hz: float = 440) -> np.ndarray:
    t = np.arange(int(rate * seconds)) / rate
    return (0.3 * np.sin(2 * np.pi * hz * t)).astype(np.float32)


def test_opus_roundtrip_device_format() -> None:
    """模拟设备上传:16kHz、60ms 帧编码,服务端解码回 16kHz PCM。"""
    packets = encode_opus(sine(16000, 1.2), 16000, rate=16000, frame_ms=60)
    assert len(packets) >= 20
    dec = OpusDecoder()
    pcm = b"".join(dec.decode(p) for p in packets)
    samples = to_float32(pcm)
    assert abs(len(samples) / SAMPLE_RATE - 1.2) < 0.15
    spectrum = np.abs(np.fft.rfft(samples[2000:10000]))
    peak = np.fft.rfftfreq(8000, 1 / SAMPLE_RATE)[int(np.argmax(spectrum))]
    assert abs(peak - 440) < 15


def test_decoder_skips_garbage() -> None:
    dec = OpusDecoder()
    assert dec.decode(b"") == b""
    assert isinstance(dec.decode(b"\xff\x00\x13garbage"), bytes)


def test_encode_tts_frames_and_padding() -> None:
    packets = encode_opus(sine(44100, 0.5), 44100)
    # 0.5 秒 / 60ms = 8.3 帧,补齐到 9 帧(编码器可能多出尾包)
    assert 9 <= len(packets) <= 10
    assert all(0 < len(p) < 400 for p in packets)


def test_resample_length() -> None:
    assert abs(len(resample(sine(44100, 1.0), 44100, 24000)) - 24000) < 50
    assert len(resample(np.zeros(0, dtype=np.float32), 44100, 24000)) == 0


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("你好。今天开了两个会!还有吗?", ["你好。", "今天开了两个会!", "还有吗?"]),
        ("**决定**:预算 50 万", ["决定:预算 50 万"]),
        ("First point. Second point", ["First point.", "Second point"]),
    ],
)
def test_split_sentences(text: str, expected: list[str]) -> None:
    assert split_sentences(text) == expected


def test_split_long_sentence_at_comma() -> None:
    parts = split_sentences(",".join(["这是一个比较长的分句"] * 12))
    assert len(parts) >= 2 and all(len(p) <= 80 for p in parts)


def test_fake_tts() -> None:
    fake = FakeTTS()
    samples, rate = fake.synthesize("你好")
    assert rate == 22050 and len(samples) == int(22050 * 0.2)


def test_cloud_tts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "locket.toml").write_text(
        '[tts]\nprovider = "cloud"\n[tts.cloud]\nbase_url = "https://tts.example.com/v1"\nmodel = "tts-1"\n'
        'voice = "nova"\napi_key_env = "TTS_KEY"\nconsent = true\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("TTS_KEY", "sk-tts")
    seen: dict = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["auth"] = req.headers["authorization"]
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, content=(np.ones(2400, dtype="<i2") * 1000).tobytes())

    cfg = load_config()
    tts = CloudTTS(cfg.tts.cloud, cfg.tts.voice, client=httpx.Client(transport=httpx.MockTransport(handler)))
    samples, rate = tts.synthesize("你好")
    assert rate == 24000 and len(samples) == 2400
    assert seen["auth"] == "Bearer sk-tts" and seen["body"]["voice"] == "nova"
    assert isinstance(build_tts(cfg), CloudTTS)


def test_build_tts_local_is_lazy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    tts = build_tts(load_config())
    assert isinstance(tts, SherpaTTS) and tts._tts is None
    assert not (tmp_path / "data" / "models" / "tts").exists()


@pytest.mark.slow
def test_real_melo_tts() -> None:
    models = Path(__file__).resolve().parents[1] / "data" / "models"
    tts = SherpaTTS(models, load_config().tts.model_url)
    samples, rate = tts.synthesize("你好,这是 Locket 的语音测试。")
    assert rate > 16000 and len(samples) / rate > 1.0
