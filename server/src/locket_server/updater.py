"""跨平台正式版更新检查与一键在线升级（Windows / macOS / Linux 原生 + 容器提示）。"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import tomllib
import zipfile
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from .client_detect import refresh_installed_skills
from .config import UpdateConfig
from .mirrors import resolve_github_urls
from .timeutil import file_stamp, to_iso, utcnow

log = logging.getLogger(__name__)

_SEMVER_RE = re.compile(r"^[vV]?(\d+)\.(\d+)\.(\d+)$")
_CHECK_TTL_SECONDS = 6 * 3600
_CHECK_REQUEST_TIMEOUT = 15.0
_CHUNK_SIZE = 65536
_MANAGED_PATHS = (
    ("server/src/locket_server", True),
    ("server/pyproject.toml", False),
    ("server/uv.lock", False),
    ("server/locket.example.toml", False),
    ("skills", True),
)
UPDATE_SCOPES = ("all", "core", "rules")
_SCOPE_MANAGED_PATHS: dict[str, tuple[tuple[str, bool], ...]] = {
    "all": _MANAGED_PATHS,
    "core": (
        ("server/src/locket_server", True),
        ("skills", True),
    ),
    "rules": (
        ("skills", True),
    ),
}
_IGNORED_PARTS = {"__pycache__"}
_IGNORED_NAMES = {".DS_Store"}
_ROLLBACK_DIR_NAME = ".locket-rollback"
_DOWNLOAD_DIR_NAME = ".locket-update"
_ROLLBACK_KEEP = 2


class UpdateCancelled(Exception):
    """用户在下载或替换文件前取消了更新。"""


def _is_ignored_rel(rel_posix: str) -> bool:
    parts = rel_posix.split("/")
    if any(p in _IGNORED_PARTS for p in parts):
        return True
    name = parts[-1]
    return name in _IGNORED_NAMES or name.endswith(".pyc")


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_CHUNK_SIZE):
            h.update(chunk)
    return h.hexdigest()


def _collect_managed_files(root: Path, scope: str = "all") -> dict[str, Path]:
    paths = _SCOPE_MANAGED_PATHS.get(scope, _MANAGED_PATHS)
    files: dict[str, Path] = {}
    for rel, is_dir in paths:
        target = root / rel
        if not target.exists():
            continue
        if is_dir and target.is_dir():
            for child in sorted(target.rglob("*")):
                if not child.is_file() or child.is_symlink():
                    continue
                rel_posix = child.relative_to(root).as_posix()
                if not _is_ignored_rel(rel_posix):
                    files[rel_posix] = child
        elif not is_dir and target.is_file():
            files[rel] = target
    return files


def _atomic_copy(source: Path, target: Path) -> None:
    # Windows retains the file ACL on rename. A private temporary directory
    # can leave an elevated update unreadable to the normal desktop user.
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".locket-swap-", delete=False) as tmp:
        staged = Path(tmp.name)
    try:
        shutil.copy2(source, staged)
        os.replace(staged, target)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise


def _check_web(server: Path) -> None:
    """Check both entry points and the exact hashed assets they reference."""
    web = server / "src/locket_server/web"
    for page in ("index.html", "record.html"):
        html = (web / page).read_text(encoding="utf-8")
        assets = re.findall(r"""(?:src|href)=["']/web/([\w./-]+)["']""", html)
        if not any(name.endswith(".js") for name in assets):
            raise ValueError(f"网页缺少入口脚本: {page}")
        for name in assets:
            asset = web / name
            if not asset.resolve().is_relative_to(web.resolve()) or not asset.read_bytes():
                raise ValueError(f"网页资源无效: {name}")


def _classify_rel(rel_posix: str) -> str:
    if rel_posix.startswith("skills/"):
        return "skills"
    if rel_posix.startswith("server/src/locket_server/web/"):
        return "web"
    if rel_posix in {"server/pyproject.toml", "server/uv.lock"}:
        return "deps"
    return "code"


def _compute_change_summary(manifest_files: dict[str, str], repo_root: Path) -> dict[str, Any]:
    changed = 0
    categories: set[str] = set()
    for rel_posix, remote_hash in manifest_files.items():
        if not isinstance(remote_hash, str) or _is_ignored_rel(rel_posix):
            continue
        local_file = repo_root / rel_posix
        if not local_file.is_file() or _file_sha256(local_file) != remote_hash.strip().lower():
            changed += 1
            categories.add(_classify_rel(rel_posix))
    local_files = _collect_managed_files(repo_root, "all")
    for rel_posix in local_files:
        if rel_posix not in manifest_files:
            changed += 1
            categories.add(_classify_rel(rel_posix))
    cat_list = sorted(categories)
    return {
        "total_changed": changed,
        "categories": cat_list,
        "rules_only": changed > 0 and categories.issubset({"skills", "web"}),
        "deps_changed": "deps" in categories,
    }


def parse_semver(raw: str) -> tuple[int, int, int] | None:
    """仅解析正式语义化版本号（如 v1.0.0 / V1.0.0 / 1.0.0），忽略预发布标签。"""
    m = _SEMVER_RE.match((raw or "").strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def is_newer_version(candidate: str, current: str) -> bool:
    cand = parse_semver(candidate)
    curr = parse_semver(current)
    return cand is not None and curr is not None and cand > curr


def apply_mirror(url: str, mirror: str) -> str:
    """为 GitHub 下载地址拼接可选加速镜像前缀，避免重复拼接。"""
    clean_mirror = (mirror or "").strip().rstrip("/")
    clean_url = (url or "").strip()
    if not clean_mirror or not clean_url:
        return clean_url
    if clean_url.startswith(clean_mirror + "/") or clean_url == clean_mirror:
        return clean_url
    if clean_url.startswith("https://") or clean_url.startswith("http://"):
        return f"{clean_mirror}/{clean_url}"
    return clean_url


def verify_sha256(file_path: Path, expected_hex: str) -> bool:
    expected = (expected_hex or "").strip().lower()
    if not expected or len(expected) != 64:
        return False
    h = hashlib.sha256()
    with file_path.open("rb") as fh:
        while chunk := fh.read(_CHUNK_SIZE):
            h.update(chunk)
    return h.hexdigest().lower() == expected


def parse_sha256sums(text: str, filename: str) -> str | None:
    target = Path(filename).name
    for line in (text or "").splitlines():
        parts = line.strip().split()
        if len(parts) < 2:
            continue
        digest = parts[0].strip().lower()
        name = Path(parts[-1].lstrip("*")).name
        if name == target and len(digest) == 64:
            return digest
    return None


def _ensure_within(root: Path, rel: str) -> Path:
    rel_clean = rel.replace("\\", "/").lstrip("/")
    if not rel_clean or rel_clean.startswith("/") or ":" in rel_clean.split("/", 1)[0]:
        raise ValueError(f"非法的归档路径: {rel}")
    parts = [p for p in rel_clean.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError(f"拒绝目录穿越路径: {rel}")
    target = (root / Path(*parts)).resolve()
    root_resolved = root.resolve()
    if target != root_resolved and root_resolved not in target.parents:
        raise ValueError(f"路径越界: {rel}")
    return target


def safe_extract_archive(archive_path: Path, dest_dir: Path) -> Path:
    """安全解压 .tar.gz / .zip（防 zip-slip 穿越与越界符号链接），返回包含 server/src/locket_server 的根目录。"""
    dest_dir.mkdir(parents=True, exist_ok=True)
    name_low = archive_path.name.lower()
    if name_low.endswith((".tar.gz", ".tgz")):
        with tarfile.open(archive_path, "r:gz") as tf:
            for member in tf.getmembers():
                if member.issym() or member.islnk() or member.isdev():
                    raise ValueError(f"发行包包含不安全的特殊文件: {member.name}")
                if member.name in ("", "."):
                    continue
                target = _ensure_within(dest_dir, member.name)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    src = tf.extractfile(member)
                    if src is None:
                        continue
                    with src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
    elif name_low.endswith(".zip"):
        with zipfile.ZipFile(archive_path, "r") as zf:
            for info in zf.infolist():
                if not info.filename or info.filename in (".", "./"):
                    continue
                # 检测 Unix symlink mode (0o120000)
                if (info.external_attr >> 16) & 0o170000 == 0o120000:
                    raise ValueError(f"发行包包含符号链接: {info.filename}")
                target = _ensure_within(dest_dir, info.filename)
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
    else:
        raise ValueError(f"不支持的发行包格式: {archive_path.name}")

    init_marker = Path("server") / "src" / "locket_server" / "__init__.py"
    if (dest_dir / init_marker).is_file():
        return dest_dir
    for child in dest_dir.iterdir():
        if child.is_dir() and (child / init_marker).is_file():
            return child
    raise ValueError("发行包中未找到 server/src/locket_server/__init__.py")


def _select_release_assets(release: dict[str, Any], prefer_zip: bool) -> tuple[str, str, str]:
    """返回 (archive_name, archive_url, sha256sums_url)。"""
    assets = release.get("assets") or []
    by_name = {str(a.get("name") or ""): str(a.get("browser_download_url") or "") for a in assets if isinstance(a, dict)}
    sums_url = by_name.get("SHA256SUMS.txt", "")

    preferred_exts = (".zip", ".tar.gz", ".tgz") if prefer_zip else (".tar.gz", ".tgz", ".zip")
    tag_name = str(release.get("tag_name") or "").strip()
    for ext in preferred_exts:
        # 优先精确匹配后端包，避免误选同扩展名的固件包（如 locket-vX-esp32s3-*.zip）
        if (url := by_name.get(f"locket-{tag_name}{ext}")):
            return f"locket-{tag_name}{ext}", url, sums_url
    for ext in preferred_exts:
        for name, url in by_name.items():
            if "-esp32" in name:
                continue
            if name.startswith("locket-") and name.endswith(ext) and url:
                return name, url, sums_url
    tag = str(release.get("tag_name") or "release").strip()
    if not prefer_zip and release.get("tarball_url"):
        return f"locket-{tag}.tar.gz", str(release["tarball_url"]), ""
    if release.get("zipball_url"):
        return f"locket-{tag}.zip", str(release["zipball_url"]), ""
    if release.get("tarball_url"):
        return f"locket-{tag}.tar.gz", str(release["tarball_url"]), ""
    return "", "", ""


def _latest_packaged_backend(releases: list[Any]) -> dict[str, Any] | None:
    latest = None
    latest_version = (-1, -1, -1)
    for release in releases:
        if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
            continue
        tag = str(release.get("tag_name") or "")
        version = parse_semver(tag) if re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag) else None
        if version is None or version <= latest_version:
            continue
        asset, _, sums_url = _select_release_assets(release, prefer_zip=(os.name == "nt"))
        if sums_url and asset in {f"locket-{tag}.zip", f"locket-{tag}.tar.gz"}:
            latest, latest_version = release, version
    return latest


def _select_manifest_url(release: dict[str, Any]) -> str:
    tag = str(release.get("tag_name") or "").strip()
    expected_name = f"locket-{tag}-manifest.json"
    assets = release.get("assets") or []
    for asset in assets:
        if isinstance(asset, dict) and asset.get("name") == expected_name and asset.get("browser_download_url"):
            return str(asset["browser_download_url"])
    return ""


def _deps_fingerprint(root: Path) -> str:
    """对第三方依赖清单计算稳定指纹，忽略 CRLF 换行及 locket-server 自身版本号变化。"""
    server_dir = root / "server"
    data: dict[str, Any] = {}
    py_path = server_dir / "pyproject.toml"
    if py_path.is_file():
        try:
            doc = tomllib.loads(py_path.read_bytes().replace(b"\r\n", b"\n").decode("utf-8"))
            proj = doc.get("project") if isinstance(doc.get("project"), dict) else {}
            data["pyproject"] = {
                "dependencies": proj.get("dependencies", []),
                "optional": proj.get("optional-dependencies", {}),
                "groups": doc.get("dependency-groups", {}),
            }
        except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
            data["pyproject"] = hashlib.sha256(py_path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    lock_path = server_dir / "uv.lock"
    if lock_path.is_file():
        try:
            ldoc = tomllib.loads(lock_path.read_bytes().replace(b"\r\n", b"\n").decode("utf-8"))
            pkgs = [
                {k: v for k, v in p.items() if k != "version" or p.get("name") != "locket-server"}
                for p in (ldoc.get("package") or [])
                if isinstance(p, dict)
            ]
            data["uv_lock"] = pkgs
        except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
            data["uv_lock"] = hashlib.sha256(lock_path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _console_python(python: Path) -> Path:
    """Use a console interpreter with redirected handles for short-lived probes and helpers."""
    return python.with_name("python.exe") if python.name.lower() == "pythonw.exe" else python


def _probe_release(server: Path, python: Path, expected: str) -> None:
    """Run candidate imports and a new-store read/write check away from the live data directory."""
    _check_web(server)
    probe = """
from pathlib import Path
import sys
source = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(source))
import locket_server
if Path(locket_server.__file__).resolve().parent != source / 'locket_server' or locket_server.__version__ != sys.argv[2]:
    raise RuntimeError('version')
from locket_server.app import build_runtime, create_app
from locket_server.config import load_config
path = Path.cwd() / 'locket.toml'
path.write_text('[features]\\nscenes=["agent"]\\n[updates]\\ncheck_enabled=false\\n')
rt = build_runtime(load_config(path))
try:
    create_app(rt)
    rt.store.set_status('update_probe', True)
    if not rt.store.get_status()['update_probe']['value']:
        raise RuntimeError('database')
finally:
    rt.store.close()
"""
    with tempfile.TemporaryDirectory(prefix="locket-probe-") as scratch:
        env = {k:v for k,v in os.environ.items() if k in ("PATH", "SystemRoot", "SYSTEMROOT", "WINDIR", "LANG")}
        env.update(HOME=scratch, USERPROFILE=scratch, LOCKET_DATA_DIR=scratch, TEMP=scratch, TMP=scratch)
        try:
            subprocess.run([str(_console_python(python)), "-I", "-B", "-c", probe, str((server / "src").resolve()), expected],
                           cwd=scratch, env=env, capture_output=True, check=True, timeout=90,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("候选程序启动或数据库读写验证失败，已停止切换") from exc


def _sync_dependencies(server: Path, extras=(), *, candidate: Path | None = None) -> None:
    uv = shutil.which("uv")
    if not uv or not all((server / name).is_file() for name in ("uv.lock", "pyproject.toml")):
        raise ValueError("依赖同步需要 uv、uv.lock 和 pyproject.toml，已停止切换")
    cmd = [uv, "sync", "--locked", "--no-dev", "--inexact", "--directory", str(server)]
    for extra in sorted(set(extras)):
        cmd.extend(["--extra", extra])
    env = os.environ.copy()
    env.pop("VIRTUAL_ENV", None)
    env["UV_PROJECT_ENVIRONMENT"] = str(candidate or server / ".venv")
    if candidate:
        cmd.extend(["--no-install-project", "--python", str(_console_python(Path(sys.executable)))])
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.run(cmd, env=env, check=True, timeout=900, creationflags=flags)
        if candidate:
            python = candidate / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            from .plugins import PACKAGES
            modules = sorted({module for extra in extras for module in PACKAGES[extra]})
            probe = ("import importlib.util,sys; sys.path.insert(0, 'src'); import locket_server; "
                     f"sys.exit(any(importlib.util.find_spec(m) is None for m in {modules!r}))")
            subprocess.run([str(python), "-I", "-c", probe], cwd=server, check=True, timeout=90, creationflags=flags)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("依赖同步或候选环境验证失败，请检查网络、空间和运行库") from exc


def _spawn_windows_update_helper(
    wait_pid: int, server_dir: Path, sync_deps: bool, relaunch_argv: list[str], *, extras=(),
) -> None:
    """Windows 上依赖变更需要等主进程退出释放 .pyd/.dll 文件锁后再 uv sync 并拉起新进程。"""
    python = _console_python(Path(sys.executable))
    # Keep the long-lived service on the same windowless interpreter as the logon task.
    # Console-only distributions still run without a window via CREATE_NO_WINDOW.
    pythonw = python.with_name("pythonw.exe")
    if pythonw.is_file():
        relaunch_argv = [str(pythonw), *relaunch_argv[1:]]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    script_lines = [
        "import _winapi, subprocess, sys",
        "synchronize = 0x00100000",
        "try:",
        f"    process = _winapi.OpenProcess(synchronize, False, {wait_pid})",
        "except OSError as error:",
        "    if error.winerror != 87:  # PID has already exited.",
        "        raise",
        "else:",
        "    try:",
        "        if _winapi.WaitForSingleObject(process, 90_000) != _winapi.WAIT_OBJECT_0:",
        "            raise TimeoutError('Locket did not stop before the update deadline')",
        "    finally:",
        "        _winapi.CloseHandle(process)",
    ]
    uv_bin = shutil.which("uv") if sync_deps else None
    if sync_deps and not uv_bin:
        raise ValueError("Windows 更新助手缺少 uv")
    if sync_deps and uv_bin:
        cmd = [uv_bin, "sync", "--locked", "--no-dev", "--inexact", "--directory", str(server_dir)]
        for extra in extras:
            cmd.extend(["--extra", extra])
        script_lines.extend([
            "import os",
            "os.environ.pop('VIRTUAL_ENV', None)",
            f"os.environ['UV_PROJECT_ENVIRONMENT'] = {str(server_dir / '.venv')!r}",
            f"subprocess.run({cmd!r}, check=True, timeout=900, creationflags={flags})",
        ])
    script_lines.append(
        f"subprocess.Popen({relaunch_argv!r}, close_fds=True, stdin=subprocess.DEVNULL, "
        "stdout=sys.stdout, stderr=subprocess.STDOUT, "
        f"creationflags={flags})"
    )
    code = "\n".join(script_lines)
    with (server_dir / ".locket-update.log").open("ab") as output:
        subprocess.Popen(
            [str(python), "-I", "-S", "-c", code],
            stdin=subprocess.DEVNULL,
            close_fds=True,
            creationflags=flags,
            stdout=output,
            stderr=subprocess.STDOUT,
        )


class UpdateManager:
    """管理官方 Release 版本检查与跨平台在线更新。"""

    def __init__(
        self,
        *,
        repo_root: Path,
        current_version: str,
        config_fn: Callable[[], UpdateConfig],
        in_container_fn: Callable[[], bool],
        backup_fn: Callable[[], Path] | None = None,
        restart_fn: Callable[[str], bool] | None = None,
        http_client_factory: Callable[[], httpx.Client] | None = None,
        windows_helper_fn: Callable[[int, Path, bool, list[str]], None] | None = None,
        store=None,
        extras_fn: Callable[[], tuple[str, ...]] = tuple,
        on_rules_updated: Callable[[], Any] | None = None,
        rules_check_fn: Callable[[UpdateConfig], dict[str, Any] | None] | None = None,
    ) -> None:
        self.repo_root = repo_root
        self.current_version = current_version
        self._config_fn = config_fn
        self._in_container_fn = in_container_fn
        self._backup_fn = backup_fn
        self._restart_fn = restart_fn
        self._client_factory = http_client_factory or (
            lambda: httpx.Client(timeout=20.0, follow_redirects=True, headers={"User-Agent": f"locket/{current_version}"})
        )
        self._windows_helper_fn = windows_helper_fn or _spawn_windows_update_helper
        self._extras = extras_fn
        self._on_rules_updated = on_rules_updated
        self._rules_check_fn = rules_check_fn
        self._rules_update: dict[str, Any] | None = None
        self._lock = threading.Lock()
        self._check_lock = threading.Lock()
        self._checked_repo = ""
        self._retry_at = 0.0
        self._last_attempt_at: datetime | None = None
        self._last_checked_at: datetime | None = None
        self._available = False
        self._latest_version: str | None = None
        self._release_url: str | None = None
        self._release_notes: str = ""
        self._published_at: str | None = None
        self._asset_name: str = ""
        self._asset_url: str = ""
        self._sha256sums_url: str = ""
        self._manifest_url: str = ""
        self._change_summary: dict[str, Any] | None = None
        self._last_diff: dict[str, Any] | None = None
        self._check_error: str | None = None

        self._apply_state: str = "idle"  # idle | running | restarting | error
        self._apply_message: str = ""
        self._downloaded_bytes: int = 0
        self._total_bytes: int = 0
        self._cancel = threading.Event()
        self._cancellable = False
        self._store = store
        self._operation = store.get_status().get("update_operation", {}).get("value", {}) if store else {}
        self._verify_start = self._operation.get("state") in ("running", "restarting")
        if self._operation.get("state") in ("interrupted", "error"):
            self._apply_state = "error"
            self._apply_message = "上次更新未成功，请检查版本和恢复点"

    def _checkpoint(self, state):
        if not self._operation or self._operation.get("state") == state:
            return
        next_op = {**self._operation, "state": state, "updated_at": to_iso(utcnow())}
        if self._store:
            self._store.set_status("update_operation", next_op)
        self._operation = next_op

    def _begin_operation(self, kind, target):
        self._operation = {"operation_id": uuid.uuid4().hex, "kind": kind, "target": target}
        self._verify_start = False
        self._checkpoint("running")

    def verify_startup(self) -> bool:
        # Only the newly started service can attest to a successful DB write and version.
        if not self._verify_start or self._store is None:
            return False
        with self._lock:
            expected = self._operation["target"]
            ok = (self._operation["state"] == "restarting" and expected == self.current_version
                  and self._store._query("PRAGMA quick_check")[0][0] == "ok")
            if ok and sys.platform == "win32":
                # The first hop from an older release still ran its old copier.
                from .windows_update_acl import repair
                try:
                    repair(self.repo_root)
                except (OSError, ValueError, subprocess.SubprocessError, KeyError, TypeError):
                    log.exception("无法复查旧版 Windows 更新文件权限")
                    ok = False
            if ok:
                try:
                    _check_web(self.repo_root / "server")
                except (OSError, ValueError):
                    log.exception("更新后无法读取控制台或录音页面资源")
                    ok = False
            self._checkpoint("verified" if ok else "interrupted")
            if not ok:
                self._apply_state = "error"
                self._apply_message = "上次更新未通过启动复查，请检查版本与恢复点"
            self._verify_start = False
            return ok

    def set_on_rules_updated(self, fn: Callable[[], Any] | None) -> None:
        self._on_rules_updated = fn

    def rules_update(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._rules_update) if self._rules_update is not None else None

    def set_rules_update(self, data: dict[str, Any] | None) -> None:
        with self._lock:
            self._rules_update = dict(data) if data is not None else None

    def mark_rules_synced(self, digests: dict[str, str]) -> dict[str, Any] | None:
        with self._lock:
            if self._rules_update is None:
                return None
            items = dict(self._rules_update.get("items") or {})
            for kind, digest in digests.items():
                cur = dict(items.get(kind) or {})
                cur["current"] = digest
                if not cur.get("latest") or cur["latest"] == digest:
                    cur["latest"] = digest
                    cur["available"] = False
                    cur["error"] = None
                else:
                    cur["available"] = cur["latest"] != digest
                items[kind] = cur
            updatable = [k for k in ("mcp", "context", "memory") if (items.get(k) or {}).get("available")]
            self._rules_update = {
                **self._rules_update,
                "items": items,
                "updatable": updatable,
                "available": bool(updatable),
            }
            return dict(self._rules_update)

    def _rules_summary_locked(self) -> dict[str, Any] | None:
        if self._rules_update is None:
            return None
        return {
            "available": bool(self._rules_update.get("available")),
            "updatable": list(self._rules_update.get("updatable") or []),
            "checked_at": self._rules_update.get("checked_at"),
        }

    def _can_auto_update(self) -> tuple[bool, str | None]:
        if self._in_container_fn():
            return False, "当前运行在 Docker 容器中，请通过重新拉取镜像升级（docker compose pull && docker compose up -d）"
        init_marker = self.repo_root / "server" / "src" / "locket_server" / "__init__.py"
        if not init_marker.is_file():
            return False, "当前安装目录缺少可更新的源码结构，请从 GitHub Release 手动更新"
        return True, None

    def summary(self) -> dict[str, Any]:
        """供 /api/status 返回的轻量摘要（绝不触发网络请求）。"""
        with self._lock:
            can_auto, _ = self._can_auto_update()
            return {
                "current_version": self.current_version,
                "latest_version": self._latest_version,
                "available": self._available,
                "release_url": self._release_url,
                "operation": dict(self._operation),
                "state": self._apply_state,
                "message": self._apply_message,
                "can_auto_update": can_auto,
                "checked_at": to_iso(self._last_checked_at) if self._last_checked_at else None,
                "rules_update": self._rules_summary_locked(),
            }

    def detail(self) -> dict[str, Any]:
        cfg = self._config_fn()
        rollback = self._rollback_info()
        with self._lock:
            can_auto, reason = self._can_auto_update()
            return {
                "current_version": self.current_version,
                "latest_version": self._latest_version,
                "available": self._available,
                "release_url": self._release_url,
                "release_notes": self._release_notes,
                "published_at": self._published_at,
                "asset_name": self._asset_name or None,
                "checked_at": to_iso(self._last_checked_at) if self._last_checked_at else None,
                "attempted_at": to_iso(self._last_attempt_at) if self._last_attempt_at else None,
                "check_error": self._check_error,
                "operation": dict(self._operation),
                "apply": {
                    "state": self._apply_state,
                    "message": self._apply_message,
                    "downloaded_bytes": self._downloaded_bytes,
                    "total_bytes": self._total_bytes,
                    "cancellable": self._apply_state == "running" and self._cancellable and not self._cancel.is_set(),
                },
                "can_auto_update": can_auto,
                "auto_update_reason": reason,
                "in_container": self._in_container_fn(),
                "platform": platform.system().lower(),
                "change_summary": self._change_summary,
                "last_diff": self._last_diff,
                "rollback": rollback,
                "settings": {
                    "check_enabled": cfg.check_enabled,
                    "repo": cfg.repo,
                    "mirror": cfg.mirror,
                },
                "rules_update": dict(self._rules_update) if self._rules_update is not None else None,
            }

    def _discover_backend(self, client: httpx.Client, cfg: UpdateConfig) -> dict[str, Any]:
        # Only the official project publishes an independent backend pointer.
        base = f"https://github.com/{cfg.repo}/releases"
        if cfg.repo == "gyf2026/locket-memory":
            try:
                index = client.get(f"https://raw.githubusercontent.com/{cfg.repo}/updates/backend.json", timeout=6)
                index.raise_for_status()
            except httpx.HTTPError as err:
                log.debug("后端版本入口不可用，查询正式发行列表: %s", err)
            else:
                data = index.json()
                if (not isinstance(data, dict) or data.get("component") != "backend" or data.get("format") != 1
                        or not isinstance(data.get("version"), str)
                        or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", data["version"])):
                    raise ValueError("后端版本清单无效")
                tag = "v" + data["version"]
                names = [f"locket-{tag}.zip", f"locket-{tag}.tar.gz", f"locket-{tag}-manifest.json", "SHA256SUMS.txt"]
                return {
                    "tag_name": tag, "html_url": f"{base}/tag/{tag}",
                    "body": data.get("body"), "published_at": data.get("published_at"),
                    "assets": [{"name": name, "browser_download_url": f"{base}/download/{tag}/{name}"}
                               for name in names],
                }

        # Latest omits backend-only releases. Never substitute it for a failed list.
        now = utcnow().timestamp()
        if now >= self._retry_at:
            response = client.get(f"https://api.github.com/repos/{cfg.repo}/releases?per_page=10",
                                  timeout=_CHECK_REQUEST_TIMEOUT)
            delay = response.headers.get("retry-after", "")
            if response.status_code == 429 or (response.status_code == 403 and (
                response.headers.get("x-ratelimit-remaining") == "0" or delay
            )):
                reset = response.headers.get("x-ratelimit-reset", "")
                self._retry_at = max(float(reset) if reset.isdecimal() else 0,
                                     now + int(delay) if delay.isdecimal() else 0)
                if self._retry_at <= now:
                    self._retry_at = now + 60
            else:
                response.raise_for_status()
                releases = response.json()
                release = _latest_packaged_backend(releases) if isinstance(releases, list) else None
                if not release:
                    raise ValueError("未找到可校验的后端正式版")
                for asset in release["assets"]:
                    if isinstance(asset, dict) and asset.get("name") in {
                        f"locket-{release['tag_name']}{ext}" for ext in (".tar.gz", ".zip", "-manifest.json")
                    } | {"SHA256SUMS.txt"}:
                        expected = f"{base}/download/{release['tag_name']}/{asset['name']}"
                        if asset.get("browser_download_url") != expected:
                            raise ValueError("后端附件来源与仓库或版本不符")
                return release
        retry = datetime.fromtimestamp(self._retry_at).astimezone().isoformat(timespec="seconds")
        raise ValueError(f"GitHub API 限流，请在 {retry} 后重试")

    def check_now(self, *, force: bool = False) -> dict[str, Any]:
        if not self._check_lock.acquire(blocking=False):
            with self._check_lock:
                return self.detail()
        try:
            return self._check_once(force)
        finally:
            self._check_lock.release()

    def _check_once(self, force: bool) -> dict[str, Any]:
        now = utcnow()
        cfg = self._config_fn()
        with self._lock:
            recently_checked = (
                self._checked_repo == cfg.repo and not self._check_error and self._last_checked_at is not None
                and (now - self._last_checked_at).total_seconds() < _CHECK_TTL_SECONDS
            )
        if not force and (not cfg.check_enabled or recently_checked):
            return self.detail()

        with self._lock:
            self._last_attempt_at = now
        rules_check_res: dict[str, Any] | None = None
        if self._rules_check_fn is not None:
            try:
                rules_check_res = self._rules_check_fn(cfg)
            except Exception as err:  # noqa: BLE001
                log.warning("检查云端规则更新失败: %s", err)
                rules_check_res = {
                    "available": False,
                    "updatable": [],
                    "checked_at": to_iso(now),
                    "error": f"检查云端规则失败: {err}",
                    "items": {},
                }
        if rules_check_res is not None:
            with self._lock:
                self._rules_update = dict(rules_check_res)
        try:
            with self._client_factory() as client:
                release = self._discover_backend(client, cfg)
            tag = release["tag_name"]
            parsed_latest = parse_semver(tag)
            if not parsed_latest:
                raise ValueError("后端版本号无效")
        except Exception as err:  # noqa: BLE001
            with self._lock:
                self._available = False
                self._check_error = f"检查更新失败: {err}"
            return self.detail()

        latest_norm = f"{parsed_latest[0]}.{parsed_latest[1]}.{parsed_latest[2]}"
        available = is_newer_version(latest_norm, self.current_version)
        asset_name, asset_url, sums_url = _select_release_assets(release, prefer_zip=(os.name == "nt"))
        manifest_url = _select_manifest_url(release)
        change_summary: dict[str, Any] | None = None
        if available and manifest_url:
            # A missing preview need not block a verified archive. Reject inconsistent metadata.
            try:
                with self._client_factory() as client:
                    for candidate in resolve_github_urls(manifest_url, cfg.mirror):
                        try:
                            response = client.get(candidate, timeout=_CHECK_REQUEST_TIMEOUT)
                            response.raise_for_status()
                        except httpx.HTTPError:
                            continue
                        manifest = response.json()
                        files = manifest.get("files") if isinstance(manifest, dict) else None
                        if (not isinstance(files, dict) or not files or manifest.get("format") != 1
                                or manifest.get("version") != latest_norm
                                or any(Path(name).anchor or ".." in Path(name).parts or "\\" in name
                                       or not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest)
                                       for name, digest in files.items())):
                            raise ValueError("后端增量更新清单无效")
                        change_summary = _compute_change_summary(files, self.repo_root)
                        break
            except (ValueError, OSError) as err:
                with self._lock:
                    self._available = False
                    self._check_error = f"检查更新失败: {err}"
                return self.detail()

        with self._lock:
            self._checked_repo = cfg.repo
            self._last_checked_at = now
            self._latest_version = latest_norm
            self._available = available
            self._release_url = str(release.get("html_url") or "") or None
            self._release_notes = str(release.get("body") or "")[:4000]
            self._published_at = str(release.get("published_at") or "") or None
            self._asset_name = asset_name
            self._asset_url = asset_url
            self._sha256sums_url = sums_url
            self._manifest_url = manifest_url
            self._change_summary = change_summary
            self._check_error = None
        return self.detail()

    def start_update(self, *, scope: str = "all") -> dict[str, Any]:
        if scope not in UPDATE_SCOPES:
            raise ValueError(f"无效的更新范围: {scope}")
        can_auto, reason = self._can_auto_update()
        if not can_auto:
            raise ValueError(reason or "当前环境不支持自动在线更新")
        with self._lock:
            if self._apply_state in {"running", "restarting"}:
                raise ValueError("更新正在进行中，请勿重复点击")
            if not self._available or not self._asset_url:
                raise ValueError("当前已是最新版本，或未发现可用的发行包")
            self._begin_operation(scope, self._latest_version)
            self._cancel.clear()
            self._cancellable = True
            self._last_diff = None
            self._apply_state = "running"
            label = {"core": "核心代码增量", "rules": "Skill 热"}.get(scope, "增量")
            self._apply_message = f"正在准备{label}更新到 v{self._latest_version}…"
            self._downloaded_bytes = 0
            self._total_bytes = 0
            target_version = self._latest_version or ""
            asset_name = self._asset_name
            asset_url = self._asset_url
            sums_url = self._sha256sums_url
        cfg = self._config_fn()
        thread = threading.Thread(
            target=self._run_update_worker,
            args=(target_version, asset_name, asset_url, sums_url, cfg.mirror, scope),
            daemon=True,
            name="locket-updater",
        )
        thread.start()
        return self.detail()

    def cancel_update(self) -> dict[str, Any]:
        """请求取消正在进行的更新。下载与替换文件前的阶段可取消，已下载的部分会留作下次续传。"""
        with self._lock:
            if self._apply_state != "running":
                raise ValueError("当前没有正在进行的更新")
            if not self._cancellable:
                raise ValueError("文件替换或回退已开始，请等待完成")
            self._cancel.set()
            self._apply_message = "正在取消更新…"
        return self.detail()

    def _raise_if_cancelled(self) -> None:
        if self._cancel.is_set():
            raise UpdateCancelled("已取消更新")

    def _set_progress(self, state: str, message: str, *, done: int | None = None, total: int | None = None) -> None:
        with self._lock:
            self._apply_state = state
            self._apply_message = message
            self._checkpoint(("cancelled" if self._cancel.is_set() else "completed") if state == "idle" else state)
            if done is not None:
                self._downloaded_bytes = done
            if total is not None:
                self._total_bytes = total

    def _run_update_worker(
        self,
        target_version: str,
        asset_name: str,
        asset_url: str,
        sums_url: str,
        mirror: str,
        scope: str = "all",
    ) -> None:
        try:
            self.apply_update_sync(
                target_version=target_version,
                asset_name=asset_name,
                asset_url=asset_url,
                sums_url=sums_url,
                mirror=mirror,
                scope=scope,
            )
        except UpdateCancelled:
            log.info("用户取消了更新")
            self._set_progress("idle", "已取消更新，已保留原版本（已下载的部分会在下次继续）")
        except Exception as err:  # noqa: BLE001
            log.exception("自动更新失败")
            self._set_progress("error", f"自动更新失败，请核对当前版本和恢复点: {err}")

    def _download_with_fallback(
        self, client: httpx.Client, urls: list[str], dest: Path, target_version: str,
    ) -> None:
        """下载发行包到 dest；中断或取消后保留 .part，下次用 Range/If-Range 续传。"""
        part = self.repo_root / _DOWNLOAD_DIR_NAME / f"{dest.name}.part"
        meta = Path(f"{part}.meta")
        last_err: Exception | None = None
        for idx, download_url in enumerate(urls):
            try:
                self._raise_if_cancelled()
                part.parent.mkdir(parents=True, exist_ok=True)
                for attempt in (1, 2):
                    have = part.stat().st_size if part.exists() else 0
                    validator = meta.read_text(encoding="utf-8").strip() if (have and meta.is_file()) else ""
                    headers = {"Range": f"bytes={have}-", "If-Range": validator} if validator else {}
                    with client.stream("GET", download_url, headers=headers) as resp:
                        if resp.status_code == 416 and attempt == 1:
                            # 断点文件已不适用（例如上次刚好下完），删掉从头再下一次
                            part.unlink(missing_ok=True)
                            meta.unlink(missing_ok=True)
                            continue
                        resp.raise_for_status()
                        resumed = resp.status_code == 206 and have > 0
                        if not resumed:
                            have = 0
                        fresh = resp.headers.get("etag") or resp.headers.get("last-modified") or ""
                        if fresh:
                            meta.write_text(fresh, encoding="utf-8")
                        total = int(resp.headers.get("content-length") or 0) + have
                        self._set_progress("running", f"正在下载发行包 v{target_version}…", done=have, total=total)
                        with part.open("ab" if resumed else "wb") as fh:
                            for chunk in resp.iter_bytes(_CHUNK_SIZE):
                                self._raise_if_cancelled()
                                fh.write(chunk)
                                have += len(chunk)
                                self._set_progress("running", f"正在下载发行包 v{target_version}…", done=have, total=total)
                    shutil.move(str(part), str(dest))
                    meta.unlink(missing_ok=True)
                    self._cleanup_download_dir()
                    return
            except UpdateCancelled:
                raise
            except Exception as err:  # noqa: BLE001
                last_err = err
                if idx + 1 < len(urls):
                    log.warning("从镜像下载发行包失败 (%s)，回退到 GitHub 直连", err)
        assert last_err is not None
        raise last_err

    def _cleanup_download_dir(self) -> None:
        base = self.repo_root / _DOWNLOAD_DIR_NAME
        try:
            if base.is_dir() and not any(base.iterdir()):
                base.rmdir()
        except OSError:
            pass

    def _fetch_sums_with_fallback(self, client: httpx.Client, urls: list[str]) -> str:
        last_err: Exception | None = None
        for idx, sums_dl_url in enumerate(urls):
            try:
                sums_resp = client.get(sums_dl_url)
                sums_resp.raise_for_status()
                return sums_resp.text
            except Exception as err:  # noqa: BLE001
                last_err = err
                if idx + 1 < len(urls):
                    log.warning("从镜像下载校验文件失败 (%s)，回退到 GitHub 直连", err)
        assert last_err is not None
        raise last_err

    def apply_update_sync(
        self,
        *,
        target_version: str,
        asset_name: str,
        asset_url: str,
        sums_url: str,
        mirror: str = "",
        scope: str = "all",
    ) -> bool:
        """同步执行下载、SHA-256 校验、备份、增量文件替换（失败自动回滚）与依赖同步/重启。"""
        if scope not in UPDATE_SCOPES:
            raise ValueError(f"无效的更新范围: {scope}")
        if not parse_semver(target_version):
            raise ValueError("发行版本号无效")
        if not sums_url:
            raise ValueError("缺少 SHA-256 校验清单，已停止更新")
        if not asset_name or Path(asset_name).name != asset_name or "\\" in asset_name:
            raise ValueError("无效的发行包名称")
        download_urls = resolve_github_urls(asset_url, mirror)
        sums_urls = resolve_github_urls(sums_url, mirror) if sums_url else []

        with tempfile.TemporaryDirectory(prefix="locket-update-") as tmp:
            tmp_dir = Path(tmp)
            archive_path = tmp_dir / (asset_name or f"locket-v{target_version}.tar.gz")
            self._set_progress("running", f"正在下载发行包 v{target_version}…", done=0, total=0)
            with self._client_factory() as client:
                self._download_with_fallback(client, download_urls, archive_path, target_version)

                if sums_urls:
                    self._set_progress("running", "正在校验 SHA-256 完整性…")
                    sums_text = self._fetch_sums_with_fallback(client, sums_urls)
                    expected = parse_sha256sums(sums_text, archive_path.name)
                    if expected is None:
                        raise ValueError(f"SHA256SUMS.txt 中未找到 {archive_path.name} 的校验摘要")
                    if not verify_sha256(archive_path, expected):
                        raise ValueError(f"{archive_path.name} SHA-256 校验失败，已中止更新")

            self._raise_if_cancelled()
            self._set_progress("running", "正在安全解压发行包…")
            extract_root = safe_extract_archive(archive_path, tmp_dir / "extracted")
            self._raise_if_cancelled()

            snapshot = None
            if self._backup_fn is not None and scope != "rules":
                self._set_progress("running", "正在创建更新前数据备份…")
                try:
                    snapshot = self._backup_fn()
                except Exception as err:  # noqa: BLE001
                    raise ValueError(f"更新前数据备份失败，已中止更新（未改动任何文件）: {err}") from err

            deps_changed = _deps_fingerprint(self.repo_root) != _deps_fingerprint(extract_root)
            if scope == "core" and deps_changed:
                raise ValueError("依赖已变化，请使用完整更新")
            deps_changed = scope == "all" and deps_changed
            extras = self._extras() if deps_changed else ()
            if deps_changed:
                self._set_progress("running", "正在验证隔离候选环境…")
                _sync_dependencies(extract_root / "server", extras, candidate=tmp_dir / "candidate")

            if scope != "rules" and (self.repo_root / "server/src/locket_server/app.py").is_file():
                python = tmp_dir / "candidate" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
                _probe_release(extract_root / "server", python if deps_changed else Path(sys.executable), target_version)

            with self._lock:
                self._raise_if_cancelled()
                self._cancellable = False
            self._set_progress("running", "正在比对并增量替换变更文件（保留数据与配置）…")
            rollback_dir = tmp_dir / "rollback"
            previous_version = self.current_version
            # Persist rollback data before the first replacement, including the list of new files.
            incoming = _collect_managed_files(extract_root, scope)
            installed = _collect_managed_files(self.repo_root, scope)
            entries = [{"path": rel, "existed": rel in installed,
                        "installed_sha256": _file_sha256(incoming[rel]) if rel in incoming else None}
                       for rel in sorted(incoming.keys() | installed.keys())
                       if rel not in installed or rel not in incoming
                       or _file_sha256(incoming[rel]) != _file_sha256(installed[rel])]
            required = sum(installed[e["path"]].stat().st_size for e in entries if e["existed"])
            required += sum(incoming[e["path"]].stat().st_size for e in entries if e["path"] in incoming)
            if shutil.disk_usage(self.repo_root).free < required:
                raise ValueError("磁盘空间不足，已停止更新")
            saved_snapshot = self._save_rollback_snapshot(
                self.repo_root, {"files": entries},
                target_version=target_version, previous_version=previous_version, scope=scope, snapshot=snapshot,
            )

            diff = self._swap_managed_files(extract_root, rollback_dir, scope=scope)
            if deps_changed:
                try:
                    if os.name == "nt" and self._restart_fn is not None:
                        self._set_progress("restarting", "正在移交 Windows 更新助手同步依赖并重启服务…")
                        relaunch = [sys.executable, "-m", "locket_server", *sys.argv[1:]]
                        options = {"extras": extras} if self._windows_helper_fn is _spawn_windows_update_helper else {}
                        self._windows_helper_fn(os.getpid(), self.repo_root / "server", True, relaunch, **options)
                        if not self._restart_fn("exit"):
                            raise ValueError("无法请求服务退出")
                        return True
                    self._set_progress("running", "正在同步依赖…")
                    _sync_dependencies(self.repo_root / "server", extras)
                except Exception:
                    for entry in reversed(diff["files"]):
                        target = self.repo_root / entry["path"]
                        if entry["existed"]:
                            _atomic_copy(rollback_dir / entry["path"], target)
                        else:
                            target.unlink(missing_ok=True)
                    if saved_snapshot is not None:
                        shutil.rmtree(saved_snapshot, ignore_errors=True)
                    if os.name != "nt":
                        _sync_dependencies(self.repo_root / "server", extras)
                    raise
            if "skills" in diff["categories"] or scope == "rules":
                self._refresh_rules()

            with self._lock:
                self._last_diff = diff

            if not diff["restart_required"]:
                changed_total = diff["updated_count"] + diff["removed_count"]
                if scope == "all":
                    with self._lock:
                        self.current_version = target_version
                        self._available = False
                self._set_progress(
                    "idle",
                    f"已完成增量热更新（更新 {changed_total} 个文件，跳过 {diff['unchanged_count']} 个未变更文件，无需重启）",
                )
                return True

        changed_total = diff["updated_count"] + diff["removed_count"]
        self._set_progress(
            "restarting",
            f"已增量更新到 v{target_version}（变更 {changed_total} 个文件，跳过 {diff['unchanged_count']} 个），正在重启 Locket 服务…",
        )
        if self._restart_fn is not None and not self._restart_fn("process"):
            self._set_progress("error", "文件已替换，自动重启不可用，请手动重启后核对版本")
            return False
        return True

    def _refresh_rules(self) -> None:
        try:
            refresh_installed_skills(skill_src=self.repo_root / "skills" / "locket")
        except Exception as err:  # noqa: BLE001
            log.warning("自动刷新本机已安装 Skill 失败: %s", err)
        if self._on_rules_updated is not None:
            try:
                self._on_rules_updated()
            except Exception as err:  # noqa: BLE001
                log.warning("通知活跃 MCP 会话刷新规则失败: %s", err)

    def _swap_managed_files(
        self, src_root: Path, rollback_dir: Path, *, scope: str = "all",
    ) -> dict[str, Any]:
        src_files = _collect_managed_files(src_root, scope)
        dst_files = _collect_managed_files(self.repo_root, scope)

        backups: list[tuple[Path, Path, bool]] = []  # (target, backup_copy, existed)
        updated_count = 0
        removed_count = 0
        unchanged_count = 0
        categories: set[str] = set()

        def backup_target(rel_posix: str, dst: Path) -> bool:
            bak = rollback_dir / rel_posix
            existed = dst.exists()
            if existed:
                bak.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst, bak)
            backups.append((dst, bak, existed))
            return existed

        try:
            for rel_posix, src in src_files.items():
                dst = self.repo_root / rel_posix
                if dst.is_file() and _file_sha256(src) == _file_sha256(dst):
                    unchanged_count += 1
                    continue
                backup_target(rel_posix, dst)
                dst.parent.mkdir(parents=True, exist_ok=True)
                _atomic_copy(src, dst)
                updated_count += 1
                categories.add(_classify_rel(rel_posix))

            for rel_posix, dst in dst_files.items():
                if rel_posix in src_files:
                    continue
                backup_target(rel_posix, dst)
                dst.unlink(missing_ok=True)
                removed_count += 1
                categories.add(_classify_rel(rel_posix))
        except Exception:
            for dst, bak, existed in reversed(backups):
                if not existed:
                    dst.unlink(missing_ok=True)
                elif not dst.exists() or _file_sha256(bak) != _file_sha256(dst):
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    _atomic_copy(bak, dst)
            raise

        restart_required = bool({"code", "deps"} & categories)
        return {
            "scope": scope,
            "updated_count": updated_count,
            "removed_count": removed_count,
            "unchanged_count": unchanged_count,
            "categories": sorted(categories),
            "restart_required": restart_required,
            "files": [
                {"path": dst.relative_to(self.repo_root).as_posix(), "existed": existed}
                for dst, _bak, existed in backups
            ],
        }

    # ---- 回滚快照 ----

    def _rollback_base(self) -> Path:
        return self.repo_root / _ROLLBACK_DIR_NAME

    def _rollback_snapshots(self) -> list[tuple[str, Path, dict[str, Any]]]:
        """按创建时间升序返回可用的回滚快照：(created_at, 快照目录, manifest)。"""
        found: list[tuple[str, Path, dict[str, Any]]] = []
        base = self._rollback_base()
        if not base.is_dir():
            return found
        for child in base.iterdir():
            manifest_path = child / "manifest.json"
            if not (child.is_dir() and manifest_path.is_file()):
                continue
            try:
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            if isinstance(data, dict) and isinstance(data.get("files"), list):
                found.append((str(data.get("created_at") or ""), child, data))
        return sorted(found, key=lambda item: (item[0], item[1].name))

    def _compatible_snapshot(self, data):
        from .store import SCHEMA_VERSION
        return (data.get("scope") == "rules" or
                data.get("database_version") == SCHEMA_VERSION)

    def _rollback_info(self) -> dict[str, Any]:
        snapshots = self._rollback_snapshots()
        if not snapshots:
            return {"available": False, "version": None, "target_version": None, "created_at": None}
        _created, _dir, data = snapshots[-1]
        return {
            "available": self._compatible_snapshot(data),
            "database_backup": data.get("database_backup"),
            "version": data.get("previous_version") or None,
            "target_version": data.get("target_version") or None,
            "created_at": data.get("created_at") or None,
        }

    def _prune_rollback_snapshots(self) -> None:
        """只保留最近 _ROLLBACK_KEEP 份快照，避免无限占磁盘。"""
        for _created, path, _data in self._rollback_snapshots()[:-_ROLLBACK_KEEP]:
            shutil.rmtree(path, ignore_errors=True)
        base = self._rollback_base()
        try:
            if base.is_dir() and not any(base.iterdir()):
                base.rmdir()
        except OSError:
            pass

    def _save_rollback_snapshot(
        self,
        rollback_dir: Path,
        diff: dict[str, Any],
        *,
        target_version: str,
        previous_version: str,
        scope: str,
        snapshot: Path | None = None,
    ) -> Path | None:
        """把本次替换前的旧文件留一份在 .locket-rollback/，更新完成后仍可一键回退。"""
        entries = [e for e in (diff.get("files") or []) if isinstance(e, dict) and e.get("path")]
        if not entries:
            return None
        now = utcnow()
        dest = self._rollback_base() / f"{file_stamp(now)}-{now.microsecond:06d}-v{target_version}"
        dest.mkdir(parents=True, exist_ok=False)
        try:
            for entry in entries:
                if not entry.get("existed"):
                    continue
                bak = _ensure_within(rollback_dir, str(entry["path"]))
                out = _ensure_within(dest / "files", str(entry["path"]))
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(bak, out)
                entry["sha256"] = _file_sha256(bak)
                if _file_sha256(out) != entry["sha256"]:
                    raise ValueError("快照文件校验失败")
            from .store import SCHEMA_VERSION
            manifest = {
                "operation_id": self._operation.get("operation_id"),
                "database_version": SCHEMA_VERSION,
                "database_backup": Path(snapshot).name if snapshot else None,
                "target_version": target_version,
                "previous_version": previous_version,
                "scope": scope,
                "created_at": to_iso(now),
                "files": entries,
            }
            (dest / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8",
            )
        except Exception as err:  # noqa: BLE001
            shutil.rmtree(dest, ignore_errors=True)
            raise ValueError("保存回滚快照失败，已停止更新") from err
        self._prune_rollback_snapshots()
        return dest

    def rollback_last(self) -> bool:
        """回退到上一次更新前的文件状态（保留数据与配置），随后按需重启服务。"""
        can_auto, reason = self._can_auto_update()
        if not can_auto:
            raise ValueError(reason or "当前环境不支持在线回退")
        with self._lock:
            # 只在更新真正在跑时拒绝；更新后卡在"重启中"恰恰是最需要回退的时候
            if self._apply_state == "running":
                raise ValueError("更新正在进行中，请稍后再回退")
            self._cancellable = False
            self._apply_state = "running"
            self._apply_message = "正在检查回退快照…"
            self._downloaded_bytes = 0
            self._total_bytes = 0
        try:
            return self._restore_rollback_snapshot()
        except Exception as err:
            self._set_progress("error", f"回退失败: {err}")
            raise

    def recover_failed_start(self, reason: str) -> None:
        """Called by the old launcher after the child has exited and serve has closed its store."""
        from contextlib import closing
        from . import db_crypto
        from .store import SCHEMA_VERSION

        path = self._store.db_path
        if not path.is_file():
            raise ValueError("无法找到当前数据库，已停止自动回退")
        with closing(db_crypto.connect(path)) as db:
            db.execute("PRAGMA busy_timeout = 5000")
            db.execute("BEGIN IMMEDIATE")
            if (db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION
                    or db.execute("PRAGMA quick_check").fetchone()[0] != "ok"):
                raise ValueError("数据库版本已改变或校验失败，请保留现库并在空目录验证升级前备份")
            row = db.execute("SELECT value_json FROM runtime_status WHERE key='update_operation'").fetchone()
            op = json.loads(row[0]) if row else {}
            if (op.get("operation_id") != self._operation["operation_id"]
                    or op.get("state") not in ("restarting", "interrupted", "verified")):
                raise ValueError("更新操作已变化，已停止自动回退")
            op.update(state="error", reason=reason, updated_at=to_iso(utcnow()), recovery="blocked")
            db.execute("UPDATE runtime_status SET value_json=?,updated_at=? WHERE key='update_operation'",
                       (json.dumps(op), op["updated_at"]))
            db.commit()
        # 释放 SQLite 写锁后再执行文件回滚与可能的 uv sync，避免长时间锁库。
        self._restore_rollback_snapshot(automatic=True)
        op.update(updated_at=to_iso(utcnow()), recovery="files_restored")
        with closing(db_crypto.connect(path)) as db:
            db.execute("PRAGMA busy_timeout = 5000")
            db.execute("UPDATE runtime_status SET value_json=?,updated_at=? WHERE key='update_operation'",
                       (json.dumps(op), op["updated_at"]))
            db.commit()

    def _restore_rollback_snapshot(self, *, automatic=False) -> bool:
        snapshots = self._rollback_snapshots()
        if not snapshots:
            raise ValueError("没有可回退的版本")
        _created, snap_dir, manifest = snapshots[-1]
        if not self._compatible_snapshot(manifest):
            backup = manifest.get("database_backup") or "升级前的数据库快照"
            raise ValueError(f"无法确认旧程序与当前数据库兼容，已停止回退。请保留当前数据，"
                             f"在新目录用对应旧版本恢复 {backup}")
        previous_version = str(manifest.get("previous_version") or "")
        if automatic:
            if (manifest.get("operation_id") != self._operation["operation_id"]
                    or manifest["target_version"] != self._operation["target"]
                    or previous_version != self.current_version):
                raise ValueError("恢复点与本次更新不一致")
        else:
            with self._lock:
                self._cancel.clear()
                self._begin_operation("rollback", previous_version)
        label = f"v{previous_version}" if previous_version else "上一版本"

        # 先确认快照完整，再动任何文件
        plan: list[tuple[Path, Path | None, bool]] = []
        for entry in manifest["files"]:
            rel = str(entry.get("path") or "")
            if not rel:
                continue
            dst = _ensure_within(self.repo_root, rel)
            if automatic:
                expected = entry["installed_sha256"]
                if (dst != self.repo_root.resolve() / rel or
                        (expected is None and dst.exists()) or
                        (expected is not None and (not dst.is_file() or _file_sha256(dst) != expected))):
                    raise ValueError("安装文件已变化，已停止自动回退")
            if entry.get("existed"):
                bak = _ensure_within(snap_dir / "files", rel)
                if not bak.is_file():
                    raise ValueError(f"回滚快照缺少 {rel}，已中止回退（未改动任何文件）")
                if entry.get("sha256") and _file_sha256(bak) != entry["sha256"]:
                    raise ValueError(f"回滚快照校验失败 {rel}，未改动任何文件")
                plan.append((dst, bak, True))
            else:
                plan.append((dst, None, False))

        if not automatic:
            self._set_progress("running", f"正在回退到 {label}…")
        with tempfile.TemporaryDirectory(prefix="locket-undo-rollback-") as undo_dir:
            before: dict[Path, Path | None] = {}
            for dst, _, _ in plan:
                backup = None
                if dst.exists():
                    if not dst.is_file():
                        raise ValueError(f"回退路径不是文件: {dst.relative_to(self.repo_root)}")
                    backup = Path(undo_dir) / str(len(before))
                    shutil.copy2(dst, backup)
                before[dst] = backup

            # Stage the target manifests first. A version-only change needs no dependency sync.
            staged = Path(undo_dir) / "target" / "server"
            staged.mkdir(parents=True)
            for name in ("pyproject.toml", "uv.lock"):
                live = self.repo_root / "server" / name
                source = next((bak for dst, bak, _ in plan if dst == live), live)
                if source and source.exists():
                    shutil.copy2(source, staged / name)
            dependencies = _deps_fingerprint(staged.parent) != _deps_fingerprint(self.repo_root)
            extras = self._extras() if dependencies else ()
            if dependencies:
                shutil.copytree(self.repo_root / "server" / "src", staged / "src")
                for dst, bak, _ in plan:
                    if dst.is_relative_to(self.repo_root / "server" / "src"):
                        temp = staged / dst.relative_to(self.repo_root / "server")
                        if bak:
                            temp.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(bak, temp)
                        else:
                            temp.unlink(missing_ok=True)
                _sync_dependencies(staged, extras, candidate=Path(undo_dir) / "candidate")
            touched: list[Path] = []
            try:
                for dst, bak, _ in plan:
                    touched.append(dst)
                    if bak is None:
                        dst.unlink(missing_ok=True)
                    else:
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        _atomic_copy(bak, dst)
                if dependencies:
                    if os.name == "nt" and not automatic and self._restart_fn is not None:
                        self._set_progress("restarting", "正在移交 Windows 更新助手同步回退依赖并重启服务…")
                        relaunch = [sys.executable, "-m", "locket_server", *sys.argv[1:]]
                        options = {"extras": extras} if self._windows_helper_fn is _spawn_windows_update_helper else {}
                        self._windows_helper_fn(os.getpid(), self.repo_root / "server", True, relaunch, **options)
                        if not self._restart_fn("exit"):
                            raise ValueError("无法请求服务退出")
                        return True
                    _sync_dependencies(self.repo_root / "server", extras)
            except Exception:
                for dst in reversed(touched):
                    backup = before[dst]
                    if backup is None:
                        dst.unlink(missing_ok=True)
                    else:
                        _atomic_copy(backup, dst)
                if dependencies and os.name != "nt":
                    _sync_dependencies(self.repo_root / "server", extras)
                raise
        if automatic:
            # Keep the snapshot until the owner has checked the recovered service.
            if any(_classify_rel(entry["path"]) == "skills" for entry in manifest["files"]):
                self._refresh_rules()
            return True
        shutil.rmtree(snap_dir, ignore_errors=True)
        self._prune_rollback_snapshots()

        restored = [dst.relative_to(self.repo_root).as_posix() for dst, _bak, _existed in plan]
        categories = {_classify_rel(rel) for rel in restored}
        if "skills" in categories:
            self._refresh_rules()
        with self._lock:
            if previous_version:
                self.current_version = previous_version
            self._last_attempt_at = None
            self._last_checked_at = None
            self._available = bool(self._latest_version and is_newer_version(self._latest_version, self.current_version))
            self._last_diff = {
                "scope": manifest.get("scope", "all"),
                "updated_count": sum(existed for _, _, existed in plan),
                "removed_count": sum(not existed for _, _, existed in plan),
                "unchanged_count": 0,
                "categories": sorted(categories),
                "restart_required": bool({"code", "deps"} & categories),
            }
        if {"code", "deps"} & categories:
            self._set_progress("restarting", f"已回退到 {label}，正在重启 Locket 服务…")
            if self._restart_fn is not None and not self._restart_fn("process"):
                self._set_progress("error", "已还原文件，请手动重启并核对实际版本")
                return False
        else:
            self._set_progress("idle", f"已回退到 {label}（无需重启）")
        return True
