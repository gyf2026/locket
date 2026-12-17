"""Installer-created shortcuts for the local web console."""

from __future__ import annotations

import os
import plistlib
import shlex
import struct
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

SERVER = Path(__file__).resolve().parents[2]
LOGO = Path(__file__).with_name("web") / "locket-squirrel.png"


def install_mac(desktop: Path, server: Path) -> None:
    app = desktop / "Locket.app"
    if app.exists() or app.is_symlink():
        return
    contents = app / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    (contents / "Resources").mkdir()
    (contents / "Info.plist").write_bytes(plistlib.dumps({
        "CFBundleExecutable": "Locket", "CFBundleIconFile": "Locket.icns",
        "CFBundleIdentifier": "com.locket.console", "CFBundleName": "Locket",
        "CFBundlePackageType": "APPL", "LSUIElement": True,
    }))
    png = LOGO.read_bytes()
    icon = struct.pack(">4sI4sI", b"icns", len(png) + 16, b"ic07", len(png) + 8) + png
    (contents / "Resources/Locket.icns").write_bytes(icon)
    script = contents / "MacOS/Locket"
    script.write_text(f"#!/bin/sh\ncd {shlex.quote(str(server))} || exit 1\n"
                      "export PATH=\"$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH\"\n"
                      "exec .venv/bin/python -m locket_server.desktop_launch\n")
    script.chmod(0o755)


def install() -> None:
    if sys.platform == "darwin":
        desktop = Path.home() / "Desktop"
        if desktop.is_dir():
            install_mac(desktop, SERVER)
    elif sys.platform == "win32":
        png = LOGO.read_bytes()
        icon = struct.pack("<HHHBBBBHHII", 0, 1, 1, 128, 128, 0, 0, 1, 32, len(png), 22)
        (SERVER / ".venv/locket.ico").write_bytes(icon + png)


def restore_after_update() -> None:
    """Only installer-managed desktop deployments get a missing console shortcut."""
    if sys.platform not in ("win32", "darwin") or not (SERVER.parent / ".locket-install").is_file():
        return
    if (SERVER.parent / ".git").exists():
        return
    if sys.platform == "darwin":
        if (SERVER / ".venv/bin/python").is_file():
            install()
        return
    if not (SERVER / ".venv/Scripts/pythonw.exe").is_file():
        return
    install()
    script = r"""
$ErrorActionPreference = 'Stop'
$desktop = [Environment]::GetFolderPath('DesktopDirectory')
if (!$desktop) { exit 0 }
$link = Join-Path $desktop 'Locket.lnk'
if (Test-Path -LiteralPath $link) { exit 0 }
$server = $env:LOCKET_SHORTCUT_SERVER
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
$s.TargetPath = Join-Path $server '.venv\Scripts\pythonw.exe'
$s.Arguments = '-m locket_server.desktop_launch'
$s.WorkingDirectory = $server
$s.Description = 'Locket'
$s.IconLocation = (Join-Path $server '.venv\locket.ico') + ',0'
$s.Save()
"""
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
                   env={**os.environ, "LOCKET_SHORTCUT_SERVER": str(SERVER)}, check=True,
                   stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW, timeout=10)


def ready(port: int) -> bool | None:
    """False means no listener. None means retry without starting another backend."""
    from .autostart import port_is_free
    import httpx

    try:
        response = httpx.get(f"http://127.0.0.1:{port}/", trust_env=False, timeout=1)
    except httpx.ConnectTimeout:
        # Windows can take longer than the probe timeout to report a closed port.
        return False if port_is_free(port) else None
    except httpx.ConnectError:
        return False
    except (httpx.TimeoutException, httpx.ReadError, httpx.RemoteProtocolError):
        return None
    if response.status_code != 200 or "<title>Locket</title>" not in response.text:
        raise RuntimeError(f"Port {port} is in use. / 端口 {port} 已被其他服务占用。")
    return True


def launch() -> None:
    from .config import load_config

    port = load_config().server.port
    deadline = time.monotonic() + 120
    child = None
    while True:
        state = ready(port)
        if state is True:
            break
        if child is not None and child.poll() is not None and state is False:
            raise RuntimeError("Locket failed to start. / 后端启动失败，请检查配置和端口。")
        if time.monotonic() >= deadline:
            raise RuntimeError(f"Locket did not respond on port {port}. / 后端在 120 秒内未就绪，请检查端口 {port} 和服务日志。")
        if state is False and child is None:
            windows = sys.platform == "win32"
            python = Path(sys.executable)
            if windows and python.with_name("pythonw.exe").is_file():
                python = python.with_name("pythonw.exe")
            child = subprocess.Popen(
                [str(python), "-m", "locket_server", "serve", "--no-browser"],
                cwd=SERVER, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=not windows, creationflags=subprocess.CREATE_NO_WINDOW if windows else 0,
            )
        time.sleep(0.5)
    webbrowser.open(f"http://127.0.0.1:{port}/#/console/overview")


if __name__ == "__main__":
    if sys.argv[1:] == ["--install"]:
        install()
    else:
        try:
            launch()
        except Exception as exc:
            if sys.platform == "win32":
                import ctypes
                ctypes.windll.user32.MessageBoxW(None, str(exc), "Locket", 16)
            elif sys.platform == "darwin":
                subprocess.run(["/usr/bin/osascript", "-e", "on run argv", "-e",
                                'display alert "Locket" message (item 1 of argv)', "-e", "end run", str(exc)])
            else:
                raise
