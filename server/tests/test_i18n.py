"""命令行输出语言:环境变量优先,其次系统语言。"""

from __future__ import annotations

import pytest

from locket_server import i18n


@pytest.fixture(autouse=True)
def real_lang(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(i18n, "lang", i18n._lang_impl)
    for var in ("LOCKET_LANG", "LC_ALL", "LC_MESSAGES", "LANG"):
        monkeypatch.delenv(var, raising=False)


def test_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANG", "zh_CN.UTF-8")
    monkeypatch.setenv("LOCKET_LANG", "en")
    assert i18n._lang_impl() == "en" and i18n.tr("中", "en") == "en"


def test_system_locale(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANG", "zh_CN.UTF-8")
    assert i18n._lang_impl() == "zh"
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    assert i18n._lang_impl() == "en"


def test_windows_locale(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(i18n.locale, "getlocale", lambda: ("Chinese (Simplified)_China", "936"))
    assert i18n._lang_impl() == "zh"
    monkeypatch.setattr(i18n.locale, "getlocale", lambda: ("English_United States", "1252"))
    assert i18n._lang_impl() == "en"


def test_english_banner(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:  # noqa: ANN001
    import os

    from locket_server.app import build_runtime, startup_banner
    from locket_server.asr import FakeASR
    from locket_server.config import load_config

    for k in [k for k in os.environ if k.startswith("LOCKET_")]:
        monkeypatch.delenv(k)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(i18n, "lang", lambda: "en")
    rt = build_runtime(load_config(), asr=FakeASR(), chat=None)
    text = "\n".join(startup_banner(rt))
    rt.store.close()
    assert "Locket is running" in text and "ASR: not set up" in text
    assert not any("\u4e00" <= ch <= "\u9fff" for ch in text)
