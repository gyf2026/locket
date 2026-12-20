"""Versioned UTF-8 archives. Restore portable records into the current installation."""
from __future__ import annotations

import base64
import hashlib
import json
import math
import sqlite3
import struct
from dataclasses import asdict
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .asr_models import catalog_names
from .config import Config, DEFAULTS, is_local_url
from .corrections import contains_term, correction_pairs
from .settings import env_overrides
from .store import COMMITMENT_CATEGORIES, MEMORY_KINDS, SOURCE_KINDS, TAG_TYPES, Store
from .timeutil import from_iso, to_iso

FORMAT = "locket-portable"
SCOPES = ("memories", "voiceprints", "settings")
MAX_ARCHIVE = 64 * 1024 * 1024
SEGMENTS = "started_at ended_at language text speaker speaker_label speaker_confirmed heard_by".split()
MEMORIES = "created_at kind text covers_from covers_to confidence title details edited_at edited_by".split()
EDIT = "at editor reason before_json".split()
VOICE = "person source label dim model created_at".split()
APP_SETTINGS = (
    "timezone", "sources.mic.enabled", "sources.mic.auto_start", "sources.network.enabled", "sources.merge.enabled", "sources.merge.min_similarity",
    "asr.provider", "asr.model", "asr.language", "asr.cloud.provider", "asr.cloud.base_url", "asr.cloud.model",
    "llm.provider", "llm.base_url", "llm.model", "speaker.enabled", "speaker.threshold",
    "tts.provider", "tts.speed", "tts.cloud.base_url", "tts.cloud.model", "tts.cloud.voice",
    "xiaozhi.enabled", "xiaozhi.wake_words", "xiaozhi.websocket_url", "access.public_url",
    "summarize.interval_minutes", "summarize.vocabulary", "summarize.focus", "summarize.ignore",
    "summarize.window_gap_minutes", "retention.audio_hours", "search.semantic", "search.min_score",
    "updates.check_enabled", "updates.mirror",
)
ENDPOINTS = ("llm", "asr.cloud", "tts.cloud")
URL_KEYS = frozenset({*(p + ".base_url" for p in ENDPOINTS), "access.public_url", "xiaozhi.websocket_url"})


def selected_scopes(raw: str) -> list[str]:
    scopes = list(dict.fromkeys(raw.split(","))) if raw else []
    if not scopes or not set(scopes) <= set(SCOPES):
        raise ValueError("请至少选择一种有效的导入或导出范围")
    return scopes


def _values(cfg: Config) -> dict[str, Any]:
    all_settings = asdict(cfg) | {
        "sources": {"mic": asdict(cfg.mic), "network": {"enabled": cfg.network_enabled}, "merge": asdict(cfg.merge)},
        "retention": {"audio_hours": cfg.audio_hours},
        "access": {"public_url": cfg.public_url},
        "summarize": {
            "interval_minutes": cfg.summarize_interval_minutes,
            "vocabulary": list(cfg.summary_vocabulary),
            "focus": cfg.summary_focus,
            "ignore": cfg.summary_ignore,
            "window_gap_minutes": cfg.summary_gap_minutes,
        },
    }
    all_settings["tts"]["cloud"]["voice"] = cfg.tts.voice
    return {key: _get(all_settings, key) for key in APP_SETTINGS}


def _get(data: dict[str, Any], key: str) -> Any:
    for part in key.split("."):
        data = data[part]
    return data


def _safe_url(value: str, key: str) -> bool:
    if not value:
        return True
    url = urlsplit(value)
    allowed = ("ws", "wss") if key == "xiaozhi.websocket_url" else ("http", "https")
    return bool(url.hostname and url.scheme in allowed and not any(
        (url.username, url.password, url.query, url.fragment, "\\" in value, any(c.isspace() for c in value))
    ))


def _settings_export(cfg: Config) -> dict[str, Any]:
    values = _values(cfg)
    if values["asr.model"] not in catalog_names():
        values.pop("asr.model")
    return {key: value for key, value in values.items() if key not in URL_KEYS or _safe_url(value, key)}


