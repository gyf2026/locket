"""开机自动运行(需求 24.1 到 24.3):macOS LaunchAgent、Windows 计划任务、Linux systemd 用户服务。

直接用当前虚拟环境的 Python 运行 `-m locket_server serve`,不经过 uv。
install 只登记(下次登录时启动),不会在已有服务运行时再启动一份;start 立即在后台启动。
"""

from __future__ import annotations

import os
import plistlib
import socket
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path, PureWindowsPath
from typing import Any
from xml.sax.saxutils import escape

LABEL = "dev.locket.server"
TASK_NAME = "Locket"
UNIT_NAME = "locket.service"
# 写进服务环境的变量:找命令(tailscale 等)、语言、配置位置、模型下载源。密钥不写进去,服务自己从 .env 读取
PASSED_ENV = ("PATH", "LANG", "LC_ALL", "HF_ENDPOINT", "LOCKET_CONFIG", "LOCKET_DATA_DIR", "LOCKET_ENV_FILE", "LOCKET_LANG")

Run = Callable[[list[str]], "subprocess.CompletedProcess[str]"]
PortFree = Callable[[int], bool]


class AutostartError(Exception):
    """登记或启动失败。消息直接显示给用户。"""


def run_command(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args, capture_output=True, text=True, timeout=30, check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def serve_args(python: Path, log_file: Path) -> list[str]:
    return [str(python), "-m", "locket_server", "serve", "--no-browser", "--log-file", str(log_file)]


def _passed_env(env: Mapping[str, str]) -> dict[str, str]:
    return {k: env[k] for k in PASSED_ENV if env.get(k)}


class Autostart:
    """各平台共用的流程。子类实现 _register、_unregister、_start、_stop、_installed、_running。"""

    def __init__(self, python: Path, workdir: Path, port: int, log_file: Path, run: Run, port_free: PortFree) -> None:
        self.python = python
        self.workdir = workdir
        self.port = port
        self.log_file = log_file
        self.run = run
        self.port_free = port_free

    def install(self) -> None:
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        self._register()

    def uninstall(self, stop: bool = True) -> None:
        """stop=False 时只取消登记,不停止正在运行的服务(管理后台里关闭时,服务就是自己)。"""
        if stop and self._installed():
            self._stop()
        self._unregister()

    def start(self) -> None:
        if not self._installed():
            raise AutostartError("还没有设为开机自动运行,先运行 locket service install")
        if self._running():
            return
        if not self.port_free(self.port):
            raise AutostartError(f"端口 {self.port} 无法绑定。请检查占用程序，确认是前台 Locket 后才在原终端按 Ctrl+C。客户端管理的后端请在客户端内更新。")
        self._start()

    def stop(self) -> None:
        if self._installed():
            self._stop()

    def status(self) -> dict[str, Any]:
        installed = self._installed()
        return {"supported": True, "installed": installed, "running": installed and self._running(),
                "log_file": str(self.log_file)}  # fmt: skip

    def _check(self, args: list[str], what: str) -> subprocess.CompletedProcess[str]:
        result = self.run(args)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()[:300]
            raise AutostartError(f"{what}失败(退出码 {result.returncode}):{detail}")
        return result

    # 子类实现
    def _register(self) -> None: ...
    def _unregister(self) -> None: ...
    def _start(self) -> None: ...
    def _stop(self) -> None: ...
    def _installed(self) -> bool: ...
    def _running(self) -> bool: ...


class MacAutostart(Autostart):
    def __init__(
        self, python: Path, workdir: Path, port: int, home: Path, uid: int, run: Run = run_command,
        port_free: PortFree = port_is_free, env: Mapping[str, str] | None = None,
    ) -> None:  # fmt: skip
        super().__init__(python, workdir, port, home / "Library/Logs/Locket/locket.log", run, port_free)
        self.plist_path = home / "Library/LaunchAgents" / f"{LABEL}.plist"
        self.domain = f"gui/{uid}"
        self.env = _passed_env(os.environ if env is None else env)

    def _register(self) -> None:
        plist = {
            "Label": LABEL,
            "ProgramArguments": serve_args(self.python, self.log_file),
            "WorkingDirectory": str(self.workdir),
            "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False},  # 异常退出后重启;正常退出(Ctrl+C、停止)不重启
            "EnvironmentVariables": self.env,
            "StandardOutPath": str(self.log_file.with_name("launchd.log")),
            "StandardErrorPath": str(self.log_file.with_name("launchd.log")),
            "ProcessType": "Interactive",
        }
        self.plist_path.parent.mkdir(parents=True, exist_ok=True)
        self.plist_path.write_bytes(plistlib.dumps(plist))

    def _unregister(self) -> None:
        self.plist_path.unlink(missing_ok=True)

    def _start(self) -> None:
        self._check(["launchctl", "bootstrap", self.domain, str(self.plist_path)], "启动后台服务")

    def _stop(self) -> None:
        self.run(["launchctl", "bootout", f"{self.domain}/{LABEL}"])  # 没有加载时会报错,可以忽略

    def _installed(self) -> bool:
        return self.plist_path.is_file()

    def _running(self) -> bool:
        result = self.run(["launchctl", "print", f"{self.domain}/{LABEL}"])
        return result.returncode == 0 and "state = running" in result.stdout


class WindowsAutostart(Autostart):
    def __init__(
        self, python: Path, workdir: Path, port: int, data_dir: Path, run: Run = run_command,
        port_free: PortFree = port_is_free, user: str | None = None,
    ) -> None:  # fmt: skip
        super().__init__(python, workdir, port, data_dir / "logs" / "locket.log", run, port_free)
        self.xml_path = data_dir / "logs" / "locket-task.xml"
        self.user = user

    def status(self) -> dict[str, Any]:
        from .windows_install import managed

        status = super().status()
        if managed(self.workdir):
            status["windows_install"] = str(self.workdir.parent)
        return status

    def _pythonw(self) -> PureWindowsPath:
        return PureWindowsPath(str(self.python)).with_name("pythonw.exe")  # 没有控制台窗口

    def _register(self) -> None:
        args = " ".join(_quote_win(a) for a in serve_args(Path(), self.log_file)[1:])
        xml = TASK_XML.format(
            user=escape(self.user or self._whoami()), command=escape(str(self._pythonw())), args=escape(args), workdir=escape(str(self.workdir))
        )
        self.xml_path.parent.mkdir(parents=True, exist_ok=True)
        self.xml_path.write_bytes(xml.encode("utf-16"))  # schtasks 要求 UTF-16(带 BOM)
        self._check(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", str(self.xml_path), "/F"], "登记计划任务")

    def _whoami(self) -> str:
        """「计算机名\\用户名」或「域\\用户名」。不用 USERDOMAIN:SSH 会话里它是 WORKGROUP,拼出的账户不存在。"""
        result = self.run(["whoami"])
        name = result.stdout.strip()
        if result.returncode != 0 or "\\" not in name:
            name = f"{os.environ.get('COMPUTERNAME', '')}\\{os.environ.get('USERNAME', '')}"
        return name

    def _unregister(self) -> None:
        self.run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"])

    def _start(self) -> None:
        self._check(["schtasks", "/Run", "/TN", TASK_NAME], "启动后台服务")

    def _stop(self) -> None:
        self.run(["schtasks", "/End", "/TN", TASK_NAME])

    def _installed(self) -> bool:
        return self.run(["schtasks", "/Query", "/TN", TASK_NAME]).returncode == 0

    def _running(self) -> bool:
        # schtasks 的状态文字随系统语言变化;PowerShell 的 State 是固定的英文枚举
        cmd = f"(Get-ScheduledTask -TaskName '{TASK_NAME}').State"
        result = self.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd])
        return result.returncode == 0 and result.stdout.strip() == "Running"


