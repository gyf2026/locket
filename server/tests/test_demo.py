import os
import wave
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest

from locket_server.asr import FakeASR
from locket_server.audio import SAMPLE_RATE, from_float32
from locket_server.demo import SAMPLE, run_demo


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    yield
    for key in ("LOCKET_DATA_DIR", "LOCKET_ASR_MODELS_DIR"):
        os.environ.pop(key, None)


def test_sample_exists() -> None:
    assert SAMPLE.is_file()


def test_demo_end_to_end_with_fake_asr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("locket_server.app.build_asr", lambda cfg: FakeASR(["老王说预算控制在五十万以内"]))
    audio = tmp_path / "a.wav"
    t = np.arange(int(SAMPLE_RATE * 1.5)) / SAMPLE_RATE
    with wave.open(str(audio), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(from_float32(0.2 * np.sin(2 * np.pi * 220 * t)) + bytes(SAMPLE_RATE * 4))
    lines: list[str] = []
    code = run_demo(say=lines.append, file=audio, data_dir=tmp_path / "demo")
    text = "\n".join(lines)
    assert code == 0, text
    assert "老王说预算" in text
    assert "未配置 LLM" in text
    assert "search_memory" in text and "add_observation -> m:" in text
    assert (tmp_path / "demo" / "locket.sqlite3").exists()
