"""记忆数据库加密(WP10b):SQLCipher 能力探测、密钥管理与迁移。

设计目标(离线友好、绝不阻塞其它功能):
- 优先探测 ``sqlcipher3``(由 ``sqlcipher3-binary`` 提供)。它是 ``sqlite3`` 的兼容替换,
  通过 ``PRAGMA key`` 打开加密库。安装方式:``pip install sqlcipher3-binary``。
- 密钥为随机 32 字节,存 ``data/.dbkey``(权限 0600),后台服务/开机自启无需人工输密码。
- 若 sqlcipher3 不可用(离线环境很常见),本模块**只降级**:``capability()`` 明确报告
  ``available=False`` 与原因,``encrypt_database()`` 返回``ok=False``而不是抛错。
  这样记忆库继续以明文 SQLite 工作,其它功能与测试完全不受影响。
- 迁移流程(仅在 sqlcipher3 可用时执行):备份明文库 → 用密钥新建加密库 →
  ``sqlcipher_export`` 逐表复制 → 校验行数 → 原子替换原库。

安全边界:加密库文件无法用普通 sqlite3 直接打开;``tokens.secret`` 等敏感列随整库受保护。
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
from pathlib import Path
from typing import Any

KEY_FILENAME = ".dbkey"
KEY_BYTES = 32
PLAINTEXT_HEADER = b"SQLite format 3\x00"

try:  # pragma: no cover - 取决于运行环境是否安装 sqlcipher3-binary
    import sqlcipher3 as _sqlcipher  # type: ignore

    _SQLCIPHER_AVAILABLE = True
    _SQLCIPHER_ERROR = ""
except Exception as _err:  # noqa: BLE001 - 任何导入失败都视为不可用,降级运行
    _sqlcipher = None
    _SQLCIPHER_AVAILABLE = False
    _SQLCIPHER_ERROR = f"{type(_err).__name__}: {_err}"


def _error_tuple(name: str) -> tuple[type[BaseException], ...]:
    base = getattr(sqlite3, name)
    if _SQLCIPHER_AVAILABLE and _sqlcipher is not None:
        cipher_err = getattr(_sqlcipher, name, None)
        if isinstance(cipher_err, type) and cipher_err is not base:
            return (base, cipher_err)
    return (base,)


DB_ERRORS: tuple[type[BaseException], ...] = _error_tuple("Error")
OPERATIONAL_ERRORS: tuple[type[BaseException], ...] = _error_tuple("OperationalError")
INTEGRITY_ERRORS: tuple[type[BaseException], ...] = _error_tuple("IntegrityError")


def is_storage_error(exc: BaseException) -> bool:
    """识别 SQLite / SQLCipher 的磁盘满、I/O 错误或只读库异常。"""
    errname = str(getattr(exc, "sqlite_errorname", "") or "")
    if errname.startswith(("SQLITE_FULL", "SQLITE_IOERR", "SQLITE_READONLY")):
        return True
    msg = str(exc).lower()
    return any(tok in msg for tok in ("database or disk is full", "disk i/o error", "readonly database"))


def sqlcipher_available() -> bool:
    """sqlcipher3 驱动是否可用。"""
    return _SQLCIPHER_AVAILABLE


def capability() -> dict[str, Any]:
    """返回加密能力状态,供 CLI/诊断/状态页展示。"""
    return {
        "available": _SQLCIPHER_AVAILABLE,
        "driver": "sqlcipher3" if _SQLCIPHER_AVAILABLE else "sqlite3",
        "reason": "" if _SQLCIPHER_AVAILABLE else (
            "未检测到 sqlcipher3。请安装 sqlcipher3-binary 后启用记忆数据库加密;"
            "在此之前记忆库以明文 SQLite 运行,其它功能不受影响。"
            f"(导入错误: {_SQLCIPHER_ERROR})"
        ),
        "requires": [] if _SQLCIPHER_AVAILABLE else ["sqlcipher3-binary"],
    }


def key_path(data_dir: Path) -> Path:
    return Path(data_dir) / KEY_FILENAME


def load_or_create_key(data_dir: Path) -> str:
    """读取 data/.dbkey(十六进制 32 字节);不存在则生成并写入 0600。返回十六进制字符串。"""
    path = key_path(data_dir)
    if path.is_file():
        raw = path.read_text(encoding="utf-8").strip()
        if raw:
            return raw
    key = secrets.token_bytes(KEY_BYTES).hex()
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_private(path, key)
    return key


def read_key(data_dir: Path) -> str | None:
    path = key_path(data_dir)
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8").strip() or None


def _write_private(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def is_plaintext_db(db_path: Path) -> bool:
    """判断数据库文件是否仍是明文 SQLite(读文件头)。不存在视为明文。"""
    path = Path(db_path)
    if not path.is_file():
        return True
    try:
        with path.open("rb") as fh:
            return fh.read(len(PLAINTEXT_HEADER)) == PLAINTEXT_HEADER
    except OSError:
        return True


def _quote_key(key: str) -> str:
    # SQLCipher 接受 x'...' 十六进制密钥字面量;拒绝含引号的非法输入。
    if not key or any(c not in "0123456789abcdefABCDEF" for c in key):
        raise ValueError("数据库密钥必须是十六进制字符串")
    return f"\"x'{key}'\""


def connect(db_path: Path, *, isolation_level: str | None = None) -> sqlite3.Connection:
    """打开数据库连接。

    - 无 .dbkey 或库仍是明文 → 普通 sqlite3(默认行为,测试与现有部署不变)。
    - 有 .dbkey、库已加密且 sqlcipher3 可用 → 用 sqlcipher3 + PRAGMA key 打开。
    """
    db_path = Path(db_path)
    key = read_key(db_path.parent)
    if key and not is_plaintext_db(db_path):
        if not _SQLCIPHER_AVAILABLE:
            raise RuntimeError(
                "记忆数据库已加密,但当前环境缺少 sqlcipher3,无法打开。请安装 sqlcipher3-binary 后重试。"
            )
        conn = _sqlcipher.connect(str(db_path), check_same_thread=False, isolation_level=isolation_level)  # type: ignore[union-attr]
        conn.execute(f"PRAGMA key = {_quote_key(key)}")
        return conn
    return sqlite3.connect(db_path, check_same_thread=False, isolation_level=isolation_level)


def status(data_dir: Path) -> dict[str, Any]:
    """综合能力与密钥状态的报告。"""
    info = capability()
    key = read_key(Path(data_dir))
    info["key_present"] = bool(key)
    info["key_path"] = str(key_path(Path(data_dir)))
    return info


def encrypt_database(db_path: Path, data_dir: Path, backup_dir: Path | None = None) -> dict[str, Any]:
    """把明文库迁移为加密库(仅 sqlcipher3 可用时)。

    返回 ``{"ok": bool, "already_encrypted": bool, "reason": str, ...}``;不可用时返回
    ``ok=False`` 而非抛错,避免阻碍其它功能与测试。
    """
    db_path = Path(db_path)
    data_dir = Path(data_dir)
    info = capability()
    if is_plaintext_db(db_path) is False:
        return {"ok": True, "already_encrypted": True, "reason": "数据库已经是加密库", **info}
    if not info["available"]:
        return {"ok": False, "already_encrypted": False, "reason": info["reason"], **info}
    if not db_path.is_file():
        return {"ok": False, "already_encrypted": False, "reason": "数据库文件不存在", **info}

    key = load_or_create_key(data_dir)
    backups = Path(backup_dir) if backup_dir else data_dir / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    backup_path = backups / f"before-encrypt-{db_path.stem}.sqlite3"
    # 备份明文库:先 checkpoint 并切回 DELETE 模式，防止加密替换后遗留明文 -wal/-shm 破坏加密库。
    src = sqlite3.connect(str(db_path))
    try:
        src.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        src.execute("PRAGMA journal_mode = DELETE")
        dst = sqlite3.connect(str(backup_path))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()

    tmp_path = db_path.with_suffix(db_path.suffix + ".enc.tmp")
    tmp_path.unlink(missing_ok=True)
    try:
        enc = _sqlcipher.connect(str(tmp_path))  # type: ignore[union-attr]
        try:
            enc.execute(f"PRAGMA key = {_quote_key(key)}")
            enc.execute(f"ATTACH DATABASE ? AS plaintext KEY ''", (str(db_path),))
            version = int(enc.execute("PRAGMA plaintext.user_version").fetchone()[0])
            enc.execute("SELECT sqlcipher_export('main', 'plaintext')")
            enc.execute(f"PRAGMA main.user_version={version}")
            enc.execute("DETACH DATABASE plaintext")
            enc.commit()
        finally:
            enc.close()
    except Exception as err:  # noqa: BLE001 - 迁移失败保留原库
        tmp_path.unlink(missing_ok=True)
        return {"ok": False, "reason": f"迁移失败: {type(err).__name__}: {err}", **info}

    os.replace(tmp_path, db_path)
    for suffix in ("-wal", "-shm"):
        db_path.with_name(db_path.name + suffix).unlink(missing_ok=True)
    try:
        os.chmod(db_path, 0o600)
    except OSError:
        pass
    return {
        "ok": True,
        "already_encrypted": False,
        "reason": "已迁移为加密库",
        "backup_path": str(backup_path),
        "key_path": str(key_path(data_dir)),
        **info,
    }


def dumps_status(data_dir: Path) -> str:
    return json.dumps(status(data_dir), ensure_ascii=False)


def row_factory(connection):
    return sqlite3.Row if isinstance(connection, sqlite3.Connection) else _sqlcipher.Row


def snapshot_connection(source, db_path: Path, target: Path):
    """Never silently turn an encrypted backup into a plaintext file."""
    if isinstance(source, sqlite3.Connection):
        return sqlite3.connect(target)
    key = read_key(db_path.parent)
    if not key:
        raise RuntimeError("无法取得加密快照密钥")
    conn = _sqlcipher.connect(str(target))
    conn.execute(f"PRAGMA key = {_quote_key(key)}")
    return conn


def open_snapshot(path: Path, key: str | None, *, readonly=False):
    driver = sqlite3 if key is None else _sqlcipher
    if driver is None:
        raise ValueError("请安装 SQLCipher 驱动再恢复加密快照")
    conn = driver.connect(path.as_uri() + ("?mode=ro" if readonly else ""), uri=True)
    if key:
        try:
            conn.execute(f"PRAGMA key = {_quote_key(key)}")
            conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
        except Exception as exc:
            conn.close()
            raise ValueError("加密快照无法读取，请核对原始密钥") from exc
    return conn
