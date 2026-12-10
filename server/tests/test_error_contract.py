"""接口错误契约(需求 28.1、28.2、28.3):稳定错误码、重试标记、录音状态接口字段。"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mcp import Client

from locket_server import __version__
from locket_server.admin import AdminService
from locket_server.app import Runtime, build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.config import load_config
from locket_server.errors import STATUS_CODES, error_body
from locket_server.mcp_server import build_mcp
from locket_server.service import MemoryService
from locket_server.store import Principal, Store
from locket_server.timeutil import utcnow

W = {"X-Locket-Admin": "1"}


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.admin.in_container", lambda: False)
    monkeypatch.setattr("locket_server.app.in_container", lambda: False)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)
    (tmp_path / "locket.toml").write_text("[speaker]\nenabled = false\n", encoding="utf-8")
    yield


@pytest.fixture
def rt() -> Iterator[Runtime]:
    runtime = build_runtime(load_config(), asr=FakeASR(), chat=None)
    runtime.admin = AdminService(runtime.store, runtime)  # type: ignore[arg-type]
    yield runtime
    runtime.store.close()


def local(rt: Runtime) -> TestClient:
    return TestClient(create_app(rt), base_url="http://localhost:8765", client=("127.0.0.1", 1))


def remote(rt: Runtime) -> TestClient:
    return TestClient(create_app(rt), base_url="http://192.168.1.5:8765", client=("192.168.1.9", 1))


def test_error_body_shape_and_retry_defaults() -> None:
    assert error_body("invalid_input", "ids 应为字符串列表") == {
        "error": "ids 应为字符串列表",
        "code": "invalid_input",
        "retry": False,
    }
    rich = error_body("permission_denied", "没有 admin 权限", params={"scope": "admin"}, status=403)
    assert rich["params"] == {"scope": "admin"} and rich["retry"] is False
    assert error_body("service_unavailable", "稍后重试", status=503)["retry"] is True
    assert error_body("recording_paused", "已暂停", status=503)["retry"] is False
    assert STATUS_CODES[403] == "permission_denied" and STATUS_CODES[503] == "service_unavailable"


def test_admin_errors_carry_code_retry_and_legacy_fields(rt: Runtime) -> None:
    c, r = local(rt), remote(rt)

    missing = c.post("/api/admin/forget", json={"ids": []})
    assert missing.status_code == 403
    assert missing.json()["code"] == "csrf_header_missing"
    assert missing.json()["retry"] is False
    assert missing.headers["X-Locket-Retry"] == "no"

    cross = c.post("/api/admin/forget", headers=W | {"Origin": "http://evil.example"}, json={"ids": []})
    assert (cross.status_code, cross.json()["code"]) == (403, "cross_origin_denied")

    rebind = c.get("/api/admin/session", headers={"Host": "evil.example"})
    assert (rebind.status_code, rebind.json()["code"]) == (403, "host_not_allowed")

    bad_json = c.post("/api/admin/forget", headers=W, content="{")
    assert (bad_json.status_code, bad_json.json()["code"]) == (400, "invalid_json")

    bad_ids = c.post("/api/admin/forget", headers=W, json={"ids": "x"})
    assert (bad_ids.status_code, bad_ids.json()["code"]) == (400, "invalid_input")
    assert "ids" in bad_ids.json()["error"]

    too_big = c.post("/api/admin/forget", headers=W, content=b"x" * (64 * 1024 + 10))
    assert (too_big.status_code, too_big.json()["code"]) == (413, "payload_too_large")

    anonymous = r.get("/api/admin/session")
    assert anonymous.status_code == 401
    assert anonymous.json()["code"] == "token_required"
    assert anonymous.json()["need_token"] is True  # 旧字段保留一个版本

    read_only = rt.store.add_token("reader", ["read"])
    no_admin = r.get("/api/admin/session", headers={"Authorization": f"Bearer {read_only}"})
    assert (no_admin.status_code, no_admin.json()["code"]) == (403, "permission_denied")

    ops = rt.store.add_token("ops", ["admin", "read"])
    owner_only = r.post(
        "/api/admin/forget_range",
        headers=W | {"Authorization": f"Bearer {ops}"},
        json={"since": "2026-01-01", "until": "2026-01-02"},
    )
    assert owner_only.status_code == 403
    assert owner_only.json()["code"] == "owner_only"
    assert owner_only.json()["owner_only"] is True  # 旧字段保留一个版本


def test_dashboard_errors_carry_code(rt: Runtime) -> None:
    r = remote(rt)
    denied = r.get("/api/memories")
    assert denied.status_code == 401
    assert denied.json()["code"] == "token_required"
    assert "read" in denied.json()["error"]

    token = rt.store.add_token("dash", ["read"])
    auth = {"Authorization": f"Bearer {token}"}
    bad_limit = r.get("/api/memories?limit=0", headers=auth)
    assert bad_limit.status_code == 422
    assert bad_limit.json()["code"] == "invalid_input"

    bad_date = r.get("/api/day?date=not-a-date", headers=auth)
    assert bad_date.status_code == 400
    assert bad_date.json()["code"] == "invalid_input"
    assert bad_date.json()["retry"] is False


def test_recording_channel_keeps_legacy_header_and_adds_code(rt: Runtime) -> None:
    c = local(rt)
    token = rt.store.add_token("phone", ["transcript:write"], client="phone")
    headers = {
        "Authorization": f"Bearer {token}",
        "Recording-Id": "a" * 24,
        "Recorded-At-Ms": str(int((utcnow() - timedelta(seconds=30)).timestamp() * 1000)),
    }
    upload = "/api/recordings?client=phone"

    invalid = c.post(upload, headers=headers | {"Recording-Id": "bad"}, content=bytes(3200))
    assert invalid.status_code == 400
    assert invalid.headers["X-Locket-Error"] == "invalid_recording"  # 旧客户端只读这个头
    assert invalid.headers["X-Locket-Retry"] == "no"
    body = invalid.json()
    assert body["code"] == "invalid_recording" and body["retry"] is False and body["error"]

    unauthorized = c.get("/api/recordings/status?client=phone&capture=on")
    assert unauthorized.status_code == 401
    assert unauthorized.headers["X-Locket-Error"] == "recording_unauthorized"
    assert unauthorized.json()["code"] == "recording_unauthorized"

    rt.ingest.set_paused("phone", True)
    paused = c.post(upload, headers=headers, content=bytes(3200))
    assert paused.status_code == 503
    assert paused.headers["X-Locket-Error"] == "recording_paused"
    assert paused.json()["code"] == "recording_paused"
    assert paused.json()["retry"] is False  # 服务端明确暂停,重试没有意义
    assert "X-Locket-Retry" not in paused.headers

def test_recording_messages_follow_accept_language(rt: Runtime) -> None:
    c = local(rt)
    token = rt.store.add_token("phone", ["transcript:write"], client="phone")
    headers = {"Authorization": f"Bearer {token}", "Recording-Id": "bad"}
    upload = "/api/recordings?client=phone"
    zh = c.post(upload, headers=headers, content=bytes(3200)).json()
    en = c.post(upload, headers=headers | {"Accept-Language": "en-US,en;q=0.9"}, content=bytes(3200)).json()
    assert zh["code"] == en["code"] == "invalid_recording"
    assert zh["error"] == "录音数据无效" and en["error"] == "Invalid recording data"


def test_recording_status_reports_version_time_and_pause_reason(rt: Runtime) -> None:
    c = local(rt)
    token = rt.store.add_token("phone", ["transcript:write"], client="phone")
    auth = {"Authorization": f"Bearer {token}"}
    path = "/api/recordings/status?client=phone&capture=on"

    ready = c.get(path, headers=auth).json()
    assert ready["ready"] is True
    assert ready["paused_reason"] is None
    assert ready["version"] == __version__
    assert ready["source_name"] == "phone"  # 不再只给手机,所有客户端都能拿到
    assert ready["timezone"]
    assert datetime.fromisoformat(ready["server_time"]).utcoffset() is not None
    assert abs(ready["server_time_ms"] / 1000 - time.time()) < 60

    desktop = c.get("/api/recordings/status").json()
    assert desktop["source_name"].startswith("recorder-local-")

    rt.ingest.set_paused("phone", True)
    paused = c.get(path, headers=auth)
    assert paused.status_code == 503  # 旧客户端靠状态码判断
    body = paused.json()
    assert body["ready"] is False
    assert body["paused_reason"] == "paused"
    assert body["code"] == "recording_paused"
    assert body["source_name"] == "phone" and body["version"] == __version__


async def test_mcp_tool_errors_carry_code(tmp_path: Path) -> None:
    store = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    try:
        service = MemoryService(store, utcnow().astimezone().tzinfo)  # type: ignore[arg-type]
        mcp = build_mcp(service, store.verify_token, Principal("t", frozenset({"read"})))
        async with Client(mcp) as client:
            denied = await client.call_tool("report", {"items": [{"type": "note", "statement": "x"}]})
            assert denied.is_error and "[permission_denied]" in denied.content[0].text
            invalid = await client.call_tool("query_facts", {"since": "not-a-date"})
            assert invalid.is_error and "[invalid_input]" in invalid.content[0].text
    finally:
        store.close()
