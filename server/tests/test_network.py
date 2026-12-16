"""network.py:局域网地址过滤;Tailscale 状态解析、只操作 8443、不覆盖别人的配置。"""

from __future__ import annotations

import json

import pytest

from locket_server.network import HTTPS_PORT, Tailscale, TailscaleError, filter_lan

DNS = "mac.tail1234.ts.net"


def status_json(running: bool = True, funnel_cap: bool = True) -> str:
    caps = ["https", "funnel"] if funnel_cap else ["https"]
    return json.dumps({"BackendState": "Running" if running else "Stopped",
                       "Self": {"DNSName": DNS + ".", "Capabilities": caps}})  # fmt: skip


def serve_json(port_target: dict[int, str] | None = None, funnel: set[int] | None = None) -> str:
    web = {f"{DNS}:{p}": {"Handlers": {"/": {"Proxy": target}}} for p, target in (port_target or {}).items()}
    data: dict = {"Web": web} if web else {}
    if funnel:
        data["AllowFunnel"] = {f"{DNS}:{p}": True for p in funnel}
    return json.dumps(data)


class FakeRunner:
    def __init__(self, serve: str = "{}", status: str | None = None, fail: str | None = None) -> None:
        self.serve = serve
        self.status = status or status_json()
        self.fail = fail
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str]) -> str:
        self.calls.append(args)
        if args[:2] == ["status", "--json"]:
            return self.status
        if args[:3] in (["serve", "status", "--json"], ["funnel", "status", "--json"]):
            return self.serve
        if self.fail:
            raise TailscaleError(self.fail)
        return ""


def ts(runner: FakeRunner) -> Tailscale:
    return Tailscale(binary="tailscale", runner=runner)


def test_filter_lan() -> None:
    addrs = ["127.0.0.1", "192.168.1.20", "169.254.3.3", "100.64.0.5", "10.0.0.5", "8.8.8.8", "192.168.1.20", "::1"]
    assert filter_lan(addrs) == ["192.168.1.20", "10.0.0.5"]


def test_not_installed() -> None:
    t = Tailscale(binary=None)
    assert t.status(8765)["installed"] is False
    with pytest.raises(TailscaleError, match="没有找到"):
        t.enable("serve", 8765)


def test_status_off_with_other_service_on_443() -> None:
    """用户自己的 443 服务不算 Locket 的。"""
    r = FakeRunner(serve_json({443: "http://127.0.0.1:8642"}))
    st = ts(r).status(8765)
    assert st["running"] and st["dns_name"] == DNS and st["mode"] == "off" and st["funnel_allowed"]
    assert st["url"] is None and 443 not in st["free_ports"] and HTTPS_PORT in st["free_ports"]


def test_status_serve_and_funnel_on_any_port() -> None:
    target = "http://127.0.0.1:8765"
    st = ts(FakeRunner(serve_json({HTTPS_PORT: target}))).status(8765)
    assert st["mode"] == "serve" and st["url"] == f"https://{DNS}:{HTTPS_PORT}" and st["port"] == HTTPS_PORT
    st = ts(FakeRunner(serve_json({10000: target}, funnel={10000}))).status(8765)
    assert st["mode"] == "funnel" and st["port"] == 10000


def test_enable_skips_taken_ports() -> None:
    """Windows 实测:443、8443、10000 都被别的服务占用。Serve 改用 9443;Funnel 没有可用端口时拒绝。"""
    taken = {443: "http://127.0.0.1:8642", 8443: "http://192.168.1.50:23425", 10000: "http://127.0.0.1:8791"}
    r = FakeRunner(serve_json(taken, funnel={8443, 10000}))
    ts(r).enable("serve", 8765)
    assert ["serve", "--bg", "--yes", "--https=9443", "http://127.0.0.1:8765"] in r.calls
    r = FakeRunner(serve_json(taken, funnel={8443, 10000}))
    with pytest.raises(TailscaleError, match="都已经被别的服务使用"):
        ts(r).enable("funnel", 8765)
    assert not any("--bg" in c or "off" in c for c in r.calls)


def test_enable_commands() -> None:
    r = FakeRunner()
    ts(r).enable("serve", 8765)
    assert ["serve", "--bg", "--yes", f"--https={HTTPS_PORT}", "http://127.0.0.1:8765"] in r.calls
    r = FakeRunner()
    ts(r).enable("funnel", 8765)
    assert ["funnel", "--bg", "--yes", f"--https={HTTPS_PORT}", "http://127.0.0.1:8765"] in r.calls


def test_switch_from_serve_on_9443_to_funnel_moves_port() -> None:
    r = FakeRunner(serve_json({8443: "http://127.0.0.1:3000", 9443: "http://127.0.0.1:8765"}))
    ts(r).enable("funnel", 8765)
    mutating = [c for c in r.calls if "status" not in c]
    assert mutating == [["serve", "--https=9443", "off"],
                        ["funnel", "--bg", "--yes", "--https=10000", "http://127.0.0.1:8765"]]  # fmt: skip


def test_switch_from_funnel_to_serve_turns_funnel_off_first() -> None:
    r = FakeRunner(serve_json({HTTPS_PORT: "http://127.0.0.1:8765"}, funnel={HTTPS_PORT}))
    ts(r).enable("serve", 8765)
    mutating = [c for c in r.calls if "status" not in c]
    assert mutating == [["funnel", f"--https={HTTPS_PORT}", "off"],
                        ["serve", "--bg", "--yes", f"--https={HTTPS_PORT}", "http://127.0.0.1:8765"]]  # fmt: skip


def test_disable_only_touches_own_entry() -> None:
    r = FakeRunner(serve_json({443: "http://127.0.0.1:8642", 9443: "http://127.0.0.1:8765"}))
    ts(r).disable(8765)
    mutating = [c for c in r.calls if "status" not in c]
    assert mutating == [["serve", "--https=9443", "off"]]
    assert not any("reset" in c for c in r.calls)


def test_disable_when_off_does_nothing() -> None:
    r = FakeRunner(serve_json({443: "http://127.0.0.1:8642"}))
    ts(r).disable(8765)
    assert [c for c in r.calls if "status" not in c] == []


def test_funnel_without_capability() -> None:
    r = FakeRunner(status=status_json(funnel_cap=False))
    with pytest.raises(TailscaleError, match="Funnel"):
        ts(r).enable("funnel", 8765)


def test_not_running() -> None:
    r = FakeRunner(status=status_json(running=False))
    assert ts(r).status(8765)["running"] is False
    with pytest.raises(TailscaleError, match="没有运行"):
        ts(r).enable("serve", 8765)


def test_command_error_is_reported() -> None:
    r = FakeRunner(fail="serve config denied")
    with pytest.raises(TailscaleError, match="denied"):
        ts(r).enable("serve", 8765)


def test_public_url_must_be_https(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    from locket_server.config import load_config

    monkeypatch.chdir(tmp_path)
    (tmp_path / "locket.toml").write_text('[access]\npublic_url = "https://locket.example.com/"\n', encoding="utf-8")
    assert load_config().public_url == "https://locket.example.com"
    (tmp_path / "locket.toml").write_text('[access]\npublic_url = "http://x.example.com"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="https"):
        load_config()


def test_lan_addresses_when_hostname_lookup_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import MagicMock

    from locket_server import network

    socket = MagicMock()
    socket.socket.return_value.__enter__.return_value.getsockname.return_value = ("192.168.1.20", 1234)
    socket.getaddrinfo.side_effect = OSError("hostname unavailable")
    monkeypatch.setattr(network, "socket", socket)
    assert network.lan_addresses() == ["192.168.1.20"]