class LinuxAutostart(Autostart):
    def __init__(
        self, python: Path, workdir: Path, port: int, home: Path, run: Run = run_command,
        port_free: PortFree = port_is_free, env: Mapping[str, str] | None = None,
    ) -> None:  # fmt: skip
        super().__init__(python, workdir, port, home / ".local/state/locket/locket.log", run, port_free)
        self.unit_path = home / ".config/systemd/user" / UNIT_NAME
        self.env = _passed_env(os.environ if env is None else env)

    def _register(self) -> None:
        env_lines = "".join(f'Environment="{k}={v}"\n' for k, v in self.env.items())
        unit = UNIT.format(workdir=self.workdir, command=" ".join(serve_args(self.python, self.log_file)), env=env_lines)
        self.unit_path.parent.mkdir(parents=True, exist_ok=True)
        self.unit_path.write_text(unit, encoding="utf-8")
        self._check(["systemctl", "--user", "daemon-reload"], "重新加载 systemd")
        self._check(["systemctl", "--user", "enable", UNIT_NAME], "登记 systemd 用户服务")

    def _unregister(self) -> None:
        self.run(["systemctl", "--user", "disable", UNIT_NAME])
        self.unit_path.unlink(missing_ok=True)
        self.run(["systemctl", "--user", "daemon-reload"])

    def _start(self) -> None:
        self._check(["systemctl", "--user", "start", UNIT_NAME], "启动后台服务")

    def _stop(self) -> None:
        self.run(["systemctl", "--user", "stop", UNIT_NAME])

    def _installed(self) -> bool:
        return self.unit_path.is_file()

    def _running(self) -> bool:
        return self.run(["systemctl", "--user", "is-active", UNIT_NAME]).returncode == 0


def for_platform(
    platform: str, python: Path, workdir: Path, port: int, data_dir: Path, container: bool = False
) -> Autostart | None:
    """当前平台的实现。容器里返回 None(由 Docker 的重启策略负责)。"""
    if container:
        return None
    home = Path.home()
    if platform == "darwin":
        return MacAutostart(python, workdir, port, home, getattr(os, "getuid", lambda: 0)())
    if platform == "win32":
        return WindowsAutostart(python, workdir, port, data_dir)
    if platform.startswith("linux"):
        return LinuxAutostart(python, workdir, port, home)
    return None


def current(port: int, data_dir: Path) -> Autostart | None:
    """这台电脑上的实现:当前虚拟环境的 Python,工作目录是现在的目录(配置文件从这里找)。"""
    import sys

    from .config import in_container

    return for_platform(sys.platform, Path(sys.executable), Path.cwd(), port, data_dir, container=in_container())




def _quote_win(arg: str) -> str:
    return f'"{arg}"' if " " in arg else arg


TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Locket memory hub</Description></RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{user}</UserId>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{user}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>3</Count>
    </RestartOnFailure>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{command}</Command>
      <Arguments>{args}</Arguments>
      <WorkingDirectory>{workdir}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""

UNIT = """[Unit]
Description=Locket memory hub

[Service]
WorkingDirectory={workdir}
ExecStart={command}
{env}Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
"""
