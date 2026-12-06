"""开机自动运行(需求 24.1 到 24.3):只检查生成的文件和要执行的命令,不真正注册。"""

import logging
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

from locket_server.autostart import (
    AutostartError,
    LinuxAutostart,
    MacAutostart,
    WindowsAutostart,
    for_platform,
    run_command,
)
from locket_server.cli import _log_to_file
from locket_server.network import _run as tailscale_runner

PY = Path("/opt/locket/server/.venv/bin/python")
WORK = Path("/opt/locket/server")


class FakeRun:
    """记录命令;按命令前缀返回预设的输出和退出码。"""

    def __init__(self, replies: dict[str, tuple[int, str]] | None = None) -> None:
        self.calls: list[list[str]] = []
        self.replies = replies or {}

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        joined = " ".join(args)
        code, out = next((v for k, v in self.replies.items() if joined.startswith(k)), (0, ""))
        return subprocess.CompletedProcess(args, code, out, "")


def mac(tmp_path: Path, run: FakeRun, port_free: bool = True) -> MacAutostart:
    return MacAutostart(PY, WORK, port=8765, home=tmp_path, uid=501, run=run, port_free=lambda port: port_free,
                        env={"PATH": "/usr/bin:/opt/homebrew/bin", "LANG": "zh_CN.UTF-8", "OPENAI_API_KEY": "sk-secret"})  # fmt: skip


def test_mac_install_writes_launch_agent_only(tmp_path: Path) -> None:
    run = FakeRun()
    a = mac(tmp_path, run)
    a.install()
    plist = plistlib.loads((tmp_path / "Library/LaunchAgents/dev.locket.server.plist").read_bytes())
    log = str(tmp_path / "Library/Logs/Locket/locket.log")
    assert plist["ProgramArguments"] == [str(PY), "-m", "locket_server", "serve", "--no-browser", "--log-file", log]
    assert plist["WorkingDirectory"] == str(WORK) and plist["RunAtLoad"] is True
    assert plist["KeepAlive"] == {"SuccessfulExit": False}
    assert plist["EnvironmentVariables"] == {"PATH": "/usr/bin:/opt/homebrew/bin", "LANG": "zh_CN.UTF-8"}  # 不带密钥
    assert run.calls == []  # 只登记,不立刻再启动一份(需求 24.2)


def test_mac_start_stop_status(tmp_path: Path) -> None:
    run = FakeRun({"launchctl print": (113, "")})  # 还没加载
    a = mac(tmp_path, run)
    a.install()
    a.start()
    assert ["launchctl", "bootstrap", "gui/501", str(a.plist_path)] in run.calls
    run.replies["launchctl print"] = (0, "state = running\n")
    a.start()  # 已在运行时什么都不做
    assert sum(c[1] == "bootstrap" for c in run.calls) == 1
    assert a.status() == {"supported": True, "installed": True, "running": True, "log_file": str(a.log_file)}
    a.stop()
    assert run.calls[-1] == ["launchctl", "bootout", "gui/501/dev.locket.server"]


def test_mac_uninstall(tmp_path: Path) -> None:
    run = FakeRun()
    a = mac(tmp_path, run)
    a.install()
    a.uninstall(stop=False)  # 管理后台里关闭:不停止正在处理请求的自己
    assert not a.plist_path.exists() and run.calls == []
    a.install()
    a.uninstall()
    assert run.calls == [["launchctl", "bootout", "gui/501/dev.locket.server"]]


def test_start_refuses_when_port_taken(tmp_path: Path) -> None:
    run = FakeRun({"launchctl print": (113, "")})
    a = mac(tmp_path, run, port_free=False)
    a.install()
    with pytest.raises(AutostartError, match="8765"):
        a.start()
    with pytest.raises(AutostartError, match="install"):
        mac(tmp_path / "other", FakeRun()).start()


@pytest.mark.parametrize("no_window", [0, 0x08000000])
def test_background_commands_use_no_console_when_supported(
    monkeypatch: pytest.MonkeyPatch, no_window: int,
) -> None:
    calls = []

    def capture(args: list[str], **kwargs):
        calls.append(kwargs["creationflags"])
        return subprocess.CompletedProcess(args, 0, "ok", "")

    if no_window:
        monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", no_window, raising=False)
    else:
        monkeypatch.delattr(subprocess, "CREATE_NO_WINDOW", raising=False)
    monkeypatch.setattr(subprocess, "run", capture)
    assert run_command(["schtasks", "/Query"]).stdout == "ok"
    assert tailscale_runner("tailscale")(["status", "--json"]) == "ok"
    assert calls == [no_window, no_window]


