"""settings.py:保留注释写配置、校验后才写、密钥写 .env、脱敏、环境变量覆盖。"""

from __future__ import annotations

import os
import stat
import sys
import tomllib
from pathlib import Path

import pytest

from locket_server.config import ConsentRequired, load_config
from locket_server.settings import (
    SettingsError,
    config_target,
    env_overrides,
    env_target,
    mask,
    patch_config,
    save_secret,
    secret_status,
)

SAMPLE = """# 我的配置
data_dir = "data"

[asr]
model = "small"   # 别改
"""


@pytest.fixture
def cfg_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    for k in list(os.environ):
        if k.startswith("LOCKET_"):
            monkeypatch.delenv(k)
    path = tmp_path / "locket.toml"
    path.write_text(SAMPLE, encoding="utf-8")
    return path


def test_patch_keeps_comments_and_adds_tables(cfg_file: Path) -> None:
    cfg = patch_config(cfg_file, {"asr.model": "base", "llm.provider": "ollama",
                                  "llm.base_url": "http://localhost:11434/v1", "llm.model": "qwen3",
                                  "asr.cloud.provider": "openai"})  # fmt: skip
    text = cfg_file.read_text(encoding="utf-8")
    assert "# 我的配置" in text and "# 别改" in text
    data = tomllib.loads(text)
    assert data["asr"]["model"] == "base"
    assert data["llm"]["model"] == "qwen3"
    assert data["asr"]["cloud"]["provider"] == "openai"
    assert cfg.asr.model == "base" and cfg.llm.enabled
    assert cfg.config_path == cfg_file


def test_patch_lists(cfg_file: Path) -> None:
    patch_config(cfg_file, {"llm.consented": ["glm", "deepseek"]})
    assert tomllib.loads(cfg_file.read_text(encoding="utf-8"))["llm"]["consented"] == ["glm", "deepseek"]


def test_invalid_change_writes_nothing(cfg_file: Path) -> None:
    with pytest.raises(SettingsError):
        patch_config(cfg_file, {"asr.provider": "martian"})
    with pytest.raises(SettingsError, match="未知"):
        patch_config(cfg_file, {"asr.nope": 1})
    assert cfg_file.read_text(encoding="utf-8") == SAMPLE


def test_cloud_without_consent_writes_nothing(cfg_file: Path) -> None:
    with pytest.raises(ConsentRequired):
        patch_config(cfg_file, {"llm.base_url": "https://api.deepseek.com/v1", "llm.model": "deepseek-chat"})
    assert cfg_file.read_text(encoding="utf-8") == SAMPLE


def test_patch_creates_missing_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "sub" / "locket.toml"
    patch_config(path, {"summarize.interval_minutes": 5})
    assert tomllib.loads(path.read_text(encoding="utf-8")) == {"summarize": {"interval_minutes": 5}}


def test_config_target_defaults_to_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LOCKET_CONFIG", raising=False)
    cfg = load_config()
    assert cfg.config_path is None
    assert config_target(cfg) == tmp_path / "data" / "locket.toml"
    assert env_target(tmp_path / "data" / "locket.toml") == tmp_path / "data" / ".env"


def test_save_secret_sets_process_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LOCKET_KEY_GLM", raising=False)
    env = tmp_path / ".env"
    env.write_text("OTHER=1\nLOCKET_KEY_GLM=old\n", encoding="utf-8")
    save_secret(env, "LOCKET_KEY_GLM", "sk-abcdef1234")
    text = env.read_text(encoding="utf-8")
    assert "OTHER=1" in text and "LOCKET_KEY_GLM=sk-abcdef1234" in text and "old" not in text
    assert os.environ["LOCKET_KEY_GLM"] == "sk-abcdef1234"
    if sys.platform != "win32":
        assert stat.S_IMODE(env.stat().st_mode) == 0o600
    assert secret_status("LOCKET_KEY_GLM") == {"set": True, "hint": "••••1234"}
    monkeypatch.delenv("LOCKET_KEY_GLM")


def test_save_secret_rejects_bad_input(tmp_path: Path) -> None:
    with pytest.raises(SettingsError):
        save_secret(tmp_path / ".env", "PATH", "x")
    with pytest.raises(SettingsError):
        save_secret(tmp_path / ".env", "LOCKET_KEY_GLM", "a\nLOCKET_X=1")
    assert not (tmp_path / ".env").exists()


def test_mask_and_status() -> None:
    assert mask("sk-1234567890") == "••••7890"
    assert mask("abc") == "••••"
    assert secret_status("") == {"set": False, "hint": ""}
    assert secret_status("LOCKET_KEY_DOES_NOT_EXIST") == {"set": False, "hint": ""}


def test_env_overrides_lists_names_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCKET_LLM_MODEL", "secret-ish")
    monkeypatch.setenv("LOCKET_KEY_GLM", "sk-should-not-appear")
    names = env_overrides()
    assert "llm.model" in names
    assert all("sk-" not in n for n in names)
    assert not any(n.startswith("key") for n in names)
