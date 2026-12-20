"""Restore a SQLite snapshot to a fresh data directory."""

from __future__ import annotations

import os
import sqlite3
import shutil
import tempfile
from contextlib import closing
from pathlib import Path

from . import db_crypto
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

    if shutil.disk_usage(target.parent).free < source.stat().st_size:
        raise ValueError("磁盘空间不足，无法恢复备份")

    # Keep validation and migration off the destination until the database is ready.
    with tempfile.TemporaryDirectory(prefix=".locket-restore-", dir=target.parent) as scratch:
        staging = Path(scratch)
        database = staging / "locket.sqlite3"
        key = None
        if not db_crypto.is_plaintext_db(source) and source.stat().st_size >= 16:
            key = db_crypto.read_key(source.parent)
            if not key and source.parent.name == "backups":
                key = db_crypto.read_key(source.parent.parent)
            if not key:
                raise ValueError("无法读取备份，文件损坏或缺少密钥，请将原 .dbkey 放在加密备份所在目录后重试")
            db_crypto._write_private(db_crypto.key_path(staging), key)
        try:
            with closing(db_crypto.open_snapshot(source, key, readonly=True)) as original:
                original.execute("PRAGMA trusted_schema = OFF")
                version = int(original.execute("PRAGMA user_version").fetchone()[0])
                if not 1 <= version <= SCHEMA_VERSION:
                    raise ValueError("备份版本不受支持，请检查文件或升级 Locket")
                tables = {row[0] for row in original.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
                if not {"sources", "segments", "memories", "audio"}.issubset(tables):
                    raise ValueError("文件不是完整的 Locket 数据库备份")
                with closing(db_crypto.open_snapshot(database, key)) as copy:
                    original.backup(copy)
            os.chmod(database, 0o600)
            with closing(db_crypto.open_snapshot(database, key)) as copy:
                if copy.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise ValueError("备份完整性校验失败")
            with closing(Store(database, staging / "audio")) as store:
                # A heartbeat from the source machine must not look like a running service here.
                store.set_status("serve", {"stopped": True})
                # Paths and agent grants must be confirmed again on the destination.
                with store._tx() as c:
                    if c.execute("PRAGMA foreign_key_check").fetchone():
                        raise ValueError("备份包含丢失的关联记录，已中止恢复")
                    restore_managed(c, staging, target)
                    c.execute("UPDATE input_roots SET enabled=0,epoch=epoch+1")
                    c.execute("DELETE FROM input_grants")
                    c.execute("UPDATE input_tasks SET state='queued',deadline=0,lease=NULL,attempts=0"
                              " WHERE state='running'")
        except (*db_crypto.DB_ERRORS, RuntimeError) as error:
            raise ValueError("无法读取或迁移 Locket 备份，请确认文件完整且版本受支持") from error

        try:
            target.mkdir(mode=0o700)
        except FileExistsError:
            raise ValueError("恢复目录已存在，请选择一个新的目录") from None
        try:
            if key:
                os.replace(db_crypto.key_path(staging), db_crypto.key_path(target))
            if (staging / "inputs").exists():
                os.replace(staging / "inputs", target / "inputs")
            os.replace(database, target / database.name)
        except OSError:
            if key:
                db_crypto.key_path(target).unlink(missing_ok=True)
            if (target / "inputs").is_dir() and not (staging / "inputs").exists():
                os.replace(target / "inputs", staging / "inputs")
            target.rmdir()
            raise
    return target / "locket.sqlite3"


def backup_managed(db) -> None:
    """Embed managed images before publishing the snapshot, using its existing encryption."""
    from .inputs import MANAGED_ROOT_ID, _read
    # A pre-migration snapshot may predate input sources.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='input_roots'").fetchone():
        return
    if not db.execute("SELECT 1 FROM input_roots WHERE id=?", (MANAGED_ROOT_ID,)).fetchone():
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE update_assets(name TEXT PRIMARY KEY, payload BLOB NOT NULL)")
        rows = db.cursor()
        rows.row_factory = db_crypto.row_factory(db)
        for row in rows.execute("SELECT r.*,a.path AS relative,v.digest FROM input_roots r JOIN input_assets a"
                                " ON a.root=r.id JOIN input_versions v ON a.current_version=v.id"
                                " WHERE r.id=? AND a.present=1", (MANAGED_ROOT_ID,)):
            raw, digest, _ = _read(row, row["relative"])
            if digest != row["digest"] or row["relative"] not in (digest+".jpg", digest+".png"):
                raise ValueError("受管图片与记录不符，已中止备份")
            db.execute("INSERT INTO update_assets VALUES(?,?)", (row["relative"], raw))


def restore_managed(c, staging, target):
    import hashlib
    from .inputs import MANAGED_ROOT_ID, MAX_BYTES, _directory_id
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='update_assets'").fetchone():
        return
    folder = staging / "inputs" / "managed"
    folder.mkdir(mode=0o700, parents=True)
    for row in c.execute("SELECT a.id,a.path,v.digest,v.bytes FROM input_assets a JOIN input_versions v"
                         " ON v.id=a.current_version WHERE a.root=? AND a.present=1", (MANAGED_ROOT_ID,)):
        name, size = row["path"], row["bytes"]
        data = c.execute("SELECT payload FROM update_assets WHERE name=? AND length(payload)=? AND length(payload)<=?",
                         (name, size, MAX_BYTES)).fetchone()
        if not data or not isinstance(data[0], bytes) or hashlib.sha256(data[0]).hexdigest() != row["digest"]:
            raise ValueError("受管图片备份缺失或内容已变化")
        if name not in (row["digest"]+".jpg", row["digest"]+".png"):
            raise ValueError("受管图片文件名无效")
        path = folder / name
        path.write_bytes(data[0])
        st = path.stat()
        c.execute("UPDATE input_assets SET identity=? WHERE id=?", (f"{st.st_dev}:{st.st_ino}", row["id"]))
    st = folder.stat()
    c.execute("UPDATE input_roots SET path=?,device=?,inode=? WHERE id=?",
              (str(target.resolve() / "inputs" / "managed"), *_directory_id(st), MANAGED_ROOT_ID))
    c.execute("DROP TABLE update_assets")
