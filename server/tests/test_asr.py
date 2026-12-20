import io
import json
import shutil
import subprocess
import wave
from pathlib import Path

import httpx
import numpy as np
import pytest

from locket_server import asr as asr_mod
from locket_server.asr import CloudASR, FakeASR, LocalSenseVoiceASR, LocalWhisperASR, Transcript, Word, build_asr
from locket_server.audio import SAMPLE_RATE, from_float32
from locket_server.config import load_config


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import os

    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)


def tone(seconds: float = 0.5) -> bytes:
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    return from_float32(0.3 * np.sin(2 * np.pi * 440 * t))


# --- 2.1 接口与假实现 ---


def test_fake_asr_scripted() -> None:
    fake = FakeASR(["你好", "hello"])
    assert fake.transcribe(tone(), SAMPLE_RATE) == Transcript("你好", "zh")
    assert fake.transcribe(tone(), SAMPLE_RATE) == Transcript("hello", "en")
    assert len(fake.calls) == 2


def test_fake_asr_can_fail() -> None:
    fake = FakeASR(fail=True)
    with pytest.raises(RuntimeError):
        fake.transcribe(tone(), SAMPLE_RATE)


# --- 2.2 本地 Whisper ---


class FakeWhisperSegment:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeWhisperModel:
    def __init__(self) -> None:
        self.kwargs: dict[str, object] = {}

    def transcribe(self, audio: np.ndarray, **kwargs: object):  # noqa: ANN201 - 模仿第三方接口
        self.kwargs = kwargs
        assert audio.dtype == np.float32
        info = type("Info", (), {"language": "zh"})()
        return iter([FakeWhisperSegment(" 今天"), FakeWhisperSegment("下雨了 ")]), info


def test_local_whisper_is_lazy_and_auto_language(tmp_path: Path) -> None:
    loads: list[str] = []
    model = FakeWhisperModel()

    def loader(name: str, root: Path) -> FakeWhisperModel:
        loads.append(name)
        return model

    asr = LocalWhisperASR("small", tmp_path, language="", loader=loader)
    assert loads == []
    result = asr.transcribe(tone(), SAMPLE_RATE)
    assert result == Transcript("今天下雨了", "zh")
    assert model.kwargs["language"] is None
    asr.transcribe(tone(), SAMPLE_RATE)
    assert loads == ["small"]


def test_local_whisper_fixed_language(tmp_path: Path) -> None:
    model = FakeWhisperModel()
    asr = LocalWhisperASR("small", tmp_path, language="en", loader=lambda n, r: model)
    asr.transcribe(tone(), SAMPLE_RATE)
    assert model.kwargs["language"] == "en"


def test_local_whisper_rejects_wrong_rate(tmp_path: Path) -> None:
    asr = LocalWhisperASR("small", tmp_path, loader=lambda n, r: FakeWhisperModel())
    with pytest.raises(ValueError):
        asr.transcribe(tone(), 44100)


# --- 2.3 云端 ASR 与"未配置不联网" ---


def cloud_cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    (tmp_path / "locket.toml").write_text(
        '[asr]\nprovider = "cloud"\n[asr.cloud]\nbase_url = "https://asr.example.com/v1"\n'
        'model = "whisper-1"\napi_key_env = "ASR_KEY"\nconsent = true\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("ASR_KEY", "sk-test")
    return load_config()


def test_cloud_asr_posts_wav(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        body = request.read()
        seen["has_wav"] = b"RIFF" in body and b"whisper-1" in body
        return httpx.Response(200, json={"text": " 你好世界 ", "language": "chinese"})

    cfg = cloud_cfg(tmp_path, monkeypatch)
    client = httpx.Client(transport=httpx.MockTransport(handler))
    asr = CloudASR(cfg.asr.cloud, client=client)
    assert asr.transcribe(tone(), SAMPLE_RATE) == Transcript("你好世界", "zh")
    assert seen["url"] == "https://asr.example.com/v1/audio/transcriptions"
    assert seen["auth"] == "Bearer sk-test"
    assert seen["has_wav"] is True


def test_cloud_asr_http_error_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = cloud_cfg(tmp_path, monkeypatch)
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500, text="boom")))
    with pytest.raises(httpx.HTTPStatusError):
        CloudASR(cfg.asr.cloud, client=client).transcribe(tone(), SAMPLE_RATE)


def test_build_asr_local_makes_no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    from locket_server.asr import UnconfiguredASR

    def forbidden(*a: object, **k: object) -> None:
        raise AssertionError("本地 ASR 不应创建 HTTP 客户端")

    monkeypatch.setattr(httpx, "Client", forbidden)
    asr = build_asr(load_config())
    assert isinstance(asr, UnconfiguredASR)
    assert asr.describe() == "off"
    with pytest.raises(RuntimeError, match="尚未选择语音识别模型"):
        asr.transcribe(tone(), SAMPLE_RATE)

    monkeypatch.setenv("LOCKET_ASR_MODEL", "sensevoice-small-int8")
    asr = build_asr(load_config())
    assert isinstance(asr, LocalSenseVoiceASR)
    assert asr.describe() == "local:sensevoice-small-int8"

    monkeypatch.setenv("LOCKET_ASR_MODEL", "small")
    asr = build_asr(load_config())
    assert isinstance(asr, LocalWhisperASR)
    assert asr.describe() == "local:faster-whisper-small"


