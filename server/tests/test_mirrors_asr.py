"""Tests for adaptive mirrors, language-adaptive ASR recommendations, download fallbacks, and LLM provider defaults."""

from __future__ import annotations

import hashlib
import importlib
import io
import os
import tarfile
import threading
from pathlib import Path

import httpx
import pytest

from locket_server.admin import OWNER, AdminService
from locket_server.app import build_runtime
from locket_server.asr import FakeASR
from locket_server.asr_models import LANGUAGE_CATALOG, MIRRORS, SENSEVOICE, recommend_models
from locket_server.config import UpdateConfig, load_config
from locket_server.mirrors import HF_MIRROR, HF_OFFICIAL, resolve_github_urls, resolve_hf_endpoints, rewrite_hf_url
from locket_server.providers import LLM_PROVIDERS
from locket_server.service import InvalidInput
from locket_server.updater import UpdateManager


def test_resolve_hf_endpoints_modes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HF_ENDPOINT", raising=False)
    assert resolve_hf_endpoints("official") == [""]
    assert resolve_hf_endpoints("https://custom.example.com/") == ["https://custom.example.com", ""]
    assert resolve_hf_endpoints("http://localhost:8080/") == ["http://localhost:8080", ""]

    monkeypatch.setenv("HF_ENDPOINT", "https://env-mirror.example.com/")
    called: list[str] = []
    assert resolve_hf_endpoints("auto", probe_fn=lambda url, _t: called.append(url) or 0.1) == [
        "https://env-mirror.example.com",
        "",
    ]
    assert called == []


def test_resolve_hf_endpoints_concurrent_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HF_ENDPOINT", raising=False)

    def mirror_faster(url: str, _timeout: float) -> float | None:
        return 0.05 if url == HF_MIRROR else 0.40

    assert resolve_hf_endpoints("auto", probe_fn=mirror_faster) == [HF_MIRROR, HF_OFFICIAL]

    def official_faster(url: str, _timeout: float) -> float | None:
        return 0.05 if url == HF_OFFICIAL else 0.40

    assert resolve_hf_endpoints("", probe_fn=official_faster) == [HF_OFFICIAL, HF_MIRROR]

    def official_down(url: str, _timeout: float) -> float | None:
        if url == HF_OFFICIAL:
            raise ConnectionError("blocked")
        return 0.1

    assert resolve_hf_endpoints("auto", probe_fn=official_down) == [HF_MIRROR, HF_OFFICIAL]
    assert resolve_hf_endpoints("auto", probe_fn=lambda _u, _t: None) == [HF_OFFICIAL, HF_MIRROR]

    # Both probes must reach the barrier before either can return. A serial
    # implementation breaks the barrier even if the probe exceptions are caught.
    both_started = threading.Barrier(2, timeout=5)

    def concurrent_probe(url: str, _timeout: float) -> float:
        both_started.wait()
        return 0.12 if url == HF_MIRROR else 0.20

    res = resolve_hf_endpoints("auto", probe_fn=concurrent_probe, timeout_s=6.0)
    assert not both_started.broken
    assert res == [HF_MIRROR, HF_OFFICIAL]


def test_rewrite_hf_url_and_resolve_github_urls() -> None:
    src = "https://hf-mirror.com/csukuangfj/model.onnx"
    assert rewrite_hf_url(src, "") == "https://huggingface.co/csukuangfj/model.onnx"
    assert rewrite_hf_url(src, "https://huggingface.co/") == "https://huggingface.co/csukuangfj/model.onnx"
    assert rewrite_hf_url("https://huggingface.co/a/b", "https://hf-mirror.com/") == "https://hf-mirror.com/a/b"
    assert rewrite_hf_url("https://example.com/file.bin", "https://hf-mirror.com") == "https://example.com/file.bin"

    gh = "https://github.com/gyf2026/locket-memory/releases/download/v1.0.0/pkg.tar.gz"
    assert resolve_github_urls(gh, "") == [gh]
    assert resolve_github_urls(gh, "https://gh-proxy.com/") == [f"https://gh-proxy.com/{gh}", gh]
    assert resolve_github_urls(f"https://gh-proxy.com/{gh}", "https://gh-proxy.com") == [f"https://gh-proxy.com/{gh}"]