def _rows(c: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    return [dict(row) for row in c.execute(sql, params)]


def _memory_export(c: sqlite3.Connection, since: str, until: str) -> dict:
    def window(column: str) -> tuple[str, tuple]:
        return f"(? = '' OR {column} >= ?) AND (? = '' OR {column} < ?)", (since, since, until, until)

    sw, sp = window("s.started_at")
    mw, mp = window("COALESCE(m.covers_from, m.created_at)")
    segments = _rows(c, f"SELECT s.id, s.source_id, {', '.join(SEGMENTS)} FROM segments s WHERE {sw} ORDER BY s.id", sp)
    memories = _rows(c, f"SELECT m.id, m.source_id, {', '.join(MEMORIES)} FROM memories m WHERE {mw} ORDER BY m.id", mp)
    sources = {row["source_id"] for row in segments + memories}
    segment_ids = {row["id"] for row in segments}
    by_memory = {row["id"]: row for row in memories}
    for row in memories:
        row.update(tags={}, edits=[], segments=[], sources=[])
    for mid, kind, value in c.execute(
        f"SELECT t.memory_id, t.type, t.value FROM memory_tags t JOIN memories m ON m.id=t.memory_id WHERE {mw} ORDER BY t.rowid", mp,
    ):
        by_memory[mid]["tags"].setdefault(kind, []).append(value)
    for edit in _rows(c, f"SELECT e.memory_id, {', '.join('e.' + k for k in EDIT)} FROM memory_edits e"
                      f" JOIN memories m ON m.id=e.memory_id WHERE {mw} ORDER BY e.id", mp):
        by_memory[edit.pop("memory_id")]["edits"].append(edit)
    for mid, observed, canonical in c.execute(
        f"SELECT c.memory_id, c.observed, c.canonical FROM memory_corrections c JOIN memories m ON m.id=c.memory_id"
        f" WHERE {mw} ORDER BY c.rowid", mp,
    ):
        by_memory[mid].setdefault("corrections", []).append([observed, canonical])
    for mid, sid in c.execute(
        f"SELECT s.memory_id, s.segment_id FROM summary_segments s JOIN memories m ON m.id=s.memory_id WHERE {mw}", mp,
    ):
        if sid in segment_ids:
            by_memory[mid]["segments"].append(sid)
    for mid, sid in c.execute(
        f"SELECT m.id, s.id FROM memories m JOIN segments s ON s.started_at >= m.covers_from AND s.started_at < m.covers_to"
        f" LEFT JOIN summary_state st ON st.memory_id=m.id WHERE {mw} AND COALESCE(st.linked,0)=0"
        " AND m.kind IN ('conversation','summary')", mp,
    ):
        if sid in segment_ids:
            by_memory[mid]["segments"].append(sid)
    for mid, sid in c.execute(
        f"SELECT ms.memory_id, ms.source_id FROM memory_sources ms JOIN memories m ON m.id=ms.memory_id WHERE {mw}", mp,
    ):
        by_memory[mid]["sources"].append(sid)
        sources.add(sid)
    for mid, revision in c.execute(
        f"SELECT st.memory_id, st.revision FROM summary_state st JOIN memories m ON m.id=st.memory_id WHERE {mw}", mp,
    ):
        by_memory[mid]["refresh"] = bool(revision)
    for cs in _rows(
        c,
        f"SELECT cs.memory_id, cs.category, cs.item_key, cs.done, cs.updated_at, cs.updated_by"
        f" FROM commitment_states cs JOIN memories m ON m.id=cs.memory_id WHERE {mw}",
        mp,
    ):
        by_memory[cs.pop("memory_id")].setdefault("commitment_states", []).append(cs)
    exported_sources = [row for row in _rows(c, "SELECT id, name, kind FROM sources ORDER BY id") if row["id"] in sources]
    source_names = {row["name"] for row in exported_sources}
    source_meta = {
        r["source_name"]: {"alias": r["alias"], "note": r["note"], "updated_at": r["updated_at"]}
        for r in _rows(c, "SELECT source_name, alias, note, updated_at FROM source_meta")
        if r["source_name"] in source_names
    }
    res: dict[str, Any] = {
        "sources": exported_sources,
        "segments": segments, "memories": memories,
    }
    if source_meta:
        res["source_meta"] = source_meta
    return res


def export_archive(store: Store, cfg: Config, scopes: list[str], since: str = "", until: str = "") -> dict:
    if since and until and until <= since:
        raise ValueError("结束时间必须晚于开始时间")
    sections = {}
    if "settings" in scopes:
        sections["settings"] = _settings_export(cfg)
    if "memories" in scopes or "voiceprints" in scopes:
        from . import db_crypto

        def _dump(c: sqlite3.Connection) -> None:
            if "memories" in scopes:
                sections["memories"] = _memory_export(c, since, until)
            if "voiceprints" in scopes:
                samples = _rows(c, f"SELECT {', '.join(VOICE)}, vector FROM voice_samples ORDER BY id")
                for sample in samples:
                    sample["vector"] = base64.b64encode(sample["vector"]).decode("ascii")
                sections["voiceprints"] = samples

        if str(store.db_path) != ":memory:" and store.db_path.is_file():
            # 使用独立只读 WAL 连接导出，避免占用全局写锁。
            reader = db_crypto.connect(store.db_path, isolation_level=None)
            try:
                reader.row_factory = db_crypto.row_factory(reader)
                reader.execute("PRAGMA busy_timeout = 5000")
                reader.execute("PRAGMA query_only = ON")
                reader.execute("BEGIN DEFERRED")
                try:
                    _dump(reader)
                finally:
                    if reader.in_transaction:
                        reader.execute("ROLLBACK")
            finally:
                reader.close()
        else:
            with store._lock:
                _dump(store._conn)
    return {"format": FORMAT, "version": 1, "sections": sections}


def read_archive(raw: bytes) -> dict:
    try:
        doc = json.loads(raw)
        sections = doc["sections"]
        if (doc["format"] != FORMAT or type(doc["version"]) is not int or doc["version"] != 1
                or not isinstance(sections, dict) or not sections or set(sections) - set(SCOPES)):
            raise ValueError
        for kind in ("memories", "settings"):
            if kind in sections and not isinstance(sections[kind], dict):
                raise ValueError
        if "voiceprints" in sections and not isinstance(sections["voiceprints"], list):
            raise ValueError
        return sections
    except (ValueError, TypeError, KeyError, RecursionError):
        raise ValueError("无法读取此文件，请选择 Locket 导出的兼容文件") from None


def _list(data: dict, key: str) -> list[dict]:
    rows = data[key]
    if not isinstance(rows, list) or any(not isinstance(item, dict) for item in rows):
        raise ValueError(f"导入档案中的 {key} 格式无效")
    return rows


def _time(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("无效的记录时间")
    dt = from_iso(value)
    if dt.tzinfo is None:
        raise ValueError("记录时间缺少时区")
    return to_iso(dt)


def _stable_fingerprint(data: Any) -> str:
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _insert(c: sqlite3.Connection, table: str, values: dict) -> int:
    cols = ", ".join(values)
    placeholders = ", ".join("?" for _ in values)
    return int(c.execute(f"INSERT INTO {table} ({cols}) VALUES ({placeholders})", list(values.values())).lastrowid)


def _validated_voice(row: dict) -> dict:
    values = {key: row[key] for key in VOICE}
    dim = values["dim"]
    if type(dim) is not int or not 1 <= dim <= 2048:
        raise ValueError("声纹维度无效")
    for key in ("person", "source", "label", "model"):
        if not isinstance(values[key], str) or len(values[key]) > 255 or "\0" in values[key]:
            raise ValueError("声纹资料无效")
    values["created_at"] = _time(values["created_at"])
    vector = base64.b64decode(row["vector"], validate=True)
    default_model = urlsplit(DEFAULTS["speaker"]["model_url"]).path.rsplit("/", 1)[-1].removesuffix(".onnx")
    if values["model"] == default_model and dim != 192:
        raise ValueError("CAM++ 声纹维度无效")
    if len(vector) != dim * 4 or not all(math.isfinite(v) for (v,) in struct.iter_unpack("<f", vector)):
        raise ValueError("声纹向量无效")
    return values | {"vector": vector}


def _import_voice(c: sqlite3.Connection, rows: list[dict]) -> int:
    added = 0
    for row in rows:
        values = _validated_voice(row)
        person, source, model, vector = (values[k] for k in ("person", "source", "model", "vector"))
        if c.execute("SELECT 1 FROM voice_samples WHERE model=? AND dim!=?", (model, values["dim"])).fetchone():
            raise ValueError("声纹维度与现有的同名模型不一致")
        if c.execute("SELECT 1 FROM voice_samples WHERE person=? AND source=? AND model=? AND vector=?",
                     (person, source, model, vector)).fetchone():
            continue
        _insert(c, "voice_samples", values)
        added += 1
    return added


def _record(row: dict, keys: list[str]) -> dict:
    values = {key: row[key] for key in keys}
    for key, value in values.items():
        if key in {"started_at", "ended_at", "created_at", "covers_from", "covers_to", "edited_at", "at"}:
            if value is None and key in {"covers_from", "covers_to", "edited_at"}:
                continue
            values[key] = _time(value)
        elif key == "speaker_confirmed":
            if type(value) is not int or value not in (0, 1):
                raise ValueError("说话人确认状态无效")
        elif key == "confidence":
            if value is not None and (type(value) not in (int, float) or not 0 <= value <= 1):
                raise ValueError("置信度无效")
        elif value is not None and not isinstance(value, str):
            raise ValueError(f"字段 {key} 的格式无效")
    if not isinstance(row["text"], str):
        raise ValueError("记忆缺少正文")
    return values


def _source_ids(c: sqlite3.Connection, rows: list[dict]) -> dict[int, int]:
    result = {}
    for row in rows:
        source, kind = row["name"], row["kind"]
        if not isinstance(source, str) or not source or kind not in SOURCE_KINDS:
            raise ValueError("来源资料无效")
        write_name = source
        while existing := c.execute("SELECT id, kind FROM sources WHERE name=?", (write_name,)).fetchone():
            if existing["kind"] == kind:
                break
            write_name += f" ({kind})"
        result[row["id"]] = existing["id"] if existing else _insert(c, "sources", {"name": write_name, "kind": kind})
    return result


def _import_memories(c: sqlite3.Connection, data: dict) -> dict:
    sources = _source_ids(c, _list(data, "sources"))
    segments: dict[int, int] = {}
    memories = _list(data, "memories")
    for row in _list(data, "segments"):
        fields = _record(row, SEGMENTS) | {"source_id": sources[row["source_id"]]}
        sid = _insert(c, "segments", fields)
        segments[row["id"]] = sid
        c.execute("INSERT INTO portable_segments(segment_id) VALUES (?)", (sid,))
    for row in memories:
        fields = _record(row, MEMORIES) | {"source_id": sources[row["source_id"]]}
        if fields["kind"] not in MEMORY_KINDS:
            raise ValueError("记忆类型无效")
        if fields["details"] is not None and not isinstance(json.loads(fields["details"]), dict):
            raise ValueError("记忆详情格式无效")
        mid = _insert(c, "memories", fields)
        tags = row["tags"]
        if not isinstance(tags, dict) or any(
            k not in TAG_TYPES or not isinstance(v, list) or not all(isinstance(tag, str) for tag in v)
            for k, v in tags.items()
        ):
            raise ValueError("记忆标签格式无效")
        Store._insert_memory_tags(c, mid, tags)
        spellings = correction_pairs(row.get("corrections", []))
        if spellings:
            material = "\n".join([fields["title"] or "", fields["text"], *(tag for values in tags.values() for tag in values)])
            Store._replace_memory_corrections(c, mid, [pair for pair in spellings if contains_term(material, pair[1])])
        for edit in _list(row, "edits"):
            snapshot = json.loads(edit["before_json"])
            if (not isinstance(snapshot, dict) or not isinstance(snapshot.get("text"), str)
                    or not isinstance(snapshot.get("tags"), dict) or not {"title", "details"} <= snapshot.keys()):
                raise ValueError("记忆修改历史格式无效")
            correction_pairs(snapshot.get("corrections", []))
            _insert(c, "memory_edits", {key: edit[key] for key in EDIT} | {"memory_id": mid, "at": _time(edit["at"])})
        if fields["kind"] in {"conversation", "summary"}:
            c.execute("INSERT INTO summary_state(memory_id, linked, revision) VALUES (?, 1, ?)",
                      (mid, int(bool(row.get("refresh")))))
            c.executemany("INSERT OR IGNORE INTO summary_segments VALUES (?, ?)",
                          [(mid, segments[old]) for old in row["segments"]])
        raw_sources = row.get("sources")
        if isinstance(raw_sources, list) and raw_sources:
            mapped = [sources[old] for old in raw_sources]
        elif fields["kind"] in {"conversation", "summary"} and row["segments"]:
            mapped = Store._window_source_ids(c, [segments[old] for old in row["segments"]], fields["source_id"])
        else:
            mapped = [fields["source_id"]]
        Store._set_memory_sources(c, mid, mapped, fields["source_id"])
        for cs in row.get("commitment_states") or []:
            if not isinstance(cs, dict) or cs.get("category") not in COMMITMENT_CATEGORIES:
                raise ValueError("待办状态格式无效")
            key = cs.get("item_key")
            done = cs.get("done")
            if not isinstance(key, str) or not key or len(key) > 64 or type(done) is not int or done not in (0, 1):
                raise ValueError("待办状态格式无效")
            c.execute(
                "INSERT OR IGNORE INTO commitment_states(memory_id, category, item_key, done, updated_at, updated_by)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (mid, cs["category"], key, done, _time(cs["updated_at"]), str(cs.get("updated_by") or "")),
            )
    raw_meta = data.get("source_meta")
    if isinstance(raw_meta, dict):
        for sname, meta in raw_meta.items():
            if not isinstance(sname, str) or not sname or not isinstance(meta, dict):
                continue
            alias = str(meta.get("alias") or "").strip()[:60]
            note = str(meta.get("note") or "").strip()[:300]
            if not alias and not note:
                continue
            updated_at = _time(meta["updated_at"]) if meta.get("updated_at") else ""
            if updated_at:
                c.execute(
                    "INSERT OR IGNORE INTO source_meta(source_name, alias, note, updated_at) VALUES (?, ?, ?, ?)",
                    (sname, alias, note, updated_at),
                )
    return {"memories": len(memories), "segments": len(segments)}


def import_records(store: Store, sections: dict, scopes: list[str]) -> dict:
    from . import db_crypto

    counts: dict[str, Any] = {}
    fingerprint = ""
    if "memories" in scopes:
        fingerprint = _stable_fingerprint(sections["memories"])
    try:
        with store._tx() as c:
            if "memories" in scopes:
                data = sections["memories"]
                if c.execute("SELECT 1 FROM portable_imports WHERE fingerprint=?", (fingerprint,)).fetchone():
                    counts |= {"memories": 0, "segments": 0, "already_imported": True}
                else:
                    counts |= _import_memories(c, data)
                    c.execute("INSERT INTO portable_imports VALUES (?)", (fingerprint,))
            if "voiceprints" in scopes:
                counts["voiceprints"] = _import_voice(c, sections["voiceprints"])
    except (*db_crypto.DB_ERRORS, KeyError, TypeError, OverflowError, UnicodeError) as err:
        raise ValueError("档案的记录格式或引用无效，数据未写入") from err
    return counts


def settings_changes(cfg: Config, data: dict) -> tuple[dict, list[str]]:
    existing = _values(cfg)
    changes = {}
    for key, value in data.items():
        if key not in APP_SETTINGS:
            raise ValueError(f"档案包含不支持的设置：{key}")
        default = _get(DEFAULTS, key)
        if isinstance(default, list):
            valid = isinstance(value, (list, tuple)) and len(value) <= 200 and all(
                isinstance(item, str) and len(item) <= 80 for item in value
            )
            if valid:
                value = list(value)
        elif isinstance(default, float):
            valid = type(value) in (int, float) and math.isfinite(value)
        else:
            valid = type(value) is type(default)
        if not valid or (isinstance(value, str) and (len(value) > 1024 or "\0" in value)):
            raise ValueError(f"设置取值无效：{key}")
        if key in URL_KEYS and not _safe_url(value, key):
            raise ValueError(f"接入地址不能包含账号、密钥参数或片段：{key}")
        current = existing[key]
        if isinstance(current, tuple):
            current = list(current)
        if value != current:
            changes[key] = value
    effective = existing | changes
    for key, low, high in (("retention.audio_hours", 1, 8760), ("summarize.interval_minutes", 1, 1440),
                           ("summarize.window_gap_minutes", 5, 120),
                           ("speaker.threshold", 0.3, 0.95), ("tts.speed", 0.3, 3.0)):
        if key in changes and not low <= changes[key] <= high:
            raise ValueError(f"设置超出范围：{key}")
    for key in ("summarize.focus", "summarize.ignore"):
        if key in changes and len(changes[key]) > 500:
            raise ValueError(f"设置超出长度限制：{key}")
    try:
        if "timezone" in changes and changes["timezone"]:
            ZoneInfo(changes["timezone"])
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError("时区名称无效") from None
    if "asr.model" in changes and changes["asr.model"] not in catalog_names():
        raise ValueError("该本地语音模型需要在目标机器上单独配置")
    consent_hosts = []
    for endpoint in ENDPOINTS:
        url_key, model_key = endpoint + ".base_url", endpoint + ".model"
        active = (endpoint == "llm" and bool(effective[url_key] and effective[model_key])
                  or endpoint == "asr.cloud" and effective["asr.provider"] == "cloud"
                  or endpoint == "tts.cloud" and effective["tts.provider"] == "cloud")
        changed = any(key.startswith(endpoint + ".") for key in changes) or (
            endpoint != "llm" and endpoint.split(".")[0] + ".provider" in changes
        )
        if url_key in changes:
            # An imported address must never inherit a saved credential for another endpoint.
            changes[endpoint + ".api_key_env"] = ""
            changes[endpoint + ".consent"] = False
        if active and changed and not is_local_url(effective[url_key]):
            if not effective[url_key] or not effective[model_key]:
                raise ValueError(f"启用的云端服务缺少接入地址或模型：{endpoint}")
            changes[endpoint + ".consent"] = True
            consent_hosts.append(effective[url_key])
    conflicts = set(changes).intersection(env_overrides())
    if conflicts:
        raise ValueError("以下设置受环境变量覆盖，请在目标机器上单独设置：" + "、".join(sorted(conflicts)))
    return changes, sorted(set(consent_hosts))