def test_sensevoice_preserves_tokens_and_bounds_speech_before_a_pause() -> None:
    words = LocalSenseVoiceASR._words("你好。 Hi!", ["你", "好", "。", " Hi", "!"],
                                     [0.1, 0.2, 0.25, 2.0, 2.3], 2.5)
    assert "".join(word.text for word in words) == "你好。 Hi!"
    assert words[2] == Word(0.25, 0.65, "。")
    assert words[-1] == Word(2.3, 2.5, "!")
    assert LocalSenseVoiceASR._words("你好", ["你"], [0.1], 1.0) == ()
    # Control tags, SentencePiece underscores, and minor punctuation/spacing differences are tolerated.
    resilient = LocalSenseVoiceASR._words(
        "你好，世界!",
        ["<|zh|>", "你", "好", "▁", "世", "界", "。"],
        [0.0, 0.1, 0.3, 0.4, 0.5, 0.7, 0.9],
        1.2,
    )
    assert len(resilient) == 6
    assert resilient[0] == Word(0.1, 0.3, "你")
    assert resilient[-1] == Word(0.9, 1.2, "。")


def test_sensevoice_silence_skips_model_loading(tmp_path: Path) -> None:
    asr = LocalSenseVoiceASR(tmp_path)
    assert asr.transcribe(bytes(2 * SAMPLE_RATE), SAMPLE_RATE) == Transcript("", None)
    assert asr._model is None


def test_build_asr_cloud_requires_consent(tmp_path: Path) -> None:
    (tmp_path / "locket.toml").write_text(
        '[asr]\nprovider = "cloud"\n[asr.cloud]\nbase_url = "https://asr.example.com/v1"\nmodel = "m"\n',
        encoding="utf-8",
    )
    from locket_server.config import ConsentRequired

    with pytest.raises(ConsentRequired):
        build_asr(load_config())


def test_language_normalization() -> None:
    assert asr_mod.normalize_language("Chinese") == "zh"
    assert asr_mod.normalize_language("en") == "en"
    assert asr_mod.normalize_language(None) is None
    assert asr_mod.normalize_language("klingon") == "klingon"


# --- 真实模型,默认不运行 ---


@pytest.mark.slow
@pytest.mark.skipif(shutil.which("say") is None, reason="需要 macOS 的 say 命令生成语音")
def test_real_whisper_english(tmp_path: Path) -> None:
    wav_path = tmp_path / "hello.wav"
    subprocess.run(
        ["say", "-o", str(wav_path), "--data-format=LEI16@16000", "Hello, this is a memory test."], check=True
    )
    with wave.open(io.BytesIO(wav_path.read_bytes())) as w:
        pcm = w.readframes(w.getnframes())
    # 复用项目 data/models,避免每次重新下载
    asr = LocalWhisperASR("small", Path(__file__).resolve().parents[1] / "data" / "models")
    result = asr.transcribe(pcm, SAMPLE_RATE)
    assert result.language == "en"
    assert "memory" in result.text.lower()
    print(json.dumps({"lang": result.language}))


def test_hallucination_filtered() -> None:
    assert asr_mod.clean_transcript("Thank you for watching!") == ""
    assert asr_mod.clean_transcript("字幕由Amara.org社区提供") == ""
    assert asr_mod.clean_transcript("明天交报告") == "明天交报告"


def test_no_speech_segments_dropped(tmp_path: Path) -> None:
    class Seg:
        def __init__(self, text: str, nsp: float, lp: float) -> None:
            self.text, self.no_speech_prob, self.avg_logprob = text, nsp, lp

    class Model:
        def transcribe(self, audio: np.ndarray, **kw: object):  # noqa: ANN201
            info = type("Info", (), {"language": "zh"})()
            return iter([Seg("嗯嗯", 0.9, -1.5), Seg("开会了", 0.1, -0.2)]), info

    asr = LocalWhisperASR("small", tmp_path, loader=lambda n, r: Model())
    assert asr.transcribe(tone(), SAMPLE_RATE).text == "开会了"


class DetectingModel(FakeWhisperModel):
    def __init__(self, lang: str) -> None:
        super().__init__()
        self.lang = lang
        self.detected = 0

    def detect_language(self, audio: np.ndarray, **kw: object):  # noqa: ANN201
        self.detected += 1
        return self.lang, 0.9, []


