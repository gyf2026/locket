"""Opt-in local assets. Only the local operator can register paths and grant access."""
from __future__ import annotations

import hashlib
import importlib.util
from io import BytesIO
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from itertools import batched
import os
import stat
import threading
import time
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from . import input_dimensions, photo_time
from .input_access import (
    ACTIVE,
    VISIBLE,
    Evidence,
    authorize,
    authorize_ref,
    image_row,
    verify_active_principal,
)
from .permissions import OWNER_SCOPE, has_scope
from .service import InvalidInput, PermissionDenied
from .store import Principal, Store
from .timeutil import to_iso, utcnow

MAX_BYTES = 16 * 1024 * 1024
MAX_TRIES = 3
LEASE_SECONDS = 120
MANAGED_ROOT_ID = "managed:references"
MANAGED_SOURCE_KINDS = frozenset({"photo", "screenshot", "generated", "reference"})
MANAGED_META_PREFIX = "input_asset_meta:"
IDEM_PREFIX = "input_idem:"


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


class RapidOCRProcessor:
    """Optional adapter over rapidocr_onnxruntime, loaded by the background worker."""

    key = "rapidocr:v1"

    def __init__(self) -> None:
        self._engine: Any = None

    @staticmethod
    def available() -> bool:
        return importlib.util.find_spec("rapidocr_onnxruntime") is not None

    def describe(self, data: bytes) -> Finding:
        if self._engine is None:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-not-found]
            self._engine = RapidOCR()
        result, _ = self._engine(data)
        lines = [str(item[1]).strip() for item in (result or []) if len(item) >= 2 and str(item[1]).strip()]
        text = "\n".join(lines)[:3500]
        return Finding(f"OCR: {text}" if text else "OCR: 无可识别文字", kind="observation", time_basis="unknown")


PROCESSOR_REGISTRY = ProcessorRegistry()
PROCESSOR_REGISTRY.register(Metadata.key, Metadata)
if RapidOCRProcessor.available():
    PROCESSOR_REGISTRY.register(RapidOCRProcessor.key, RapidOCRProcessor)


def _image_header(data: bytes, media_type: str = "") -> tuple[str, str]:
    if data.startswith(b"\xff\xd8\xff"):
        fmt, ext, expected_mt = "JPEG", ".jpg", {"", "image/jpeg", "image/jpg"}
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        fmt, ext, expected_mt = "PNG", ".png", {"", "image/png"}
    else:
        raise InvalidInput("仅支持 JPEG 或 PNG 图片")
    if media_type and media_type.strip().lower() not in expected_mt:
        raise InvalidInput("media_type 与图片实际格式不匹配")
    return fmt, ext


def _image_pixel_size(data: bytes, fmt: str) -> tuple[int, int] | None:
    try:
        from PIL import Image
        with Image.open(BytesIO(data), formats=[fmt]) as img:
            w, h = img.size
            return (int(w), int(h)) if w > 0 and h > 0 else None
    except Exception:
        return None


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


def _directory_id(info):
    # Windows file IDs can exceed 64 bits. Keep large values as prefixed text
    # so SQLite INTEGER affinity cannot round them to floating point.
    return tuple(n if -(1 << 63) <= n < (1 << 63) else hex(n) for n in (info.st_dev, info.st_ino))


