"""网络接入:本机局域网地址;通过 Tailscale 命令行开启 HTTPS 访问(Serve 只对自己的 tailnet,Funnel 对公网)。

只使用 HTTPS 端口 8443,不用 443,也不执行 reset:用户可能已经用 Tailscale Serve 发布了别的服务,Locket 不能覆盖。
"""

from __future__ import annotations

import ipaddress
import json
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .config import in_container

HTTPS_PORT = 8443
COMMAND_TIMEOUT_S = 20
TAILSCALE_CGNAT = ipaddress.ip_network("100.64.0.0/10")
CANDIDATES = {
    "darwin": [Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale"), Path("/usr/local/bin/tailscale")],
    "win32": [Path(r"C:\Program Files\Tailscale\tailscale.exe")],
}

Runner = Callable[[list[str]], str]


class TailscaleError(Exception):
    """Tailscale 不可用或命令失败。消息可以直接显示给用户。"""


# ---- 局域网地址 ----


def lan_addresses() -> list[str]:
    """本机的局域网 IPv4 地址,出口地址排在前面。"""
    found: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # UDP connect 不发包,只是让系统选出口地址
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        found += [str(info[4][0]) for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    return filter_lan(found)


def filter_lan(addresses: list[str]) -> list[str]:
    """只保留私有网段地址,去掉回环、链路本地和 Tailscale 地址,去重并保持顺序。"""
    result: list[str] = []
    for text in addresses:
        try:
            addr = ipaddress.ip_address(text)
        except ValueError:
            continue
        if addr.version != 4 or addr.is_loopback or addr.is_link_local or addr in TAILSCALE_CGNAT:
            continue
        if addr.is_private and text not in result:
            result.append(text)
    return result


# ---- Tailscale ----


def find_tailscale() -> str | None:
    if in_container():
        return None
    found = shutil.which("tailscale")
    if found:
        return found
    for path in CANDIDATES.get(sys.platform, []):
        if path.is_file():
            return str(path)
    return None


def _run(binary: str) -> Runner:
    def run(args: list[str]) -> str:
        try:
            done = subprocess.run(
                [binary, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=COMMAND_TIMEOUT_S, stdin=subprocess.DEVNULL,
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            raise TailscaleError(f"tailscale {args[0]} 超过 {COMMAND_TIMEOUT_S} 秒没有完成") from None
        except OSError as err:
            raise TailscaleError(f"无法运行 tailscale: {err}") from None
        if done.returncode != 0:
            message = (done.stderr or done.stdout).strip().splitlines()
            raise TailscaleError("tailscale 报错: " + " ".join(message)[:400])
        return done.stdout

    return run


class Tailscale:
    def __init__(self, binary: str | None = "auto", runner: Runner | None = None) -> None:
        self.binary = find_tailscale() if binary == "auto" else binary
        self._runner = runner or (_run(self.binary) if self.binary else None)

    def _cmd(self, args: list[str]) -> str:
        if self._runner is None:
            raise TailscaleError("没有找到 Tailscale。请先安装并登录:https://tailscale.com/download")
        return self._runner(args)

    def _json(self, args: list[str]) -> dict[str, Any]:
        text = self._cmd(args).strip()
        try:
            data = json.loads(text) if text else {}
        except ValueError:
            raise TailscaleError("tailscale 返回的不是 JSON") from None
        return data if isinstance(data, dict) else {}

    def status(self, local_port: int) -> dict[str, Any]:
        result: dict[str, Any] = {"installed": self.binary is not None, "running": False, "dns_name": None,
                                  "mode": "off", "url": None, "funnel_allowed": False, "port": HTTPS_PORT}  # fmt: skip
        if self._runner is None:
            return result
        node = self._json(["status", "--json"])
        self_node = node.get("Self") or {}
        result["running"] = node.get("BackendState") == "Running"
        result["dns_name"] = str(self_node.get("DNSName") or "").rstrip(".") or None
        result["funnel_allowed"] = "funnel" in (self_node.get("Capabilities") or [])
        if not result["running"] or not result["dns_name"]:
            return result
        result["mode"] = self._mode(self._json(["serve", "status", "--json"]), result["dns_name"], local_port)
        if result["mode"] in {"serve", "funnel"}:
            result["url"] = f"https://{result['dns_name']}:{HTTPS_PORT}"
        return result

    @staticmethod
    def _mode(serve: dict[str, Any], dns: str, local_port: int) -> str:
        key = f"{dns}:{HTTPS_PORT}"
        handler = ((serve.get("Web") or {}).get(key) or {}).get("Handlers", {}).get("/") or {}
        proxy = str(handler.get("Proxy") or "")
        if not proxy and not (serve.get("Web") or {}).get(key):
            return "off"
        if proxy.rstrip("/") not in {f"http://127.0.0.1:{local_port}", f"http://localhost:{local_port}"}:
            return "other"
        return "funnel" if (serve.get("AllowFunnel") or {}).get(key) else "serve"

    def enable(self, mode: str, local_port: int) -> dict[str, Any]:
        if mode not in {"serve", "funnel"}:
            raise TailscaleError("mode 只能是 serve 或 funnel")
        st = self._ready(local_port)
        if mode == "funnel" and not st["funnel_allowed"]:
            raise TailscaleError("你的 tailnet 没有给这台设备开启 Funnel 权限。请在 Tailscale 管理后台的访问策略里允许 funnel。")
        if st["mode"] == mode:
            return st
        if st["mode"] in {"serve", "funnel"}:
            self._off(st["mode"])
        self._cmd([mode, "--bg", "--yes", f"--https={HTTPS_PORT}", f"http://127.0.0.1:{local_port}"])
        return self.status(local_port)

    def disable(self, local_port: int) -> dict[str, Any]:
        st = self._ready(local_port)
        if st["mode"] in {"serve", "funnel"}:
            self._off(st["mode"])
        return self.status(local_port)

    def _off(self, mode: str) -> None:
        self._cmd([mode, f"--https={HTTPS_PORT}", "off"])

    def _ready(self, local_port: int) -> dict[str, Any]:
        st = self.status(local_port)
        if not st["installed"]:
            raise TailscaleError("没有找到 Tailscale。请先安装并登录:https://tailscale.com/download")
        if not st["running"]:
            raise TailscaleError("Tailscale 没有运行或没有登录。请先打开 Tailscale。")
        if st["mode"] == "other":
            raise TailscaleError(f"Tailscale 的 HTTPS 端口 {HTTPS_PORT} 已经被别的服务使用,Locket 不会覆盖它。")
        return st