def test_chinese_gets_simplified_prompt(tmp_path: Path) -> None:
    model = DetectingModel("zh")
    LocalWhisperASR("small", tmp_path, loader=lambda n, r: model).transcribe(tone(), SAMPLE_RATE)
    assert model.kwargs["language"] == "zh"
    assert "简体" in str(model.kwargs["initial_prompt"])


def test_english_gets_no_prompt(tmp_path: Path) -> None:
    model = DetectingModel("en")
    LocalWhisperASR("small", tmp_path, loader=lambda n, r: model).transcribe(tone(), SAMPLE_RATE)
    assert model.kwargs["language"] == "en" and model.kwargs["initial_prompt"] is None


def test_fixed_language_skips_detection(tmp_path: Path) -> None:
    model = DetectingModel("en")
    LocalWhisperASR("small", tmp_path, language="zh", loader=lambda n, r: model).transcribe(tone(), SAMPLE_RATE)
    assert model.detected == 0 and model.kwargs["language"] == "zh"


def test_load_whisper_cuda_falls_back_to_cpu(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import types

    calls: list[tuple[str, str]] = []

    class StubWhisper:
        def __init__(self, name: str, device: str, compute_type: str, **kw: object) -> None:
            calls.append((device, compute_type))
            if device == "cuda":
                raise RuntimeError("cuda oom")

    monkeypatch.setattr("locket_server.asr_models.is_downloaded", lambda *_: True)
    monkeypatch.setattr(
        "locket_server.asr.detect_hardware",
        lambda: {"ctranslate2_cuda": True, "gpu_vram_gb": 4.0},
    )
    monkeypatch.setitem(__import__("sys").modules, "faster_whisper", types.SimpleNamespace(WhisperModel=StubWhisper))
    asr_mod._load_whisper("medium", tmp_path)
    assert calls == [("cuda", "float16"), ("cpu", "int8")]


def test_local_sherpa_asr_variants_and_cuda_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import types

    from locket_server.asr import LocalSherpaASR
    from locket_server.asr_models import FIRERED_LARGE, FUNASR_NANO, PARAFORMER_ZH, SHERPA_SPECS

    for name in (PARAFORMER_ZH, FUNASR_NANO, FIRERED_LARGE):
        model_dir = tmp_path / name
        for rel in SHERPA_SPECS[name].files:
            p = model_dir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"ok")

    seen: list[tuple[str, str]] = []

    class StubResult:
        text = "你好世界"
        lang = ""
        tokens = ["你", "好", "世", "界"]
        timestamps = [0.0, 0.2, 0.4, 0.6]

    class StubStream:
        def __init__(self) -> None:
            self.result = StubResult()

        def accept_waveform(self, sr: int, audio: object) -> None:
            pass

    class StubRec:
        def create_stream(self) -> StubStream:
            return StubStream()

        def decode_stream(self, stream: StubStream) -> None:
            pass

    def _factory(kind: str):
        def _make(**kw: object) -> StubRec:
            seen.append((kind, str(kw.get("provider"))))
            if kw.get("provider") == "cuda":
                raise RuntimeError("cuda unavailable")
            return StubRec()

        return _make

    stub_mod = types.SimpleNamespace(
        OfflineRecognizer=types.SimpleNamespace(
            from_paraformer=_factory("paraformer"),
            from_funasr_nano=_factory("funasr-nano"),
            from_fire_red_asr=_factory("firered"),
        )
    )
    monkeypatch.setitem(__import__("sys").modules, "sherpa_onnx", stub_mod)
    monkeypatch.setitem(
        __import__("sys").modules,
        "faster_whisper.vad",
        types.SimpleNamespace(get_speech_timestamps=lambda audio: [{"start": 0, "end": len(audio)}]),
    )
    monkeypatch.setattr(
        "locket_server.asr.detect_hardware",
        lambda: {"ort_cuda": True, "cpu_cores": 8},
    )

    for name in (PARAFORMER_ZH, FUNASR_NANO, FIRERED_LARGE):
        asr = LocalSherpaASR(name, tmp_path)
        res = asr.transcribe(tone(), SAMPLE_RATE)
        assert res.text == "你好世界" and res.language == "zh"
        assert asr.active_device == "cpu"
    assert seen == [
        ("paraformer", "cuda"),
        ("paraformer", "cpu"),
        ("funasr-nano", "cuda"),
        ("funasr-nano", "cpu"),
        ("firered", "cuda"),
        ("firered", "cpu"),
    ]


def test_cloud_timing_preserves_text_and_rejects_incomplete_alignment():
    rows = [{"start": 0, "end": 2, "word": "你好"}, {"start": 2, "end": 4, "word": "再见"}]
    text = "你好， 再见！"
    words = asr_mod._cloud_words(text, {"words": rows}, 4)
    assert words == (Word(0, 2, "你好， "), Word(2, 4, "再见！"))
    assert not asr_mod._cloud_words(text, {"words": rows[:1]}, 4)
    assert not asr_mod._cloud_words(text, {"words": rows}, 2)
    assert not asr_mod._cloud_words(text, {"words": [None]}, 4)
