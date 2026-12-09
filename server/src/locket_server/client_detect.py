"""Cross-platform local AI client auto-detection, safe MCP config merge, and Skill installation."""

from __future__ import annotations

import json
import os
import shutil
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import tomlkit
import yaml
from tomlkit.exceptions import TOMLKitError
from tomlkit.items import Table

from .connect import LOCAL_CLIENTS, READ_TOOLS, SERVER_NAME, _http_entry, _stdio_entry
from .service import InvalidInput

DEFAULT_SKILL_SRC = Path(__file__).resolve().parents[3] / "skills" / "locket"
SKILL_TARGET_GROUP: dict[str, str] = {
    "kiro": "kiro",
    "claude-code": "claude",
    "claude-desktop": "claude",
    "codex": "agents",
    "cursor": "agents",
    "vscode": "agents",
    "antigravity": "agents",
    "gemini-cli": "agents",
    "workbuddy": "agents",
    "windsurf": "agents",
    "trae": "agents",
    "openclaw": "agents",
    "deepseek-harness": "agents",
    "hermes": "agents",
}


@dataclass(frozen=True)
class _TargetSpec:
    config_path: Path | None
    config_format: str  # "json" | "toml" | "yaml" | "manual"
    signals: tuple[str, ...]
    detected: bool


def _xdg_config(home: Path, env: Mapping[str, str]) -> Path:
    raw = (env.get("XDG_CONFIG_HOME") or "").strip()
    return Path(raw) if raw else home / ".config"


def _appdata(home: Path, env: Mapping[str, str]) -> Path:
    raw = (env.get("APPDATA") or "").strip()
    return Path(raw) if raw else home / "AppData" / "Roaming"


def _localappdata(home: Path, env: Mapping[str, str]) -> Path:
    raw = (env.get("LOCALAPPDATA") or "").strip()
    return Path(raw) if raw else home / "AppData" / "Local"


def _app_roots(
    home: Path,
    platform: str,
    env: Mapping[str, str],
    applications_dir: Path | None,
) -> tuple[list[Path], list[Path]]:
    """Return (app_bundle_roots, app_support_roots) for the given platform."""
    if platform == "darwin":
        bundles = [home / "Applications"]
        if applications_dir is not None:
            bundles.insert(0, applications_dir)
        support = [home / "Library" / "Application Support"]
        return bundles, support
    if platform == "win32":
        local_app = _localappdata(home, env)
        roaming = _appdata(home, env)
        return [local_app / "Programs", local_app], [roaming, local_app]
    return [], [_xdg_config(home, env)]


def _check_paths(candidates: list[tuple[str, Path]]) -> list[str]:
    return [label for label, path in candidates if path.exists()]


