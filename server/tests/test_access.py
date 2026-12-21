"""网络接入:局域网开关、服务内重启、Tailscale 开关(本人)、公网地址、添加手机。"""

from __future__ import annotations

import base64
import os
import threading
import time
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from locket_server.admin import OWNER, AdminService, OwnerOnly
from locket_server.app import Runtime, build_runtime
from locket_server.asr import FakeASR
from locket_server.config import ConsentRequired, load_config
from locket_server.network import TailscaleError
from locket_server.service import InvalidInput
from locket_server.store import Principal

AGENT = Principal("claude", frozenset({"read", "admin"}))


class FakeTailscale:
    def __init__(self, url: str | None = None, fail: str | None = None) -> None:
        self.url = url
        self.fail = fail
        self.calls: list[tuple[str, int]] = []

    def status(self, port: int) -> dict[str, Any]:
        return {"installed": True, "running": True, "mode": "serve" if self.url else "off", "url": self.url}

    def enable(self, mode: str, port: int) -> dict[str, Any]:
        if self.fail:
            raise TailscaleError(self.fail)
        self.calls.append((mode, port))
        self.url = "https://mac.ts.net:8443"
        return self.status(port)

    def disable(self, port: int) -> dict[str, Any]:
        self.calls.append(("off", port))
        self.url = None
        return self.status(port)


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("locket_server.status.in_container", lambda: False)
    monkeypatch.setattr("locket_server.admin.in_container", lambda: False)
    monkeypatch.setattr("locket_server.app.in_container", lambda: False)
    yield


@pytest.fixture
def rt() -> Iterator[Runtime]:
    runtime = build_runtime(load_config(), asr=FakeASR(), chat=None)
    yield runtime
    runtime.store.close()


def make_admin(rt: Runtime, ts: FakeTailscale | None = None) -> AdminService:
    return AdminService(rt.store, rt, tailscale=ts or FakeTailscale(), lan=lambda: ["192.168.1.20"])  # type: ignore[arg-type]


def test_access_status(rt: Runtime) -> None:
    st = make_admin(rt).access_status(AGENT)
    assert st["lan_enabled"] is False and st["host"] == "127.0.0.1"
    assert st["lan_urls"][0] == {"ip": "192.168.1.20", "base": "http://192.168.1.20:8765", "ws": "ws://192.168.1.20:8765/ws/audio",
                                 "ota": "http://192.168.1.20:8765/xiaozhi/ota/"}  # fmt: skip
    assert st["https_url"] is None and st["phone_url"] is None


def test_lan_toggle_needs_owner_and_restart(rt: Runtime, tmp_path: Path) -> None:
    admin = make_admin(rt)
    with pytest.raises(OwnerOnly):
        admin.set_lan_access(AGENT, True)
    result = admin.set_lan_access(OWNER, True)
    assert result["restart_needed"] == ["监听地址和端口"]
    assert tomllib.loads((tmp_path / "data" / "locket.toml").read_text(encoding="utf-8"))["server"]["host"] == "0.0.0.0"
    assert admin.access_status(AGENT)["lan_enabled"] is True


