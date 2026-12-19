"""本地语音识别模型:目录、是否已下载、后台下载与进度、下载完成后才切换(需求 2.5 到 2.7)。"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from locket_server.admin import OWNER, AdminService
from locket_server.app import Runtime, build_runtime
from locket_server.asr import FakeASR
from locket_server.asr_models import CATALOG, SENSEVOICE, ModelDownloads, catalog_names, is_downloaded
from locket_server.config import load_config
from locket_server.service import InvalidInput


class FakeHub:
    """假的下载:往模型目录里写文件,可以控制何时完成、是否失败。"""

    def __init__(self, root: Path, present: set[str] | None = None) -> None:
        self.root = root
        self.present = set(present or {"small"})
        self.release = threading.Event()
        self.fail: str | None = None
        self.calls: list[tuple[str, str]] = []

    def is_present(self, name: str, root: Path) -> bool:
        return name in self.present

    def download(self, name: str, root: Path, endpoint: str) -> None:
        self.calls.append((name, endpoint))
        part = root / f"{name}.part"
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(b"x" * 1000)
        if not self.release.wait(5):
            raise TimeoutError("测试没有放行")
        if self.fail:
            raise ConnectionError(self.fail)
        self.present.add(name)


def wait_for(cond, timeout: float = 5.0) -> None:  # noqa: ANN001
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError("超时")


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)
    monkeypatch.setattr("locket_server.app.in_container", lambda: False)
    yield


@pytest.fixture
def rt() -> Iterator[Runtime]:
    runtime = build_runtime(load_config(), asr=FakeASR(), chat=None)
    runtime.asr_factory = lambda c: FakeASR()
    yield runtime
    runtime.store.close()


def make(rt: Runtime) -> tuple[AdminService, FakeHub]:
    hub = FakeHub(rt.cfg.models_dir)
    downloads = ModelDownloads(rt.cfg.models_dir, downloader=hub.download, is_present=hub.is_present)
    return AdminService(rt.store, rt, downloads=downloads), hub


def test_catalog() -> None:
    names = catalog_names()
    assert names[:4] == [SENSEVOICE, "small", "base", "tiny"] and "large-v3" in names and "large-v3-turbo" in names
    assert all(m.size_mb > 0 and m.summary and m.languages for m in CATALOG)
    assert {m.name for m in CATALOG if m.recommended} == {SENSEVOICE, "small"}
    assert {m.name for m in CATALOG if m.slow_on_cpu} >= {"medium", "large-v3"}


def test_sensevoice_local_copy_requires_weights_and_tokens(tmp_path: Path) -> None:
    path = tmp_path / "asr-candidates" / "SenseVoiceSmall-int8-onnx"
    path.mkdir(parents=True)
    (path / "model.int8.onnx").write_bytes(b"weights")
    assert not is_downloaded(SENSEVOICE, tmp_path)
    (path / "tokens.txt").write_text("tokens", encoding="utf-8")
    assert is_downloaded(SENSEVOICE, tmp_path)


def test_settings_show_download_state(rt: Runtime) -> None:
    admin, _ = make(rt)
    models = {m["name"]: m for m in admin.get_settings(OWNER)["asr"]["models"]}
    assert models["small"]["downloaded"] is True and models["large-v3"]["downloaded"] is False
    assert models["large-v3"]["size_mb"] > 1000 and models["large-v3"]["slow_on_cpu"] is True
    assert models[SENSEVOICE]["recommended"] is True and models[SENSEVOICE]["family"] == "sensevoice"
    assert models["small"]["recommended"] is True and models["small"]["family"] == "whisper"
    assert models[SENSEVOICE]["official_url"].startswith("https://huggingface.co/")
    assert models[SENSEVOICE]["mirror_url"].startswith("https://hf-mirror.com/")


def test_downloaded_model_switches_immediately(rt: Runtime) -> None:
    admin, hub = make(rt)
    hub.present.add("base")
    r = admin.set_asr_local(OWNER, "base")
    assert r.get("downloading") is not True and rt.cfg.asr.model == "base" and hub.calls == []


def test_missing_model_downloads_then_switches(rt: Runtime) -> None:
    admin, hub = make(rt)
    r = admin.set_asr_local(OWNER, "large-v3", language="zh")
    assert r["downloading"] is True
    assert rt.cfg.asr.model == ""  # 下载期间保持未选模型，不阻塞或自动下默认模型
    state = admin.get_settings(OWNER)["asr"]["downloads"]["large-v3"]
    assert state["state"] == "downloading" and state["total_bytes"] > 0
    wait_for(lambda: admin.get_settings(OWNER)["asr"]["downloads"]["large-v3"]["done_bytes"] >= 1000)
    admin.set_asr_local(OWNER, "large-v3")  # 重复点不会再下载一次
    hub.release.set()
    wait_for(lambda: rt.cfg.asr.model == "large-v3")
    assert rt.cfg.asr.language == "zh" and len(hub.calls) == 1
    assert admin.get_settings(OWNER)["asr"]["downloads"]["large-v3"]["state"] == "done"
    assert "asr_download_done" in [e["action"] for e in admin.admin_log(OWNER)]


def test_failed_download_keeps_config(rt: Runtime) -> None:
    admin, hub = make(rt)
    hub.fail = "连接超时"
    admin.set_asr_local(OWNER, "medium")
    hub.release.set()
    wait_for(lambda: admin.get_settings(OWNER)["asr"]["downloads"]["medium"]["state"] == "error")
    state = admin.get_settings(OWNER)["asr"]["downloads"]["medium"]
    assert "连接超时" in state["error"] and rt.cfg.asr.model == ""


def test_mirror_setting_is_used(rt: Runtime) -> None:
    admin, hub = make(rt)
    admin.set_asr_local(OWNER, "tiny", mirror="https://hf-mirror.com")
    assert rt.cfg.asr.mirror == "https://hf-mirror.com"
    hub.release.set()
    wait_for(lambda: rt.cfg.asr.model == "tiny")
    assert hub.calls == [("tiny", "https://hf-mirror.com")]
    with pytest.raises(InvalidInput):
        admin.set_asr_mirror(OWNER, "ftp://nope")


def test_unknown_model_rejected(rt: Runtime) -> None:
    admin, _ = make(rt)
    with pytest.raises(InvalidInput):
        admin.set_asr_local(OWNER, "gigantic")


def test_progress_is_measured_from_folder_size(tmp_path: Path) -> None:
    from locket_server.asr_models import folder_bytes

    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "f").write_bytes(b"1" * 300)
    (tmp_path / "g.incomplete").write_bytes(b"1" * 200)
    os.symlink(tmp_path / "a" / "f", tmp_path / "link")  # 符号链接不重复计算
    assert folder_bytes(tmp_path) == 500


def test_states_walk_the_models_folder_only_while_downloading(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    """状态推送每两秒调一次 states(),没在下载时不该去遍历模型目录。"""
    import locket_server.asr_models as am

    walks: list[Path] = []
    real = am.folder_bytes
    monkeypatch.setattr(am, "folder_bytes", lambda root: (walks.append(root), real(root))[1])
    admin, hub = make(rt)
    assert admin.get_settings(OWNER)["asr"]["downloads"] == {}
    assert walks == []

    admin.set_asr_local(OWNER, "large-v3")
    wait_for(lambda: admin.get_settings(OWNER)["asr"]["downloads"]["large-v3"]["done_bytes"] >= 1000)
    assert len(walks) >= 2  # 开始下载量一次,推送进度再量

    hub.fail = "连接超时"
    hub.release.set()
    wait_for(lambda: admin.get_settings(OWNER)["asr"]["downloads"]["large-v3"]["state"] == "error")
    after = len(walks)
    failed = admin.get_settings(OWNER)["asr"]["downloads"]["large-v3"]
    assert failed["done_bytes"] >= 1000 and len(walks) == after  # 失败后不再遍历,进度停在最后一次量到的位置


def test_download_uses_plain_http_and_mirror(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import importlib

    import huggingface_hub
    import huggingface_hub.constants

    real = importlib.import_module("locket_server.asr_models")
    importlib.reload(real)  # conftest 换掉了 download,这里测真实实现
    seen: dict = {}

    def fake_snapshot(repo: str, **kw: object) -> str:
        seen.update(repo=repo, xet_disabled=huggingface_hub.constants.HF_HUB_DISABLE_XET, **kw)
        return str(tmp_path)

    monkeypatch.setattr(huggingface_hub, "snapshot_download", fake_snapshot)
    monkeypatch.setattr(huggingface_hub.constants, "HF_HUB_DISABLE_XET", False)
    real.download("large-v3", tmp_path, "https://hf-mirror.com")
    assert seen["repo"] == "Systran/faster-whisper-large-v3" and seen["xet_disabled"] is True
    assert seen["endpoint"] == "https://hf-mirror.com" and "model.bin" in seen["allow_patterns"]


def test_download_sensevoice_fetches_only_int8_and_tokenizer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import importlib

    import huggingface_hub

    real = importlib.reload(importlib.import_module("locket_server.asr_models"))

    def fake_snapshot(repo: str, **kwargs: object) -> str:
        assert repo == real.SENSEVOICE_REPO
        assert kwargs["revision"] == real.SENSEVOICE_REVISION
        assert kwargs["allow_patterns"] == ["model.int8.onnx", "tokens.txt"]
        return str(tmp_path)

    monkeypatch.setattr(huggingface_hub, "snapshot_download", fake_snapshot)
    monkeypatch.setattr(huggingface_hub.constants, "HF_HUB_DISABLE_XET", False)
    with pytest.raises(FileNotFoundError):
        real.download(SENSEVOICE, tmp_path)
    for filename in real.SENSEVOICE_FILES:
        (tmp_path / filename).write_bytes(b"ready")
    real.download(SENSEVOICE, tmp_path)


def test_old_download_cannot_override_new_selection(rt):
    admin, hub = make(rt)
    admin.set_asr_local(OWNER, "large-v3")
    admin.set_asr_local(OWNER, "small")
    hub.release.set()
    wait_for(lambda: any(r["action"] == "asr_download_done" for r in admin.admin_log(OWNER)))
    assert rt.cfg.asr.model == "small"


def test_incomplete_download_never_activated(rt):
    downloads = ModelDownloads(rt.cfg.models_dir, downloader=lambda *_: None, is_present=lambda *_: False)
    admin = AdminService(rt.store, rt, downloads=downloads)
    admin.set_asr_local(OWNER, "base")
    wait_for(lambda: downloads.states()["base"]["state"] == "error")
    assert rt.cfg.asr.model == ""


def test_extra_sherpa_asr_models_and_hardware_fit(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    from locket_server.asr_models import (
        FIRERED_LARGE,
        FUNASR_NANO,
        PARAFORMER_ZH,
        is_sherpa_asr,
        recommend_models,
    )

    assert recommend_models("zh")["primary"] == SENSEVOICE
    assert recommend_models("zh")["secondary"] == "small"
    assert recommend_models("en")["primary"] == "small"
    for name in (PARAFORMER_ZH, FUNASR_NANO, FIRERED_LARGE):
        assert is_sherpa_asr(name) is True
        assert name in catalog_names()

    monkeypatch.setattr(
        "locket_server.admin.detect_hardware",
        lambda: {
            "cpu_cores": 8,
            "ram_gb": 16.0,
            "gpu_name": "",
            "gpu_vram_gb": 0.0,
            "cuda_available": False,
            "ctranslate2_cuda": False,
            "ort_cuda": False,
            "apple_silicon": False,
            "platform": "linux",
        },
    )
    admin, _ = make(rt)
    asr_view = admin.get_settings(OWNER)["asr"]
    assert asr_view["hardware"]["cpu_cores"] == 8
    models = {m["name"]: m for m in asr_view["models"]}
    assert models[PARAFORMER_ZH]["fit"] == "good"
    assert models[FIRERED_LARGE]["gpu_recommended"] is True
    assert models[FIRERED_LARGE]["fit"] == "slow"
    assert models[FIRERED_LARGE]["target_device"] == "cpu"
    assert "CPU" in models[FIRERED_LARGE]["fit_notice"]
    with pytest.raises(InvalidInput):
        admin.set_asr_local(OWNER, PARAFORMER_ZH, language="fr")
