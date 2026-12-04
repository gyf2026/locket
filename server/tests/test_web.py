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
        for tag in text.split("<script")[1:]:
            assert tag.startswith(' src="/web/'), f.name


def _ui_dict() -> dict[str, str]:
    import json
    import re

    text = (WEB_DIR / "i18n.js").read_text(encoding="utf-8")
    match = re.search(r"const UI = (\{.*?\n\});", text, re.S)
    assert match
    return json.loads(match.group(1))


def _keys_in(path: Path) -> set[str]:
    """t("...") 的第一个参数;HTML 里带 data-t 的元素文字或 data-t 的值。"""
    import json
    import re

    text = path.read_text(encoding="utf-8")
    if path.suffix == ".js":
        return {json.loads(m) for m in re.findall(r'(?<![\w.])t\(("(?:[^"\\]|\\.)*")', text)}
    keys = set(re.findall(r'data-t="([^"]+)"', text))
    keys |= {m.strip() for m in re.findall(r"<[^>]*\bdata-t(?:\s[^>]*)?>([^<]+)<", text)}
    return keys


def test_every_ui_string_has_english() -> None:
    ui = _ui_dict()
    missing = {}
    for f in ("app.js", "record.js", "index.html", "record.html"):
        lacking = sorted(k for k in _keys_in(WEB_DIR / f) if k not in ui)
        if lacking:
            missing[f] = lacking
    assert not missing, missing


def test_no_untranslated_chinese_literals_in_scripts() -> None:
    """脚本里的中文字面量都要经过 t();注释除外。"""
    import re

    for f in ("app.js", "record.js"):
        for n, line in enumerate((WEB_DIR / f).read_text(encoding="utf-8").splitlines(), 1):
            code = "" if line.strip().startswith("//") else line.split(" // ")[0]
            for m in re.finditer(r'"(?:[^"\\]|\\.)*"', code):
                if re.search(r"[\u4e00-\u9fff]", m.group()):
                    assert re.search(r"(?<![\w.])t\($", code[: m.start()]), f"{f}:{n} {m.group()[:40]}"


def test_english_placeholders_match() -> None:
    import re

    for zh, en in _ui_dict().items():
        assert sorted(re.findall(r"\{\d\}", zh)) == sorted(re.findall(r"\{\d\}", en)), zh


def test_translation_function_is_never_used_as_an_object() -> None:
    """t 是翻译函数。t.name、t.revoked 之类一定是变量名写错(吊销令牌按钮就出过这个问题)。"""
    import re

    for f in WEB_DIR.glob("*.js"):
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("//")[0]
            assert not re.search(r"(?<![\w.$])t\.[A-Za-z_]", code), f"{f.name}:{n} {code.strip()[:80]}"
