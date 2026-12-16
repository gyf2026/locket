"""全局测试设置:测试里永远不打开真实麦克风。"""

from __future__ import annotations

import pytest

from locket_server.ingest import SourceUnavailable


def _no_real_mic(device: str) -> object:
    raise SourceUnavailable("测试中不使用真实麦克风")


@pytest.fixture(autouse=True)
def no_real_mic(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("locket_server.sources.default_mic_factory", _no_real_mic)
    monkeypatch.setattr("locket_server.sources.default_device_lister", lambda: [])


@pytest.fixture(autouse=True)
def chinese_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """断言里用的是中文提示;英文输出另有测试。"""
    monkeypatch.setattr("locket_server.i18n.lang", lambda: "zh")


@pytest.fixture(autouse=True)
def no_real_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    """测试里永远不打开真实浏览器。"""
    monkeypatch.setattr("webbrowser.open", lambda url: True)


@pytest.fixture(autouse=True)
def no_real_model_download(monkeypatch: pytest.MonkeyPatch) -> None:
    """测试里不联网下载语音识别模型:一律当作已下载。需要模拟下载的测试自己注入假实现。"""
    monkeypatch.setattr("locket_server.asr_models.is_downloaded", lambda name, root: True)

    def refuse(name: str, root: object, endpoint: str = "") -> None:
        raise AssertionError("测试中不应真的下载模型")

    monkeypatch.setattr("locket_server.asr_models.download", refuse)


@pytest.fixture(autouse=True)
def clean_locket_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """开发者终端里的 LOCKET_* 环境变量不影响测试。"""
    import os

    for key in [k for k in os.environ if k.startswith("LOCKET_")]:
        monkeypatch.delenv(key)


@pytest.fixture(autouse=True)
def no_real_embed_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """测试里不下载、不加载语义检索模型:一律当作未下载。需要的测试注入假模型。"""
    monkeypatch.setattr("locket_server.embed.is_present", lambda root: False)

    def refuse(root: object, endpoint: str = "") -> None:
        raise AssertionError("测试中不应真的下载语义检索模型")

    monkeypatch.setattr("locket_server.embed.download", refuse)


@pytest.fixture(autouse=True)
def no_real_lan_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    """管理接口测试不依赖运行机的路由和主机名解析。接入测试可显式传入 lan。"""
    monkeypatch.setattr("locket_server.admin.lan_addresses", lambda: [])
