"""安装脚本(需求 24.4):语法、编码,以及 README 里的一行命令和脚本一致。"""

import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
SH = ROOT / "install.sh"
PS1 = ROOT / "install.ps1"
REC_SH = ROOT / "install-recorder.sh"
REC_PS1 = ROOT / "install-recorder.ps1"
RAW = "https://raw.githubusercontent.com/gyf2026/locket-memory/main/"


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
def test_install_ps1_parses(tmp_path) -> None:
    shell = shutil.which("powershell") or shutil.which("pwsh")
    from locket_server.windows_install import _STOP
    stop = tmp_path / "stop.ps1"
    stop.write_text(_STOP, encoding="ascii")
    for ps_path in (PS1, REC_PS1, stop):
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


@pytest.mark.skipif(not (shutil.which("powershell") or shutil.which("pwsh")), reason="needs PowerShell")
def test_windows_busy_port_before_replacing_install(tmp_path):
    import os
    import socket
    import zipfile

    target = tmp_path / "Locket"
    target.mkdir()
    (target / ".locket-install").touch()
    original = target / "old.txt"
    original.write_text("unchanged")
    archive = tmp_path / "source.zip"
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("locket/server/pyproject.toml", "")
    uv = tmp_path / ("uv.cmd" if sys.platform == "win32" else "uv")
    uv.write_text("@exit /b 1" if sys.platform == "win32" else "#!/bin/sh\nexit 1\n")
    uv.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LOCKET_", "UV_"))}
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = str(listener.getsockname()[1])
        env.update(PATH=str(tmp_path) + os.pathsep + env["PATH"], LOCKET_HOME=str(target),
                   LOCKET_ARCHIVE=str(archive), LOCKET_SERVER_PORT=port, LOCKET_FRESH="1", LOCKET_DEFAULTS="1")
        shell = shutil.which("powershell") or shutil.which("pwsh")
        result = subprocess.run([shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(PS1)],
                                env=env, cwd=tmp_path, capture_output=True, timeout=45)
    assert result.returncode and f"Port {port} is still in use".encode() in result.stderr, result.stderr
    assert original.read_text() == "unchanged"
    assert not list(tmp_path.glob("Locket.previous.*"))


def test_windows_installs_only_core_without_questions():
    script = PS1.read_text(encoding="ascii")
    assert "Read-Host" not in script and "Ask " not in script
    assert "HF_ENDPOINT" not in script and '"--extra"' not in script
    assert '@("features", "--scenes")' in script
    assert 'Test-Path "data/locket.toml"' in script
    assert "locket_server.windows_install" in script
    assert "from locket_server.desktop_launch import launch; launch()" in script
    assert "uv run --no-sync locket serve" not in script


def test_windows_uninstall_scopes_program_and_preserves_user_files(tmp_path):
    from locket_server.windows_install import key_name, remove_program

    root = tmp_path.resolve() / "Locket Test"
    server = root / "server"
    shim = tmp_path / "locket.cmd"
    shim.write_bytes(b'pushd "other"\r\n')
    keep = ["data/locket.sqlite3", "data/locket.toml", "locket.toml", ".env", "models/weights", "notes"]
    for name in [*keep, "src/locket_server/windows_install.py", ".venv/Scripts/python.exe", "pyproject.toml"]:
        path = server / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"keep")
    with pytest.raises(ValueError):
        remove_program(server, shim)
    (root / ".locket-install").touch()
    (root / ".locket-recorder-ready").touch()
    assert key_name(server) != key_name(tmp_path / "server")
    from locket_server.autostart import WindowsAutostart
    task = WindowsAutostart(server / "python.exe", server, 8765, server / "data",
                            run=lambda args: subprocess.CompletedProcess(args, 1))
    assert task.status()["windows_install"] == str(root)
    remove_program(server, shim)
    assert all((server / name).read_bytes() == b"keep" for name in keep)
    assert shim.is_file() and not (root / ".locket-recorder-ready").exists()
    assert not (server / ".venv").exists() and not (server / "src/locket_server").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows registration")
def test_windows_register_uninstaller(tmp_path, monkeypatch):
    import winreg
    from locket_server import windows_install as module

    server = tmp_path / "Test Server" / "server"
    package = server / "src/locket_server"
    package.mkdir(parents=True)
    (package / "windows_install.py").touch()
    (server.parent / ".locket-install").touch()
    monkeypatch.setattr(module, "SERVER", server)
    monkeypatch.setattr(module, "__file__", str(package / "windows_install.py"))
    key = module.key_name(server)
    try:
        module.register()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as entry:
            assert winreg.QueryValueEx(entry, "InstallLocation")[0] == str(server.parent)
            command = winreg.QueryValueEx(entry, "UninstallString")[0]
            assert command.endswith(" --uninstall")
            assert f'"{package / "windows_install.py"}"' in command
    finally:
        if module.managed(server):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
            except FileNotFoundError:
                pass


