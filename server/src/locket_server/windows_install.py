"""Per-user Windows registration. Uninstall runs in the base Python outside .venv."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

SERVER = Path(__file__).resolve().parents[2]
UNINSTALL = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"


def key_name(server: Path) -> str:
    suffix = hashlib.sha256(os.fsencode(str(server).casefold())).hexdigest()[:20]
    return UNINSTALL + "\\LocketServer-" + suffix


def managed(server: Path) -> bool:
    return (server.name == "server" and (server.parent / ".locket-install").is_file()
            and not (server.parent / ".git").exists()
            and (server / "src/locket_server/windows_install.py").is_file())


def register() -> None:
    if sys.platform != "win32" or not managed(SERVER):
        return
    import winreg

    from . import __version__

    python = Path(sys.base_prefix) / "pythonw.exe"
    if not python.is_file() or python.is_relative_to(SERVER):
        raise OSError("Cannot locate base pythonw.exe")
    command = subprocess.list2cmdline([str(python), "-I", "-S", str(Path(__file__).resolve()), "--uninstall"])
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_name(SERVER)) as key:
        for name, value in {
            "DisplayName": f"Locket Server ({SERVER.parent})",
            "DisplayVersion": __version__,
            "InstallLocation": str(SERVER.parent),
            "UninstallString": command,
        }.items():
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)


# Use only the scheduled task and detached recorder process belonging to this installation.
_STOP = r"""
$ErrorActionPreference = 'Stop'
$server = $env:LOCKET_UNINSTALL_SERVER
$python = Join-Path $server '.venv\Scripts\python.exe'
$task = Get-ScheduledTask -TaskPath '\' | Where-Object TaskName -eq 'Locket'
if ($task -and $task.Actions.Count -eq 1 -and $task.Actions[0].WorkingDirectory -eq $server -and
    $task.Actions[0].Execute -eq (Join-Path $server '.venv\Scripts\pythonw.exe') -and
    $task.Actions[0].Arguments -like '*-m locket_server serve --no-browser*') {
    if ($task.State -eq 'Running') { Stop-ScheduledTask -InputObject $task }
    Unregister-ScheduledTask -InputObject $task -Confirm:$false
}
$processes = Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'"
foreach ($p in $processes) {
    if ($p.CommandLine -notlike '*-m locket_server serve --no-browser*') { continue }
    $parent = $processes | Where-Object ProcessId -eq $p.ParentProcessId
    $allowed = @($python, (Join-Path $server '.venv\Scripts\pythonw.exe'))
    if ($p.ExecutablePath -notin $allowed -and $parent.ExecutablePath -notin $allowed) { continue }
    $proc = Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue
    if ($proc -and [Math]::Abs(($proc.StartTime - $p.CreationDate).TotalMilliseconds) -lt 1) {
        $proc.Kill()
        [void]$proc.WaitForExit(10000)
    }
}
Start-Sleep -Milliseconds 500
if (Get-Process | Where-Object { $_.Path -and $_.Path.StartsWith($server + '\.venv\', [StringComparison]::OrdinalIgnoreCase) }) {
    throw 'Close foreground Locket and MCP sessions first.'
}
$link = Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'Locket.lnk'
if (Test-Path -LiteralPath $link) {
    $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
    if ($shortcut.TargetPath -eq (Join-Path $server '.venv\Scripts\pythonw.exe') -and
        $shortcut.Arguments -eq '-m locket_server.desktop_launch') {
        Remove-Item -LiteralPath $link
    }
}
"""


def remove_program(server: Path, shim: Path) -> None:
    if not managed(server):
        raise ValueError("Not a Locket installation")
    for directory in (server / "src", server / ".venv", server / "src/locket_server"):
        if directory.resolve() != directory:
            raise ValueError(f"Unexpected link: {directory}")
    expected = f'pushd "{server}"'.encode("ascii", "replace")
    if shim.is_file() and shim.read_bytes().splitlines()[:2] == [b"@echo off", expected]:
        shim.unlink()
    for name in ("pyproject.toml", "uv.lock", "locket.example.toml"):
        (server / name).unlink(missing_ok=True)
    (server.parent / ".locket-recorder-ready").unlink(missing_ok=True)
    if (server / ".venv").exists():
        shutil.rmtree(server / ".venv")
    shutil.rmtree(server / "src/locket_server")


def uninstall() -> None:
    import ctypes
    import winreg

    show = ctypes.windll.user32.MessageBoxW
    zh = ctypes.windll.kernel32.GetUserDefaultUILanguage() & 1023 == 4
    question = ("卸载此后端？请先备份、退出录音客户端并关闭前台服务和 MCP。将停止本机后台服务，保留数据、配置和模型。"
                if zh else "Uninstall this server? Back up first and close Recorder, foreground and MCP sessions. "
                "Stops the background server. Keeps data, settings and models.")
    if show(None, f"{question}\n\n{SERVER.parent}", "Locket Server", 0x124) != 6:
        return
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_name(SERVER)) as key:
            if not managed(SERVER) or winreg.QueryValueEx(key, "InstallLocation")[0] != str(SERVER.parent):
                raise ValueError("Installation path mismatch")
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", _STOP],
                       env={**os.environ, "LOCKET_UNINSTALL_SERVER": str(SERVER)},
                       creationflags=subprocess.CREATE_NO_WINDOW, check=True, timeout=60)
        remove_program(SERVER, Path.home() / ".local/bin/locket.cmd")
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key_name(SERVER))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        msg = "卸载未完成。请关闭 Locket 相关进程后重试。" if zh else "Uninstall incomplete. Close Locket processes and retry."
        show(None, f"{msg}\n{str(exc)[:180]}", "Locket Server", 16)
        return
    show(None, ("已卸载。保留目录" if zh else "Uninstalled. Retained folder") + f"\n{SERVER.parent}", "Locket Server", 64)


if __name__ == "__main__":
    if sys.argv[1:] == ["--uninstall"]:
        uninstall()
    else:
        register()
