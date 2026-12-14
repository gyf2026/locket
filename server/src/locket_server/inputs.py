"""Opt-in local assets. Only the local operator can register paths and grant access."""
from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from itertools import batched
import os
import stat
import threading
import time
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from . import input_dimensions, photo_time
from .input_access import ACTIVE, VISIBLE, Evidence, authorize, image_row
from .service import InvalidInput, PermissionDenied
from .store import Principal, Store
from .timeutil import to_iso, utcnow

MAX_BYTES = 16 * 1024 * 1024
MAX_TRIES = 3
LEASE_SECONDS = 120


@dataclass(frozen=True)
class Finding:
    body: str
    kind: str = "observation"
    occurred_at: datetime | None = None
    time_basis: str = "unknown"
    confidence: float | None = None
    dimensions: dict[str, str] = field(default_factory=dict)

    def __post_init__(self):
        if self.kind not in ("observation", "inference") or not self.body.strip() or len(self.body) > 4096:
            raise ValueError("无效的处理结果")
        if self.confidence is not None and not 0 <= self.confidence <= 1:
            raise ValueError("无效置信度")
        for name, value in self.dimensions.items():
            input_dimensions.validate(name, value)
        if self.occurred_at is None:
            if self.time_basis != "unknown":
                raise ValueError("未知时间不能声明时间依据")
        elif self.occurred_at.utcoffset() is None or self.time_basis not in {"capture", "metadata", "user"}:
            raise ValueError("事件时间需要时区和时间依据")


class Processor(Protocol):
    key: str  # step + model fingerprint + preprocessing version
    def describe(self, data: bytes) -> Finding: ...


class Metadata:
    """Small offline reference processor. No pixels or filenames in the result."""
    key = "photo-metadata:v2"

    def describe(self, data: bytes) -> Finding:
        for signature, name in [(b"\xff\xd8\xff", "JPEG"), (b"\x89PNG\r\n\x1a\n", "PNG")]:
            if data.startswith(signature):
                stamp = photo_time.read(data, name)
                values = {"format": name}
                if stamp:
                    values.update(photo_time.fields(stamp, "metadata"))
                instant = stamp if stamp and stamp.tzinfo else None
                return Finding(f"{name} · {len(data)} bytes", occurred_at=instant,
                               time_basis="metadata" if instant else "unknown", dimensions=values)
        raise ValueError("unsupported header")


