"""Restore a SQLite snapshot to a fresh data directory."""

from __future__ import annotations

import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from .store import SCHEMA_VERSION, Store


def restore_snapshot(snapshot: Path, destination: Path) -> Path:
    source = snapshot.expanduser().resolve()
    target = destination.expanduser().absolute()
    if not source.is_file():
        raise ValueError("找不到备份文件")
    if target.exists() or target.is_symlink():
        raise ValueError("恢复目录已存在，请选择一个新的目录")
    if not target.parent.is_dir():
        raise ValueError("恢复目录的上级目录不存在")

    # Keep validation and migration off the destination until the database is ready.
    with tempfile.TemporaryDirectory(prefix=".locket-restore-", dir=target.parent) as scratch:
        staging = Path(scratch)
        database = staging / "locket.sqlite3"
        try:
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
                original.execute("PRAGMA trusted_schema = OFF")
                version = int(original.execute("PRAGMA user_version").fetchone()[0])
                if not 1 <= version <= SCHEMA_VERSION:
                    raise ValueError("备份版本不受支持，请检查文件或升级 Locket")
                tables = {row[0] for row in original.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
                if not {"sources", "segments", "memories", "audio"}.issubset(tables):
                    raise ValueError("文件不是完整的 Locket 数据库备份")
                with closing(sqlite3.connect(database)) as copy:
                    original.backup(copy)
            os.chmod(database, 0o600)
            with closing(sqlite3.connect(database)) as copy:
                if copy.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise ValueError("备份完整性校验失败")
            with closing(Store(database, staging / "audio")) as store:
                # A heartbeat from the source machine must not look like a running service here.
                store.set_status("serve", {"stopped": True})
        except (sqlite3.Error, RuntimeError) as error:
            raise ValueError("无法读取或迁移 Locket 备份，请确认文件完整且版本受支持") from error

        try:
            target.mkdir(mode=0o700)
        except FileExistsError:
            raise ValueError("恢复目录已存在，请选择一个新的目录") from None
        try:
            os.replace(database, target / database.name)
        except OSError:
            target.rmdir()
            raise
    return target / "locket.sqlite3"