def test_language_recommendations_and_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert MIRRORS == ("auto", "", "https://hf-mirror.com")
    codes = {item["code"] for item in LANGUAGE_CATALOG}
    assert {"", "zh", "yue", "en", "ja", "ko", "fr", "de", "es", "other"} <= codes

    for lang in ("", "auto", "zh", "ZH"):
        rec = recommend_models(lang)
        assert rec["primary"] == SENSEVOICE and rec["secondary"] == "small" and rec["unsupported"] == []

    for lang in ("yue", "ja", "ko"):
        rec = recommend_models(lang)
        assert rec["primary"] == SENSEVOICE and rec["secondary"] == "small"
        assert SENSEVOICE not in rec["unsupported"]

    en_rec = recommend_models("en")
    assert en_rec["primary"] == "small" and en_rec["secondary"] == "base" and en_rec["unsupported"] == []

    for lang in ("fr", "de", "es", "ru", "ar", "hi", "pt", "other"):
        rec = recommend_models(lang)
        assert rec["primary"] == "small" and rec["secondary"] == "medium"
        assert SENSEVOICE in rec["unsupported"] and "small" not in rec["unsupported"]

    rt = build_runtime(load_config(), asr=FakeASR(), chat=None)
    try:
        admin = AdminService(rt.store, rt)
        asr_view = admin.get_settings(OWNER)["asr"]
        assert asr_view["mirrors"] == ["auto", "", "https://hf-mirror.com"]
        assert asr_view["recommended_for_language"]["primary"] == SENSEVOICE
        assert asr_view["language_catalog"] == list(LANGUAGE_CATALOG)

        admin.set_asr_mirror(OWNER, "auto")
        assert rt.cfg.asr.mirror == "auto"
        admin.set_asr_mirror(OWNER, "official")
        assert rt.cfg.asr.mirror == "official"
        with pytest.raises(InvalidInput):
            admin.set_asr_mirror(OWNER, "ftp://invalid")

        admin.set_asr_local(OWNER, "small", language="other")
        assert rt.cfg.asr.language == ""
    finally:
        rt.store.close()