class ProcessorRegistry:
    """Thread-safe registry of trusted built-in/registered input processors."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._factories: dict[str, Callable[[], Processor]] = {}

    def register(self, key: str, factory: Callable[[], Processor]) -> None:
        if not key or not isinstance(key, str):
            raise ValueError("处理器 key 不能为空")
        if not callable(factory):
            raise ValueError("处理器工厂必须可调用")
        with self._lock:
            self._factories[key] = factory

    def unregister(self, key: str) -> None:
        with self._lock:
            self._factories.pop(key, None)

    def get(self, key: str) -> Processor | None:
        with self._lock:
            factory = self._factories.get(key)
        return factory() if factory is not None else None

    def keys(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._factories.keys())


PROCESSOR_REGISTRY = ProcessorRegistry()
PROCESSOR_REGISTRY.register(Metadata.key, Metadata)


def register_processor(key: str, factory: Callable[[], Processor]) -> None:
    PROCESSOR_REGISTRY.register(key, factory)


def unregister_processor(key: str) -> None:
    PROCESSOR_REGISTRY.unregister(key)


def get_processor(key: str) -> Processor | None:
    return PROCESSOR_REGISTRY.get(key)


def registered_processors() -> tuple[str, ...]:
    return PROCESSOR_REGISTRY.keys()


def _id():
    return uuid4().hex


def _timestamp(value: str) -> str:
    try:
        dt = datetime.fromisoformat(value)
        if dt.utcoffset() is None or dt.microsecond % 1000:
            raise ValueError
        return to_iso(dt)
    except (ValueError, OverflowError, TypeError) as exc:
        raise InvalidInput("请提供带时区的 ISO 8601 时间，精度最高为毫秒") from exc


def _now():
    return to_iso(utcnow())


def _audit(c, action, resource, actor="local"):
    c.execute("INSERT INTO input_audit(at,actor,action,resource) VALUES(?,?,?,?)",
              (_now(), actor, action, resource))


def _directory(row):
    path = Path(row["path"])
    info = path.stat()
    if (path.resolve(strict=True) != path or (info.st_dev, info.st_ino) != (row["device"], row["inode"])):
        raise OSError("目录身份已变化，请确认挂载点")
    return path


def _read(root, relative):
    path = _directory(root) / relative
    if (not path.is_relative_to(root["path"]) or path.resolve(strict=True) != path
            or not stat.S_ISREG(path.stat().st_mode)):
        raise OSError("不是授权目录中的普通文件")
    with path.open("rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_BYTES:
            raise OSError("文件过大或类型无效")
        data = f.read(MAX_BYTES + 1)
        if len(data) != st.st_size or st.st_mtime_ns != os.fstat(f.fileno()).st_mtime_ns:
            raise OSError("读取期间文件发生变化")
    if path.resolve(strict=True) != path or not os.path.samestat(st, path.stat()):
        raise OSError("文件已替换")
    return data, hashlib.sha256(data).hexdigest(), f"{st.st_dev}:{st.st_ino}"


class Inputs:
    def __init__(self, store: Store, enabled=lambda: True):
        self.enabled = enabled
        self.store = store

    def require_enabled(self):
        if not self.enabled():
            raise InvalidInput("图片组件已停用，请先启用图片目录索引")

    def register(self, folder: Path) -> str:
        path = folder.resolve(strict=True)
        if not path.is_dir():
            raise InvalidInput("需要目录")
        st = path.stat()
        key = _id()
        with self.store._tx() as c:
            c.execute("INSERT INTO input_roots(id,path,device,inode) VALUES(?,?,?,?)",
                      (key, str(path), st.st_dev, st.st_ino))
            _audit(c, "register", key)
        return key

    def enable(self, root, enabled):
        if enabled:
            self.require_enabled()
        with self.store._tx() as c:
            if not c.execute("UPDATE input_roots SET enabled=?,epoch=epoch+1 WHERE id=?",
                             (int(enabled), root)).rowcount:
                raise InvalidInput("来源不存在")
            if not enabled:
                c.execute("UPDATE input_tasks SET state='queued',deadline=0,lease=NULL,attempts=attempts-1"
                          " WHERE state='running' AND version IN (SELECT v.id FROM input_versions v"
                          " JOIN input_assets a ON a.id=v.asset WHERE a.root=?)", (root,))
            _audit(c, "resume" if enabled else "pause", root)

    def grant(self, root, token, actions):
        if actions:
            self.require_enabled()
        if not set(actions) <= {"summary", "original"} or ("original" in actions and "summary" not in actions):
            raise InvalidInput("原件访问需同时授予摘要访问")
        with self.store._tx() as c:
            c.execute("DELETE FROM input_grants WHERE root=? AND token=?", (root, token))
            c.executemany("INSERT INTO input_grants VALUES(?,?,?)", [(root, token, a) for a in set(actions)])
            _audit(c, f"grant:{token}:" + ",".join(sorted(actions)), root)

    def forget(self, version):
        with self.store._tx() as c:
            row = c.execute("SELECT a.root,v.digest FROM input_versions v JOIN input_assets a"
                            " ON a.id=v.asset WHERE v.id=?", (version,)).fetchone()
            if not row:
                raise InvalidInput("版本不存在")
            c.execute("INSERT OR IGNORE INTO input_ignored VALUES(?,?)", tuple(row))
            c.execute("UPDATE input_roots SET epoch=epoch+1 WHERE id=?", (row[0],))
            c.execute("DELETE FROM input_versions WHERE digest=? AND asset IN"
                      " (SELECT id FROM input_assets WHERE root=?)", (row[1], row[0]))
            c.execute("UPDATE input_assets SET current_version=NULL WHERE root=? AND current_version"
                      " NOT IN (SELECT id FROM input_versions)", (row[0],))
            _audit(c, "forget", version)

    def scan(self, root, processor=Metadata.key):
        """Read outside write transactions. Never infer deletion after a partial traversal."""
        self.require_enabled()
        rows = self.store._query("SELECT * FROM input_roots WHERE id=? AND enabled=1", (root,))
        if not rows:
            raise InvalidInput("来源不存在或已暂停")
        r = rows[0]
        base = _directory(r)
        found = {}
        errors = []
        for parent, dirs, files in os.walk(base, onerror=errors.append):
            dirs[:] = [d for d in dirs if not (Path(parent) / d).is_symlink()]
            for name in files:
                path = Path(parent) / name
                if path.suffix.lower() not in (".jpg", ".jpeg", ".png") or path.is_symlink():
                    continue
                self.require_enabled()
                rel = str(path.relative_to(base))
                if not self.store._query("SELECT 1 FROM input_roots WHERE id=? AND enabled AND epoch=?",
                                         (root, r["epoch"])):
                    raise InvalidInput("来源已变更")
                try:
                    data, digest, identity = _read(r, rel)
                    found[rel] = (digest, identity, len(data))
                    del data
                except OSError:
                    errors.append(None)
        self.require_enabled()
        _directory(r)
        with self.store._tx() as c:
            if not c.execute("UPDATE input_roots SET epoch=epoch+1 WHERE id=? AND enabled AND epoch=?",
                             (root, r["epoch"])).rowcount:
                raise InvalidInput("来源已变更")
            old = {a["path"]: a for a in c.execute("SELECT * FROM input_assets WHERE root=?", (root,))}
            missing = {} if errors else {a["identity"]: a for path, a in old.items() if path not in found}
            _audit(c, "scan", root)
        # Short writer windows let recording receipts through during large scans.
        def check(c):
            self.require_enabled()
            if not c.execute("SELECT 1 FROM input_roots WHERE id=? AND enabled AND epoch=?",
                             (root, r["epoch"] + 1)).fetchone():
                raise InvalidInput("来源已变更，停止扫描")
        if not errors:
            absent = ((a["id"],) for path, a in old.items() if path not in found and a["present"])
            for chunk in batched(absent, 64):
                with self.store._tx() as c:
                    check(c)
                    c.executemany("UPDATE input_assets SET present=0 WHERE id=?", chunk)
                time.sleep(0.002)
        for chunk in batched(found.items(), 32):
            with self.store._tx() as c:
                check(c)
                for rel, (digest, identity, size) in chunk:
                    prior = old.get(rel) or missing.pop(identity, None)
                    asset = prior["id"] if prior else _id()
                    c.execute("INSERT INTO input_assets(id,root,path,identity) VALUES(?,?,?,?)"
                              " ON CONFLICT(id) DO UPDATE SET path=excluded.path,identity=excluded.identity,present=1",
                              (asset, root, rel, identity))
                    if c.execute("SELECT 1 FROM input_ignored WHERE root=? AND digest=?", (root, digest)).fetchone():
                        c.execute("UPDATE input_assets SET current_version=NULL WHERE id=?", (asset,))
                        continue
                    c.execute("INSERT OR IGNORE INTO input_versions VALUES(?,?,?,?,?)", (_id(), asset, digest, size, _now()))
                    vid = c.execute("SELECT id FROM input_versions WHERE asset=? AND digest=?", (asset, digest)).fetchone()[0]
                    c.execute("UPDATE input_assets SET current_version=? WHERE id=?", (vid, asset))
                    c.execute("INSERT OR IGNORE INTO input_tasks(id,version,processor,state) VALUES(?,?,?,'queued')",
                              (_id(), vid, processor))
            time.sleep(0.002)
        return {"files": len(found), "errors": len(errors)}

    def claim(self, processor: str | Iterable[str] | None = None, now=None):
        now = time.time() if now is None else now
        if isinstance(processor, str):
            processors = (processor,)
        else:
            processors = tuple(processor) if processor is not None else registered_processors()
        if not processors or not self.enabled():
            return None
        placeholders = ",".join("?" for _ in processors)
        if not self.store._query("SELECT 1" + ACTIVE + f" JOIN input_tasks t ON t.version=v.id WHERE t.processor IN ({placeholders})"
                                 " AND t.state IN ('queued','running') AND t.deadline<=? LIMIT 1", (*processors, now)):
            return None
        with self.store._tx() as c:
            c.execute("UPDATE input_tasks SET state='failed',error='timeout',lease=NULL"
                      " WHERE state='running' AND deadline<=? AND attempts>=?", (now, MAX_TRIES))
            row = c.execute("SELECT r.*,a.path AS relative,v.digest,t.id AS job,t.version,t.processor" + ACTIVE +
                            f" JOIN input_tasks t ON t.version=v.id WHERE t.processor IN ({placeholders})"
                            " AND t.state IN ('queued','running') AND t.deadline<=? AND t.attempts<?"
                            " ORDER BY t.state,t.deadline,t.rowid LIMIT 1", (*processors, now, MAX_TRIES)).fetchone()
            if not row:
                return None
            lease = _id()
            c.execute("UPDATE input_tasks SET state='running',lease=?,deadline=?,attempts=attempts+1 WHERE id=?",
                      (lease, now + LEASE_SECONDS, row["job"]))
            return dict(row, lease=lease)

    def release(self, job):
        with self.store._tx() as c:
            c.execute("UPDATE input_tasks SET state='queued',lease=NULL,deadline=0,attempts=attempts-1"
                      " WHERE id=? AND lease=? AND state='running'", (job["job"], job["lease"]))

    def finish(self, job, body, now=None, error=None):
        now = time.time() if now is None else now
        with self.store._tx() as c:
            if not self.enabled():
                c.execute("UPDATE input_tasks SET state='queued', lease=NULL, deadline=0, attempts=attempts-1"
                          " WHERE id=? AND lease=? AND state='running'", (job["job"], job["lease"]))
                return False
            current = c.execute("SELECT t.attempts" + ACTIVE + " JOIN input_tasks t ON t.version=v.id"
                                " WHERE t.id=? AND t.lease=? AND t.state='running' AND t.deadline>?",
                                (job["job"], job["lease"], now)).fetchone()
            if not current:
                return False
            attempts = current[0]
            state = ("failed" if attempts >= MAX_TRIES else "queued") if error else "done"
            c.execute("UPDATE input_tasks SET state=?,lease=NULL,error=?,deadline=? WHERE id=?",
                      (state, error, now + 2**attempts, job["job"]))
            if not error:
                result = Finding(body) if isinstance(body, str) else body
                previous = None
                if job["processor"] == Metadata.key:
                    # Follow the old header result through any local corrections.
                    previous = c.execute("""
                        WITH RECURSIVE history(id) AS (
                            SELECT id FROM input_events WHERE version=? AND processor='file-header:v1'
                            UNION SELECT e.id FROM input_events e JOIN history h ON e.replaces=h.id
                        )
                        SELECT e.id,e.kind,e.time_basis FROM history JOIN input_events e USING(id)
                        WHERE NOT EXISTS(SELECT 1 FROM input_events n WHERE n.replaces=e.id)
                    """, (job["version"],)).fetchone()
                stamp = to_iso(result.occurred_at) if result.occurred_at else None
                values = result.dimensions
                if previous and previous["kind"] == "confirmation":
                    key = previous["id"]
                    if previous["time_basis"] == "user":
                        values = {"format": values["format"]} if "format" in values else {}
                    elif stamp:
                        c.execute("UPDATE input_events SET occurred_at=?,time_basis=? WHERE id=?",
                                  (stamp, result.time_basis, key))
                else:
                    key = _id()
                    c.execute("INSERT INTO input_events(id,version,kind,processor,time_basis,occurred_at,confidence,"
                              "received_at,body,replaces) VALUES(?,?,?,?,?,?,?,?,?,?)",
                              (key, job["version"], result.kind, job["processor"], result.time_basis,
                               stamp, result.confidence, _now(), result.body, previous["id"] if previous else None))
                input_dimensions.save(c, key, values)
            return True

    def process(self, processor: Processor | str | None = None):
        if processor is None:
            processor = get_processor(Metadata.key) or Metadata()
        elif isinstance(processor, str):
            resolved = get_processor(processor)
            if resolved is None:
                raise InvalidInput(f"未注册的处理器: {processor}")
            processor = resolved
        job = self.claim(processor.key)
        if not job:
            return False
        try:
            data, digest, _ = _read(job, job["relative"])
            if digest != job["digest"]:
                raise ValueError("source changed")
            body = processor.describe(data)
            if not isinstance(body, Finding):
                raise ValueError("invalid result")
        except Exception as exc:
            return self.finish(job, "", error=type(exc).__name__)
        return self.finish(job, body)

    def task(self, key, retry=False):
        if retry:
            self.require_enabled()
        with self.store._tx() as c:
            state, allowed = ("queued", ("failed", "cancelled")) if retry else ("cancelled", ("queued", "running"))
            if not c.execute("UPDATE input_tasks SET state=?,lease=NULL,attempts=0,deadline=0,error=NULL"
                             " WHERE id=? AND state IN (?,?)", (state, key, *allowed)).rowcount:
                raise InvalidInput("任务不存在或状态不允许")
            _audit(c, state, key)

    def list_events(self, p, after="", limit=20, *, source_id=None, time_field="imported_at",
                    since=None, until=None, filters=None):
        if not 1 <= limit <= 100:
            raise InvalidInput("分页参数无效")
        column = {"imported_at": "v.received_at", "occurred_at": "e.occurred_at",
                  "processed_at": "e.received_at"}.get(time_field)
        if not column:
            raise InvalidInput("时间字段无效")
        start = _timestamp(since) if since is not None else None
        end = _timestamp(until) if until is not None else None
        if start and end and start >= end:
            raise InvalidInput("结束时间必须晚于开始时间")
        query = VISIBLE
        clause, params = input_dimensions.conditions(filters)
        query += clause
        args = [p.token_id, "summary", *params]
        if source_id is not None:
            query += " AND r.id=?"
            args.append(source_id)
        if start:
            query += f" AND {column}>=?"
            args.append(start)
        if end:
            query += f" AND {column}<?"
            args.append(end)
        # Keep undated events last, without substituting an import date for an occurrence.
        order = "COALESCE(e.occurred_at,'')" if time_field == "occurred_at" else column
        with self.store._tx() as c:
            authorize(self.store, c, p, self.enabled)
            if after:
                anchor = c.execute(f"SELECT {order}" + query + " AND e.id=?", (*args, after)).fetchone()
                if anchor is None:
                    raise InvalidInput("游标失效，请重新查询")
                query += f" AND ({order},e.id)<(?,?)"
                args.extend((anchor[0], after))
            rows = c.execute("SELECT e.id,e.version,e.kind,e.confidence,e.occurred_at,e.time_basis,"
                             "e.received_at,e.body,e.processor,r.id AS source_id,'directory' AS source_type,"
                             "a.id AS asset_id,v.received_at AS imported_at,e.received_at AS processed_at"
                             + query + f" ORDER BY {order} DESC,e.id DESC LIMIT ?",
                             (*args, limit+1)).fetchall()
            items = [dict(row) for row in rows[:limit]]
            input_dimensions.attach(c, items)
            cursor = items[-1]["id"] if len(rows) > limit else None
            for item in items:
                _audit(c, "summary", item["id"], str(p.token_id))
            return {"items": items, "next": cursor, "available_dimensions": input_dimensions.available("image")}

    def original(self, p, event):
        with self.store._tx() as c:
            evidence = Evidence.capture(self, c, p, [("original", event)])
            row = image_row(c, p, event, "original")
        try:
            data, digest, _ = _read(row, row["relative"])
        except OSError:
            raise PermissionDenied("原件不可用") from None
        with self.store._tx() as c:
            evidence.validate(self, c, p)
            if digest != row["digest"]:
                raise PermissionDenied("原件不可用")
            _audit(c, "original", event, str(p.token_id))
        return data

    def annotate(self, event, text, *, segment=None, fact=None, occurred_at=None):
        """Local confirmation. Evidence pointers stay private even for summary readers."""
        if not text.strip() or len(text) > 4000:
            raise InvalidInput("请填写 1 至 4000 字的确认记录")
        when = _timestamp(occurred_at) if occurred_at is not None else None
        key = _id()
        with self.store._tx() as c:
            if not c.execute("INSERT INTO input_events(id,version,kind,processor,occurred_at,time_basis,received_at,body,replaces)"
                             " SELECT ?,version,'confirmation','local',COALESCE(?,occurred_at),"
                             " CASE WHEN ? IS NULL THEN time_basis ELSE 'user' END,?,?,id FROM input_events e"
                             " WHERE id=? AND NOT EXISTS(SELECT 1 FROM input_events WHERE replaces=e.id)",
                             (key, when, when, _now(), text.strip(), event)).rowcount:
                raise InvalidInput("记录不存在或已被更正")
            c.execute("INSERT INTO input_dimensions SELECT ?,name,value FROM input_dimensions WHERE event=?",
                      (key, event))
            for name in (*input_dimensions.INFERRED, "_inference"):
                c.execute("DELETE FROM input_dimensions WHERE event=? AND name=?", (key, name))
            if when:
                input_dimensions.save(c, key, photo_time.fields(datetime.fromisoformat(occurred_at), "user"))
            c.execute("INSERT INTO input_links SELECT ?,segment,fact FROM input_links WHERE event=?", (key, event))
            if segment is not None:
                c.execute("INSERT OR IGNORE INTO input_links(event,segment) VALUES(?,?)", (key, segment))
            if fact is not None:
                c.execute("INSERT OR IGNORE INTO input_links(event,fact) VALUES(?,?)", (key, fact))
            _audit(c, "confirm", key)
        return key

    def rebind(self, root, folder):
        path = Path(folder).resolve(strict=True)
        if not path.is_dir():
            raise InvalidInput("需要目录")
        st = path.stat()
        with self.store._tx() as c:
            if not c.execute("UPDATE input_roots SET path=?,device=?,inode=?,epoch=epoch+1 WHERE id=? AND NOT enabled",
                             (str(path), st.st_dev, st.st_ino, root)).rowcount:
                raise InvalidInput("请先暂停来源")
            c.execute("DELETE FROM input_grants WHERE root=?", (root,))
            c.execute("UPDATE input_assets SET present=0 WHERE root=?", (root,))
            _audit(c, "rebind", root)

    def remove(self, root):
        with self.store._tx() as c:
            if not c.execute("DELETE FROM input_roots WHERE id=?", (root,)).rowcount:
                raise InvalidInput("来源不存在")
            _audit(c, "remove", root)
