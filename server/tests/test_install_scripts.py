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


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX installer")
@pytest.mark.parametrize("fail_sync", [False, True])
def test_fresh_install_preserves_previous_environment(tmp_path, fail_sync):
    import os
    import tarfile

    target = tmp_path / "Old install"
    target.mkdir()
    (target / ".locket-install").touch()
    files = ["data/locket.sqlite3", ".env", "locket.toml", ".venv/marker"]
    for name in files:
        old = target / "server" / name
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_text("old")
    python = target / "server/.venv/bin/python"
    python.parent.mkdir()
    python.write_text("""#!/bin/sh
case "$4" in
  status) if [ -f removed ]; then echo '{"running": false, "installed": false}'
          elif [ -f stopped ]; then echo '{"running": false, "installed": true}'
          else echo '{"running": true, "installed": true}'; fi ;;
  stop) touch stopped ;;
  uninstall) test -f stopped && touch removed ;;
  *) exit 1 ;;
esac
""")
    python.chmod(0o755)
    package = tmp_path / "package"
    package.mkdir()
    (package / "pyproject.toml").touch()
    archive = tmp_path / "source.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(package, "locket/server")
    uv = tmp_path / "uv"
    uv.write_text("#!/bin/sh\n" + ("exit 1\n" if fail_sync else
                  "mkdir -p .venv/bin && ln -s /usr/bin/true .venv/bin/locket\n"))
    uv.chmod(0o755)
    env = dict(PATH=str(tmp_path) + os.pathsep + os.environ["PATH"], HOME=str(tmp_path),
               LOCKET_HOME=str(target), LOCKET_ARCHIVE=str(archive), LOCKET_NO_START="1",
               LOCKET_DEFAULTS="1", LOCKET_FRESH="1")
    result = subprocess.run(["sh", str(SH)], env=env, cwd=tmp_path)
    assert (result.returncode != 0) == fail_sync
    previous, = tmp_path.glob("Old install.previous.*/install")
    assert (previous / "server/removed").exists()
    for name in files:
        assert (previous / "server" / name).read_text() == "old"
        assert not (target / "server" / name).exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows installer")
def test_windows_fresh_install_keeps_old_data_on_sync_failure(tmp_path):
    import os
    import zipfile

    target = tmp_path / "Old install"
    (target / "server/data").mkdir(parents=True)
    (target / ".locket-install").touch()
    (target / "server/data/locket.sqlite3").write_bytes(b"old")
    archive = tmp_path / "source.zip"
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("locket/server/pyproject.toml", "")
    (tmp_path / "uv.cmd").write_text("@echo off\necho sync > sync-attempt\nexit /b 1\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LOCKET_", "UV_"))}
    env.update(PATH=str(tmp_path) + os.pathsep + env["PATH"], LOCKET_HOME=str(target),
               LOCKET_ARCHIVE=str(archive), LOCKET_NO_START="1", LOCKET_DEFAULTS="1", LOCKET_FRESH="1")
    result = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(PS1)],
                            env=env, cwd=tmp_path)
    assert result.returncode and (target / "server/sync-attempt").is_file()
    previous, = tmp_path.glob("Old install.previous.*")
    assert (previous / "server/data/locket.sqlite3").read_bytes() == b"old"
    assert not (target / "server/data").exists()