def test_windows_task(tmp_path: Path) -> None:
    run = FakeRun({"powershell": (0, "Running\r\n")})
    py = Path(r"C:\Users\me\Locket\server\.venv\Scripts\python.exe")
    a = WindowsAutostart(py, Path(r"C:\Users\me\Locket\server"), port=8765, data_dir=tmp_path, run=run,
                         port_free=lambda p: True, user="PC\\me")  # fmt: skip
    a.install()
    create = run.calls[0]
    assert create[:5] == ["schtasks", "/Create", "/TN", "Locket", "/XML"] and create[-1] == "/F"
    xml = Path(create[5]).read_bytes().decode("utf-16")
    assert r"C:\Users\me\Locket\server\.venv\Scripts\pythonw.exe" in xml  # 无窗口
    assert "<LogonTrigger>" in xml and "<UserId>PC\\me</UserId>" in xml and "<RestartOnFailure>" in xml
    assert "-m locket_server serve --no-browser --log-file" in xml and "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>" in xml
    assert a.status()["running"] is True
    run.replies["powershell"] = (0, "Ready\r\n")
    a.start()
    assert run.calls[-1] == ["schtasks", "/Run", "/TN", "Locket"]
    a.uninstall()
    assert ["schtasks", "/End", "/TN", "Locket"] in run.calls and run.calls[-1] == ["schtasks", "/Delete", "/TN", "Locket", "/F"]


def test_linux_unit(tmp_path: Path) -> None:
    run = FakeRun({"systemctl --user is-active": (0, "active\n")})
    a = LinuxAutostart(PY, WORK, port=8765, home=tmp_path, run=run, port_free=lambda p: True, env={"PATH": "/usr/bin"})
    a.install()
    unit = (tmp_path / ".config/systemd/user/locket.service").read_text(encoding="utf-8")
    assert f"ExecStart={PY} -m locket_server serve --no-browser --log-file" in unit
    assert f"WorkingDirectory={WORK}" in unit and "Restart=on-failure" in unit and "WantedBy=default.target" in unit
    assert run.calls == [["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "enable", "locket.service"]]
    assert a.status()["running"] is True


def test_for_platform(tmp_path: Path) -> None:
    assert isinstance(for_platform("darwin", PY, WORK, 8765, tmp_path), MacAutostart)
    assert isinstance(for_platform("win32", PY, WORK, 8765, tmp_path), WindowsAutostart)
    assert isinstance(for_platform("linux", PY, WORK, 8765, tmp_path), LinuxAutostart)
    assert for_platform("linux", PY, WORK, 8765, tmp_path, container=True) is None


def test_log_to_file(tmp_path: Path) -> None:
    """--log-file:日志和启动提示都写进文件(服务在后台运行时没有终端)。"""
    target = tmp_path / "logs" / "locket.log"
    old_err, root = sys.stderr, logging.getLogger()
    old_handlers, old_level = root.handlers[:], root.level
    try:
        _log_to_file(target)
        logging.getLogger("locket").info("一条日志")
        print("启动提示", file=sys.stderr)
    finally:
        for h in root.handlers:
            h.flush()
        sys.stderr = old_err
        root.handlers = old_handlers
        root.setLevel(old_level)
    text = target.read_text(encoding="utf-8")
    assert "一条日志" in text and "启动提示" in text


def test_windows_user_from_whoami(tmp_path: Path) -> None:
    run = FakeRun({"whoami": (0, "DESKTOP-1\\alice\r\n")})
    a = WindowsAutostart(Path(r"C:\L\server\.venv\Scripts\python.exe"), Path(r"C:\L\server"), port=8765,
                         data_dir=tmp_path, run=run, port_free=lambda p: True)  # fmt: skip
    a.install()
    xml = Path(run.calls[-1][5]).read_bytes().decode("utf-16")
    assert "<UserId>DESKTOP-1\\alice</UserId>" in xml