def test_lan_toggle_locked_by_env(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCKET_SERVER_HOST", "0.0.0.0")
    with pytest.raises(InvalidInput, match="环境变量"):
        make_admin(rt).set_lan_access(OWNER, False)


def test_docker_host_address_controls_pairing(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("locket_server.admin.in_container", lambda: True)
    monkeypatch.setenv("LOCKET_SERVER_HOST", "0.0.0.0")
    rt.apply(load_config())
    rt.started_with = rt.cfg
    admin = make_admin(rt)

    assert admin.access_status(OWNER)["lan_urls"] == []
    assert admin.access_status(OWNER)["xiaozhi_setup_bases"] == []
    with pytest.raises(OwnerOnly):
        admin.set_docker_lan_url(AGENT, "http://192.168.1.35:18765")
    with pytest.raises(InvalidInput, match="宿主机"):
        admin.set_docker_lan_url(OWNER, "http://localhost:8765")
    with pytest.raises(InvalidInput, match="宿主机"):
        admin.set_docker_lan_url(OWNER, "http://192.168.1.35:18765/extra")

    host_url = "http://192.168.1.35:18765"
    assert admin.set_docker_lan_url(OWNER, host_url + "/")["restart_needed"] == []
    assert load_config().docker_lan_url == host_url
    admin.require_access_authentication(OWNER)
    admin.set_public_url(OWNER, "https://locket.example.com")
    st = admin.access_status(OWNER)
    assert st["xiaozhi_setup_bases"] == [host_url, "https://locket.example.com"]
    assert st["lan_urls"][0]["ws"] == "ws://192.168.1.35:18765/ws/audio"
    assert admin.create_device_setup(OWNER, host_url)["url"].startswith(host_url + "/xiaozhi/setup/")
    with pytest.raises(InvalidInput):
        admin.create_device_setup(OWNER, "http://192.168.1.20:8765")

    admin.set_docker_lan_url(OWNER, "")
    assert admin.access_status(OWNER)["xiaozhi_setup_bases"] == ["https://locket.example.com"]
    with pytest.raises(InvalidInput, match="宿主机"):
        admin.set_tailscale(OWNER, "serve")


def test_docker_lan_url_environment_override(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    admin = make_admin(rt)
    with pytest.raises(InvalidInput, match="Docker"):
        admin.set_docker_lan_url(OWNER, "http://locket-host.local:8765")
    monkeypatch.setenv("LOCKET_ACCESS_DOCKER_LAN_URL", "http://locket-host.local:18765")
    monkeypatch.setenv("LOCKET_SERVER_HOST", "0.0.0.0")
    rt.apply(load_config())
    assert admin.access_status(OWNER)["docker_lan_url"] == ""
    monkeypatch.setattr("locket_server.admin.in_container", lambda: True)
    st = admin.access_status(OWNER)
    assert st["docker_lan_locked"] is True
    assert st["xiaozhi_setup_bases"] == ["http://locket-host.local:18765"]
    with pytest.raises(InvalidInput, match="LOCKET_ACCESS_DOCKER_LAN_URL"):
        admin.set_docker_lan_url(OWNER, "")


def test_restart(rt: Runtime) -> None:
    admin = make_admin(rt)
    with pytest.raises(InvalidInput, match="终端"):
        admin.restart(OWNER)  # 测试里没有重启能力
    called: list[bool] = []
    rt.restart_hook = lambda: called.append(True)
    assert admin.restart(OWNER)["restarting"] and called and rt.restart_requested
    with pytest.raises(OwnerOnly):
        admin.restart(AGENT)


def test_tailscale_toggle(rt: Runtime) -> None:
    ts = FakeTailscale()
    admin = make_admin(rt, ts)
    with pytest.raises(OwnerOnly):
        admin.set_tailscale(AGENT, "serve")
    with pytest.raises(ConsentRequired):
        admin.set_tailscale(OWNER, "funnel")
    admin.set_tailscale(OWNER, "serve")
    assert ts.calls == [("serve", 8765)]
    st = admin.access_status(AGENT)
    assert st["https_url"] == "https://mac.ts.net:8443" and st["phone_url"] == "https://mac.ts.net:8443/record"
    with pytest.raises(InvalidInput, match="require_token"):
        admin.set_tailscale(OWNER, "funnel", confirm=True)
    admin.require_access_authentication(OWNER)
    admin.set_tailscale(OWNER, "funnel", confirm=True)
    admin.set_tailscale(OWNER, "off")
    assert ts.calls[-1] == ("off", 8765)
    assert [e["action"] for e in admin.admin_log(OWNER)][:4] == [
        "set_tailscale", "set_tailscale", "require_access_authentication", "set_tailscale",
    ]


def test_tailscale_error_surfaces(rt: Runtime) -> None:
    with pytest.raises(InvalidInput, match="Funnel"):
        admin = make_admin(rt, FakeTailscale(fail="没有 Funnel 权限"))
        admin.require_access_authentication(OWNER)
        admin.set_tailscale(OWNER, "funnel", confirm=True)


def test_public_url(rt: Runtime) -> None:
    admin = make_admin(rt)
    with pytest.raises(InvalidInput):
        admin.set_public_url(OWNER, "http://insecure.example.com")
    with pytest.raises(InvalidInput, match="令牌鉴权"):
        admin.set_public_url(OWNER, "https://locket.example.com/")
    admin.require_access_authentication(OWNER)
    with pytest.raises(InvalidInput):
        admin.set_public_url(OWNER, "https://user:password@locket.example.com")
    admin.set_public_url(OWNER, "https://locket.example.com/")
    assert rt.cfg.public_url == "https://locket.example.com"
    assert admin.access_status(AGENT)["https_url"] == "https://locket.example.com"


def test_add_phone(rt: Runtime) -> None:
    admin = make_admin(rt)
    with pytest.raises(InvalidInput, match="HTTPS"):
        admin.add_phone(OWNER, "iphone")
    admin.require_access_authentication(OWNER)
    admin.set_public_url(OWNER, "https://locket.example.com")
    with pytest.raises(OwnerOnly):
        admin.add_phone(AGENT, "iphone")
    base = "https://locket.example.com"
    with pytest.raises(OwnerOnly):
        admin.phone_return_qr(AGENT, base)
    with pytest.raises(InvalidInput):
        admin.phone_return_qr(OWNER, "https://other.invalid")
    from locket_server.admin import _qr_data_uri
    assert admin.phone_return_qr(OWNER, base)["qr"] == _qr_data_uri(base + "/record")
    r = admin.add_phone(OWNER, "iphone")
    assert r["name"] == "phone-iphone"
    assert r["url"].startswith("https://locket.example.com/record#pair=")
    secret = r["url"].split("#pair=")[1]
    assert rt.store.claim_desktop_pairing_link(secret) is None
    claimed = rt.store.claim_desktop_pairing_link(secret, phone=True)
    assert claimed and rt.store.claim_desktop_pairing_link(secret, phone=True) is None
    config = rt.store.issue_desktop_recorder_config(**claimed, require_token=True)
    principal = rt.store.verify_token(config["recording_token"])
    assert principal and principal.scopes == frozenset({"transcript:write"})
    svg = base64.b64decode(r["qr"].split(",", 1)[1]).decode("utf-8")
    assert r["qr"].startswith("data:image/svg+xml;base64,") and "<svg" in svg
    assert 'xmlns="http://www.w3.org/2000/svg"' in svg  # 作为 <img> 单独加载时必须有命名空间
    with pytest.raises(InvalidInput, match="名称已被使用"):
        admin.add_phone(OWNER, "iphone")
    rt.store.revoke_token("phone-iphone")
    assert admin.add_phone(OWNER, "iphone")["name"] == "phone-iphone-2"
    link = admin.add_phone(OWNER, "")
    assert link["name"] == "phone"
    claimed = rt.store.claim_desktop_pairing_link(link["url"].split("#pair=")[1], phone=True)
    rt.store.issue_desktop_recorder_config(**claimed, require_token=True)
    rt.store.revoke_token("phone")
    assert admin.add_phone(OWNER, "")["name"] == "phone-2"  # 吊销后名称仍被占用
    with pytest.raises(InvalidInput):
        admin.add_phone(OWNER, "bad name!")


def test_serve_restarts_in_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """真实启动 serve 循环:请求重启后用新配置(新端口)重新监听,再正常停止。"""
    import socket

    from locket_server import cli

    def free_port() -> int:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])

    p1, p2 = free_port(), free_port()
    (tmp_path / "locket.toml").write_text(f"[server]\nport = {p1}\n[speaker]\nenabled = false\n", encoding="utf-8")
    monkeypatch.setattr("locket_server.app.build_asr", lambda cfg: FakeASR())
    monkeypatch.setattr("locket_server.app.build_chat_client", lambda cfg: None)
    runtimes: list[Runtime] = []
    real_build = build_runtime

    def tracking(*a: Any, **k: Any) -> Runtime:
        runtime = real_build(*a, **k)
        runtimes.append(runtime)
        return runtime

    monkeypatch.setattr("locket_server.app.build_runtime", tracking)
    result: list[int] = []
    thread = threading.Thread(target=lambda: result.append(cli._serve_loop(
        cli.build_parser().parse_args(["serve", "--source", "network"]), load_config(), "测试", [])), daemon=True)
    thread.start()

    def wait_up(port: int) -> httpx.Response:
        for _ in range(100):
            try:
                return httpx.get(f"http://127.0.0.1:{port}/api/status", timeout=1, trust_env=False)  # 不走系统代理
            except httpx.HTTPError:
                time.sleep(0.1)
        raise AssertionError(f"端口 {port} 没有启动")

    assert wait_up(p1).status_code == 200
    (tmp_path / "locket.toml").write_text(f"[server]\nport = {p2}\n[speaker]\nenabled = false\n", encoding="utf-8")
    r = httpx.post(f"http://localhost:{p1}/api/admin/restart", headers={"X-Locket-Admin": "1"}, timeout=5, trust_env=False)
    assert r.status_code == 200 and r.json()["restarting"]
    assert wait_up(p2).status_code == 200
    assert len(runtimes) == 2
    monkeypatch.setattr("locket_server.admin.in_container", lambda: False)
    stopped = httpx.post(f"http://127.0.0.1:{p2}/api/admin/desktop/shutdown",
                         headers={"X-Locket-Admin": "1"}, timeout=5, trust_env=False)
    assert stopped.status_code == 200 and stopped.json()["stopping"]
    thread.join(10)
    assert result == [0]


def test_startup_retries_only_database_contention(monkeypatch):
    import sqlite3
    from locket_server.cli import _start_runtime
    waits = []
    monkeypatch.setattr("time.sleep", waits.append)

    def build(cfg, **kwargs):
        if len(waits) < 2:
            err = sqlite3.OperationalError("busy")
            err.sqlite_errorcode = sqlite3.SQLITE_BUSY
            raise err
        return cfg

    assert _start_runtime(build, "ready", None) == "ready"
    assert waits == [1, 3]

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("broken")

    with pytest.raises(sqlite3.OperationalError):
        _start_runtime(broken, None, None)
    assert waits == [1, 3]