def test_desktop_launcher_preserves_existing_shortcut(tmp_path):
    import plistlib
    from locket_server import desktop_launch

    server = tmp_path / "Locket '测试'"
    desktop_launch.install_mac(tmp_path, server)
    bundle = tmp_path / "Locket.app/Contents"
    info = plistlib.loads((bundle / "Info.plist").read_bytes())
    assert info["CFBundleName"] == "Locket"
    assert (bundle / "Resources/Locket.icns").read_bytes().endswith(desktop_launch.LOGO.read_bytes())
    launcher = bundle / "MacOS/Locket"
    initial = launcher.read_bytes()
    desktop_launch.install_mac(tmp_path, tmp_path / "other")
    assert initial == launcher.read_bytes()


@pytest.mark.parametrize("running", [True, False])
def test_desktop_opens_console_after_ready(monkeypatch, tmp_path, running):
    from locket_server import desktop_launch
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCKET_SERVER_PORT", "17863")
    checks = iter([running, True])
    calls = []
    monkeypatch.setattr(desktop_launch, "ready", lambda port: next(checks))
    monkeypatch.setattr(desktop_launch.subprocess, "Popen", lambda *a, **kw: calls.append("start"))
    monkeypatch.setattr(desktop_launch.time, "sleep", lambda _: None)
    monkeypatch.setattr(desktop_launch.webbrowser, "open", calls.append)
    desktop_launch.launch()
    assert calls == ([] if running else ["start"]) + ["http://127.0.0.1:17863/#/console/overview"]


def test_shortcut_detects_unused_loopback_port():
    import socket
    from locket_server import desktop_launch

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    assert desktop_launch.ready(port) is False


@pytest.mark.parametrize("free", [True, False])
def test_shortcut_retries_slow_windows_probe_without_duplicate_launch(monkeypatch, tmp_path, free):
    import httpx
    from locket_server import autostart, desktop_launch

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCKET_SERVER_PORT", "17863")
    monkeypatch.setattr(autostart, "port_is_free", lambda port: free)
    replies = iter([httpx.ConnectTimeout("timed out"), httpx.ReadTimeout("timed out"),
                    httpx.Response(200, text="<title>Locket</title>")])

    def get(*args, **kwargs):
        response = next(replies)
        if isinstance(response, Exception):
            raise response
        return response

    calls = []
    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(desktop_launch.subprocess, "Popen",
                        lambda *a, **kw: calls.append("start") or SimpleNamespace(poll=lambda: None))
    monkeypatch.setattr(desktop_launch.time, "sleep", lambda _: None)
    monkeypatch.setattr(desktop_launch.webbrowser, "open", calls.append)
    desktop_launch.launch()
    assert calls == (["start"] if free else []) + ["http://127.0.0.1:17863/#/console/overview"]


def test_shortcut_does_not_launch_on_busy_port_or_wait_forever(monkeypatch, tmp_path):
    import httpx
    from locket_server import desktop_launch

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCKET_SERVER_PORT", "17863")
    monkeypatch.setattr(desktop_launch.subprocess, "Popen", lambda *a, **kw: pytest.fail("duplicate launch"))
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: httpx.Response(200, text="other service"))
    with pytest.raises(RuntimeError, match="in use"):
        desktop_launch.launch()
    times = iter([0, 121])
    monkeypatch.setattr(desktop_launch, "ready", lambda port: None)
    monkeypatch.setattr(desktop_launch, "time", SimpleNamespace(monotonic=lambda: next(times)))
    with pytest.raises(RuntimeError, match="17863"):
        desktop_launch.launch()


@pytest.mark.parametrize("platform", ["darwin", "win32", "linux"])
def test_update_shortcut_only_for_installer_managed_desktop(tmp_path, monkeypatch, platform):
    from types import SimpleNamespace
    from locket_server import desktop_launch as launch
    server = tmp_path / "server"
    binary = server / (".venv/Scripts/pythonw.exe" if platform == "win32" else ".venv/bin/python")
    binary.parent.mkdir(parents=True)
    binary.touch()
    calls = []
    monkeypatch.setattr(launch, "SERVER", server)
    monkeypatch.setattr(launch, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(launch, "install", lambda: calls.append("icon"))
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setattr(launch.subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    monkeypatch.setattr(launch.subprocess, "run", lambda argv, **kw: calls.append(argv[-1]))
    launch.restore_after_update()
    assert not calls
    (tmp_path / ".locket-install").touch()
    launch.restore_after_update()
    if platform == "win32":
        assert calls[0] == "icon" and "Test-Path -LiteralPath $link" in calls[1]
        assert "pythonw.exe" in calls[1] and "-m locket_server.desktop_launch" in calls[1]
    else:
        assert calls == (["icon"] if platform == "darwin" else [])
