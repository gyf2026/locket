"""管理后台网页:静态文件可访问、带安全响应头、无外部资源、无内联样式/脚本、不用 innerHTML、中英文字典完整。"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import os
import pytest
from fastapi.testclient import TestClient

from locket_server.admin_api import WEB_DIR
from locket_server.app import build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.config import load_config

REPO_ROOT = Path(__file__).resolve().parents[2]
WEB_UI_SRC = REPO_ROOT / "web-ui" / "src"


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[TestClient]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    rt = build_runtime(load_config(), asr=FakeASR(), chat=None)
    yield TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 1))
    rt.store.close()


def test_pages_and_assets(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200 and "<title>Locket" in r.text
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert "media-src 'self' blob:" in r.headers["content-security-policy"]
    assert r.headers["cache-control"] == "no-store"

    record = client.get("/record")
    assert record.status_code == 200 and "/web/assets/" in record.text
    assert "default-src 'self'" in record.headers["content-security-policy"]
    assert record.headers["cache-control"] == "no-store"

    assets = sorted(set(re.findall(r'(?:src|href)="(/web/[^"]+)"', r.text + "\n" + record.text)))
    assert len(assets) >= 3, assets
    for asset_path in assets:
        res = client.get(asset_path)
        assert res.status_code == 200, asset_path
        assert res.headers["cache-control"] == "no-cache", asset_path

    icon = "/web/locket-squirrel.png"
    assert icon in r.text and icon in record.text
    assert client.get(icon).content.startswith(b"\x89PNG")
    worklet = client.get("/web/pcm-worklet.js")
    assert worklet.status_code == 200 and worklet.headers["cache-control"] == "no-cache"
    assert client.get("/web/../admin.py").status_code == 404


def test_page_is_served_to_remote_without_data() -> None:
    """页面本身不含数据;远程访问时由脚本提示输入令牌,数据接口返回 401。"""
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert "/web/assets/" in html and "http" not in html.split("<body>")[1]


def test_no_external_resources() -> None:
    files = [p for p in WEB_DIR.rglob("*") if p.is_file()]
    if WEB_UI_SRC.is_dir():
        files.extend(p for p in WEB_UI_SRC.rglob("*") if p.is_file())
    for f in files:
        data = f.read_bytes()
        assert b"cdn." not in data and b"googleapis" not in data and b"unpkg" not in data, f


def test_script_never_uses_inner_html() -> None:
    """源代码不用 innerHTML 或内联 style={{ (CSP style-src 'self' 禁止内联样式)。"""
    assert (WEB_DIR / "pcm-worklet.js").is_file()
    worklet = (WEB_DIR / "pcm-worklet.js").read_text(encoding="utf-8")
    assert "innerHTML" not in worklet and "outerHTML" not in worklet and "insertAdjacentHTML" not in worklet
    if not WEB_UI_SRC.is_dir():
        return
    for ext in ("*.ts", "*.tsx", "*.js", "*.jsx"):
        for f in WEB_UI_SRC.rglob(ext):
            text = f.read_text(encoding="utf-8")
            assert "innerHTML" not in text, f
            assert "outerHTML" not in text, f
            assert "insertAdjacentHTML" not in text, f
            assert "dangerouslySetInnerHTML" not in text, f
            assert "style={{" not in text, f


@pytest.mark.skipif(shutil.which("node") is None, reason="没有安装 node")
def test_script_syntax() -> None:
    for f in WEB_DIR.rglob("*.js"):
        result = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
        assert result.returncode == 0, f"{f}: {result.stderr}"


def test_pages_have_no_inline_styles_or_scripts() -> None:
    """CSP 不允许内联样式和脚本。"""
    for f in WEB_DIR.glob("*.html"):
        text = f.read_text(encoding="utf-8")
        assert "style=" not in text and "<style" not in text and "onclick=" not in text, f.name
        for m in re.finditer(r"<script\b([^>]*)>(.*?)</script>", text, re.S):
            attrs, body = m.group(1), m.group(2)
            assert re.search(r'\bsrc="/web/[^"]+"', attrs), f"{f.name}: {attrs}"
            assert not body.strip(), f"{f.name}: inline script body not allowed"


def _ui_dict() -> dict[str, str]:
    i18n_dir = WEB_UI_SRC / "i18n"
    merged: dict[str, str] = {}
    for filename, var_name in (
        ("zh_en.ts", "SHARED_UI"),
        ("journal_dict.ts", "JOURNAL_UI"),
        ("console_dict.ts", "CONSOLE_UI"),
    ):
        text = (i18n_dir / filename).read_text(encoding="utf-8")
        match = re.search(rf"export const {var_name}:\s*Record<string,\s*string>\s*=\s*(\{{.*?\n\}});", text, re.S)
        assert match, f"{filename}:{var_name}"
        body = re.sub(r",(\s*\})", r"\1", match.group(1))
        merged.update(json.loads(body))
    return merged


def _keys_in_src() -> set[str]:
    keys: set[str] = set()
    for ext in ("*.ts", "*.tsx"):
        for p in WEB_UI_SRC.rglob(ext):
            text = p.read_text(encoding="utf-8")
            for m in re.finditer(r'(?<![\w.])t\(\s*("(?:[^"\\]|\\.)*")', text):
                keys.add(json.loads(m.group(1)))
    return keys


def test_every_ui_string_has_english() -> None:
    if not WEB_UI_SRC.is_dir():
        pytest.skip("web-ui/src not present")
    ui = _ui_dict()
    lacking = sorted(k for k in _keys_in_src() if k not in ui)
    assert not lacking, lacking


def test_english_placeholders_match() -> None:
    if not WEB_UI_SRC.is_dir():
        pytest.skip("web-ui/src not present")
    for zh, en in _ui_dict().items():
        assert sorted(re.findall(r"\{\d\}", zh)) == sorted(re.findall(r"\{\d\}", en)), zh
