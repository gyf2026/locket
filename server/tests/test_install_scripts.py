"""安装脚本(需求 24.4):语法、编码,以及 README 里的一行命令和脚本一致。"""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SH = ROOT / "install.sh"
PS1 = ROOT / "install.ps1"
REC_SH = ROOT / "install-recorder.sh"
REC_PS1 = ROOT / "install-recorder.ps1"
RAW = "https://raw.githubusercontent.com/gyf2026/locket/main/"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 上没有 sh")
def test_install_sh_syntax() -> None:
    subprocess.run(["sh", "-n", str(SH)], check=True)
    subprocess.run(["sh", "-n", str(REC_SH)], check=True)


def test_install_sh_is_posix_text() -> None:
    for script in (SH, REC_SH):
        data = script.read_bytes()
        assert data.startswith(b"#!/bin/sh\n") and b"\r\n" not in data, script.name
        assert "[[" not in data.decode("utf-8"), script.name  # 只用 POSIX sh,不用 bash 语法


def test_install_ps1_is_ascii() -> None:
    """ASCII:irm | iex 和直接运行文件都不会因为编码出错(Windows PowerShell 5.1 默认按系统代码页读文件)。"""
    PS1.read_bytes().decode("ascii")
    REC_PS1.read_bytes().decode("ascii")


@pytest.mark.skipif(shutil.which("powershell") is None and shutil.which("pwsh") is None, reason="没有 PowerShell")
def test_install_ps1_parses() -> None:
    shell = shutil.which("powershell") or shutil.which("pwsh")
    for ps_path in (PS1, REC_PS1):
        check = (
            "$e=$null; [System.Management.Automation.Language.Parser]::ParseFile("
            f"'{ps_path}', [ref]$null, [ref]$e) | Out-Null; if ($e) {{ $e; exit 1 }}"
        )
        subprocess.run([str(shell), "-NoProfile", "-Command", check], check=True)


def test_scripts_keep_user_data() -> None:
    """升级时保留数据、配置、密钥和虚拟环境;非空目录必须带安装标记才会清理。"""
    sh, ps1 = SH.read_text(encoding="utf-8"), PS1.read_text(encoding="ascii")
    for keep in ("data", "locket.toml", ".env", ".venv"):
        assert f"! -name {keep}" in sh and f'"{keep}"' in ps1
    assert ".locket-install" in sh and ".locket-install" in ps1


def test_readme_one_liners() -> None:
    for readme in ("README.md", "README.zh-CN.md"):
        text = (ROOT / readme).read_text(encoding="utf-8")
        assert f"curl -LsSf {RAW}install.sh | sh" in text, readme
        assert f'powershell -ExecutionPolicy ByPass -c "irm {RAW}install.ps1 | iex"' in text, readme