def _dsh_profile(home: Path, env: Mapping[str, str]) -> str:
    dsh_dir = home / ".dsh"

    def _safe_name(val: str) -> str | None:
        cleaned = val.strip()
        if not cleaned or "/" in cleaned or "\\" in cleaned or cleaned in {".", ".."}:
            return None
        return cleaned

    if env_prof := _safe_name(env.get("DSH_PROFILE") or ""):
        return env_prof
    for fname in ("active_profile", "current_profile"):
        p = dsh_dir / fname
        if p.is_file():
            try:
                if prof := _safe_name(p.read_text(encoding="utf-8")):
                    return prof
            except OSError:
                pass
    for fname in ("config.yaml", "config.yml"):
        p = dsh_dir / fname
        if p.is_file():
            try:
                data = yaml.safe_load(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for key in ("active_profile", "profile"):
                        val = data.get(key)
                        if isinstance(val, str) and (prof := _safe_name(val)):
                            return prof
            except (OSError, yaml.YAMLError):
                pass
    profiles_dir = dsh_dir / "profiles"
    if profiles_dir.is_dir():
        if (profiles_dir / "default").is_dir():
            return "default"
        for child in sorted(profiles_dir.iterdir()):
            if child.is_dir() and (child / "cordis.patch.yml").is_file():
                return child.name
    return "default"


def _resolve_target(
    client: str,
    *,
    home: Path,
    platform: str,
    which_fn: Callable[[str], str | None],
    env: Mapping[str, str],
    applications_dir: Path | None,
) -> _TargetSpec:
    bundles, supports = _app_roots(home, platform, env, applications_dir)
    signals: list[str] = []

    def add_cli(cmd: str) -> None:
        if which_fn(cmd):
            signals.append(f"cli:{cmd}")

    def add_paths(items: list[tuple[str, Path]]) -> None:
        signals.extend(_check_paths(items))

    def add_apps(*names: str) -> None:
        for root in bundles:
            for name in names:
                for suffix in (".app", "") if platform == "darwin" else ("",):
                    cand = root / f"{name}{suffix}"
                    if cand.exists():
                        signals.append(f"app:{name}")
                        return
        for root in supports:
            for name in names:
                cand = root / name
                if cand.exists():
                    signals.append(f"app-data:{name}")
                    return

    if client == "workbuddy":
        cfg = home / ".workbuddy-ai" / "mcp.json"
        add_paths([("~/.workbuddy-ai", home / ".workbuddy-ai"), ("~/.workbuddy-ai/mcp.json", cfg)])
        add_cli("codebuddy")
        add_cli("workbuddy")
        add_apps("WorkBuddy", "CodeBuddy")
        return _TargetSpec(cfg, "json", tuple(signals), bool(signals))

    if client == "codex":
        cfg = home / ".codex" / "config.toml"
        add_paths([("~/.codex", home / ".codex"), ("~/.codex/config.toml", cfg)])
        add_cli("codex")
        return _TargetSpec(cfg, "toml", tuple(signals), bool(signals))

    if client == "claude-code":
        cfg = home / ".claude.json"
        add_paths([("~/.claude.json", cfg), ("~/.claude", home / ".claude")])
        add_cli("claude")
        return _TargetSpec(cfg, "json", tuple(signals), bool(signals))

    if client == "claude-desktop":
        if platform == "darwin":
            base_dir = home / "Library" / "Application Support" / "Claude"
        elif platform == "win32":
            base_dir = _appdata(home, env) / "Claude"
        else:
            base_dir = _xdg_config(home, env) / "Claude"
        cfg = base_dir / "claude_desktop_config.json"
        add_paths([("claude-dir", base_dir), ("claude_desktop_config.json", cfg)])
        if platform == "darwin":
            add_apps("Claude")
        return _TargetSpec(cfg, "json", tuple(signals), bool(signals))

    if client == "kiro":
        cfg = home / ".kiro" / "settings" / "mcp.json"
        add_paths([("~/.kiro", home / ".kiro"), ("~/.kiro/settings/mcp.json", cfg)])
        add_cli("kiro")
        add_apps("Kiro")
        return _TargetSpec(cfg, "json", tuple(signals), bool(signals))

    if client == "antigravity":
        cfg = home / ".gemini" / "config" / "mcp_config.json"
        add_paths([
            ("~/.gemini/config", home / ".gemini" / "config"),
            ("~/.gemini/antigravity", home / ".gemini" / "antigravity"),
            ("~/.gemini/config/mcp_config.json", cfg),
        ])
        add_apps("Antigravity")
        return _TargetSpec(cfg, "json", tuple(signals), bool(signals))

    if client == "gemini-cli":
        cfg = home / ".gemini" / "settings.json"
        add_paths([("~/.gemini", home / ".gemini"), ("~/.gemini/settings.json", cfg)])
        add_cli("gemini")
        return _TargetSpec(cfg, "json", tuple(signals), bool(signals))

    if client == "deepseek-harness":
        profile = _dsh_profile(home, env)
        cfg = home / ".dsh" / "profiles" / profile / "cordis.patch.yml"
        add_paths([("~/.dsh", home / ".dsh"), (f"~/.dsh/profiles/{profile}/cordis.patch.yml", cfg)])
        add_cli("dsh")
        return _TargetSpec(cfg, "yaml", tuple(signals), bool(signals))

    if client == "hermes":
        cfg = home / ".hermes" / "config.yaml"
        add_paths([("~/.hermes", home / ".hermes"), ("~/.hermes/config.yaml", cfg)])
        add_cli("hermes")
        return _TargetSpec(cfg, "yaml", tuple(signals), bool(signals))

    if client == "openclaw":
        env_cfg = (env.get("OPENCLAW_CONFIG_PATH") or "").strip()
        if env_cfg:
            cfg = Path(env_cfg).expanduser()
            signals.append("env:OPENCLAW_CONFIG_PATH")
        else:
            cfg = home / ".openclaw" / "openclaw.json"
        add_paths([("~/.openclaw", home / ".openclaw"), (str(cfg), cfg)])
        add_cli("openclaw")
        return _TargetSpec(cfg, "json", tuple(signals), bool(signals))

    if client == "cursor":
        cfg = home / ".cursor" / "mcp.json"
        add_paths([("~/.cursor", home / ".cursor"), ("~/.cursor/mcp.json", cfg)])
        add_cli("cursor")
        add_apps("Cursor")
        return _TargetSpec(cfg, "json", tuple(signals), bool(signals))

    if client == "vscode":
        if platform == "darwin":
            user_dir = home / "Library" / "Application Support" / "Code" / "User"
        elif platform == "win32":
            user_dir = _appdata(home, env) / "Code" / "User"
        else:
            user_dir = _xdg_config(home, env) / "Code" / "User"
        cfg = user_dir / "mcp.json"
        add_paths([("~/.vscode", home / ".vscode"), ("Code/User/mcp.json", cfg)])
        add_cli("code")
        add_apps("Visual Studio Code", "Code")
        return _TargetSpec(cfg, "json", tuple(signals), bool(signals))

    if client == "windsurf":
        cfg = home / ".codeium" / "windsurf" / "mcp_config.json"
        add_paths([("~/.codeium/windsurf", home / ".codeium" / "windsurf"), ("mcp_config.json", cfg)])
        add_cli("windsurf")
        add_apps("Windsurf")
        return _TargetSpec(cfg, "json", tuple(signals), bool(signals))

    if client == "trae":
        cfg = home / ".trae" / "mcp.json"
        add_paths([("~/.trae", home / ".trae"), ("~/.trae/mcp.json", cfg)])
        add_cli("trae")
        add_apps("Trae")
        return _TargetSpec(cfg, "json", tuple(signals), bool(signals))

    if client == "cherry-studio":
        add_apps("Cherry Studio", "CherryStudio", "cherry-studio")
        return _TargetSpec(None, "manual", tuple(signals), bool(signals))

    raise InvalidInput(f"不支持的本机客户端: {client}")


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise InvalidInput(f"无法读取配置文件 {path}: {err}") from None


def _parse_json_doc(path: Path) -> dict[str, Any]:
    text = _read_text(path)
    if not text.strip():
        return {}
    try:
        parsed = json.loads(text)
    except ValueError as err:
        raise InvalidInput(f"配置文件 {path} 不是有效的 JSON: {err}") from None
    if not isinstance(parsed, dict):
        raise InvalidInput(f"配置文件 {path} 顶层必须是 JSON 对象")
    return parsed


def _parse_toml_doc(path: Path) -> tomlkit.TOMLDocument:
    text = _read_text(path)
    try:
        return tomlkit.parse(text)
    except TOMLKitError as err:
        raise InvalidInput(f"配置文件 {path} 不是有效的 TOML: {err}") from None


def _parse_yaml_doc(path: Path) -> dict[str, Any]:
    text = _read_text(path)
    if not text.strip():
        return {}
    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError as err:
        raise InvalidInput(f"配置文件 {path} 不是有效的 YAML: {err}") from None
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise InvalidInput(f"配置文件 {path} 顶层必须是 YAML 映射")
    return parsed


def _json_container_key(client: str) -> str:
    return "servers" if client == "vscode" else "mcpServers"


def _dsh_container_key(data: dict[str, Any]) -> str:
    if "mcpServers" in data:
        return "mcpServers"
    return "mcp_servers"


def _inspect_config(client: str, spec: _TargetSpec) -> tuple[bool, bool, str | None]:
    """Return (already_configured, can_auto_write, reason)."""
    if spec.config_format == "manual" or spec.config_path is None:
        return False, False, "该客户端不支持文件自动写入，请在界面中导入生成的 JSON 配置"
    path = spec.config_path
    if not path.exists():
        return False, True, None

    try:
        if spec.config_format == "json":
            data = _parse_json_doc(path)
            key = _json_container_key(client)
            servers = data.get(key)
            if servers is not None and not isinstance(servers, dict):
                return False, False, f"配置文件中的 {key} 字段不是对象"
            already = isinstance(servers, dict) and SERVER_NAME in servers
            if not already and client == "openclaw":
                mcp_block = data.get("mcp")
                if isinstance(mcp_block, dict) and isinstance(mcp_block.get("servers"), dict):
                    already = SERVER_NAME in mcp_block["servers"]
            return already, True, None

        if spec.config_format == "toml":
            doc = _parse_toml_doc(path)
            servers = doc.get("mcp_servers")
            if servers is not None and not isinstance(servers, dict | Table):
                return False, False, "配置文件中的 mcp_servers 字段不是 TOML 表"
            already = isinstance(servers, dict | Table) and SERVER_NAME in servers
            return already, True, None

        if spec.config_format == "yaml":
            data = _parse_yaml_doc(path)
            if client == "deepseek-harness":
                for k in ("mcpServers", "mcp_servers"):
                    if k in data and data[k] is not None and not isinstance(data[k], dict):
                        return False, False, f"cordis.patch.yml 中的 {k} 格式非标准映射，暂不支持自动合并"
                already = any(
                    isinstance(data.get(k), dict) and SERVER_NAME in data[k]
                    for k in ("mcpServers", "mcp_servers")
                )
                return already, True, None
            servers = data.get("mcp_servers")
            if servers is not None and not isinstance(servers, dict):
                return False, False, "配置文件中的 mcp_servers 字段不是 YAML 映射"
            already = isinstance(servers, dict) and SERVER_NAME in servers
            return already, True, None
    except InvalidInput as err:
        return False, False, str(err)

    return False, False, "未知配置文件格式"


def _skill_dest(client: str, home: Path) -> Path | None:
    group = SKILL_TARGET_GROUP.get(client)
    if group == "kiro":
        return home / ".kiro" / "skills" / "locket"
    if group == "claude":
        return home / ".claude" / "skills" / "locket"
    if group == "agents":
        return home / ".agents" / "skills" / "locket"
    return None


def detect_local_clients(
    *,
    home: Path | None = None,
    platform: str | None = None,
    which_fn: Callable[[str], str | None] | None = None,
    env: Mapping[str, str] | None = None,
    applications_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Detect locally installed AI clients/IDEs and their MCP/Skill readiness."""
    resolved_platform = platform if platform is not None else sys.platform
    if home is None:
        resolved_home = Path.home()
        resolved_apps = applications_dir if applications_dir is not None else (
            Path("/Applications") if resolved_platform == "darwin" else None
        )
    else:
        resolved_home = home
        resolved_apps = applications_dir
    resolved_which = which_fn if which_fn is not None else shutil.which
    resolved_env = env if env is not None else os.environ

    items: list[dict[str, Any]] = []
    for cid, meta in LOCAL_CLIENTS.items():
        spec = _resolve_target(
            cid,
            home=resolved_home,
            platform=resolved_platform,
            which_fn=resolved_which,
            env=resolved_env,
            applications_dir=resolved_apps,
        )
        already, can_auto_write, reason = _inspect_config(cid, spec)
        skill_dest = _skill_dest(cid, resolved_home)
        skill_installed = bool(skill_dest is not None and (skill_dest / "SKILL.md").is_file())
        items.append({
            "client": cid,
            "id": cid,
            "label": meta["label"],
            "category": meta["category"],
            "detected": spec.detected,
            "signals": list(spec.signals),
            "config_path": str(spec.config_path) if spec.config_path is not None else None,
            "config_exists": bool(spec.config_path is not None and spec.config_path.exists()),
            "config_format": spec.config_format,
            "already_configured": already,
            "can_auto_write": can_auto_write,
            "reason": reason,
            "supports_skill": bool(meta["supports_skill"] and skill_dest is not None),
            "skill_path": str(skill_dest) if skill_dest is not None else None,
            "skill_installed": skill_installed,
        })
    items.sort(key=lambda item: (not item["detected"], not item["already_configured"]))
    return items


def _entry_for_client(
    client: str,
    token: str,
    url: str,
    *,
    server_dir: Path | None,
    stdio: bool,
    container_key: str = "mcpServers",
) -> dict[str, Any]:
    if client == "kiro":
        return {**_http_entry(token, url), "disabled": False, "autoApprove": list(READ_TOOLS)}
    if client in {"antigravity", "windsurf"}:
        return {"serverUrl": url, "headers": {"Authorization": f"Bearer {token}"}}
    if client == "gemini-cli":
        return {"httpUrl": url, "headers": {"Authorization": f"Bearer {token}"}}
    if client == "claude-desktop":
        if stdio and server_dir is not None:
            return _stdio_entry(token, server_dir)
        return {"type": "http", **_http_entry(token, url)}
    if client in {"trae", "openclaw"}:
        return {"type": "streamable-http", **_http_entry(token, url)}
    if client == "hermes":
        return _http_entry(token, url)
    if client == "deepseek-harness":
        if container_key == "mcpServers":
            return {"type": "http", **_http_entry(token, url)}
        return {"client": "dsh-mcp-client", "type": "http", **_http_entry(token, url)}
    if client == "cursor":
        return _http_entry(token, url)
    return {"type": "http", **_http_entry(token, url)}


def _build_merged_content(
    client: str,
    spec: _TargetSpec,
    token: str,
    url: str,
    *,
    server_dir: Path | None,
    stdio: bool,
) -> str:
    path = spec.config_path
    assert path is not None
    exists = path.exists()

    if spec.config_format == "json":
        data = _parse_json_doc(path) if exists else {}
        key = _json_container_key(client)
        servers = data.get(key)
        if servers is None:
            servers = {}
            data[key] = servers
        elif not isinstance(servers, dict):
            raise InvalidInput(f"配置文件 {path} 的 {key} 字段不是 JSON 对象，已中止写入")
        servers[SERVER_NAME] = _entry_for_client(client, token, url, server_dir=server_dir, stdio=stdio)
        return json.dumps(data, ensure_ascii=False, indent=2) + "\n"

    if spec.config_format == "toml":
        doc = _parse_toml_doc(path) if exists else tomlkit.document()
        servers = doc.get("mcp_servers")
        if servers is None:
            servers = tomlkit.table()
            doc["mcp_servers"] = servers
        elif not isinstance(servers, dict | Table):
            raise InvalidInput(f"配置文件 {path} 的 mcp_servers 字段不是 TOML 表，已中止写入")
        entry = tomlkit.table()
        entry["url"] = url
        headers = tomlkit.inline_table()
        headers["Authorization"] = f"Bearer {token}"
        entry["http_headers"] = headers
        servers[SERVER_NAME] = entry
        return tomlkit.dumps(doc)

    if spec.config_format == "yaml":
        data = _parse_yaml_doc(path) if exists else {}
        key = _dsh_container_key(data) if client == "deepseek-harness" else "mcp_servers"
        servers = data.get(key)
        if servers is None:
            servers = {}
            data[key] = servers
        elif not isinstance(servers, dict):
            raise InvalidInput(f"配置文件 {path} 的 {key} 字段不是 YAML 映射，已中止写入")
        servers[SERVER_NAME] = _entry_for_client(
            client, token, url, server_dir=server_dir, stdio=stdio, container_key=key
        )
        return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)

    raise InvalidInput(f"不支持自动写入配置格式: {spec.config_format}")


def _atomic_write_text(path: Path, text: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.locket.tmp.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _backup_file(path: Path, now: datetime | None = None) -> Path:
    stamp = (now or datetime.now()).strftime("%Y%m%d%H%M%S")
    candidate = path.with_name(f"{path.name}.locket.bak.{stamp}")
    counter = 1
    while candidate.exists():
        candidate = path.with_name(f"{path.name}.locket.bak.{stamp}.{counter}")
        counter += 1
    raw = path.read_bytes()
    tmp = candidate.with_name(f".{candidate.name}.tmp.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        os.chmod(tmp, 0o600)
        os.replace(tmp, candidate)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return candidate


def preflight_client_config(
    client: str,
    *,
    home: Path | None = None,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Validate an existing client config file before creating tokens or modifying disk."""
    resolved_home = home if home is not None else Path.home()
    resolved_platform = platform if platform is not None else sys.platform
    resolved_env = env if env is not None else os.environ
    spec = _resolve_target(
        client,
        home=resolved_home,
        platform=resolved_platform,
        which_fn=lambda _: None,
        env=resolved_env,
        applications_dir=None,
    )
    if spec.config_format == "manual" or spec.config_path is None:
        return {"config_path": None, "can_auto_write": False}
    already, can_auto_write, reason = _inspect_config(client, spec)
    if spec.config_path.exists() and not can_auto_write:
        raise InvalidInput(reason or f"配置文件 {spec.config_path} 无法安全合并")
    return {
        "config_path": str(spec.config_path),
        "can_auto_write": can_auto_write,
        "already_configured": already,
    }


def apply_mcp_config(
    client: str,
    token: str,
    url: str,
    *,
    home: Path | None = None,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
    server_dir: Path | None = None,
    stdio: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Safely merge Locket MCP config into the client's config file with backup and atomic write."""
    resolved_home = home if home is not None else Path.home()
    resolved_platform = platform if platform is not None else sys.platform
    resolved_env = env if env is not None else os.environ
    spec = _resolve_target(
        client,
        home=resolved_home,
        platform=resolved_platform,
        which_fn=lambda _: None,
        env=resolved_env,
        applications_dir=None,
    )
    if spec.config_format == "manual" or spec.config_path is None:
        return {
            "config_path": None,
            "backup_path": None,
            "auto_written": False,
            "note": "该客户端不支持文件自动写入，请使用生成的 JSON 在客户端界面手动导入",
        }

    path = spec.config_path
    new_text = _build_merged_content(client, spec, token, url, server_dir=server_dir, stdio=stdio)

    backup_path: Path | None = None
    mode = 0o600
    if path.exists():
        mode = (path.stat().st_mode & 0o777) or 0o600
        backup_path = _backup_file(path, now=now)
    _atomic_write_text(path, new_text, mode=mode)
    return {
        "config_path": str(path),
        "backup_path": str(backup_path) if backup_path is not None else None,
        "auto_written": True,
        "note": None,
    }


def install_skill_for_client(
    client: str,
    *,
    home: Path | None = None,
    skill_src: Path | None = None,
) -> Path | None:
    """Copy skills/locket into the client's standard Agent Skills directory cleanly."""
    resolved_home = home if home is not None else Path.home()
    dest = _skill_dest(client, resolved_home)
    if dest is None:
        return None
    src = skill_src if skill_src is not None else DEFAULT_SKILL_SRC
    if not src.is_dir():
        return None

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_dest = dest.with_name(f".{dest.name}.locket.tmp.{os.getpid()}")
    old_dest = dest.with_name(f".{dest.name}.locket.old.{os.getpid()}")
    shutil.rmtree(tmp_dest, ignore_errors=True)
    shutil.rmtree(old_dest, ignore_errors=True)
    try:
        shutil.copytree(src, tmp_dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
        moved_old = False
        if dest.is_symlink():
            dest.unlink()
        elif dest.exists():
            os.replace(dest, old_dest)
            moved_old = True
        try:
            os.replace(tmp_dest, dest)
        except Exception:
            if moved_old and old_dest.exists() and not dest.exists():
                os.replace(old_dest, dest)
            raise
        if moved_old:
            shutil.rmtree(old_dest, ignore_errors=True)
    except Exception:
        shutil.rmtree(tmp_dest, ignore_errors=True)
        raise
    return dest


def _build_removed_content(client: str, spec: _TargetSpec) -> tuple[str | None, bool]:
    """Return (new_text, removed) after stripping Locket's entry from the client's MCP config."""
    path = spec.config_path
    assert path is not None
    if not path.exists():
        return None, False

    if spec.config_format == "json":
        data = _parse_json_doc(path)
        key = _json_container_key(client)
        servers = data.get(key)
        removed = False
        if servers is not None and not isinstance(servers, dict):
            raise InvalidInput(f"配置文件 {path} 的 {key} 字段不是 JSON 对象，已中止写入")
        if isinstance(servers, dict) and SERVER_NAME in servers:
            servers.pop(SERVER_NAME, None)
            removed = True
        if client == "openclaw":
            mcp_block = data.get("mcp")
            if isinstance(mcp_block, dict) and isinstance(mcp_block.get("servers"), dict):
                if SERVER_NAME in mcp_block["servers"]:
                    mcp_block["servers"].pop(SERVER_NAME, None)
                    removed = True
        if not removed:
            return None, False
        return json.dumps(data, ensure_ascii=False, indent=2) + "\n", True

    if spec.config_format == "toml":
        doc = _parse_toml_doc(path)
        servers = doc.get("mcp_servers")
        if servers is not None and not isinstance(servers, dict | Table):
            raise InvalidInput(f"配置文件 {path} 的 mcp_servers 字段不是 TOML 表，已中止写入")
        if isinstance(servers, dict | Table) and SERVER_NAME in servers:
            del servers[SERVER_NAME]
            return tomlkit.dumps(doc), True
        return None, False

    if spec.config_format == "yaml":
        data = _parse_yaml_doc(path)
        removed = False
        keys = ("mcpServers", "mcp_servers") if client == "deepseek-harness" else ("mcp_servers",)
        for k in keys:
            servers = data.get(k)
            if servers is not None and not isinstance(servers, dict):
                raise InvalidInput(f"配置文件 {path} 的 {k} 字段不是 YAML 映射，已中止写入")
            if isinstance(servers, dict) and SERVER_NAME in servers:
                servers.pop(SERVER_NAME, None)
                removed = True
        if not removed:
            return None, False
        return yaml.safe_dump(data, sort_keys=False, allow_unicode=True), True

    raise InvalidInput(f"不支持自动修改配置格式: {spec.config_format}")


def remove_mcp_config(
    client: str,
    *,
    home: Path | None = None,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Safely remove Locket's MCP entry from the client's config file with backup and atomic write."""
    resolved_home = home if home is not None else Path.home()
    resolved_platform = platform if platform is not None else sys.platform
    resolved_env = env if env is not None else os.environ
    spec = _resolve_target(
        client,
        home=resolved_home,
        platform=resolved_platform,
        which_fn=lambda _: None,
        env=resolved_env,
        applications_dir=None,
    )
    if spec.config_format == "manual" or spec.config_path is None:
        return {
            "config_path": None,
            "backup_path": None,
            "removed": False,
            "note": "该客户端不支持自动修改配置文件，请在客户端界面手动移除 Locket MCP 配置",
        }

    path = spec.config_path
    new_text, removed = _build_removed_content(client, spec)
    if not removed or new_text is None:
        return {
            "config_path": str(path),
            "backup_path": None,
            "removed": False,
            "note": None,
        }

    mode = (path.stat().st_mode & 0o777) or 0o600
    backup_path = _backup_file(path, now=now)
    _atomic_write_text(path, new_text, mode=mode)
    return {
        "config_path": str(path),
        "backup_path": str(backup_path),
        "removed": True,
        "note": None,
    }


def remove_skill_for_client(
    client: str,
    *,
    home: Path | None = None,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Remove Locket Skill directory only if no other configured client in the same group uses it."""
    resolved_home = home if home is not None else Path.home()
    resolved_platform = platform if platform is not None else sys.platform
    resolved_env = env if env is not None else os.environ
    dest = _skill_dest(client, resolved_home)
    group = SKILL_TARGET_GROUP.get(client)
    if dest is None or (not dest.exists() and not dest.is_symlink()):
        return {
            "skill_removed": False,
            "skill_path": str(dest) if dest is not None else None,
            "skill_kept_reason": None,
        }

    if group is not None:
        for other_client, other_group in SKILL_TARGET_GROUP.items():
            if other_client == client or other_group != group:
                continue
            other_spec = _resolve_target(
                other_client,
                home=resolved_home,
                platform=resolved_platform,
                which_fn=lambda _: None,
                env=resolved_env,
                applications_dir=None,
            )
            already, _, _ = _inspect_config(other_client, other_spec)
            if already:
                return {
                    "skill_removed": False,
                    "skill_path": str(dest),
                    "skill_kept_reason": "其他已接入的本机平台正在共用该 Skill 目录，已保留",
                }

    if dest.is_symlink():
        dest.unlink()
    else:
        shutil.rmtree(dest)
    return {
        "skill_removed": True,
        "skill_path": str(dest),
        "skill_kept_reason": None,
    }


def refresh_installed_skills(
    *,
    home: Path | None = None,
    skill_src: Path | None = None,
) -> list[str]:
    """Refresh Locket Skill files in any already-installed client skill directory without creating new ones."""
    resolved_home = home if home is not None else Path.home()
    src = skill_src if skill_src is not None else DEFAULT_SKILL_SRC
    if not src.is_dir():
        return []

    candidates = [
        resolved_home / ".kiro" / "skills" / "locket",
        resolved_home / ".claude" / "skills" / "locket",
        resolved_home / ".agents" / "skills" / "locket",
    ]
    refreshed: list[str] = []
    for dest in candidates:
        if not (dest / "SKILL.md").is_file():
            continue
        tmp_dest = dest.with_name(f".{dest.name}.locket.tmp.{os.getpid()}")
        old_dest = dest.with_name(f".{dest.name}.locket.old.{os.getpid()}")
        shutil.rmtree(tmp_dest, ignore_errors=True)
        shutil.rmtree(old_dest, ignore_errors=True)
        try:
            shutil.copytree(src, tmp_dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
            moved_old = False
            if dest.is_symlink():
                dest.unlink()
            elif dest.exists():
                os.replace(dest, old_dest)
                moved_old = True
            try:
                os.replace(tmp_dest, dest)
            except Exception:
                if moved_old and old_dest.exists() and not dest.exists():
                    os.replace(old_dest, dest)
                raise
            if moved_old:
                shutil.rmtree(old_dest, ignore_errors=True)
            refreshed.append(str(dest))
        except Exception:
            shutil.rmtree(tmp_dest, ignore_errors=True)
            raise
    return refreshed
