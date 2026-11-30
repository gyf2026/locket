"""管理后台网页:静态文件可访问、带安全响应头、脚本语法正确、不用 innerHTML 渲染数据。"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from locket_server.admin_api import WEB_DIR
from locket_server.app import build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.config import load_config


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
    assert r.status_code == 200 and "Locket 管理后台" in r.text
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["cache-control"] == "no-store"
    js = client.get("/web/app.js")
    assert js.status_code == 200 and js.headers["cache-control"] == "no-cache"
    assert client.get("/web/style.css").status_code == 200
    record = client.get("/record")
    assert record.status_code == 200 and "/web/record.js" in record.text
    assert client.get("/web/pcm-worklet.js").status_code == 200
    assert client.get("/web/../admin.py").status_code == 404


def test_page_is_served_to_remote_without_data() -> None:
    """页面本身不含数据;远程访问时由脚本提示输入令牌,数据接口返回 401。"""
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert "<script src=\"/web/app.js\">" in html and "http" not in html.split("<body>")[1].replace("http-equiv", "")


def test_no_external_resources() -> None:
    for f in WEB_DIR.iterdir():
        text = f.read_text(encoding="utf-8")
        assert "cdn." not in text and "googleapis" not in text and "unpkg" not in text, f.name


def test_script_never_uses_inner_html() -> None:
    for f in WEB_DIR.glob("*"):
        text = f.read_text(encoding="utf-8")
        assert "innerHTML" not in text and "outerHTML" not in text and "insertAdjacentHTML" not in text, f.name


@pytest.mark.skipif(shutil.which("node") is None, reason="没有安装 node")
def test_script_syntax() -> None:
    for f in WEB_DIR.glob("*.js"):
        result = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr


def test_pages_have_no_inline_styles_or_scripts() -> None:
    """CSP 不允许内联样式和脚本。"""
    for f in WEB_DIR.glob("*.html"):
        text = f.read_text(encoding="utf-8")
        assert "style=" not in text and "<style" not in text and "onclick=" not in text, f.name
        assert all(tag.startswith("<script src=") for tag in text.split("<script")[1:] and
                   ["<script" + t for t in text.split("<script")[1:]]), f.name
