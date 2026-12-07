from pathlib import Path

import pytest

from locket_server.config import (
    Config,
    ConsentRequired,
    check_consent,
    describe_privacy,
    is_local_url,
    load_config,
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import os

    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)


def write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_defaults_without_file(tmp_path: Path) -> None:
    cfg = load_config()
    assert cfg.data_dir == (tmp_path / "data").resolve()
    assert cfg.asr.provider == "local"
    assert cfg.asr.model == ""
    assert cfg.server.host == "127.0.0.1"
    assert cfg.server.port == 8765
    assert cfg.network_enabled is True
    assert cfg.mic.enabled is False  # 默认关闭电脑麦克风，按需开启
    assert cfg.llm.enabled is False
    assert cfg.audio_hours == 24
    assert cfg.summarize_interval_minutes == 10


def test_default_keeps_whisper_for_unsupported_fixed_language(tmp_path: Path) -> None:
    cfg = load_config(write(tmp_path / "locket.toml", '[asr]\nmodel = "sensevoice-small-int8"\nlanguage = "fr"\n'))
    assert cfg.asr.model == "small" and cfg.asr.language == "fr"


def test_reads_toml_from_locket_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write(
        tmp_path / "x.toml",
        '[asr]\nmodel = "base"\n[sources.mic]\nenabled = true\n[llm]\nbase_url = "http://localhost:11434/v1"\nmodel = "qwen"\n',
    )
    monkeypatch.setenv("LOCKET_CONFIG", str(path))
    cfg = load_config()
    assert cfg.asr.model == "base"
    assert cfg.mic.enabled is True
    assert cfg.llm.enabled is True
    assert cfg.config_path == path


def test_finds_config_in_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = tmp_path / "vol"
    data.mkdir()
    write(data / "locket.toml", "[server]\nport = 9000\n")
    monkeypatch.setenv("LOCKET_DATA_DIR", str(data))
    cfg = load_config()
    assert cfg.server.port == 9000
    assert cfg.data_dir == data.resolve()


def test_env_overrides_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(tmp_path / "locket.toml", '[server]\nhost = "127.0.0.1"\nport = 1\n')
    monkeypatch.setenv("LOCKET_SERVER_HOST", "0.0.0.0")
    monkeypatch.setenv("LOCKET_SERVER_PORT", "8000")
    monkeypatch.setenv("LOCKET_SOURCES_MIC_ENABLED", "true")
    monkeypatch.setenv("LOCKET_ASR_CLOUD_CONSENT", "1")
    cfg = load_config()
    assert cfg.server.host == "0.0.0.0"
    assert cfg.server.port == 8000
    assert cfg.mic.enabled is True
    assert cfg.asr.cloud.consent is True


def test_unknown_key_rejected(tmp_path: Path) -> None:
    write(tmp_path / "locket.toml", "[asr]\nmodle = 'x'\n")
    with pytest.raises(ValueError, match="asr.modle"):
        load_config()


def test_invalid_provider_rejected(tmp_path: Path) -> None:
    write(tmp_path / "locket.toml", "[asr]\nprovider = 'azure'\n")
    with pytest.raises(ValueError, match="provider"):
        load_config()


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:11434/v1",
        "http://127.0.0.1:1234",
        "http://[::1]:8000",
        "http://192.168.1.20:11434",
        "http://10.0.0.3",
        "http://host.docker.internal:11434/v1",
        "http://nas.local:8000",
    ],
)
def test_local_urls(url: str) -> None:
    assert is_local_url(url)


@pytest.mark.parametrize("url", ["https://api.openai.com/v1", "https://8.8.8.8", "https://example.com"])
def test_cloud_urls(url: str) -> None:
    assert not is_local_url(url)


def cloud_asr_config(tmp_path: Path, consent: bool) -> Config:
    write(
        tmp_path / "locket.toml",
        f'[asr]\nprovider = "cloud"\n[asr.cloud]\nbase_url = "https://api.example.com/v1"\nmodel = "whisper-1"\napi_key_env = "K"\nconsent = {str(consent).lower()}\n',
    )
    return load_config()


def test_cloud_asr_requires_consent(tmp_path: Path) -> None:
    cfg = cloud_asr_config(tmp_path, consent=False)
    with pytest.raises(ConsentRequired) as err:
        check_consent(cfg)
    assert "api.example.com" in str(err.value)
    assert "录音" in str(err.value)


def test_cloud_asr_with_consent_ok(tmp_path: Path) -> None:
    check_consent(cloud_asr_config(tmp_path, consent=True))


def test_cloud_llm_requires_consent(tmp_path: Path) -> None:
    write(tmp_path / "locket.toml", '[llm]\nbase_url = "https://api.example.com/v1"\nmodel = "m"\n')
    with pytest.raises(ConsentRequired, match="转写"):
        check_consent(load_config())


def test_local_llm_needs_no_consent(tmp_path: Path) -> None:
    write(tmp_path / "locket.toml", '[llm]\nbase_url = "http://localhost:11434/v1"\nmodel = "m"\n')
    check_consent(load_config())


def test_describe_privacy_defaults() -> None:
    text = "\n".join(describe_privacy(load_config()))
    assert "ASR: 未启用" in text
    assert "LLM: 未启用" in text


def test_secret_not_in_repr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("K", "sk-secret-value")
    cfg = cloud_asr_config(tmp_path, consent=True)
    assert cfg.asr.cloud.api_key() == "sk-secret-value"
    assert "sk-secret-value" not in repr(cfg)


def test_timezone_named(tmp_path: Path) -> None:
    write(tmp_path / "locket.toml", 'timezone = "Asia/Shanghai"\n')
    assert str(load_config().tzinfo()) == "Asia/Shanghai"


def test_timezone_system_default() -> None:
    assert load_config().tzinfo() is not None


def test_toml_read_as_utf8(tmp_path: Path) -> None:
    write(tmp_path / "locket.toml", '# 中文注释\n[asr]\nlanguage = "zh"\n')
    assert load_config().asr.language == "zh"


def test_models_dir_default_and_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert load_config().models_dir == (tmp_path / "data" / "models").resolve()
    monkeypatch.setenv("LOCKET_ASR_MODELS_DIR", str(tmp_path / "shared"))
    assert load_config().models_dir == (tmp_path / "shared").resolve()


def test_xiaozhi_and_tts_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = load_config()
    assert cfg.xiaozhi.wake_words == ("小智",) and cfg.tts.provider == "local"
    monkeypatch.setenv("LOCKET_XIAOZHI_WAKE_WORDS", "小智, Locket ,")
    assert load_config().xiaozhi.wake_words == ("小智", "Locket")


def test_wake_words_from_toml(tmp_path: Path) -> None:
    write(tmp_path / "locket.toml", '[xiaozhi]\nwake_words = ["小智", "管家"]\n')
    assert load_config().xiaozhi.wake_words == ("小智", "管家")


def test_cloud_tts_requires_consent(tmp_path: Path) -> None:
    write(tmp_path / "locket.toml", '[tts]\nprovider = "cloud"\n[tts.cloud]\nbase_url = "https://tts.example.com/v1"\nmodel = "m"\n')
    with pytest.raises(ConsentRequired, match="TTS"):
        check_consent(load_config())