def test_asr_download_falls_back_to_secondary_endpoint(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import huggingface_hub

    real = importlib.reload(importlib.import_module("locket_server.asr_models"))
    monkeypatch.setattr(real, "resolve_hf_endpoints", lambda _ep: ["https://hf-mirror.com", "https://huggingface.co"])

    seen: list[str | None] = []

    def fake_snapshot(_repo: str, **kwargs: object) -> str:
        ep = kwargs.get("endpoint")
        seen.append(str(ep) if ep else None)
        if ep == "https://hf-mirror.com":
            raise ConnectionError("mirror down")
        return str(tmp_path)

    monkeypatch.setattr(huggingface_hub, "snapshot_download", fake_snapshot)
    real.download("small", tmp_path, "auto")
    assert seen == ["https://hf-mirror.com", "https://huggingface.co"]


def test_embed_download_falls_back_and_restores_endpoint(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import fastembed
    import huggingface_hub.constants as hf

    real_embed = importlib.reload(importlib.import_module("locket_server.embed"))
    monkeypatch.setattr(real_embed, "resolve_hf_endpoints", lambda _ep: ["https://hf-mirror.com", "https://huggingface.co"])
    old_ep = hf.ENDPOINT
    seen: list[str] = []

    class FakeTextEmbedding:
        def __init__(self, _model: str, cache_dir: str) -> None:
            seen.append(hf.ENDPOINT)
            if hf.ENDPOINT == "https://hf-mirror.com":
                raise OSError("mirror failed")
            Path(cache_dir).mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(fastembed, "TextEmbedding", FakeTextEmbedding)
    real_embed.download(tmp_path, "auto")
    assert seen == ["https://hf-mirror.com", "https://huggingface.co"]
    assert hf.ENDPOINT == old_ep


def test_speaker_and_tts_ensure_model_fallback(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from locket_server import speaker, tts

    monkeypatch.setattr(
        "locket_server.mirrors.resolve_hf_endpoints",
        lambda _m: ["https://hf-mirror.com", "https://huggingface.co"],
    )
    sp_urls: list[str] = []

    def sp_handler(req: httpx.Request) -> httpx.Response:
        sp_urls.append(str(req.url))
        if req.url.host == "hf-mirror.com":
            return httpx.Response(502)
        return httpx.Response(200, content=b"onnx-weights")

    monkeypatch.setattr(
        httpx,
        "stream",
        lambda method, url, **kw: httpx.Client(transport=httpx.MockTransport(sp_handler)).stream(method, url),
    )
    sp_out = speaker.ensure_model(
        tmp_path / "speaker" / "campplus.onnx",
        "https://hf-mirror.com/csukuangfj/speaker-embedding-models/resolve/main/campplus.onnx",
        mirror="auto",
    )
    assert sp_out.read_bytes() == b"onnx-weights"
    assert sp_urls == [
        "https://hf-mirror.com/csukuangfj/speaker-embedding-models/resolve/main/campplus.onnx",
        "https://huggingface.co/csukuangfj/speaker-embedding-models/resolve/main/campplus.onnx",
    ]

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:bz2") as tf:
        data = b"tokens"
        info = tarfile.TarInfo(name="vits-melo/tokens.txt")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    tar_bytes = buf.getvalue()

    tts_urls: list[str] = []

    def tts_handler(req: httpx.Request) -> httpx.Response:
        tts_urls.append(str(req.url))
        if req.url.host == "gh-proxy.com":
            return httpx.Response(503)
        return httpx.Response(200, content=tar_bytes)

    monkeypatch.setattr(
        httpx,
        "stream",
        lambda method, url, **kw: httpx.Client(transport=httpx.MockTransport(tts_handler)).stream(method, url),
    )
    tts_dir = tts.ensure_model(
        tmp_path / "models",
        "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-melo.tar.bz2",
        mirror="https://gh-proxy.com",
    )
    assert (tts_dir / "tokens.txt").read_bytes() == b"tokens"
    assert tts_urls == [
        "https://gh-proxy.com/https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-melo.tar.bz2",
        "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-melo.tar.bz2",
    ]


def test_updater_falls_back_to_direct_github_on_mirror_failure(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "server" / "src" / "locket_server").mkdir(parents=True)
    (repo / "server" / "src" / "locket_server" / "__init__.py").write_text('__version__ = "1.0.0"\n', encoding="utf-8")
    (repo / "server" / "pyproject.toml").write_text('[project]\ndependencies = ["httpx"]\n', encoding="utf-8")
    (repo / "server" / "uv.lock").write_text("lock = 1\n", encoding="utf-8")

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for rel, body in (
            ("locket-v1.1.0/server/src/locket_server/__init__.py", '__version__ = "1.1.0"\n'),
            ("locket-v1.1.0/server/pyproject.toml", '[project]\ndependencies = ["httpx"]\n'),
            ("locket-v1.1.0/server/uv.lock", "lock = 1\n"),
        ):
            raw = body.encode("utf-8")
            info = tarfile.TarInfo(name=rel)
            info.size = len(raw)
            tf.addfile(info, io.BytesIO(raw))
    archive_bytes = buf.getvalue()
    sha = hashlib.sha256(archive_bytes).hexdigest()

    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        seen.append(url)
        if req.url.host == "gh-proxy.com":
            return httpx.Response(502)
        if url.endswith("/releases?per_page=10"):
            return httpx.Response(
                200,
                json=[{
                    "tag_name": "v1.1.0",
                    "draft": False,
                    "prerelease": False,
                    "html_url": "https://github.com/gyf2026/locket-memory/releases/tag/v1.1.0",
                    "assets": [
                        {
                            "name": "locket-v1.1.0.tar.gz",
                            "browser_download_url": "https://github.com/gyf2026/locket-memory/releases/download/v1.1.0/locket-v1.1.0.tar.gz",
                        },
                        {
                            "name": "SHA256SUMS.txt",
                            "browser_download_url": "https://github.com/gyf2026/locket-memory/releases/download/v1.1.0/SHA256SUMS.txt",
                        },
                    ],
                }],
            )
        if url.endswith("SHA256SUMS.txt"):
            return httpx.Response(200, text=f"{sha}  locket-v1.1.0.tar.gz\n")
        if url.endswith("locket-v1.1.0.tar.gz"):
            return httpx.Response(200, content=archive_bytes)
        return httpx.Response(404)

    mgr = UpdateManager(
        repo_root=repo,
        current_version="1.0.0",
        config_fn=lambda: UpdateConfig(check_enabled=True, repo="gyf2026/locket-memory", mirror="https://gh-proxy.com"),
        in_container_fn=lambda: False,
        http_client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)),
    )
    detail = mgr.check_now(force=True)
    assert detail["available"] is True and detail["latest_version"] == "1.1.0"
    assert mgr.apply_update_sync(
        target_version="1.1.0",
        asset_name="locket-v1.1.0.tar.gz",
        asset_url="https://github.com/gyf2026/locket-memory/releases/download/v1.1.0/locket-v1.1.0.tar.gz",
        sums_url="https://github.com/gyf2026/locket-memory/releases/download/v1.1.0/SHA256SUMS.txt",
        mirror="https://gh-proxy.com",
    )
    assert any("gh-proxy.com" in u for u in seen)
    assert any(u.startswith("https://github.com/") for u in seen)


def test_provider_suggested_defaults() -> None:
    assert LLM_PROVIDERS["openai"].suggested == "gpt-4o-mini"
    assert LLM_PROVIDERS["openrouter"].suggested == "openai/gpt-4o-mini"
    assert LLM_PROVIDERS["ollama"].suggested == ""


def test_asr_recommend_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """GET /api/admin/asr/recommend:前端切换语言时按语言取推荐,非本机访问需要 admin 令牌。"""
    from fastapi.testclient import TestClient

    from locket_server.app import create_app

    monkeypatch.chdir(tmp_path)
    rt = build_runtime(load_config(), asr=FakeASR(), chat=None)
    local = TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 1))
    remote = TestClient(create_app(rt), base_url="http://192.168.1.5:8765", client=("192.168.1.9", 1))
    headers = {"X-Locket-Admin": "1"}
    try:
        resp = local.get("/api/admin/asr/recommend", params={"language": "en"}, headers=headers)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["language"] == "en"
        assert body["primary"] == "small" and body["secondary"] == "base" and body["unsupported"] == []

        resp = local.get("/api/admin/asr/recommend", params={"language": "fr"}, headers=headers)
        unsupported = resp.json()["unsupported"]
        assert SENSEVOICE in unsupported and "small" not in unsupported

        resp = local.get("/api/admin/asr/recommend", headers=headers)
        assert resp.json()["primary"] == SENSEVOICE

        resp = remote.get("/api/admin/asr/recommend", params={"language": "en"}, headers=headers)
        assert resp.status_code == 401
        assert resp.json()["code"] == "token_required"
    finally:
        local.close()
        remote.close()
