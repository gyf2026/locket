"""程序修改配置:用 tomlkit 写回 locket.toml(保留注释),密钥写 .env。

所有修改先在内存里合并、校验(含云端隐私确认),通过后才原子写入。失败时文件不变。
"""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path
from typing import Any

import tomlkit
from tomlkit.items import Table

from .config import DEFAULTS, ENV_PREFIX, Config, _apply_env, _build, _merge, check_consent

SECRET_NAME = re.compile(r"^LOCKET_[A-Z0-9_]+$")


class SettingsError(ValueError):
    """修改无效,没有写入任何文件。"""


def config_target(cfg: Config) -> Path:
    """要写入的配置文件:已加载的文件,或数据目录下的 locket.toml(启动时会被找到)。"""
    return cfg.config_path or cfg.data_dir / "locket.toml"


def env_target(config_path: Path) -> Path:
    return config_path.parent / ".env"


def patch_config(path: Path, changes: dict[str, Any]) -> Config:
    """changes 的键为点分路径,如 "llm.model"。返回修改后生效的配置(含环境变量覆盖)。"""
    new_text, cfg = prepare_config(path, changes)
    _atomic_write(path, new_text, mode=None)
    return cfg


def prepare_config(path: Path, changes: dict[str, Any]) -> tuple[str, Config]:
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    doc = tomlkit.parse(text)
    for dotted, value in changes.items():
        _set(doc, dotted.split("."), value)
    new_text = tomlkit.dumps(doc)
    return new_text, validate(new_text, path)


def validate(text: str, path: Path) -> Config:
    """按启动时的规则检查:未知项、取值、云端隐私确认。ConsentRequired 原样抛出。"""
    try:
        raw = tomllib.loads(text)
        merged = _merge(DEFAULTS, raw, prefix="")
        _apply_env(merged, path=[])
        cfg = _build(merged, path)
    except (ValueError, TypeError, KeyError) as err:
        raise SettingsError(str(err)) from None
    check_consent(cfg)
    return cfg


def _set(doc: Any, keys: list[str], value: Any) -> None:
    node = doc
    for key in keys[:-1]:
        if key not in node or not isinstance(node[key], dict | Table):
            node[key] = tomlkit.table()
        node = node[key]
    node[keys[-1]] = value


# ---- 密钥 ----


def save_secret(env_path: Path, name: str, value: str) -> None:
    """写入 .env(权限 600),同时设置当前进程的环境变量,马上可用。"""
    if not SECRET_NAME.match(name):
        raise SettingsError("密钥变量名必须以 LOCKET_ 开头,只含大写字母、数字和下划线")
    if not value or any(c in value for c in "\r\n\0") or value != value.strip():
        raise SettingsError("密钥格式不对:不能为空,不能含换行或首尾空格")
    update_env_file(env_path, name, value)
    os.environ[name] = value


def remove_secret(env_path: Path, name: str) -> None:
    if env_path.exists():
        lines = [ln for ln in env_path.read_text(encoding="utf-8").splitlines() if not _is_key(ln, name)]
        _atomic_write(env_path, "\n".join(lines) + ("\n" if lines else ""), mode=0o600)
    os.environ.pop(name, None)


def mask(value: str) -> str:
    return "••••" + (value[-4:] if len(value) >= 8 else "")


def secret_status(name: str) -> dict[str, Any]:
    value = os.environ.get(name) if name else None
    return {"set": bool(value), "hint": mask(value) if value else ""}


def env_overrides() -> list[str]:
    """当前被 LOCKET_* 环境变量覆盖的配置项(点分路径),不含值。"""
    found: list[str] = []

    def walk(node: dict[str, Any], path: list[str]) -> None:
        for key, value in node.items():
            if isinstance(value, dict):
                walk(value, path + [key])
            elif ENV_PREFIX + "_".join(path + [key]).upper() in os.environ:
                found.append(".".join(path + [key]))

    walk(DEFAULTS, [])
    return found


def _is_key(line: str, key: str) -> bool:
    return line.strip().removeprefix("export ").strip().startswith(f"{key}=")


def update_env_file(path: Path, key: str, value: str) -> None:
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    lines = [ln for ln in lines if not _is_key(ln, key)]
    lines.append(f"{key}={value}")
    _atomic_write(path, "\n".join(lines) + "\n", mode=0o600)


def _atomic_write(path: Path, text: str, mode: int | None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode if mode is not None else 0o644)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    if mode is not None:
        os.chmod(tmp, mode)
    os.replace(tmp, path)