def _directory(row):
    path = Path(row["path"])
    info = path.stat()
    if (path.resolve(strict=True) != path or _directory_id(info) != (row["device"], row["inode"])):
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
                      (key, str(path), *_directory_id(st)))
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
                c.execute("UPDATE managed_ocr SET state='cancelled' WHERE state='pending' AND event IN"
                          " (SELECT e.id FROM input_events e JOIN input_versions v ON e.version=v.id"
                          " JOIN input_assets a ON v.asset=a.id WHERE a.root=?)", (root,))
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
            if row[0] == MANAGED_ROOT_ID:
                c.execute("UPDATE managed_ocr SET epoch=epoch+1 WHERE state='pending'")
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
                    since=None, until=None, filters=None, text=""):
        if not 1 <= limit <= 100:
            raise InvalidInput("分页参数无效")
        column = {"imported_at": "v.received_at", "occurred_at": "e.occurred_at",
                  "processed_at": "coalesce((SELECT processed_at FROM managed_ocr WHERE event=e.id),e.received_at)"}.get(time_field)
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
        if len(text) > 200:
            raise InvalidInput("检索文本不能超过 200 个字符")
        if text.strip():
            query += " AND instr(lower(e.body),lower(?))>0"
            args.append(text.strip())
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
                             "e.received_at,e.body,e.processor,r.id AS source_id,"
                             "CASE WHEN r.id LIKE 'managed:%' THEN 'managed' ELSE 'directory' END AS source_type,"
                             "a.id AS asset_id,v.received_at AS imported_at,e.received_at AS processed_at"
                             + query + f" ORDER BY {order} DESC,e.id DESC LIMIT ?",
                             (*args, limit+1)).fetchall()
            items = [dict(row) for row in rows[:limit]]
            input_dimensions.attach(c, items)
            if items:
                versions = tuple({item["version"] for item in items})
                slots = ",".join("?" for _ in versions)
                meta_by_ver = {
                    r[0][len(MANAGED_META_PREFIX):]: json.loads(r[1])
                    for r in c.execute(
                        f"SELECT key,value FROM ctx_state WHERE key IN ({slots})",
                        tuple(f"{MANAGED_META_PREFIX}{v}" for v in versions),
                    )
                }
                submissions = {r["event"]: json.loads(r["metadata"]) for r in c.execute(
                    "SELECT event,metadata FROM managed_submissions WHERE event IN (" + ",".join("?" for _ in items) + ")",
                    tuple(item["id"] for item in items))}
                jobs = {r["event"]: r for r in c.execute(
                    "SELECT event,state,processed_at FROM managed_ocr WHERE event IN (" + ",".join("?" for _ in items) + ")",
                    tuple(item["id"] for item in items))}
                for item in items:
                    if job := jobs.get(item["id"]):
                        item["ocr_state"] = job["state"]
                        item["processed_at"] = job["processed_at"] or item["processed_at"]
                    meta = submissions.get(item["id"]) or meta_by_ver.get(item["version"])
                    if meta:
                        item["submitted_by"] = meta.get("submitted_by", "")
                        item["source_kind"] = meta.get("source_kind", "")
                        item["origin"] = "user_confirmed" if item["kind"] == "confirmation" else meta.get("origin", "agent_submitted")
            cursor = items[-1]["id"] if len(rows) > limit else None
            for item in items:
                _audit(c, "summary", item["id"], str(p.token_id))
            return {"items": items, "next": cursor, "available_dimensions": input_dimensions.available("image")}

    def submit_managed_asset(
        self,
        principal: Principal,
        *,
        data_bytes: bytes,
        filename_hint: str = "",
        media_type: str = "",
        source_kind: str = "reference",
        note: str = "",
        occurred_at: str | datetime | None = None,
        time_basis: str = "unknown",
        idempotency_key: str = "",
        fact_id: int | None = None,
        managed_dir: Path | str | None = None,
    ) -> dict[str, Any]:
        """Accept a managed multimodal reference asset isolated from user local directories."""
        self.require_enabled()
        _ = filename_hint  # Never embed untrusted client filenames into filesystem paths or summaries.
        if source_kind not in MANAGED_SOURCE_KINDS:
            raise InvalidInput(f"source_kind 只能是 {sorted(MANAGED_SOURCE_KINDS)}")
        if not isinstance(data_bytes, (bytes, bytearray)) or not 0 < len(data_bytes) <= MAX_BYTES:
            raise InvalidInput(f"参考资料大小须在 1 到 {MAX_BYTES} 字节之间")
        raw = bytes(data_bytes)
        fmt, ext = _image_header(raw, media_type)
        clean_note = str(note or "").strip()
        if len(clean_note) > 2000:
            raise InvalidInput("note 最多 2000 字")
        idem_key = str(idempotency_key or "").strip()
        if len(idem_key) > 128:
            raise InvalidInput("idempotency_key 最多 128 字符")
        explicit_occ: str | None = None
        explicit_dt: datetime | None = None
        if occurred_at is None or occurred_at == "":
            if time_basis not in ("unknown", ""):
                raise InvalidInput("未知时间不能声明时间依据")
            explicit_basis = "unknown"
        else:
            if isinstance(occurred_at, datetime):
                if occurred_at.utcoffset() is None or occurred_at.microsecond % 1000:
                    raise InvalidInput("请提供带时区的 ISO 8601 时间，精度最高为毫秒")
                explicit_dt = occurred_at
                explicit_occ = to_iso(occurred_at)
            else:
                explicit_occ = _timestamp(str(occurred_at))
                explicit_dt = datetime.fromisoformat(explicit_occ)
            if time_basis not in ("capture", "metadata", "user"):
                raise InvalidInput("提供发生时间时 time_basis 只能是 capture、metadata 或 user")
            explicit_basis = time_basis

        digest = hashlib.sha256(raw).hexdigest()
        with self.store._lock:
            c_ro = self.store._conn
            current = verify_active_principal(self.store, c_ro, principal)
            if current is None or current.bounded or (OWNER_SCOPE not in current.scopes and not has_scope(current, "memory:write")):
                raise PermissionDenied("需要未限定项目的 memory:write 权限")
            if fact_id is not None:
                if int(fact_id) <= 0 or authorize_ref(self.store, c_ro, current, "fact", str(int(fact_id))) is None:
                    raise PermissionDenied("关联事实不存在或无权限", code="not_found")
            if idem_key:
                row = c_ro.execute("SELECT value FROM ctx_state WHERE key=?", (f"{IDEM_PREFIX}{current.name}\x00{idem_key}",)).fetchone()
                if row:
                    saved = json.loads(row[0])
                    if saved["digest"] != digest:
                        raise InvalidInput("idempotency_key 冲突：相同幂等键不能提交不同内容", code="idempotency_conflict")
                    return {**saved["response"], "deduplicated": True}

        meta_finding = (get_processor(Metadata.key) or Metadata()).describe(raw)
        pixel_size = _image_pixel_size(raw, fmt)
        ocr_state = "pending" if RapidOCRProcessor.key in registered_processors() else "not_installed"
        processors = [Metadata.key]

        eff_occ = explicit_occ if explicit_occ is not None else (to_iso(meta_finding.occurred_at) if meta_finding.occurred_at else None)
        eff_basis = explicit_basis if explicit_occ is not None else meta_finding.time_basis
        dims_to_save = dict(meta_finding.dimensions)
        if explicit_dt is not None:
            dims_to_save.update(photo_time.fields(explicit_dt, explicit_basis))

        base_dir = Path(managed_dir) if managed_dir is not None else (self.store.db_path.parent / "inputs" / "managed")
        base_dir.mkdir(parents=True, exist_ok=True)
        base_dir = base_dir.resolve(strict=True)
        dir_stat = base_dir.stat()
        rel_name = f"{digest}{ext}"
        dest = base_dir / rel_name
        if dest.is_symlink() or (dest.exists() and (
                not dest.is_file() or dest.stat().st_size != len(raw) or hashlib.sha256(dest.read_bytes()).hexdigest() != digest)):
            raise InvalidInput("受管文件与原内容不符，请核对来源")
        if not dest.exists():
            tmp_dest = base_dir / f".tmp-{_id()}{ext}"
            tmp_dest.write_bytes(raw)
            os.replace(tmp_dest, dest)
        file_stat = dest.stat()
        identity = f"{file_stat.st_dev}:{file_stat.st_ino}"

        size_hint = f" · {pixel_size[0]}x{pixel_size[1]}" if pixel_size else ""
        parts = [f"[{source_kind}] {meta_finding.body}{size_hint} · by {current.name} (agent_submitted)"]
        if clean_note:
            parts.append(clean_note)
        body = "\n".join(parts)
        processor_label = "+".join(processors)
        now_iso = _now()

        with self.store._tx() as c:
            current = verify_active_principal(self.store, c, principal)
            if current is None or current.bounded or (OWNER_SCOPE not in current.scopes and not has_scope(current, "memory:write")):
                raise PermissionDenied("需要未限定项目的 memory:write 权限")
            if idem_key:
                row = c.execute("SELECT value FROM ctx_state WHERE key=?", (f"{IDEM_PREFIX}{current.name}\x00{idem_key}",)).fetchone()
                if row:
                    saved = json.loads(row[0])
                    if saved["digest"] != digest:
                        raise InvalidInput("idempotency_key 冲突：相同幂等键不能提交不同内容", code="idempotency_conflict")
                    return {**saved["response"], "deduplicated": True}

            if fact_id is not None and authorize_ref(self.store, c, current, "fact", str(int(fact_id))) is None:
                raise PermissionDenied("关联事实不存在或无权限", code="not_found")
            conflict = c.execute("SELECT id FROM input_roots WHERE path=? AND id!=?", (str(base_dir), MANAGED_ROOT_ID)).fetchone()
            if conflict:
                raise InvalidInput("受管参考资料目录不能与本地目录重复")
            existing_root = c.execute("SELECT * FROM input_roots WHERE id=?", (MANAGED_ROOT_ID,)).fetchone()
            if existing_root is None:
                c.execute(
                    "INSERT INTO input_roots(id,path,device,inode,enabled,epoch) VALUES(?,?,?,?,1,0)",
                    (MANAGED_ROOT_ID, str(base_dir), *_directory_id(dir_stat)),
                )
            elif (existing_root["path"] != str(base_dir) or
                  (existing_root["device"], existing_root["inode"]) != _directory_id(dir_stat)):
                raise InvalidInput("受管目录已变化，请先核对来源")
            elif not existing_root["enabled"]:
                raise InvalidInput("受管参考资料库已暂停")

            existing_asset = c.execute(
                "SELECT id FROM input_assets WHERE root=? AND path=?", (MANAGED_ROOT_ID, rel_name),
            ).fetchone()
            asset_id = existing_asset["id"] if existing_asset else _id()
            c.execute(
                "INSERT INTO input_assets(id,root,path,identity,present) VALUES(?,?,?,?,1)"
                " ON CONFLICT(id) DO UPDATE SET identity=excluded.identity,present=1",
                (asset_id, MANAGED_ROOT_ID, rel_name, identity),
            )
            c.execute("INSERT OR IGNORE INTO input_versions VALUES(?,?,?,?,?)", (_id(), asset_id, digest, len(raw), now_iso))
            version_id = c.execute("SELECT id FROM input_versions WHERE asset=? AND digest=?", (asset_id, digest)).fetchone()[0]
            c.execute("UPDATE input_assets SET current_version=? WHERE id=?", (version_id, asset_id))

            event_id = _id()
            c.execute(
                "INSERT INTO input_events(id,version,kind,processor,occurred_at,time_basis,confidence,received_at,body,replaces)"
                " VALUES(?,?,?,?,?,?,?,?,?,NULL)",
                (event_id, version_id, "observation", processor_label, eff_occ, eff_basis, None, now_iso, body),
            )
            input_dimensions.save(c, event_id, dims_to_save)
            c.execute("INSERT INTO managed_ocr(event,token,revision,epoch,state)"
                      " SELECT ?,?,?,epoch,? FROM input_roots WHERE id=?",
                      (event_id, current.token_id, current.revision, ocr_state, MANAGED_ROOT_ID))
            meta_payload = {
                "submitted_by": current.name,
                "source_kind": source_kind,
                "origin": "agent_submitted",
                "processor": processor_label,
                "size": list(pixel_size) if pixel_size else None,
            }
            c.execute(
                "INSERT INTO managed_submissions VALUES(?,?)",
                (event_id, json.dumps(meta_payload, ensure_ascii=False)),
            )
            link_id = None
            if fact_id is not None:
                link_id = _id()
                c.execute(
                    "INSERT INTO evidence_links(id,src_kind,src_id,dst_kind,dst_id,relation,origin,state,note,created_at,actor)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(src_kind,src_id,dst_kind,dst_id,relation) DO UPDATE SET"
                    " state='confirmed',note=CASE WHEN excluded.note!='' THEN excluded.note ELSE evidence_links.note END",
                    (link_id, "fact", str(int(fact_id)), "input_event", event_id, "references", "agent", "confirmed", clean_note, now_iso, current.name),
                )
                link_id = c.execute(
                    "SELECT id FROM evidence_links WHERE src_kind='fact' AND src_id=? AND dst_kind='input_event' AND dst_id=? AND relation='references'",
                    (str(int(fact_id)), event_id),
                ).fetchone()[0]
            response = {
                "source_id": MANAGED_ROOT_ID,
                "source_type": "managed",
                "asset_id": asset_id,
                "version_id": version_id,
                "event_id": event_id,
                "digest": digest,
                "source_kind": source_kind,
                "submitted_by": current.name,
                "origin": "agent_submitted",
                "processor": processor_label,
                "ocr_state": ocr_state,
                "occurred_at": eff_occ,
                "time_basis": eff_basis,
                "body": body,
                "dimensions": dims_to_save,
                "deduplicated": False,
            }
            if fact_id is not None:
                response["fact_id"] = int(fact_id)
                response["link_id"] = link_id
            if idem_key:
                c.execute(
                    "INSERT OR REPLACE INTO ctx_state(key,value) VALUES(?,?)",
                    (f"{IDEM_PREFIX}{current.name}\x00{idem_key}", json.dumps({"digest": digest, "response": response}, ensure_ascii=False)),
                )
            _audit(c, "submit_managed", event_id, current.name)
            return response

    def process_ocr(self, resource=None):
        """One leased job. Verify source, credential and correction again after slow inference."""
        from . import agent_access
        if not self.enabled():
            return False
        now = time.time()
        query = ("SELECT r.*,a.path AS relative,v.digest,e.id AS event,j.token,j.revision,j.lease"
                 + ACTIVE + " JOIN input_events e ON e.version=v.id JOIN managed_ocr j ON j.event=e.id"
                 " WHERE r.id=? AND j.epoch=r.epoch AND j.state='pending'"
                 " AND NOT EXISTS(SELECT 1 FROM input_events n WHERE n.replaces=e.id)")

        def authorized(c, row):
            if row["token"] is None:
                return True
            token = c.execute("SELECT hash FROM tokens WHERE id=?", (row["token"],)).fetchone()
            p = agent_access.read_principal(self.store, token[0]) if token else None
            return p and p.revision == row["revision"] and not p.bounded and has_scope(p, "memory:write")

        with self.store._tx() as c:
            row = c.execute(query + " AND j.lease<=? ORDER BY j.rowid LIMIT 1", (MANAGED_ROOT_ID, now)).fetchone()
            if not row:
                return False
            event = row["event"]
            if not authorized(c, row):
                c.execute("UPDATE managed_ocr SET state='cancelled' WHERE event=?", (event,))
                return True
            lease = now + LEASE_SECONDS
            c.execute("UPDATE managed_ocr SET lease=? WHERE event=?", (lease, event))
        text = ""
        try:
            raw, digest, _ = _read(row, row["relative"])
            if digest != row["digest"]:
                raise OSError("图片内容已变化")
            if resource is None:
                processor = get_processor(RapidOCRProcessor.key)
                text = processor.describe(raw).body if processor else ""
            else:
                with resource.use() as processor:
                    text = processor.describe(raw).body if processor else ""
            if not processor:
                state = "not_installed"
            elif not text or text == "OCR: 无可识别文字":
                state = "empty"
            else:
                state = "done"
        except Exception:
            state = "failed"
            if resource is not None:
                resource.release()
        with self.store._tx() as c:
            live = c.execute(query + " AND e.id=? AND j.lease=?", (MANAGED_ROOT_ID, event, lease)).fetchone()
            if not live or not self.enabled() or not authorized(c, live):
                state = "cancelled"
            if state == "done":
                c.execute("UPDATE input_events SET body=body||char(10)||?,processor=processor||? WHERE id=?",
                          (text, "+" + RapidOCRProcessor.key, event))
            c.execute("UPDATE managed_ocr SET state=?,processed_at=? WHERE event=? AND lease=?", (state, _now(), event, lease))
        return True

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
            c.execute("INSERT INTO managed_submissions SELECT ?,metadata FROM managed_submissions WHERE event=?",
                      (key, event))
            c.execute("UPDATE managed_ocr SET state='cancelled' WHERE event=? AND state='pending'", (event,))
            c.execute("INSERT INTO input_dimensions SELECT ?,name,value FROM input_dimensions WHERE event=?",
                      (key, event))
            for name in (*input_dimensions.INFERRED, "_inference"):
                c.execute("DELETE FROM input_dimensions WHERE event=? AND name=?", (key, name))
            if when:
                input_dimensions.save(c, key, photo_time.fields(datetime.fromisoformat(occurred_at), "user"))
            c.execute("INSERT INTO input_links SELECT ?,segment,fact FROM input_links WHERE event=?", (key, event))
            for link in c.execute(
                "SELECT src_kind,src_id,dst_kind,dst_id,relation,origin,state,note,created_at,actor FROM evidence_links"
                " WHERE (src_kind='input_event' AND src_id=?) OR (dst_kind='input_event' AND dst_id=?)",
                (event, event),
            ).fetchall():
                src_id = key if (link["src_kind"] == "input_event" and link["src_id"] == event) else link["src_id"]
                dst_id = key if (link["dst_kind"] == "input_event" and link["dst_id"] == event) else link["dst_id"]
                c.execute(
                    "INSERT OR IGNORE INTO evidence_links(id,src_kind,src_id,dst_kind,dst_id,relation,origin,state,note,created_at,actor)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (_id(), link["src_kind"], src_id, link["dst_kind"], dst_id, link["relation"],
                     link["origin"], link["state"], link["note"], link["created_at"], link["actor"]),
                )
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
                             (str(path), *_directory_id(st), root)).rowcount:
                raise InvalidInput("请先暂停来源")
            c.execute("DELETE FROM input_grants WHERE root=?", (root,))
            c.execute("UPDATE input_assets SET present=0 WHERE root=?", (root,))
            _audit(c, "rebind", root)

    def remove(self, root):
        with self.store._tx() as c:
            if not c.execute("DELETE FROM input_roots WHERE id=?", (root,)).rowcount:
                raise InvalidInput("来源不存在")
            _audit(c, "remove", root)
